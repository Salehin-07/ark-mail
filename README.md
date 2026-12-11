# Ark Mail

A Gmail-style, installable web mail app on [Resend](https://resend.com). Point it at a domain you verified in Resend and your people get real inboxes: send and receive from a clean, responsive UI. **No mail database**: messages stay in Resend; the app keeps only addresses, password hashes and your settings.

- **Zero required configuration.** Start it and sign in with `admin@<domain>` / `ark`; finish setup in the dashboard.
- **Everything is changeable from the dashboard**: Resend key, domain, limits, password policy, keep-alive, storage, accent colour. Each option shows where its value comes from and can be reset.
- **Installable PWA** with offline notice, app shortcuts and share-to-compose.
- **Render, Docker and any VPS**: one `Dockerfile`, a `render.yaml` blueprint, and `python serve.py` everywhere.
- **Survives free hosting**: accounts and settings can live in a (private or public, auto-encrypted) GitHub repo.
- **MCP for AI apps.** Claude Code, Codex, opencode, Gemini, Claude, ChatGPT and more can read, search and send mail as a mailbox you choose, by token or OAuth. Only admins can add connections. See [docs/MCP.md](docs/MCP.md).
- **Quiet UI**: no popups, no success banners. Errors are inline and say what to do.

## Quick start

```bash
docker run -d -p 8000:8000 -v ark-mail-data:/data ghcr.io/salehin-07/ark-mail
# or, from a checkout
uv sync && uv run python serve.py
```

Open <http://localhost:8000>, sign in as `admin@localhost` / `ark`, then **Dashboard → Mail**: set your domain and paste the Resend API key. The page lists the DNS records Resend needs and has a **Send test message** button that shows Resend's real answer.

> The first admin is `admin@<mail domain>` with password `ark`. Change it right away (a red notice stays until you do). Passwords must be at least 8 characters.

## Deploy on Render

1. **New → Blueprint**, pick this repo (it reads [`render.yaml`](render.yaml)). Nothing needs filling in.
2. Open the service URL, sign in, and use **Dashboard → Mail** and **Storage**.
3. Free plans wipe the disk on every redeploy. To keep your data, add three variables in Render → Environment: `GITHUB_STORAGE_REPO`, `GITHUB_STORAGE_TOKEN` (and optionally `STORAGE_PASSPHRASE` to encrypt it). Everything else is saved with your data inside that repo.

Details, VPS and Docker Compose notes: [docs/DEPLOY.md](docs/DEPLOY.md). Every option: [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## How it works

| Thing | Where it lives |
|---|---|
| Messages (inbox, sent, attachments) | Resend, queried on demand and cached briefly |
| Accounts, settings, generated secret key | One JSON document: local file or a GitHub repo, optionally encrypted |
| Storage connection (repo, token) | Environment, and `data/bootstrap.json` when saved from the dashboard |
| Encryption passphrase | Environment only (`STORAGE_PASSPHRASE`); never stored. Off when unset |
| MCP tokens and approved apps | The same JSON document (tokens only as hashes) |
| "Unread" markers | The user's own browser |

A mailbox is simply an address. Users see mail addressed to them (To/Cc/Bcc) and mail they sent; ownership is checked server-side on every message and attachment, and the sender is always taken from the session.

## Sending problems?

**Dashboard → Mail** shows whether the domain is verified, lists the DNS records with their status, and sends a test message. The usual causes: the domain is not verified in Resend, the mail domain here does not match the verified one, or the API key is send-only (listing mail needs full access). Messages and errors name the exact cause.

## Security

CSRF on every form; cookies are `HttpOnly`, `SameSite=Lax` and `Secure` over HTTPS; sessions end when a password changes; sign-in and sending are rate limited; received HTML is sanitised and shown in a script-less sandboxed frame with its own CSP; strict CSP. Secrets are write-only in the dashboard. Lost the admin password? Set `RESET_ADMIN_PASSWORD` once, or run `python -m arkmail reset-password`.

## Development

```bash
uv sync
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run python scripts/build_docs.py   # regenerates docs/CONFIGURATION.md
```

Layout: `arkmail/` (app factory, `settings.py` registry, `state.py`, `users.py`, `mail.py`, `storage/`, `blueprints/`), `tests/`, `docs/`, `Dockerfile`, `render.yaml`.

MIT licensed. Made by Md Abu Salehin.
