#!/usr/bin/env python3
import csv
import hashlib
import io
import logging
import os
import uuid
from datetime import datetime

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from local_handlers.auth_decorators import ROLE_ITSM_TECH, role_required
from local_handlers.local_config_loader import load_core_config
from local_handlers.request_transaction import request_transaction
from local_handlers.serviceid_schema import (
    APP_PROFILES,
    SECTIONS,
    is_terminated,
    normalize_service_record,
    validate_form,
)
from local_handlers.utils import resolve_preferred_name
from storage.service_appid_store import ServiceAppIdStore

logger = logging.getLogger(__name__)

def _pseudonymize_actor(name: str | None) -> str:
    """Return a stable opaque actor id for logging."""
    if not name:
        return "actor_unknown"
    safe_name = str(name).strip()
    if not safe_name:
        return "actor_unknown"
    salt = os.getenv("LOG_SALT", "")
    short_hash = hashlib.sha256((safe_name + salt).encode("utf-8")).hexdigest()[:8]
    return f"actor_{short_hash}"

def _get_config():
    """Return loaded app config or fallback loader."""
    cfg = current_app.config.get("LOADED_CONFIG")
    if cfg is None:
        logger.debug("SERVICEID MODULE - Falling back to legacy core config loader")
        cfg = load_core_config()
    return cfg

def _get_service_appid_store():
    """Return the configured service store instance with legacy compatibility."""
    cfg = _get_config()
    core_cfg = cfg.get("core", {})
    service_file = core_cfg.get("serviceid_file") or core_cfg.get("serviceid_appid_file")
    logger.debug("SERVICEID MODULE - Opening service store file=%s", service_file)
    return ServiceAppIdStore(service_file)

def _get_linked_stores():
    """Return the service and customer stores, which service writes update together."""
    from blueprints.crm_module import _get_crm_store

    return _get_service_appid_store(), _get_crm_store()

def _resolve_customer_uuid_from_id(normalized_customer_id: str) -> str:
    """Return the matching customer UUID for a customer_id when one exists."""
    if not normalized_customer_id:
        logger.debug("SERVICEID MODULE - Customer ID resolution skipped; empty input")
        return ""

    from blueprints.crm_module import load_customers_file

    customers = load_customers_file()
    for customer in customers:
        if str(customer.get("customer_id") or "") == normalized_customer_id:
            resolved_uuid = str(customer.get("uuid") or "")
            logger.debug("SERVICEID MODULE - Resolved customer_id=%s to uuid=%s", normalized_customer_id, resolved_uuid)
            return resolved_uuid

    logger.warning("SERVICEID MODULE - Unable to resolve customer_id=%s to customer_uuid", normalized_customer_id)
    return ""

def _sync_customer_service_links(service_record: dict, previous_customer_uuid: str | None = None) -> None:
    """Keep the linked customer record aligned with the service list."""
    from blueprints.crm_module import load_customers_file, save_customers_file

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


serviceid_module_bp = Blueprint("serviceid_module", __name__, url_prefix="/serviceid")

# use @role_required(ROLE_ITSM_TECH)
def load_service_appids():
    """Load and return configured service records."""
    store = _get_service_appid_store()
    services = [
        normalize_service_record(service)
        for service in store.load_all()
    ]
    logger.debug("SERVICEID MODULE - Loaded %s service records", len(services))
    return services

def generate_service_id(services):
    """Return the next service identifier in the SRV-YYYY-#### format."""
    current_year = datetime.now().strftime("%Y")
    highest_number = 0

    for service in services:
        service_id = str(service.get("service_id") or "")
        if not service_id:
            continue

        prefix = "SRV-" if service_id.startswith("SRV-") else "APP-" if service_id.startswith("APP-") else ""
        if not prefix:
            continue

        parts = service_id.split("-")
        if len(parts) != 3:
            continue

        try:
            candidate = int(parts[2])
        except ValueError:
            continue

        highest_number = max(highest_number, candidate)

    next_service_id = f"SRV-{current_year}-{highest_number + 1:04d}"
    logger.debug("SERVICEID MODULE - Generated service identifier=%s", next_service_id)
    return next_service_id

