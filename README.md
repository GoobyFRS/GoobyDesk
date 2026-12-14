# GoobyDesk

The Ultimate Simple, Lightweight, Databaseless Service Desk for Home Labbers, Families, and One Man MSPs.

**Current Version:**  v1.1.27

**Revision Date:** 2026.12.14

[GoobyDesk Repo Wiki](https://github.com/GoobyFRS/GoobyDesk/wiki) & [Production Deployment Guide](https://github.com/GoobyFRS/GoobyDesk/wiki/Production-Deployment-Guide).

## First-Time Setup Source Revision

The first-time setup script installs one reviewed full commit SHA rather than
the mutable `main` branch tip. To install a different reviewed revision, set
`GOOBYDESK_SOURCE_REVISION` to a 40- or 64-character lowercase commit SHA before
running `helper_scripts/first_time_setup.sh`. The revision must be reachable
from `origin/main`.

## What is GoobyDesk

GoobyDesk is a Python3, Flask-based web application with simple YAML configuration! Mobile-friendly landing page with lightweight ticket submission. It has support for multiple technicians. It can send and receive email replies and it can send notifications to Slack, Discord, and Microsoft Teams! Accepts incoming webhooks from Tailscale and Uptime-Kuma!

> Lightweight, Readable, Ops-Friendly

## Tailscale Webhook Authentication

Set `TAILSCALE_WEBHOOK_KEY` in `.env` to the webhook secret shown by the Tailscale
admin console when the webhook endpoint is created. Configure the Tailscale endpoint
with `https://<GoobyDesk-host>/api/tailscale`.

GoobyDesk verifies Tailscale's `Tailscale-Webhook-Signature` header with HMAC-SHA256.
Requests with a missing or invalid signature receive HTTP `401` and do not create a
ticket. Keep the webhook secret private and rotate it in Tailscale and `.env` if it
is exposed.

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
