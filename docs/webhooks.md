# Incoming Webhooks

Each sender needs its own secret in `.env`. A webhook whose secret is missing or
blank rejects every request with `401`, so upgrade steps must include setting the
secrets below.

| Sender | Endpoint | Environment variable |
| --- | --- | --- |
| Tailscale | `/api/tailscale` | `TAILSCALE_WEBHOOK_KEY` |
| Uptime Kuma | `/api/uptime-kuma` | `UPTIME_KUMA_WEBHOOK_KEY` |
| LibreNMS | `/api/librenms` | `LIBRENMS_WEBHOOK_KEY` |

Generate a separate random secret for Uptime Kuma and LibreNMS:

```shell
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Restart GoobyDesk after editing `.env`. Always use an `https://` URL, because
Uptime Kuma and LibreNMS send the secret in a request header.

## Tailscale

Use the secret Tailscale shows when you create the webhook. Tailscale signs each
request with it.

## Uptime Kuma

1. Add a notification of type **Webhook**.
2. Set **Post URL** to `https://your-goobydesk-host/api/uptime-kuma`.
3. Set **Request Body** to **application/json**.
4. Enable **Additional Headers** and enter:

   ```json
   {"Authorization": "Bearer YOUR_UPTIME_KUMA_WEBHOOK_KEY"}
   ```

5. Select **Test**. GoobyDesk accepts the test but creates no ticket. Only DOWN and
   PENDING alerts create tickets.

## LibreNMS

1. Add an alert transport of type **API** with method **POST**.
2. Set **API URL** to `https://your-goobydesk-host/api/librenms`.
3. Set **API Headers**, one per line:

   ```text
   Authorization=Bearer YOUR_LIBRENMS_WEBHOOK_KEY
   Content-Type=application/json
   ```

4. Set **API Body**:

   ```json
   {"hostname": "{{ $hostname }}", "title": "{{ $title }}", "severity": "{{ $severity }}", "state": {{ $state }}}
   ```

Only new alerts (`state` is the number `1`) create tickets. Do not add `$msg` to the
body: its line breaks make the JSON invalid.
