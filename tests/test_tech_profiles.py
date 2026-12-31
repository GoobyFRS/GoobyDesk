#!/usr/bin/env python3
"""Tests for technician self-service profiles (API keys and passwords)."""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import bcrypt

import app as app_module
from local_handlers.api_key_auth import generate_api_key
from local_handlers.utils import verify_password
from storage.api_key_store import ApiKeyStore

OLD_PASSWORD = "old-password-123"
NEW_PASSWORD = "brand-new-pass-1"
BCRYPT_TEST_ROUNDS = 4
CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
TEMPLATE_DIRECTORY = Path(__file__).resolve().parent.parent / "templates"
KEY_PATTERN = re.compile(r"gdk_[0-9a-f]{12}_[A-Za-z0-9_-]{43}")


def cheap_hash(plain_password: str) -> str:
    """Hash a password with few bcrypt rounds to keep tests fast."""
    salt = bcrypt.gensalt(rounds=BCRYPT_TEST_ROUNDS)
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


class RecordCollector(logging.Handler):
    """Collect fully formatted log messages."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class ProfileTestCase(unittest.TestCase):
    """Shared fixtures: temp auth, HR, and API-key files."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.employee_file = os.path.join(self.temp_dir.name, "employee_auth.json")
        self.hr_file = os.path.join(self.temp_dir.name, "hr_file.json")
        self.api_key_file = os.path.join(self.temp_dir.name, "api_keys.json")
        shared_hash = cheap_hash(OLD_PASSWORD)
        self.write_json(self.employee_file, [
            {"uuid": "uuid-alice", "tech_username": "alice", "password_hash": shared_hash,
             "roles": ["itsm_technician"], "tech_authcode": "legacy",
             "must_change_password": True, "display_note": "keep me"},
            {"uuid": "uuid-bob", "tech_username": "bob", "password_hash": shared_hash,
             "roles": ["itsm_technician"]},
            {"uuid": "uuid-root", "tech_username": "root", "password_hash": shared_hash,
             "roles": ["admin"]},
            {"uuid": "uuid-mgr", "tech_username": "mgr", "password_hash": shared_hash,
             "roles": ["manager"]},
            {"uuid": "uuid-lock", "tech_username": "locked", "password_hash": shared_hash,
             "roles": ["itsm_technician"], "account_locked": True},
            {"uuid": "uuid-off", "tech_username": "disabled", "password_hash": shared_hash,
             "roles": ["itsm_technician"], "login_enabled": False},
            {"uuid": "uuid-fired", "tech_username": "fired", "password_hash": shared_hash,
             "roles": ["itsm_technician"]},
            {"tech_username": "nouuid", "password_hash": shared_hash, "roles": ["itsm_technician"]},
        ])
        self.write_json(self.hr_file, [
            {"uuid": "uuid-fired", "employment": {"status": "terminated"}},
        ])
        self.write_json(self.api_key_file, [])
        self.ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self.write_json(self.ticket_file, [])

        flask_app = app_module.app
        original_config = flask_app.config.get("LOADED_CONFIG")
        original_testing = flask_app.config.get("TESTING")
        original_server = flask_app.config.get("SERVER_NAME")
        original_secret = flask_app.secret_key
        self.addCleanup(self.restore_app, original_config, original_testing, original_server, original_secret)
        flask_app.config.update(TESTING=True, SERVER_NAME="localhost.test")
        flask_app.secret_key = "test-profile-secret"
        flask_app.config["LOADED_CONFIG"] = {"core": {
            "employee_auth_file": self.employee_file,
            "hr_file": self.hr_file,
            "api_keys_file": self.api_key_file,
            "tickets_file": self.ticket_file,
        }}
        hash_patch = patch("local_handlers.accounts.hash_password", side_effect=cheap_hash)
        hash_patch.start()
        self.addCleanup(hash_patch.stop)
        self.client = flask_app.test_client()

    @staticmethod
    def restore_app(config, testing, server_name, secret) -> None:
        flask_app = app_module.app
        flask_app.config["LOADED_CONFIG"] = config
        flask_app.config["TESTING"] = testing
        flask_app.config["SERVER_NAME"] = server_name
        flask_app.secret_key = secret

    @staticmethod
    def write_json(path: str, payload) -> None:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    @staticmethod
    def read_json(path: str):
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    @staticmethod
    def read_bytes(path: str) -> bytes:
        with open(path, "rb") as handle:
            return handle.read()

    def employee(self, username: str) -> dict:
        """Return the stored auth record for a username."""
        return next(
            record for record in self.read_json(self.employee_file)
            if record["tech_username"] == username
        )

    def sign_in(self, username: str, roles=("itsm_technician",)) -> None:
        """Put a technician in the session (roles here are deliberately untrusted)."""
        account = next(
            (record for record in self.read_json(self.employee_file)
             if record["tech_username"].lower() == username.lower()), {})
        with self.client.session_transaction() as session:
            session["employee_uuid"] = account.get("uuid")
            session["technician"] = username
            session["roles"] = list(roles)

    def csrf_for(self, profile_uuid: str) -> str:
        """Load a profile page and return the CSRF token it embeds."""
        response = self.client.get(f"/profile/{profile_uuid}")
        match = CSRF_PATTERN.search(response.get_data(as_text=True))
        self.assertIsNotNone(match, f"no CSRF token on page ({response.status_code})")
        return match.group(1)

    def add_key(self, owner: str, name: str = "bob key") -> tuple[str, str]:
        """Store an active key; return (plaintext, key_id)."""
        plaintext, key_id, key_hash = generate_api_key()
        ApiKeyStore(self.api_key_file).add({
            "key_id": key_id, "key_hash": key_hash, "employee_uuid": owner,
            "name": name, "created_at": "2026-12-12T12:00:00Z",
            "created_by_uuid": owner, "expires_at": "2099-12-31T23:59:59Z",
        })
        return plaintext, key_id

    def post_password(self, profile_uuid: str, current: str = OLD_PASSWORD,
                      new: str = NEW_PASSWORD, confirm: str | None = None,
                      token: str | None = None):
        """Submit the password form; fetches a valid CSRF token unless given."""
        if token is None:
            token = self.csrf_for(profile_uuid)
        return self.client.post(f"/profile/{profile_uuid}/password", data={
            "csrf_token": token, "current_password": current,
            "new_password": new, "confirm_password": new if confirm is None else confirm,
        })

    def all_state(self) -> tuple[bytes, bytes]:
        """Return raw auth and key files for byte comparison."""
        return self.read_bytes(self.employee_file), self.read_bytes(self.api_key_file)

    @contextmanager
    def captured_logs(self):
        """Collect every log message emitted inside the block."""
        collector = RecordCollector()
        root = logging.getLogger()
        previous_level = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(collector)
        try:
            yield collector.messages
        finally:
            root.removeHandler(collector)
            root.setLevel(previous_level)


