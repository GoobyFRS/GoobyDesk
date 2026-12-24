#!/usr/bin/env python3
"""Keep CRM customers and ServiceID records linked.

Shared by the CRM and ServiceID blueprints. A customer lists its service IDs
and a service stores its customer's UUID, so some writes change both files.
Hold both locks for those writes; see ``get_linked_stores``.
"""
from __future__ import annotations

import logging
from datetime import datetime

from local_handlers.local_config_loader import get_loaded_config
from local_handlers.serviceid_schema import mark_service_terminated, normalize_service_record
from storage.crm_store import CrmStore
from storage.serviceid_store import ServiceIdStore, resolve_serviceid_file

logger = logging.getLogger(__name__)


def get_crm_store() -> CrmStore:
    """Return a CrmStore instance from loaded config."""
    core_cfg = get_loaded_config()
    customers_file = core_cfg["core"]["customers_file"]
    logger.debug("CRM MODULE - Opening CRM store for file=%s", customers_file)
    return CrmStore(customers_file)


def get_serviceid_store() -> ServiceIdStore:
    """Return the configured service store instance with legacy compatibility."""
    cfg = get_loaded_config()
    service_file = resolve_serviceid_file(cfg.get("core", {}))
    logger.debug("SERVICEID MODULE - Opening service store file=%s", service_file)
    return ServiceIdStore(service_file)


def get_linked_stores() -> tuple[ServiceIdStore, CrmStore]:
    """Return the service and customer stores, which service writes update together."""
    return get_serviceid_store(), get_crm_store()


def load_customers_file() -> list[dict]:
    """Load and return all customer records from the CRM store."""
    store = get_crm_store()
    customers = store.load_all()
    logger.debug("CRM MODULE - Loaded %s customer records", len(customers))
    return customers


def save_customers_file(customers: list[dict]) -> None:
    """Persist the full customers list to the CRM store."""
    store = get_crm_store()
    store.save_all(customers)
    logger.debug("CRM MODULE - Persisted %s customer records", len(customers))


def load_services() -> list[dict]:
    """Load and return configured service records."""
    store = get_serviceid_store()
    services = [
        normalize_service_record(service)
        for service in store.load_all()
    ]
    logger.debug("SERVICEID MODULE - Loaded %s service records", len(services))
    return services


def resolve_customer_uuid_from_id(normalized_customer_id: str) -> str:
    """Return the matching customer UUID for a customer_id when one exists."""
    if not normalized_customer_id:
        logger.debug("SERVICEID MODULE - Customer ID resolution skipped; empty input")
        return ""

    customers = load_customers_file()
    for customer in customers:
        if str(customer.get("customer_id") or "") == normalized_customer_id:
            resolved_uuid = str(customer.get("uuid") or "")
            logger.debug("SERVICEID MODULE - Resolved customer_id=%s to uuid=%s", normalized_customer_id, resolved_uuid)
            return resolved_uuid

    logger.warning("SERVICEID MODULE - Unable to resolve customer_id=%s to customer_uuid", normalized_customer_id)
    return ""


def sync_customer_service_links(service_record: dict, previous_customer_uuid: str | None = None) -> None:
    """Keep the linked customer record aligned with the service list."""
    service_id = str(service_record.get("service_id") or "").strip()
    if not service_id:
        logger.warning("SERVICEID MODULE - Service link sync skipped; missing service_id")
        return

    customers = load_customers_file()
    customer_uuid = str(service_record.get("customer_uuid") or "").strip()
    for customer in customers:
        customer_uuid_value = str(customer.get("uuid") or "")
        services = customer.get("services")
        if not isinstance(services, list):
            customer["services"] = []
            services = customer["services"]

        if previous_customer_uuid and customer_uuid_value == previous_customer_uuid and service_id in services:
            services.remove(service_id)

        if customer_uuid and customer_uuid_value == customer_uuid and service_id not in services:
            services.append(service_id)

    save_customers_file(customers)
    logger.debug("SERVICEID MODULE - Synced linked services for service_id=%s customer_uuid=%s", service_id, customer_uuid)


def terminate_customer_services(customer_uuid: str) -> None:
    """Orphan linked service records when a customer is deleted."""
    if not customer_uuid:
        return

    store = get_serviceid_store()
    services = load_services()
    changed = False
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for service in services:
        if str(service.get("customer_uuid") or "") == customer_uuid:
            service["customer_uuid"] = ""
            mark_service_terminated(service, now)
            changed = True

    if changed:
        store.save_all(services)
