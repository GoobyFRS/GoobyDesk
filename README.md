# GoobyDesk

The Ultimate Simple, Lightweight, Databaseless Service Desk for Home Labbers, Families, and One Man MSPs.

**Current Version:**  v1.1.15

**Revision Date:** 2026.12.11

[GoobyDesk Repo Wiki](https://github.com/GoobyFRS/GoobyDesk/wiki) & [Production Deployment Guide](https://github.com/GoobyFRS/GoobyDesk/wiki/Production-Deployment-Guide).

## What is GoobyDesk

GoobyDesk is a Python3, Flask-based web application with simple YAML configuration! Mobile-friendly landing page with lightweight ticket submission. It has support for multiple technicians. It can send and receive email replies and it can send notifications to Slack, Discord, and Microsoft Teams! Accepts incoming webhooks from Tailscale and Uptime-Kuma!

> Lightweight, Readable, Ops-Friendly

See [Changes Module operations and migration](docs/changes.md) for the
change-request lifecycle, approval policy, data files, and migration procedure.

## Chat Webhook Configuration

Configure Discord, Slack, and Microsoft Teams under `webhooks` in
`prod_data/configuration.yml`:

```yaml
webhooks:
  discord:
    enabled: true
    webhook_url: "https://discord.com/api/webhooks/example"
  slack:
    enabled: false
    webhook_url: ""
  teams365:
    enabled: false
    webhook_url: ""
```

Restart GoobyDesk after changing this configuration. The nested `webhooks`
layout takes precedence over legacy top-level `discord`, `slack`, and
`teams365` sections. Existing top-level legacy sections remain supported for
migration but should be moved into `webhooks` when updating an installation.

When migrating, copy each service's `enabled` and `webhook_url` values under
`webhooks`, remove or leave the legacy sections unchanged, and restart the
application. Never share a real webhook URL in logs or issue reports.

## Screenshots

### Home/Index/Ticket Submission

![Desktop_Index](https://github.com/user-attachments/assets/afba3f0c-81ed-4c15-a02d-55d9a8a93a5e)

### Login Page

![Desktop_Login](https://github.com/user-attachments/assets/dd5a7347-8870-447f-9306-2368e8ed0cbd)

### Dashboard

![Desktop_Dashboard](https://github.com/user-attachments/assets/1d66b9d9-ebe2-4aed-b6f7-eaaead88def4)

### Ticket Commander View

![Desktop_Ticket_Commander](https://github.com/user-attachments/assets/e45dc286-7aa9-4fbd-b238-7e40ffef926b)

### Slack Alert

![Slack_Alert](https://github.com/user-attachments/assets/7145d95c-7db6-47f9-9eb5-bc11fb499162)

### Discord Alert

![Discord_Alert](https://github.com/user-attachments/assets/05010365-00fe-4ad6-a3eb-807909708f04)
