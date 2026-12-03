"""Server-side Juice Reel OAuth 2.0 + PKCE helpers.

No token, client secret, verifier, or authorization code is returned to Discord.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
from urllib.parse import urlencode

import aiohttp
from cryptography.fernet import Fernet, InvalidToken

from . import config, db

AUTHORIZE_URL = "https://www.juicereel.com/oauth2/authorize"
TOKEN_URL = "https://external-api.juicereel.com/oauth2/token"
SCOPES = "bets.settled.read"


class OAuthError(RuntimeError):
    pass


def _fernet() -> Fernet:
    key = config.TOKEN_ENCRYPTION_KEY.encode("ascii")
    try:
        return Fernet(key)
    except (ValueError, TypeError) as exc:
        raise OAuthError("TOKEN_ENCRYPTION_KEY must be a valid Fernet key.") from exc


def encrypt_token(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_token(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError) as exc:
        raise OAuthError("Stored Juice Reel credentials could not be decrypted.") from exc


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class JuiceReelOAuth:
    def __init__(self, client_id: str, client_secret: str, redirect_uri: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri

    async def authorization_url(self, discord_user_id: int) -> str:
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        await db.create_oauth_session(
            hashlib.sha256(state.encode()).hexdigest(), discord_user_id, verifier
        )
        query = urlencode({
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "response_mode": "query",
            "scope": SCOPES,
            "state": state,
            "code_challenge": _challenge(verifier),
            "code_challenge_method": "S256",
        })
        return f"{AUTHORIZE_URL}?{query}"

    async def consume_callback(self, state: str, code: str) -> tuple[int, dict]:
        if not state or not code or len(state) > 256 or len(code) > 2048:
            raise OAuthError("The Juice Reel callback was incomplete.")
        session = await db.consume_oauth_session(hashlib.sha256(state.encode()).hexdigest())
        if not session:
            raise OAuthError("This authorization link expired or was already used. Run /apply again.")
        token_data = await self._token_request({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": session["verifier"],
        })
        for field in ("access_token", "refresh_token"):
            if not isinstance(token_data.get(field), str) or not token_data[field]:
                raise OAuthError("Juice Reel did not return the required token credentials.")
        return session["discord_user_id"], token_data

    async def _token_request(self, data: dict) -> dict:
        timeout = aiohttp.ClientTimeout(total=25)
        auth = aiohttp.BasicAuth(self.client_id, self.client_secret)
        headers = {"X-OAuth-Client-Id": self.client_id}
        try:
            async with aiohttp.ClientSession(timeout=timeout, auth=auth) as session:
                async with session.post(TOKEN_URL, data=data, headers=headers) as response:
                    if response.status >= 400:
                        # Never include response bodies: providers can echo sensitive data.
                        raise OAuthError(f"Juice Reel token exchange failed (HTTP {response.status}).")
                    payload = await response.json()
        except aiohttp.ClientError as exc:
            raise OAuthError("Could not reach Juice Reel to complete authorization.") from exc
        if not isinstance(payload, dict):
            raise OAuthError("Juice Reel returned an invalid token response.")
        return payload

    async def refresh(self, refresh_token: str) -> dict:
        # Juice Reel refresh tokens rotate and are single-use. Callers must persist
        # the replacement pair atomically before attempting another refresh.
        return await self._token_request({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        })

    async def revoke(self, token: str) -> None:
        timeout = aiohttp.ClientTimeout(total=25)
        auth = aiohttp.BasicAuth(self.client_id, self.client_secret)
        headers = {"X-OAuth-Client-Id": self.client_id}
        async with aiohttp.ClientSession(timeout=timeout, auth=auth) as session:
            async with session.post(
                "https://external-api.juicereel.com/oauth2/revoke",
                data={"token": token, "token_type_hint": "refresh_token"},
                headers=headers,
            ) as response:
                if response.status >= 400:
                    raise OAuthError(f"Juice Reel token revocation failed (HTTP {response.status}).")
