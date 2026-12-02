# Deploying Ark Mail

Ark Mail is one process. Keep it that way: accounts and settings are cached in memory and (optionally) written to a single GitHub file.

## Render (free plan)

1. Fork or push this repo, then **New → Blueprint** and choose it. `render.yaml` builds the `Dockerfile`, health-checks `/healthz` and generates `SECRET_KEY`.
2. Open `https://<service>.onrender.com`, sign in with `admin@<service>.onrender.com` / `ark`.
3. **Dashboard → Mail**: set *Mail domain* to the domain you verified in Resend (all accounts are renamed for you) and paste the API key. Use *Send test message*.
4. **Make data survive redeploys.** The free disk is wiped on each deploy. Create a **separate private repo** (for example `ark-mail-data`) and a fine-grained token with *Contents: read & write* on it only, then add to Render → Environment:

   | Variable | Value |
   |---|---|
   | `GITHUB_STORAGE_REPO` | `owner/ark-mail-data` |
   | `GITHUB_STORAGE_TOKEN` | the token |
   | `STORAGE_PASSPHRASE` | optional: encrypts the stored data (see below) |

   After the redeploy the app reads everything else (accounts, Resend key, limits) from that repo.

   **Encryption.** Set `STORAGE_PASSPHRASE` and the data is encrypted. It exists only in the environment: the app never saves or shows it, and if you forget it the data is lost for good. Without it nothing is encrypted, so keep the repo private. With a passphrase set, an admin can switch encryption off and on in Dashboard → Storage at any time; nothing is lost either way, the next write just uses the new mode.
5. Keep-alive pings the public URL every 10 minutes so the service does not sleep. An external monitor (UptimeRobot) on `/healthz` also wakes it after a deploy.

Outbound SMTP is not used; everything goes through Resend's HTTPS API, which works on free plans.

## Docker / Compose

```bash
cp .env.example .env      # optional
docker compose up -d      # data is kept in the ark-mail-data volume
```

Behind a reverse proxy (Caddy, nginx), forward `X-Forwarded-For/Proto/Host`; the app trusts exactly one proxy hop and marks cookies `Secure` when the request was HTTPS.

## VPS without Docker

```bash
uv sync --no-dev && PORT=8000 uv run python serve.py
```

Run it under systemd or similar. Windows uses Werkzeug's threaded server instead of gunicorn.

## Recovery

| Problem | Fix |
|---|---|
| Lost admin password | Set `RESET_ADMIN_PASSWORD=new-pass-here` once and restart, or `python -m arkmail reset-password` |
| Page says "can't open its data" | Correct the storage variables shown on that page. If a connection saved in the dashboard broke, set `IGNORE_BOOTSTRAP=1` once |
| Everyone signed out after a redeploy | `SECRET_KEY` was not set and the data was not persisted; connect GitHub storage |
| "Stored data is encrypted" | `STORAGE_PASSPHRASE` is missing or wrong. If it is lost, delete the data file from the data repo to start fresh |
