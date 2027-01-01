#!/usr/bin/env python3
"""Tests for the links between CRM customers and ServiceID records."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import app
from local_handlers.request_transaction import request_transaction
from tests.fixed_clock import fix_clock
from tests.session_accounts import trust_session_roles


class CustomerServiceLinkTests(unittest.TestCase):
    """Validate that service and customer records stay in step."""

    def setUp(self):
        """Create two customers, one linked service, and a signed-in client."""
        trust_session_roles(self)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        data_dir = Path(self.temp_dir.name)
        self.customer_file = data_dir / "crm" / "customers.json"
        self.service_file = data_dir / "services" / "serviceid.json"
        self._write(self.customer_file, [
            {"uuid": "customer-1", "customer_id": "CID-2026-0001", "first_name": "Ada",
             "last_name": "One", "email": "ada@example.org", "services": ["SRV-2026-0001"]},
            {"uuid": "customer-2", "customer_id": "CID-2026-0002", "first_name": "Ben",
             "last_name": "Two", "email": "ben@example.org", "services": []},
        ])
        self._write(self.service_file, [
            {"uuid": "service-1", "service_id": "SRV-2026-0001", "service_name": "Wiki",
             "customer_id": "CID-2026-0001", "customer_uuid": "customer-1"},
        ])

        app.config["TESTING"] = True
        app.config["SERVER_NAME"] = "localhost.test"
        app.secret_key = "test-secret"
        self.core_config = {
            "customers_file": str(self.customer_file),
            "serviceid_file": str(self.service_file),
        }
        config_patch = patch.dict(app.config, {"LOADED_CONFIG": {"core": self.core_config}})
        config_patch.start()
        self.addCleanup(config_patch.stop)
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]

    @staticmethod
    def _write(path: Path, payload: list[dict]) -> None:
        """Write a JSON file, creating its directory."""
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def _get_customer_services(self) -> list[list[str]]:
        """Return each customer's saved service list, in file order."""
        customers = json.loads(self.customer_file.read_text(encoding="utf-8"))
        return [customer["services"] for customer in customers]

    def _import_csv(self, csv_text: str):
        """Upload CSV text to the ServiceID import form."""
        return self.client.post(
            "/serviceid/import/csv",
            data={"csv_file": (io.BytesIO(csv_text.encode("utf-8")), "services.csv")},
            content_type="multipart/form-data",
        )

    def test_edit_moves_service_between_customers(self):
        """Changing the owner unlinks the old customer and links the new one."""
        response = self.client.post("/serviceid/edit/service-1", data={
            "service_name": "Wiki", "customer_id": "CID-2026-0002", "customer_uuid": "customer-2",
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._get_customer_services(), [[], ["SRV-2026-0001"]])

    def test_create_resolves_customer_from_id(self):
        """A new service is linked using only the customer ID."""
        fix_clock(self, "blueprints.serviceid_module")
        response = self.client.post("/serviceid/submit-new", data={
            "service_name": "Mail", "customer_id": "CID-2026-0002",
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._get_customer_services()[1], ["SRV-2026-0002"])
        services = json.loads(self.service_file.read_text(encoding="utf-8"))
        self.assertEqual(services[1]["customer_uuid"], "customer-2")

    def test_csv_import_links_services(self):
        """Imported services are linked, and an unknown customer is left unlinked."""
        response = self._import_csv(
            "service_id,service_name,customer_id\n"
            "SRV-2026-0050,Chat,CID-2026-0002\n"
            "SRV-2026-0051,Orphan,CID-2026-9999\n"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._get_customer_services(), [["SRV-2026-0001"], ["SRV-2026-0050"]])
        services = json.loads(self.service_file.read_text(encoding="utf-8"))
        self.assertEqual([service["customer_uuid"] for service in services],
                         ["customer-1", "customer-2", ""])

    def test_customer_delete_terminates_linked_services(self):
        """Deleting a customer keeps its services, unlinked and terminated."""
        response = self.client.post("/crm/customer/customer-1/delete")

        self.assertEqual(response.status_code, 302)
        services = json.loads(self.service_file.read_text(encoding="utf-8"))
        self.assertEqual(len(services), 1)
        self.assertEqual(services[0]["customer_uuid"], "")
        self.assertEqual(services[0]["provisioning_status"], "terminated")
        self.assertTrue(services[0]["service_terminated_timestamp"])

    def test_linked_writes_lock_both_files(self):
        """Every write that touches both files holds both locks."""
        requests = (
            ("blueprints.serviceid_module", "/serviceid/submit-new", {"service_name": "Mail"}),
            ("blueprints.serviceid_module", "/serviceid/edit/service-1", {"service_name": "Wiki"}),
            ("blueprints.serviceid_module", "/serviceid/import/csv", {}),
            ("blueprints.serviceid_module", "/serviceid/delete/service-1", {}),
            ("blueprints.crm_module", "/crm/customer/customer-1/delete", {}),
        )
        for module_name, url, form in requests:
            with self.subTest(url=url), patch(
                f"{module_name}.request_transaction", side_effect=request_transaction
            ) as transaction:
                self.client.post(url, data=form)
                locked_paths = {store.store.path for store in transaction.call_args.args}
                self.assertEqual(locked_paths, {self.customer_file, self.service_file})

    def test_customer_profile_survives_missing_service_configuration(self):
        """A ServiceID configuration error does not break the customer page."""
        del self.core_config["serviceid_file"]

        with self.assertLogs("blueprints.crm_module", level="ERROR"):
            response = self.client.get("/crm/profile/customer-1")

        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
