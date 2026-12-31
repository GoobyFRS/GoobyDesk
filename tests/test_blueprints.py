#!/usr/bin/env python3
import json
import io
import os
import tempfile
import unittest
import hashlib
import hmac
from unittest.mock import patch

from flask import render_template, session

import blueprints.api_module as api_module
import blueprints.appid_module as appid_module
import blueprints.changes_module as changes_module
import blueprints.crm_module as crm_module
import blueprints.hr_module as hr_module
import blueprints.itsm_module as itsm_module
import blueprints.media_request_module as media_request_module
import blueprints.reports_module as reports_module
import blueprints.serviceid_module as serviceid_module

from app import app
from local_handlers.console_nav import build_console_nav
from storage.serviceid_store import ServiceIdStore
from tests.session_accounts import trust_session_roles

class BlueprintRouteTests(unittest.TestCase):
    """Base test case for blueprint route coverage using temp JSON stores."""

    def setUp(self):
        """Prepare a test app instance and temporary backing files."""
        trust_session_roles(self)
        self.app = app
        self.app.config["TESTING"] = True
        self.app.config["SERVER_NAME"] = "localhost.test"
        self.app.secret_key = "test-secret"

        self.original_turnstile_site_key = os.environ.get("CF_TURNSTILE_SITE_KEY")
        self.original_turnstile_secret_key = os.environ.get("CF_TURNSTILE_SECRET_KEY")
        self.original_turnstile_hostnames = os.environ.get("CF_TURNSTILE_HOSTNAMES")
        os.environ["CF_TURNSTILE_SITE_KEY"] = ""
        os.environ["CF_TURNSTILE_SECRET_KEY"] = ""
        os.environ["CF_TURNSTILE_HOSTNAMES"] = ""

        self.temp_dir = tempfile.TemporaryDirectory()
        self.client = self.app.test_client()

    def tearDown(self):
        """Restore env variables and clean temporary files."""
        self.temp_dir.cleanup()

        if self.original_turnstile_site_key is None:
            os.environ.pop("CF_TURNSTILE_SITE_KEY", None)
        else:
            os.environ["CF_TURNSTILE_SITE_KEY"] = self.original_turnstile_site_key

        if self.original_turnstile_secret_key is None:
            os.environ.pop("CF_TURNSTILE_SECRET_KEY", None)
        else:
            os.environ["CF_TURNSTILE_SECRET_KEY"] = self.original_turnstile_secret_key

        if self.original_turnstile_hostnames is None:
            os.environ.pop("CF_TURNSTILE_HOSTNAMES", None)
        else:
            os.environ["CF_TURNSTILE_HOSTNAMES"] = self.original_turnstile_hostnames

    def _write_json(self, path, payload):
        """Persist a JSON payload to a temporary file."""
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def _set_auth_session(self, username="alice", roles=None):
        """Seed a valid technician session for route auth checks."""
        with self.client.session_transaction() as session:
            session["technician"] = username
            session["roles"] = roles or ["itsm_technician"]

    def test_blueprint_loggers_are_module_scoped(self):
        """Every blueprint should declare a module logger for production-safe output."""
        modules = [
            api_module,
            appid_module,
            changes_module,
            crm_module,
            hr_module,
            itsm_module,
            media_request_module,
            reports_module,
            serviceid_module,
        ]

        for module in modules:
            self.assertTrue(hasattr(module, "logger"))
            self.assertEqual(module.logger.name, module.__name__)

    def test_ticket_option_tooltips_describe_each_option(self):
        """Ticket category selects expose accessible descriptions for every option."""
        response = self.client.get("/")
        body = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn('title="1 person or inconvenient."', body)
        self.assertIn('title="3+ persons or major work degradation."', body)
        self.assertIn('title="Work stoppage."', body)
        self.assertIn('title="Best effort."', body)
        self.assertIn('title="Next business day."', body)
        self.assertIn('title="Same day support."', body)
        self.assertIn('title="Immediate support."', body)
        self.assertIn('title="Support, not broken or new."', body)
        self.assertIn('title="Support, routine work."', body)
        self.assertIn('title="Support, broken."', body)
        self.assertIn('title="Configuration state change."', body)
        self.assertIn('title="Permissions related request."', body)
        self.assertIn('aria-describedby="ticket-impact-tooltip"', body)
        self.assertIn('aria-describedby="ticket-urgency-tooltip"', body)
        self.assertIn('aria-describedby="request-type-tooltip"', body)
        self.assertIn('class="ticket-option-tooltip"', body)

    def test_appid_blueprint_has_standard_route_schema(self):
        """The AppID blueprint should expose the same CRUD-style route layout used across modules."""
        expected_routes = {
            "appid_module.appid_dashboard": ("/appid/", {"GET"}),
            "appid_module.submit_new": ("/appid/submit-new", {"GET", "POST"}),
            "appid_module.view_appid": ("/appid/<appid_uuid>", {"GET"}),
            "appid_module.edit_appid": ("/appid/<appid_uuid>/edit", {"GET", "POST"}),
            "appid_module.delete_appid": ("/appid/<appid_uuid>/delete", {"POST"}),
            "appid_module.export_appids": ("/appid/export", {"GET"}),
            "appid_module.import_appids": ("/appid/import", {"GET", "POST"}),
            "appid_module.search_appids": ("/appid/search", {"GET"}),
            "appid_module.bulk_update_appids": ("/appid/bulk-update", {"POST"}),
        }
        rules_by_endpoint = {
            rule.endpoint: rule
            for rule in self.app.url_map.iter_rules()
            if rule.endpoint.startswith("appid_module.")
        }

        self.assertEqual(set(rules_by_endpoint), set(expected_routes))
        for endpoint, (url_rule, methods) in expected_routes.items():
            rule = rules_by_endpoint[endpoint]
            self.assertEqual(rule.rule, url_rule)
            self.assertEqual(rule.methods - {"HEAD", "OPTIONS"}, methods)


