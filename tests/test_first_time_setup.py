#!/usr/bin/env python3
"""Verify first-time setup copies example files safely."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SETUP_SCRIPT = REPOSITORY_ROOT / "helper_scripts" / "first_time_setup.sh"
BASH = shutil.which("bash")
EXPECTED_FILES = {
    "example_dotenv": ".env",
    "template_configuration.yml": "prod_data/configuration.yml",
    "seed_employee.json": "prod_data/employee_auth.json",
    "seed_api_keys.json": "prod_data/api_keys.json",
    "seed_hr_file.json": "prod_data/hr_file.json",
    "seed_tickets.json": "prod_data/tickets.json",
    "seed_changes.json": "prod_data/changes.json",
    "seed_customers.json": "prod_data/customers.json",
    "seed_serviceid.json": "prod_data/serviceid.json",
}

class SetupSourceTests(unittest.TestCase):
    """Verify the installer source contract without system access."""

    def test_setup_uses_latest_main_and_verifies_source(self):
        script = SETUP_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("SOURCE_REVISION=${GOOBYDESK_SOURCE_REVISION:-}\n", script)
        self.assertNotIn("git clone --depth 1", script)
        self.assertIn(
            'refs/remotes/origin/main',
            script,
        )
        self.assertIn('merge-base --is-ancestor', script)
        self.assertIn('checkout -B main "$SOURCE_REVISION"', script)
        self.assertIn('CURRENT_REVISION" != "$SOURCE_REVISION"', script)
        self.assertIn('core.fsmonitor=false', script)
        self.assertIn('Unexpected untracked source file', script)
        self.assertIn(
            'Destination must not be a symbolic link',
            script,
        )
        self.assertIn(
            'GOOBYDESK_SOURCE_REVISION must be a full lowercase commit SHA',
            script,
        )

    def test_helper_scripts_pass_bash_syntax_check(self):
        scripts = sorted((REPOSITORY_ROOT / "helper_scripts").glob("*.sh"))
        self.assertTrue(scripts, "No helper scripts found")
        for script in scripts:
            with self.subTest(script=script.name):
                result = subprocess.run(
                    [BASH, "-n", str(script)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


GIT_TEST_ENVIRONMENT = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}
GIT_TEST_OPTIONS = [
    "-c", "user.name=Setup Test",
    "-c", "user.email=setup-test@example.invalid",
    "-c", "commit.gpgsign=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "protocol.file.allow=always",
]


@unittest.skipUnless(BASH and shutil.which("git"), "Bash and git are required")
class SourceCheckoutBehaviourTests(unittest.TestCase):
    """Run the real source selection and checkout against a local git repository."""

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.source = self.root / "source"
        self.target = self.root / "target"
        self.source.mkdir()
        self.git("init", "-q", "-b", "main", str(self.source), cwd=self.root)
        self.older_sha = self.commit_file("first", "one\n")
        self.newer_sha = self.commit_file("second", "two\n")

    def git(self, *arguments, cwd=None):
        """Run git with global configuration ignored, failing on error."""
        environment = os.environ.copy()
        environment.update(GIT_TEST_ENVIRONMENT)
        result = subprocess.run(
            ["git", *GIT_TEST_OPTIONS, *arguments],
            cwd=cwd or self.source,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit_file(self, name, content):
        """Create a commit on the source repository and return its SHA."""
        (self.source / name).write_text(content, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", f"Add {name}")
        return self.git("rev-parse", "HEAD")

    def extract_checkout_command(self):
        """Return the checkout command as written in the setup script."""
        script = SETUP_SCRIPT.read_text(encoding="utf-8")
        match = re.search(r'run_git checkout -B main "\$SOURCE_REVISION"', script)
        self.assertIsNotNone(match, "Checkout command not found")
        return match.group(0)

    def run_pinned_checkout(self, revision):
        """Run the extracted checkout command in the target repository."""
        command_stubs = r"""
