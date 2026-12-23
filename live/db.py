"""The worker's own memory: which messages arrived, which were filed, what is waiting on the owner.

SQLite in WAL mode. Data, not code —
lives in live/data/ and never gets rsynced over.
"""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from config import DATA

DB = DATA / "attic.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,          -- Telegram message id in the Attic channel
  date TEXT NOT NULL,              -- ISO, UTC
  text TEXT, urls TEXT, images TEXT, media_kind TEXT,
  status TEXT NOT NULL DEFAULT 'new',   -- new | filed | asked | failed | waiting
  nodes TEXT, error TEXT, filed_at TEXT,
  chat INTEGER, mid INTEGER,       -- where it came from: the channel, or his DM with Alfred
  ack INTEGER,                     -- Alfred's "on it" message, edited into the answer
  follow TEXT                      -- a reply that continues an existing card: that card's id
);
CREATE TABLE IF NOT EXISTS loops (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  node TEXT, kind TEXT, ask TEXT, due TEXT,
  created TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'open',   -- open | done | snoozed | dropped
  snooze_until TEXT, surfaced INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS checks (
  node TEXT PRIMARY KEY, reason TEXT, queued TEXT NOT NULL, done TEXT, usd REAL,
  kind TEXT,                        -- lookup (his question needs the web) | check (verify a claim)
  msg INTEGER,                      -- Alfred's message carrying the "Look it up now" button
  how TEXT                          -- tapped | weekly
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS reminders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  due TEXT NOT NULL,                -- ISO, UTC
  text TEXT NOT NULL, node TEXT,    -- the card it belongs to, if any
  repeat TEXT NOT NULL DEFAULT 'none',          -- none | daily | weekly | monthly
  state TEXT NOT NULL DEFAULT 'pending',        -- pending | sent | done | cancelled
  created TEXT NOT NULL, sent_at TEXT, nags INTEGER NOT NULL DEFAULT 0,
  msg INTEGER                       -- Alfred's message carrying this reminder's buttons
);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def conn():
    DATA.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(messages)")}
    for col, kind in (("chat", "INTEGER"), ("mid", "INTEGER"), ("ack", "INTEGER"), ("follow", "TEXT"),
                      ("tries", "INTEGER NOT NULL DEFAULT 0"), ("files", "TEXT")):
        if col not in cols:                           # databases created before these existed
            c.execute(f"ALTER TABLE messages ADD COLUMN {col} {kind}")
    ccols = {r[1] for r in c.execute("PRAGMA table_info(checks)")}
    for col, kind in (("kind", "TEXT"), ("msg", "INTEGER"), ("how", "TEXT")):
        if col not in ccols:
            c.execute(f"ALTER TABLE checks ADD COLUMN {col} {kind}")
    try:
        yield c
        c.commit()
    finally:
        c.close()


def add_message(m):
    """Idempotent: the same Telegram message arriving twice is stored once."""
    with conn() as c:
        c.execute("INSERT OR IGNORE INTO messages (id, date, text, urls, images, media_kind, chat, mid, ack, follow, "
                  "files) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (m["id"], m["date"], m.get("text") or "", json.dumps(m.get("urls") or []),
                   json.dumps(m.get("images") or []), m.get("media_kind"), m.get("chat"), m.get("mid"),
                   m.get("ack"), m.get("follow"), json.dumps(m.get("files") or [])))


def set_ack(item_id, ack):
    with conn() as c:
        c.execute("UPDATE messages SET ack=? WHERE id=?", (ack, item_id))


def card_for_message(mid):
    """The card an item became, from his own Telegram message id (DM)."""
    with conn() as c:
        r = c.execute("SELECT nodes FROM messages WHERE mid=? AND chat IS NOT NULL", (mid,)).fetchone()
    nodes = json.loads(r["nodes"] or "[]") if r else []
    return nodes[0] if nodes else None


def pending():
    with conn() as c:
        rows = c.execute("SELECT * FROM messages WHERE status IN ('new','waiting') ORDER BY date").fetchall()
    return [{**dict(r), "urls": json.loads(r["urls"] or "[]"), "images": json.loads(r["images"] or "[]"),
             "files": json.loads(r["files"] or "[]")} for r in rows]


def mark(ids, status, nodes=None, error=None):
    with conn() as c:
        c.executemany("UPDATE messages SET status=?, nodes=?, error=?, filed_at=? WHERE id=?",
                      [(status, json.dumps(nodes or []), error, now(), i) for i in ids])


MAX_TRIES = 3
RETRY_MIN = 10


