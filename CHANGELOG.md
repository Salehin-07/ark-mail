# Changelog

## 1.1.1

A better reply.

- **Reply, Reply all and Forward open under the message**, so you can read while you write. The cursor starts above your signature.
- **Quoted text is folded away** instead of filling the writing box; open it to read or trim it.
- **Sent and received replies show only the new text**; older quotes sit behind a ••• button, including on replies you already sent.
- Fixed the signature landing below the quoted text when sending from a browser.
- HTML-only mail is now quoted and forwarded with its text instead of nothing.
- Reply all no longer lists the same person twice, and has its own button under messages with several recipients.

## 1.1.0

MCP: let AI apps read, search and send mail. See [docs/MCP.md](docs/MCP.md).

- **MCP server at `/mcp`** (Streamable HTTP). Works with Claude Code, Codex, opencode, Gemini CLI, Claude (web, desktop, mobile), ChatGPT and any client that supports remote MCP servers. Tools: `whoami`, `list_messages`, `search_messages`, `read_message`, `get_attachment_link`, `send_email`, `reply_to_message`.
- **Two ways in, both admin-only.** Access tokens made under *Dashboard → Connections* (shown once, stored hashed), or OAuth 2.1 (discovery, dynamic client registration, PKCE S256, refresh-token rotation) where an admin must be signed in to approve an app, pick its mailbox and its permissions.
- **Permissions per connection:** read and/or send. Read-only connections do not see the send tools. Sending shares the web app's per-minute and per-day limits.
- **Safe by construction.** A connection is bound to one mailbox, stops when its admin is demoted or deleted, and can be revoked instantly. New switch *Allow MCP connections* under Security turns everything off.
- New **Connections** page: server address, create and revoke tokens, approved OAuth apps with last use, copy-paste setup for each client.
- Accounts file gains an `mcp` section (older files load unchanged).

## 1.0.5

A redesigned compose page.

- **Recipient fields fixed.** From, To, Cc, Bcc and Subject each sit on one line, grouped in one box, with the field you are typing in marked.
- **Cc and Bcc** are small buttons that disappear once their field is open.
- Boxed message area, a labelled Attach button and a Send bar that stays on screen.

## 1.0.4

Signatures, sent mail, plain mail and speed.

- **No signature length limit.** The 1000 / 5000 character caps are gone, for plain-text and HTML signatures.
- **No more white box around mail with a signature.** A short note stays in the app's colours even when it ends in a signature (logo, table, colours), whether you sent it or someone sent it to you. Signature blocks are ignored when deciding whether a message is a designed newsletter (ours, Gmail, Thunderbird, Outlook, and mail Ark Mail sent before this version). In dark mode, signature colours that assume a white page are made readable.
- **Attachments show in Sent.** Files you sent are now listed in the sent message and can be downloaded, like on received mail.
- **Plain mail with attachments stays plain.** Notes with attachments, pasted pictures, `<font>`/`<style>` markup from Outlook or Apple Mail, or a tracking pixel are no longer shown in a white box; only layout tables, background colours/images and pictures from the web mark a message as a designed newsletter.
- **Faster.** Measured on a 1,500-message mailbox with a 250 ms Resend round trip:
  - Inbox and search pages render about 5x faster (33 ms to 6 ms): the parsed, sorted listing is reused until the mailbox cache expires, instead of being rebuilt on every request.
  - Reopening a message, replying to it or forwarding it takes about 2 ms instead of a Resend round trip (about 250 ms): messages never change, so they are kept for 5 minutes (ownership is still checked on every request).
  - Pages, stylesheet, script and JSON are gzip-compressed (inbox 53 KB to 4.5 KB, stylesheet 22 KB to 5 KB).
  - Static files are cached for a year by the browser (their URLs already change with every edit), so repeat visits and the installed app load them from the device.
  - A slow Gravatar or logo lookup no longer ties up a web thread: it carries on in a small background pool, the initial letter shows meanwhile and the picture appears on the next view. The lookup timeout is 3 s (was 4 s) and the server now runs 16 threads by default (was 8, `WEB_THREADS`).

## 1.0.3

More senders get a picture.

- **Company logos.** Gravatar only covers a minority of people, so senders without one now show their company's logo, taken from the address's domain (`noreply@github.com` shows GitHub, `mail.shop.co.uk` tries `mail.shop.co.uk` then `shop.co.uk`). Personal providers such as gmail.com and outlook.com are skipped, because their logo says nothing about the person; those senders keep the coloured initial.
- Lookups still go through this server only: Gravatar gets a one-way hash, the logo service gets the bare domain, and every answer (including "nothing found") is cached. Two dashboard switches under Mail: *Show Gravatar pictures* and *Show company logos*.

## 1.0.2

Accounts, pictures and signatures.

- **Admins can delete any account.** The root admin and your own account can be deleted too (two taps, no dialogs); the only protection left is that the last remaining admin cannot be removed. Deleting the root account hands the root role to the longest-standing admin, and the default `admin@<domain>` account is no longer re-created on restart once you have removed it.
- **Profile pictures on mail.** Senders and recipients show their picture in the inbox, Sent list and the open message, falling back to the initial letter. People outside your server use their public Gravatar, looked up through this server (the browser never contacts Gravatar; only a one-way hash of the address is sent, and answers are cached). Switch it off under Dashboard → Mail → *Show sender pictures*.
- **Pictures for your own mailboxes.** Everyone can upload a profile picture under Account; it is cropped to a square and shrunk in the browser, stored with the account data (so it survives Render redeploys with GitHub storage) and shown to everyone on the server, including in the account menu and the dashboard.
- **HTML signatures.** A signature can now be HTML (links, bold, images, tables) per user or as the dashboard default. It is sanitised (no scripts, forms or `<style>`), previewed in Account and Compose, added to the HTML part of outgoing mail and as a plain-text equivalent in the text part, and placed above the quoted text in replies and forwards. Compose has an *Add my signature* switch.
- Removed the mail icon from the top bar (the app name still opens the inbox).

## 1.0.1

Reading mail and signatures.

- **HTML email now renders properly.** `<style>` blocks, classes, `<font>`, `<center>`, table backgrounds and the `<body>` background/colour are kept (they were stripped before, which broke most newsletters and designed mail). Scripts, forms, event handlers, embeds and `javascript:` links are still removed, and the message is shown in a script-less sandboxed frame with its own CSP.
- **Fits the screen.** Wide, desktop-width emails are scaled down to fit a phone instead of scrolling sideways; the frame grows to the content, and re-fits when images or fonts finish loading or the window changes size.
- **Images always show.** The "Images are hidden" banner and the Display images step are gone. `http://` images are upgraded to HTTPS, and inline `cid:` pictures (logos, signatures) are resolved from the message's attachments and no longer listed as files.
- **HTML email is never cut off.** The frame is sized as soon as the message is parsed and re-measured whenever an image, font or layout change arrives, so a slow or stalled tracking pixel can no longer leave a tall email clipped.
- **Plain mail looks native.** Short hand-typed mail (no tables, images or colours) is shown directly in the app's colours and font, not in a white box; designed newsletters keep their own white canvas.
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