class FooterTests(ProfileTestCase):
    """The footer name opens the profile; the API Keys link is gone."""

    def test_layout_links_name_to_profile_without_api_keys_link(self) -> None:
        text = (TEMPLATE_DIRECTORY / "console" / "base.html").read_text(encoding="utf-8")
        self.assertRegex(
            text,
            r"Logged In as:\s*<a href=\"\{\{ url_for\('tech_profiles\.my_profile'\) \}\}\">\s*\{\{ nav\.technician \}\}\s*</a>",
        )
        self.assertNotIn("api_keys_module", text)
        self.assertNotIn("API Keys", text)
        self.assertNotIn("account/api-keys", text)

    def test_every_technician_template_extends_the_console_layout(self) -> None:
        """Only public pages, errors and emails keep their own centered layout."""
        own_layout = {
            "console/base.html",
            "new-ticket-email.html",
            "public/bouncer.html",
            "public/index.html",
            "public/login.html",
            "public/media_request.html",
            "public/signup.html",
            "errors/400.html",
            "errors/403.html",
            "errors/404.html",
            "errors/500.html",
        }
        checked = 0
        for template in sorted(TEMPLATE_DIRECTORY.rglob("*.html")):
            relative = template.relative_to(TEMPLATE_DIRECTORY).as_posix()
            if relative in own_layout or template.name.startswith("_"):
                continue
            if template.stat().st_size == 0:
                continue  # Placeholders kept for issue #195.
            checked += 1
            with self.subTest(template=relative):
                text = template.read_text(encoding="utf-8")
                self.assertIn('{% extends "console/base.html" %}', text)
                self.assertNotIn("Logged In as", text)
                self.assertNotIn('class="container', text)
        self.assertGreaterEqual(checked, 15)

    def test_rendered_footer_links_to_profile(self) -> None:
        self.sign_in("alice")
        for path in ("/itsm/", "/profile/uuid-alice"):
            body = self.client.get(path).get_data(as_text=True)
            with self.subTest(path=path):
                self.assertIn('Logged In as: <a href="/profile">', body)
                self.assertNotIn("API Keys</a>", body)


