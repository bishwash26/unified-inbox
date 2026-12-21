"""Sign-in. Supabase Auth handles the login (magic link email) in the browser; the server verifies
Supabase's access token once, checks the person is a member of an org, and issues its own signed,
http-only session cookie. AUTH_MODE=dev replaces Supabase with an email-only form for local work
and is refused when APP_ENV=production.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Membership, Org

COOKIE = "inbox_session"
SESSION_TTL = 12 * 3600


@dataclass
class User:
    email: str
    org_id: int
    role: str
    csrf: str


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(data: str) -> str:
    return _b64(hmac.new(get_settings().session_secret.encode(), data.encode(), hashlib.sha256).digest())


def make_session_cookie(email: str, org_id: int, role: str, ttl: int = SESSION_TTL) -> str:
    payload = _b64(json.dumps({"e": email, "o": org_id, "r": role, "x": int(time.time()) + ttl,
                               "c": secrets.token_urlsafe(16)}).encode())
    return f"{payload}.{_sign(payload)}"


def read_session_cookie(value: str | None) -> User | None:
    if not value or "." not in value:
        return None
    payload, sig = value.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(payload)):
        return None
    try:
        d = json.loads(_unb64(payload))
    except (ValueError, json.JSONDecodeError):
        return None
    if d.get("x", 0) < time.time():
        return None
    return User(email=d["e"], org_id=d["o"], role=d["r"], csrf=d["c"])


@lru_cache(maxsize=4)
def _jwks_client(url: str):
    return jwt.PyJWKClient(f"{url}/auth/v1/.well-known/jwks.json", cache_keys=True)


def verify_supabase_token(token: str) -> tuple[str, str]:
    """Return (user id, email) from a Supabase access token, or raise HTTPException(401)."""
    s = get_settings()
    try:
        if s.supabase_jwt_secret:
            claims = jwt.decode(token, s.supabase_jwt_secret, algorithms=["HS256"], audience="authenticated")
        else:
            if not s.supabase_url:
                raise HTTPException(500, "SUPABASE_URL is not set")
            key = _jwks_client(s.supabase_url).get_signing_key_from_jwt(token)
            claims = jwt.decode(token, key.key, algorithms=["ES256", "RS256"], audience="authenticated",
                                issuer=f"{s.supabase_url}/auth/v1")
    except jwt.PyJWTError as e:
        raise HTTPException(401, "Invalid sign-in token") from e
    email = (claims.get("email") or "").strip().lower()
    if not email or not claims.get("sub"):
        raise HTTPException(401, "Sign-in token has no email")
    return claims["sub"], email


def membership_for(db: Session, email: str, sub: str | None = None) -> Membership | None:
    """Find the user's membership. The very first person to sign in creates the org and becomes its owner."""
    email = email.strip().lower()
    m = db.scalar(select(Membership).where(func.lower(Membership.email) == email).order_by(Membership.id).limit(1))
    if m is None and db.scalar(select(func.count(Org.id))) == 0:
        org = Org(name="My business")
        db.add(org)
        db.flush()
        m = Membership(org_id=org.id, email=email, role="owner")
        db.add(m)
    if m is not None and sub and not m.user_sub:
        m.user_sub = sub
    db.commit()
    return m


DESKTOP_EMAIL = "you@this-computer"
DESKTOP_SESSION_TTL = 30 * 24 * 3600  # the cookie only lives as long as this run's random session secret


def desktop_membership(db: Session) -> Membership:
    """The desktop app has one local user, the owner. No sign-in: whoever runs the app owns its data."""
    m = membership_for(db, DESKTOP_EMAIL)
    if m is None:  # a database copied from a server: act as its first owner
        m = db.scalar(select(Membership).where(Membership.role == "owner").order_by(Membership.id).limit(1))
    if m is None:
        raise HTTPException(500, "This database has no owner")
    return m


def current_user(request: Request) -> User:
    user = read_session_cookie(request.cookies.get(COOKIE))
    if user is None:
        if request.url.path.startswith("/api/"):
            raise HTTPException(401, "Not signed in")
        raise HTTPException(303, headers={"Location": "/login"})
    return user


def check_csrf(user: User, token: str | None) -> None:
    if not token or not hmac.compare_digest(token, user.csrf):
        raise HTTPException(403, "Form expired, reload the page and try again")