class AppIdPlaceholderTests(BlueprintRouteTests):
    """Validate the AppID placeholder routes."""

    def test_appid_placeholder_routes_render_under_construction(self):
        """Every AppID placeholder route renders the page for technicians."""
        placeholder_requests = [
            ("get", "/appid/submit-new"),
            ("post", "/appid/submit-new"),
            ("get", "/appid/APP-1"),
            ("get", "/appid/APP-1/edit"),
            ("post", "/appid/APP-1/edit"),
            ("post", "/appid/APP-1/delete"),
            ("get", "/appid/export"),
            ("get", "/appid/import"),
            ("post", "/appid/import"),
            ("get", "/appid/search"),
            ("post", "/appid/bulk-update"),
        ]
        self._set_auth_session()
        with self.app.test_request_context():
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]
            expected_page = render_template(
                "under_construction.html", nav=build_console_nav("module:appid")
            )

        for method, url in placeholder_requests:
            with self.subTest(method=method, url=url):
                response = getattr(self.client, method)(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_data(as_text=True), expected_page)

    def test_appid_placeholder_routes_reject_wrong_methods(self):
        """Placeholder routes keep their original method restrictions."""
        self._set_auth_session()

        self.assertEqual(self.client.post("/appid/export").status_code, 405)
        self.assertEqual(self.client.get("/appid/APP-1/delete").status_code, 405)

    def test_appid_placeholder_routes_redirect_anonymous_users(self):
        """Unauthenticated users are sent to the login page."""
        for method, url in [("get", "/appid/submit-new"), ("get", "/appid/APP-1"),
                            ("post", "/appid/APP-1/delete"), ("get", "/appid/export"),
                            ("get", "/appid/search"), ("post", "/appid/bulk-update")]:
            with self.subTest(method=method, url=url):
                response = getattr(self.client, method)(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/login", response.headers["Location"])

    def test_appid_placeholder_routes_forbid_wrong_role(self):
        """Authenticated users without the technician role get a 403."""
        self._set_auth_session(roles=["employee"])

        for method, url in [("get", "/appid/submit-new"), ("get", "/appid/APP-1/edit"),
                            ("post", "/appid/APP-1/delete"), ("get", "/appid/import"),
                            ("get", "/appid/search"), ("post", "/appid/bulk-update")]:
            with self.subTest(method=method, url=url):
                self.assertEqual(getattr(self.client, method)(url).status_code, 403)


class FormActionConsistencyTests(BlueprintRouteTests):
    """Validate record form action controls use one native button pattern."""

    def _assert_cancel_action(self, response, form_id, destination):
        """Assert a Cancel button is owned by its separate GET form."""
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('class="form-actions record-actions"', body)
        self.assertIn(f'form="{form_id}" formnovalidate>Cancel</button>', body)
        self.assertIn(
            f'<form id="{form_id}" method="get" action="{destination}"></form>',
            body,
        )
        self.assertNotIn(">Cancel</a>", body)

    def test_record_forms_use_native_cancel_actions(self):
        """Record forms should use equal action controls and safe GET cancellation."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        hr_file = os.path.join(self.temp_dir.name, "hr.json")
        auth_file = os.path.join(self.temp_dir.name, "employees.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        customer = {
            "uuid": "customer-123",
            "customer_id": "CID-2026-0001",
            "first_name": "Alice",
            "last_name": "Customer",
            "email": "alice@example.com",
        }
        employee = {
            "uuid": "employee-123",
            "employee_id": "EMP-2026-0001",
            "first_name": "Bob",
            "last_name": "Employee",
            "email": "bob@example.com",
        }
        service = {
            "uuid": "service-123",
            "service_id": "SRV-2026-0001",
            "service_name": "Hosted Service",
        }
        self._write_json(customer_file, [customer])
        self._write_json(hr_file, [employee])
        self._write_json(auth_file, [])
        self._write_json(service_file, [service])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "hr_file": hr_file,
                "employee_auth_file": auth_file,
                "serviceid_file": service_file,
            }
        }

        self._set_auth_session()
        cancel_cases = [
            ("/crm/submit-new", "customer-cancel-form", "/crm/"),
            (
                "/crm/customer/customer-123/edit",
                "customer-cancel-form",
                "/crm/profile/customer-123",
            ),
            ("/serviceid/submit-new", "service-cancel-form", "/serviceid/"),
            (
                "/serviceid/edit/service-123",
                "service-cancel-form",
                "/serviceid/profile/service-123",
            ),
            (
                "/serviceid/import/csv",
                "service-import-cancel-form",
                "/serviceid/",
            ),
            ("/changes/submit-new", "change-cancel-form", "/changes/"),
        ]
        for path, form_id, destination in cancel_cases:
            with self.subTest(path=path):
                self._assert_cancel_action(
                    self.client.get(path),
                    form_id,
                    destination,
                )

        self._set_auth_session(username="hradmin", roles=["hr_technician"])
        self._assert_cancel_action(
            self.client.get("/hr/employee/submit-new"),
            "employee-cancel-form",
            "/hr/",
        )
        self._assert_cancel_action(
            self.client.get("/hr/employee/employee-123/edit"),
            "employee-cancel-form",
            "/hr/employee/employee-123",
        )


class ApiBlueprintTests(BlueprintRouteTests):
    """Validate the public API ingress endpoints."""

    def _tailscale_signature(self, raw_body, secret):
        """Build a Tailscale-style HMAC signature for a test request."""
        timestamp = "1700000000"
        string_to_sign = timestamp.encode("utf-8") + b"." + raw_body
        signature = hmac.new(
            secret.encode("utf-8"),
            string_to_sign,
            hashlib.sha256,
        ).hexdigest()
        return f"t={timestamp},v1={signature}"

    def test_status_route(self):
        """The status endpoint should report the app as active."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"tickets_file": ticket_file}}

        response = self.client.get("/api/status")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["is_GoobyDesk"])

    def test_tailscale_webhook_valid_signature_creates_ticket(self):
        """A valid Tailscale signature should preserve successful ingestion."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        secret = "test-tailscale-webhook-secret"
        raw_body = json.dumps([{
            "timestamp": "2026-12-11T20:00:00Z",
            "version": 1,
            "type": "test",
            "tailnet": "example.ts.net",
            "message": "Webhook test",
            "data": None,
        }]).encode("utf-8")
        signature = self._tailscale_signature(raw_body, secret)
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {"tickets_file": ticket_file},
            "email": {"tailscale_notify_email": "tailscale@example.org"},
        }

        with patch.dict(os.environ, {"TAILSCALE_WEBHOOK_KEY": secret}), patch(
            "blueprints.api_module.send_ticket_notifications",
        ):
            response = self.client.post(
                "/api/tailscale",
                data=raw_body,
                content_type="application/json",
                headers={"Tailscale-Webhook-Signature": signature},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "success")
        with open(ticket_file, "r", encoding="utf-8") as handle:
            tickets = json.load(handle)
        self.assertEqual(len(tickets), 1)
        self.assertEqual(tickets[0]["requestor_name"], "Tailscale")

    def test_tailscale_webhook_missing_signature_creates_no_ticket(self):
        """A Tailscale request without a signature should be rejected."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {"tickets_file": ticket_file},
            "email": {"tailscale_notify_email": "tailscale@example.org"},
        }

        with patch.dict(
            os.environ,
            {"TAILSCALE_WEBHOOK_KEY": "test-tailscale-webhook-secret"},
        ), self.assertLogs("blueprints.api_module", level="WARNING") as captured_logs:
            response = self.client.post(
                "/api/tailscale",
                json=[{"type": "test"}],
            )

        self.assertEqual(response.status_code, 401)
        with open(ticket_file, "r", encoding="utf-8") as handle:
            tickets = json.load(handle)
        self.assertEqual(tickets, [])
        log_output = "\n".join(captured_logs.output)
        self.assertNotIn("test-tailscale-webhook-secret", log_output)

    def test_tailscale_webhook_invalid_signature_creates_no_ticket(self):
        """A Tailscale request with an invalid signature should be rejected."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        raw_body = json.dumps([{"type": "test"}]).encode("utf-8")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {"tickets_file": ticket_file},
            "email": {"tailscale_notify_email": "tailscale@example.org"},
        }

        with patch.dict(
            os.environ,
            {"TAILSCALE_WEBHOOK_KEY": "test-tailscale-webhook-secret"},
        ), self.assertLogs("blueprints.api_module", level="WARNING") as captured_logs:
            response = self.client.post(
                "/api/tailscale",
                data=raw_body,
                content_type="application/json",
                headers={"Tailscale-Webhook-Signature": "t=1700000000,v1=invalid"},
            )

        self.assertEqual(response.status_code, 401)
        with open(ticket_file, "r", encoding="utf-8") as handle:
            tickets = json.load(handle)
        self.assertEqual(tickets, [])
        log_output = "\n".join(captured_logs.output)
        self.assertNotIn("test-tailscale-webhook-secret", log_output)

    def test_tailscale_webhook_unset_secret_creates_no_ticket(self):
        """An unset Tailscale webhook secret should fail closed."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        raw_body = json.dumps([{"type": "test"}]).encode("utf-8")
        signature = self._tailscale_signature(raw_body, "")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {"tickets_file": ticket_file},
            "email": {"tailscale_notify_email": "tailscale@example.org"},
        }

        with patch.dict(os.environ, {"TAILSCALE_WEBHOOK_KEY": ""}):
            response = self.client.post(
                "/api/tailscale",
                data=raw_body,
                content_type="application/json",
                headers={"Tailscale-Webhook-Signature": signature},
            )

        self.assertEqual(response.status_code, 401)
        with open(ticket_file, "r", encoding="utf-8") as handle:
            tickets = json.load(handle)
        self.assertEqual(tickets, [])

    def test_tailscale_webhook_valid_signature_malformed_payload_creates_no_ticket(self):
        """A valid signature with malformed JSON should return a client error."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        secret = "test-tailscale-webhook-secret"
        raw_body = b"{not-json"
        signature = self._tailscale_signature(raw_body, secret)
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {"tickets_file": ticket_file},
            "email": {"tailscale_notify_email": "tailscale@example.org"},
        }

        with patch.dict(os.environ, {"TAILSCALE_WEBHOOK_KEY": secret}):
            response = self.client.post(
                "/api/tailscale",
                data=raw_body,
                content_type="application/json",
                headers={"Tailscale-Webhook-Signature": signature},
            )

        self.assertEqual(response.status_code, 400)
        with open(ticket_file, "r", encoding="utf-8") as handle:
            tickets = json.load(handle)
        self.assertEqual(tickets, [])

    def test_tailscale_webhook_valid_signature_empty_payload_creates_no_ticket(self):
        """A valid signature with an empty payload should return a client error."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        secret = "test-tailscale-webhook-secret"
        raw_body = b""
        signature = self._tailscale_signature(raw_body, secret)
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {"tickets_file": ticket_file},
            "email": {"tailscale_notify_email": "tailscale@example.org"},
        }

        with patch.dict(os.environ, {"TAILSCALE_WEBHOOK_KEY": secret}):
            response = self.client.post(
                "/api/tailscale",
                data=raw_body,
                content_type="application/json",
                headers={"Tailscale-Webhook-Signature": signature},
            )

        self.assertEqual(response.status_code, 400)
        with open(ticket_file, "r", encoding="utf-8") as handle:
            tickets = json.load(handle)
        self.assertEqual(tickets, [])

    def test_uptime_kuma_webhook_creates_ticket(self):
        """A tracked Uptime Kuma alert should create an incident ticket."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"tickets_file": ticket_file}}

        with patch.dict(os.environ, {"UPTIME_KUMA_WEBHOOK_KEY": "kuma-secret"}):
            response = self.client.post(
                "/api/uptime-kuma",
                headers={"Authorization": "Bearer kuma-secret"},
                json={
                    "monitor": {"name": "Primary Web", "url": "https://example.com"},
                    "heartbeat": {"status": 0, "msg": "Service is down"},
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "success")
        with open(ticket_file, "r", encoding="utf-8") as handle:
            tickets = json.load(handle)
        self.assertEqual(len(tickets), 1)
        self.assertIn("Uptime Kuma Alert - Primary Web", tickets[0]["ticket_subject"])


    def _post_and_load_ticket(self, url, headers, payload=None, data=None):
        """Post a webhook request and return (response, stored tickets)."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        request_kwargs = {"json": payload} if payload is not None else {
            "data": data, "content_type": "application/json"}
        with patch("blueprints.api_module.send_ticket_notifications") as notify:
            response = self.client.post(url, headers=headers, **request_kwargs)
        with open(ticket_file, "r", encoding="utf-8") as handle:
            tickets = json.load(handle)
        return response, tickets, notify

    def test_uptime_kuma_webhook_stores_expected_ticket_fields(self):
        """Uptime Kuma DOWN and PENDING alerts store the documented fields and notify."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"tickets_file": ticket_file}}
        payload = {"monitor": {"name": "Primary Web"}, "heartbeat": {"status": 2}}

        with patch.dict(os.environ, {"UPTIME_KUMA_WEBHOOK_KEY": "kuma-secret"}):
            response, tickets, notify = self._post_and_load_ticket(
                "/api/uptime-kuma", {"Authorization": "Bearer kuma-secret"}, payload
            )

        self.assertEqual(response.get_json(), {"status": "success", "ticket": tickets[0]["ticket_number"]})
        ticket = tickets[0]
        self.assertEqual(ticket["requestor_name"], "Uptime Kuma")
        self.assertEqual(ticket["requestor_email"], "noreply@uptimekuma.example.org")
        self.assertEqual(ticket["ticket_subject"], "Uptime Kuma Alert - Primary Web is PENDING")
        self.assertEqual(json.loads(ticket["ticket_body"]), payload)
        self.assertTrue(ticket["ticket_body"].startswith(("{\n    ", "[\n    ")))
        self.assertEqual(
            (ticket["request_type"], ticket["ticket_impact"], ticket["ticket_urgency"]),
            ("Incident", "Medium", "Medium"),
        )
        self.assertEqual((ticket["ticket_status"], ticket["ticket_notes"]), ("Open", []))
        self.assertRegex(ticket["submission_date"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        notify.assert_called_once_with(ticket["ticket_number"], ticket["ticket_subject"], "Open")

    def test_uptime_kuma_down_is_high_and_up_is_ignored(self):
        """DOWN is High/High; UP creates no ticket and sends no notification."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"tickets_file": ticket_file}}
        headers = {"Authorization": "Bearer kuma-secret"}

        with patch.dict(os.environ, {"UPTIME_KUMA_WEBHOOK_KEY": "kuma-secret"}):
            ignored, _, ignored_notify = self._post_and_load_ticket(
                "/api/uptime-kuma", headers, {"monitor": {"name": "A"}, "heartbeat": {"status": 1}}
            )
            down, tickets, _ = self._post_and_load_ticket(
                "/api/uptime-kuma", headers, {"monitor": {"name": "A"}, "heartbeat": {"status": 0}}
            )

        self.assertEqual(ignored.get_json(), {"status": "ignored", "reason": "status UP not tracked"})
        ignored_notify.assert_not_called()
        self.assertEqual(len(tickets), 1)
        self.assertEqual((tickets[0]["ticket_impact"], tickets[0]["ticket_urgency"]), ("High", "High"))
        self.assertEqual(down.status_code, 200)

    def test_librenms_webhook_stores_expected_ticket_fields(self):
        """A LibreNMS trigger stores the documented fields; recovery is ignored."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {"tickets_file": ticket_file},
            "email": {"librenms_notify_email": "nms@example.org"},
        }
        headers = {"Authorization": "Bearer nms-secret"}
        payload = {"state": 1, "hostname": "core-sw", "title": "Port down", "severity": "Critical"}

        with patch.dict(os.environ, {"LIBRENMS_WEBHOOK_KEY": "nms-secret"}):
            response, tickets, notify = self._post_and_load_ticket("/api/librenms", headers, payload)
            recovery = self.client.post("/api/librenms", headers=headers, json={"state": 0})

        ticket = tickets[0]
        self.assertEqual(response.get_json(), {"status": "success", "ticket": ticket["ticket_number"]})
        self.assertEqual(ticket["requestor_name"], "LibreNMS")
        self.assertEqual(ticket["requestor_email"], "nms@example.org")
        self.assertEqual(ticket["ticket_subject"], "LibreNMS Alert - core-sw: Port down")
        self.assertEqual(json.loads(ticket["ticket_body"]), payload)
        self.assertTrue(ticket["ticket_body"].startswith(("{\n    ", "[\n    ")))
        self.assertEqual(
            (ticket["request_type"], ticket["ticket_impact"], ticket["ticket_urgency"]),
            ("Incident", "High", "High"),
        )
        self.assertEqual((ticket["ticket_status"], ticket["ticket_notes"]), ("Open", []))
        notify.assert_called_once_with(ticket["ticket_number"], ticket["ticket_subject"], "Open")
        self.assertEqual(recovery.get_json(), {"status": "ignored", "reason": "state 0 not tracked"})

    def test_librenms_non_critical_severity_is_medium(self):
        """Non-critical LibreNMS alerts use Medium impact and urgency."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"tickets_file": ticket_file}}

        with patch.dict(os.environ, {"LIBRENMS_WEBHOOK_KEY": "nms-secret"}):
            _, tickets, _ = self._post_and_load_ticket(
                "/api/librenms", {"Authorization": "Bearer nms-secret"},
                {"state": 1, "hostname": "edge", "severity": "warning"},
            )

        self.assertEqual(tickets[0]["ticket_subject"], "LibreNMS Alert - edge: LibreNMS Alert")
        self.assertIsNone(tickets[0]["requestor_email"])
        self.assertEqual((tickets[0]["ticket_impact"], tickets[0]["ticket_urgency"]), ("Medium", "Medium"))

    def test_tailscale_webhook_stores_expected_ticket_fields(self):
        """A signed Tailscale webhook stores the documented fields and notifies."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        secret = "test-tailscale-webhook-secret"
        payload = [{"type": "test", "message": "Webhook test"}]
        raw_body = json.dumps(payload).encode("utf-8")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {"tickets_file": ticket_file},
            "email": {"tailscale_notify_email": "tailscale@example.org"},
        }

        with patch.dict(os.environ, {"TAILSCALE_WEBHOOK_KEY": secret}):
            response, tickets, notify = self._post_and_load_ticket(
                "/api/tailscale",
                {"Tailscale-Webhook-Signature": self._tailscale_signature(raw_body, secret)},
                data=raw_body,
            )

        ticket = tickets[0]
        self.assertEqual(response.get_json(), {"status": "success", "ticket": ticket["ticket_number"]})
        self.assertEqual(ticket["requestor_name"], "Tailscale")
        self.assertEqual(ticket["requestor_email"], "tailscale@example.org")
        self.assertEqual(ticket["ticket_subject"], "Tailscale Notification")
        self.assertEqual(json.loads(ticket["ticket_body"]), payload)
        self.assertTrue(ticket["ticket_body"].startswith(("{\n    ", "[\n    ")))
        self.assertEqual(
            (ticket["request_type"], ticket["ticket_impact"], ticket["ticket_urgency"]),
            ("Change", "Medium", "Medium"),
        )
        self.assertEqual((ticket["ticket_status"], ticket["ticket_notes"]), ("Open", []))
        notify.assert_called_once_with(ticket["ticket_number"], "Tailscale Notification", "Open")


class ChangesBlueprintTests(BlueprintRouteTests):
    """Validate the change-management blueprint and request flow."""

    def test_dashboard_and_submit_new_change(self):
        """The dashboard renders and a valid change submission persists."""
        change_file = os.path.join(self.temp_dir.name, "changes.json")
        self._write_json(change_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"changes_file": change_file}}
        self._set_auth_session()

        dashboard_response = self.client.get("/changes/")
        self.assertEqual(dashboard_response.status_code, 200)
        with self.client.session_transaction() as session:
            csrf_token = session["change_csrf_token"] = "test-csrf-token"

        create_response = self.client.post(
            "/changes/submit-new",
            data={
                "csrf_token": csrf_token,
                "change_short_description": "Patch firewall rules",
                "change_description": "Allow new VPN access.",
                "implement_plan": "Apply config and verify connectivity.",
                "test_accept_plan": "Ping the VPN gateway.",
                "rollback_plan": "Revert the firewall baseline.",
                "planned_start_timestamp": "2025-01-15T09:00",
                "planned_end_timestamp": "2025-01-15T10:00",
                "change_risk": "medium",
            },
        )

        self.assertEqual(create_response.status_code, 302)
        with open(change_file, "r", encoding="utf-8") as handle:
            change_records = json.load(handle)
        self.assertEqual(len(change_records), 1)
        self.assertEqual(change_records[0]["change_short_description"], "Patch firewall rules")
        self.assertEqual(change_records[0]["change_status"], "submitted")

class CrmBlueprintTests(BlueprintRouteTests):
    """Validate the CRM customer dashboard and creation workflow."""

    def test_crm_dashboard_and_customer_creation(self):
        """The CRM dashboard loads and valid customer creation persists."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        self._write_json(customer_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"customers_file": customer_file}}
        self._set_auth_session()

        dashboard_response = self.client.get("/crm/")
        self.assertEqual(dashboard_response.status_code, 200)

        create_response = self.client.post(
            "/crm/submit-new",
            data={
                "first_name": "Steve",
                "last_name": "Customer",
                "email": "steve@example.com",
                "status": "active",
                "country": "United States",
                "timezone": "UTC",
            },
        )

        self.assertEqual(create_response.status_code, 302)
        with open(customer_file, "r", encoding="utf-8") as handle:
            customers = json.load(handle)
        self.assertEqual(len(customers), 1)
        self.assertEqual(customers[0]["first_name"], "Steve")
        self.assertEqual(customers[0]["last_name"], "Customer")

    def test_crm_customer_delete_unlinks_services(self):
        """Deleting a customer keeps linked services and marks them terminated."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(
            customer_file,
            [
                {
                    "uuid": "customer-123",
                    "customer_id": "CID-2026-0001",
                    "first_name": "Steve",
                    "last_name": "Customer",
                    "services": ["SRV-2026-0001"],
                }
            ],
        )
        self._write_json(
            service_file,
            [
                {
                    "uuid": "service-123",
                    "service_id": "SRV-2026-0001",
                    "service_name": "Test Service",
                    "customer_uuid": "customer-123",
                }
            ],
        )
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        response = self.client.post("/crm/customer/customer-123/delete")

        self.assertEqual(response.status_code, 302)
        with open(customer_file, "r", encoding="utf-8") as handle:
            customers = json.load(handle)
        with open(service_file, "r", encoding="utf-8") as handle:
            services = json.load(handle)
        self.assertEqual(customers, [])
        self.assertEqual(len(services), 1)
        self.assertEqual(services[0]["customer_uuid"], "")
        self.assertEqual(services[0]["service_status"], "unknown")
        self.assertEqual(services[0]["provisioning_status"], "terminated")
        self.assertTrue(services[0]["service_terminated_timestamp"])

    def test_crm_export_csv(self):
        """The CRM export endpoint should return a CSV download for all customers."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        self._write_json(
            customer_file,
            [
                {
                    "customer_id": "CID-2026-0001",
                    "first_name": "Steve",
                    "last_name": "Customer",
                    "email": "steve@example.com",
                    "status": "active",
                    "country": "United States",
                    "timezone": "UTC",
                }
            ],
        )
        self.app.config["LOADED_CONFIG"] = {"core": {"customers_file": customer_file}}
        self._set_auth_session()

        response = self.client.get("/crm/export/csv")

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.headers.get("Content-Type", ""))
        self.assertIn("attachment; filename=customers_", response.headers.get("Content-Disposition", ""))
        self.assertIn("Steve", response.get_data(as_text=True))