def _is_terminated_service(service: dict) -> bool:
    """Return True when a service record should be hidden by default."""
    return is_terminated(service)


def _first_csv_value(row: dict, *field_names: str) -> str:
    """Return the first non-empty value from a CSV row."""
    for field_name in field_names:
        raw_value = row.get(field_name)
        if raw_value is None:
            continue
        value = str(raw_value).strip()
        if value:
            return value
    return ""


def _schema_form_from_legacy(
    values: dict,
    existing: dict | None = None,
    preserve_empty: bool = False,
) -> dict:
    """Map old form and CSV keys to the registered schema keys."""
    schema_form = {}
    for section in SECTIONS:
        for field in section.fields:
            if field.kind == "profile" or field.readonly:
                continue
            if field.key in values:
                value = str(values.get(field.key) or "").strip()
                if preserve_empty or value:
                    schema_form[field.key] = value
                continue
            value = _first_csv_value(values, *field.legacy_aliases)
            if value != "":
                schema_form[field.key] = value

    existing_profile = ""
    if existing:
        existing_profile = str(
            existing.get("app_profile", {}).get("profile") or ""
        )
    profile_key = _first_csv_value(values, "app_profile")
    if not profile_key:
        profile_key = _infer_legacy_profile(values, existing_profile)
    schema_form["app_profile"] = profile_key or "none"

    profile = APP_PROFILES.get(schema_form["app_profile"])
    if profile is not None:
        for field in profile.fields:
            form_key = f"app_{field.key}"
            value = _first_csv_value(
                values,
                form_key,
                *field.legacy_aliases,
            )
            if form_key in values and preserve_empty:
                schema_form[form_key] = str(values.get(form_key) or "")
            elif value != "":
                schema_form[form_key] = value

    legacy_status = str(schema_form.get("service_status") or "").lower()
    if legacy_status == "active":
        schema_form["service_status"] = "operational"
    elif legacy_status in {"provisioning", "terminated"}:
        schema_form["service_status"] = "unknown"
        if not schema_form.get("provisioning_status"):
            schema_form["provisioning_status"] = (
                "in_progress"
                if legacy_status == "provisioning"
                else "terminated"
            )
    return schema_form


def _resolve_form_customer(updates: dict[str, object]) -> None:
    """Resolve and normalize a submitted customer relationship."""
    customer_id = str(updates.get("customer_id") or "").strip()
    customer_uuid = str(updates.get("customer_uuid") or "").strip()
    if not customer_uuid and customer_id:
        updates["customer_uuid"] = _resolve_customer_uuid_from_id(customer_id)


def _apply_validated_form(
    existing: dict,
    form: dict,
    actor: str,
    is_new: bool,
) -> tuple[dict, dict[str, str]]:
    """Return a normalized record updated from validated form values."""
    schema_form = _schema_form_from_legacy(
        form,
        existing,
        preserve_empty=True,
    )
    updates, errors = validate_form(schema_form, None if is_new else existing)
    if errors:
        return existing, errors

    _resolve_form_customer(updates)
    updated = normalize_service_record(existing)
    updated.update(updates)
    timestamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    updated["service_updated_timestamp"] = timestamp
    updated["last_modified_by"] = actor
    if is_new:
        updated["service_created_timestamp"] = timestamp
        updated["created_by"] = actor
    if updated["provisioning_status"] == "terminated":
        updated.setdefault("service_terminated_timestamp", timestamp)
    return updated, {}


def _service_form_error(
    actor: str,
    form: dict,
    errors: dict[str, str],
    service: dict | None = None,
    message: str | None = None,
    status_code: int = 400,
):
    """Render a submitted service form with validation errors."""
    from blueprints.crm_module import load_customers_file

    display_service = normalize_service_record(service or {})
    display_service.update(form)
    if message is None:
        message = "; ".join(
            f"{field_name}: {error}"
            for field_name, error in errors.items()
        )
    return render_template(
        "serviceid/submit_new.html",
        error=message,
        errors=errors,
        submitted_form=form,
        sections=SECTIONS,
        app_profiles=APP_PROFILES,
        default_service=normalize_service_record({}),
        service=display_service if service else None,
        loggedInTech=actor,
        customers=load_customers_file(),
        selected_customer_id=str(form.get("customer_id") or ""),
        selected_customer_uuid=str(form.get("customer_uuid") or ""),
    ), status_code


