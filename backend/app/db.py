"""FairPrice AI — persistent SQLite storage (case lifecycle, immutable audit log, alerts, crowd-reports, saved baskets, seller tokens).

Zero-configuration locally (SQLite WAL mode at FAIRPRICE_DB_PATH or backend/data/fairprice.db).
Schema uses standard SQL types so migrating to PostgreSQL / TimescaleDB requires minimal changes.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Iterator

DEFAULT_DB_PATH = Path(__file__).resolve().parents[1] / "data" / "fairprice.db"
_DB_LOCK = RLock()
_INITIALIZED_PATHS: set[str] = set()

CASE_STATUSES = ("NEW", "IN_REVIEW", "INFO_REQUESTED", "CONFIRMED", "DISMISSED", "ESCALATED")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def db_path() -> Path:
    env = os.getenv("FAIRPRICE_DB_PATH", "").strip()
    return Path(env) if env else DEFAULT_DB_PATH


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS case_decisions (
            case_id     TEXT PRIMARY KEY,
            status      TEXT NOT NULL,
            decision    TEXT,
            comment     TEXT,
            actor       TEXT NOT NULL,
            role        TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            at          TEXT NOT NULL,
            actor       TEXT NOT NULL,
            role        TEXT NOT NULL,
            action      TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_id   TEXT NOT NULL,
            details     TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at DESC);

        CREATE TABLE IF NOT EXISTS price_alerts (
            id            TEXT PRIMARY KEY,
            product_id    TEXT NOT NULL,
            target_price  INTEGER NOT NULL,
            channel       TEXT NOT NULL,
            contact       TEXT NOT NULL,
            active        INTEGER NOT NULL DEFAULT 1,
            triggered_at  TEXT,
            created_at    TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_alerts_product ON price_alerts(product_id, active);

        CREATE TABLE IF NOT EXISTS crowd_reports (
            id              TEXT PRIMARY KEY,
            product_id      TEXT NOT NULL,
            store_id        TEXT NOT NULL,
            kind            TEXT NOT NULL,
            reported_price  INTEGER,
            note            TEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'OPEN',
            created_at      TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_reports_pair ON crowd_reports(product_id, store_id);

        CREATE TABLE IF NOT EXISTS saved_baskets (
            id          TEXT PRIMARY KEY,
            name        TEXT NOT NULL,
            items_json  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS seller_tokens (
            store_id    TEXT PRIMARY KEY,
            token_hash  TEXT NOT NULL,
            created_at  TEXT NOT NULL
        );
        """
    )


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    path = db_path()
    with _DB_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            key = str(path.resolve())
            if key not in _INITIALIZED_PATHS:
                _init_schema(conn)
                _INITIALIZED_PATHS.add(key)
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


# ---------------- Audit Log (append-only) ----------------
def log_audit(actor: str, role: str, action: str, target_type: str, target_id: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    at = _now_iso()
    payload = json.dumps(details or {}, ensure_ascii=False)
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO audit_log (at, actor, role, action, target_type, target_id, details) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (at, actor, role, action, target_type, target_id, payload),
        )
        row_id = cur.lastrowid
    return {"id": row_id, "at": at, "actor": actor, "role": role, "action": action,
            "target_type": target_type, "target_id": target_id, "details": details or {}}


