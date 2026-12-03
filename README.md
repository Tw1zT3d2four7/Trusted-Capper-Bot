# Trusted Capper Bot

Discord bot that lets members apply for a **Trusted Capper** role. Members submit their bet history, the bot calculates their record (bets, win rate, units, ROI, track-record length), runs automatic checks against your thresholds, and evaluates the application automatically and grants the role when every qualification requirement is met.

## What it can and can't verify

Sportsbooks don't offer public APIs for reading a customer's account, so the bot can't log into a member's book. What it does instead:

- Calculates the record from a **CSV export** (Pikkit, Action Network, a Google Sheet, etc.)
- Flags **duplicate bets** that already appear in another member's submission (copied records)
- Retains the submitted CSV and evidence in the configured audit channel; the bot makes the routine qualification decision
- Keeps the stored record so `/audit` can flag cappers who later go cold

Applications that pass every configured check are automatically approved and assigned the Trusted Capper role. Staff are not required for routine approvals. Staff can still revoke a role for moderation.

## Commands

| Command | Who | What |
|---|---|---|
| `/apply record:<csv> proof:<image>` | Members | Automatically evaluates the submission and assigns the role if qualified |
| `/record [member]` | Members (own), staff (anyone) | Shows stored stats |
| `/submit-update record:<csv>` | Trusted Cappers | Adds newer bets to their record |
| `/audit` | Staff | Lists all cappers with ROI and units, flags underperformers |
| `/revoke member reason` | Staff | Removes the role |

## Automatic qualification defaults

The starting standards are **500 settled bets**, **180 calendar days** of history, **3% ROI**, and **+15 units** profit. Duplicate bets found in another member's record fail the automatic checks. These are configurable in `.env` using `MIN_BETS`, `MIN_DAYS`, `MIN_ROI`, and `MIN_UNITS`.

The bot calculates from the submitted CSV; it cannot independently authenticate sportsbook exports. Treat uploaded records as self-reported evidence, not a guaranteed proof of future profitability. The bot also records the application outcome in the configured review/audit channel.

## CSV format

Needs a header row with at least a date and a result (or profit) column. Recognised names (case-insensitive):

- date: `date`, `placed`, `placed_at`, `bet_date`
- sport: `sport`, `league`
- bet: `description`, `bet`, `pick`, `event`, `selection`
- odds: `odds`, `american_odds`, `price` (American like `-110`/`+150`, or decimal like `1.91`)
- stake: `stake`, `units`, `risk`, `wager` (defaults to 1 unit if missing)
- result: `result`, `status`, `outcome` (win/loss/push/pending, or W/L/P)
- profit: `profit`, `net`, `pnl` (optional; overrides the odds calculation)

## Setup

1. **Discord Developer Portal** → New Application → Bot → copy the token. No privileged intents are needed.
2. Invite with scopes `bot` and `applications.commands`, permission **Manage Roles** (plus Send Messages, Embed Links, Attach Files in the review channel).
3. In your server, drag the bot's role **above** the Trusted Capper role.
4. Turn on Developer Mode (User Settings → Advanced), then right-click to copy the server ID, Trusted Capper role ID, and staff review channel ID.
5. Run:

```bash
git clone <your repo url> && cd trusted-capper-bot
cp .env.example .env      # fill in the values
docker compose up -d --build
docker compose logs -f
```

## GitHub image builds

`.github/workflows/docker.yml` builds a multi-arch (amd64 + arm64) image on every push to `main` and on `v*` tags, and pushes it to `ghcr.io/<owner>/<repo>`. No secrets to configure; it uses the built-in `GITHUB_TOKEN`.

To run the prebuilt image on your server instead of building locally, uncomment `BOT_IMAGE` in `.env` and run:

```bash
docker compose pull && docker compose up -d
```

If the package is private, run `docker login ghcr.io` with a personal access token that has `read:packages`.

## Data

SQLite database lives in `./data` (mounted at `/data`). Back that folder up.