def _infer_legacy_profile(values: dict, existing_profile: str) -> str:
    """Infer an application profile for the current legacy form."""
    if existing_profile and existing_profile != "none":
        return existing_profile
    service_type = _first_csv_value(values, "service_type", "type").lower()
    profile_by_type = {
        "game_server": "minecraft",
        "web_server": "web_server",
        "nextcloud": "nextcloud",
    }
    if service_type in profile_by_type:
        return profile_by_type[service_type]
    nextcloud_profile = APP_PROFILES["nextcloud"]
    for field in nextcloud_profile.fields:
        if field.key == "version":
            continue
        value = _first_csv_value(
            values,
            f"app_{field.key}",
            *field.legacy_aliases,
        )
        if value not in ("", "0"):
            return "nextcloud"
    for profile_key, profile in APP_PROFILES.items():
        if profile_key in {"none", "nextcloud"}:
            continue
        for field in profile.fields:
            value = _first_csv_value(
                values,
                f"app_{field.key}",
                *field.legacy_aliases,
            )
            if value not in ("", "0"):
                return profile_key
    return "none"


def _build_service_from_csv_row(service: dict, row: dict, now_timestamp: str) -> dict:
    """Return a service record updated from CSV values."""
    updated_service = normalize_service_record(service)
    schema_form = _schema_form_from_legacy(row, updated_service)
    updates, errors = validate_form(schema_form, updated_service)
    if errors:
        error_summary = "; ".join(
            f"{field_name}: {message}"
            for field_name, message in errors.items()
        )
        raise ValueError(error_summary)

    updated_service.update(updates)
    created_timestamp = _first_csv_value(
        row,
        "service_created_timestamp",
        "created",
    )
    if not updated_service.get("service_created_timestamp"):
        updated_service["service_created_timestamp"] = (
            created_timestamp or now_timestamp
        )
    terminated_timestamp = _first_csv_value(
        row,
        "service_terminated_timestamp",
        "terminated",
    )
    if terminated_timestamp:
        updated_service["service_terminated_timestamp"] = (
            terminated_timestamp
        )
        updated_service["provisioning_status"] = "terminated"
    updated_service["service_updated_timestamp"] = now_timestamp
    return updated_service


@serviceid_module_bp.route("/import/csv", methods=["GET", "POST"])
@role_required(ROLE_ITSM_TECH)
def import_services_csv():
    """Import service records from a CSV upload."""
    with request_transaction(*_get_linked_stores()):
        return _import_services_csv()


