#!/usr/bin/env python3
"""Verify storage keeps every record under concurrency and never wipes damaged files."""
import json
import multiprocessing
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from storage import json_store
from storage.crm_store import CrmStore
from storage.hr_store import HrStore
from storage.json_store import JsonStore, StorageCorruptionError
from storage.ticket_store import TicketStore

PROCESS_COUNT = 3
TICKETS_PER_PROCESS = 15


def create_tickets(ticket_path: str, count: int) -> None:
    """Create tickets through a new store each time, as requests do."""
    for _ in range(count):
        TicketStore(ticket_path).create(lambda number: {"ticket_number": number})


def hold_lock(ticket_path: str, locked, release) -> None:
    """Hold the directory lock in another process until told to release it."""
    with TicketStore(ticket_path).transaction():
        locked.set()
        release.wait(timeout=20)


class StorageTestCase(unittest.TestCase):
    """Provide a temporary data directory."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.data_dir = Path(temp_dir.name)
        self.ticket_path = self.data_dir / "tickets.json"

    def read_numbers(self) -> list[str]:
        """Return all stored ticket numbers."""
        tickets = json.loads(self.ticket_path.read_text(encoding="utf-8"))
        return [ticket["ticket_number"] for ticket in tickets]


class ConcurrentWriteTests(StorageTestCase):
    """Exercise writers in threads and in separate processes."""

    def test_threads_keep_every_ticket_with_unique_numbers(self) -> None:
        with ThreadPoolExecutor(max_workers=10) as executor:
            for future in [
                executor.submit(create_tickets, str(self.ticket_path), 4)
                for _ in range(10)
            ]:
                future.result()

        numbers = self.read_numbers()
        self.assertEqual(len(numbers), 40)
        self.assertEqual(len(set(numbers)), 40)

    def test_processes_keep_every_ticket_with_unique_numbers(self) -> None:
        context = multiprocessing.get_context("spawn")
        workers = [
            context.Process(
                target=create_tickets,
                args=(str(self.ticket_path), TICKETS_PER_PROCESS),
            )
            for _ in range(PROCESS_COUNT)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=60)
            self.assertEqual(worker.exitcode, 0)

        numbers = self.read_numbers()
        self.assertEqual(len(numbers), PROCESS_COUNT * TICKETS_PER_PROCESS)
        self.assertEqual(len(set(numbers)), len(numbers))

    def test_load_modify_save_keeps_every_record(self) -> None:
        crm_path = str(self.data_dir / "customers.json")

        def add_customer() -> None:
            store = CrmStore(crm_path)
            with store.transaction():
                customers = store.load_all()
                customers.append({"customer_id": store.next_customer_id(customers)})
                store.save_all(customers)

        with ThreadPoolExecutor(max_workers=10) as executor:
            for future in [executor.submit(add_customer) for _ in range(30)]:
                future.result()

        customer_ids = {record["customer_id"] for record in CrmStore(crm_path).load_all()}
        self.assertEqual(len(customer_ids), 30)

    @unittest.skipIf(json_store.fcntl is None, "Needs fcntl")
    def test_lock_held_by_another_process_times_out(self) -> None:
        context = multiprocessing.get_context("spawn")
        locked, release = context.Event(), context.Event()
        holder = context.Process(
            target=hold_lock, args=(str(self.ticket_path), locked, release)
        )
        holder.start()
        self.addCleanup(holder.join, 20)
        self.addCleanup(release.set)
        self.assertTrue(locked.wait(timeout=20))

        with patch.object(json_store, "LOCK_TIMEOUT_SECONDS", 0.2):
            with self.assertRaises(TimeoutError):
                create_tickets(str(self.ticket_path), 1)

        release.set()
        holder.join(timeout=20)
        create_tickets(str(self.ticket_path), 1)
        self.assertEqual(len(self.read_numbers()), 1)

    def test_lock_is_shared_by_stores_and_released_after_errors(self) -> None:
        hr_store = HrStore(str(self.data_dir / "hr.json"))
        ticket_store = TicketStore(str(self.ticket_path))
        self.assertIs(hr_store.transaction(), ticket_store.transaction())
        with self.assertRaises(RuntimeError), hr_store.transaction(), ticket_store.transaction():
            raise RuntimeError("boom")

        writer = threading.Thread(target=create_tickets, args=(str(self.ticket_path), 1))
        writer.start()
        writer.join(timeout=5)
        self.assertEqual(len(self.read_numbers()), 1)


class DamagedFileTests(StorageTestCase):
    """Verify no write path replaces a file it cannot parse."""

    def test_every_write_refuses_damaged_files(self) -> None:
        operations = {
            "write": lambda store: store.write([]),
            "append": lambda store: store.append({}),
            "update": lambda store: store.update(lambda _: True, lambda record: record),
            "delete": lambda store: store.delete(lambda _: True),
        }
        for content in ('[{"ticket_number": "TKT-1"', "", '{"not": "a list"}'):
            for name, operation in operations.items():
                with self.subTest(content=content, operation=name):
                    self.ticket_path.write_text(content, encoding="utf-8")
                    store = JsonStore(
                        self.ticket_path, list, lambda payload: isinstance(payload, list)
                    )
                    with self.assertLogs(level="ERROR"), self.assertRaises(StorageCorruptionError):
                        operation(store)
                    self.assertEqual(self.ticket_path.read_text(encoding="utf-8"), content)

    def test_create_ticket_refuses_damaged_file(self) -> None:
        self.ticket_path.write_text("[broken", encoding="utf-8")
        with self.assertRaises(StorageCorruptionError):
            create_tickets(str(self.ticket_path), 1)
        self.assertEqual(self.ticket_path.read_text(encoding="utf-8"), "[broken")


class NumberingTests(StorageTestCase):
    """Verify numbers in use are never issued again."""

    def test_ticket_number_not_reused_after_deletion(self) -> None:
        create_tickets(str(self.ticket_path), 3)
        store = TicketStore(str(self.ticket_path))
        store.delete(lambda ticket: ticket["ticket_number"].endswith("0001"))
        ticket = store.create(lambda number: {"ticket_number": number})
        self.assertTrue(ticket["ticket_number"].endswith("-0004"))

    def test_customer_id_not_reused_after_deletion(self) -> None:
        store = CrmStore(str(self.data_dir / "customers.json"))
        customers = []
        for _ in range(3):
            customers.append({"customer_id": store.next_customer_id(customers)})
        self.assertTrue(store.next_customer_id(customers[1:]).endswith("-0004"))


if __name__ == "__main__":
    unittest.main()