class HrBlueprintTests(BlueprintRouteTests):
    """Validate HR employee dashboard and new-employee provisioning."""

    def test_hr_profile_and_form_sections_render(self):
        """The rebuilt HR profile and form pages should render their planned sections."""
        hr_file = os.path.join(self.temp_dir.name, "hr.json")
        auth_file = os.path.join(self.temp_dir.name, "employees.json")
        self._write_json(
            hr_file,
            [
                {
                    "uuid": "employee-123",
                    "employee_id": "EMP-2026-0001",
                    "first_name": "Bob",
                    "last_name": "Employee",
                    "preferred_name": "Bob",
                    "email": "bob@example.org",
                    "phone": "555-0100",
                    "timezone": "UTC",
                    "employment": {
                        "hire_date": "2026-01-02",
                        "termination_date": None,
                        "status": "active",
                        "rehire_eligible": True,
                        "title": "Systems Engineer",
                        "business_unit": "IT",
                        "department": "Support",
                        "reports_to": "Jane Manager",
                        "employment_type": "full_time",
                        "compensation_type": "salary",
                        "salary": 90000,
                        "hourly_rate": None,
                        "pay_frequency": "biweekly",
                        "direct_deposit_info": None,
                        "salary_exempt": True,
                        "bonus_eligible": False,
                        "bonus_rate": 0.0,
                        "pto_available_hours": 40,
                        "pto_used_hours": 0,
                    },
                    "address": {
                        "street": "1 Main St",
                        "street_2": "Suite 2",
                        "city": "Austin",
                        "state": "TX",
                        "postal_code": "78701",
                        "country": "United States",
                    },
                    "contact_preferences": {
                        "preferred_contact": "email",
                        "maintenance_notifications": True,
                    },
                    "emergency_contact": {
                        "name": "Jane Employee",
                        "relationship": "Spouse",
                        "phone": "555-0199",
                    },
                    "minecraft": {"username": "bobmc"},
                    "discord": {"username": "bob#1234"},
                    "certifications": ["A+"],
                    "skills": ["Troubleshooting"],
                    "audit": {
                        "creation_source": "auth_web",
                        "last_modified": "2026-01-03T00:00:00Z",
                        "last_modified_by": "hradmin",
                    },
                    "created": "2026-01-02T00:00:00Z",
                    "updated": "2026-01-03T00:00:00Z",
                }
            ],
        )
        self._write_json(auth_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "hr_file": hr_file,
                "employee_auth_file": auth_file,
            }
        }
        self._set_auth_session(username="hradmin", roles=["hr_technician"])

        profile_response = self.client.get("/hr/employee/employee-123")
        self.assertEqual(profile_response.status_code, 200)
        profile_text = profile_response.get_data(as_text=True)
        self.assertIn("Employee Overview", profile_text)
        self.assertIn("Record Audit", profile_text)

        form_response = self.client.get("/hr/employee/submit-new")
        self.assertEqual(form_response.status_code, 200)
        form_text = form_response.get_data(as_text=True)
        self.assertIn("Employee Overview", form_text)
        self.assertIn("Contact Details", form_text)
        self.assertIn("Compensation", form_text)

    def test_hr_dashboard_and_employee_creation(self):
        """The HR dashboard renders and a valid employee record is saved."""
        hr_file = os.path.join(self.temp_dir.name, "hr.json")
        auth_file = os.path.join(self.temp_dir.name, "employees.json")
        self._write_json(hr_file, [])
        self._write_json(auth_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "hr_file": hr_file,
                "employee_auth_file": auth_file,
            }
        }
        self._set_auth_session(username="hradmin", roles=["hr_technician"])

        dashboard_response = self.client.get("/hr/")
        self.assertEqual(dashboard_response.status_code, 200)

        create_response = self.client.post(
            "/hr/employee/submit-new",
            data={
                "first_name": "Bob",
                "last_name": "Employee",
                "email": "bob@example.org",
                "title": "Systems Engineer",
                "department": "IT",
                "role": "itsm_technician",
                "assignment_queue": "support",
            },
        )

        self.assertEqual(create_response.status_code, 200)
        with open(hr_file, "r", encoding="utf-8") as handle:
            employees = json.load(handle)
        self.assertEqual(len(employees), 1)
        self.assertEqual(employees[0]["first_name"], "Bob")

    def test_hr_employee_delete_removes_auth_record(self):
        """Deleting an employee removes the HR and auth records."""
        hr_file = os.path.join(self.temp_dir.name, "hr.json")
        auth_file = os.path.join(self.temp_dir.name, "employees.json")
        self._write_json(
            hr_file,
            [
                {
                    "uuid": "employee-123",
                    "employee_id": "EMP-2026-0001",
                    "first_name": "Bob",
                    "last_name": "Employee",
                    "email": "bob@example.org",
                }
            ],
        )
        self._write_json(
            auth_file,
            [
                {
                    "uuid": "employee-123",
                    "auth_username": "bob",
                    "roles": ["hr_technician"],
                }
            ],
        )
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "hr_file": hr_file,
                "employee_auth_file": auth_file,
                "api_keys_file": os.path.join(self.temp_dir.name, "api_keys.json"),
            }
        }
        self._set_auth_session(username="hradmin", roles=["hr_technician"])

        response = self.client.post("/hr/employee/employee-123/delete")

        self.assertEqual(response.status_code, 302)
        with open(hr_file, "r", encoding="utf-8") as handle:
            employees = json.load(handle)
        with open(auth_file, "r", encoding="utf-8") as handle:
            auth_employees = json.load(handle)
        self.assertEqual(employees, [])
        self.assertEqual(auth_employees, [])

    def test_hr_export_csv(self):
        """The HR export endpoint should return a CSV download for all employees."""
        hr_file = os.path.join(self.temp_dir.name, "hr.json")
        auth_file = os.path.join(self.temp_dir.name, "employees.json")
        self._write_json(
            hr_file,
            [
                {
                    "employee_id": "EMP-2026-1234",
                    "uuid": "employee-123",
                    "first_name": "Bob",
                    "last_name": "Employee",
                    "email": "bob@example.org",
                    "employment": {"status": "active"},
                }
            ],
        )
        self._write_json(auth_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "hr_file": hr_file,
                "employee_auth_file": auth_file,
            }
        }
        self._set_auth_session(username="hradmin", roles=["hr_technician"])

        response = self.client.get("/hr/export/csv")

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.headers.get("Content-Type", ""))
        self.assertIn("attachment; filename=employees_", response.headers.get("Content-Disposition", ""))
        self.assertIn("Bob", response.get_data(as_text=True))