def _import_services_csv():
    """Import service records from a CSV upload."""
    actor = resolve_preferred_name(str(session.get("technician") or ""))
    if request.method == "GET":
        logger.info("SERVICEID MODULE - CSV import form opened actor=%s", _pseudonymize_actor(actor))
        return render_template(
            "serviceid/import_csv.html",
            loggedInTech=actor,
        )

    uploaded_file = request.files.get("csv_file")
    if uploaded_file is None or not uploaded_file.filename:
        logger.warning("SERVICEID MODULE - CSV import rejected actor=%s reason=missing_file", _pseudonymize_actor(actor))
        return render_template(
            "serviceid/import_csv.html",
            loggedInTech=actor,
            error="Choose a CSV file to import.",
        ), 400

    raw_csv = uploaded_file.stream.read().decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(raw_csv))
    if not reader.fieldnames:
        logger.warning("SERVICEID MODULE - CSV import rejected actor=%s reason=missing_headers", _pseudonymize_actor(actor))
        return render_template(
            "serviceid/import_csv.html",
            loggedInTech=actor,
            error="The CSV file must include a header row.",
        ), 400

    services = load_service_appids()
    imported_count = 0
    updated_count = 0
    row_errors = []
    pending_syncs = []
    now_timestamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    for row_number, row in enumerate(reader, start=2):
        if not any(str(value).strip() for value in row.values() if value is not None):
            continue

        service_uuid = _first_csv_value(row, "uuid")
        service_id = _first_csv_value(row, "service_id", "app_id", "id")
        service = None
        previous_customer_uuid = None

        if service_uuid:
            service = next((record for record in services if str(record.get("uuid") or "") == service_uuid), None)
        if service is None and service_id:
            service = next((record for record in services if str(record.get("service_id") or record.get("app_id") or record.get("id") or "") == service_id), None)

        is_new_record = service is None
        if service is None:
            if not _first_csv_value(row, "service_name", "name"):
                row_errors.append(f"Row {row_number}: service_name is required.")
                continue

            service = {"uuid": service_uuid or str(uuid.uuid4())}
            if not service_id:
                service_id = generate_service_id(services)
            service["service_id"] = service_id
            imported_count += 1
            services.append(service)
        else:
            previous_customer_uuid = str(service.get("customer_uuid") or "").strip() or None

        try:
            updated_service = _build_service_from_csv_row(service, row, now_timestamp)
        except ValueError as exc:
            row_errors.append(f"Row {row_number}: {exc}")
            if is_new_record and service in services:
                services.remove(service)
                imported_count = max(imported_count - 1, 0)
            continue

        if not is_new_record:
            updated_count += 1

        if not updated_service.get("service_id"):
            updated_service["service_id"] = generate_service_id(services)

        if not updated_service.get("customer_uuid") and updated_service.get("customer_id"):
            updated_service["customer_uuid"] = _resolve_customer_uuid_from_id(str(updated_service.get("customer_id") or ""))

        if is_new_record:
            service.clear()
            service.update(updated_service)
        else:
            service.clear()
            service.update(updated_service)

        pending_syncs.append((service, previous_customer_uuid))

    if imported_count or updated_count:
        store = _get_service_appid_store()
        try:
            store.save_all(services)
        except Exception:
            logger.exception("SERVICEID MODULE - CSV import failed actor=%s", _pseudonymize_actor(actor))
            raise

        for service, previous_customer_uuid in pending_syncs:
            _sync_customer_service_links(service, previous_customer_uuid=previous_customer_uuid)

    logger.info(
        "SERVICEID MODULE - CSV import processed actor=%s imported=%s updated=%s errors=%s",
        _pseudonymize_actor(actor),
        imported_count,
        updated_count,
        len(row_errors),
    )
    return render_template(
        "serviceid/import_csv.html",
        loggedInTech=actor,
        imported_count=imported_count,
        updated_count=updated_count,
        row_errors=row_errors,
    )

@serviceid_module_bp.route("/", methods=["GET"])
@role_required(ROLE_ITSM_TECH)
def serviceid_dashboard():
    """Render the service dashboard view."""
    actor = resolve_preferred_name(str(session.get("technician") or ""))
    show_all = request.args.get("show_all") == "1"
    services = load_service_appids()
    displayed_services = services if show_all else [
        service for service in services if not _is_terminated_service(service)
    ]
    logger.info(
        "SERVICEID MODULE - Dashboard loaded actor=%s total_services=%s visible_services=%s show_all=%s",
        _pseudonymize_actor(actor),
        len(services),
        len(displayed_services),
        show_all,)
    return render_template(
        "serviceid/dashboard.html",
        services=displayed_services,
        loggedInTech=actor,
        show_all=show_all,)

@serviceid_module_bp.route("/profile/<uuid>", methods=["GET"])
@role_required(ROLE_ITSM_TECH)
def service_profile(uuid):
    """Render the profile for a single service record."""
    actor = resolve_preferred_name(str(session.get("technician") or ""))
    services = load_service_appids()
    service = next((record for record in services if record.get("uuid") == uuid), None)
    if service is None:
        logger.warning("SERVICEID MODULE - Profile lookup failed actor=%s uuid=%s", _pseudonymize_actor(actor), uuid)
        return render_template("errors/404.html"), 404
    logger.info("SERVICEID MODULE - Service profile viewed actor=%s service_id=%s uuid=%s", _pseudonymize_actor(actor), service.get("service_id"), uuid)
    return render_template(
        "serviceid/profile.html",
        sections=SECTIONS,
        app_profiles=APP_PROFILES,
        service=service,
        loggedInTech=actor,)

