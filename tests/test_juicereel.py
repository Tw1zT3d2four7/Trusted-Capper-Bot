import pytest

from bot.juicereel import JuiceReelError, normalize_settled_bets


def bet(bet_id, date, risk, profit, result="Won", currency="USD"):
    return {
        "id": bet_id,
        "datePlaced": date,
        "amountRisked": risk,
        "netResult": profit,
        "result": result,
        "currencyCode": currency,
        "oddsAmerican": -110,
        "Subbets": [{"description": "Test selection", "League": {"name": "NFL"}}],
    }


def test_normalize_juice_reel_bets_to_average_stake_units():
    rows = normalize_settled_bets([
        bet(1, "2025-01-01T12:00:00Z", 100, 90.91, "Won"),
        bet(2, "2025-01-02T12:00:00Z", 200, -200, "Lost"),
    ])
    assert len(rows) == 2
    assert rows[0]["stake"] == pytest.approx(2 / 3)
    assert rows[1]["stake"] == pytest.approx(4 / 3)
    assert sum(r["profit"] for r in rows) == pytest.approx(-0.727266)
    assert rows[0]["result"] == "win"
    assert rows[1]["result"] == "loss"


def test_normalize_accepts_void_as_push_even_when_cancelled_stake_is_zero():
    rows = normalize_settled_bets([
        bet(1, "2025-01-01T12:00:00Z", 0, 0, "Cancelled"),
        bet(2, "2025-01-02T12:00:00Z", 100, 10, "Won"),
    ])
    assert rows[0]["result"] == "push"
    assert rows[0]["stake"] == 0


def test_normalize_rejects_mixed_currencies():
    with pytest.raises(JuiceReelError, match="mixed currencies"):
        normalize_settled_bets([
            bet(1, "2025-01-01T12:00:00Z", 100, 10, currency="USD"),
            bet(2, "2025-01-02T12:00:00Z", 100, 10, currency="CAD"),
        ])


def test_normalize_rejects_duplicate_bet_ids():
    with pytest.raises(JuiceReelError, match="duplicate bet ID"):
        normalize_settled_bets([
            bet(1, "2025-01-01T12:00:00Z", 100, 10),
            bet(1, "2025-01-02T12:00:00Z", 100, 10),
        ])


def test_normalize_rejects_missing_result():
    with pytest.raises(JuiceReelError, match="unsupported settled result"):
        normalize_settled_bets([
            bet(1, "2025-01-01T12:00:00Z", 100, 10, "unknown"),
        ])
