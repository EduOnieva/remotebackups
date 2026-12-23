"""An OpenID Connect provider inside the test process, as far as a sign-in needs one.

It serves the discovery document, the keys and the token endpoint, and signs real ID tokens,
so the checks in the application run for real. The knobs make it misbehave one way at a time.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

from joserfc import jwt
from joserfc.jwk import RSAKey
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

ISSUER = "https://auth.example/application/o/remotebackups/"
CLIENT_ID = "remotebackups-test"
CLIENT_SECRET = "a-client-secret-for-the-tests"
PUBLIC_URL = "https://backups.example"

# Making an RSA key takes a moment: one for the provider, one that is not the provider's
KEY = RSAKey.generate_key(2048, parameters={"kid": "provider-key"})
OTHER_KEY = RSAKey.generate_key(2048, parameters={"kid": "provider-key"})


@dataclass
class FakeProvider:
    # Where it answers; the browser tests serve it on a local port instead
    issuer: str = ISSUER
    public_url: str = PUBLIC_URL
    username: str = "alex"
    groups: list[str] = field(default_factory=lambda: ["backup-admins", "family"])
    # What the next ID token gets wrong; None is a good token
    wrong: str | None = None
    algorithms: list[str] = field(default_factory=lambda: ["RS256"])
    down: bool = False
    # Codes handed out by `authorize`, with what the authorization request carried
    codes: dict[str, dict[str, str]] = field(default_factory=dict)
    token_requests: list[dict[str, str]] = field(default_factory=list)

    @property
    def origin(self) -> str:
        parts = urlsplit(self.issuer)
        return f"{parts.scheme}://{parts.netloc}"

    @property
    def app(self) -> Starlette:
        base = urlsplit(self.issuer).path
        return Starlette(
            routes=[
                Route(base + ".well-known/openid-configuration", self._discovery),
                Route(base + "jwks/", self._jwks),
                Route("/application/o/authorize/", self._authorize),
                Route("/application/o/token/", self._token, methods=["POST"]),
            ]
        )

    async def _authorize(self, request: Request) -> RedirectResponse:
        """For a real browser: a provider where the person is already signed in."""
        return RedirectResponse(self.public_url + self.authorize(str(request.url)))

    def authorize(self, location: str, *, state: str | None = None) -> str:
        """What the provider does with the browser: the path of the way back, with a code."""
        query = {key: values[0] for key, values in parse_qs(urlsplit(location).query).items()}
        assert location.startswith(f"{self.origin}/application/o/authorize/"), location
        code = secrets.token_urlsafe(16)
        self.codes[code] = query
        callback = urlsplit(query["redirect_uri"])
        assert f"{callback.scheme}://{callback.netloc}" == self.public_url
        return f"{callback.path}?code={code}&state={state or query['state']}"

    async def _discovery(self, request: Request) -> JSONResponse:
        if self.down:
            return JSONResponse({"detail": "bad gateway"}, status_code=502)
        return JSONResponse(
            {
                "issuer": self.issuer,
                "authorization_endpoint": f"{self.origin}/application/o/authorize/",
                "token_endpoint": f"{self.origin}/application/o/token/",
                "jwks_uri": self.issuer + "jwks/",
                "id_token_signing_alg_values_supported": self.algorithms,
                "code_challenge_methods_supported": ["plain", "S256"],
                "token_endpoint_auth_methods_supported": [
                    "client_secret_post",
                    "client_secret_basic",
                ],
            }
        )

    async def _jwks(self, request: Request) -> JSONResponse:
        return JSONResponse({"keys": [KEY.as_dict(private=False)]})

    async def _token(self, request: Request) -> JSONResponse:
        # By hand: Starlette's own form parser needs a package this project does not have
        body = (await request.body()).decode()
        form = {key: values[0] for key, values in parse_qs(body).items()}
        self.token_requests.append(form)
        # The client proves itself with its secret, as a Basic header or in the form
        basic = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        by_header = request.headers.get("authorization") == f"Basic {basic}"
        by_form = (form.get("client_id"), form.get("client_secret")) == (CLIENT_ID, CLIENT_SECRET)
        if not (by_header or by_form):
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        asked = self.codes.pop(form.get("code", ""), None)
        if asked is None:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        # PKCE, the provider's half: the verifier must hash to the challenge of the first step
        digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        if asked.get("code_challenge_method") != "S256" or asked["code_challenge"] != challenge:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        answer: dict[str, Any] = {"access_token": "an-access-token", "token_type": "Bearer"}
        if self.wrong != "no id token":
            answer["id_token"] = self._id_token(asked["nonce"])
        return JSONResponse(answer)

    def _id_token(self, nonce: str) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "sub": "0f6e3c1d9a",
            "iat": now,
            "exp": now + 300,
            "nonce": nonce,
            "preferred_username": self.username,
            "name": "Alex Example",
            "email": "alex@example.net",
            "groups": self.groups,
        }
        if self.wrong == "issuer":
            claims["iss"] = "https://evil.example/application/o/remotebackups/"
        elif self.wrong == "audience":
            claims["aud"] = "another-application"
        elif self.wrong == "nonce":
            claims["nonce"] = "not-the-nonce-that-was-sent"
        elif self.wrong == "expired":
            claims["iat"], claims["exp"] = now - 7200, now - 3600
        elif self.wrong == "signed with the client secret":
            return _hs256(claims, CLIENT_SECRET.encode())
        elif self.wrong == "signed with the public key":
            return _hs256(claims, KEY.as_pem(private=False))
        key = OTHER_KEY if self.wrong == "signature" else KEY
        return jwt.encode({"alg": "RS256", "kid": "provider-key"}, claims, key)


def _hs256(claims: dict[str, Any], secret: bytes) -> str:
    """By hand: a library that means well refuses to sign with somebody's public key."""

    def part(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    head = {"alg": "HS256", "kid": "provider-key"}
    signed = f"{part(json.dumps(head).encode())}.{part(json.dumps(claims).encode())}"
    return f"{signed}.{part(hmac.new(secret, signed.encode(), hashlib.sha256).digest())}"
