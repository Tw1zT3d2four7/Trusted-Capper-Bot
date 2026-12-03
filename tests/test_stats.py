import pytest

from bot import stats


def test_parse_csv_and_calculate_american_odds():
    rows, skipped = stats.parse_csv(
        "date,sport,bet,odds,stake,result\n"
        "2026-01-01,NFL,Team A -2,-110,1,win\n"
        "2026-01-02,NBA,Team B ML,+150,2,loss\n"
    )
    assert skipped == 0
    assert len(rows) == 2
    assert rows[0]["profit"] == pytest.approx(100 / 110)
    assert rows[1]["profit"] == -2


def test_profit_column_overrides_calculated_profit():
    rows, skipped = stats.parse_csv(
        "date,odds,stake,result,profit\n"
        "2026-01-01,-110,1,win,1.25\n"
    )
    assert skipped == 0
    assert rows[0]["profit"] == 1.25


def test_bad_dates_are_skipped():
    rows, skipped = stats.parse_csv(
        "date,result\nnot-a-date,win\n2026-02-01,loss\n"
    )
    assert len(rows) == 1
    assert skipped == 1


def test_duplicate_rows_have_same_hash():
    source = "date,sport,bet,odds,stake,result\n2026-01-01,NFL,Team A,-110,1,win\n"
    first, _ = stats.parse_csv(source)
    second, _ = stats.parse_csv(source)
    assert first[0]["hash"] == second[0]["hash"]


def test_summary_and_profitability_thresholds(monkeypatch):
    monkeypatch.setattr(stats.config, "MIN_BETS", 2)
    monkeypatch.setattr(stats.config, "MIN_DAYS", 2)
    monkeypatch.setattr(stats.config, "MIN_ROI", 3.0)
    monkeypatch.setattr(stats.config, "MIN_UNITS", 1.0)
    rows, _ = stats.parse_csv(
        "date,stake,result,profit\n"
        "2026-01-01,10,win,2\n"
        "2026-01-02,10,win,2\n"
    )
    summary = stats.summarize(rows)
    assert summary["settled"] == 2
    assert summary["roi"] == pytest.approx(20.0)
    assert all(ok for ok, _ in stats.evaluate(summary))


def test_pending_bets_do_not_extend_qualifying_history():
    rows, _ = stats.parse_csv(
        "date,stake,result,profit\\n"
        "2025-01-01,1,win,1\\n"
        "2026-01-01,1,pending,0\\n"
    )
    summary = stats.summarize(rows)
    assert summary["first"] == "2025-01-01"
    assert summary["last"] == "2025-01-01"
    assert summary["days"] == 1
