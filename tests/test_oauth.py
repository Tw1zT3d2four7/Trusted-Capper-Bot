import asyncio
import hashlib
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet

from bot import config, db, oauth


def test_encrypt_decrypt_token(monkeypatch):
    monkeypatch.setattr(config, "TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    secret = "sensitive-access-token"
    encrypted = oauth.encrypt_token(secret)
    assert encrypted != secret
    assert oauth.decrypt_token(encrypted) == secret


def test_invalid_encryption_key_fails_closed(monkeypatch):
    monkeypatch.setattr(config, "TOKEN_ENCRYPTION_KEY", "not-a-valid-fernet-key")
    with pytest.raises(oauth.OAuthError):
        oauth.encrypt_token("token")


def test_authorization_url_uses_pkce_and_one_time_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "oauth.sqlite3"))
    manager = oauth.JuiceReelOAuth("client-id", "client-secret", "https://capper.example/juicereel/callback")

    async def scenario():
        await db.init()
        url = await manager.authorization_url(12345)
        query = parse_qs(urlparse(url).query)
        assert query["response_type"] == ["code"]
        assert query["code_challenge_method"] == ["S256"]
        assert query["scope"] == ["bets.settled.read"]
        assert len(query["state"][0]) >= 32
        state_hash = hashlib.sha256(query["state"][0].encode()).hexdigest()
        session = await db.consume_oauth_session(state_hash)
        assert session["discord_user_id"] == 12345
        assert session["verifier"]
        assert await db.consume_oauth_session(state_hash) is None

    asyncio.run(scenario())


def test_provider_account_cannot_be_linked_to_two_discord_users(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "accounts.sqlite3"))

    async def scenario():
        await db.init()
        await db.save_juicereel_account(1, 999, "Capper", "enc-a", "enc-r", None, "bets.settled.read")
        with pytest.raises(Exception):
            await db.save_juicereel_account(2, 999, "Capper", "enc-b", "enc-s", None, "bets.settled.read")

    asyncio.run(scenario())
