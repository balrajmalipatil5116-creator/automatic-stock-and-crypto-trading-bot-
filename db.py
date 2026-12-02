"""One small SQLite file (astb.db) for everything that grows: decision logs, users and login sessions.

Why SQLite instead of JSON files: a JSON file has to be rewritten from the top every time you add a line, and two programs
(the server and bot.py) writing to it at once can corrupt it. SQLite only touches the rows it changes, is safe with several
writers (WAL mode), and ships with Python - nothing to install. Old log rows are deleted after LOG_KEEP_DAYS so the file
stays small (a few MB, not GB).
"""
import contextlib
import json
import os
import sqlite3
import threading
import time

import config

PATH = os.getenv("ASTB_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "astb.db"))
LOG_KEEP_DAYS = int(os.getenv("LOG_KEEP_DAYS", 30))

_init_lock = threading.Lock()
_ready = False
_writes = 0

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  pw_hash TEXT NOT NULL,
  created REAL NOT NULL,
  last_login REAL,
  is_admin INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created REAL NOT NULL,
  expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS signals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  t REAL NOT NULL,
  ts TEXT NOT NULL,
  symbol TEXT NOT NULL,
  price REAL,
  held REAL,
  action TEXT NOT NULL,
  p_up REAL,
  source TEXT,
  note TEXT
);
CREATE INDEX IF NOT EXISTS ix_signals_sym ON signals(symbol, t);
CREATE INDEX IF NOT EXISTS ix_signals_t ON signals(t);
CREATE TABLE IF NOT EXISTS watchlist(
  symbol TEXT PRIMARY KEY,
  sector TEXT NOT NULL,
  added REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS proposals(
  id TEXT PRIMARY KEY,
  symbol TEXT NOT NULL,
  side TEXT NOT NULL,
  qty REAL NOT NULL,
  est_price REAL,
  est_cost REAL,
  price_source TEXT,
  stop_price REAL,
  stop_pct REAL,
  crypto INTEGER NOT NULL,
  notes TEXT,
  market_open INTEGER,
  dry_run INTEGER,
  paper INTEGER,
  source TEXT,
  note TEXT,
  status TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  result TEXT,
  client_order_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_proposals_status ON proposals(status, created_at);
"""

DEFAULT_WATCHLIST = (
    ("NVDA", "Technology"),
    ("TSLA", "Consumer Cyclical"),
    ("PLTR", "Technology"),
    ("LLY", "Healthcare"),
)


@contextlib.contextmanager
def conn():
    """A short-lived connection (cheap in SQLite). Commits on success, rolls back on error."""
    _init()
    c = sqlite3.connect(PATH, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def _init():
    global _ready
    if _ready:
        return
    with _init_lock:
        if _ready:
            return
        c = sqlite3.connect(PATH, timeout=15)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.executescript(SCHEMA)
            c.commit()
        finally:
            c.close()
        _ready = True
        _import_old_log()


def _import_old_log():
    """One-time: bring in the old signals_log.jsonl so nothing you already collected is lost."""
    import datetime
    import json
    old = os.path.join(os.path.dirname(os.path.abspath(__file__)), "signals_log.jsonl")
    if not os.path.exists(old):
        return
    c = sqlite3.connect(PATH, timeout=15)
    try:
        if c.execute("SELECT COUNT(*) FROM signals").fetchone()[0]:
            return
        rows = []
        with open(old, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    t = datetime.datetime.strptime(r["ts"], "%Y-%m-%d %H:%M:%S").timestamp()
                    rows.append((t, r["ts"], r["symbol"], r.get("price"), r.get("held"), r["action"],
                                 r.get("p_up"), r.get("source"), r.get("note")))
                except (ValueError, KeyError):
                    continue
        c.executemany("INSERT INTO signals(t,ts,symbol,price,held,action,p_up,source,note) VALUES(?,?,?,?,?,?,?,?,?)", rows)
        c.commit()
    except (OSError, sqlite3.Error):
        pass
    finally:
        c.close()


def prune():
    """Delete log rows older than LOG_KEEP_DAYS and expired login sessions."""
    cutoff = time.time() - LOG_KEEP_DAYS * 86400
    with conn() as c:
        n = c.execute("DELETE FROM signals WHERE t < ?", (cutoff,)).rowcount
        c.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        c.execute("DELETE FROM proposals WHERE status NOT IN ('pending', 'executing') AND created_at < ?", (cutoff,))
    return n


def watchlist() -> list:
    """Symbols shown in the dashboard. The first call seeds the four defaults."""
    with conn() as c:
        rows = c.execute("SELECT symbol, sector FROM watchlist ORDER BY added, symbol").fetchall()
        if rows:
            return [{"symbol": r["symbol"], "sector": r["sector"]} for r in rows]
        now = time.time()
        c.executemany(
            "INSERT INTO watchlist(symbol, sector, added) VALUES(?,?,?)",
            [(sym, sector, now) for sym, sector in DEFAULT_WATCHLIST],
        )
        return [{"symbol": sym, "sector": sector} for sym, sector in DEFAULT_WATCHLIST]


def watchlist_add(symbol: str, sector: str) -> None:
    with conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO watchlist(symbol, sector, added) VALUES(?,?,?)",
            (symbol, sector, time.time()),
        )


def watchlist_remove(symbol: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM watchlist WHERE symbol = ?", (symbol,))


def _proposal_from_row(row) -> dict:
    d = dict(row)
    d["crypto"] = bool(d["crypto"])
    d["dry_run"] = bool(d["dry_run"])
    d["paper"] = bool(d["paper"])
    if d["market_open"] is not None:
        d["market_open"] = bool(d["market_open"])
    d["notes"] = json.loads(d["notes"] or "[]")
    return d


def save_proposal(p: dict) -> None:
    market_open = None if p.get("market_open") is None else int(bool(p["market_open"]))
    row = (
        p["id"], p["symbol"], p["side"], p["qty"], p.get("est_price"), p.get("est_cost"),
        p.get("price_source"), p.get("stop_price"), p.get("stop_pct"), int(bool(p.get("crypto"))),
        json.dumps(p.get("notes") or []), market_open, int(bool(p.get("dry_run"))),
        int(bool(p.get("paper"))), p.get("source"), p.get("note"), p["status"],
        p["created_at"], p["expires_at"], p.get("result"), p.get("client_order_id"),
    )
    with conn() as c:
        c.execute(
            """INSERT INTO proposals(
                 id, symbol, side, qty, est_price, est_cost, price_source, stop_price, stop_pct,
                 crypto, notes, market_open, dry_run, paper, source, note, status,
                 created_at, expires_at, result, client_order_id)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 status=excluded.status, result=excluded.result,
                 client_order_id=excluded.client_order_id, expires_at=excluded.expires_at""",
            row,
        )


def open_proposals() -> list:
    """Pending and in-flight orders, so a restart can restore or reconcile them."""
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM proposals WHERE status IN ('pending', 'executing') ORDER BY created_at"
        ).fetchall()
    return [_proposal_from_row(r) for r in rows]


def note_write():
    """Called after every log write; prunes about once per 2000 writes so the file never grows without limit."""
    global _writes
    _writes += 1
    if _writes % 2000 == 0:
        try:
            prune()
        except sqlite3.Error:
            pass


def size_mb() -> float:
    try:
        return round(os.path.getsize(PATH) / 1e6, 2)
    except OSError:
        return 0.0
