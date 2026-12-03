# Changelog

## 1.0.2

Fixes to the message view found on a real phone.

- **HTML email is never cut off.** The frame is re-measured whenever an image, font or layout finishes loading (it was measured once, before images arrived, so tall emails were clipped after the first few lines).
- **Plain mail looks native.** Short hand-typed mail (no tables, images or colours) is shown directly in the app's colours and font at a comfortable size, not inside a white box; designed newsletters still get their own white canvas.

## 1.0.1

Reading mail and signatures.

- **HTML email now renders properly.** `<style>` blocks, classes, `<font>`, `<center>`, table backgrounds and the `<body>` background/colour are kept (they were stripped before, which broke most newsletters and designed mail). Scripts, forms, event handlers, embeds and `javascript:` links are still removed, and the message is shown in a script-less sandboxed frame with its own CSP.
- **Fits the screen.** Wide, desktop-width emails are scaled down to fit a phone instead of scrolling sideways; the frame grows to the content, and re-fits when images or fonts finish loading or the window changes size.
- **Images always show.** The "Images are hidden" banner and the Display images step are gone. `http://` images are upgraded to HTTPS, and inline `cid:` pictures (logos, signatures) are resolved from the message's attachments and no longer listed as files.
- **Plain-text mail reads better:** links are clickable, quoted `>` lines are dimmed, long lines wrap.
- **Signatures for everyone.** Every user can set their own signature under Account (up to 1000 characters). It is added to new messages, replies (above the quoted text) and forwards. The dashboard signature is now the default for people who have not set one.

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
