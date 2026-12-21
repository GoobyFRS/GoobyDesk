#!/usr/bin/env python3
"""Schema and validation helpers for universal ServiceID records."""
from __future__ import annotations

import copy
import ipaddress
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urlparse

from local_handlers.validation import is_valid_email


@dataclass(frozen=True)
class FieldSpec:
    """Describe one editable or displayed ServiceID field."""

    key: str
    label: str
    kind: str
    required: bool = False
    choices: tuple[tuple[str, str], ...] = ()
    max_length: int = 128
    min_value: float | None = None
    max_value: float | None = None
    readonly: bool = False
    legacy_aliases: tuple[str, ...] = ()
    default: Any = None


@dataclass(frozen=True)
class SectionSpec:
    """Describe an ordered group of universal ServiceID fields."""

    key: str
    title: str
    fields: tuple[FieldSpec, ...]


@dataclass(frozen=True)
class AppProfileSpec:
    """Describe the fields owned by an application profile."""

    key: str
    label: str
    fields: tuple[FieldSpec, ...]


GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})
SERVICE_TYPE_CHOICES = (
    ("application_server", "Application Server"),
    ("game_server", "Game Server"),
    ("web_server", "Web Server"),
    ("other", "Other"),
)
HOSTING_TYPE_CHOICES = (
    ("virtual_machine", "Virtual Machine"),
    ("container", "Container"),
    ("bare_metal", "Bare Metal"),
    ("instance", "Instance"),
    ("static_site", "Static Site"),
    ("other", "Other"),
)
WEB_SERVER_ENGINE_CHOICES = (
    ("caddy", "Caddy"),
    ("nginx", "NGINX"),
    ("apache", "Apache"),
    ("litespeed", "LiteSpeed"),
    ("lighttpd", "Lighttpd"),
    ("other", "Other"),
)
PLATFORM_CHOICES = (
    ("local", "Local"),
    ("aws", "AWS"),
    ("gcp", "GCP"),
    ("linode", "Linode"),
    ("oracle", "Oracle"),
    ("other", "Other"),
)
HEALTH_CHOICES = (
    ("operational", "Operational"),
    ("degraded", "Degraded"),
    ("maintenance", "Maintenance"),
    ("outage", "Outage"),
    ("unknown", "Unknown"),
)
PROVISIONING_CHOICES = (
    ("pending", "Pending"),
    ("in_progress", "In Progress"),
    ("provisioned", "Provisioned"),
    ("failed", "Failed"),
    ("terminated", "Terminated"),
)
PROVISION_SOURCE_CHOICES = (
    ("manual", "Manual"),
    ("pipeline", "Pipeline"),
    ("cli_api", "CLI/API"),
    ("script", "Script"),
    ("other", "Other"),
)
SLA_CHOICES = (
    ("none", "None"),
    ("best_effort", "Best Effort"),
    ("one_hour", "One Hour"),
    ("five_nines", "Five Nines"),
)
ENVIRONMENT_CHOICES = (
    ("production", "Production"),
    ("staging", "Staging"),
    ("development", "Development"),
    ("test", "Test"),
)


