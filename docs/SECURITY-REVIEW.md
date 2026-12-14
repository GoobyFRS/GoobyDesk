# Security Review: Changes Module Phases 1-3

Review scope: staged, unstaged, and untracked implementation for Issue #44.
No exploit was attempted against production data.

## Findings

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🟠 HIGH | `local_handlers/change_workflow.py`; `app.py` | 766-783; 351-382 | Case-sensitive change identities can be reused with different username casing, bypassing self-approval and duplicate-approver checks | 9/10 |
| 2 | 🟡 MEDIUM | `blueprints/changes_module.py`; `local_handlers/change_workflow.py` | 404-420; 64-81, 489-495, 687-690 | Implementor reassignment is not a material change, so approval from the prior assignment remains valid | 9/10 |
| 3 | 🟡 MEDIUM | `local_handlers/change_workflow.py` | 715-729 | Completion and rollback authorization is skipped when a change has no assigned implementor | 9/10 |

## Details

### 1. Case variants can represent the same account as multiple actors

Login lookup is case-insensitive, but the session stores the username exactly
as submitted. Change workflow comparisons use that session value directly and
case-sensitively. A user can authenticate as variations such as `alice`,
`Alice`, or `ALICE`.

This can bypass self-approval detection and let the same real account satisfy
multiple approval records under different `approver_id` values.

**Recommendation:** Store and compare a canonical immutable employee UUID.
Populate session identity from the authenticated employee record rather than
from submitted username text.

### 2. Implementor changes do not invalidate approvals

`implementor_id` is accepted by the workflow edit route but is excluded from
the material-change field set. Existing approvals therefore survive a change
to the user authorized to implement the change.

A requestor can return an approved change for revision, replace the
implementor, and resubmit without requiring all required approvers to approve
the new implementation assignment.

**Recommendation:** Treat `implementor_id` and `implementor_uuid` as material
fields. Increment the material revision when assignment changes, and validate
assignments against canonical employee records.

### 3. Unassigned implementation outcomes fail open

An elevated actor may start an unassigned approved change, but the helper that
authorizes completion and rollback only performs an identity check when
`implementor_id` is truthy. A technician may then complete or roll back the
change without assignment.

**Recommendation:** Fail closed when no implementor is assigned, or record an
explicit elevated implementation-ownership override and require that same
authorized identity for completion and rollback.

## Non-finding

The detail template does not yet expose Phase 3 workflow action forms. This is a
UI integration gap rather than a vulnerability because backend POST actions
still require CSRF validation and service-layer authorization.

# Security Review: Issue #134 API Keys, Phase 1

Review scope: API-key storage and cryptographic key primitives for Issue #134.
No exploit was attempted against production data.

## Findings

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🟡 MEDIUM | `storage/api_key_store.py`; `storage/json_store.py` | 41-43, 62-70, 80-104, 115-128; 29-33 | Lifecycle mutations can race across separate store instances because each instance owns an independent lock | 9/10 |
| 2 | 🟡 MEDIUM | `storage/api_key_store.py` | 49, 82 | API-key storage does not reject secret fields, and rotation does not re-check revoked state under its lock | 8/10 |

## Details

### 1. Instance-local locks do not synchronize shared API-key writes

`ApiKeyStore` creates a `JsonStore`, and each `JsonStore` initializes an
instance-local `threading.RLock`. Flask requests create separate store
instances, so revoke, rotate, create, and `last_used_at` mutations may read a
shared JSON file under different locks and overwrite one another. A stale
mutation could undo a revocation or erase a replacement key.

**Recommendation:** Use a process-wide lock shared by all API-key store
instances, or serialize lifecycle mutations with a file/process lock.

### 2. Storage and rotation lifecycle boundaries need hardening

`ApiKeyStore.add()` accepts any supplied dictionary, so the invariant that
metadata-only records are persisted is enforced only by callers. A future
caller could inadvertently persist plaintext secret fields.

`ApiKeyStore.rotate()` also does not re-check the old key's revoked state
inside the locked mutation. A revoke that occurs after the route's initial
check could be overwritten by a stale or concurrent rotation.

**Recommendation:** Add an allowed-record schema or explicit secret-field
rejector to `ApiKeyStore.add()` and `rotate()`, and re-check active state
inside `rotate()` before issuing or appending a replacement key.

## Non-findings

- Key generation uses the standard library CSPRNG.
- API-key storage is SHA-256-hashed and does not persist plaintext secrets.
- The one-time plaintext token is not logged by the reviewed primitives.

# Security Review: Issue #134 API Keys, Phase 2

