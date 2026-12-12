"""Accounts and sign-in. Every account gets its own database file, so chats,
memory, projects, schedules and the Google connection never mix between people."""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time

os.makedirs("data", exist_ok=True)
_users = sqlite3.connect("data/users.db", check_same_thread=False)
_users.execute("create table if not exists users(name text primary key, salt text, hash text)")
SESSION_SECONDS = 30 * 86400
RESERVED = {"default", "users"}


def _server_key() -> bytes:
    if os.environ.get("AGENT_SECRET"):
        return os.environ["AGENT_SECRET"].encode()
    path = "data/secret.key"
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip().encode()


KEY = _server_key()


def _hash(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()


def add_user(name: str, password: str) -> None:
    name = name.strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{3,20}", name) or name in RESERVED:
        raise ValueError("आईडी 3 से 20 अक्षर की हो: a-z, 0-9 और _ ही चलेंगे")
    if len(password) < 6:
        raise ValueError("पासवर्ड कम से कम 6 अक्षर का हो")
    if _users.execute("select 1 from users where name=?", (name,)).fetchone():
        raise ValueError("यह आईडी पहले से मौजूद है")
    salt = secrets.token_hex(16)
    _users.execute("insert into users values(?,?,?)", (name, salt, _hash(password, salt)))
    _users.commit()


def check(name: str, password: str) -> bool:
    row = _users.execute("select salt, hash from users where name=?", (name.strip().lower(),)).fetchone()
    salt, want = row or ("00" * 16, "")
    return hmac.compare_digest(_hash(password, salt), want) and row is not None


def make_token(user: str) -> str:
    body = f"{user}.{int(time.time()) + SESSION_SECONDS}"
    return body + "." + hmac.new(KEY, body.encode(), "sha256").hexdigest()


def read_token(token: str) -> str | None:
    try:
        user, expires, sig = token.rsplit(".", 2)
        good = hmac.new(KEY, f"{user}.{expires}".encode(), "sha256").hexdigest()
        return user if hmac.compare_digest(sig, good) and int(expires) > time.time() else None
    except ValueError:
        return None


def signup_allowed() -> bool:
    return os.environ.get("AGENT_SIGNUP") == "1"


def mode() -> str:
    """users: each person has an ID and password. token: one shared token. none: open."""
    if signup_allowed() or _users.execute("select 1 from users limit 1").fetchone():
        return "users"
    return "token" if os.environ.get("AGENT_TOKEN") else "none"


def token_ok(token: str) -> bool:
    return hmac.compare_digest(token, os.environ.get("AGENT_TOKEN", "\0"))


def seed_from_env() -> None:
    """AGENT_USERS="alice:pass123,bob:secret99" creates these accounts at start-up."""
    for pair in os.environ.get("AGENT_USERS", "").split(","):
        if ":" in pair:
            name, password = pair.split(":", 1)
            try:
                add_user(name, password)
            except ValueError:
                pass  # already exists, or invalid: skip
