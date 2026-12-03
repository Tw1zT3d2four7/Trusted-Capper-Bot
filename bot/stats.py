import csv
import hashlib
import io
from datetime import date, datetime

from . import config

ALIASES = {
    "date": ("date", "placed", "placed_at", "bet_date", "event_date", "time", "settled"),
    "sport": ("sport", "league"),
    "description": ("description", "bet", "pick", "selection", "event", "game", "market", "name"),
    "odds": ("odds", "american_odds", "price"),
    "stake": ("stake", "units", "unit", "risk", "wager", "amount"),
    "result": ("result", "status", "outcome", "grade"),
    "profit": ("profit", "net", "pnl", "profit_loss", "units_won"),
}
FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%d-%b-%Y", "%b %d, %Y", "%B %d, %Y")
WIN = {"w", "win", "won", "winner"}
LOSS = {"l", "loss", "lost", "lose", "loser"}
PUSH = {"p", "push", "void", "voided", "draw", "tie", "refund", "refunded", "cancelled", "canceled"}
MAX_ROWS = 20000


def _norm(h):
    return h.strip().lower().replace(" ", "_").replace("-", "_")


def _num(v):
    if v is None:
        return None
    s = str(v).strip().replace("$", "").replace(",", "").replace("+", "")
    if s.lower().endswith("u"):
        s = s[:-1]
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    try:
        return float(s)
    except ValueError:
        return None


def _date(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for fmt in FORMATS:
        for cand in (s, s.split(" ")[0], s.split("T")[0]):
            try:
                return datetime.strptime(cand, fmt).date()
            except ValueError:
                continue
    return None


def _result(v):
    s = (v or "").strip().lower()
    if s in WIN:
        return "win"
    if s in LOSS:
        return "loss"
    if s in PUSH:
        return "push"
    return "pending"


def _win_profit(odds, stake):
    if odds is None or odds == 0:
        return None
    if abs(odds) < 100:  # decimal odds
        return stake * (odds - 1) if odds > 1 else None
    return stake * (odds / 100) if odds > 0 else stake * (100 / abs(odds))


def parse_csv(text):
    """Returns (rows, skipped). Raises ValueError if the columns can't be recognised."""
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("The CSV is empty.")
    headers = {_norm(h): h for h in reader.fieldnames if h}
    pick = {}
    for key, names in ALIASES.items():
        for n in names:
            if n in headers:
                pick[key] = headers[n]
                break
    if "date" not in pick or not ({"result", "profit"} & pick.keys()):
        raise ValueError("The CSV needs at least a date column and a result (or profit) column.")

    def g(raw, key):
        return raw.get(pick[key]) if key in pick else None

    rows, skipped = [], 0
    for raw in reader:
        if len(rows) >= MAX_ROWS:
            break
        d = _date(g(raw, "date"))
        if not d:
            skipped += 1
            continue
        odds = _num(g(raw, "odds"))
        stake = _num(g(raw, "stake"))
        if not stake or stake <= 0:
            stake = 1.0
        profit_in = _num(g(raw, "profit"))
        result = _result(g(raw, "result"))
        if result == "pending" and profit_in is not None:
            result = "win" if profit_in > 0 else "loss" if profit_in < 0 else "push"

        if profit_in is not None:
            profit = profit_in if result != "pending" else 0.0
        elif result == "win":
            profit = _win_profit(odds, stake)
            if profit is None:
                skipped += 1
                continue
        elif result == "loss":
            profit = -stake
        else:
            profit = 0.0

        desc = (g(raw, "description") or "").strip()[:200]
        sport = (g(raw, "sport") or "").strip()[:40]
        key = f"{d.isoformat()}|{sport.lower()}|{desc.lower()}|{odds}|{stake}"
        rows.append({
            "hash": hashlib.sha1(key.encode()).hexdigest(),
            "placed_at": d.isoformat(),
            "sport": sport,
            "description": desc,
            "odds": odds,
            "stake": stake,
            "result": result,
            "profit": round(profit, 4),
        })
    return rows, skipped


def summarize(rows):
    settled = [r for r in rows if r["result"] in ("win", "loss", "push")]
    graded = [r for r in settled if r["result"] != "push"]
    wins = sum(1 for r in settled if r["result"] == "win")
    losses = sum(1 for r in settled if r["result"] == "loss")
    pushes = sum(1 for r in settled if r["result"] == "push")
    risked = sum(r["stake"] for r in graded)
    units = sum(r["profit"] or 0 for r in settled)
    dates = sorted(
        date.fromisoformat(str(r["placed_at"])[:10])
        for r in settled if r.get("placed_at")
    )
    return {
        "bets": len(rows),
        "settled": len(settled),
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "pending": len(rows) - len(settled),
        "win_rate": (wins / len(graded) * 100) if graded else 0.0,
        "risked": risked,
        "units": units,
        "roi": (units / risked * 100) if risked else 0.0,
        "first": dates[0].isoformat() if dates else None,
        "last": dates[-1].isoformat() if dates else None,
        "days": ((dates[-1] - dates[0]).days + 1) if dates else 0,
    }


def evaluate(s, duplicates=0):
    """Automatic checks. Returns a list of (passed, text)."""
    return [
        (s["settled"] >= config.MIN_BETS, f"Sample size: {s['settled']} settled bets (min {config.MIN_BETS})"),
        (s["days"] >= config.MIN_DAYS, f"Track record: {s['days']} days (min {config.MIN_DAYS})"),
        (s["roi"] >= config.MIN_ROI, f"ROI: {s['roi']:+.1f}% (min {config.MIN_ROI:+.1f}%)"),
        (s["units"] >= config.MIN_UNITS, f"Profit: {s['units']:+.2f}u (min {config.MIN_UNITS:+.2f}u)"),
        (duplicates == 0, f"Duplicate bets found in other members' records: {duplicates}"),
    ]
