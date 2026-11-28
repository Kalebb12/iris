"""SQLite state (``$IRIS_STATE_DIR/iris.sqlite``).

* ``messages`` — which Mailpit messages have been claimed. ``claim_message`` is
  atomic (``INSERT OR IGNORE``), so the webhook and the catch-up poller can race
  on the same message and exactly one wins.
* ``trials``   — one row per (merchant, account, subscription): the idempotency key.
* ``jobs``     — scheduled work (``due_at`` in sim time), polled by the job runner.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .clock import get_clock, state_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  mailpit_id TEXT PRIMARY KEY,
  run_id     TEXT NOT NULL,
  status     TEXT NOT NULL,
  claimed_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trials (
  key         TEXT PRIMARY KEY,
  merchant    TEXT NOT NULL,
  state       TEXT NOT NULL,
  kind        TEXT NOT NULL,
  trial_end   TEXT,
  price       TEXT,
  currency    TEXT,
  attempts    INTEGER NOT NULL DEFAULT 0,
  note        TEXT NOT NULL DEFAULT '',
  data        TEXT NOT NULL DEFAULT '{}',
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  kind       TEXT NOT NULL,
  trial_key  TEXT NOT NULL,
  due_at     TEXT NOT NULL,
  status     TEXT NOT NULL DEFAULT 'pending',
  attempts   INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  UNIQUE (kind, trial_key, due_at)
);
"""


class Store:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path or state_dir() / "iris.sqlite")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.path, timeout=10)
        try:
            with con:
                yield con
        finally:
            con.close()

    def claim_message(self, mailpit_id: str, run_id: str) -> bool:
        """True if this caller is the first to claim the message."""
        now = get_clock().now().isoformat()
        with self._db() as db:
            cur = db.execute(
                "INSERT OR IGNORE INTO messages VALUES (?, ?, 'claimed', ?, ?)", (mailpit_id, run_id, now, now)
            )
            return cur.rowcount == 1

    def set_message_status(self, mailpit_id: str, status: str) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE messages SET status = ?, updated_at = ? WHERE mailpit_id = ?",
                (status, get_clock().now().isoformat(), mailpit_id),
            )

    def message(self, mailpit_id: str) -> dict[str, str] | None:
        with self._db() as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM messages WHERE mailpit_id = ?", (mailpit_id,)).fetchone()
            return dict(row) if row else None

    def known_messages(self, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        with self._db() as db:
            q = f"SELECT mailpit_id FROM messages WHERE mailpit_id IN ({','.join('?' * len(ids))})"
            return {r[0] for r in db.execute(q, ids)}

    def release_message(self, mailpit_id: str) -> None:
        """Forget a claim so the poller retries it (used when fetching failed)."""
        with self._db() as db:
            db.execute("DELETE FROM messages WHERE mailpit_id = ?", (mailpit_id,))

    def reset(self) -> None:
        """Forget all messages, trials and jobs (demo / sandbox only)."""
        with self._db() as db:
            db.executescript("DELETE FROM messages; DELETE FROM trials; DELETE FROM jobs;")

    # ---------------------------------------------------------------- trials

    def create_trial(self, key: str, merchant: str, state: str, kind: str, trial_end: str | None,
                     price: str | None, currency: str | None, data: dict | None = None) -> bool:
        """False if a trial with this idempotency key already exists."""
        now = get_clock().now().isoformat()
        with self._db() as db:
            cur = db.execute(
                "INSERT OR IGNORE INTO trials (key, merchant, state, kind, trial_end, price, currency, data,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (key, merchant, state, kind, trial_end, price, currency, json.dumps(data or {}), now, now),
            )
            return cur.rowcount == 1

    def trial(self, key: str) -> dict | None:
        with self._db() as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM trials WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["data"] = json.loads(d["data"])
        return d

    def trials(self) -> list[dict]:
        with self._db() as db:
            keys = [r[0] for r in db.execute("SELECT key FROM trials ORDER BY created_at")]
        return [t for k in keys if (t := self.trial(k))]

    def update_trial(self, key: str, *, state: str | None = None, attempts: int | None = None,
                     note: str | None = None, data: dict | None = None) -> None:
        sets, args = ["updated_at = ?"], [get_clock().now().isoformat()]
        for col, val in (("state", state), ("attempts", attempts), ("note", note)):
            if val is not None:
                sets.append(f"{col} = ?")
                args.append(val)
        if data is not None:
            merged = {**(self.trial(key) or {}).get("data", {}), **data}
            sets.append("data = ?")
            args.append(json.dumps(merged, default=str))
        with self._db() as db:
            db.execute(f"UPDATE trials SET {', '.join(sets)} WHERE key = ?", (*args, key))

    # ---------------------------------------------------------------- jobs

    def schedule(self, kind: str, trial_key: str, due_at: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO jobs (kind, trial_key, due_at) VALUES (?,?,?)", (kind, trial_key, due_at))

    def due_jobs(self, now: str) -> list[dict]:
        with self._db() as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(
                "SELECT * FROM jobs WHERE status = 'pending' AND due_at <= ? ORDER BY due_at", (now,))]

    def jobs(self) -> list[dict]:
        with self._db() as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute("SELECT * FROM jobs ORDER BY id")]

    def finish_job(self, job_id: int, status: str, error: str | None = None) -> None:
        with self._db() as db:
            db.execute("UPDATE jobs SET status = ?, attempts = attempts + 1, last_error = ? WHERE id = ?",
                       (status, error, job_id))

    def retry_job(self, job_id: int, due_at: str, error: str) -> None:
        with self._db() as db:
            db.execute("UPDATE jobs SET due_at = ?, attempts = attempts + 1, last_error = ? WHERE id = ?",
                       (due_at, error, job_id))
