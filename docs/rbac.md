# Role-Based Access Control (RBAC)

GoobyDesk uses a lightweight, session-based RBAC model. Roles are assigned to an employee's auth record and are copied into the Flask session at login. Access decisions are enforced per-route via the `@role_required(...)` decorator (`local_handlers/auth_decorators.py`).

## Roles

| Role Constant | Value | Typical Purpose |
| --- | --- | --- |
| `ROLE_ITSM_TECH` | `itsm_technician` | Works tickets, changes, CRM, and service IDs |
| `ROLE_HR_TECH` | `hr_technician` | Manages employee/HR records |
| `ROLE_MANAGER` | `manager` | Elevated, cross-module access |
| `ROLE_ADMIN` | `admin` | Full access, including sensitive HR actions |

A single employee may hold multiple roles; roles are stored as a list on the employee's auth record and are set during HR account provisioning (`blueprints/hr_module.py`, `HR_ROLE_MAP`).

## How Access Is Checked

1. On login (`app.py`, `login()`), `_assign_roles_to_session()` populates `session["roles"]` from the authenticated employee record.
2. Protected routes are wrapped with `@role_required(*required_roles, require_all=False, redirect_to_login=True)`.
3. `role_required` enforces, in order:
   - **Unauthenticated** users are redirected to `/login` (or given a 403 if `redirect_to_login=False`).
   - **Admin or Manager bypass** — if the session has `admin` or `manager`, the request is always allowed, regardless of the route's declared roles.
   - **Wildcard role** — a route declared with `@role_required("*")` allows any authenticated user.
   - **Explicit role match** — otherwise, the user must have at least one of the declared roles (or all of them, if `require_all=True`).
4. Unauthorized authenticated users receive a rendered `errors/403.html` page.

## Role Requirements by Module

| Module | Routes | Required Role(s) |
| --- | --- | --- |
| ITSM (`itsm_module.py`) | Dashboard, ticket detail, status update, add note | `itsm_technician` |
| Changes (`changes_module.py`) | Dashboard, submit new, CSV export | `itsm_technician` |
| CRM (`crm_module.py`) | Dashboard, new/edit customer, worknotes | `itsm_technician` |
| Service IDs (`serviceid_module.py`) | Dashboard, submit new | `itsm_technician` |
| HR (`hr_module.py`) | Dashboard, new/edit employee | `hr_technician` |
| HR (`hr_module.py`) | Reset employee password | `admin` |
| Reports (`reports_module.py`) | Dashboard, CSV export | `*` (any authenticated user) |
| Tech Profiles (`tech_profiles_module.py`) | Own profile, password change, API key create/rotate/revoke | `*` (any authenticated user), owner only |
| Tech Profiles (`tech_profiles_module.py`) | View another user's profile, revoke their API keys | `admin` |

Because Admins and Managers bypass explicit role checks, they can access every module above regardless of the table, except Tech Profiles: those routes check ownership. Managers get no special access to other users' profiles.

### Tech Profiles

- Every request reloads the signed-in employee's auth record and HR access status; locked, disabled, or terminated accounts get 403, and API-key bearer headers are rejected.
- Admins may view another user's profile and revoke their API keys. They cannot change that user's password or create or rotate their keys (403). Non-admins requesting another user's profile get 404.
- New passwords must be 12 to 48 characters and at most 72 bytes when UTF-8 encoded (the bcrypt limit), and must differ from the current password.
- Changing a password does not end other sessions or revoke API keys.

## Session Fields

- `session["technician"]` — logged-in username, always the canonical `tech_username` from the stored auth record (login lookup is case-insensitive, so the casing typed at login is not stored). Change workflow actor comparisons and the "My Tickets" dashboard match usernames case-insensitively so older records with different casing still work.
- `session["roles"]` — list of role strings for the current session

### Login status check

After the password is verified, login is refused (generic "Invalid credentials." and a warning log) when the auth record is locked or has `login_enabled: false`, or when the matching HR record (looked up by `uuid` in the configured `hr_file`) is access-locked, login-disabled, `terminated`, or has a `termination_date` that has passed. These are the same rules API keys use (`is_login_blocked()` in `local_handlers/api_key_auth.py`). An auth account with no HR record can still log in. Legacy passwords are not migrated for refused accounts.

## Assigning Access Roles

The server limits which access role a user can set when creating or editing an employee:

| Signed-in role | Can assign |
| --- | --- |
| HR Technician | ITSM Technician, HR Technician |
| Manager | ITSM Technician, HR Technician, Manager |
| Administrator | Any role |

Changing a role requires permission for both the old and the new role, so an HR technician cannot demote an administrator. Other fields on that employee stay editable. A role change updates the login record and the HR record. It applies at the next sign-in; API keys use it immediately.

## Notes for Contributors

- Always use the `ROLE_*` constants from `local_handlers/auth_decorators.py` rather than hardcoded role strings, so role names stay consistent.
- Use `require_all=True` only when a route genuinely needs every listed role; the default is "any of".
- New sensitive actions (e.g., password resets, account unlocks) should default to `ROLE_ADMIN` rather than a broader role.

## API-Key Requests

API-key requests use the `@api_key_required(...)` decorator from
`local_handlers/api_key_auth.py`. The decorator resolves the key owner from the
employee UUID, reloads the owner's live roles and account status on every request,
and applies the same admin/manager and wildcard semantics as session routes.

API keys never create a Flask session. Management routes for issuing, rotating,
and revoking keys remain session-authenticated and protected by CSRF.
