#!/usr/bin/env python3
"""Verify first-time setup copies example files safely."""
import os
from pathlib import Path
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

class PinnedSetupSourceTests(unittest.TestCase):
    """Verify the installer source-pinning contract without system access."""

    def test_setup_pins_and_verifies_origin_main_revision(self):
        script = SETUP_SCRIPT.read_text(encoding="utf-8")
        self.assertIn(
            'SOURCE_REVISION=${GOOBYDESK_SOURCE_REVISION:-'
            '92f56dd49868fd935cd1bb71edf60b316f525b26}',
            script,
        )
        self.assertNotIn("git clone --depth 1", script)
        self.assertIn(
            'refs/remotes/origin/main',
            script,
        )
        self.assertIn('merge-base --is-ancestor', script)
        self.assertIn('checkout --detach "$SOURCE_REVISION"', script)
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
            "--no-control-socket -w 3 -b 127.0.0.1:8000 app:app\n",
            service,
        )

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
