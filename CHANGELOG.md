# Changelog

## 1.0.0

A ground-up rewrite; the repository history was restarted at this release.

- **Dashboard-first configuration.** Every option (Resend key, mail domain, limits, password policy, sessions, rate limits, keep-alive, accent colour, storage) is editable in the dashboard, takes effect immediately, shows its real value and source (saved / environment / default) and can be reset. Secrets are write-only.
- **Zero-config start.** No variable is required: first admin is `admin@<domain>` / `ark`, the secret key is generated and stored, the domain is derived from the public URL. Passwords must be at least 8 characters.
- **Accounts:** admin and user roles, reset, promote/demote, two-step delete without browser dialogs; changing the mail domain renames every account.
- **Sending fixed and diagnosable:** base64 attachments (were integer lists, about 5x larger), retry on Resend rate limits, duplicate-submit protection via idempotency keys, specific messages for unverified domains and bad keys, domain/DNS status page, test message.
- **PWA:** manifest, service worker with offline page, icons (including maskable), app shortcuts, share-to-compose, install entry in the account menu.
- **Storage:** local file or GitHub repo, optional passphrase encryption (environment-only `STORAGE_PASSPHRASE`, off when unset, switchable in the dashboard without data loss), live switching with a safe choice when data already exists, locked-mode explanation page instead of crash loops.
- **Deploy:** `Dockerfile` (non-root, healthcheck), `docker-compose.yml`, Render blueprint, `serve.py` launcher, CI and release workflows (assets, checksums, multi-arch image).
- **Quiet UI:** no success banners or confirm dialogs; warnings live in the dashboard checklist.
- Docker: gunicorn control socket disabled and a writable home for the non-root user.
- Dashboard pages: Overview, Accounts, Mail, General, Security, Keep-alive, Storage, System (log tail).