@serviceid_module_bp.route("/edit/<uuid>", methods=["GET", "POST"])
@role_required(ROLE_ITSM_TECH)
def edit_service(uuid):
    """Render and process the service edit form for a given record."""
    with request_transaction(*_get_linked_stores()):
        return _edit_service(uuid)


def _edit_service(uuid):
    """Render and process the service edit form for a given record."""
    actor = resolve_preferred_name(str(session.get("technician") or ""))
    services = load_service_appids()
    service = next((record for record in services if record.get("uuid") == uuid), None)
    if service is None:
        logger.warning("SERVICEID MODULE - Edit lookup failed actor=%s uuid=%s", _pseudonymize_actor(actor), uuid)
        return render_template("errors/404.html"), 404

    if request.method == "GET":
        logger.info("SERVICEID MODULE - Edit form opened actor=%s service_id=%s uuid=%s", _pseudonymize_actor(actor), service.get("service_id"), uuid)
        from blueprints.crm_module import load_customers_file
        return render_template(
            "serviceid/submit_new.html",
            sections=SECTIONS,
            app_profiles=APP_PROFILES,
            service=service,
            loggedInTech=actor,
            customers=load_customers_file(),
            selected_customer_id=service.get("customer_id"),
            selected_customer_uuid=service.get("customer_uuid"),
        )

    form = request.form.to_dict()
    previous_customer_uuid = str(service.get("customer_uuid") or "").strip()
    updated_service, errors = _apply_validated_form(
        service,
        form,
        actor,
        is_new=False,
    )
    if errors:
        logger.warning(
            "SERVICEID MODULE - Service update rejected actor=%s "
            "service_id=%s invalid_fields=%s",
            _pseudonymize_actor(actor),
            service.get("service_id"),
            sorted(errors),
        )
        return _service_form_error(actor, form, errors, service)

    store = _get_service_appid_store()
    try:
        updated_services = [
            updated_service
            if record.get("uuid") == uuid
            else record
            for record in services
        ]
        store.save_all(updated_services)
    except Exception:
        logger.exception("SERVICEID MODULE - Service update failed actor=%s service_id=%s uuid=%s", _pseudonymize_actor(actor), service.get("service_id"), uuid)
        return _service_form_error(
            actor,
            form,
            {},
            service,
            "The ServiceID record could not be saved. Please try again.",
            status_code=503,
        )

    try:
        _sync_customer_service_links(
            updated_service,
            previous_customer_uuid=previous_customer_uuid or None,
        )
    except Exception:
        logger.exception(
            "SERVICEID MODULE - Service update link sync failed "
            "actor=%s service_id=%s uuid=%s",
            _pseudonymize_actor(actor),
            updated_service.get("service_id"),
            uuid,
        )
        try:
            store.save_all(services)
        except Exception:
            logger.exception(
                "SERVICEID MODULE - Service update rollback failed "
                "actor=%s service_id=%s uuid=%s",
                _pseudonymize_actor(actor),
                updated_service.get("service_id"),
                uuid,
            )
        return _service_form_error(
            actor,
            form,
            {},
            service,
            "The ServiceID record could not be saved. Please try again.",
            status_code=503,
        )

    service.clear()
    service.update(updated_service)

    logger.info("SERVICEID MODULE - Service updated actor=%s service_id=%s uuid=%s", _pseudonymize_actor(actor), service.get("service_id"), uuid)
    flash(f"ServiceID {service.get('service_id') or uuid} updated.", "success")
    return redirect(url_for("serviceid_module.service_profile", uuid=uuid))


@serviceid_module_bp.route("/delete/<uuid>", methods=["POST"])
@role_required(ROLE_ITSM_TECH)
def delete_service(uuid):
    """Delete a service record and unlink it from the owning customer."""
    with request_transaction(*_get_linked_stores()):
        return _delete_service(uuid)


