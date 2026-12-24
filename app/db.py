import json
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from app.config import DB_PATH


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_conn()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS claims (
            claim_id TEXT PRIMARY KEY,
            policy_number TEXT,
            status TEXT NOT NULL DEFAULT 'queued',
            progress TEXT NOT NULL DEFAULT '0/0',
            decision TEXT,
            payable_amount REAL,
            total_billed REAL,
            fields_json TEXT,
            line_items_json TEXT,
            fraud_flags_json TEXT,
            citations_json TEXT,
            pages_json TEXT,
            policy_json TEXT,
            claim_type TEXT DEFAULT 'inpatient',
            network INTEGER DEFAULT 1,
            core_ref TEXT,
            core_status TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            latency_ms INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            claim_id TEXT NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            details_json TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS bill_hashes (
            file_hash TEXT NOT NULL,
            claim_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (file_hash, claim_id)
        );
        """
    )
    for col_sql in (
        "ALTER TABLE claims ADD COLUMN claim_type TEXT DEFAULT 'inpatient'",
        "ALTER TABLE claims ADD COLUMN network INTEGER DEFAULT 1",
    ):
        try:
            cur.execute(col_sql)
        except sqlite3.OperationalError:
            pass
    conn.commit()
    conn.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def upsert_claim(claim_id: str, **kwargs: Any) -> None:
    conn = get_conn()
    cur = conn.cursor()
    existing = cur.execute("SELECT claim_id FROM claims WHERE claim_id = ?", (claim_id,)).fetchone()
    ts = now_iso()
    if not existing:
        cols = ["claim_id", "created_at", "updated_at"] + list(kwargs.keys())
        vals = [claim_id, ts, ts] + list(kwargs.values())
        placeholders = ",".join(["?"] * len(cols))
        cur.execute(f"INSERT INTO claims ({','.join(cols)}) VALUES ({placeholders})", vals)
    else:
        if kwargs:
            sets = ", ".join([f"{k} = ?" for k in kwargs.keys()] + ["updated_at = ?"])
            vals = list(kwargs.values()) + [ts, claim_id]
            cur.execute(f"UPDATE claims SET {sets} WHERE claim_id = ?", vals)
    conn.commit()
    conn.close()


def get_claim(claim_id: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    row = conn.execute("SELECT * FROM claims WHERE claim_id = ?", (claim_id,)).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    for k in ("fields_json", "line_items_json", "fraud_flags_json", "citations_json", "pages_json", "policy_json"):
        if d.get(k):
            d[k[:-5]] = json.loads(d[k])
        else:
            d[k[:-5]] = None
    return d


def list_claims() -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM claims ORDER BY created_at DESC").fetchall()
    conn.close()
    res = []
    for r in rows:
        d = dict(r)
        for k in ("fields_json", "fraud_flags_json"):
            d[k[:-5]] = json.loads(d[k]) if d.get(k) else None
        res.append(d)
    return res


def add_audit(claim_id: str, actor: str, action: str, details: Dict[str, Any]) -> None:
    conn = get_conn()
    conn.execute(
        "INSERT INTO audit_log (claim_id, actor, action, details_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (claim_id, actor, action, json.dumps(details), now_iso()),
    )
    for col_sql in (
        "ALTER TABLE claims ADD COLUMN claim_type TEXT DEFAULT 'inpatient'",
        "ALTER TABLE claims ADD COLUMN network INTEGER DEFAULT 1",
    ):
        try:
            cur.execute(col_sql)
        except sqlite3.OperationalError:
            pass
    conn.commit()
    conn.close()


def list_audit(claim_id: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_conn()
    if claim_id:
        rows = conn.execute("SELECT * FROM audit_log WHERE claim_id = ? ORDER BY id DESC", (claim_id,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 200").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def register_bill_hash(file_hash: str, claim_id: str, filename: str) -> List[str]:
    """Registers a bill hash and returns any OTHER claim_ids that already have this exact hash."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT claim_id FROM bill_hashes WHERE file_hash = ? AND claim_id != ?",
        (file_hash, claim_id),
    ).fetchall()
    dups = [r["claim_id"] for r in rows]
    conn.execute(
        "INSERT OR IGNORE INTO bill_hashes (file_hash, claim_id, filename, created_at) VALUES (?, ?, ?, ?)",
        (file_hash, claim_id, filename, now_iso()),
    )
    for col_sql in (
        "ALTER TABLE claims ADD COLUMN claim_type TEXT DEFAULT 'inpatient'",
        "ALTER TABLE claims ADD COLUMN network INTEGER DEFAULT 1",
    ):
        try:
            cur.execute(col_sql)
        except sqlite3.OperationalError:
            pass
    conn.commit()
    conn.close()
    return dups