set -euo pipefail
run_git() {
    git -c user.name=Setup -c user.email=setup@example.invalid \
        -c core.hooksPath=/dev/null -C "$TARGET_DIR" "$@"
}
"""
        environment = os.environ.copy()
        environment.update(GIT_TEST_ENVIRONMENT)
        environment["TARGET_DIR"] = str(self.target)
        environment["SOURCE_REVISION"] = revision
        return subprocess.run(
            [BASH, "-c", command_stubs + self.extract_checkout_command()],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def run_source_selection(self, fresh_install, revision=""):
        """Run setup's fetch, revision selection and checks in the target."""
        script = SETUP_SCRIPT.read_text(encoding="utf-8")
        start = script.index("run_git fetch --no-tags --prune origin")
        end = script.index('echo "Verified GoobyDesk revision: $CURRENT_REVISION"')
        command_stubs = r"""
set -euo pipefail
run_git() {
    git -c core.hooksPath=/dev/null -C "$TARGET_DIR" "$@"
}
"""
        environment = os.environ.copy()
        environment.update(GIT_TEST_ENVIRONMENT)
        environment.update({
            "TARGET_DIR": str(self.target),
            "FRESH_INSTALL": "yes" if fresh_install else "no",
            "SOURCE_REVISION": revision,
        })
        return subprocess.run(
            [BASH, "-c", command_stubs + script[start:end]],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def prepare_target(self, installed_revision=None):
        """Create the target repository, optionally at an installed commit."""
        self.git("init", "-q", "-b", "main", str(self.target), cwd=self.root)
        self.git("remote", "add", "origin", str(self.source), cwd=self.target)
        if installed_revision:
            self.git("fetch", "-q", "origin", "main", cwd=self.target)
            self.git("checkout", "-q", "-B", "main", installed_revision, cwd=self.target)

    def test_new_install_uses_latest_main(self):
        """Without a requested commit, setup checks out the tip of main."""
        self.prepare_target()

        result = self.run_source_selection(fresh_install=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.target), self.newer_sha)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD", cwd=self.target), "main")

    def test_new_install_uses_requested_commit(self):
        """A requested commit on main is installed instead of the tip."""
        self.prepare_target()

        result = self.run_source_selection(fresh_install=True, revision=self.older_sha)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.target), self.older_sha)

    def test_rerun_keeps_installed_commit(self):
        """Running setup again does not upgrade an existing installation."""
        self.prepare_target(installed_revision=self.older_sha)

        result = self.run_source_selection(fresh_install=False)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.target), self.older_sha)

    def test_rerun_refuses_a_different_requested_commit(self):
        """A requested commit must match an existing installation."""
        self.prepare_target(installed_revision=self.older_sha)

        result = self.run_source_selection(fresh_install=False, revision=self.newer_sha)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match requested", result.stderr)

    def test_commit_outside_main_is_refused(self):
        """A commit that only exists on another branch is not installed."""
        self.git("checkout", "-q", "-b", "feature")
        feature_sha = self.commit_file("third", "three\n")
        self.git("checkout", "-q", "main")
        self.prepare_target()

        result = self.run_source_selection(fresh_install=True, revision=feature_sha)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not on origin/main", result.stderr)

    def test_malformed_requested_commit_is_refused(self):
        """The commit format is checked before anything else happens."""
        environment = os.environ | {"GOOBYDESK_SOURCE_REVISION": "main"}

        result = subprocess.run(
            [BASH, str(SETUP_SCRIPT)],
            env=environment, capture_output=True, text=True, check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be a full lowercase commit SHA", result.stderr)

    def test_pinned_checkout_leaves_main_at_older_revision_and_fast_forwards(self):
        self.git("init", "-q", str(self.target), cwd=self.root)
        self.git("-C", str(self.target), "remote", "add", "origin", str(self.source),
                 cwd=self.root)
        self.git("-C", str(self.target), "fetch", "-q", "--no-tags", "origin",
                 "main:refs/remotes/origin/main", cwd=self.root)
        self.git("-C", str(self.target), "fetch", "-q", "--no-tags", "origin",
                 self.older_sha, cwd=self.root)

        result = self.run_pinned_checkout(self.older_sha)
        self.assertEqual(result.returncode, 0, result.stderr)

        target = self.target
        self.assertEqual(
            self.git("-C", str(target), "symbolic-ref", "--short", "HEAD",
                     cwd=self.root),
            "main",
        )
        self.assertEqual(
            self.git("-C", str(target), "rev-parse", "HEAD", cwd=self.root),
            self.older_sha,
        )

        self.git("-C", str(target), "fetch", "-q", "--no-tags", "origin",
                 self.newer_sha, cwd=self.root)
        self.git("-C", str(target), "merge", "--ff-only", self.newer_sha,
                 cwd=self.root)
        self.assertEqual(
            self.git("-C", str(target), "rev-parse", "HEAD", cwd=self.root),
            self.newer_sha,
        )


@unittest.skipUnless(BASH, "Bash is required")
class FirstTimeSetupTests(unittest.TestCase):
    """Run only the installer's data initialization in an isolated directory."""

    @classmethod
    def setUpClass(cls):
        probe = subprocess.run(
            [BASH, "-c", "exit 0"],
            capture_output=True,
            check=False,
        )
        if probe.returncode:
            raise unittest.SkipTest("The available Bash cannot run commands")

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.target_directory = Path(self.temporary_directory.name)
        shutil.copytree(
            REPOSITORY_ROOT / "example_data",
            self.target_directory / "example_data",
        )
        script = SETUP_SCRIPT.read_text(encoding="utf-8")
        self.seed_script = script.split("# Create data directory", 1)[1].split(
            "# Set ownership", 1
        )[0]

    def run_seed_step(self):
        """Run the actual data setup block, without system-level operations."""
        environment = os.environ.copy()
        environment["TARGET_DIR"] = "."
        return subprocess.run(
            [BASH, "-euo", "pipefail", "-c", self.seed_script],
            cwd=self.target_directory,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_creates_all_files_and_preserves_existing_data(self):
        result = self.run_seed_step()
        self.assertEqual(result.returncode, 0, result.stderr)
        for source, destination in EXPECTED_FILES.items():
            with self.subTest(destination=destination):
                self.assertEqual(
                    (self.target_directory / destination).read_bytes(),
                    (self.target_directory / "example_data" / source).read_bytes(),
                )

        for destination in EXPECTED_FILES.values():
            (self.target_directory / destination).write_text(
                "existing data", encoding="utf-8"
            )
        result = self.run_seed_step()
        self.assertEqual(result.returncode, 0, result.stderr)
        for destination in EXPECTED_FILES.values():
            with self.subTest(destination=destination):
                self.assertEqual(
                    (self.target_directory / destination).read_text(encoding="utf-8"),
                    "existing data",
                )

    def test_missing_seed_file_fails_instead_of_reporting_success(self):
        (self.target_directory / "example_data" / "seed_changes.json").unlink()
        result = self.run_seed_step()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("seed_changes.json", result.stderr)

    def test_legacy_root_example_layout(self):
        for source in EXPECTED_FILES:
            shutil.move(
                self.target_directory / "example_data" / source,
                self.target_directory / source,
            )
        shutil.rmtree(self.target_directory / "example_data")
        result = self.run_seed_step()
        self.assertEqual(result.returncode, 0, result.stderr)
        for source, destination in EXPECTED_FILES.items():
            with self.subTest(destination=destination):
                self.assertEqual(
                    (self.target_directory / destination).read_bytes(),
                    (self.target_directory / source).read_bytes(),
                )

    def test_non_file_destination_fails(self):
        (self.target_directory / "prod_data").mkdir()
        (self.target_directory / "prod_data" / "tickets.json").mkdir()
        result = self.run_seed_step()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("prod_data/tickets.json", result.stderr)

    def run_account_step(self, scenario):
        """Exercise account creation and validation using isolated command stubs."""
        script = SETUP_SCRIPT.read_text(encoding="utf-8")
        account_script = script.split(
            "# Fail rather than repurpose an existing login or shared account.",
            1,
        )[1].split("# Navigate to /var/www/", 1)[0]
        command_stubs = r"""
RUNTIME_USER=goober
RUNTIME_GROUP=goober
account_exists=yes
group_exists=yes
account_shell=/usr/sbin/nologin
account_uid=998
account_groups=998
account_status=L
other_group_member=no
if [ "$SCENARIO" = new ]; then account_exists=no; group_exists=no; fi
if [ "$SCENARIO" = login ]; then account_shell=/bin/bash; fi
if [ "$SCENARIO" = human_uid ]; then account_uid=1001; fi
if [ "$SCENARIO" = extra_group ]; then account_groups='998 27'; fi
if [ "$SCENARIO" = unlocked ]; then account_status=P; fi
if [ "$SCENARIO" = shared_group ]; then other_group_member=yes; fi
getent() {
    if [ "$1" = passwd ] && [ "$#" -eq 1 ]; then
        printf 'goober:x:%s:998::/nonexistent:%s\n' "$account_uid" "$account_shell"
        if [ "$other_group_member" = yes ]; then printf 'other:x:999:998::/nonexistent:/usr/sbin/nologin\n'; fi
    elif [ "$1" = passwd ] && [ "$account_exists" = yes ]; then
        printf 'goober:x:%s:998::/nonexistent:%s\n' "$account_uid" "$account_shell"
    elif [ "$1" = group ] && [ "$group_exists" = yes ]; then
        printf 'goober:x:998:\n'
    else
        return 2
    fi
}
id() {
    case "$1" in
        -u) printf '%s\n' "$account_uid" ;;
        -g) printf '998\n' ;;
        -G) printf '%s\n' "$account_groups" ;;
    esac
}
passwd() { printf 'goober %s 2026-01-01 0 99999 7 -1\n' "$account_status"; }
groupadd() { printf 'groupadd %s\n' "$*" >> commands; group_exists=yes; }
useradd() { printf 'useradd %s\n' "$*" >> commands; account_exists=yes; }
"""
        environment = os.environ.copy()
        environment["SCENARIO"] = scenario
        return subprocess.run(
            [BASH, "-euo", "pipefail", "-c", command_stubs + account_script],
            cwd=self.target_directory,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_creates_dedicated_non_login_system_account(self):
        result = self.run_account_step("new")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = (self.target_directory / "commands").read_text(encoding="utf-8")
        self.assertIn("groupadd --system goober", commands)
        self.assertIn(
            "useradd --system --gid goober --home-dir /nonexistent "
            "--no-create-home --shell /usr/sbin/nologin goober",
            commands,
        )

    def test_reuses_only_dedicated_non_login_system_account(self):
        result = self.run_account_step("existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.target_directory / "commands").exists())
        for scenario in ("login", "human_uid", "extra_group", "unlocked", "shared_group"):
            with self.subTest(scenario=scenario):
                result = self.run_account_step(scenario)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ERROR:", result.stderr)

    def test_service_unit_uses_isolated_runtime_account(self):
        script = SETUP_SCRIPT.read_text(encoding="utf-8")
        service_script = script.split('echo "Creating systemd service..."', 1)[1]
        service_script = service_script.split("if [ $? -ne 0 ]; then", 1)[0]
        command_stubs = """
RUNTIME_USER=goober
RUNTIME_GROUP=goober
TARGET_DIR=/srv/goobydesk
LOGFILE=/var/log/goobydesk.log
tee() { cat > generated.service; }
"""
        result = subprocess.run(
            [BASH, "-euo", "pipefail", "-c", command_stubs + service_script],
            cwd=self.target_directory,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        service = (self.target_directory / "generated.service").read_text(
            encoding="utf-8"
        )
        for setting in (
            "User=goober",
            "Group=goober",
            "NoNewPrivileges=true",
            "PrivateTmp=true",
            "ProtectHome=true",
            "ProtectSystem=strict",
            "ReadWritePaths=/srv/goobydesk/prod_data /var/log/goobydesk.log",
            "UMask=0077",
        ):
            with self.subTest(setting=setting):
                self.assertIn(setting + "\n", service)
        self.assertIn(
            "ExecStart=/srv/goobydesk/venv/bin/gunicorn "
            "--no-control-socket -w 3 -b 127.0.0.1:5200 app:app\n",
            service,
        )

    def test_completion_message_shows_the_service_address(self):
        script = SETUP_SCRIPT.read_text(encoding="utf-8")
        self.assertIn(
            'echo "GoobyDesk will be accessible on http://127.0.0.1:5200"\n', script
        )
        self.assertNotIn("8000", script)

    def test_example_service_binds_the_installer_address(self):
        example_service = (
            REPOSITORY_ROOT / "example_data" / "goobydesk.service"
        ).read_text(encoding="utf-8")
        self.assertIn("    --bind 127.0.0.1:5200 \\\n", example_service)
        self.assertNotIn(".sock", example_service)

    def test_uninstaller_names_the_current_and_older_proxy_address(self):
        uninstaller = (
            REPOSITORY_ROOT / "helper_scripts" / "uninstaller.sh"
        ).read_text(encoding="utf-8")
        self.assertIn("reverse_proxy 127.0.0.1:5200", uninstaller)
        self.assertIn("127.0.0.1:8000 on older installs", uninstaller)

    def test_example_service_disables_gunicorn_control_socket(self):
        example_service = (
            REPOSITORY_ROOT / "example_data" / "goobydesk.service"
        ).read_text(encoding="utf-8")
        self.assertIn("    --no-control-socket \\\n", example_service)

    def test_permissions_keep_code_and_secrets_separate_from_writable_data(self):
        script = SETUP_SCRIPT.read_text(encoding="utf-8")
        permission_script = script.split(
            "# Set ownership so the service cannot modify its application code or secrets.",
            1,
        )[1].split(
            "# Create Python virtual environment", 1
        )[0]
        command_stubs = """
TARGET_DIR=.
RUNTIME_USER=goober
RUNTIME_GROUP=goober
LOGFILE=goobydesk.log
chown() { printf 'chown %s\\n' "$*" >> permission_commands; }
chmod() { printf 'chmod %s\\n' "$*" >> permission_commands; }
"""
        result = subprocess.run(
            [BASH, "-euo", "pipefail", "-c", command_stubs + permission_script],
            cwd=self.target_directory,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = (self.target_directory / "permission_commands").read_text(
            encoding="utf-8"
        )
        for expected in (
            "chown -R root:root .",
            "chmod -R go-w .",
            "chown -R goober:goober ./prod_data",
            "chmod -R u+rwX,go-rwx ./prod_data",
            "chown root:goober ./.env",
            "chmod 640 ./.env",
            "chown goober:goober goobydesk.log",
            "chmod 600 goobydesk.log",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected + "\n", commands)