class ItsmBlueprintTests(BlueprintRouteTests):
    """Validate the ITSM ticket queues and assignment workflows."""

    def test_ticket_queue_routes_and_assign_to_me(self):
        """Queue views and assignment updates should reflect the active technician."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self._write_json(
            ticket_file,
            [
                {
                    "ticket_number": "TKT-2025-0001",
                    "ticket_subject": "Printer offline",
                    "ticket_status": "open",
                    "ticket_queue": "support",
                    "assigned_to": "bob",
                }
            ],
        )
        self.app.config["LOADED_CONFIG"] = {"core": {"tickets_file": ticket_file}}
        self._set_auth_session()

        support_response = self.client.get("/itsm/queue/support")
        self.assertEqual(support_response.status_code, 200)

        assign_response = self.client.post("/itsm/ticket/TKT-2025-0001/assign_to_me")
        self.assertEqual(assign_response.status_code, 200)
        with open(ticket_file, "r", encoding="utf-8") as handle:
            tickets = json.load(handle)
        self.assertEqual(tickets[0]["assigned_to"], "alice")

class MediaRequestBlueprintTests(BlueprintRouteTests):
    """Validate public media request ticket creation."""

    def test_media_request_sends_notification_only_when_created(self):
        """A saved media request alerts once; a rejected one does not."""
        tickets_file = os.path.join(self.temp_dir.name, "media_tickets.json")
        self._write_json(tickets_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"tickets_file": tickets_file}}
        form = {"requestor_name": "Alex Doe", "media_type": "Movie", "ticket_body": "Please add this film."}

        with patch.object(media_request_module, "verify_turnstile_token", return_value=True), \
                patch.object(media_request_module, "send_ticket_notifications") as notify:
            self.client.post("/media-request/", data={**form, "ticket_body": ""})
            notify.assert_not_called()
            response = self.client.post("/media-request/", data=form)

        self.assertIn(b"Your media request has been logged", response.data)
        with open(tickets_file, encoding="utf-8") as ticket_handle:
            ticket = json.load(ticket_handle)[0]
        notify.assert_called_once_with(ticket["ticket_number"], "Media Request - Movie", "Open")

    def test_every_offered_media_type_is_kept(self):
        """Each type offered by the form should be stored as chosen."""
        tickets_file = os.path.join(self.temp_dir.name, "media_types.json")
        self._write_json(tickets_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"tickets_file": tickets_file}}
        page = self.client.get("/media-request/").get_data(as_text=True)

        for media_type in ("TV Show", "Movie", "Audio", "Other"):
            with self.subTest(media_type=media_type):
                self.assertIn(media_type, page)
                self.client.post("/media-request/", data={
                    "requestor_name": "Alex Doe", "media_type": media_type, "ticket_body": "Please add this."})
                with open(tickets_file, encoding="utf-8") as ticket_handle:
                    ticket = json.load(ticket_handle)[-1]
                self.assertEqual(ticket["request_type"], media_type)

    def test_media_request_form_and_submission(self):
        """A valid media request form should persist a ticket and render success."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self._write_json(ticket_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"tickets_file": ticket_file}}

        get_response = self.client.get("/media-request/")
        self.assertEqual(get_response.status_code, 200)

        post_response = self.client.post(
            "/media-request/",
            data={
                "requestor_name": "Alice Example",
                "media_type": "Movie",
                "ticket_body": "Please add this movie to the catalog.",
                "imdb_link": "https://www.imdb.com/title/tt0111161/",
            },
        )

        self.assertEqual(post_response.status_code, 200)
        self.assertIn(b"Your media request has been logged", post_response.data)
        with open(ticket_file, "r", encoding="utf-8") as handle:
            tickets = json.load(handle)
        self.assertEqual(len(tickets), 1)
        self.assertEqual(tickets[0]["requestor_name"], "Alice Example")

