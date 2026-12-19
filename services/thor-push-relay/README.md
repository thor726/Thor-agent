# Thor push relay

Small relay that wakes Thor Mobile phones through FCM (Firebase Cloud
Messaging). It exists so a Thor gateway running on a user's own machine can
notify their phone without holding Firebase credentials itself.

The relay is content-free by design:

- A gateway registers an install: `POST /v1/installs`
  `{install_key, fcm_token, prefs}`. Only the SHA-256 hash of the install
  key is stored.
- To notify, the gateway sends `POST /v1/wake` with
  `Authorization: Bearer <install_key>` and body `{kind, session_id?}`
  where `kind` is `message`, `test` or `cron`. **No message content ever
  passes through the relay.**
- The relay forwards an FCM data message `{kind, session_id}`; the phone
  shows a generic notification and reads the real content from its own
  gateway.
- `PUT /v1/installs/prefs` and `DELETE /v1/installs` (Bearer install key)
  manage the install. `GET /healthz` reports
  `{ok, fcm_configured}`.
- When FCM reports a token as unregistered/invalid, the install is deleted
  and the wake answers `410`, so the gateway clears its local pairing.

Prefs are a small JSON object owned by the phone. The relay honours
`enabled: false` and per-kind `message: false` / `cron: false` gates;
`test` wakes always go through (explicit user action).

## Run it

Without Firebase credentials the relay runs in dry-run mode (pairing works,
wakes are logged, `healthz` shows `fcm_configured: false`):

```bash
docker build -t thor-push-relay .
docker run -d --name thor-push-relay -p 8080:8080 \
  -v thor-push-relay-data:/data thor-push-relay
curl http://127.0.0.1:8080/healthz
```

Plain Python works too (needs `cryptography` only once FCM is configured):

```bash
pip install -r requirements.txt
RELAY_DB_PATH=./relay.db PORT=8080 python relay.py
```

## Production: relay.thoragent.web.id

1. **DNS** — point `relay.thoragent.web.id` (A/AAAA) at the relay server.
   This is an operator step; nothing in the app hard-codes the address, and
   users can point Thor Mobile at a different relay URL when pairing.
2. **Firebase** — create a Firebase project, register the Thor Mobile
   Android app, and create a service account with the Firebase Cloud
   Messaging API enabled. Download its JSON key **directly onto the relay
   server** (never send it through chat or commit it), `chmod 600`, and
   mount it read-only:

   ```bash
   docker run -d --name thor-push-relay \
     -p 127.0.0.1:8080:8080 \
     -v thor-push-relay-data:/data \
     -v /etc/thor-push-relay/fcm-service-account.json:/run/secrets/fcm.json:ro \
     -e FCM_SERVICE_ACCOUNT_FILE=/run/secrets/fcm.json \
     thor-push-relay
   ```

   `GET /healthz` must then report `fcm_configured: true`.
3. **TLS** — terminate HTTPS in front of the container, e.g. Caddy:

   ```caddyfile
   relay.thoragent.web.id {
       reverse_proxy 127.0.0.1:8080
   }
   ```

   Gateways refuse plain-HTTP relay URLs except on loopback, so TLS is
   required for real pairing. Add rate limiting at the proxy if desired;
   wake requests are already authenticated by the install key.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `FCM_SERVICE_ACCOUNT_FILE` | unset (dry-run) | Service account JSON path |
| `RELAY_DB_PATH` | `./relay.db` (`/data/relay.db` in Docker) | sqlite file |
| `HOST` / `PORT` | `0.0.0.0` / `8080` | Bind address |