SECTIONS = (
    SectionSpec(
        "identity",
        "Service Identity",
        (
            FieldSpec("service_name", "Service Name", "text", required=True,
                      legacy_aliases=("name",)),
            FieldSpec("service_id", "Service ID", "text", readonly=True),
            FieldSpec("uuid", "UUID", "text", readonly=True),
            FieldSpec("service_sku", "Service SKU", "text",
                      legacy_aliases=("sku",)),
            FieldSpec("service_type", "Service Type", "enum",
                      choices=SERVICE_TYPE_CHOICES,
                      legacy_aliases=("type",)),
            FieldSpec("service_description", "Description", "textarea",
                      max_length=2048, legacy_aliases=("description",)),
            FieldSpec("environment", "Environment", "enum",
                      choices=ENVIRONMENT_CHOICES),
            FieldSpec("tags", "Tags", "tags"),
        ),
    ),
    SectionSpec(
        "ownership",
        "Support and Ownership",
        (
            FieldSpec("customer_id", "Customer ID", "text"),
            FieldSpec("customer_uuid", "Customer UUID", "text"),
            FieldSpec("assigned_technician", "Assigned Technician", "text"),
            FieldSpec("support_team", "Support Team", "text"),
            FieldSpec("support_contact_email", "Support Email", "email"),
            FieldSpec("sla_tier", "SLA Tier", "enum", choices=SLA_CHOICES),
        ),
    ),
    SectionSpec(
        "infrastructure",
        "Infra and Hosting",
        (
            FieldSpec("platform", "Platform", "enum", choices=PLATFORM_CHOICES),
            FieldSpec("hosting_type", "Hosting Type", "enum",
                      choices=HOSTING_TYPE_CHOICES,
                      legacy_aliases=("server_type",)),
            FieldSpec("region", "Region ID", "text"),
            FieldSpec("cluster_id", "Cluster ID", "text"),
            FieldSpec("node_id", "Node ID", "text"),
            FieldSpec("firewall_id", "Firewall ID", "text"),
            FieldSpec("allocated_cpu_cores", "Allocated CPU Cores", "float",
                      min_value=0, max_value=1024, legacy_aliases=("cpu_cores",)),
            FieldSpec("allocated_ram_mb", "Allocated RAM (MB)", "int",
                      min_value=0, legacy_aliases=("memory_mb",)),
            FieldSpec("allocated_disk_gb", "Allocated Disk (GB)", "int",
                      min_value=0, legacy_aliases=("disk_gb",)),
        ),
    ),
    SectionSpec(
        "network",
        "Network and Connectivity",
        (
            FieldSpec("service_subdomain", "Service Hostname", "hostname",
                      max_length=253,
                      legacy_aliases=("hostname", "subdomain")),
            FieldSpec("service_ip", "Service IPv4", "ipv4",
                      legacy_aliases=("ip_address",)),
            FieldSpec("service_ipv6", "Service IPv6", "ipv6",
                      legacy_aliases=("ipv6_address",)),
            FieldSpec("allocated_ports", "Allocated Ports", "ports"),
            FieldSpec("homepage_url", "Homepage URL", "url", max_length=2048),
            FieldSpec("management_url", "Management URL", "url", max_length=2048),
            FieldSpec("github_repo_url", "GitHub Repository", "github_url",
                      max_length=2048),
        ),
    ),
    SectionSpec(
        "application",
        "App and Service Configuration",
        (FieldSpec("app_profile", "Application Profile", "profile"),),
    ),
    SectionSpec(
        "health",
        "Operational Status and Health",
        (
            FieldSpec("service_status", "Service Health", "enum",
                      choices=HEALTH_CHOICES, legacy_aliases=("status",)),
            FieldSpec("status_reason", "Status Reason", "textarea",
                      max_length=2048),
            FieldSpec("monitoring_enabled", "Monitoring Enabled", "bool"),
            FieldSpec("backup_enabled", "Backup Enabled", "bool"),
        ),
    ),
    SectionSpec(
        "lifecycle",
        "Maintenance and Lifecycle",
        (
            FieldSpec("provisioning_status", "Deployment Status", "enum",
                      choices=PROVISIONING_CHOICES),
            FieldSpec("service_provision_source", "Provision Source", "enum",
                      choices=PROVISION_SOURCE_CHOICES),
            FieldSpec("maintenance_window", "Maintenance Window", "text"),
            FieldSpec("maintenance_notifications",
                      "Maintenance Notifications", "bool"),
            FieldSpec("service_created_timestamp", "Created", "datetime",
                      readonly=True, legacy_aliases=("created",)),
            FieldSpec("service_updated_timestamp", "Last Modified", "datetime",
                      readonly=True, legacy_aliases=("updated",)),
            FieldSpec("service_terminated_timestamp", "Terminated", "datetime",
                      readonly=True, legacy_aliases=("terminated",)),
            FieldSpec("created_by", "Created By", "text", readonly=True),
            FieldSpec("last_modified_by", "Last Modified By", "text",
                      readonly=True),
        ),
    ),
)


