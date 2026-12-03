import asyncio

from bot import config, db


def test_existing_bet_grade_is_updated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "test.sqlite3"))

    async def scenario():
        await db.init()
        original = {
            "hash": "same-bet",
            "placed_at": "2026-01-01",
            "sport": "NFL",
            "description": "Team A -2",
            "odds": -110.0,
            "stake": 1.0,
            "result": "pending",
            "profit": 0.0,
        }
        await db.add_bets(123, 1, [original])
        updated = {**original, "result": "win", "profit": 0.9091}
        await db.add_bets(123, 1, [updated])
        stored = await db.bets_for(123)
        assert len(stored) == 1
        assert stored[0]["result"] == "win"
        assert stored[0]["profit"] == 0.9091

    asyncio.run(scenario())
