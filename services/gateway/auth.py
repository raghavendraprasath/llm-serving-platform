"""Identity: who is calling? (Week 10 Cognito, the MailGate pattern)

The class core trusts `user_id` in the request body, so anyone can claim to be
anyone and spend someone else's token budget or read their conversations.
Week 10 fixed the same problem for the mail API with a Cognito user pool, a
resource server with scopes, and machine clients that get access tokens with
the OAuth client-credentials flow. The gateway checks those tokens itself
(FastAPI, not API Gateway, sits in front of the model).

AUTH_MODE (SPEC):
  off       ignore tokens, trust user_id (the class core)
  optional  a valid token wins over user_id; no token falls back to user_id,
            prefixed "anon:" so an unverified caller can NEVER act as a
            verified identity (sending user_id "machine-1" gives
            "anon:machine-1", which owns nothing of machine-1's). The
            default, so the TAs' Artillery test (which sends no token) still
            works. A BAD token is always rejected with 401.
  required  no token, no service (401). What production would run.

What a token proves: it was signed by OUR user pool (signature checked with
the pool's public keys), it has not expired, it is an access token, and it
carries the scope llm/chat. The identity is the token's client_id (machine
clients) or sub (users).
"""
import asyncio
from dataclasses import dataclass
from typing import Optional


ANON_PREFIX = "anon:"


@dataclass
class Identity:
    user_id: str
    verified: bool
    scopes: tuple = ()


class AuthError(Exception):
    def __init__(self, status: int, error: str, detail: str):
        super().__init__(detail)
        self.status, self.error, self.detail = status, error, detail


class TokenVerifier:
    def __init__(self, issuer: str, required_scope: str, jwks_url: Optional[str] = None):
        import jwt  # PyJWT

        self.issuer = issuer.rstrip("/")
        self.required_scope = required_scope
        self.jwks = jwt.PyJWKClient(jwks_url or self.issuer + "/.well-known/jwks.json", cache_keys=True)

    def _verify_sync(self, token: str) -> Identity:
        import jwt

        try:
            key = self.jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token, key, algorithms=["RS256"], issuer=self.issuer,
                options={"verify_aud": False, "require": ["exp", "iss"]},
            )
        except jwt.ExpiredSignatureError:
            raise AuthError(401, "token_expired", "the access token has expired")
        except jwt.PyJWKClientError as exc:
            raise AuthError(401, "invalid_token", "signing key not found: {}".format(type(exc).__name__))
        except jwt.InvalidTokenError as exc:
            raise AuthError(401, "invalid_token", type(exc).__name__)
        if claims.get("token_use") != "access":
            raise AuthError(401, "invalid_token", "an access token is required")
        scopes = tuple(str(claims.get("scope", "")).split())
        if self.required_scope not in scopes:
            raise AuthError(403, "insufficient_scope", "the token needs scope " + self.required_scope)
        who = claims.get("client_id") or claims.get("sub")
        return Identity(user_id=str(who), verified=True, scopes=scopes)

    async def verify(self, token: str) -> Identity:
        # Fetching the key set is a network call: keep it off the event loop.
        return await asyncio.to_thread(self._verify_sync, token)


class Authenticator:
    def __init__(self, mode: str, verifier: Optional[TokenVerifier]):
        if mode not in ("off", "optional", "required"):
            raise ValueError("Unknown AUTH_MODE: " + mode)
        if mode != "off" and verifier is None:
            mode = "off"  # no user pool configured (local docker compose)
        self.mode, self.verifier = mode, verifier

    async def identify(self, authorization: Optional[str], body_user_id: str) -> Identity:
        if self.mode == "off":
            return Identity(body_user_id, verified=False)
        token = None
        if authorization:
            scheme, _, value = authorization.partition(" ")
            if scheme.lower() != "bearer" or not value:
                raise AuthError(401, "invalid_token", "use: Authorization: Bearer <access token>")
            token = value.strip()
        if token is None:
            if self.mode == "required":
                raise AuthError(401, "token_required", "send an access token with scope llm/chat")
            return Identity(ANON_PREFIX + body_user_id, verified=False)
        return await self.verifier.verify(token)