APP_PROFILES = {
    "none": AppProfileSpec("none", "No Application Profile", ()),
    "minecraft": AppProfileSpec(
        "minecraft",
        "Minecraft",
        (
            FieldSpec("version", "Version", "text",
                      legacy_aliases=("minecraft_version",)),
            FieldSpec("mod_loader", "Mod Loader", "text"),
            FieldSpec("modpack_name", "Modpack Name", "text",
                      legacy_aliases=("modpack_name", "modpack")),
            FieldSpec("player_limit", "Player Limit", "int", min_value=0,
                      legacy_aliases=("player_limit",)),
            FieldSpec("rcon_port", "RCON Port", "int", min_value=1,
                      max_value=65535, legacy_aliases=("service_rcon_port",)),
            FieldSpec("rcon_password", "RCON Password", "secret",
                      max_length=512,
                      legacy_aliases=("service_rcon_pwd", "rcon_pwd")),
        ),
    ),
    "mumble": AppProfileSpec(
        "mumble",
        "Mumble",
        (
            FieldSpec("max_users", "Maximum Users", "int", min_value=0),
            FieldSpec("server_password", "Server Password", "secret",
                      max_length=512),
            FieldSpec("welcome_text", "Welcome Text", "textarea",
                      max_length=2048),
        ),
    ),
    "web_server": AppProfileSpec(
        "web_server",
        "Web Server",
        (
            FieldSpec(
                "engine",
                "Web Server Engine",
                "enum",
                choices=WEB_SERVER_ENGINE_CHOICES,
                legacy_aliases=("web_server_engine",),
                default="caddy",
            ),
            FieldSpec("document_root", "Document Root", "text",
                      max_length=1024),
        ),
    ),
    "nextcloud": AppProfileSpec(
        "nextcloud",
        "Nextcloud",
        (
            FieldSpec("version", "Version", "text",
                      legacy_aliases=("nextcloud_version",)),
            FieldSpec("data_directory", "Data Directory", "text",
                      legacy_aliases=("nextcloud_data_directory",)),
            FieldSpec("admin_url", "Admin URL", "url", max_length=2048,
                      legacy_aliases=("nextcloud_admin_url",)),
        ),
    ),
}


_HOSTNAME_PATTERN = re.compile(
    r"^(?=.{1,253}\.?$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}"
    r"[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}"
    r"[A-Za-z0-9])?\.?$"
)
_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off", ""}
_MISSING = object()


def _all_universal_fields() -> tuple[FieldSpec, ...]:
    """Return all registered universal fields in display order."""
    return tuple(
        field
        for section in SECTIONS
        for field in section.fields
    )


def _field_map() -> dict[str, FieldSpec]:
    """Return universal field specifications keyed by field name."""
    return {field.key: field for field in _all_universal_fields()}


def _value_for(raw: Mapping[str, Any], field: FieldSpec) -> Any:
    """Return a canonical value or the first populated legacy alias."""
    if field.key in raw:
        return raw[field.key]
    for alias in field.legacy_aliases:
        if alias in raw:
            return raw[alias]
    return _MISSING


def _default_for(field: FieldSpec) -> Any:
    """Return a stable default value for a field."""
    if field.default is not None:
        return copy.deepcopy(field.default)
    if field.kind == "bool":
        return False
    if field.kind in {"tags", "ports"}:
        return []
    if field.kind == "profile":
        return {"profile": "none", "fields": {}}
    if field.key == "environment":
        return "production"
    if field.key == "service_type":
        return "other"
    if field.key == "sla_tier":
        return "none"
    if field.key == "service_status":
        return "unknown"
    if field.key == "provisioning_status":
        return "pending"
    if field.key == "service_provision_source":
        return "manual"
    if field.kind in {"datetime"}:
        return None
    if field.kind in {"int", "float"}:
        return 0
    return ""


