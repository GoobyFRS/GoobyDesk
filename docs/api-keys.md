# User API Keys

GoobyDesk API keys provide non-interactive access that represents the user who
created the key. API keys use the same live role and account-status rules as
session authentication.

## Create and Manage Keys

Sign in to GoobyDesk, click your name in the footer to open your profile
(`/profile/<uuid>`), and create a key there. Administrators can view and revoke
another user's keys through the **Login Profile & API Keys** link on that
employee's HR profile; only the owner can create or rotate keys. Profile
management rechecks the account's live status and roles on every request. Names must be unique
among that user's active keys. Available expiry periods are 30, 90, or 365 days.
The default expiry is 90 days.

The plaintext key is shown once after creation or rotation. GoobyDesk stores only
a SHA-256 hash of the full key; lost secrets cannot be recovered. Create or rotate
a key instead.

## Authenticate

Send the key as an HTTP bearer credential:

```text
Authorization: Bearer gdk_<key-id>_<secret>
```

Use HTTPS when sending API keys. Verify authentication with:

```text
GET /api/v1/me
```

A successful response includes the employee UUID, username, live roles, key ID,
and key expiry.

## Read-Only API v1

API keys with the ITSM technician role can read tickets and change requests.
Managers and administrators retain the existing elevated-role access behavior.
All endpoints are GET-only and return `Cache-Control: no-store`.

```text
GET /api/v1/tickets?status=Open&limit=50
GET /api/v1/tickets/TKT-2026-0001
GET /api/v1/changes?status=pending&limit=50
GET /api/v1/changes/CHG-2026-0001
```

List endpoints default to 50 records and accept limits from 1 to 100. Status
matching is case-insensitive. List responses contain the record list, returned
`count`, filtered `total`, and applied `limit`. Detail responses contain one
`ticket` or `change` object. Invalid filters or limits return HTTP 400, an
unknown record returns HTTP 404, missing or invalid credentials return HTTP
401, and an authenticated key without the required role returns HTTP 403.

## Authorization

API keys resolve the employee UUID recorded when the key is created. On every
request, GoobyDesk reloads the employee auth record and HR access status:

- Account lock or disabled status in either the auth record or HR access block
  invalidates the key.
- HR employment status `terminated` invalidates the key immediately. A
  termination date on or before the current UTC date also invalidates it;
  future or missing dates do not. Returning employment status to `active`
  restores authentication.
- Live roles come from the auth record. The HR access role is used only if the
  auth record has no roles.
- Existing admin and manager role behavior is preserved.

Keys inherit the owner's complete live role set. Role narrowing is reserved for
a later implementation.

API-key requests cannot create, rotate, or revoke keys. Those actions require an
authenticated browser session and CSRF validation.

## Configuration

Set the per-user active-key limit in `configuration.yml`:

```yaml
core:
  max_api_keys_per_user: 3
```

- **Default:** 3 when the setting is missing. Installs that relied on the old
  fixed limit of 10 drop to 3 on upgrade.
- **Valid values:** a positive integer, quoted or not (`5` or `"5"`).
- **Invalid values:** zero, negative, boolean, or non-integer values use 3 and
  log a warning. The app keeps running.
- **Restart required:** changes apply after the app restarts.
- **Users over the limit:** existing keys keep working and can be rotated or
  revoked. Only creating new keys is blocked.
- Expired keys and other users' keys do not count toward the limit.

## Lifecycle

- **Create:** up to `core.max_api_keys_per_user` active keys per user
  (default 3; see [Configuration](#configuration)). Names must be unique among
  that user's active keys.
- **Rotate:** atomically replaces one active key with a new key that has a
  90-day expiry. The old key is deleted and stops authenticating immediately.
  Missing, expired, or other-owner keys cannot be rotated.
- **Revoke:** deletes the key immediately. It stops authenticating at once and
  cannot be restored. The owner or an administrator may revoke a key.
- **Expire:** keys stop working at their configured expiry time and are removed
  from storage on the next write.
- **Delete employee:** the employee auth and HR records are removed, so the key
  becomes inert.

## Logging and Storage

API-key records are stored in `prod_data/api_keys.json`. The file contains only
active keys, each with a public key ID, a SHA-256 hash of the full key, the owning
employee UUID, name, creation time, creator UUID, and expiry time. Revoked and
expired keys are not kept as history, and last-used times are not recorded.

Records with unrecognized or secret-bearing fields are rejected before they are
written. Legacy records marked with `revoked_at` never authenticate and are
dropped on the next write. Secret material is never recoverable from storage, and
records are included in normal GoobyDesk backups.

API-key audit logs include pseudonymized actor and target identifiers, public key
IDs, timestamps, and result codes. Plaintext keys and key hashes are never logged.
