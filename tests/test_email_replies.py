#!/usr/bin/env python3
"""Tests for the IMAP reply monitor in local_email_handler."""
import json
import os
import tempfile
import threading
import unittest
from email.message import EmailMessage
from unittest.mock import patch

from app import app
from local_handlers import local_email_handler

TICKET_NUMBER = "TKT-2026-0001"


def build_raw_message(subject, body="Thanks, that fixed it.", sender="Sam <sam@example.test>"):
    """Return RFC822 bytes; a subject of None omits the Subject header."""
    message = EmailMessage()
    if subject is not None:
        message["Subject"] = subject
    message["From"] = sender
    message.set_content(body)
    return message.as_bytes()


class FakeImapServer:
    """Minimal stand-in for imaplib.IMAP4_SSL tracking seen flags."""

    def __init__(self, messages):
        self.messages = messages
        self.seen = set()
        self.logged_out = False
        self.fetch_commands = []

    def login(self, *_args):
        return "OK", [b""]

    def select(self, *_args):
        return "OK", [b"1"]

    def search(self, *_args):
        ids = b" ".join(message_id for message_id in self.messages if message_id not in self.seen)
        return "OK", [ids]

    def fetch(self, message_id, command):
        self.fetch_commands.append(command)
        return "OK", [(b"1 (BODY[] {1}", self.messages[message_id]), b")"]

    def store(self, message_id, _action, _flag):
        self.seen.add(message_id)
        return "OK", [b""]

    def logout(self):
        self.logged_out = True
        return "BYE", [b""]


class EmailReplyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.ticket_file = os.path.join(self.temp_dir.name, "tickets.json")
        self.write_tickets([{"ticket_number": TICKET_NUMBER, "ticket_subject": "Printer", "ticket_status": "Open"}])
        self.original_config = app.config.get("LOADED_CONFIG")
        app.config["TESTING"] = True
        app.config["LOADED_CONFIG"] = {
            "core": {"tickets_file": self.ticket_file},
            "email": {"enabled": True, "account": "desk@example.test", "imap_server": "imap.example.test"},
        }

    def tearDown(self):
        app.config["LOADED_CONFIG"] = self.original_config
        self.temp_dir.cleanup()

    def write_tickets(self, tickets):
        with open(self.ticket_file, "w", encoding="utf-8") as handle:
            json.dump(tickets, handle)

    def read_tickets(self):
        with open(self.ticket_file, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def poll_from_plain_thread(self, server):
        """Run one poll in a bare thread (no Flask context), as the monitor does."""
        with patch.object(local_email_handler.imaplib, "IMAP4_SSL", return_value=server):
            poll_thread = threading.Thread(target=local_email_handler.poll_once, args=(app,))
            poll_thread.start()
            poll_thread.join(timeout=10)

    def test_reply_reaches_worknotes_without_app_context(self):
        server = FakeImapServer({b"1": build_raw_message(f"Re: [{TICKET_NUMBER}] Printer")})
        self.poll_from_plain_thread(server)

        worknotes = self.read_tickets()[0]["ticket_worknotes"]
        self.assertEqual(len(worknotes), 1)
        self.assertEqual(worknotes[0]["author"], "Sam <sam@example.test>")
        self.assertIn("fixed it", worknotes[0]["note"])
        self.assertRegex(worknotes[0]["timestamp"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertEqual(self.read_tickets()[0]["ticket_notes"], [])
        self.assertEqual(server.fetch_commands, ["(BODY.PEEK[])"])
        self.assertIn(b"1", server.seen)
        self.assertTrue(server.logged_out)

    def test_reply_note_renders_on_console_page(self):
        server = FakeImapServer({b"1": build_raw_message(f"Re: {TICKET_NUMBER}", body="Console visible reply")})
        self.poll_from_plain_thread(server)

        client = app.test_client()
        with client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]
        response = client.get(f"/itsm/ticket/{TICKET_NUMBER}")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("Console visible reply", page)
        self.assertIn("Sam", page)

    def test_failing_poll_does_not_stop_next_poll(self):
        stop_event = threading.Event()
        calls = []

        def flaky_fetch():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            stop_event.set()

        stop_event.wait = lambda _interval: None
        with patch.object(local_email_handler, "fetch_email_replies", side_effect=flaky_fetch):
            local_email_handler.run_email_monitor(app, stop_event, interval_seconds=0)

        self.assertEqual(len(calls), 2)

    def test_malformed_message_does_not_block_next_message(self):
        bad_message = b"Subject: =?utf-8?q?=ZZ?= TKT-2026-0001\r\nFrom: =?bogus?x?y\r\n\r\n"
        server = FakeImapServer({
            b"1": bad_message,
            b"2": build_raw_message(None),
            b"3": build_raw_message(f"Re: {TICKET_NUMBER}", body="Good one"),
        })
        self.poll_from_plain_thread(server)

        notes = self.read_tickets()[0]["ticket_worknotes"]
        self.assertEqual([note["note"] for note in notes][-1], "Good one")
        self.assertIn(b"3", server.seen)

    def test_unknown_sender_charset_keeps_reply(self):
        raw_message = (
            f"Subject: Re: {TICKET_NUMBER}\r\n"
            "From: =?x-unknown?q?Sam?= <sam@example.test>\r\n\r\nStill here"
        ).encode()
        self.poll_from_plain_thread(FakeImapServer({b"1": raw_message}))

        self.assertEqual(self.read_tickets()[0]["ticket_worknotes"][0]["note"], "Still here")

    def test_save_failure_leaves_message_unseen(self):
        server = FakeImapServer({b"1": build_raw_message(f"Re: {TICKET_NUMBER}")})
        with patch.object(local_email_handler.TicketStore, "update", side_effect=OSError("disk full")):
            self.poll_from_plain_thread(server)

        self.assertNotIn(b"1", server.seen)
        self.assertNotIn("ticket_worknotes", self.read_tickets()[0])
        self.assertTrue(server.logged_out)

    def test_monitor_lock_is_exclusive_until_released(self):
        lock_path = os.path.join(self.temp_dir.name, local_email_handler.MONITOR_LOCK_FILENAME)
        first_handle = local_email_handler.acquire_monitor_lock(lock_path)
        self.assertIsNotNone(first_handle)
        if local_email_handler.fcntl is None:
            first_handle.close()
            self.skipTest("fcntl unavailable; lock not enforced on this platform")

        self.assertIsNone(local_email_handler.acquire_monitor_lock(lock_path))
        first_handle.close()
        second_handle = local_email_handler.acquire_monitor_lock(lock_path)
        self.assertIsNotNone(second_handle)
        second_handle.close()

    def test_lock_file_lives_beside_tickets_file(self):
        lock_path = local_email_handler._lock_path_for(app)
        self.assertEqual(
            os.path.dirname(os.path.realpath(lock_path)),
            os.path.dirname(os.path.realpath(self.ticket_file)),
        )

    def test_no_ticket_match_leaves_tickets_unchanged(self):
        before = self.read_tickets()
        server = FakeImapServer({
            b"1": build_raw_message("Re: TKT-2026-9999 unknown"),
            b"2": build_raw_message("Hello with no ticket id"),
        })
        self.poll_from_plain_thread(server)

        self.assertEqual(self.read_tickets(), before)
        self.assertEqual(server.seen, {b"1", b"2"})


if __name__ == "__main__":
    unittest.main()