def _merge_legacy_extra(raw: Mapping[str, Any],
                        known_keys: set[str]) -> dict[str, Any]:
    """Collect values outside the v2 schema without mutating the input."""
    legacy_extra = copy.deepcopy(raw.get("legacy_extra", {}))
    if not isinstance(legacy_extra, dict):
        legacy_extra = {"value": legacy_extra}
    for key, value in raw.items():
        if key not in known_keys and key != "legacy_extra":
            legacy_extra[key] = copy.deepcopy(value)
    return legacy_extra


def _merge_nested_extra(
    legacy_extra: dict[str, Any],
    raw: Mapping[str, Any],
) -> None:
    """Preserve unrecognized values from known nested legacy sections."""
    resources = raw.get("resources")
    if isinstance(resources, Mapping):
        known = {"cpu_cores", "memory_mb", "disk_gb", "allocated_ports"}
        unknown = {
            key: copy.deepcopy(value)
            for key, value in resources.items()
            if key not in known
        }
        if unknown:
            legacy_extra["resources"] = unknown

    monitoring = raw.get("monitoring")
    if isinstance(monitoring, Mapping):
        known = {
            "enabled",
            "backup_enabled",
            "maintenance_notifications",
        }
        unknown = {
            key: copy.deepcopy(value)
            for key, value in monitoring.items()
            if key not in known
        }
        if unknown:
            legacy_extra["monitoring"] = unknown

    for profile in APP_PROFILES.values():
        nested = raw.get(profile.key)
        if not isinstance(nested, Mapping):
            continue
        known_fields = _profile_source_keys(profile)
        unknown = {
            key: copy.deepcopy(value)
            for key, value in nested.items()
            if key not in known_fields
        }
        if unknown:
            legacy_extra[profile.key] = unknown


def _profile_source_keys(profile: AppProfileSpec) -> set[str]:
    """Return canonical and legacy keys owned by an app profile."""
    keys: set[str] = set()
    for field in profile.fields:
        keys.add(field.key)
        keys.update(field.legacy_aliases)
    return keys


