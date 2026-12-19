# ntfy Notifications

GoobyDesk can send a push notification through [ntfy](https://ntfy.sh) when a ticket
is created or its status changes. It works with ntfy.sh and self-hosted servers, and
is off by default.

## Set Up

1. Choose a topic name and subscribe to it in the ntfy app. On ntfy.sh, anyone who
   knows the name can read and send messages, so make it hard to guess.
2. Add this under `webhooks:` in `prod_data/configuration.yml`:

   ```yaml
   webhooks:
     ntfy:
       enabled: true
       server_url: "https://ntfy.sh"
       topic: "your-topic-name"
       priority: 3
   ```

3. If the topic needs a login, add an ntfy access token to `.env`:

   ```text
   NTFY_ACCESS_TOKEN=tk_your_token
   ```

4. Restart GoobyDesk and submit a test ticket.

Notifications contain the ticket number, plus the subject for new tickets or the new
status for updates. Use a self-hosted server if those should not leave your network.

## Options

| Option | Required | Description |
| --- | --- | --- |
| `enabled` | Yes | `true` or `false` |
| `server_url` | No | Server address without the topic. Default: `https://ntfy.sh` |
| `topic` | Yes | 1-64 letters, numbers, underscores, or hyphens |
| `priority` | No | Whole number from 1 (lowest) to 5 (highest). Default: 3 |

Use `https://` when you set an access token. Over `http://`, it is sent unencrypted.

## Troubleshooting

Errors are in the GoobyDesk log. A failed notification never blocks the ticket or the
other notification services.

| Log message | What to do |
| --- | --- |
| `ntfy server_url must be...` | Remove the topic or any other path from `server_url`. |
| `ntfy topic must be...` | Set `topic` and check it for unsupported characters. |
| `ntfy priority must be...` | Use a number from 1 to 5, without quotes. |
| `ntfy redirected the request` | Use the final address, usually `https://` instead of `http://`. |
| `ntfy returned HTTP status 401` or `403` | Check `NTFY_ACCESS_TOKEN` and the token's access to the topic. |
| `ntfy returned HTTP status 429` | You reached the server's rate limit. |
| `ntfy request timed out` or `Failed to connect to ntfy` | Check that the GoobyDesk host can reach the server. |
