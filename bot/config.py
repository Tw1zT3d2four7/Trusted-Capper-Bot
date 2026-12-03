import os


def _int(name, default=0):
    v = os.environ.get(name, "").strip()
    return int(v) if v else default


def _float(name, default=0.0):
    v = os.environ.get(name, "").strip()
    return float(v) if v else default


TOKEN = os.environ.get("DISCORD_TOKEN", "")
GUILD_ID = _int("GUILD_ID")
ROLE_ID = _int("TRUSTED_CAPPER_ROLE_ID")
REVIEW_CHANNEL_ID = _int("REVIEW_CHANNEL_ID")
STAFF_ROLE_ID = _int("STAFF_ROLE_ID")

MIN_BETS = _int("MIN_BETS", 500)
MIN_DAYS = _int("MIN_DAYS", 180)
MIN_ROI = _float("MIN_ROI", 3.0)
MIN_UNITS = _float("MIN_UNITS", 15.0)
AUDIT_MIN_ROI = _float("AUDIT_MIN_ROI", 0.0)

DB_PATH = os.environ.get("DB_PATH", "/data/trusted_capper.db")


def validate():
    missing = [
        n for n, v in (
            ("DISCORD_TOKEN", TOKEN),
            ("GUILD_ID", GUILD_ID),
            ("TRUSTED_CAPPER_ROLE_ID", ROLE_ID),
            ("REVIEW_CHANNEL_ID", REVIEW_CHANNEL_ID),
        ) if not v
    ]
    if missing:
        raise SystemExit(f"Missing required environment variables: {', '.join(missing)}")