def fail(ids, error):
    """A read that couldn't be filed: counted, kept, retried. -> the try count."""
    with conn() as c:
        c.executemany("UPDATE messages SET status='failed', error=?, filed_at=?, tries=tries+1 WHERE id=?",
                      [(error, now(), i) for i in ids])
        r = c.execute(f"SELECT MAX(tries) FROM messages WHERE id IN ({','.join('?' * len(ids))})", ids).fetchone()
    return r[0] or 0


def retry_failed():
    """Failed items get another go after RETRY_MIN minutes, up to MAX_TRIES. -> how many were re-queued."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=RETRY_MIN)).isoformat(timespec="seconds")
    with conn() as c:
        return c.execute("UPDATE messages SET status='new' WHERE status='failed' AND tries < ? AND filed_at < ?",
                         (MAX_TRIES, cutoff)).rowcount


def add_loop(node, kind, ask, due=None):
    with conn() as c:
        c.execute("INSERT INTO loops (node, kind, ask, due, created) VALUES (?,?,?,?,?)",
                  (node, kind, ask, due, now()))


def open_loops(node=None):
    with conn() as c:
        q = "SELECT * FROM loops WHERE state='open'" + (" AND node=?" if node else "") + " ORDER BY created"
        return [dict(r) for r in c.execute(q, (node,) if node else ())]


def replace_loops(node, loops):
    """A follow-up re-reads the whole card: its open asks become exactly what that read says is still open.
    Date loops stay — they are anchored to the calendar, not to the conversation."""
    with conn() as c:
        c.execute("UPDATE loops SET state='done' WHERE node=? AND state='open' AND kind != 'date'", (node,))
        for l in loops:
            c.execute("INSERT INTO loops (node, kind, ask, created) VALUES (?,?,?,?)", (node, l["kind"], l["ask"], now()))


def set_loop(loop_id, state, snooze_until=None):
    with conn() as c:
        c.execute("UPDATE loops SET state=?, snooze_until=? WHERE id=?", (state, snooze_until, loop_id))


def queue_check(node, reason, kind="check"):
    """kind: 'lookup' = his own question needs the web · 'check' = a claim in what he shared needs verifying."""
    with conn() as c:
        c.execute("INSERT INTO checks (node, reason, queued, kind) VALUES (?,?,?,?) "
                  "ON CONFLICT(node) DO UPDATE SET reason=excluded.reason, kind=excluded.kind, done=NULL",
                  (node, reason, now(), kind))


def check_msg(node, msg):
    with conn() as c:
        c.execute("UPDATE checks SET msg=? WHERE node=?", (msg, node))


def open_checks():
    """Waiting checks, his own questions first, oldest first."""
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM checks WHERE done IS NULL ORDER BY CASE kind WHEN 'lookup' THEN 0 ELSE 1 END, queued")]


def finish_check(node, usd, how):
    with conn() as c:
        c.execute("UPDATE checks SET done=?, usd=?, how=? WHERE node=?", (now(), usd, how, node))


def weekly_checks_this_month():
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM checks WHERE how='weekly' AND done LIKE ?", (month + "%",)).fetchone()[0]


def spent_this_month():
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    f = DATA / "usage.jsonl"
    if not f.exists():
        return 0.0
    return sum(json.loads(l)["usd"] for l in f.read_text().splitlines()
               if l.strip() and json.loads(l)["at"].startswith(month))


# ---- reminders: Alfred pings him in Telegram at the time ----

def add_reminder(due_utc, text, node=None, repeat="none"):
    with conn() as c:
        return c.execute("INSERT INTO reminders (due, text, node, repeat, created) VALUES (?,?,?,?,?)",
                         (due_utc, text, node, repeat if repeat in ("daily", "weekly", "monthly") else "none",
                          now())).lastrowid


def reminder(rid):
    with conn() as c:
        r = c.execute("SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()
    return dict(r) if r else None


def reminders(states=("pending",), until=None):
    q = f"SELECT * FROM reminders WHERE state IN ({','.join('?' * len(states))})"
    args = list(states)
    if until:
        q += " AND due <= ?"
        args.append(until)
    with conn() as c:
        return [dict(r) for r in c.execute(q + " ORDER BY due", args)]


def set_reminder(rid, **fields):
    if fields:
        with conn() as c:
            c.execute(f"UPDATE reminders SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), rid))


def bump(key, day):
    """A small per-day counter (auto lookups). -> the new count."""
    counts = get(key, {})
    counts = {day: counts.get(day, 0) + 1}            # only today is kept
    put(key, counts)
    return counts[day]


def count(key, day):
    return get(key, {}).get(day, 0)


def get(key, default=None):
    with conn() as c:
        r = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def put(key, value):
    with conn() as c:
        c.execute("INSERT INTO kv (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, json.dumps(value)))
