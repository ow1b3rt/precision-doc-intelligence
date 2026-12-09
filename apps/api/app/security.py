import hashlib
import os
import secrets
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, HTTPException, Request
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select

from .db import LoginSession, Session, User, now

COOKIE = "ndi_session"
CSRF_COOKIE = "ndi_csrf"
ORIGIN = os.getenv("APP_ORIGIN", "http://localhost:3000").rstrip("/")
SECURE = ORIGIN.startswith("https://")
redis = Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"), socket_timeout=3)
passwords = PasswordHasher()
dummy_hash = passwords.hash(secrets.token_urlsafe())


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def database():
    with Session() as db:
        yield db


def same_origin(request):
    if request.headers.get("origin") != ORIGIN:
        raise HTTPException(403, "Invalid request origin")


def find_session(db, token):
    if not token:
        return None
    return db.execute(
        select(LoginSession, User).join(User, LoginSession.user_id == User.id).where(
            LoginSession.token_hash == digest(token),
            LoginSession.revoked_at.is_(None),
            LoginSession.expires_at > now(),
            User.is_active.is_(True),
        )
    ).first()


def authenticated(request: Request, db=Depends(database)):
    result = find_session(db, request.cookies.get(COOKIE))
    if result is None:
        raise HTTPException(401, "Sign in required")
    session, user = result
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        same_origin(request)
        token = request.headers.get("x-csrf-token", "")
        if not secrets.compare_digest(session.csrf_hash, digest(token)):
            raise HTTPException(403, "Invalid CSRF token")
    return user


def authenticate(db, username, password, address):
    try:
        for scope in (f"name:{username}", f"address:{address}"):
            key = f"ndi:login:{digest(scope)}"
            with redis.pipeline(transaction=True) as pipe:
                count, _ = pipe.incr(key).expire(key, 300, nx=True).execute()
            if count > 12:
                raise HTTPException(429, "Too many login attempts")
    except RedisError:
        raise HTTPException(503, "Login temporarily unavailable") from None
    user = db.scalar(select(User).where(User.username == username).with_for_update())
    try:
        valid = passwords.verify(user.password_hash if user else dummy_hash, password)
    except VerificationError:
        valid = False
    if not valid or user is None or not user.is_active:
        raise HTTPException(401, "Invalid username or password")
    if passwords.check_needs_rehash(user.password_hash):
        user.password_hash = passwords.hash(password)
    user.last_login_at = now()
    return user


def issue_session(db, user, response):
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    duration = timedelta(hours=int(os.getenv("SESSION_HOURS", "12")))
    db.add(LoginSession(user_id=user.id, token_hash=digest(token), csrf_hash=digest(csrf),
                        expires_at=now() + duration))
    db.commit()
    for name, value, http_only in ((COOKIE, token, True), (CSRF_COOKIE, csrf, False)):
        response.set_cookie(name, value, max_age=int(duration.total_seconds()),
                            secure=SECURE, httponly=http_only, samesite="lax")