def _nested_fields(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Return flattened universal aliases from known nested seed sections."""
    nested: dict[str, Any] = {}
    resources = raw.get("resources")
    if isinstance(resources, Mapping):
        for key, value in resources.items():
            nested[key] = value
    monitoring = raw.get("monitoring")
    if isinstance(monitoring, Mapping):
        nested.setdefault(
            "monitoring_enabled",
            monitoring.get("enabled", _MISSING),
        )
        nested.setdefault(
            "backup_enabled",
            monitoring.get("backup_enabled", _MISSING),
        )
        nested.setdefault(
            "maintenance_notifications",
            monitoring.get("maintenance_notifications", _MISSING),
        )
    return {key: value for key, value in nested.items()
            if value is not _MISSING}


def _infer_profile(raw: Mapping[str, Any]) -> str:
    """Infer a legacy application's profile identifier."""
    raw_type = str(raw.get("type") or raw.get("service_type") or "").lower()
    if raw_type in APP_PROFILES:
        return raw_type
    for profile_key in APP_PROFILES:
        if isinstance(raw.get(profile_key), Mapping):
            return profile_key
    nextcloud_profile_keys = _profile_source_keys(APP_PROFILES["nextcloud"])
    if any(
        key in raw and raw.get(key) not in (None, "")
        for key in nextcloud_profile_keys - {"version"}
    ):
        return "nextcloud"
    legacy_profile_keys = {
        profile_key: _profile_source_keys(profile)
        for profile_key, profile in APP_PROFILES.items()
        if profile_key not in {"none", "nextcloud"}
    }
    for profile_key, field_keys in legacy_profile_keys.items():
        if any(key in raw and raw.get(key) not in (None, "") for key in field_keys):
            return profile_key
    return "none"


def _normalize_profile_value(field: FieldSpec, value: Any) -> Any:
    """Normalize legacy profile enum labels to canonical choice values."""
    if field.kind != "enum" or value in (None, ""):
        return value

    cleaned_value = str(value).strip()
    folded_value = cleaned_value.casefold()
    for choice, label in field.choices:
        if folded_value in {choice.casefold(), label.casefold()}:
            return choice

    choice_values = {choice for choice, _label in field.choices}
    if "other" in choice_values:
        return "other"
    return cleaned_value


def _profile_payload(raw: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return a normalized profile id and its known field values."""
    explicit = raw.get("app_profile")
    if isinstance(explicit, Mapping):
        profile_key = str(explicit.get("profile") or "none")
        raw_fields = explicit.get("fields")
        fields = copy.deepcopy(raw_fields) if isinstance(raw_fields, Mapping) else {}
    else:
        profile_key = str(explicit or _infer_profile(raw))
        fields = {}

    profile = APP_PROFILES.get(profile_key)
    if profile is None:
        return profile_key, fields

    nested = raw.get(profile_key)
    sources = raw
    if isinstance(nested, Mapping):
        sources = {**raw, **nested}
    for field in profile.fields:
        if field.key in fields:
            fields[field.key] = _normalize_profile_value(
                field,
                fields[field.key],
            )
            continue
        value = _value_for(sources, field)
        if value is not _MISSING:
            fields[field.key] = _normalize_profile_value(
                field,
                copy.deepcopy(value),
            )
        elif field.default is not None:
            fields[field.key] = copy.deepcopy(field.default)
    return profile_key, fields


def _normalize_status_values(normalized: dict[str, Any],
                             raw: Mapping[str, Any]) -> None:
    """Separate legacy health and lifecycle status values."""
    status = str(normalized.get("service_status") or "").lower()
    health_aliases = {
        "active": "operational",
        "healthy": "operational",
        "provisioned": "operational",
        "error": "outage",
    }
    normalized["service_status"] = health_aliases.get(status, status or "unknown")
    if status == "terminated":
        normalized["service_status"] = "unknown"
        if not raw.get("provisioning_status"):
            normalized["provisioning_status"] = "terminated"
    if status == "provisioning":
        normalized["service_status"] = "unknown"
        if not raw.get("provisioning_status"):
            normalized["provisioning_status"] = "in_progress"
    if raw.get("service_terminated_timestamp") or raw.get("terminated"):
        normalized["provisioning_status"] = "terminated"


def _normalize_service_type(normalized: dict[str, Any],
                            profile_key: str) -> None:
    """Translate known legacy app types into the universal type taxonomy."""
    legacy_type = str(normalized.get("service_type") or "").lower()
    profile_types = {
        "minecraft": "game_server",
        "mumble": "application_server",
        "web_server": "web_server",
        "nextcloud": "application_server",
    }
    normalized["service_type"] = profile_types.get(
        legacy_type,
        profile_types.get(profile_key, legacy_type or "other"),
    )


def normalize_service_record(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Return an independent, normalized v2 ServiceID record.

    Unknown legacy values are retained under ``legacy_extra``. Canonical v2
    records are normalized idempotently.

    Args:
        raw: A legacy, seed-shaped, or v2 record.

    Returns:
        A detached dictionary using the universal ServiceID schema.
    """
    if not isinstance(raw, Mapping):
        raise TypeError("ServiceID record must be a mapping")

    fields = _field_map()
    sources = {**raw, **_nested_fields(raw)}
    normalized: dict[str, Any] = {"schema_version": 2}
    for field in fields.values():
        if field.kind == "profile":
            continue
        value = _value_for(sources, field)
        normalized[field.key] = (
            copy.deepcopy(value) if value is not _MISSING
            else _default_for(field)
        )

    profile_key, profile_fields = _profile_payload(raw)
    normalized["app_profile"] = {
        "profile": profile_key,
        "fields": profile_fields,
    }
    _normalize_status_values(normalized, raw)
    _normalize_service_type(normalized, profile_key)

    known_keys = set(fields)
    known_keys.update(
        alias
        for field in fields.values()
        for alias in field.legacy_aliases
    )
    known_keys.update({"schema_version", "resources", "monitoring"})
    for profile in APP_PROFILES.values():
        known_keys.update(_profile_source_keys(profile))
        known_keys.add(profile.key)
    normalized["legacy_extra"] = _merge_legacy_extra(raw, known_keys)
    _merge_nested_extra(normalized["legacy_extra"], raw)
    return normalized


def _parse_int(value: Any) -> int:
    """Parse an integer without accepting booleans or truncated numbers."""
    if isinstance(value, bool):
        raise ValueError("not an integer")
    number = int(value)
    if isinstance(value, float) and not value.is_integer():
        raise ValueError("not an integer")
    if isinstance(value, str) and str(number) != value.strip().lstrip("+"):
        raise ValueError("not an integer")
    return number


def _parse_ports(value: Any) -> list[int]:
    """Parse and validate an allocated port list."""
    values = (
        re.split(r"[,;]", str(value))
        if isinstance(value, str)
        else value
    )
    if not isinstance(values, (list, tuple)):
        raise ValueError("must be a list")
    if len(values) > 64:
        raise ValueError("must contain at most 64 ports")
    ports = [_parse_int(item) for item in values if str(item).strip()]
    if any(port < 1 or port > 65535 for port in ports):
        raise ValueError("must be between 1 and 65535")
    return ports


def _parse_tags(value: Any) -> list[str]:
    """Parse and validate up to 20 service tags."""
    values = value.split(",") if isinstance(value, str) else value
    if not isinstance(values, (list, tuple)):
        raise ValueError("must be a list")
    tags = [str(item).strip() for item in values if str(item).strip()]
    if len(tags) > 20:
        raise ValueError("must contain at most 20 tags")
    if any(len(tag) > 32 for tag in tags):
        raise ValueError("must be 32 characters or fewer")
    return tags


def _parse_bool(value: Any) -> bool:
    """Parse a browser boolean representation."""
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ValueError("must be true or false")


def _validate_url(value: str) -> str:
    """Validate an HTTP(S) URL and reject unsafe schemes."""
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("must be a valid HTTP(S) URL")
    return value


def _validate_github_url(value: str) -> str:
    """Validate an HTTPS URL that points at a github.com repository."""
    parsed = urlparse(value)
    hostname = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or hostname not in GITHUB_HOSTS
        or parsed.username
        or parsed.password
        or parsed.port
    ):
        raise ValueError("must be an HTTPS github.com URL")
    path_parts = [part for part in parsed.path.split("/") if part]
    if len(path_parts) < 2:
        raise ValueError("must include the repository owner and name")
    return value


def _clean_field(field: FieldSpec, value: Any) -> Any:
    """Clean and validate one field value."""
    if field.kind in {"ports", "tags", "bool", "profile"}:
        cleaners = {
            "ports": _parse_ports,
            "tags": _parse_tags,
            "bool": _parse_bool,
            "profile": str,
        }
        return cleaners[field.kind](value)

    if field.kind in {"int", "float"}:
        number = (
            _parse_int(value)
            if field.kind == "int"
            else float(value)
        )
        if not math.isfinite(float(number)):
            raise ValueError("must be a finite number")
        if field.min_value is not None and number < field.min_value:
            raise ValueError(f"must be at least {field.min_value:g}")
        if field.max_value is not None and number > field.max_value:
            raise ValueError(f"must be at most {field.max_value:g}")
        return number

    cleaned = str(value).strip()
    if len(cleaned) > field.max_length:
        raise ValueError(f"must be {field.max_length} characters or fewer")
    if field.kind == "enum":
        allowed = {choice for choice, _ in field.choices}
        if cleaned not in allowed:
            raise ValueError("is not a supported choice")
    if field.kind == "ipv4" and cleaned:
        ipaddress.IPv4Address(cleaned)
    if field.kind == "ipv6" and cleaned:
        ipaddress.IPv6Address(cleaned)
    if field.kind == "url" and cleaned:
        cleaned = _validate_url(cleaned)
    if field.kind == "github_url" and cleaned:
        cleaned = _validate_github_url(cleaned)
    if field.kind == "hostname" and cleaned:
        if not _HOSTNAME_PATTERN.fullmatch(cleaned):
            raise ValueError("must be a valid hostname")
    if field.kind == "email" and cleaned and not is_valid_email(cleaned):
        raise ValueError("must be a valid email address")
    return cleaned


def _existing_value(existing: Mapping[str, Any], key: str) -> Any:
    """Return one canonical value from an existing record."""
    if key in existing:
        return existing[key]
    return _MISSING


def _validate_app_profile(
    form: Mapping[str, Any],
    existing: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """Validate application profile selection and its field values."""
    existing_record = normalize_service_record(existing or {})
    existing_profile = existing_record["app_profile"]
    profile_key = str(
        form.get("app_profile", existing_profile.get("profile", "none"))
    ).strip()
    profile = APP_PROFILES.get(profile_key)
    if profile is None:
        return None, {"app_profile": "Select a supported application profile."}

    expected_keys = {field.key for field in profile.fields}
    submitted_keys = {
        str(key)[4:]
        for key in form
        if str(key).startswith("app_")
        and str(key) != "app_profile"
        and str(key)[4:]
    }
    errors: dict[str, str] = {}
    for unknown_key in sorted(submitted_keys - expected_keys):
        errors[f"app_{unknown_key}"] = (
            "Field is not supported by the selected application profile."
        )

    cleaned_fields: dict[str, Any] = {}
    previous_fields = (
        existing_profile.get("fields", {})
        if existing_profile.get("profile") == profile_key
        else {}
    )
    for field in profile.fields:
        form_key = f"app_{field.key}"
        if form_key not in form:
            if field.default is not None:
                cleaned_fields[field.key] = copy.deepcopy(field.default)
            continue
        raw_value = form.get(form_key)
        if field.kind == "secret" and raw_value in (None, "") and previous_fields:
            old_value = previous_fields.get(field.key)
            if old_value not in (None, ""):
                cleaned_fields[field.key] = copy.deepcopy(old_value)
                continue
        try:
            cleaned_fields[field.key] = _clean_field(field, raw_value)
        except (TypeError, ValueError):
            errors[form_key] = f"{field.label} is invalid."
    return {"profile": profile_key, "fields": cleaned_fields}, errors


def validate_form(
    form: Mapping[str, Any],
    existing: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate form input and return cleaned updates plus field errors.

    Args:
        form: Submitted ServiceID form values.
        existing: Existing record when editing.

    Returns:
        A tuple of cleaned partial updates and errors keyed by form field.
    """
    updates: dict[str, Any] = {}
    errors: dict[str, str] = {}
    existing_record = normalize_service_record(existing or {})
    for field in _all_universal_fields():
        if field.readonly or field.kind == "profile":
            continue
        present = field.key in form
        if not present and not field.required:
            continue
        raw_value = form.get(field.key, "")
        previous = _existing_value(existing_record, field.key)
        if field.required and (
            raw_value in (None, "")
            and (previous is _MISSING or previous in (None, ""))
        ):
            errors[field.key] = f"{field.label} is required."
            continue
        if not present:
            continue
        try:
            updates[field.key] = _clean_field(field, raw_value)
        except (TypeError, ValueError):
            errors[field.key] = f"{field.label} is invalid."

    profile, profile_errors = _validate_app_profile(form, existing)
    errors.update(profile_errors)
    if profile is not None:
        updates["app_profile"] = profile
    return updates, errors


def is_terminated(record: Mapping[str, Any]) -> bool:
    """Return whether a ServiceID record is in a terminal lifecycle state."""
    provisioning = str(record.get("provisioning_status") or "").strip().lower()
    timestamp = record.get("service_terminated_timestamp") or record.get(
        "terminated"
    )
    legacy_status = str(
        record.get("service_status") or record.get("status") or ""
    ).strip().lower()
    return (
        provisioning == "terminated"
        or timestamp not in (None, "", "null", "None")
        or legacy_status == "terminated"
    )


def mark_service_terminated(record: dict[str, Any], now: str) -> None:
    """Move a ServiceID record to the terminal deployment state.

    Args:
        record: Record to update in place.
        now: Timestamp to assign to termination and update fields.
    """
    record["provisioning_status"] = "terminated"
    record["service_terminated_timestamp"] = now
    record["service_updated_timestamp"] = now
