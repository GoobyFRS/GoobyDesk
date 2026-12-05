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
    "seed_hr_file.json": "prod_data/hr_file.json",
    "seed_tickets.json": "prod_data/tickets.json",
    "seed_changes.json": "prod_data/changes.json",
    "seed_customers.json": "prod_data/customers.json",
    "seed_serviceid.json": "prod_data/serviceid.json",
}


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
