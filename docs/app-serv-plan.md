# Plan

Organize routes in this order in their blueprints.

1. Dashboard Route
1. Submit New
1. View
1. Edit
1. Delete
1. Export
1. Import
1. Search
1. Bulk Update

## Service ID

ServiceID records use schema version 2. The universal record is organized
into seven stable sections:

1. Service Identity
1. Support and Ownership
1. Infra and Hosting
1. Network and Connectivity
1. App and Service Configuration
1. Operational Status and Health
1. Maintenance and Lifecycle

`service_status` records health (`operational`, `degraded`, `maintenance`,
`outage`, or `unknown`). `provisioning_status` separately records deployment
lifecycle (`pending`, `in_progress`, `provisioned`, `failed`, or `terminated`).
A terminated record has either the `terminated` deployment state or a
`service_terminated_timestamp`.

Application-specific values live under `app_profile.profile` and
`app_profile.fields`. The initial profiles are `none`, `minecraft`, `mumble`,
and `web_server`. The declarative schema is in
`local_handlers/serviceid_schema.py`; UI fields and validation are generated
from that registry.

Existing flat and nested records are normalized on read. Operators can migrate
the backing JSON file in place with:

```shell
python3 helper_scripts/migrate_serviceid.py
python3 helper_scripts/migrate_serviceid.py --apply
```

The default is a dry run. `--apply` creates a timestamped backup before
writing, preserves unrecognized values under `legacy_extra`, and is
idempotent. See `docs/serviceid-profiles.md` for profile extension guidance.

## Application ID

Platform Services DB

- Name
- Support Team Details

## Customer ID

Remove Language from Customer Profile record.

"LastModified" and "Updated:" under "Customer Record" are duplicates. Use Last Modified.

**Account Overview**
- Preferred Name
- Account Tier
- VIP Status
- Customer Since (+ Tenure)
- Preferred Contact Method
- Assigned Account Manager

**Security**
- Account Status
- Email Verified
- Account Locked
- MFA Enabled
- Last Login

**Contact Details**
- Full Name
- Email
- Phone Number
- Street Address
- Street Address 2
- City
- State
- Zip Code
- Country (USA Default)
- Timezone
- Billing Currency (USD Default)
- Marketing Opt-In
- Maintenance Notifications
- Minecraft Username
- Discord Username

**Support Details**
- Customer Type
- Risk Level
- Lifetime Account Value
- Support Contract
    - No (Default)
    - Yes
- SLA Contract
    - None (Default)
    - Best Effort
    - 1 Hour Response
    - Five Nines

**Custom Data**
- Managed Licenses
- Domains

**Record Audit**
- Creation Source
- Created Timestamp
- Last Modified Timestamp
- Last Modified By

**Render Full Customer Record**

**Add Note**

**Customer Profile Notes**

## HR Records

**Employee Overview**
- Preferred Name
- Employee ID
- Title
- Tenure

**Access Security**
- Account Status
- Username
- Role
- Assigment Queue
- MFA Enabled
- Login Enabled
- Last Login

**Contact Details**
- Full Name
- Email
- Phone Number
- Street Address
- Street Address 2
- City
- State
- Zip Code
- Country (USA Default)
- Timezone
- Date of Birth
- Minecraft Username
- Discord Username

**Employment Details**
- Employment Status
- Employment Type
- Work Authorization
- Hire Date
- Termination Date
- Rehire Eligible
- Business Unit
- Title
- Reports To

**Compensation**
- Compensation Type
- PayFrequency
- HourlyRate
- Salary
- SalaryExempt
- Bonus Eligible
- Bonus Rate
- Direct Deposit Info

**Leave and Benefits**
- PTO Hours Available

**Emergency Contact**
- Full Name
- Phone
- Relation

**Qualifications**

**Record Audit**
- Creation Source
- Provisioning Status
- Created Timestamp
- Last Modified Timestamp
- Last Modified By

**Render Full Employee Record**

**Add Note**

**Employee Profile Notes**