class ConsoleLayoutTests(ProfileTestCase):
    """The profile page uses the console and never auto-refreshes."""

    def test_profile_pages_use_console_without_refresh_or_highlight(self) -> None:
        self.sign_in("alice")
        token = self.csrf_for("uuid-alice")
        pages = {
            "own": self.client.get("/profile/uuid-alice"),
            "new key": self.client.post("/profile/uuid-alice/api-keys", data={
                "csrf_token": token, "name": "my key", "expiry_days": "30"}),
            "rejected password": self.client.post("/profile/uuid-alice/password", data={
                "csrf_token": token, "current_password": "wrong",
                "new_password": "x", "confirm_password": "y"}),
        }
        for label, response in pages.items():
            body = response.get_data(as_text=True)
            with self.subTest(page=label):
                self.assertIn('class="console"', body)
                self.assertNotIn('http-equiv="refresh"', body)
                self.assertNotIn('aria-current="page"', body)
        self.assertIn("Save this API key once", pages["new key"].get_data(as_text=True))
        self.assertIn('role="alert"', pages["rejected password"].get_data(as_text=True))

    def test_admin_viewing_another_profile_gets_console_without_owner_forms(self) -> None:
        self.sign_in("root", roles=("admin",))
        body = self.client.get("/profile/uuid-alice").get_data(as_text=True)
        self.assertIn('class="console"', body)
        self.assertNotIn("Change Password", body)
        self.assertNotIn('name="expiry_days"', body)


