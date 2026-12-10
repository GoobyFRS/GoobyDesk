# Changes Module

The Changes module provides a JSON-backed workflow for planning, reviewing,
approving, scheduling, implementing, and closing IT change requests.

## Lifecycle

The primary lifecycle is:

`draft` -> `submitted` -> `in_review` -> `approved` -> `scheduled` ->
`implementing` -> `implemented` -> `closed`

Supported exception paths are:

- `in_review` -> `needs_changes` -> `submitted`
- `in_review` -> `rejected`
- active pre-implementation states -> `cancelled`
- `implementing` -> `rolled_back` -> `closed`

Rejected changes are terminal in the current workflow. Create a new request
when a rejected proposal must be reconsidered.

All state transitions are enforced by `ChangeWorkflowService`. Hiding a button
in the user interface is not an authorization control.

## Approval policy

The default policy requires one manager or administrator approval for low-
and medium-risk changes and two distinct manager or administrator approvals
for high-risk changes. The requestor cannot approve the request unless the
configured policy explicitly enables self-approval.

Approval records are separate from changes and store the:

- change number;
- approver and roles held at decision time;
- decision and reason;
- policy version;
- material revision;
- emergency authorization flag and timestamp.

Material edits increment the change revision. Approvals only count for the
current revision and policy version.

Policies are stored in the configured `change_policy_file`. Rules support risk
and service selectors, required approval counts, and allowed roles. Invalid
policy files fail closed.

## Storage

The Changes module uses four JSON files:

| Configuration key | Purpose |
|---|---|
| `changes_file` | Current change requests |
| `change_approvals_file` | Append-only approval decisions |
| `change_policy_file` | Authorization policy |
| `change_audit_file` | Append-only, hash-chained audit events |

If the three entity-specific paths are omitted, the module derives sibling
files from `changes_file`.

JSON writes use atomic replacement. Approval and audit stores reject malformed
JSON instead of silently replacing it. Audit integrity is checked before
workflow mutations and before audit history is extended.

The audit hash chain detects accidental corruption or untracked editing. It is
not a substitute for operating-system permissions, backups, or an external
signature when the operator threat model includes an attacker with write
access to the data files.

## Migrating legacy changes

Run the one-time migration in dry-run mode first:

```shell
python helper_scripts/migrate_changes.py
```

Apply it only after reviewing the output:

```shell
python helper_scripts/migrate_changes.py --apply
```

Apply mode:

1. strictly validates source tickets and the destination change file;
2. constructs the complete result in memory;
3. rejects malformed data and duplicate change numbers;
4. creates a backup when `changes.json` already exists; and
5. atomically writes the final list once.

Source ticket references make repeated migration runs idempotent. A malformed
`changes.json` causes migration to stop without modifying or replacing it.

## User interface

The dashboard provides active, current, upcoming, all-change, and status
filters. CSV export honors the same filters. Formula-like CSV values are
prefixed as text to reduce spreadsheet formula-injection risk.

The detail page displays only workflow actions available to the current
session and change state. The server still rechecks every action. Approval and
audit histories are visible, and workflow actions are disabled when audit
integrity verification fails.

## Known security follow-up

Issue #112 tracks canonical immutable user identities, reapproval after
implementor reassignment, and implementation ownership for unassigned changes.
Until that remediation is complete, implementor reassignment is disabled in
the detail edit UI.

## Tests

Run the Changes-specific and full regression suites with:

```shell
python -m pytest tests/test_change_management_storage.py tests/test_change_workflow.py tests/test_changes_workflow_routes.py tests/test_migrate_changes.py
python -m pytest
```
