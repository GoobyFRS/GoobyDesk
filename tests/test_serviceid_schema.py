#!/usr/bin/env python3
"""Unit tests for ServiceID schema normalization and validation."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from helper_scripts.migrate_serviceid import migrate_serviceid
from local_handlers.serviceid_schema import (
    is_terminated,
    mark_service_terminated,
    normalize_service_record,
    validate_form,
)


class ServiceIdNormalizationTests(unittest.TestCase):
    """Cover legacy and v2 record normalization."""

    def test_normalizes_legacy_flat_record_without_mutating_input(self):
        """Legacy fields move into the universal and profile sections."""
        raw = {
            "uuid": "service-1",
            "service_id": "SRV-2026-0001",
            "name": "Game Server",
            "type": "minecraft",
            "status": "terminated",
            "server_type": "virtual_machine",
            "ip_address": "192.0.2.10",
            "minecraft_version": "1.21.8",
            "player_limit": 20,
            "service_rcon_port": 25575,
            "service_rcon_pwd": "secret",
            "custom_operator_note": "preserve me",
        }
        original = copy.deepcopy(raw)

        normalized = normalize_service_record(raw)

        self.assertEqual(raw, original)
        self.assertEqual(normalized["schema_version"], 2)
        self.assertEqual(normalized["service_name"], "Game Server")
        self.assertEqual(normalized["service_type"], "game_server")
        self.assertEqual(normalized["hosting_type"], "virtual_machine")
        self.assertEqual(normalized["service_ip"], "192.0.2.10")
        self.assertEqual(normalized["service_status"], "unknown")
        self.assertEqual(normalized["provisioning_status"], "terminated")
        self.assertEqual(
            normalized["app_profile"],
            {
                "profile": "minecraft",
                "fields": {
                    "version": "1.21.8",
                    "player_limit": 20,
                    "rcon_port": 25575,
                    "rcon_password": "secret",
                },
            },
        )
        self.assertEqual(
            normalized["legacy_extra"]["custom_operator_note"],
            "preserve me",
        )
        self.assertNotIn("minecraft_version", normalized)
        self.assertNotIn("server_type", normalized)

    def test_normalizes_seed_shaped_record(self):
        """Nested seed sections flatten without losing unknown values."""
        raw = {
            "uuid": "nested-service",
            "name": "Nested Server",
            "type": "minecraft",
            "status": "active",
            "hostname": "nested.example.test",
            "ipv6_address": "2001:db8::10",
            "resources": {
                "cpu_cores": 2,
                "memory_mb": 4096,
                "disk_gb": 50,
            },
            "minecraft": {
                "version": "1.21.8",
                "mod_loader": "fabric",
                "query_enabled": False,
            },
            "monitoring": {
                "enabled": True,
                "backup_enabled": True,
                "last_backup": "2026-07-15T03:00:01Z",
            },
            "billing": {"currency": "USD"},
        }
        raw["resources"]["io_limit"] = 100
        raw["minecraft"]["query_enabled"] = False
        raw["monitoring"]["last_backup"] = "2026-07-15T03:00:01Z"

        normalized = normalize_service_record(raw)

        self.assertEqual(normalized["allocated_cpu_cores"], 2)
        self.assertEqual(normalized["allocated_ram_mb"], 4096)
        self.assertEqual(normalized["allocated_disk_gb"], 50)
        self.assertEqual(normalized["service_ipv6"], "2001:db8::10")
        self.assertEqual(normalized["monitoring_enabled"], True)
        self.assertEqual(normalized["backup_enabled"], True)
        self.assertEqual(
            normalized["app_profile"]["profile"],
            "minecraft",
        )
        self.assertEqual(
            normalized["app_profile"]["fields"]["mod_loader"],
            "fabric",
        )
        self.assertEqual(
            normalized["legacy_extra"]["resources"]["io_limit"],
            100,
        )
        self.assertEqual(
            normalized["legacy_extra"]["minecraft"]["query_enabled"],
            False,
        )
        self.assertEqual(
            normalized["legacy_extra"]["monitoring"]["last_backup"],
            "2026-07-15T03:00:01Z",
        )
        self.assertIn("billing", normalized["legacy_extra"])

    def test_normalization_is_idempotent_for_v2_record(self):
        """Normalizing an already-v2 record does not change it."""
        raw = normalize_service_record({
            "uuid": "service-2",
            "service_name": "Mumble",
            "service_type": "application_server",
            "service_status": "operational",
            "provisioning_status": "provisioned",
            "app_profile": {
                "profile": "mumble",
                "fields": {
                    "max_users": 50,
                    "server_password": "secret",
                    "welcome_text": "Welcome",
                },
            },
        })

        normalized = normalize_service_record(raw)

        self.assertEqual(normalized, raw)

    def test_normalizes_web_server_engines_and_nextcloud_fields(self):
        """Legacy profile labels normalize into supported canonical values."""
        web_server = normalize_service_record({
            "service_name": "Legacy Web",
            "app_profile": "web_server",
            "web_server_engine": "NGINX",
        })
        unknown_engine = normalize_service_record({
            "service_name": "Other Web",
            "app_profile": "web_server",
            "web_server_engine": "IIS",
        })
        litespeed = normalize_service_record({
            "service_name": "LiteSpeed Web",
            "app_profile": "web_server",
            "web_server_engine": "LiteSpeed",
        })
        lighttpd = normalize_service_record({
            "service_name": "Lighttpd Web",
            "app_profile": "web_server",
            "web_server_engine": "Lighttpd",
        })
        nextcloud = normalize_service_record({
            "service_name": "Cloud",
            "type": "nextcloud",
            "nextcloud_version": "31.0.0",
            "nextcloud_data_directory": "/srv/nextcloud",
            "nextcloud_admin_url": "https://cloud.example.test",
        })

        self.assertEqual(
            web_server["app_profile"]["fields"]["engine"],
            "nginx",
        )
        self.assertEqual(
            unknown_engine["app_profile"]["fields"]["engine"],
            "other",
        )
        self.assertEqual(
            litespeed["app_profile"]["fields"]["engine"],
            "litespeed",
        )
        self.assertEqual(
            lighttpd["app_profile"]["fields"]["engine"],
            "lighttpd",
        )
        self.assertEqual(nextcloud["service_type"], "application_server")
        self.assertEqual(nextcloud["app_profile"]["profile"], "nextcloud")
        self.assertEqual(
            nextcloud["app_profile"]["fields"],
            {
                "version": "31.0.0",
                "data_directory": "/srv/nextcloud",
                "admin_url": "https://cloud.example.test",
            },
        )

    def test_maps_legacy_operational_and_lifecycle_values(self):
        """Legacy active and provisioning values stay distinct."""
        active = normalize_service_record({"status": "active"})
        provisioning = normalize_service_record({"status": "provisioning"})
        terminated = normalize_service_record({"terminated": "2026-01-01"})

        self.assertEqual(active["service_status"], "operational")
        self.assertEqual(provisioning["service_status"], "unknown")
        self.assertEqual(provisioning["provisioning_status"], "in_progress")
        self.assertEqual(terminated["provisioning_status"], "terminated")


class ServiceIdValidationTests(unittest.TestCase):
    """Cover all ServiceID form field kinds and profile validation."""

    def valid_form(self) -> dict:
        """Return valid values covering each universal field kind."""
        return {
            "service_name": "Primary Service",
            "service_type": "application_server",
            "service_description": "Managed service",
            "environment": "production",
            "tags": "managed,critical",
            "support_contact_email": "ops@example.com",
            "sla_tier": "one_hour",
            "hosting_type": "container",
            "allocated_cpu_cores": "2.5",
            "allocated_ram_mb": "4096",
            "service_subdomain": "primary.example.test",
            "service_ip": "192.0.2.20",
            "service_ipv6": "2001:db8::20",
            "allocated_ports": "80, 443",
            "homepage_url": "https://example.test",
            "monitoring_enabled": "true",
            "service_status": "operational",
            "provisioning_status": "provisioned",
            "app_profile": "none",
        }

    def test_accepts_valid_values_and_converts_types(self):
        """Every supported field kind is parsed into a stable value."""
        updates, errors = validate_form(self.valid_form())

        self.assertEqual(errors, {})
        self.assertEqual(updates["allocated_cpu_cores"], 2.5)
        self.assertEqual(updates["allocated_ram_mb"], 4096)
        self.assertEqual(updates["tags"], ["managed", "critical"])
        self.assertEqual(updates["allocated_ports"], [80, 443])
        self.assertTrue(updates["monitoring_enabled"])

    def test_rejects_invalid_universal_values(self):
        """Malformed enum, network, numeric, list and email values fail."""
        invalid_values = (
            ("service_type", "database"),
            ("support_contact_email", "not-an-email"),
            ("allocated_cpu_cores", "nan"),
            ("allocated_ram_mb", "-1"),
            ("allocated_ports", "0"),
            ("service_subdomain", "invalid_host"),
            ("service_ip", "999.1.1.1"),
            ("service_ipv6", "not-ipv6"),
            ("homepage_url", "javascript:alert(1)"),
            ("github_repo_url", "https://gitlab.com/owner/repo"),
            ("github_repo_url", "http://github.com/owner/repo"),
            ("github_repo_url", "https://github.com/owner"),
            ("github_repo_url", "https://user@github.com/owner/repo"),
            ("github_repo_url", "https://github.com.evil.test/owner/repo"),
            ("tags", ",".join(["tag"] * 21)),
            ("monitoring_enabled", "sometimes"),
            ("service_description", "x" * 2049),
        )
        for field_name, value in invalid_values:
            with self.subTest(field_name=field_name, value=value):
                form = self.valid_form()
                form[field_name] = value
                updates, errors = validate_form(form)
                self.assertIn(field_name, errors)
                self.assertNotIn(field_name, updates)

    def test_accepts_github_repository_url(self):
        """A github.com repository URL is stored unchanged."""
        form = self.valid_form()
        form["github_repo_url"] = "https://github.com/GoobyFRS/GoobyDesk"

        updates, errors = validate_form(form)

        self.assertEqual(errors, {})
        self.assertEqual(
            updates["github_repo_url"],
            "https://github.com/GoobyFRS/GoobyDesk",
        )

    def test_accepts_static_site_hosting_type(self):
        """Static Site is a supported normalized hosting type."""
        form = self.valid_form()
        form["hosting_type"] = "static_site"

        updates, errors = validate_form(form)

        self.assertEqual(errors, {})
        self.assertEqual(updates["hosting_type"], "static_site")

    def test_optional_network_values_can_be_cleared(self):
        """Blank optional IP fields are accepted instead of raising."""
        form = self.valid_form()
        form["service_ip"] = ""
        form["service_ipv6"] = ""

        updates, errors = validate_form(form)

        self.assertEqual(errors, {})
        self.assertEqual(updates["service_ip"], "")
        self.assertEqual(updates["service_ipv6"], "")

    def test_rejects_missing_service_name(self):
        """A service name is required for new records."""
        form = self.valid_form()
        del form["service_name"]

        updates, errors = validate_form(form)

        self.assertNotIn("service_name", updates)
        self.assertIn("service_name", errors)

    def test_validates_application_profile_values(self):
        """Profile fields are parsed with their own field specifications."""
        form = self.valid_form()
        form.update({
            "app_profile": "minecraft",
            "app_player_limit": "25",
            "app_rcon_port": "25575",
            "app_rcon_password": "secret",
        })

        updates, errors = validate_form(form)

        self.assertEqual(errors, {})
        self.assertEqual(updates["app_profile"], {
            "profile": "minecraft",
            "fields": {
                "player_limit": 25,
                "rcon_port": 25575,
                "rcon_password": "secret",
            },
        })

    def test_rejects_unknown_profile_and_profile_fields(self):
        """Unregistered profile ids and fields are rejected."""
        unknown_profile = self.valid_form()
        unknown_profile["app_profile"] = "unsupported"
        _, profile_errors = validate_form(unknown_profile)

        unknown_field = self.valid_form()
        unknown_field["app_profile"] = "mumble"
        unknown_field["app_rcon_port"] = "25575"
        _, field_errors = validate_form(unknown_field)

        self.assertIn("app_profile", profile_errors)
        self.assertIn("app_rcon_port", field_errors)

    def test_web_server_engine_choices_and_default(self):
        """Web Server accepts each supported engine and defaults to Caddy."""
        for engine in (
            "caddy",
            "nginx",
            "apache",
            "litespeed",
            "lighttpd",
            "other",
        ):
            with self.subTest(engine=engine):
                form = self.valid_form()
                form.update({
                    "app_profile": "web_server",
                    "app_engine": engine,
                })

                updates, errors = validate_form(form)

                self.assertEqual(errors, {})
                self.assertEqual(
                    updates["app_profile"]["fields"]["engine"],
                    engine,
                )

        default_form = self.valid_form()
        default_form["app_profile"] = "web_server"
        default_updates, default_errors = validate_form(default_form)
        self.assertEqual(default_errors, {})
        self.assertEqual(
            default_updates["app_profile"]["fields"]["engine"],
            "caddy",
        )

        invalid_form = self.valid_form()
        invalid_form.update({
            "app_profile": "web_server",
            "app_engine": "iis",
        })
        _, invalid_errors = validate_form(invalid_form)
        self.assertIn("app_engine", invalid_errors)

    def test_accepts_nextcloud_profile_values(self):
        """Nextcloud values use the declarative profile validators."""
        form = self.valid_form()
        form.update({
            "app_profile": "nextcloud",
            "app_version": "31.0.0",
            "app_data_directory": "/var/lib/nextcloud",
            "app_admin_url": "https://cloud.example.test",
        })

        updates, errors = validate_form(form)

        self.assertEqual(errors, {})
        self.assertEqual(
            updates["app_profile"],
            {
                "profile": "nextcloud",
                "fields": {
                    "version": "31.0.0",
                    "data_directory": "/var/lib/nextcloud",
                    "admin_url": "https://cloud.example.test",
                },
            },
        )

        form["app_admin_url"] = "javascript:alert(1)"
        _, invalid_errors = validate_form(form)
        self.assertIn("app_admin_url", invalid_errors)

    def test_blank_secret_keeps_existing_value(self):
        """An unchanged blank secret keeps the current value on edit."""
        existing = {
            "service_name": "Minecraft",
            "app_profile": {
                "profile": "minecraft",
                "fields": {"rcon_password": "existing-secret"},
            },
        }
        form = {
            "service_name": "Minecraft",
            "app_profile": "minecraft",
            "app_rcon_password": "",
        }

        updates, errors = validate_form(form, existing)

        self.assertEqual(errors, {})
        self.assertEqual(
            updates["app_profile"]["fields"]["rcon_password"],
            "existing-secret",
        )

    def test_rejects_invalid_profile_values(self):
        """Numeric and secret profile limits are enforced."""
        form = self.valid_form()
        form.update({
            "app_profile": "minecraft",
            "app_rcon_port": "70000",
            "app_rcon_password": "x" * 513,
        })

        _, errors = validate_form(form)

        self.assertIn("app_rcon_port", errors)
        self.assertIn("app_rcon_password", errors)


class ServiceIdLifecycleTests(unittest.TestCase):
    """Cover terminal-state helpers."""

    def test_detects_current_and_legacy_termination(self):
        """Deployment state, timestamp, and old status all terminate."""
        self.assertTrue(is_terminated({"provisioning_status": "terminated"}))
        self.assertTrue(is_terminated({
            "service_terminated_timestamp": "2026-01-01T00:00:00Z",
        }))
        self.assertTrue(is_terminated({"service_status": "terminated"}))
        self.assertFalse(is_terminated({"service_status": "outage"}))

    def test_marks_lifecycle_without_overwriting_health(self):
        """Termination changes deployment fields and preserves health."""
        service = {
            "service_status": "outage",
            "provisioning_status": "provisioned",
        }

        mark_service_terminated(service, "2026-12-09T16:00:00Z")

        self.assertEqual(service["service_status"], "outage")
        self.assertEqual(service["provisioning_status"], "terminated")
        self.assertEqual(
            service["service_terminated_timestamp"],
            "2026-12-09T16:00:00Z",
        )
        self.assertEqual(
            service["service_updated_timestamp"],
            "2026-12-09T16:00:00Z",
        )


class ServiceIdMigrationTests(unittest.TestCase):
    """Cover safe, idempotent ServiceID file migration."""

    def setUp(self):
        """Create an isolated legacy ServiceID file."""
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.path = (
            Path(self.temporary_directory.name) / "serviceid.json"
        )
        self.legacy = [{
            "uuid": "service-legacy",
            "service_id": "SRV-2026-0001",
            "name": "Legacy Server",
            "type": "minecraft",
            "status": "active",
            "server_type": "bare_metal",
            "ip_address": "192.0.2.50",
            "minecraft_version": "1.21.8",
            "player_limit": 12,
            "operator_note": "preserve",
        }]
        self.path.write_text(
            json.dumps(self.legacy, indent=4),
            encoding="utf-8",
        )

    def test_dry_run_does_not_write(self):
        """Dry-run reports work without changing the source file."""
        original = self.path.read_bytes()

        changed_count = migrate_serviceid(self.path)

        self.assertEqual(changed_count, 1)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.glob("*.bak.json")), [])

    def test_apply_backs_up_preserves_unknowns_and_is_idempotent(self):
        """Apply backs up, normalizes once, and is a no-op on rerun."""
        original = self.path.read_text(encoding="utf-8")

        first_count = migrate_serviceid(self.path, dry_run=False)

        self.assertEqual(first_count, 1)
        backups = list(self.path.parent.glob("*.bak.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), original)
        migrated = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(migrated[0]["schema_version"], 2)
        self.assertEqual(migrated[0]["service_name"], "Legacy Server")
        self.assertEqual(
            migrated[0]["legacy_extra"]["operator_note"],
            "preserve",
        )
        first_migration = self.path.read_bytes()

        second_count = migrate_serviceid(self.path, dry_run=False)

        self.assertEqual(second_count, 0)
        self.assertEqual(self.path.read_bytes(), first_migration)
        self.assertEqual(
            len(list(self.path.parent.glob("*.bak.json"))),
            1,
        )

    def test_invalid_payload_fails_before_any_write(self):
        """A non-record list member prevents all migration writes."""
        self.path.write_text(
            json.dumps([self.legacy[0], "invalid"]),
            encoding="utf-8",
        )
        original = self.path.read_bytes()

        with self.assertRaises(TypeError):
            migrate_serviceid(self.path, dry_run=False)

        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.glob("*.bak.json")), [])

    def test_example_seed_is_already_schema_v2(self):
        """The installer seed is canonical and normalization is a no-op."""
        seed_path = (
            Path(__file__).resolve().parents[1]
            / "example_data"
            / "seed_serviceid.json"
        )
        records = json.loads(seed_path.read_text(encoding="utf-8"))

        self.assertEqual(normalize_service_record(records[0]), records[0])


if __name__ == "__main__":
    unittest.main()
