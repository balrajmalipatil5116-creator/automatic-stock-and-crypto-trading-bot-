"""Login for the dashboard: usernames, hashed passwords, and session cookies.

- Passwords are never stored: only a salted scrypt hash (Python's built-in, no extra install).
- After login the browser gets a random token in an HttpOnly cookie (JavaScript cannot read it). The database keeps only
  a SHA-256 of the token, so a stolen astb.db cannot be used to sign in.
- Too many wrong passwords from one address are slowed down (rate limit) to block guessing.
All users share the one Alpaca account in .env: the login controls WHO MAY USE the dashboard, not whose money it is.
"""
import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time

import config
import db

COOKIE = "astb_session"
USER_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
_N, _R, _P = 2 ** 14, 8, 1
_fails = {}                 # key -> [timestamps of recent failures]
_flock = threading.Lock()
MAX_FAILS, WINDOW = 8, 600


class AuthError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def _hash(password: str, salt: bytes = None) -> str:
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def _check(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, h = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(got, base64.b64decode(h))
    except Exception:
        return False


_DUMMY = None


def _tok_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def user_count() -> int:
    with db.conn() as c:
        return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def create_user(username: str, password: str, admin: bool = False) -> dict:
    username = (username or "").strip()
    if not USER_RE.match(username):
        raise AuthError("Username must be 3-32 characters: letters, numbers, dot, dash or underscore.")
    if len(password or "") < 8:
        raise AuthError("Password must be at least 8 characters.")
    if len(password) > 200:
        raise AuthError("Password is too long.")
    try:
        with db.conn() as c:
            cur = c.execute("INSERT INTO users(username,pw_hash,created,is_admin) VALUES(?,?,?,?)",
                            (username, _hash(password), time.time(), 1 if admin else 0))
            return {"id": cur.lastrowid, "username": username, "is_admin": admin}
    except sqlite3.IntegrityError:
        raise AuthError("That username is taken.", 409)


def signup(username: str, password: str, ip: str) -> dict:
    n = user_count()
    if n and not config.ALLOW_SIGNUP:
        raise AuthError("Sign-up is closed. Ask the owner to add you.", 403)
    _throttle(ip, "signup")
    _note_fail(ip, "signup")                      # signing up counts toward the limit too, so nobody can mass-create accounts
    return create_user(username, password, admin=(n == 0))


def _key(ip, who):
    return f"{ip}|{(who or '').lower()}"


def _recent(key):
    now = time.time()
    with _flock:
        lst = [t for t in _fails.get(key, []) if now - t < WINDOW]
        _fails[key] = lst
        return lst


def _note_fail(ip, who):
    with _flock:
        _fails.setdefault(_key(ip, who), []).append(time.time())
        _fails.setdefault(_key(ip, "*"), []).append(time.time())


def _throttle(ip, who):
    if len(_recent(_key(ip, who))) >= MAX_FAILS or len(_recent(_key(ip, "*"))) >= MAX_FAILS * 3:
        raise AuthError("Too many attempts. Wait a few minutes and try again.", 429)


def login(username: str, password: str, ip: str) -> dict:
    global _DUMMY
    username = (username or "").strip()
    _throttle(ip, username)
    with db.conn() as c:
        row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if row is None:                                # same work as a real check, so timing doesn't reveal which names exist
        _DUMMY = _DUMMY or _hash("not-a-real-password")
        _check(password or "", _DUMMY)
        ok = False
    else:
        ok = _check(password or "", row["pw_hash"])
    if not ok:
        _note_fail(ip, username)
        raise AuthError("Wrong username or password.", 401)
    with _flock:
        _fails.pop(_key(ip, username), None)
    with db.conn() as c:
        c.execute("UPDATE users SET last_login=? WHERE id=?", (time.time(), row["id"]))
    return {"id": row["id"], "username": row["username"], "is_admin": bool(row["is_admin"])}


def new_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with db.conn() as c:
        c.execute("INSERT INTO sessions(token_hash,user_id,created,expires) VALUES(?,?,?,?)",
                  (_tok_hash(token), user_id, now, now + config.SESSION_DAYS * 86400))
    return token


def user_for(token: str):
    if not token:
        return None
    try:
        with db.conn() as c:
            row = c.execute("SELECT u.id,u.username,u.is_admin,s.expires FROM sessions s JOIN users u ON u.id=s.user_id "
                            "WHERE s.token_hash=?", (_tok_hash(token),)).fetchone()
    except sqlite3.Error:
        return None
    if not row or row["expires"] < time.time():
        return None
    return {"id": row["id"], "username": row["username"], "is_admin": bool(row["is_admin"])}


def end_session(token: str):
    if token:
        with db.conn() as c:
            c.execute("DELETE FROM sessions WHERE token_hash=?", (_tok_hash(token),))


def bot_token_ok(value: str) -> bool:
    return bool(config.ASTB_BOT_TOKEN) and hmac.compare_digest(value or "", config.ASTB_BOT_TOKEN)
