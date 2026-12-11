# ServiceID Application Profiles

ServiceID application configuration is declarative. Add a profile to
`APP_PROFILES` in `local_handlers/serviceid_schema.py`; do not add
application-specific cards or parsing to the blueprint or templates.

```python
"nextcloud": AppProfileSpec(
    "nextcloud",
    "Nextcloud",
    (
        FieldSpec("version", "Version", "text"),
        FieldSpec("data_directory", "Data Directory", "text"),
        FieldSpec("admin_url", "Admin URL", "url", max_length=2048),
    ),
)
```

Use a `FieldSpec.kind` that matches the value:

- `text`, `textarea`, `email`, `url`, `hostname`
- `enum` with a tuple of value/label choices
- `int`, `float`, `bool`
- `ipv4`, `ipv6`, `ports`, `tags`
- `secret` for a masked password or token

Use `default` for a canonical value that should be selected when a profile is
new or a legacy record does not provide one. For example, the Web Server
profile uses an `engine` enum with `caddy` as its default.

Each profile field becomes `app_profile.fields.<key>` in the stored record.
The form is generated automatically, inactive profile groups are disabled,
and validation comes from the field specification. `secret` values are stored
in JSON, masked on profile pages, never pre-filled in edit forms, and exposed
through the profile Copy button.

When a legacy flat field maps to a profile field, add its old name to
`legacy_aliases` so `normalize_service_record()` preserves it during
migration. Add focused normalization and validation tests in
`tests/test_serviceid_schema.py`.

Universal identity, ownership, hosting, network, health, and lifecycle data
belongs in `SECTIONS`, not in an application profile. CMDB relationships and
free-form per-record key/value fields are intentionally outside this model.
