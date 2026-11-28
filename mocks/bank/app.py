"""Mock card ledger (port 8200).

Merchants POST a charge here when a trial converts. Iris's Verify stage only
ever reads (``GET /charges``). Stored in SQLite so a restart keeps the history.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel, Field

from mocks.common import now

CARD_LAST4 = "4821"  # the user's (fictional) virtual card


class ChargeIn(BaseModel):
    merchant: str
    amount: float = Field(gt=0)
    currency: str = "USD"
    description: str = ""


class Charge(ChargeIn):
    id: int
    card_last4: str
    posted_at: datetime


def _db_path() -> Path:
    return Path(os.environ.get("IRIS_STATE_DIR", "var")) / "bank.sqlite"


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute(
        """CREATE TABLE IF NOT EXISTS charges (
             id INTEGER PRIMARY KEY AUTOINCREMENT,
             merchant TEXT NOT NULL, amount REAL NOT NULL, currency TEXT NOT NULL,
             description TEXT NOT NULL, card_last4 TEXT NOT NULL, posted_at TEXT NOT NULL)"""
    )
    return con


def create_app(db_path: Path | None = None) -> FastAPI:
    path = db_path or _db_path()
    app = FastAPI(title="Mock bank ledger")

    @app.post("/charges", status_code=201)
    def post_charge(c: ChargeIn) -> Charge:
        posted = now()
        with _connect(path) as con:
            cur = con.execute(
                "INSERT INTO charges (merchant, amount, currency, description, card_last4, posted_at)"
                " VALUES (?,?,?,?,?,?)",
                (c.merchant, c.amount, c.currency, c.description, CARD_LAST4, posted.isoformat()),
            )
        return Charge(id=cur.lastrowid, card_last4=CARD_LAST4, posted_at=posted, **c.model_dump())

    @app.get("/charges")
    def list_charges(merchant: str | None = None, since: datetime | None = None) -> list[Charge]:
        q, args = "SELECT * FROM charges WHERE 1=1", []
        if merchant:
            q += " AND merchant = ?"
            args.append(merchant)
        with _connect(path) as con:
            rows = [Charge(**dict(r)) for r in con.execute(q + " ORDER BY id", args)]
        return [r for r in rows if since is None or r.posted_at >= since]

    @app.post("/__admin/reset")
    def reset() -> dict[str, bool]:
        with _connect(path) as con:
            con.execute("DELETE FROM charges")
        return {"ok": True}

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    return app


app = create_app()
