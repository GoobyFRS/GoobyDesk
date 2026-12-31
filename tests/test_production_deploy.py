#!/usr/bin/env python3
"""Verify the deployment helper's ordering and failure behavior."""
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
BASH = shutil.which("bash")


@unittest.skipUnless(BASH, "Bash is required")
class ProductionDeployTests(unittest.TestCase):
    """Run deployment logic with mocked privileged operations."""

    @classmethod
    def setUpClass(cls):
        probe = subprocess.run([BASH, "-c", "exit 0"], capture_output=True)
        if probe.returncode:
            raise unittest.SkipTest("The available Bash cannot run commands")

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.directory = Path(self.temporary_directory.name)
        shutil.copy(
            REPOSITORY_ROOT / "helper_scripts" / "deploy_production.sh",
            self.directory / "deploy.sh",
        )
        data_directory = self.directory / "checkout" / "prod_data"
        data_directory.mkdir(parents=True)
        (data_directory / "tickets.json").write_text("[]", encoding="utf-8")

    def run_deployment(self, scenario):
        """Run the actual deploy function with controlled command substitutes."""
        command_stubs = r"""
source ./deploy.sh
APP_DIR="$PWD/checkout"
BACKUP_DIR="$PWD/backups"
EVENTS="$PWD/events"
EXPECTED_SHA=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
run_git() {
    printf 'git %s\n' "$*" >> "$EVENTS"
    case "$1" in
        symbolic-ref) printf 'main\n' ;;
        status) if [ "$SCENARIO" = dirty ]; then printf ' M app.py\n'; fi ;;
        merge-base)
            if [ "$SCENARIO" = diverged ] \
                || { [ "$SCENARIO" = unrelated ] && [ "$3" = "$EXPECTED_SHA" ]; }; then
                return 1
            fi
            ;;
        rev-parse) printf '%s\n' "$EXPECTED_SHA" ;;
    esac
    return 0
}
install() { mkdir -p "${@: -1}"; }
systemctl() { printf 'systemctl %s\n' "$*" >> "$EVENTS"; }
tar() {
    printf 'backup\n' >> "$EVENTS"
    if [ "$SCENARIO" = backup_failure ]; then return 1; fi
    command tar "$@"
}
install_dependencies() { printf 'dependencies\n' >> "$EVENTS"; }
sleep() { :; }
deploy
"""
        environment = os.environ.copy()
        environment["SCENARIO"] = scenario
        return subprocess.run(
            [BASH, "-euo", "pipefail", "-c", command_stubs],
            cwd=self.directory,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def events(self):
        """Return the recorded simulated deployment operations."""
        return (self.directory / "events").read_text(encoding="utf-8").splitlines()

    def test_backup_precedes_update_and_service_restart(self):
        result = self.run_deployment("success")
        self.assertEqual(result.returncode, 0, result.stderr)
        events = self.events()
        self.assertLess(
            events.index("systemctl stop goobydesk.service"),
            events.index("backup"),
        )
        self.assertLess(
            events.index("backup"),
            events.index("git merge --ff-only " + "a" * 40),
        )
        self.assertLess(
            events.index("dependencies"),
            events.index("systemctl start goobydesk.service"),
        )
        self.assertIn("systemctl is-active --quiet goobydesk.service", events)
        self.assertEqual(len(list((self.directory / "backups").glob("*.tar.gz"))), 1)

    def test_unsafe_revision_does_not_stop_service(self):
        for scenario in ("dirty", "diverged", "unrelated"):
            with self.subTest(scenario=scenario):
                result = self.run_deployment(scenario)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("systemctl stop goobydesk.service", self.events())
                (self.directory / "events").unlink()

    def test_backup_failure_prevents_update_and_restart(self):
        result = self.run_deployment("backup_failure")
        self.assertNotEqual(result.returncode, 0)
        events = self.events()
        self.assertIn("systemctl stop goobydesk.service", events)
        self.assertNotIn("git merge --ff-only " + "a" * 40, events)
        self.assertNotIn("systemctl start goobydesk.service", events)

    def test_dependency_install_uses_isolated_python_in_checkout(self):
        executable = self.directory / "checkout" / "venv" / "bin" / "python"
        executable.parent.mkdir(parents=True)
        executable.write_text(
            '#!/bin/bash\nprintf "%s\\n%s\\n" "$PWD" "$*" > python-invocation\n',
            encoding="utf-8",
        )
        executable.chmod(0o755)
        commands = """
source ./deploy.sh
APP_DIR="$PWD/checkout"
install_dependencies
"""
        result = subprocess.run(
            [BASH, "-euo", "pipefail", "-c", commands],
            cwd=self.directory,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        invocation = (self.directory / "checkout" / "python-invocation").read_text(
            encoding="utf-8"
        ).splitlines()
        self.assertTrue(invocation[0].endswith("/checkout"))
        self.assertTrue(invocation[1].startswith("-I -m pip install --no-input -r "))

    def test_deployment_updates_existing_gunicorn_unit(self):
        unit_file = self.directory / "goobydesk.service"
        unit_file.write_text(
            "[Service]\n"
            "ExecStart=/srv/goobydesk/venv/bin/gunicorn \\\n"
            "    --workers 3 \\\n"
            "    --bind 127.0.0.1:8000 app:app\n",
            encoding="utf-8",
        )
        commands = """
source ./deploy.sh
systemctl() { printf 'systemctl %s\\n' "$*" >> events; }
update_gunicorn_control_socket_setting "$PWD/goobydesk.service"
"""
        result = subprocess.run(
            [BASH, "-euo", "pipefail", "-c", commands],
            cwd=self.directory,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        updated_unit = unit_file.read_text(encoding="utf-8")
        self.assertIn(
            "ExecStart=/srv/goobydesk/venv/bin/gunicorn "
            "--no-control-socket \\\n",
            updated_unit,
        )
        # Older installations keep their address until an administrator changes it.
        self.assertIn("    --bind 127.0.0.1:8000 app:app\n", updated_unit)
        self.assertIn("systemctl daemon-reload", (self.directory / "events").read_text())

        unit_file.write_text(updated_unit, encoding="utf-8")
        (self.directory / "events").unlink()
        result = subprocess.run(
            [BASH, "-euo", "pipefail", "-c", commands],
            cwd=self.directory,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.directory / "events").exists())

        unit_file.write_text(
            "[Service]\n"
            "ExecStart=/bin/echo gunicorn app:app\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [BASH, "-euo", "pipefail", "-c", commands],
            cwd=self.directory,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.directory / "events").exists())

        unit_file.write_text(
            "[Service]\n"
            'ExecStart="/srv/goobydesk/venv/bin/gunicorn" -w 3 app:app\n',
            encoding="utf-8",
        )
        result = subprocess.run(
            [BASH, "-euo", "pipefail", "-c", commands],
            cwd=self.directory,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        updated_unit = unit_file.read_text(encoding="utf-8")
        self.assertIn(
            'ExecStart="/srv/goobydesk/venv/bin/gunicorn" '
            "--no-control-socket -w 3 app:app\n",
            updated_unit,
        )
        self.assertIn("systemctl daemon-reload", (self.directory / "events").read_text())
        (self.directory / "events").unlink()

        unit_file.write_text(
            "[Service]\n"
            "ExecStart=/srv/goobydesk/venv/bin/gunicorn \\\n"
            "    --no-control-socket \\\n"
            "    --workers 3 \\\n"
            "    --bind 127.0.0.1:8000 app:app\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [BASH, "-euo", "pipefail", "-c", commands],
            cwd=self.directory,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.directory / "events").exists())

    @unittest.skipUnless(shutil.which("git"), "Git is required")
    def test_real_git_fetch_and_fast_forward_preserve_production_data(self):
        git = shutil.which("git")
        origin = self.directory / "origin.git"
        publisher = self.directory / "publisher"
        checkout = self.directory / "checkout"
        shutil.rmtree(checkout)

        def git_command(*arguments):
            return subprocess.run(
                [git, *map(str, arguments)],
                capture_output=True,
                text=True,
                check=True,
            )

        git_command("init", "--bare", origin)
        git_command("init", "-b", "main", publisher)
        git_command("-C", publisher, "config", "user.name", "Test")
        git_command("-C", publisher, "config", "user.email", "test@example.invalid")
        git_command("-C", publisher, "config", "commit.gpgsign", "false")
        (publisher / "app.txt").write_text("first", encoding="utf-8")
        git_command("-C", publisher, "add", "app.txt")
        git_command(
            "-C",
            publisher,
            "commit",
            "-m",
            "Initial",
            "-m",
            "Co-authored-by: copilot-swe-agent[bot] "
            "<198982749+Copilot@users.noreply.github.com>",
        )
        git_command("-C", publisher, "remote", "add", "origin", origin)
        git_command("-C", publisher, "push", "-u", "origin", "main")
        git_command("clone", "-b", "main", origin, checkout)
        (checkout / "prod_data").mkdir()
        (checkout / "prod_data" / "tickets.json").write_text("[]", encoding="utf-8")
        (publisher / "app.txt").write_text("updated", encoding="utf-8")
        git_command("-C", publisher, "add", "app.txt")
        git_command(
            "-C",
            publisher,
            "commit",
            "-m",
            "Update",
            "-m",
            "Co-authored-by: copilot-swe-agent[bot] "
            "<198982749+Copilot@users.noreply.github.com>",
        )
        requested_sha = git_command("-C", publisher, "rev-parse", "HEAD").stdout.strip()
        (publisher / "app.txt").write_text("newer", encoding="utf-8")
        git_command("-C", publisher, "add", "app.txt")
        git_command(
            "-C",
            publisher,
            "commit",
            "-m",
            "Newer update",
            "-m",
            "Co-authored-by: copilot-swe-agent[bot] "
            "<198982749+Copilot@users.noreply.github.com>",
        )
        git_command("-C", publisher, "push", "origin", "main")

        commands = r"""
source ./deploy.sh
APP_DIR="$PWD/checkout"
BACKUP_DIR="$PWD/backups"
PATH=/mingw64/bin:/usr/bin:/bin
EXPECTED_SHA="$REQUESTED_SHA"
install() { mkdir -p "${@: -1}"; }
systemctl() { :; }
install_dependencies() { :; }
sleep() { :; }
deploy
"""
        environment = os.environ.copy()
        environment["REQUESTED_SHA"] = requested_sha
        result = subprocess.run(
            [BASH, "-euo", "pipefail", "-c", commands],
            cwd=self.directory,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (checkout / "app.txt").read_text(encoding="utf-8"), "updated"
        )
        backup_path = next((self.directory / "backups").glob("*.tar.gz"))
        with tarfile.open(backup_path) as backup:
            self.assertEqual(
                backup.extractfile("prod_data/tickets.json").read(), b"[]"
            )
