"""
dao.py — Data Access Object layer

Handles all persistence for the Procurement system using SQLite.
The rest of the application (backend.py) never touches the DB directly.

Tables:
  requests        — one row per procurement request
  order_lines     — N rows per request, foreign-keyed to requests
  status_history  — one row per status change, foreign-keyed to requests
  documents       — one row per uploaded PDF, foreign-keyed to requests

Public API (used by backend.py):
  dao = RequestDAO()
  req_id = dao.create_request(data, lines)
  reqs   = dao.list_requests()
  req    = dao.get_request(req_id)
  req    = dao.add_status_update(req_id, new_status)
  dao.save_document(req_id, file_metadata, extracted_json)
"""

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

_DDL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS requests (
    id                        TEXT PRIMARY KEY,
    requestor_name            TEXT NOT NULL,
    department                TEXT NOT NULL DEFAULT '',
    title                     TEXT NOT NULL,
    vendor_name               TEXT NOT NULL,
    vat_id                    TEXT NOT NULL DEFAULT '',
    suggested_commodity_group TEXT NOT NULL DEFAULT '',
    total_cost                REAL NOT NULL,
    doc_ref                   TEXT,
    status                    TEXT NOT NULL DEFAULT 'Open',
    created_at                TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_lines (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  TEXT    NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    description TEXT    NOT NULL,
    unit_price  REAL    NOT NULL DEFAULT 0.0,
    quantity    REAL    NOT NULL DEFAULT 1.0,
    unit        TEXT    NOT NULL DEFAULT '',
    total_price REAL    NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS status_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT    NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
    status     TEXT    NOT NULL,
    timestamp  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id     TEXT    NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
    filename       TEXT    NOT NULL,
    extracted_json TEXT,
    created_at     TEXT    NOT NULL
);
"""


class RequestDAO:
    """SQLite-backed persistence for procurement requests."""

    def __init__(self, db_path: str | None = None) -> None:
        if db_path is None:
            db_path = str(Path(__file__).parent / "procurement.db")
        self._db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(_DDL)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _row_to_line(row: sqlite3.Row) -> dict:
        return {
            "description": row["description"],
            "unit_price":  row["unit_price"],
            "quantity":    row["quantity"],
            "unit":        row["unit"],
            "total_price": row["total_price"],
        }

    @staticmethod
    def _row_to_history(row: sqlite3.Row) -> dict:
        return {"status": row["status"], "timestamp": row["timestamp"]}

    def _build_dict(
        self,
        req_row: sqlite3.Row,
        lines: list,
        history: list,
    ) -> dict:
        return {
            "id":                        req_row["id"],
            "requestor_name":            req_row["requestor_name"],
            "department":                req_row["department"],
            "title":                     req_row["title"],
            "vendor_name":               req_row["vendor_name"],
            "vat_id":                    req_row["vat_id"],
            "suggested_commodity_group": req_row["suggested_commodity_group"],
            "total_cost":                req_row["total_cost"],
            "doc_ref":                   req_row["doc_ref"],
            "status":                    req_row["status"],
            "created_at":                req_row["created_at"],
            "order_lines":               [self._row_to_line(r)    for r in lines],
            "status_history":            [self._row_to_history(r) for r in history],
        }

    # ── Public API ────────────────────────────────────────────────────────────

    def create_request(self, data: dict, lines: list[dict]) -> str:
        """Persist a new request + order lines. Returns the new UUID."""
        req_id = str(uuid.uuid4())
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO requests
                   (id, requestor_name, department, title, vendor_name, vat_id,
                    suggested_commodity_group, total_cost, doc_ref, status, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,'Open',?)""",
                (
                    req_id,
                    data["requestor_name"],
                    data.get("department", ""),
                    data["title"],
                    data["vendor_name"],
                    data.get("vat_id", ""),
                    data.get("suggested_commodity_group", ""),
                    data["total_cost"],
                    data.get("doc_ref"),
                    now,
                ),
            )
            for pos, line in enumerate(lines, 1):
                conn.execute(
                    """INSERT INTO order_lines
                       (request_id, position, description, unit_price, quantity, unit, total_price)
                       VALUES (?,?,?,?,?,?,?)""",
                    (
                        req_id, pos,
                        line["description"],
                        float(line.get("unit_price", 0)),
                        float(line.get("quantity", 1)),
                        line.get("unit", ""),
                        float(line.get("total_price", 0)),
                    ),
                )
            conn.execute(
                "INSERT INTO status_history (request_id, status, timestamp) VALUES (?, 'Open', ?)",
                (req_id, now),
            )
        return req_id

    def list_requests(self) -> list[dict]:
        """Summary list for the overview page (order_lines lazy-loaded on detail)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM requests ORDER BY created_at DESC"
            ).fetchall()
        return [
            {
                "id":                        r["id"],
                "requestor_name":            r["requestor_name"],
                "department":                r["department"],
                "title":                     r["title"],
                "vendor_name":               r["vendor_name"],
                "vat_id":                    r["vat_id"],
                "suggested_commodity_group": r["suggested_commodity_group"],
                "total_cost":                r["total_cost"],
                "doc_ref":                   r["doc_ref"],
                "status":                    r["status"],
                "created_at":                r["created_at"],
                "order_lines":               [],
                "status_history":            [],
            }
            for r in rows
        ]

    def get_request(self, req_id: str) -> dict | None:
        """Full request dict including order_lines and status_history, or None."""
        with self._connect() as conn:
            req_row = conn.execute(
                "SELECT * FROM requests WHERE id = ?", (req_id,)
            ).fetchone()
            if req_row is None:
                return None
            lines = conn.execute(
                "SELECT * FROM order_lines WHERE request_id = ? ORDER BY position",
                (req_id,),
            ).fetchall()
            history = conn.execute(
                "SELECT * FROM status_history WHERE request_id = ? ORDER BY timestamp",
                (req_id,),
            ).fetchall()
        return self._build_dict(req_row, lines, history)

    def add_status_update(self, req_id: str, new_status: str) -> dict | None:
        """Update status, log to history. Returns updated full dict or None if not found."""
        now = self._now()
        with self._connect() as conn:
            n = conn.execute(
                "UPDATE requests SET status = ? WHERE id = ?", (new_status, req_id)
            ).rowcount
            if n == 0:
                return None
            conn.execute(
                "INSERT INTO status_history (request_id, status, timestamp) VALUES (?,?,?)",
                (req_id, new_status, now),
            )
        return self.get_request(req_id)

    def save_document(
        self, req_id: str, file_metadata: dict, extracted_json: dict
    ) -> None:
        """Store PDF filename and full extraction result for audit/debug."""
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO documents (request_id, filename, extracted_json, created_at)
                   VALUES (?,?,?,?)""",
                (
                    req_id,
                    file_metadata.get("filename", ""),
                    json.dumps(extracted_json, ensure_ascii=False),
                    now,
                ),
            )