Review scope: live role resolution, bearer authentication, `/api/v1/me`, and
focused API-key tests.

## Findings

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | ⚪ LOW | `local_handlers/api_key_auth.py` | 121-137, 215 | Employment termination status is not checked; only lock and login-enabled flags invalidate keys | 7/10 |
| 2 | ⚪ LOW | `tests/test_api_keys.py` | 134-231 | Missing direct tests for session-only access and role-denial behavior | 7/10 |

## Details

### 1. Termination status is outside the current account-status check

The authentication boundary rejects locked or disabled auth/HR records, but it
does not inspect an employee's separate employment status. The issue's existing
implementation comments treat lock and disable flags as the account-status
boundary.

**Recommendation:** Add termination status to the account-status check if
termination should immediately invalidate API keys, or document that lock and
disable flags are the authoritative API-key status fields.

### 2. API authorization tests should cover denial paths directly

The focused suite covers valid keys, uniform authentication failures,
expiration, revocation, lock/disable status, and live roles. It does not yet
directly cover an API route rejecting a session-only request or a valid key
being denied for insufficient role.

**Recommendation:** Add direct route tests for session-only access and 403 role
denial, and assert that logged authentication failures omit plaintext secrets.

## Non-findings

- Bearer parsing is strict and bearer secret values are SHA-256-hashed.
- Stored secret comparison uses `hmac.compare_digest`.
- Public authentication failures use a uniform 401 response.
- API responses set `Cache-Control: no-store`.

# Security Review: Issue #134 API Keys, Phase 3

Review scope: session-managed create/list/rotate/revoke routes and API-key UI.

## Findings

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🔴 HIGH | `blueprints/api_keys_module.py` | 64-72, 352-381 | Session roles and account status are stale because management routes trust cached session fields | 9/10 |
| 2 | 🟠 MEDIUM | `blueprints/api_keys_module.py`; `storage/api_key_store.py` | 172-199; 51-62 | Concurrent creates can bypass active-key and duplicate-name limits | 9/10 |

## Details

### 1. Session authorization is stale

Management routes resolve the employee and use session roles for privileged
actions without rechecking live account lock/disable status or live employee
roles. A demoted user or disabled account with an existing session can retain
management access, including admin revoke privileges.

**Recommendation:** Resolve and recheck live employee and HR account status plus
live roles for every management route before rendering or mutating API-key data.

### 2. Creation limits are not enforced atomically

Active-count and duplicate-name checks occur before insertion, while
`ApiKeyStore.add()` locks only key-ID uniqueness. Concurrent requests can pass
the route checks and exceed active-key or duplicate-name limits.

**Recommendation:** Move active-count and duplicate-name constraints into the
same locked store mutation as insertion.

## Other sanity findings

- Expired keys may render as active and expose Rotate/Revoke actions.
- Admin UI may expose Rotate for keys owned by other users.
- Bearer-rejection tests should authenticate a session and assert the bearer
  header is rejected and storage remains unchanged.
- Direct 403 role-denial and session-only route tests should be added.

**Verdict: FAIL** — Two high-confidence Phase 3 security findings remain.

# Security Review: Issue #134 API Keys, Phase 4

Review scope: final API-key documentation, setup/configuration, README metadata,
and full-suite readiness.

## Findings

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🔴 HIGH | `blueprints/api_keys_module.py` | 111-113, 352-381 | Session roles and account status can remain stale in management routes | 9/10 |
| 2 | 🟠 HIGH | `helper_scripts/first_time_setup.sh` | 121-122 | Mutable setup source is not pinned to a verified commit | 9/10 |
| 3 | 🟡 MEDIUM | `README.md` | 5-7 | README patch version must advance for the implementation commit/PR | 10/10 |

## Details

### 1. Session authorization remains stale

API-key management routes can use cached session roles and do not recheck live
account or role state before privileged create/rotate/revoke actions.

**Recommendation:** Resolve and validate live employee/HR account status and
live roles before management mutations.

### 2. Mutable setup source

The first-time setup flow may obtain implementation sources from a mutable
default branch tip. This finding is outside the API-key code itself but affects
deployment confidence.

**Recommendation:** Compare against the repository's production setup pattern
and pin or verify immutable sources where practical.

### 3. README metadata

The implementation requires the README patch version and UTC revision date to
reflect the implementation commit or PR target.

**Recommendation:** Advance the patch version by exactly `0.0.1` and keep the
UTC revision date synchronized with the latest push.

## Final validation status

Sanity review found no API-key secret or plaintext token in final documentation,
configuration examples, or setup seed data. The full suite previously passed:
177 passed, 15 skipped, 26 subtests passed.
