# GoobyDesk

The Ultimate Simple, Lightweight, Databaseless Service Desk for Home Labbers, Families, and One Man MSPs.

**Current Version:**  v1.0.17

**Revision Date:** 2026.12.04

[GoobyDesk Repo Wiki](https://github.com/GoobyFRS/GoobyDesk/wiki) & [Production Deployment Guide](https://github.com/GoobyFRS/GoobyDesk/wiki/Production-Deployment-Guide).

## What is GoobyDesk

GoobyDesk is a Python3, Flask-based web application with simple YAML configuration! Mobile-friendly landing page with lightweight ticket submission. It has support for multiple technicians. It can send and receive email replies and it can send notifications to Slack and Discord! Accepts incoming webhooks from Tailscale and Uptime-Kuma!

> Lightweight, Readable, Ops-Friendly

## First-time setup

The Debian setup script creates `prod_data/` with the example configuration and
seed JSON files, and copies `example_data/example_dotenv` to `.env` in the
installation root. Existing files are not overwritten on repeat runs. Review
and replace the example records and credentials before production use.

## Cloudflare Turnstile

Turnstile is optional when its settings are all unset. To enable it, configure
`CF_TURNSTILE_SITE_KEY`, `CF_TURNSTILE_SECRET_KEY`, and
`CF_TURNSTILE_HOSTNAMES` in the deployment environment or ignored `.env` file.
The hostname setting is a comma-separated list of exact hostnames (no scheme or
path); do not include localhost or `127.0.0.1` in a production deployment.
Partially configured settings fail closed. Ticket submission, technician login,
and media requests each validate the token with Cloudflare Siteverify, including
the form action and returned hostname.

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
