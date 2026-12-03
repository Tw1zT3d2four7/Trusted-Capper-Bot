"""Juice Reel API client and normalized betting-history adapter.

The API is read-only. OAuth credentials and tokens are supplied by the
server-side OAuth flow; never expose the client secret to Discord users.
"""
from __future__ import annotations

import hashlib
import math
from datetime import datetime
from statistics import fmean
from typing import Any

import aiohttp

API_BASE = "https://external-api.juicereel.com"
MAX_BETS = 20_000
MAX_PAGES = 500


class JuiceReelError(RuntimeError):
    """Raised when Juice Reel data cannot be safely used for qualification."""


class JuiceReelClient:
    def __init__(self, client_id: str, access_token: str, session=None):
        self.client_id = client_id
        self.access_token = access_token
        self._session = session

    async def _request(self, path: str, params=None):
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "X-OAuth-Client-Id": self.client_id,
            "Accept": "application/json",
        }
        if self._session is not None:
            async with self._session.get(f"{API_BASE}{path}", headers=headers, params=params) as response:
                if response.status >= 400:
                    raise JuiceReelError(f"Juice Reel API returned HTTP {response.status}.")
                return await response.json()

        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{API_BASE}{path}", headers=headers, params=params) as response:
                if response.status >= 400:
                    raise JuiceReelError(f"Juice Reel API returned HTTP {response.status}.")
                return await response.json()

    async def get_me(self) -> dict[str, Any]:
        data = await self._request("/oauth2/me")
        if not isinstance(data.get("id"), int):
            raise JuiceReelError("Juice Reel did not return a valid account ID.")
        return data

    async def settled_bets(self) -> list[dict[str, Any]]:
        """Fetch the complete settled-bet history using the opaque API cursor."""
        cursor = None
        seen_cursors = set()
        result = []
        for _ in range(MAX_PAGES):
            params = {"cursor": cursor} if cursor else None
            page = await self._request("/oauth2/bets/settled", params=params)
            bets = page.get("bets")
            if not isinstance(bets, list):
                raise JuiceReelError("Juice Reel returned an invalid settled-bets response.")
            result.extend(bets)
            if len(result) > MAX_BETS:
                raise JuiceReelError(f"Your Juice Reel history exceeds the {MAX_BETS:,}-bet import limit.")
            next_cursor = page.get("nextCursor")
            if not next_cursor:
                if page.get("hasMore"):
                    raise JuiceReelError("Juice Reel pagination response was inconsistent.")
                return result
            if next_cursor in seen_cursors:
                raise JuiceReelError("Juice Reel repeated a pagination cursor; import stopped safely.")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        raise JuiceReelError("Juice Reel history exceeded the safe pagination limit.")


def _placed_date(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise JuiceReelError("A settled bet is missing its placement date.")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError as exc:
        raise JuiceReelError("Juice Reel returned an invalid bet placement date.") from exc


def normalize_settled_bets(bets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map Juice Reel settled bets to the bot's internal record.

    A unit is defined as the mean amount risked per graded bet in this
    imported history. This makes the +15u threshold meaningful even when a
    user's Juice Reel account is denominated in dollars or another currency.
    """
    if not bets:
        return []

    currencies = {str(b.get("currencyCode") or "").upper() for b in bets}
    if "" in currencies or len(currencies) != 1:
        raise JuiceReelError("Your Juice Reel history contains missing or mixed currencies.")

    raw_rows = []
    seen_ids = set()
    for bet in bets:
        bet_id = bet.get("id")
        if bet_id is None or str(bet_id) in seen_ids:
            raise JuiceReelError("Juice Reel returned a missing or duplicate bet ID.")
        seen_ids.add(str(bet_id))

        result_value = str(bet.get("result") or "").strip().lower()
        if result_value in {"won", "win", "winner"}:
            result = "win"
        elif result_value in {"lost", "loss", "loser"}:
            result = "loss"
        elif result_value in {"push", "void", "voided", "cancelled", "canceled", "refunded"}:
            result = "push"
        else:
            raise JuiceReelError(f"Juice Reel returned an unsupported settled result: {result_value or 'blank'}.")

        try:
            risked = float(bet.get("amountRisked"))
            profit = float(bet.get("netResult"))
        except (TypeError, ValueError) as exc:
            raise JuiceReelError("A settled bet is missing valid risk or net-result data.") from exc
        if not math.isfinite(risked) or not math.isfinite(profit):
            raise JuiceReelError("A settled bet has non-finite risk or net-result data.")
        if risked < 0 or (result != "push" and risked <= 0):
            raise JuiceReelError("A graded settled bet has a non-positive amount risked.")

        subbets = bet.get("Subbets") or []
        first_subbet = subbets[0] if subbets and isinstance(subbets[0], dict) else {}
        event = first_subbet.get("description") or first_subbet.get("position") or "Bet"
        league = ((first_subbet.get("League") or {}).get("name")
                  or (first_subbet.get("Sport") or {}).get("name") or "")
        placed = _placed_date(bet.get("datePlaced"))
        raw_rows.append({
            "hash": hashlib.sha256(f"juicereel:{bet_id}".encode()).hexdigest(),
            "placed_at": placed,
            "sport": str(league)[:40],
            "description": str(event)[:200],
            "odds": bet.get("oddsAmerican"),
            "risked": risked,
            "profit": profit,
            "result": result,
        })

    graded_risks = [r["risked"] for r in raw_rows if r["result"] != "push"]
    if not graded_risks:
        raise JuiceReelError("The connected Juice Reel account has no graded bets.")
    unit_size = fmean(graded_risks)
    if unit_size <= 0:
        raise JuiceReelError("Could not calculate a valid unit size from the betting history.")

    return [{
        "hash": r["hash"],
        "placed_at": r["placed_at"],
        "sport": r["sport"],
        "description": r["description"],
        "odds": r["odds"],
        "stake": round(r["risked"] / unit_size, 6) if r["risked"] > 0 else 0.0,
        "result": r["result"],
        "profit": round(r["profit"] / unit_size, 6),
    } for r in raw_rows]