class ReportsBlueprintTests(BlueprintRouteTests):
    """Validate the reporting dashboard and CSV export actions."""

    def test_reports_dashboard_and_csv_export(self):
        """The reports page and export endpoint should load successfully."""
        ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        change_file = os.path.join(self.temp_dir.name, "changes.json")
        self._write_json(
            ticket_file,
            [
                {
                    "ticket_number": "TKT-2025-0001",
                    "ticket_subject": "Printer offline",
                    "ticket_status": "Open",
                    "submission_date": "2025-01-01 00:00:00",
                    "ticket_source": "web",
                    "ticket_queue": "support",
                    "closure_date": None,
                }
            ],
        )
        self._write_json(change_file, [])
        self.app.config["LOADED_CONFIG"] = {"core": {"tickets_file": ticket_file, "changes_file": change_file}}
        self._set_auth_session()

        dashboard_response = self.client.get("/reports/dashboard")
        self.assertEqual(dashboard_response.status_code, 200)

        export_response = self.client.get("/reports/export/csv")
        self.assertEqual(export_response.status_code, 200)
        self.assertIn("text/csv", export_response.headers.get("Content-Type", ""))


class ServiceIdBlueprintTests(BlueprintRouteTests):
    """Validate the service dashboard and creation flow."""

    def test_service_dashboard_and_creation(self):
        """The service dashboard loads and a valid service record is saved."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(
            customer_file,
            [{
                "uuid": "customer-123",
                "customer_id": "CID-2026-0001",
                "first_name": "Alice",
                "last_name": "Customer",
                "services": [],
            }],
        )
        self._write_json(service_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        dashboard_response = self.client.get("/serviceid/")
        self.assertEqual(dashboard_response.status_code, 200)
        # The menu links to the AppID module; the page content must not.
        dashboard_content = dashboard_response.get_data(as_text=True).split("<main", 1)[1]
        self.assertNotIn("APPID", dashboard_content.upper())

        form_response = self.client.get("/serviceid/submit-new")
        self.assertIn('Service IPv4</label>', form_response.get_data(as_text=True))
        self.assertIn('name="service_ipv6"', form_response.get_data(as_text=True))

        create_response = self.client.post(
            "/serviceid/submit-new",
            data={
                "service_name": "Test Service",
                "customer_id": "CID-2026-0001",
                "customer_uuid": "customer-123",
                "allocated_cpu_cores": "2",
                "allocated_disk_gb": "20",
                "allocated_ram_mb": "4096",
                "player_limit": "10",
                "service_status": "provisioning",
                "provisioning_status": "pending",
                "service_ip": "192.0.2.10",
                "service_ipv6": "2001:db8::10",
            },
        )

        self.assertEqual(create_response.status_code, 302)
        with open(service_file, "r", encoding="utf-8") as handle:
            services = json.load(handle)
        self.assertEqual(len(services), 1)
        self.assertEqual(services[0]["schema_version"], 2)
        self.assertEqual(services[0]["service_name"], "Test Service")
        self.assertEqual(services[0]["service_ip"], "192.0.2.10")
        self.assertEqual(services[0]["service_ipv6"], "2001:db8::10")
        self.assertEqual(services[0]["service_status"], "unknown")
        self.assertEqual(services[0]["provisioning_status"], "pending")
        self.assertEqual(
            services[0]["app_profile"]["profile"],
            "minecraft",
        )
        self.assertEqual(
            services[0]["app_profile"]["fields"]["player_limit"],
            10,
        )
        dashboard_response = self.client.get("/serviceid/")
        dashboard_body = dashboard_response.get_data(as_text=True)
        self.assertIn("ServiceID SRV-", dashboard_body)
        self.assertIn("flash success", dashboard_body)

        profile_response = self.client.get(f"/serviceid/profile/{services[0]['uuid']}")
        self.assertIn("<dt>Service IPv4</dt><dd>192.0.2.10</dd>", profile_response.get_data(as_text=True))
        self.assertIn("<dt>Service IPv6</dt><dd>2001:db8::10</dd>", profile_response.get_data(as_text=True))

    def test_service_csv_import(self):
        """The CSV import endpoint should create service records from uploaded rows."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(
            customer_file,
            [{
                "uuid": "customer-123",
                "customer_id": "CID-2026-0001",
                "first_name": "Alice",
                "last_name": "Customer",
                "services": [],
            }],
        )
        self._write_json(service_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        csv_payload = io.BytesIO(
            (
                "service_name,customer_id,service_type,service_status,provisioning_status,allocated_cpu_cores,allocated_ram_mb,allocated_disk_gb,allocated_ports,service_ip,service_ipv6\n"
                "Imported Service,CID-2026-0001,web_server,active,provisioned,4,8192,120,\"25565,25575\",192.0.2.10,2001:db8::10\n"
            ).encode("utf-8")
        )

        response = self.client.post(
            "/serviceid/import/csv",
            data={"csv_file": (csv_payload, "service_import.csv")},
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 200)
        with open(service_file, "r", encoding="utf-8") as handle:
            services = json.load(handle)
        self.assertEqual(len(services), 1)
        self.assertEqual(services[0]["service_name"], "Imported Service")
        self.assertEqual(services[0]["customer_uuid"], "customer-123")
        self.assertEqual(services[0]["allocated_ports"], [25565, 25575])
        self.assertEqual(services[0]["service_ip"], "192.0.2.10")
        self.assertEqual(services[0]["service_ipv6"], "2001:db8::10")

    def test_service_form_rejects_invalid_values_without_writing(self):
        """Malformed form values return 400 and leave storage unchanged."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(customer_file, [])
        self._write_json(service_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        response = self.client.post(
            "/serviceid/submit-new",
            data={
                "service_name": "Broken Service",
                "service_ip": "999.0.0.1",
                "allocated_ports": "70000",
                "homepage_url": "javascript:alert(1)",
                "service_status": "unrecognized",
            },
        )

        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True)
        self.assertIn("service_ip", body)
        self.assertIn("allocated_ports", body)
        self.assertIn("homepage_url", body)
        self.assertIn("service_status", body)
        self.assertIn('class="alert alert--danger"', body)
        self.assertIn('name="service_name" value="Broken Service"', body)
        self.assertIn('name="service_ip" value="999.0.0.1"', body)
        self.assertIn("text-danger field-error", body)
        self.assertNotIn("alert--success", body)
        self.assertNotIn("flash success", body)
        with open(service_file, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), [])

    def test_service_form_rejects_missing_required_value(self):
        """A missing required field shows a danger banner and retains entered values."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(customer_file, [])
        self._write_json(service_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        response = self.client.post(
            "/serviceid/submit-new",
            data={"service_ip": "192.0.2.10"},
        )

        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True)
        self.assertIn('class="alert alert--danger"', body)
        self.assertIn("Service Name is required.", body)
        self.assertIn('name="service_ip" value="192.0.2.10"', body)
        self.assertNotIn("alert--success", body)
        self.assertNotIn("flash success", body)
        with open(service_file, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), [])

    def test_service_create_save_failure_shows_unsuccessful_feedback(self):
        """A storage failure shows a retained form and red banner on create."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(customer_file, [])
        self._write_json(service_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        with patch.object(
            ServiceIdStore,
            "save_all",
            side_effect=OSError("disk unavailable"),
        ):
            response = self.client.post(
                "/serviceid/submit-new",
                data={
                    "service_name": "Unsaved Service",
                    "service_ip": "192.0.2.11",
                },
            )

        self.assertEqual(response.status_code, 503)
        body = response.get_data(as_text=True)
        self.assertIn('class="alert alert--danger"', body)
        self.assertIn("The ServiceID record could not be saved.", body)
        self.assertIn('name="service_name" value="Unsaved Service"', body)
        self.assertIn('name="service_ip" value="192.0.2.11"', body)
        self.assertNotIn("alert--success", body)
        self.assertNotIn("flash success", body)
        with open(service_file, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), [])

    def test_service_create_link_sync_failure_rolls_back_record(self):
        """A customer-link failure rolls back creation and shows red feedback."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(customer_file, [])
        self._write_json(service_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        with patch(
            "local_handlers.customer_service_links.save_customers_file",
            side_effect=OSError("customer storage unavailable"),
        ):
            response = self.client.post(
                "/serviceid/submit-new",
                data={
                    "service_name": "Unsaved Linked Service",
                    "service_ip": "192.0.2.12",
                },
            )

        self.assertEqual(response.status_code, 503)
        body = response.get_data(as_text=True)
        self.assertIn('class="alert alert--danger"', body)
        self.assertIn("The ServiceID record could not be saved.", body)
        self.assertIn(
            'name="service_name" value="Unsaved Linked Service"',
            body,
        )
        self.assertNotIn("alert--success", body)
        self.assertNotIn("flash success", body)
        with open(service_file, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), [])

    def test_service_form_uses_schema_sections_and_profile_groups(self):
        """The form renders registry sections and selectable app fields."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(customer_file, [])
        self._write_json(service_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        response = self.client.get("/serviceid/submit-new")
        body = response.get_data(as_text=True)

        for title in (
            "Service Identity",
            "Support and Ownership",
            "Infra and Hosting",
            "Network and Connectivity",
            "App and Service Configuration",
            "Operational Status and Health",
            "Maintenance and Lifecycle",
        ):
            self.assertIn(title, body)
        section_positions = [
            body.index(title)
            for title in (
                "Service Identity",
                "Support and Ownership",
                "Infra and Hosting",
                "Network and Connectivity",
                "App and Service Configuration",
                "Operational Status and Health",
                "Maintenance and Lifecycle",
            )
        ]
        self.assertEqual(section_positions, sorted(section_positions))
        self.assertIn('data-app-profile="minecraft"', body)
        self.assertIn('data-app-profile="nextcloud"', body)
        self.assertIn('name="app_rcon_password"', body)
        self.assertIn('id="hosting_type"', body)
        self.assertIn('<option value="static_site"', body)
        self.assertIn(">Static Site</option>", body)
        self.assertIn('<select id="app_engine" name="app_engine">', body)
        for engine, label in (
            ("caddy", "Caddy"),
            ("nginx", "NGINX"),
            ("apache", "Apache"),
            ("litespeed", "LiteSpeed"),
            ("lighttpd", "Lighttpd"),
            ("other", "Other"),
        ):
            self.assertIn(
                f'<option value="{engine}"',
                body,
            )
            self.assertIn(f">{label}</option>", body)
        self.assertIn(
            '<option value="caddy" selected>Caddy</option>',
            body,
        )
        self.assertIn('name="app_data_directory"', body)
        self.assertIn('name="app_admin_url"', body)
        self.assertNotIn('name="server_type"', body)
        self.assertIn('type="password"', body)
        self.assertIn(
            '<option value="other" selected>Other</option>',
            body,
        )
        self.assertIn(
            '<option value="unknown" selected>Unknown</option>',
            body,
        )
        self.assertIn(
            '<option value="pending" selected>Pending</option>',
            body,
        )

    def test_service_profile_options_save_and_reload(self):
        """Hosting and application profile choices survive save and edit."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(customer_file, [])
        self._write_json(service_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        create_response = self.client.post(
            "/serviceid/submit-new",
            data={
                "service_name": "Nextcloud Site",
                "hosting_type": "static_site",
                "app_profile": "nextcloud",
                "app_version": "31.0.0",
                "app_data_directory": "/srv/nextcloud",
                "app_admin_url": "https://cloud.example.test",
            },
        )

        self.assertEqual(create_response.status_code, 302)
        with open(service_file, "r", encoding="utf-8") as handle:
            services = json.load(handle)
        service = services[0]
        self.assertEqual(service["hosting_type"], "static_site")
        self.assertEqual(service["app_profile"]["profile"], "nextcloud")
        self.assertEqual(
            service["app_profile"]["fields"],
            {
                "version": "31.0.0",
                "data_directory": "/srv/nextcloud",
                "admin_url": "https://cloud.example.test",
            },
        )

        service_uuid = service["uuid"]
        edit_response = self.client.get(f"/serviceid/edit/{service_uuid}")
        edit_body = edit_response.get_data(as_text=True)
        self.assertIn(
            '<option value="static_site" selected>Static Site</option>',
            edit_body,
        )
        self.assertIn(
            '<option value="nextcloud" selected>Nextcloud</option>',
            edit_body,
        )
        self.assertIn('value="/srv/nextcloud"', edit_body)

        profile_response = self.client.get(f"/serviceid/profile/{service_uuid}")
        profile_body = profile_response.get_data(as_text=True)
        self.assertIn("<dt>Application Profile</dt><dd>Nextcloud</dd>", profile_body)
        self.assertIn("<dt>Version</dt><dd>31.0.0</dd>", profile_body)
        self.assertIn(
            '<dt>Admin URL</dt><dd><a href="https://cloud.example.test"',
            profile_body,
        )

        for engine in (
            "caddy",
            "nginx",
            "apache",
            "litespeed",
            "lighttpd",
            "other",
        ):
            update_response = self.client.post(
                f"/serviceid/edit/{service_uuid}",
                data={
                    "app_profile": "web_server",
                    "app_engine": engine,
                    "app_document_root": "/var/www/site",
                },
            )
            self.assertEqual(update_response.status_code, 302)

            with open(service_file, "r", encoding="utf-8") as handle:
                stored_service = json.load(handle)[0]
            self.assertEqual(
                stored_service["app_profile"]["fields"]["engine"],
                engine,
            )

            edit_response = self.client.get(f"/serviceid/edit/{service_uuid}")
            self.assertIn(
                f'<option value="{engine}" selected>',
                edit_response.get_data(as_text=True),
            )

    def test_service_profile_links_github_repository(self):
        """Profile renders a safe link for http(s) URLs only."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        service = {
            "uuid": "service-github",
            "service_id": "SRV-2026-0002",
            "service_name": "Repo Service",
            "github_repo_url": "https://github.com/GoobyFRS/GoobyDesk",
            "homepage_url": "javascript:alert(1)",
        }
        self._write_json(customer_file, [])
        self._write_json(service_file, [service])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        response = self.client.get("/serviceid/profile/service-github")
        body = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn("GitHub Repository", body)
        self.assertIn(
            '<a href="https://github.com/GoobyFRS/GoobyDesk" '
            'target="_blank" rel="noopener noreferrer">',
            body,
        )
        self.assertNotIn('href="javascript:alert(1)"', body)

    def test_service_profile_masks_and_exposes_secret_copy_control(self):
        """Profile secrets are masked and copyable but not prefilled on edit."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        service = {
            "uuid": "service-secret",
            "service_id": "SRV-2026-0001",
            "service_name": "Secret Service",
            "service_type": "game_server",
            "app_profile": {
                "profile": "minecraft",
                "fields": {
                    "rcon_password": "do-not-render-directly",
                },
            },
        }
        self._write_json(customer_file, [])
        self._write_json(service_file, [service])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        profile_response = self.client.get(
            "/serviceid/profile/service-secret"
        )
        profile_body = profile_response.get_data(as_text=True)
        self.assertIn("••••••••", profile_body)
        self.assertIn(
            'data-copy-value="do-not-render-directly"',
            profile_body,
        )
        self.assertNotIn(
            ">do-not-render-directly<",
            profile_body,
        )

        edit_response = self.client.get(
            "/serviceid/edit/service-secret"
        )
        edit_body = edit_response.get_data(as_text=True)
        self.assertIn('name="app_rcon_password"', edit_body)
        self.assertIn('type="password"', edit_body)
        self.assertNotIn(
            'value="do-not-render-directly"',
            edit_body,
        )

    def test_service_dashboard_separates_health_and_provisioning(self):
        """Dashboard renders independent health and deployment columns."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(customer_file, [])
        self._write_json(service_file, [{
            "uuid": "service-123",
            "service_id": "SRV-2026-0001",
            "service_name": "Dashboard Service",
            "service_status": "degraded",
            "provisioning_status": "provisioned",
        }])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        response = self.client.get("/serviceid/")
        body = response.get_data(as_text=True)

        self.assertIn(">Health</button>", body)
        self.assertIn(">Provisioning</button>", body)
        self.assertIn("Degraded", body)
        self.assertIn("Provisioned", body)

    def test_service_edit_rejects_invalid_value_without_writing(self):
        """An invalid edit leaves the persisted legacy record untouched."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        original_service = {
            "uuid": "service-123",
            "service_id": "SRV-2026-0001",
            "service_name": "Existing Service",
            "service_ip": "192.0.2.20",
        }
        self._write_json(customer_file, [])
        self._write_json(service_file, [original_service])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        response = self.client.post(
            "/serviceid/edit/service-123",
            data={"service_ip": "not-an-address"},
        )

        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True)
        self.assertIn('class="alert alert--danger"', body)
        self.assertIn("text-danger field-error", body)
        self.assertIn('name="service_ip" value="not-an-address"', body)
        self.assertNotIn("alert--success", body)
        self.assertNotIn("flash success", response.get_data(as_text=True))
        with open(service_file, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), [original_service])

    def test_service_edit_save_failure_shows_unsuccessful_feedback(self):
        """A storage failure shows a red banner and retained edit values."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        original_service = {
            "uuid": "service-123",
            "service_id": "SRV-2026-0001",
            "service_name": "Existing Service",
            "service_ip": "192.0.2.20",
        }
        self._write_json(customer_file, [])
        self._write_json(service_file, [original_service])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        with patch.object(
            ServiceIdStore,
            "save_all",
            side_effect=OSError("disk unavailable"),
        ):
            response = self.client.post(
                "/serviceid/edit/service-123",
                data={
                    "service_name": "Unsaved Edit",
                    "service_ip": "192.0.2.21",
                },
            )

        self.assertEqual(response.status_code, 503)
        body = response.get_data(as_text=True)
        self.assertIn('class="alert alert--danger"', body)
        self.assertIn("The ServiceID record could not be saved.", body)
        self.assertIn('name="service_name" value="Unsaved Edit"', body)
        self.assertIn('name="service_ip" value="192.0.2.21"', body)
        self.assertNotIn("alert--success", body)
        self.assertNotIn("flash success", body)
        with open(service_file, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), [original_service])

    def test_service_edit_link_sync_failure_rolls_back_update(self):
        """A customer-link failure rolls back the edit and shows red feedback."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        original_service = {
            "uuid": "service-123",
            "service_id": "SRV-2026-0001",
            "service_name": "Existing Service",
            "service_ip": "192.0.2.20",
        }
        self._write_json(customer_file, [])
        self._write_json(service_file, [original_service])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        with patch(
            "local_handlers.customer_service_links.save_customers_file",
            side_effect=OSError("customer storage unavailable"),
        ):
            response = self.client.post(
                "/serviceid/edit/service-123",
                data={
                    "service_name": "Unsaved Linked Edit",
                    "service_ip": "192.0.2.22",
                },
            )

        self.assertEqual(response.status_code, 503)
        body = response.get_data(as_text=True)
        self.assertIn('class="alert alert--danger"', body)
        self.assertIn("The ServiceID record could not be saved.", body)
        self.assertIn('name="service_name" value="Unsaved Linked Edit"', body)
        self.assertNotIn("alert--success", body)
        self.assertNotIn("flash success", body)
        with open(service_file, "r", encoding="utf-8") as handle:
            rolled_back_services = json.load(handle)
        self.assertEqual(len(rolled_back_services), 1)
        self.assertEqual(rolled_back_services[0]["uuid"], "service-123")
        self.assertEqual(
            rolled_back_services[0]["service_name"],
            "Existing Service",
        )
        self.assertEqual(
            rolled_back_services[0]["service_ip"],
            "192.0.2.20",
        )

    def test_service_edit_shows_success_feedback_after_valid_update(self):
        """A valid edit redirects to the profile with a green success flash."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(customer_file, [])
        self._write_json(
            service_file,
            [{
                "uuid": "service-123",
                "service_id": "SRV-2026-0001",
                "service_name": "Existing Service",
                "service_ip": "192.0.2.20",
            }],
        )
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        response = self.client.post(
            "/serviceid/edit/service-123",
            data={
                "service_name": "Updated Service",
                "service_ip": "192.0.2.21",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.headers["Location"].endswith("/serviceid/profile/service-123"),
            True,
        )

        profile_response = self.client.get(response.headers["Location"])
        profile_body = profile_response.get_data(as_text=True)
        self.assertIn("flash success", profile_body)
        self.assertIn("ServiceID SRV-2026-0001 updated.", profile_body)

    def test_service_csv_import_rejects_invalid_row_without_writing(self):
        """CSV row validation reports errors and does not persist the row."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(customer_file, [])
        self._write_json(service_file, [])
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()
        csv_payload = io.BytesIO(
            (
                "service_name,service_ip,allocated_ports,homepage_url\n"
                "Invalid Service,999.0.0.1,70000,javascript:alert(1)\n"
            ).encode("utf-8")
        )

        response = self.client.post(
            "/serviceid/import/csv",
            data={"csv_file": (csv_payload, "invalid.csv")},
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("Row 2:", response.get_data(as_text=True))
        with open(service_file, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), [])

    def test_service_address_edit_and_legacy_ipv4(self):
        """Legacy IPv4 records remain visible while both address fields can be edited."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(customer_file, [])
        self._write_json(service_file, [{
            "uuid": "service-123",
            "service_id": "SRV-2026-0001",
            "service_name": "Legacy Service",
            "ip_address": "192.0.2.20",
        }])
        self.app.config["LOADED_CONFIG"] = {
            "core": {"customers_file": customer_file, "serviceid_file": service_file}
        }
        self._set_auth_session()

        edit_response = self.client.get("/serviceid/edit/service-123")
        self.assertIn('name="service_ip" value="192.0.2.20"', edit_response.get_data(as_text=True))
        profile_response = self.client.get("/serviceid/profile/service-123")
        self.assertIn("<dt>Service IPv4</dt><dd>192.0.2.20</dd>", profile_response.get_data(as_text=True))

        response = self.client.post("/serviceid/edit/service-123", data={
            "service_ip": "192.0.2.21", "service_ipv6": "2001:db8::21"
        })
        self.assertEqual(response.status_code, 302)
        edit_response = self.client.get("/serviceid/edit/service-123")
        self.assertIn('name="service_ipv6" value="2001:db8::21"', edit_response.get_data(as_text=True))
        with open(service_file, "r", encoding="utf-8") as handle:
            services = json.load(handle)
        self.assertEqual(services[0]["service_ip"], "192.0.2.21")
        self.assertEqual(services[0]["service_ipv6"], "2001:db8::21")

        self.client.post("/serviceid/edit/service-123", data={"service_ip": "", "service_ipv6": ""})
        profile_response = self.client.get("/serviceid/profile/service-123")
        self.assertNotIn("192.0.2.20", profile_response.get_data(as_text=True))
        self.assertNotIn("2001:db8::21", profile_response.get_data(as_text=True))

    def test_service_delete_route(self):
        """The edit form should expose delete and the delete route should remove the record."""
        customer_file = os.path.join(self.temp_dir.name, "customers.json")
        service_file = os.path.join(self.temp_dir.name, "serviceid.json")
        self._write_json(
            customer_file,
            [{
                "uuid": "customer-123",
                "customer_id": "CID-2026-0001",
                "first_name": "Alice",
                "last_name": "Customer",
                "services": ["SRV-2026-0001"],
            }],
        )
        self._write_json(
            service_file,
            [{
                "uuid": "service-123",
                "service_id": "SRV-2026-0001",
                "service_name": "Delete Me",
                "customer_id": "CID-2026-0001",
                "customer_uuid": "customer-123",
                "service_status": "active",
            }],
        )
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "customers_file": customer_file,
                "serviceid_file": service_file,
            }
        }
        self._set_auth_session()

        edit_response = self.client.get("/serviceid/edit/service-123")
        self.assertEqual(edit_response.status_code, 200)
        edit_body = edit_response.get_data(as_text=True)
        self.assertIn("Delete Record", edit_body)
        self.assertIn("Delete this service record? This cannot be undone.", edit_body)

        delete_response = self.client.post("/serviceid/delete/service-123")
        self.assertEqual(delete_response.status_code, 302)

        with open(service_file, "r", encoding="utf-8") as handle:
            services = json.load(handle)
        self.assertEqual(services, [])

        with open(customer_file, "r", encoding="utf-8") as handle:
            customers = json.load(handle)
        self.assertEqual(customers[0]["services"], [])

if __name__ == "__main__":
    unittest.main()