class RoutingTests(ProfileTestCase):
    """Entry points, authentication, and removed URLs."""

    def test_profile_redirects_to_own_uuid(self) -> None:
        self.sign_in("Alice")
        response = self.client.get("/profile")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/profile/uuid-alice"))
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_signed_out_goes_to_login(self) -> None:
        for path in ("/profile", "/profile/uuid-alice"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertIn("/login", response.location)
        post = self.client.post("/profile/uuid-alice/password", data={})
        self.assertEqual(post.status_code, 302)
        self.assertIn("/login", post.location)

    def test_account_without_uuid_gets_403(self) -> None:
        self.sign_in("nouuid")
        self.assertEqual(self.client.get("/profile").status_code, 403)
        self.assertEqual(self.client.get("/profile/uuid-alice").status_code, 403)

    def test_unknown_session_user_goes_to_login(self) -> None:
        self.sign_in("ghost")
        response = self.client.get("/profile")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/login"))

    def test_old_api_key_routes_are_gone(self) -> None:
        self.sign_in("alice")
        self.assertEqual(self.client.get("/account/api-keys").status_code, 404)
        self.assertEqual(self.client.post("/account/api-keys", data={}).status_code, 404)

    def test_bearer_header_is_refused(self) -> None:
        plaintext, _ = self.add_key("uuid-alice")
        self.sign_in("alice")
        headers = {"Authorization": f"Bearer {plaintext}"}
        self.assertEqual(self.client.get("/profile/uuid-alice", headers=headers).status_code, 401)
        self.assertEqual(self.client.get("/profile", headers=headers).status_code, 401)
        post = self.client.post("/profile/uuid-alice/api-keys", headers=headers, data={"name": "abc"})
        self.assertEqual(post.status_code, 401)

    def test_no_store_on_page_redirect_and_error(self) -> None:
        self.sign_in("alice")
        page = self.client.get("/profile/uuid-alice")
        redirect = self.client.get("/profile")
        missing = self.client.get("/profile/uuid-bob")
        bad_password = self.post_password("uuid-alice", current="wrong-password-1")
        forbidden = self.client.post("/profile/uuid-alice/password", data={})
        for response, status in ((page, 200), (redirect, 302), (missing, 404),
                                 (bad_password, 400), (forbidden, 403)):
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_hostile_names_are_escaped(self) -> None:
        hostile = '<script>alert("x")</script>'
        self.sign_in("alice")
        with patch("blueprints.tech_profiles_module.resolve_preferred_name", return_value=hostile):
            body = self.client.get("/profile/uuid-alice").get_data(as_text=True)
        self.assertNotIn(hostile, body)
        self.assertIn("&lt;script&gt;", body)
        records = self.read_json(self.employee_file)
        records[0]["tech_username"] = hostile
        self.write_json(self.employee_file, records)
        self.sign_in(hostile)
        body = self.client.get("/profile/uuid-alice").get_data(as_text=True)
        self.assertNotIn("<script>alert", body)
        self.assertIn("&lt;script&gt;", body)


class IsolationTests(ProfileTestCase):
    """Non-admins cannot see or touch other profiles."""

    def assert_other_profiles_hidden(self, username: str, roles) -> None:
        self.sign_in(username, roles)
        own_uuid = self.employee(username)["uuid"]
        token = self.csrf_for(own_uuid)
        _, key_id = self.add_key("uuid-bob")
        before = self.all_state()
        for target in ("uuid-bob", "uuid-nobody"):
            base = f"/profile/{target}"
            data = {"csrf_token": token, "name": "abc", "expiry_days": "30"}
            self.assertEqual(self.client.get(base).status_code, 404, target)
            for suffix in ("/password", "/api-keys", f"/api-keys/{key_id}/rotate",
                           f"/api-keys/{key_id}/revoke"):
                response = self.client.post(base + suffix, data=data)
                self.assertEqual(response.status_code, 404, (target, suffix))
        self.assertEqual(before, self.all_state())

    def test_technician_gets_404_for_others_and_nothing_changes(self) -> None:
        self.assert_other_profiles_hidden("alice", ("itsm_technician",))

    def test_manager_gets_404_for_others_and_nothing_changes(self) -> None:
        self.assert_other_profiles_hidden("mgr", ("manager",))

    def test_session_admin_claim_is_not_trusted_after_demotion(self) -> None:
        self.sign_in("bob", ("admin",))
        self.assertEqual(self.client.get("/profile/uuid-alice").status_code, 404)
        self.assertEqual(self.client.get("/profile/uuid-bob").status_code, 200)


class AdminTests(ProfileTestCase):
    """Admins may view and revoke, nothing else."""

    def test_admin_views_other_profile_read_only(self) -> None:
        self.add_key("uuid-bob")
        self.sign_in("root", ("admin",))
        response = self.client.get("/profile/uuid-bob")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("bob key", body)
        self.assertIn("Revoke", body)
        for absent in ("Change Password", "Create Key", "Rotate", "/password", "/rotate"):
            self.assertNotIn(absent, body)
        self.assertNotIn('action="/profile/uuid-bob/api-keys"', body)
        self.assertEqual(self.client.get("/profile/uuid-nobody").status_code, 404)

    def test_admin_own_profile_is_fully_editable(self) -> None:
        self.sign_in("root", ("admin",))
        body = self.client.get("/profile/uuid-root").get_data(as_text=True)
        self.assertIn("Change Password", body)
        self.assertIn("Create Key", body)

    def test_admin_revokes_other_users_key(self) -> None:
        _, key_id = self.add_key("uuid-bob")
        self.sign_in("root", ("admin",))
        token = self.csrf_for("uuid-root")
        response = self.client.post(
            f"/profile/uuid-bob/api-keys/{key_id}/revoke", data={"csrf_token": token},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/profile/uuid-bob"))
        self.assertEqual(ApiKeyStore(self.api_key_file).load_all(), [])

    def test_admin_cannot_change_password_create_or_rotate(self) -> None:
        _, key_id = self.add_key("uuid-bob")
        self.sign_in("root", ("admin",))
        token = self.csrf_for("uuid-root")
        before = self.all_state()
        password = self.post_password("uuid-bob", token=token)
        create = self.client.post("/profile/uuid-bob/api-keys", data={
            "csrf_token": token, "name": "sneaky", "expiry_days": "30"})
        rotate = self.client.post(f"/profile/uuid-bob/api-keys/{key_id}/rotate",
                                  data={"csrf_token": token})
        for response in (password, create, rotate):
            self.assertEqual(response.status_code, 403)
        self.assertEqual(before, self.all_state())

    def test_admin_unknown_uuid_gets_404(self) -> None:
        self.sign_in("root", ("admin",))
        token = self.csrf_for("uuid-root")
        for suffix in ("/password", "/api-keys"):
            response = self.client.post(f"/profile/uuid-nobody{suffix}", data={"csrf_token": token})
            self.assertEqual(response.status_code, 404, suffix)

    def test_revoke_with_key_from_a_different_uuid_is_404(self) -> None:
        _, key_id = self.add_key("uuid-bob")
        self.sign_in("root", ("admin",))
        token = self.csrf_for("uuid-root")
        for target in ("uuid-root", "uuid-alice"):
            response = self.client.post(
                f"/profile/{target}/api-keys/{key_id}/revoke", data={"csrf_token": token},
            )
            self.assertEqual(response.status_code, 404, target)
        self.assertEqual(len(ApiKeyStore(self.api_key_file).load_all()), 1)

    def test_owner_cannot_revoke_key_via_another_own_uuid_mismatch(self) -> None:
        _, key_id = self.add_key("uuid-bob")
        self.sign_in("alice")
        token = self.csrf_for("uuid-alice")
        response = self.client.post(
            f"/profile/uuid-alice/api-keys/{key_id}/revoke", data={"csrf_token": token},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(len(ApiKeyStore(self.api_key_file).load_all()), 1)


class LiveCheckTests(ProfileTestCase):
    """Account status is rechecked from storage on every request."""

    def assert_signed_out(self, response) -> None:
        """Check the request was refused and the session ended."""
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/login"))
        with self.client.session_transaction() as session:
            self.assertNotIn("technician", session)

    def test_blocked_accounts_are_signed_out_on_get_and_post(self) -> None:
        for username, profile_uuid in (("locked", "uuid-lock"), ("disabled", "uuid-off"),
                                       ("fired", "uuid-fired")):
            before = self.all_state()
            with self.subTest(username=username):
                for path in (f"/profile/{profile_uuid}", "/profile"):
                    self.sign_in(username)
                    self.assert_signed_out(self.client.get(path))
                for suffix in ("/password", "/api-keys"):
                    self.sign_in(username)
                    response = self.client.post(
                        f"/profile/{profile_uuid}{suffix}", data={"csrf_token": "x"})
                    self.assert_signed_out(response)
                self.assertEqual(before, self.all_state())

    def test_account_locked_mid_session_is_refused(self) -> None:
        self.sign_in("alice")
        self.assertEqual(self.client.get("/profile/uuid-alice").status_code, 200)
        token = self.csrf_for("uuid-alice")
        records = self.read_json(self.employee_file)
        records[0]["account_locked"] = True
        self.write_json(self.employee_file, records)
        self.assert_signed_out(self.post_password("uuid-alice", token=token))
        self.assertTrue(verify_password(OLD_PASSWORD, self.employee("alice")["password_hash"]))

    def test_hr_termination_mid_session_is_refused(self) -> None:
        self.sign_in("alice")
        self.assertEqual(self.client.get("/profile/uuid-alice").status_code, 200)
        self.write_json(self.hr_file, [{"uuid": "uuid-alice", "employment": {"status": "terminated"}}])
        self.assert_signed_out(self.client.get("/profile/uuid-alice"))

    def test_demoted_admin_loses_access_mid_session(self) -> None:
        self.sign_in("root", ("admin",))
        self.assertEqual(self.client.get("/profile/uuid-bob").status_code, 200)
        records = self.read_json(self.employee_file)
        records[2]["roles"] = ["itsm_technician"]
        self.write_json(self.employee_file, records)
        self.assertEqual(self.client.get("/profile/uuid-bob").status_code, 404)


class CsrfTests(ProfileTestCase):
    """POSTs need the session's CSRF token."""

    def test_missing_wrong_and_non_ascii_tokens_get_403(self) -> None:
        self.sign_in("alice")
        self.csrf_for("uuid-alice")
        before = self.all_state()
        form = {"current_password": OLD_PASSWORD, "new_password": NEW_PASSWORD,
                "confirm_password": NEW_PASSWORD}
        for token in (None, "", "wrong", "\u00e9\u20ac"):
            data = dict(form) if token is None else {**form, "csrf_token": token}
            with self.subTest(token=token):
                self.assertEqual(self.client.post("/profile/uuid-alice/password", data=data).status_code, 403)
                self.assertEqual(self.client.post(
                    "/profile/uuid-alice/api-keys", data={**data, "name": "abc"}).status_code, 403)
        self.assertEqual(before, self.all_state())

    def test_post_without_prior_page_view_gets_403(self) -> None:
        self.sign_in("alice")
        response = self.client.post("/profile/uuid-alice/password", data={"csrf_token": "x"})
        self.assertEqual(response.status_code, 403)


class PasswordTests(ProfileTestCase):
    """Password change rules and persistence."""

    def assert_password_changed_end_to_end(self, username: str, profile_uuid: str) -> None:
        """Change a password, then prove the real /login honors only the new one."""
        before_record = self.employee(username)
        before_others = [r for r in self.read_json(self.employee_file) if r.get("uuid") != profile_uuid]
        response = self.post_password(profile_uuid)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith(f"/profile/{profile_uuid}"))
        stored = self.employee(username)
        self.assertTrue(verify_password(NEW_PASSWORD, stored["password_hash"]))
        self.assertFalse(verify_password(OLD_PASSWORD, stored["password_hash"]))
        self.assertNotIn("tech_authcode", stored)
        self.assertIs(stored["must_change_password"], False)
        self.assertRegex(stored["password_changed_at"], r"^\d{4}-\d{2}-\d{2}T.*Z$")
        for field in ("uuid", "tech_username", "roles", "display_note"):
            self.assertEqual(stored.get(field), before_record.get(field))
        self.assertEqual(
            before_others,
            [r for r in self.read_json(self.employee_file) if r.get("uuid") != profile_uuid],
        )
        self.assertIn("Password changed", self.client.get(f"/profile/{profile_uuid}").get_data(as_text=True))

        refusals = [OLD_PASSWORD] + (["legacy"] if "tech_authcode" in before_record else [])
        for refused_password in refusals:
            refused = app_module.app.test_client().post("/login", data={
                "tech_username_box": username, "tech_password_box": refused_password})
            self.assertEqual(refused.status_code, 200)
            self.assertIn(b"Invalid credentials.", refused.data)
        accepted = app_module.app.test_client().post("/login", data={
            "tech_username_box": username, "tech_password_box": NEW_PASSWORD})
        self.assertEqual(accepted.status_code, 302)

    def test_success_end_to_end_after_real_login(self) -> None:
        login = self.client.post("/login", data={
            "tech_username_box": "bob", "tech_password_box": OLD_PASSWORD})
        self.assertEqual(login.status_code, 302)
        self.assert_password_changed_end_to_end("bob", "uuid-bob")

    def test_success_clears_legacy_authcode_and_forced_change(self) -> None:
        self.sign_in("alice")
        self.assertIn("tech_authcode", self.employee("alice"))
        self.assertIs(self.employee("alice")["must_change_password"], True)
        self.assert_password_changed_end_to_end("alice", "uuid-alice")

    def test_invalid_submissions_return_400_and_change_nothing(self) -> None:
        self.sign_in("alice")
        self.csrf_for("uuid-alice")
        cases = {
            "wrong current": {"current": "wrong-password-1"},
            "empty current": {"current": ""},
            "mismatch": {"confirm": "different-pass-12"},
            "11 characters": {"new": "a" * 11},
            "49 characters": {"new": "a" * 49},
            "over 72 bytes": {"new": "\u00e9" * 37},
            "same as current": {"new": OLD_PASSWORD},
            "empty new": {"new": ""},
        }
        before = self.all_state()
        for label, overrides in cases.items():
            with self.subTest(case=label):
                response = self.post_password("uuid-alice", **overrides)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(before, self.all_state())

    def test_missing_fields_return_400_and_change_nothing(self) -> None:
        self.sign_in("alice")
        token = self.csrf_for("uuid-alice")
        before = self.all_state()
        complete = {"csrf_token": token, "current_password": OLD_PASSWORD,
                    "new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD}
        for missing in ("current_password", "new_password", "confirm_password"):
            data = {key: value for key, value in complete.items() if key != missing}
            with self.subTest(missing=missing):
                response = self.client.post("/profile/uuid-alice/password", data=data)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(before, self.all_state())

    def test_length_boundaries_are_accepted(self) -> None:
        for length in (12, 48):
            with self.subTest(length=length):
                self.write_json(self.employee_file, self.read_json(self.employee_file))
                self.sign_in("alice")
                new_password = "n" * length
                response = self.post_password("uuid-alice", new=new_password)
                self.assertEqual(response.status_code, 302)
                stored = self.employee("alice")["password_hash"]
                self.assertTrue(verify_password(new_password, stored))
                self.reset_password("alice")

    def test_non_ascii_at_72_bytes_is_accepted(self) -> None:
        self.sign_in("alice")
        new_password = "\u00e9" * 36
        self.assertEqual(len(new_password.encode("utf-8")), 72)
        response = self.post_password("uuid-alice", new=new_password)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(verify_password(new_password, self.employee("alice")["password_hash"]))

    def reset_password(self, username: str) -> None:
        """Restore the original password hash for repeated cases."""
        records = self.read_json(self.employee_file)
        for record in records:
            if record["tech_username"] == username:
                record["password_hash"] = cheap_hash(OLD_PASSWORD)
        self.write_json(self.employee_file, records)

    def test_passwords_never_appear_in_logs_or_responses(self) -> None:
        self.sign_in("alice")
        secrets_in_play = (OLD_PASSWORD, NEW_PASSWORD, "wrong-password-1", "different-pass-12")
        with self.captured_logs() as messages:
            responses = [
                self.post_password("uuid-alice", current="wrong-password-1"),
                self.post_password("uuid-alice", confirm="different-pass-12"),
                self.post_password("uuid-alice"),
            ]
            responses.append(self.client.get("/profile/uuid-alice"))
        self.assertTrue(any("TECH PROFILE" in message for message in messages))
        joined = "\n".join(messages)
        for response in responses:
            body = response.get_data(as_text=True)
            for secret in secrets_in_play:
                self.assertNotIn(secret, body)
        for secret in secrets_in_play:
            self.assertNotIn(secret, joined)

    def test_api_keys_still_work_after_password_change(self) -> None:
        plaintext, _ = self.add_key("uuid-alice")
        self.sign_in("alice")
        self.assertEqual(self.post_password("uuid-alice").status_code, 302)
        response = self.client.get(
            "/mcp-api/v1/me", headers={"Authorization": f"Bearer {plaintext}"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["employee_uuid"], "uuid-alice")


class OwnerKeyTests(ProfileTestCase):
    """Owners create, rotate and revoke on their own profile."""

    def test_owner_lifecycle(self) -> None:
        self.sign_in("alice")
        token = self.csrf_for("uuid-alice")
        created = self.client.post("/profile/uuid-alice/api-keys", data={
            "csrf_token": token, "name": "my key", "expiry_days": "30"})
        self.assertEqual(created.status_code, 200)
        self.assertRegex(created.get_data(as_text=True), KEY_PATTERN)
        self.assertEqual(created.headers["Cache-Control"], "no-store")
        key_id = ApiKeyStore(self.api_key_file).load_all()[0]["key_id"]
        rotated = self.client.post(f"/profile/uuid-alice/api-keys/{key_id}/rotate",
                                   data={"csrf_token": token})
        self.assertEqual(rotated.status_code, 200)
        new_key_id = ApiKeyStore(self.api_key_file).load_all()[0]["key_id"]
        self.assertNotEqual(key_id, new_key_id)
        revoked = self.client.post(f"/profile/uuid-alice/api-keys/{new_key_id}/revoke",
                                   data={"csrf_token": token})
        self.assertEqual(revoked.status_code, 302)
        self.assertEqual(ApiKeyStore(self.api_key_file).load_all(), [])


if __name__ == "__main__":
    unittest.main()
