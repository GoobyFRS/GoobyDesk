# GoobyDesk

The Ultimate Simple, Lightweight, Databaseless Service Desk for Home Labbers, Families, and One Man MSPs.

**Current Version:**  v1.1.54

**Revision Date:** 2027.01.01

[GoobyDesk Repo Wiki](https://github.com/GoobyFRS/GoobyDesk/wiki) & [Production Deployment Guide](https://github.com/GoobyFRS/GoobyDesk/wiki/Production-Deployment-Guide).

## What is GoobyDesk

GoobyDesk is a Python3, Flask-based web application with simple YAML configuration! Mobile-friendly landing page with lightweight ticket submission. It has support for multiple technicians. It can send and receive email replies and it can send notifications to Slack, Discord, Microsoft Teams, and [ntfy](https://github.com/GoobyFRS/GoobyDesk/wiki/ntfy-Notifications)! Accepts incoming webhooks from Tailscale and Uptime-Kuma!

> Lightweight, Readable, Ops-Friendly

## Network Address

New installations listen on `127.0.0.1:5200`. Point your reverse proxy there.

Installations made before v1.1.50 listen on `127.0.0.1:8000`, and upgrades do not change that. To move one to the new port:

1. In `/etc/systemd/system/goobydesk.service`, change the Gunicorn bind address to `127.0.0.1:5200`.
2. In your reverse proxy, such as `/etc/caddy/Caddyfile`, change the GoobyDesk address to `127.0.0.1:5200`.
3. Update anything else that uses the old address, such as GoobyDesk-MCP or an uptime monitor.
4. Run `sudo systemctl daemon-reload`, then restart GoobyDesk and the reverse proxy.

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
