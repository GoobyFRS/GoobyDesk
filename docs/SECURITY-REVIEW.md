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
