"""Fail-closed single-worker production configuration and authentication."""
from dataclasses import dataclass
from collections import deque
import hashlib
import hmac
import os
import secrets
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

COOKIE = "__Host-admin"

@dataclass(frozen=True)
class Settings:
    username: str
    password: str
    secret: bytes
    origin: str
    hosts: frozenset[str]
    port: int
    session_ttl: int = 3600

    @classmethod
    def load(cls):
        def required(name):
            value = os.getenv(name, "")
            if not value.strip():
                raise RuntimeError(f"Invalid production setting: {name}")
            return value
        if required("APP_ENV") != "production":
            raise RuntimeError("Production entrypoint requires APP_ENV=production")
        required("DATABASE_URL")
        owner = required("API_ALLOWED_USER_ID")
        if not owner.isascii() or not owner.isdecimal() or not 0 < int(owner) < 2**63:
            raise RuntimeError("Invalid production setting: API_ALLOWED_USER_ID")
        username, password, secret = (required(n) for n in (
            "ADMIN_USERNAME", "ADMIN_PASSWORD", "ADMIN_SESSION_SECRET"))
        if len(username) > 128 or len(password) < 16 or len(password) > 1024 or len(secret) < 43:
            raise RuntimeError("Invalid production administrator configuration")
        origin = required("APP_PUBLIC_ORIGIN")
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path or parsed.query or parsed.fragment):
            raise RuntimeError("APP_PUBLIC_ORIGIN must be a canonical HTTPS origin")
        hosts = frozenset(required("APP_ALLOWED_HOSTS").split(","))
        if parsed.netloc not in hosts or any(
            not h or h != h.lower() or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-:" for c in h)
            for h in hosts):
            raise RuntimeError("Invalid production allowed hosts")
        raw_port = required("PORT")
        if not raw_port.isascii() or not raw_port.isdecimal() or not 0 < int(raw_port) < 65536:
            raise RuntimeError("Invalid production setting: PORT")
        # No opt-in to paid requests until a restart-safe budget is approved.
        if os.getenv("AI_ENABLED", "false") != "false":
            raise RuntimeError("Production AI requires a separately approved spending guard")
        from app.gemini_client import GeminiSettings
        GeminiSettings.from_environment()
        raw_ttl = os.getenv("ADMIN_SESSION_TTL_SECONDS", "3600")
        if not raw_ttl.isascii() or not raw_ttl.isdecimal() or not 60 <= int(raw_ttl) <= 86400:
            raise RuntimeError("Invalid production setting: ADMIN_SESSION_TTL_SECONDS")
        return cls(username, password, secret.encode(), origin, hosts, int(raw_port), int(raw_ttl))


class Sessions:
    """Opaque signed IDs; server-side expiry/revocation. Restart revokes all IDs."""
    def __init__(self, settings, clock=time.monotonic):
        self.settings, self.clock = settings, clock
        self.entries = {}
        self.attempts = deque()

    def prune(self):
        now = self.clock()
        self.entries = {k: v for k, v in self.entries.items() if v[0] > now}

    def sign(self, value):
        return hmac.new(self.settings.secret, value.encode(), hashlib.sha256).hexdigest()

    def lookup(self, token):
        self.prune()
        if not token or len(token) > 256:
            return None
        identity, sep, signature = token.partition(".")
        if not sep or not hmac.compare_digest(self.sign(identity).encode(), signature.encode("utf-8")):
            return None
        return self.entries.get(identity)

    def create(self):
        self.prune()
        if len(self.entries) >= 64:
            raise HTTPException(429, "Session limit reached")
        identity, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.entries[identity] = (self.clock() + self.settings.session_ttl, csrf)
        return identity + "." + self.sign(identity), csrf

    def revoke(self, token):
        if token:
            self.entries.pop(token.partition(".")[0], None)

    def admission(self):
        now = self.clock()
        while self.attempts and self.attempts[0] <= now - 300:
            self.attempts.popleft()
        if len(self.attempts) >= 10:
            raise HTTPException(429, "Too many login attempts", headers={"Retry-After": "300"})
        self.attempts.append(now)


async def require_session(request: Request):
    value = request.app.state.sessions.lookup(request.cookies.get(COOKIE))
    if value is None:
        raise HTTPException(401, "Authentication required")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        supplied = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(value[1].encode(), supplied.encode("utf-8")):
            raise HTTPException(403, "Invalid request")
    return value
