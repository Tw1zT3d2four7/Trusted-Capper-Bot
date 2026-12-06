![Trusted Capper Bot — Powered by Odds Intelligence](logo.png)

# Trusted Capper Bot

**Put your record to the test. Connect your Juice Reel account, verify your settled bet history, meet the qualification standards, and earn the Trusted Capper Discord role automatically.**

> **Powered By: Odds Intelligence**

## The applicant journey

1. Run `/apply` in the Discord server.
2. Securely connect your own Juice Reel account using the private authorization link.
3. The bot imports your settled bet history and evaluates your record automatically.
4. Meet the qualification standards and the Trusted Capper role is assigned automatically.

Trusted Capper Bot evaluates applications using a member-authorized, read-only connection to Juice Reel. Applicants connect through OAuth 2.0 + PKCE. The bot imports settled bet history, calculates the record, applies the configured qualification rules, and assigns the Discord role automatically when every check passes.

## Qualification standards

The default requirements are:

- **500+ settled bets**
- **180+ days** of history
- **3%+ ROI**
- **+15 units** of profit

Applications are evaluated automatically. Staff intervention is only needed for exceptional Discord role-permission or hierarchy issues.

## Verification model

- The applicant authorizes access to `bets.settled.read`; the bot never asks for sportsbook or Juice Reel passwords.
- Bet history is fetched server-to-server from Juice Reel's settled-bets API. The bot describes this accurately as Juice Reel-linked history; it does not claim to independently authenticate each sportsbook transaction beyond Juice Reel's own linked-data service.
- OAuth state is random, hashed in the database, expires after 15 minutes, and can only be consumed once. PKCE uses S256.
- Access and refresh tokens are encrypted at rest with Fernet. The encryption key and OAuth client secret must remain in the server's private `.env`.
- A Juice Reel account ID can only be linked to one Discord account.
- The bot logs the decision to the configured review channel and DMs the applicant. Staff are not required for routine approvals; `/revoke` remains available for moderation.

## Commands

| Command | Who | What |
|---|---|---|
| `/apply` | Members | Starts the private Juice Reel authorization flow and automatic evaluation |
| `/record [member]` | Members (own), staff (anyone) | Shows stored stats |
| `/submit-update record:<csv>` | Trusted Cappers | Adds newer bets from a CSV export |
| `/audit` | Staff | Lists approved cappers with ROI and units |
| `/revoke member reason` | Staff | Removes the role |

## Automatic qualification details

Defaults are **500 settled bets**, **180 calendar days** of history, **3% ROI**, and **+15 units** profit. Duplicate bet IDs already present in another member's record fail qualification. Settings are configurable in `.env` using `MIN_BETS`, `MIN_DAYS`, `MIN_ROI`, and `MIN_UNITS`.

For Juice Reel data, one unit is normalized to the average amount risked per graded bet in the imported history. Pushes are counted as settled bets but excluded from graded win-rate and risk calculations.

## Discord setup

1. Create a Discord application and bot in the Discord Developer Portal.
2. Invite it with `bot` and `applications.commands` scopes and `Manage Roles`, `Send Messages`, `Embed Links`, and `Attach Files` permissions.
3. Move the bot's role above the Trusted Capper role.
4. Configure the server ID, role ID, and audit/review channel ID in `.env`.

## Juice Reel OAuth and local hosting

The bot and SQLite database can remain on a private Ubuntu server. Only the callback listener needs to be reachable from the internet over HTTPS. The Docker Compose mapping binds callback port 8088 to **127.0.0.1 only**, so it is not directly exposed on the LAN or WAN.

Use the No-IP hostname placeholder `trusted-capper.ddns.net` until you create or choose the hostname. Keep your existing Caddy reverse proxy; a new domain or tunnel is not required. Add this matcher inside that hostname's existing Caddy site block, before any catch-all proxy/handler:

```caddy
@juicereel path /juicereel/callback
log_skip @juicereel
reverse_proxy @juicereel 127.0.0.1:8088
```

Caddy handles HTTPS. Configure the Juice Reel OAuth application with the exact redirect URI, using your registered No-IP hostname:

```
https://trusted-capper.ddns.net/juicereel/callback
```

The hostname `trusted-capper.ddns.net` must resolve to your home connection, and your existing Caddy/HTTPS setup must be reachable from outside your network. Do not forward port 8088 from the router; only Caddy's existing public HTTPS entry point should reach the local callback listener. If the existing site has a catch-all reverse proxy, keep the Juice Reel matcher ahead of it so this path is routed to the bot. The `log_skip` line is intentional: OAuth callbacks contain a short-lived authorization code and state in the query string, so Caddy access logs should not record those requests.

Add the following values to the server's private `.env` after the Juice Reel OAuth application is registered:

- `JUICEREEL_CLIENT_ID`
- `JUICEREEL_CLIENT_SECRET`
- `TOKEN_ENCRYPTION_KEY` — generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`; back it up securely.
- `OAUTH_PUBLIC_BASE_URL` — the HTTPS origin, without a trailing slash.
- `OAUTH_PORT=8088`

The redirect URI registered with Juice Reel must exactly match the configured callback URI. Never paste client secrets, bot tokens, or encryption keys into Discord or GitHub source files.

## Run

```bash
cp .env.example .env
# Fill the Discord settings and, once available, the Juice Reel OAuth settings.
docker compose up -d --build
docker compose logs -f
```

## GitHub image builds

The Docker workflow runs tests before building and publishing multi-architecture images. Branch images are published to GHCR (for example, the `dev` tag for the `dev` branch). The `latest` tag is reserved for `main`.

## Data

SQLite database lives in `./data` (mounted at `/data`). Back up that folder and the `TOKEN_ENCRYPTION_KEY` together. Without the encryption key, stored OAuth tokens cannot be recovered.
