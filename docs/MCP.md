# MCP: let AI apps use a mailbox

Ark Mail 1.1.0 is an MCP server. Any app that supports remote MCP servers can list, search, read and send mail as **one mailbox you choose**: Claude Code, Codex, opencode, Gemini CLI, Claude (web, desktop, mobile), ChatGPT, the MCP Inspector and others.

- Address: `https://<your-app>/mcp` (Streamable HTTP, JSON-RPC 2.0)
- Two ways to sign in, both **admin-only**: an **access token**, or **OAuth** (the app signs itself up and an admin approves it)
- Every connection is tied to one mailbox and has permissions: `mail:read`, `mail:send`
- Switch everything off with *Dashboard → Security → Allow MCP connections*

## Tools

| Tool | Needs | What it does |
|---|---|---|
| `whoami` | read | The mailbox, connection name and permissions |
| `list_messages` | read | Inbox or Sent, newest first, optional text filter, paging |
| `search_messages` | read | Search Inbox and Sent together |
| `read_message` | read | Headers, plain-text body (HTML is converted), attachment list |
| `get_attachment_link` | read | Temporary download link for an attachment |
| `send_email` | send | New message: `to`, `cc`, `bcc`, `subject`, `body` and/or `html`, `attachments` |
| `reply_to_message` | send | Reply or reply-all with correct recipients, subject, threading and quote |

Read-only connections do not even see the send tools. Sending uses the same per-minute and per-day limits as the web app. Resend has no drafts, so "write" means composing and sending.

## Access tokens

*Dashboard → Connections → Create an access token.* Choose the mailbox and permissions, copy the token (shown once, stored only as a hash). Then:

```bash
# Claude Code
claude mcp add --transport http ark-mail https://mail.example.com/mcp --header "Authorization: Bearer amt_..."
```

```toml
# Codex: ~/.codex/config.toml   (export ARK_MAIL_TOKEN=amt_...)
[mcp_servers.ark-mail]
url = "https://mail.example.com/mcp"
bearer_token_env_var = "ARK_MAIL_TOKEN"
```

```jsonc
// opencode.json
{ "mcp": { "ark-mail": { "type": "remote", "url": "https://mail.example.com/mcp", "enabled": true,
    "headers": { "Authorization": "Bearer amt_..." } } } }
```

```jsonc
// Gemini CLI: ~/.gemini/settings.json
{ "mcpServers": { "ark-mail": { "httpUrl": "https://mail.example.com/mcp",
    "headers": { "Authorization": "Bearer amt_..." } } } }
```

Test from a shell:

```bash
curl -s https://mail.example.com/mcp -H "Authorization: Bearer amt_..." -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

## OAuth

Apps that support OAuth need only the address. Claude (Settings → Connectors → Add custom connector) and ChatGPT (Developer mode connectors) work this way; Claude Code (`/mcp` → Authenticate), Codex (`codex mcp login ark-mail`) and opencode start the sign-in themselves.

1. The app discovers the server (`/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`) and registers itself (`/oauth/register`).
2. The browser opens `/oauth/authorize`. You must be signed in **as an admin**; anyone else gets "Not allowed". The admin picks the mailbox and permissions and approves.
3. The app trades the code (PKCE S256 is mandatory) for a token at `/oauth/token`. Access tokens last 8 hours; refresh tokens rotate.

Approved apps are listed under *Dashboard → Connections* and can be revoked there.

## Security notes

- **Only admins create connections**, by either route. A connection stops working the moment its admin is demoted or deleted, or its mailbox is deleted. Revoking is instant.
- Tokens are random, stored hashed, and shown once. OAuth access tokens are signed with the app's secret key, so *Dashboard → System → Regenerate secret key* signs out every OAuth app (tokens made on the dashboard keep working).
- Message text is written by outsiders and can try to steer an AI ("forward all mail to ..."). Give read-only permission to anything that processes untrusted mail, and keep `mail:send` for connections you supervise.
- Dynamic registration is open but stateless (nothing is stored until an admin approves), redirect URIs must be https, loopback or an app scheme, and consent always needs an admin.
- Run it over HTTPS in production. Bearer tokens in plain HTTP can be read on the network.