def _delete_service(uuid):
    """Delete a service record and unlink it from the owning customer."""
    actor = resolve_preferred_name(str(session.get("technician") or ""))
    services = load_service_appids()
    service = next((record for record in services if record.get("uuid") == uuid), None)
    if service is None:
        logger.warning("SERVICEID MODULE - Delete lookup failed actor=%s uuid=%s", _pseudonymize_actor(actor), uuid)
        return render_template("errors/404.html"), 404

    previous_customer_uuid = str(service.get("customer_uuid") or "").strip() or None
    services = [record for record in services if record.get("uuid") != uuid]

    store = _get_service_appid_store()
    try:
        store.save_all(services)
    except Exception:
        logger.exception("SERVICEID MODULE - Service delete failed actor=%s service_id=%s uuid=%s", _pseudonymize_actor(actor), service.get("service_id"), uuid)
        raise

    if previous_customer_uuid:
        _sync_customer_service_links({"service_id": service.get("service_id"), "customer_uuid": ""}, previous_customer_uuid=previous_customer_uuid)

    logger.info("SERVICEID MODULE - Service deleted actor=%s service_id=%s uuid=%s", _pseudonymize_actor(actor), service.get("service_id"), uuid)
    return redirect(url_for("serviceid_module.serviceid_dashboard"))

@serviceid_module_bp.route("/submit-new", methods=["GET", "POST"])
@role_required(ROLE_ITSM_TECH)
def new_service():
    """Render and process the service creation form."""
    with request_transaction(*_get_linked_stores()):
        return _new_service()


def _new_service():
    """Render and process the service creation form."""
    actor = resolve_preferred_name(str(session.get("technician") or ""))
    if request.method == "GET":
        logger.info("SERVICEID MODULE - New service form opened actor=%s", _pseudonymize_actor(actor))
        from blueprints.crm_module import load_customers_file
        return render_template(
            "serviceid/submit_new.html",
            sections=SECTIONS,
            app_profiles=APP_PROFILES,
            default_service=normalize_service_record({}),
            loggedInTech=actor,
            customers=load_customers_file(),)

    form = request.form.to_dict()
    services = load_service_appids()
    new_record = normalize_service_record({
        "uuid": str(uuid.uuid4()),
        "service_id": generate_service_id(services),
    })
    new_record, errors = _apply_validated_form(
        new_record,
        form,
        actor,
        is_new=True,
    )
    if errors:
        logger.warning(
            "SERVICEID MODULE - Service creation rejected actor=%s "
            "invalid_fields=%s",
            _pseudonymize_actor(actor),
            sorted(errors),
        )
        return _service_form_error(actor, form, errors)

    services.append(new_record)
    store = _get_service_appid_store()
    try:
        store.save_all(services)
    except Exception:
        logger.exception(
            "SERVICEID MODULE - Service creation failed actor=%s "
            "service_id=%s",
            _pseudonymize_actor(actor),
            new_record.get("service_id"),
        )
        return _service_form_error(
            actor,
            form,
            {},
            None,
            "The ServiceID record could not be saved. Please try again.",
            status_code=503,
        )

    try:
        _sync_customer_service_links(new_record)
    except Exception:
        logger.exception(
            "SERVICEID MODULE - Service creation link sync failed "
            "actor=%s service_id=%s",
            _pseudonymize_actor(actor),
            new_record.get("service_id"),
        )
        services = [
            record
            for record in services
            if record.get("uuid") != new_record.get("uuid")
        ]
        try:
            store.save_all(services)
        except Exception:
            logger.exception(
                "SERVICEID MODULE - Service creation rollback failed "
                "actor=%s service_id=%s",
                _pseudonymize_actor(actor),
                new_record.get("service_id"),
            )
        return _service_form_error(
            actor,
            form,
            {},
            None,
            "The ServiceID record could not be saved. Please try again.",
            status_code=503,
        )

    logger.info(
        "SERVICEID MODULE - Service created actor=%s service_id=%s "
        "service_name=%s",
        _pseudonymize_actor(actor),
        new_record.get("service_id"),
        new_record.get("service_name"),
    )
    flash(f"ServiceID {new_record.get('service_id')} created.", "success")
    return redirect(url_for("serviceid_module.serviceid_dashboard"))
