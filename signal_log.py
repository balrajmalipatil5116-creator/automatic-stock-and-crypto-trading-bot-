"""Shared log of every bot decision (bot.py, the stock auto bot and the crypto engine all write here; the dashboard
reads it). Stored in SQLite (see db.py). To keep the file small, a repeated identical HOLD is written at most once
every HOLD_REPEAT_SECONDS - a new row appears only when something actually changed (a buy, a sell, a different reason)."""
import datetime
import threading
import time

import db

HOLD_REPEAT_SECONDS = 1800
_lock = threading.Lock()
_last = {}          # (symbol, source) -> (action, note, t)


def record(symbol, price, held, action, p_up, source="bot", note=""):
    action = str(action).upper()
    note = str(note)[:120]
    now = time.time()
    key = (symbol, source)
    with _lock:
        prev = _last.get(key)
        if action == "HOLD" and prev and prev[0] == "HOLD" and prev[1] == note and now - prev[2] < HOLD_REPEAT_SECONDS:
            return None
        _last[key] = (action, note, now)
    ts = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
    # Coins can be worth under a cent per unit, so keep more decimals for cheap prices.
    px = None if price is None else (round(float(price), 2) if float(price) >= 1 else round(float(price), 6))
    row = {"ts": ts, "symbol": symbol, "price": px, "held": float(held or 0) if float(held or 0) % 1 else int(held or 0),
           "action": action, "p_up": None if p_up is None else round(float(p_up), 4), "source": source, "note": note}
    try:
        with db.conn() as c:
            c.execute("INSERT INTO signals(t,ts,symbol,price,held,action,p_up,source,note) VALUES(?,?,?,?,?,?,?,?,?)",
                      (now, ts, symbol, px, row["held"], action, row["p_up"], source, note))
        db.note_write()
    except Exception:
        pass
    return row


def recent(n=100, symbol=None):
    q, args = "SELECT ts,symbol,price,held,action,p_up,source,note FROM signals", []
    if symbol:
        q += " WHERE symbol=?"
        args.append(symbol)
    q += " ORDER BY t DESC, id DESC LIMIT ?"
    args.append(int(n))
    try:
        with db.conn() as c:
            return [dict(r) for r in c.execute(q, args).fetchall()]
    except Exception:
        return []
