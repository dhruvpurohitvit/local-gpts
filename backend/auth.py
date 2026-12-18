import hashlib
import os
import secrets
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import threading
import time

import bcrypt
from fastapi import Cookie, HTTPException, status

from backend.db import db

SESSION_COOKIE = "sovereign_session"
SESSION_DAYS = int(os.getenv("AUTH_SESSION_DAYS", "7"))

# Accounts live only in the database. There are no built-in or default
# credentials: the first person to open a fresh install creates the owner
# account, and after that new accounts need SOVEREIGN_ALLOW_SIGNUP=true.
ALLOW_SIGNUP = os.getenv("SOVEREIGN_ALLOW_SIGNUP", "false").lower() == "true"

# Simple in-memory brute-force guard. The server is reachable from other
# devices on the network (phone remote), so a password must not be guessable
# at full speed.
MAX_FAILED_LOGINS = int(os.getenv("AUTH_MAX_FAILED_LOGINS", "5"))
LOCKOUT_SECONDS = int(os.getenv("AUTH_LOCKOUT_SECONDS", "300"))
_failed_logins: dict[str, list[float]] = {}
_failed_lock = threading.Lock()

# A real bcrypt hash, so a login for an unknown user takes as long as one for
# a known user and does not reveal which usernames exist.
_DUMMY_HASH = bcrypt.hashpw(b"timing-equaliser", bcrypt.gensalt())


def _recent_failures(key: str) -> list[float]:
    cutoff = time.monotonic() - LOCKOUT_SECONDS
    attempts = [t for t in _failed_logins.get(key, []) if t > cutoff]
    _failed_logins[key] = attempts
    return attempts


def check_login_allowed(key: str) -> None:
    with _failed_lock:
        if len(_recent_failures(key)) >= MAX_FAILED_LOGINS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed sign-in attempts. Try again in a few minutes.",
            )


def record_login_result(key: str, success: bool) -> None:
    with _failed_lock:
        if success:
            _failed_logins.pop(key, None)
        else:
            _recent_failures(key).append(time.monotonic())


def needs_setup() -> bool:
    """True on a fresh install, before the owner account exists."""
    return db.count_users() == 0


def signup_open() -> bool:
    return needs_setup() or ALLOW_SIGNUP


def authenticate(username: str, password: str):
    stored_user = db.get_user(username)
    stored_hash = ((stored_user or {}).get("password_hash") or "").encode("utf-8")
    if not stored_hash:
        bcrypt.checkpw(password.encode("utf-8"), _DUMMY_HASH)
        return None
    if not bcrypt.checkpw(password.encode("utf-8"), stored_hash):
        return None
    user = {
        "username": username,
        "name": stored_user.get("name") or username,
        "email": stored_user.get("email") or "",
    }
    retention_days = (db.get_user(username) or {}).get("session_retention_days") or 30
    expired_sessions = db.cleanup_expired_sessions(username, retention_days)
    workspace_root = Path(__file__).resolve().parent.parent / "workspace"
    for session_id in expired_sessions:
        shutil.rmtree(workspace_root / f"session_{session_id}", ignore_errors=True)
    return user


def token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_session(username: str, device_name: str | None = None):
    raw_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
    db.create_auth_session(token_hash(raw_token), username, expires_at.isoformat(), device_name)
    return raw_token


def describe_device(user_agent: str | None) -> str:
    """A friendly label such as 'Android phone (Chrome)' for the devices list."""
    agent = (user_agent or "").lower()
    if "iphone" in agent:
        kind = "iPhone"
    elif "ipad" in agent:
        kind = "iPad"
    elif "android" in agent:
        kind = "Android phone" if "mobile" in agent else "Android tablet"
    elif "windows" in agent:
        kind = "Windows PC"
    elif "mac os" in agent or "macintosh" in agent:
        kind = "Mac"
    elif "linux" in agent:
        kind = "Linux PC"
    else:
        kind = "Device"
    for name, marker in (("Edge", "edg/"), ("Chrome", "chrome/"), ("Firefox", "firefox/"), ("Safari", "safari/")):
        if marker in agent:
            return f"{kind} ({name})"
    return kind


def delete_session(raw_token: str | None):
    if raw_token:
        db.delete_auth_session(token_hash(raw_token))


def current_user(sovereign_session: str | None = Cookie(default=None)):
    if not sovereign_session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    session = db.get_auth_session(token_hash(sovereign_session))
    if not session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")
    stored_user = db.get_user(session["username"])
    if not stored_user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User is unavailable")
    return {
        "username": session["username"],
        "name": stored_user.get("name") or session["username"],
        "email": stored_user.get("email") or "",
    }


def user_settings(username: str):
    user = db.get_user(username)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return {
        "username": user["username"],
        "name": user["name"],
        "email": user["email"],
        "theme": user.get("theme") or "dark",
        "default_model": user.get("default_model") or "auto",
        "default_temperature": user.get("default_temperature") if user.get("default_temperature") is not None else 0.0,
        "default_num_ctx": user.get("default_num_ctx") or 8192,
        "default_system_prompt": user.get("default_system_prompt") or "",
        "default_landing_page": user.get("default_landing_page") or "chat",
        "session_retention_days": user.get("session_retention_days") or 30,
    }


def verify_password(username: str, password: str):
    user = db.get_user(username)
    stored_hash = (user or {}).get("password_hash")
    return bool(stored_hash and bcrypt.checkpw(password.encode("utf-8"), stored_hash.encode("utf-8")))


def hash_password(password: str):
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def validate_new_account(username: str, name: str, email: str, password: str, email_required: bool = True):
    """Check a new account's details. Returns the cleaned (username, name, email)."""
    username = username.strip().lower()
    name = name.strip()
    email = (email or "").strip().lower()
    if not 3 <= len(username) <= 32 or not username.replace("_", "").isalnum() or not username.isascii():
        raise ValueError("Username must be 3-32 characters: letters, numbers, or underscores")
    if not name:
        raise ValueError("Display name is required")
    if (email or email_required) and ("@" not in email or "." not in email.rsplit("@", 1)[-1]):
        raise ValueError("Enter a valid email address")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    if db.user_exists(username):
        raise ValueError("Username is already taken")
    return username, name, email


def register_user(username: str, name: str, email: str, password: str):
    username, name, email = validate_new_account(username, name, email, password)
    if not signup_open():
        raise PermissionError("Sign-up is closed. Ask the host for an invite code.")
    db.create_user(username, name, email, hash_password(password))
    return {"username": username, "name": name, "email": email}
