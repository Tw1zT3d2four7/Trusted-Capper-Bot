import aiosqlite

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS applications(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    source TEXT, link TEXT, notes TEXT, proof_url TEXT,
    message_id INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    reviewed_by INTEGER, reviewed_at TEXT, reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_app_msg ON applications(message_id);
CREATE TABLE IF NOT EXISTS bets(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    app_id INTEGER,
    hash TEXT NOT NULL,
    placed_at TEXT, sport TEXT, description TEXT,
    odds REAL, stake REAL, result TEXT, profit REAL,
    UNIQUE(user_id, hash)
);
CREATE INDEX IF NOT EXISTS idx_bets_hash ON bets(hash);
CREATE TABLE IF NOT EXISTS oauth_sessions(
    state_hash TEXT PRIMARY KEY,
    discord_user_id INTEGER NOT NULL,
    verifier TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_oauth_created ON oauth_sessions(created_at);
CREATE TABLE IF NOT EXISTS juicereel_accounts(
    discord_user_id INTEGER PRIMARY KEY,
    provider_user_id INTEGER NOT NULL UNIQUE,
    display_name TEXT,
    access_token_enc TEXT NOT NULL,
    refresh_token_enc TEXT NOT NULL,
    expires_at TEXT,
    scope TEXT,
    linked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


async def init():
    async with aiosqlite.connect(config.DB_PATH) as c:
        await c.executescript(SCHEMA)
        await c.commit()


async def _exec(sql, args=()):
    async with aiosqlite.connect(config.DB_PATH) as c:
        cur = await c.execute(sql, args)
        await c.commit()
        return cur.lastrowid


async def _fetch(sql, args=()):
    async with aiosqlite.connect(config.DB_PATH) as c:
        c.row_factory = aiosqlite.Row
        cur = await c.execute(sql, args)
        return [dict(r) for r in await cur.fetchall()]


async def create_application(user_id, source, link, notes, proof_url):
    return await _exec(
        "INSERT INTO applications(user_id, source, link, notes, proof_url) VALUES(?,?,?,?,?)",
        (user_id, source, link, notes, proof_url),
    )


async def set_message(app_id, message_id):
    await _exec("UPDATE applications SET message_id=? WHERE id=?", (message_id, app_id))


async def pending_for(user_id):
    rows = await _fetch("SELECT id FROM applications WHERE user_id=? AND status='pending'", (user_id,))
    return bool(rows)


async def app_by_message(message_id):
    rows = await _fetch("SELECT * FROM applications WHERE message_id=?", (message_id,))
    return rows[0] if rows else None


async def decide(app_id, status, reviewer_id, reason=None):
    await _exec(
        "UPDATE applications SET status=?, reviewed_by=?, reason=?, reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
        (status, reviewer_id, reason, app_id),
    )


async def revoke(user_id, reviewer_id, reason):
    await _exec(
        "UPDATE applications SET status='revoked', reviewed_by=?, reason=?, reviewed_at=CURRENT_TIMESTAMP "
        "WHERE user_id=? AND status='approved'",
        (reviewer_id, reason, user_id),
    )


async def approved_users():
    rows = await _fetch("SELECT DISTINCT user_id FROM applications WHERE status='approved'")
    return [r["user_id"] for r in rows]


async def add_bets(user_id, app_id, rows):
    async with aiosqlite.connect(config.DB_PATH) as c:
        before = (await (await c.execute("SELECT COUNT(*) FROM bets WHERE user_id=?", (user_id,))).fetchone())[0]
        await c.executemany(
            "INSERT INTO bets(user_id, app_id, hash, placed_at, sport, description, odds, stake, result, profit) "
            "VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id, hash) DO UPDATE SET "
            "app_id=COALESCE(excluded.app_id, bets.app_id), "
            "result=excluded.result, profit=excluded.profit, odds=excluded.odds, stake=excluded.stake",
            [(user_id, app_id, r["hash"], r["placed_at"], r["sport"], r["description"],
              r["odds"], r["stake"], r["result"], r["profit"]) for r in rows],
        )
        await c.commit()
        after = (await (await c.execute("SELECT COUNT(*) FROM bets WHERE user_id=?", (user_id,))).fetchone())[0]
        return after - before


async def bets_for(user_id):
    return await _fetch("SELECT * FROM bets WHERE user_id=?", (user_id,))


async def duplicates_elsewhere(user_id, hashes):
    hashes = list(set(hashes))
    found = 0
    async with aiosqlite.connect(config.DB_PATH) as c:
        for i in range(0, len(hashes), 500):
            chunk = hashes[i:i + 500]
            q = ",".join("?" * len(chunk))
            cur = await c.execute(
                f"SELECT COUNT(DISTINCT hash) FROM bets WHERE user_id != ? AND hash IN ({q})",
                (user_id, *chunk),
            )
            found += (await cur.fetchone())[0]
    return found


async def create_oauth_session(state_hash, discord_user_id, verifier):
    async with aiosqlite.connect(config.DB_PATH) as c:
        await c.execute("DELETE FROM oauth_sessions WHERE created_at < datetime('now', '-15 minutes')")
        await c.execute(
            "INSERT INTO oauth_sessions(state_hash, discord_user_id, verifier) VALUES(?,?,?)",
            (state_hash, discord_user_id, verifier),
        )
        await c.commit()


async def consume_oauth_session(state_hash):
    async with aiosqlite.connect(config.DB_PATH) as c:
        c.row_factory = aiosqlite.Row
        await c.execute("BEGIN IMMEDIATE")
        cur = await c.execute(
            "SELECT discord_user_id, verifier FROM oauth_sessions "
            "WHERE state_hash=? AND created_at >= datetime('now', '-15 minutes')",
            (state_hash,),
        )
        row = await cur.fetchone()
        if row:
            await c.execute("DELETE FROM oauth_sessions WHERE state_hash=?", (state_hash,))
        await c.commit()
        return dict(row) if row else None


async def save_juicereel_account(discord_user_id, provider_user_id, display_name,
                                  access_token_enc, refresh_token_enc, expires_at, scope):
    async with aiosqlite.connect(config.DB_PATH) as c:
        await c.execute(
            "INSERT INTO juicereel_accounts(discord_user_id, provider_user_id, display_name, "
            "access_token_enc, refresh_token_enc, expires_at, scope) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(discord_user_id) DO UPDATE SET "
            "provider_user_id=excluded.provider_user_id, display_name=excluded.display_name, "
            "access_token_enc=excluded.access_token_enc, refresh_token_enc=excluded.refresh_token_enc, "
            "expires_at=excluded.expires_at, scope=excluded.scope, linked_at=CURRENT_TIMESTAMP",
            (discord_user_id, provider_user_id, display_name, access_token_enc,
             refresh_token_enc, expires_at, scope),
        )
        await c.commit()


async def juicereel_account(discord_user_id):
    rows = await _fetch("SELECT * FROM juicereel_accounts WHERE discord_user_id=?", (discord_user_id,))
    return rows[0] if rows else None