def list_audit(limit: int = 100, target_id: str | None = None) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 500))
    with connect() as conn:
        if target_id:
            rows = conn.execute(
                "SELECT * FROM audit_log WHERE target_id = ? ORDER BY id DESC LIMIT ?",
                (target_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [
        {
            "id": r["id"], "at": r["at"], "actor": r["actor"], "role": r["role"],
            "action": r["action"], "target_type": r["target_type"], "target_id": r["target_id"],
            "details": json.loads(r["details"]),
        }
        for r in rows
    ]


# ---------------- Inspector Case Decisions & Lifecycle ----------------
def save_case_decision(
    case_id: str,
    *,
    status: str,
    decision: str | None,
    comment: str | None,
    actor: str,
    role: str,
) -> dict[str, Any]:
    if status not in CASE_STATUSES:
        raise ValueError(f"Unknown case status: {status}")
    updated_at = _now_iso()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO case_decisions (case_id, status, decision, comment, actor, role, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(case_id) DO UPDATE SET
                status=excluded.status,
                decision=excluded.decision,
                comment=excluded.comment,
                actor=excluded.actor,
                role=excluded.role,
                updated_at=excluded.updated_at
            """,
            (case_id, status, decision, comment, actor, role, updated_at),
        )
    log_audit(actor, role, "CASE_DECISION", "case", case_id,
              {"status": status, "decision": decision, "comment": comment})
    return {"case_id": case_id, "status": status, "decision": decision,
            "comment": comment, "actor": actor, "role": role, "updated_at": updated_at}


def list_case_decisions() -> dict[str, dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM case_decisions").fetchall()
    return {r["case_id"]: dict(r) for r in rows}


# ---------------- Consumer Price Alerts ----------------
def create_alert(product_id: str, target_price: int, channel: str, contact: str) -> dict[str, Any]:
    aid = "al_" + uuid.uuid4().hex[:10]
    created_at = _now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO price_alerts (id, product_id, target_price, channel, contact, active, triggered_at, created_at) VALUES (?, ?, ?, ?, ?, 1, NULL, ?)",
            (aid, product_id, target_price, channel, contact, created_at),
        )
    return {"id": aid, "product_id": product_id, "target_price": target_price,
            "channel": channel, "contact": contact, "active": True, "triggered_at": None, "created_at": created_at}


def list_alerts(contact: str | None = None, active_only: bool = True) -> list[dict[str, Any]]:
    with connect() as conn:
        clauses, params = [], []
        if active_only:
            clauses.append("active = 1")
        if contact:
            clauses.append("contact = ?")
            params.append(contact)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(f"SELECT * FROM price_alerts {where} ORDER BY created_at DESC LIMIT 200", params).fetchall()
    return [{**dict(r), "active": bool(r["active"])} for r in rows]


def deactivate_alert(alert_id: str) -> bool:
    with connect() as conn:
        cur = conn.execute("UPDATE price_alerts SET active = 0 WHERE id = ? AND active = 1", (alert_id,))
        return cur.rowcount > 0


# ---------------- Consumer Crowd-Reporting ----------------
def create_report(product_id: str, store_id: str, kind: str, reported_price: int | None, note: str) -> tuple[dict[str, Any], int]:
    rid = "rep_" + uuid.uuid4().hex[:10]
    created_at = _now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO crowd_reports (id, product_id, store_id, kind, reported_price, note, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?)",
            (rid, product_id, store_id, kind, reported_price, note, created_at),
        )
        total_pair = conn.execute(
            "SELECT COUNT(*) FROM crowd_reports WHERE product_id = ? AND store_id = ? AND status = 'OPEN'",
            (product_id, store_id),
        ).fetchone()[0]
    return (
        {"id": rid, "product_id": product_id, "store_id": store_id, "kind": kind,
         "reported_price": reported_price, "note": note, "status": "OPEN", "created_at": created_at},
        int(total_pair),
    )


def list_reports(limit: int = 100) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 500))
    with connect() as conn:
        rows = conn.execute("SELECT * FROM crowd_reports ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


# ---------------- Saved Baskets ----------------
def save_basket(name: str, items: list[dict[str, Any]], basket_id: str | None = None) -> dict[str, Any]:
    bid = basket_id or ("bsk_" + uuid.uuid4().hex[:8])
    updated_at = _now_iso()
    payload = json.dumps(items, ensure_ascii=False)
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO saved_baskets (id, name, items_json, updated_at) VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name, items_json=excluded.items_json, updated_at=excluded.updated_at
            """,
            (bid, name, payload, updated_at),
        )
    return {"id": bid, "name": name, "items": items, "updated_at": updated_at}


def list_baskets() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM saved_baskets ORDER BY updated_at DESC LIMIT 50").fetchall()
    return [{"id": r["id"], "name": r["name"], "items": json.loads(r["items_json"]), "updated_at": r["updated_at"]} for r in rows]


def delete_basket(basket_id: str) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM saved_baskets WHERE id = ?", (basket_id,))
        return cur.rowcount > 0


# ---------------- Seller Store API Tokens ----------------
def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_seller_token(store_id: str) -> str:
    token = "fp_store_" + secrets.token_urlsafe(24)
    created_at = _now_iso()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO seller_tokens (store_id, token_hash, created_at) VALUES (?, ?, ?)
            ON CONFLICT(store_id) DO UPDATE SET token_hash=excluded.token_hash, created_at=excluded.created_at
            """,
            (store_id, _hash_token(token), created_at),
        )
    return token


def verify_seller_token(store_id: str, token: str | None) -> bool:
    if not token:
        return False
    with connect() as conn:
        row = conn.execute("SELECT token_hash FROM seller_tokens WHERE store_id = ?", (store_id,)).fetchone()
    if row is None:
        return False
    return hmac.compare_digest(row["token_hash"], _hash_token(token.strip()))


def has_seller_token(store_id: str) -> bool:
    with connect() as conn:
        row = conn.execute("SELECT 1 FROM seller_tokens WHERE store_id = ?", (store_id,)).fetchone()
    return row is not None
