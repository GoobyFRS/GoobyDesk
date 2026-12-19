# Route Reference

Paths are relative to the application root. Flask also supports `HEAD` for
`GET` routes and automatic `OPTIONS` responses; those are not listed
separately. Access notes describe the route's declared authentication or role
check.

## Public and Application Routes

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| GET, POST | `/` | Display the public ticket form; submit a ticket. | Public |
| GET, POST | `/login` | Display the technician login form; authenticate a technician. | Public |
| GET | `/logout` | Clear the current session and redirect to login. | No role check |
| GET | `/static/<path:filename>` | Serve files from Flask's static directory. | Public; Flask built-in |

## API

### General and Webhook API

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| GET | `/api/status` | Return application/API status. | Public |
| POST | `/api/tailscale` | Validate a Tailscale webhook signature and create a ticket. | Tailscale HMAC signature |
| POST | `/api/uptime-kuma` | Process Uptime Kuma alerts and create tickets for tracked states. | Bearer secret (`UPTIME_KUMA_WEBHOOK_KEY`) |
| POST | `/api/librenms` | Process LibreNMS alert webhooks and create tickets for new alerts. | Bearer secret (`LIBRENMS_WEBHOOK_KEY`) |

### Technician Profiles

Profile routes use a browser session. API-key bearer authorization is rejected;
POST actions also validate CSRF tokens. Every request rechecks the signed-in
account's live status and roles. A non-admin requesting another user's profile
gets 404.

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| GET | `/profile` | Redirect to the signed-in user's own profile. | Signed-in user |
| GET | `/profile/<uuid>` | View a profile with its API keys and password form. | Profile owner or admin |
| POST | `/profile/<uuid>/password` | Change the owner's password. | Profile owner only; CSRF required |
| POST | `/profile/<uuid>/api-keys` | Create an API key. | Profile owner only; CSRF required |
| POST | `/profile/<uuid>/api-keys/<key_id>/rotate` | Rotate an API key. | Profile owner only; CSRF required |
| POST | `/profile/<uuid>/api-keys/<key_id>/revoke` | Revoke an API key. | Profile owner or admin; CSRF required |

### Read-Only API v1

These endpoints require a valid bearer API key with the ITSM technician role.
List endpoints accept optional `status` and `limit` query parameters.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/me` | Return the identity and roles represented by the API key. |
| GET | `/api/v1/tickets` | List tickets. |
| GET | `/api/v1/tickets/<ticket_number>` | Return one ticket. |
| GET | `/api/v1/changes` | List change requests. |
| GET | `/api/v1/changes/<change_number>` | Return one change request. |

`/api/v1/me` accepts any valid API key; the remaining endpoints require the
ITSM technician role, with existing elevated-role access behavior preserved.

## ITSM

All routes in this section require the ITSM technician role.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/itsm/` | Show the technician's dashboard. |
| GET | `/itsm/queue` | Show the support queue (alias of `/itsm/queue/support`). |
| GET | `/itsm/queue/support` | Show the support queue. |
| GET | `/itsm/queue/escalation` | Show the escalation queue. |
| GET | `/itsm/queue/billing` | Show the billing queue. |
| GET | `/itsm/ticket/<ticket_number>` | View the ticket console. |
| POST | `/itsm/ticket/<ticket_number>/update_status/<ticket_status>` | Change a ticket's status. |
| POST | `/itsm/ticket/<ticket_number>/append_note` | Add a work note to a ticket. |
| POST | `/itsm/ticket/<ticket_number>/assign_to_me` | Assign a ticket to the signed-in technician. |

## Change Management

All routes in this section require the ITSM technician role.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/changes/` | View and filter change requests. |
| GET | `/changes/<change_number>` | View a change request. |
| GET, POST | `/changes/submit-new` | Display the new-change form; submit a change request. |
| POST | `/changes/<change_number>/actions/<action>` | Perform a change-workflow action. |
| GET | `/changes/export/csv` | Export change requests as CSV. |

## Customer and Employee Management

### CRM

All routes in this subsection require the ITSM technician role.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/crm/` | View customers. |
| GET, POST | `/crm/submit-new` | Display the new-customer form; create a customer. |
| GET | `/crm/profile/<uuid>` | View a customer profile. |
| POST | `/crm/customer/<uuid>/append_note` | Add a note to a customer. |
| GET, POST | `/crm/customer/<uuid>/edit` | View and update a customer. |
| POST | `/crm/customer/<uuid>/delete` | Delete a customer. |
| GET | `/crm/export/csv` | Export customers as CSV. |

### HR

HR routes require the HR technician role, except password reset, which requires
the administrator role.

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| GET | `/hr/` | View employees. | HR technician |
| GET | `/hr/employee/<uuid>` | View an employee profile. | HR technician |
| GET, POST | `/hr/employee/<uuid>/edit` | View and update an employee. | HR technician |
| POST | `/hr/employee/<uuid>/delete` | Delete an employee. | HR technician |
| POST | `/hr/employee/<uuid>/reset-password` | Reset an employee's password. | Administrator |
| POST | `/hr/employee/<uuid>/append_note` | Add an employee note. | HR technician |
| GET, POST | `/hr/employee/submit-new` | Display the new-employee form; create an employee. | HR technician |
| GET | `/hr/export/csv` | Export employees as CSV. | HR technician |

## Service and Application Management

### ServiceID

All routes in this subsection require the ITSM technician role.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/serviceid/` | View service records. |
| GET | `/serviceid/profile/<uuid>` | View a service profile. |
| GET, POST | `/serviceid/edit/<uuid>` | View and update a service. |
| POST | `/serviceid/delete/<uuid>` | Delete a service. |
| GET, POST | `/serviceid/submit-new` | Display the new-service form; create a service. |
| GET, POST | `/serviceid/import/csv` | Display and process a CSV service import. |

### AppID

All AppID routes require the ITSM technician role. The current handlers render
an under-construction page while these workflows are implemented.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/appid/` | View application records. |
| GET, POST | `/appid/submit-new` | Application creation placeholder. |
| GET | `/appid/<appid_uuid>` | Application detail placeholder. |
| GET, POST | `/appid/<appid_uuid>/edit` | Application edit placeholder. |
| POST | `/appid/<appid_uuid>/delete` | Application deletion placeholder. |
| GET | `/appid/export` | Application export placeholder. |
| GET, POST | `/appid/import` | Application import placeholder. |
| GET | `/appid/search` | Application search placeholder. |
| POST | `/appid/bulk-update` | Application bulk-update placeholder. |

## Other Features

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| GET | `/reports/dashboard` | View ticket and change reports. | Signed-in user; role required |
| GET | `/reports/export/csv` | Download a ticket report as CSV. | Signed-in user; role required |
| GET, POST | `/media-request/` | Display the media request form; submit a media request as a ticket. | Public; Turnstile verification on submission |

## Maintenance Notes

- Blueprint prefixes are included in each path above.
- Update this reference when adding or changing route decorators or blueprint
  URL prefixes.
- Method columns show methods explicitly declared by the application.
