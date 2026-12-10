"""SQLite storage: subscriptions, pushed releases, cached schedule names."""

from __future__ import annotations

import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS subscription (
    bangumi_id   TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    requirement  TEXT NOT NULL DEFAULT '',
    sample_titles TEXT NOT NULL DEFAULT '[]',
    created_at   INTEGER NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active',
    kind         TEXT NOT NULL DEFAULT 'tv',
    expires_at   INTEGER,
    notified_at  INTEGER
);
CREATE TABLE IF NOT EXISTS pushed (
    key        TEXT PRIMARY KEY,
    bangumi_id TEXT,
    title      TEXT,
    pushed_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS bangumi (
    bangumi_id TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    weekday    INTEGER
);
CREATE TABLE IF NOT EXISTS prompt (
    message_id INTEGER PRIMARY KEY,
    bangumi_id TEXT NOT NULL
);
-- Releases Jev already judged as not worth pushing, under the subscription set `ctx`.
CREATE TABLE IF NOT EXISTS judged (
    key        TEXT PRIMARY KEY,
    ctx        TEXT NOT NULL,
    judged_at  INTEGER NOT NULL
);
"""


class DB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after the first deployment."""
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(subscription)")}
        for col, ddl in [
            ("status", "TEXT NOT NULL DEFAULT 'active'"),
            ("kind", "TEXT NOT NULL DEFAULT 'tv'"),
            ("expires_at", "INTEGER"),
            ("notified_at", "INTEGER"),
        ]:
            if col not in have:
                self.conn.execute(f"ALTER TABLE subscription ADD COLUMN {col} {ddl}")

    # --- bangumi name cache -------------------------------------------------
    def cache_bangumi(self, bangumi_id: str, name: str, weekday: int | None = None) -> None:
        self.conn.execute(
            "INSERT INTO bangumi(bangumi_id, name, weekday) VALUES(?,?,?) "
            "ON CONFLICT(bangumi_id) DO UPDATE SET name=excluded.name, "
            "weekday=COALESCE(excluded.weekday, bangumi.weekday)",
            (bangumi_id, name, weekday),
        )
        self.conn.commit()

    def bangumi_name(self, bangumi_id: str) -> str | None:
        row = self.conn.execute("SELECT name FROM bangumi WHERE bangumi_id=?", (bangumi_id,)).fetchone()
        return row["name"] if row else None

    def bangumi_weekday(self, bangumi_id: str) -> int | None:
        row = self.conn.execute("SELECT weekday FROM bangumi WHERE bangumi_id=?", (bangumi_id,)).fetchone()
        return row["weekday"] if row else None

    # --- subscriptions ------------------------------------------------------
    def subscribe(self, bangumi_id: str, name: str, sample_titles: list[str], kind: str,
                  expires_at: int) -> None:
        """Create or re-activate a subscription. A re-activated one keeps its requirement."""
        self.conn.execute(
            "INSERT INTO subscription(bangumi_id, name, sample_titles, created_at, status, kind, expires_at) "
            "VALUES(?,?,?,?,'active',?,?) "
            "ON CONFLICT(bangumi_id) DO UPDATE SET name=excluded.name, sample_titles=excluded.sample_titles, "
            "status='active', kind=excluded.kind, expires_at=excluded.expires_at, notified_at=NULL",
            (bangumi_id, name, json.dumps(sample_titles, ensure_ascii=False), int(time.time()), kind, expires_at),
        )
        self.conn.commit()

    def unsubscribe(self, bangumi_id: str) -> None:
        """Soft cancel: the row (and its requirement) is kept so it can be restored."""
        self.conn.execute("UPDATE subscription SET status='cancelled' WHERE bangumi_id=?", (bangumi_id,))
        self.conn.commit()

    def restore(self, bangumi_id: str, expires_at: int) -> None:
        self.conn.execute(
            "UPDATE subscription SET status='active', expires_at=?, notified_at=NULL WHERE bangumi_id=?",
            (expires_at, bangumi_id),
        )
        self.conn.commit()

    def renew(self, bangumi_id: str, expires_at: int) -> None:
        self.restore(bangumi_id, expires_at)

    def set_notified(self, bangumi_id: str, ts: int) -> None:
        self.conn.execute("UPDATE subscription SET notified_at=? WHERE bangumi_id=?", (ts, bangumi_id))
        self.conn.commit()

    def fill_missing_expiry(self, expires_at: int) -> None:
        self.conn.execute(
            "UPDATE subscription SET expires_at=? WHERE expires_at IS NULL AND status='active'", (expires_at,))
        self.conn.commit()

    def set_requirement(self, bangumi_id: str, text: str) -> None:
        self.conn.execute("UPDATE subscription SET requirement=? WHERE bangumi_id=?", (text, bangumi_id))
        self.conn.commit()

    def _rows(self, where: str, args: tuple = ()) -> list[dict]:
        rows = self.conn.execute(f"SELECT * FROM subscription WHERE {where} ORDER BY created_at", args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["sample_titles"] = json.loads(d["sample_titles"])
            out.append(d)
        return out

    def subscriptions(self) -> list[dict]:
        """Active subscriptions only."""
        return self._rows("status='active'")

    def subscription(self, bangumi_id: str) -> dict | None:
        """The active subscription for this show, if any."""
        rows = self._rows("status='active' AND bangumi_id=?", (bangumi_id,))
        return rows[0] if rows else None

    def any_subscription(self, bangumi_id: str) -> dict | None:
        """Active or cancelled."""
        rows = self._rows("bangumi_id=?", (bangumi_id,))
        return rows[0] if rows else None

    # --- pushed releases ----------------------------------------------------
    def is_pushed(self, key: str) -> bool:
        return self.conn.execute("SELECT 1 FROM pushed WHERE key=?", (key,)).fetchone() is not None

    def mark_pushed(self, key: str, bangumi_id: str, title: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO pushed(key, bangumi_id, title, pushed_at) VALUES(?,?,?,?)",
            (key, bangumi_id, title, int(time.time())),
        )
        self.conn.commit()

    # --- releases already judged as no match --------------------------------
    def judged_keys(self, ctx: str) -> set[str]:
        return {r["key"] for r in self.conn.execute("SELECT key FROM judged WHERE ctx=?", (ctx,))}

    def mark_judged(self, keys: list[str], ctx: str) -> None:
        now = int(time.time())
        self.conn.executemany(
            "INSERT OR REPLACE INTO judged(key, ctx, judged_at) VALUES(?,?,?)", [(k, ctx, now) for k in keys])
        self.conn.commit()

    def prune_judged(self, before: int) -> None:
        self.conn.execute("DELETE FROM judged WHERE judged_at < ?", (before,))
        self.conn.commit()

    # --- "reply to set requirement" prompts ---------------------------------
    def remember_prompt(self, message_id: int, bangumi_id: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO prompt(message_id, bangumi_id) VALUES(?,?)", (message_id, bangumi_id)
        )
        self.conn.commit()

    def prompt_target(self, message_id: int) -> str | None:
        row = self.conn.execute("SELECT bangumi_id FROM prompt WHERE message_id=?", (message_id,)).fetchone()
        return row["bangumi_id"] if row else None
