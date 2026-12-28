import json
import logging
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from app.config import get_settings

logger = logging.getLogger(__name__)


class DatabaseManager:
    """Thread-safe SQLite persistence for enquiries, conversations, agent traces, escalations, and email logs."""

    def __init__(self, db_path: Optional[Path] = None):
        self._lock = threading.Lock()
        self._override_path = db_path
        self._initialized_path: Optional[Path] = None

    @property
    def db_path(self) -> Path:
        if self._override_path is not None:
            return Path(self._override_path)
        return get_settings().resolve_path(get_settings().SQLITE_DB_PATH)

    def _connect(self) -> sqlite3.Connection:
        path = self.db_path
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15.0)
        conn.row_factory = sqlite3.Row
        # Concurrent first opens can race while enabling WAL. Existing WAL databases
        # need no mode change on every connection.
        for attempt in range(5):
            try:
                if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                    conn.execute("PRAGMA journal_mode=WAL;")
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 4:
                    conn.close()
                    raise
                time.sleep(0.05 * (attempt + 1))
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def ensure_initialized(self):
        current_path = self.db_path
        if self._initialized_path == current_path and current_path.exists():
            return

        with self._lock:
            with self._connect() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS enquiries (
                        enquiry_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        user_name TEXT NOT NULL,
                        user_email TEXT NOT NULL,
                        raw_message TEXT NOT NULL,
                        category TEXT NOT NULL,
                        secondary_category TEXT,
                        priority TEXT NOT NULL,
                        sentiment TEXT NOT NULL,
                        confidence REAL NOT NULL,
                        reasoning TEXT NOT NULL,
                        subject TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'Open',
                        routed_to TEXT NOT NULL DEFAULT 'Pending',
                        human_escalation_required INTEGER NOT NULL DEFAULT 0,
                        escalation_reason TEXT,
                        execution_mode TEXT NOT NULL DEFAULT 'gemini_agent',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_enquiries_email ON enquiries(user_email);
                    CREATE INDEX IF NOT EXISTS idx_enquiries_session ON enquiries(session_id);

                    CREATE TABLE IF NOT EXISTS conversation_messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT NOT NULL,
                        role TEXT NOT NULL,
                        content TEXT NOT NULL,
                        enquiry_id TEXT,
                        created_at TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_messages_session ON conversation_messages(session_id);

                    CREATE TABLE IF NOT EXISTS chat_requests (
                        request_id TEXT PRIMARY KEY,
                        fingerprint TEXT NOT NULL,
                        enquiry_id TEXT NOT NULL,
                        state TEXT NOT NULL,
                        response_json TEXT
                    );

                    CREATE TABLE IF NOT EXISTS agent_traces (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        enquiry_id TEXT NOT NULL,
                        step_index INTEGER NOT NULL,
                        tool_name TEXT NOT NULL,
                        tool_args_json TEXT NOT NULL,
                        tool_output_json TEXT NOT NULL,
                        status TEXT NOT NULL,
                        decision_summary TEXT NOT NULL,
                        duration_ms REAL NOT NULL DEFAULT 0.0,
                        created_at TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_traces_enquiry ON agent_traces(enquiry_id);

                    CREATE TABLE IF NOT EXISTS escalations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        enquiry_id TEXT UNIQUE NOT NULL,
                        user_name TEXT NOT NULL,
                        user_email TEXT NOT NULL,
                        category TEXT NOT NULL,
                        priority TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'Pending Review',
                        reviewer_notes TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        resolved_at TEXT
                    );

                    CREATE TABLE IF NOT EXISTS email_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        enquiry_id TEXT NOT NULL,
                        recipient TEXT NOT NULL,
                        department TEXT NOT NULL,
                        subject TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    """
                )
                conn.commit()
            self._initialized_path = current_path

    def claim_chat_request(self, request_id: str, fingerprint: str, enquiry_id: str):
        """Claim a submission once. A failed submission with a saved ticket cannot be rerun."""
        self.ensure_initialized()
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM chat_requests WHERE request_id = ?", (request_id,)).fetchone()
            if row is None:
                if conn.execute("SELECT 1 FROM enquiries WHERE enquiry_id = ?", (enquiry_id,)).fetchone():
                    return {"state": "collision"}
                conn.execute("INSERT INTO chat_requests VALUES (?, ?, ?, 'running', NULL)",
                             (request_id, fingerprint, enquiry_id))
                return {"state": "claimed", "enquiry_id": enquiry_id}
            if row["fingerprint"] != fingerprint:
                return {"state": "conflict"}
            if row["state"] == "complete":
                return {"state": "complete", "response_json": row["response_json"]}
            if row["state"] == "running":
                saved = conn.execute("SELECT 1 FROM enquiries WHERE enquiry_id = ?", (row["enquiry_id"],)).fetchone()
                if saved:
                    return {"state": "saved", "enquiry_id": row["enquiry_id"]}
                return {"state": "running", "enquiry_id": row["enquiry_id"]}
            saved = conn.execute("SELECT 1 FROM enquiries WHERE enquiry_id = ?", (row["enquiry_id"],)).fetchone()
            if saved:
                return {"state": "saved", "enquiry_id": row["enquiry_id"]}
            conn.execute("UPDATE chat_requests SET state = 'running' WHERE request_id = ?", (request_id,))
            return {"state": "claimed", "enquiry_id": row["enquiry_id"]}

    def finish_chat_request(self, request_id: str, response_json: Optional[str] = None):
        self.ensure_initialized()
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE chat_requests SET state = ?, response_json = ? WHERE request_id = ?",
                         ("complete" if response_json is not None else "failed", response_json, request_id))

    def upsert_enquiry(
        self,
        enquiry_id: str,
        session_id: str,
        user_name: str,
        user_email: str,
        raw_message: str,
        category: str,
        secondary_category: Optional[str],
        priority: str,
        sentiment: str,
        confidence: float,
        reasoning: str,
        subject: str,
        status: str = "Open",
        routed_to: str = "Pending",
        human_escalation_required: bool = False,
        escalation_reason: Optional[str] = None,
        execution_mode: str = "gemini_agent",
        created_at: Optional[str] = None,
        create_only: bool = False,
    ) -> Dict[str, Any]:
        self.ensure_initialized()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        created = created_at or now
        with self._lock:
            with self._connect() as conn:
                statement = """
                    INSERT INTO enquiries (
                        enquiry_id, session_id, user_name, user_email, raw_message,
                        category, secondary_category, priority, sentiment, confidence,
                        reasoning, subject, status, routed_to, human_escalation_required,
                        escalation_reason, execution_mode, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(enquiry_id) DO UPDATE SET
                        category=excluded.category,
                        secondary_category=excluded.secondary_category,
                        priority=excluded.priority,
                        sentiment=excluded.sentiment,
                        confidence=excluded.confidence,
                        reasoning=excluded.reasoning,
                        subject=excluded.subject,
                        status=excluded.status,
                        routed_to=excluded.routed_to,
                        human_escalation_required=excluded.human_escalation_required,
                        escalation_reason=COALESCE(excluded.escalation_reason, enquiries.escalation_reason),
                        execution_mode=excluded.execution_mode,
                        updated_at=excluded.updated_at
                    """
                if create_only:
                    statement = statement.split("ON CONFLICT(enquiry_id)", 1)[0]
                conn.execute(
                    statement,
                    (
                        enquiry_id,
                        session_id,
                        user_name,
                        user_email,
                        raw_message,
                        category,
                        secondary_category,
                        priority,
                        sentiment,
                        float(confidence),
                        reasoning,
                        subject,
                        status,
                        routed_to,
                        1 if human_escalation_required else 0,
                        escalation_reason,
                        execution_mode,
                        created,
                        now,
                    ),
                )
                conn.commit()
        return self.get_enquiry(enquiry_id) or {}

    def get_enquiry(self, enquiry_id: str) -> Optional[Dict[str, Any]]:
        self.ensure_initialized()
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM enquiries WHERE enquiry_id = ?", (enquiry_id,)
                ).fetchone()
        return self._row_to_enquiry(row) if row else None

    def list_enquiries(
        self,
        limit: int = 100,
        category: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        self.ensure_initialized()
        clauses = []
        params: List[Any] = []
        if category:
            clauses.append("category = ?")
            params.append(category)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if search and search.strip():
            term = search.strip().casefold()
            clauses.append(
                "(instr(casefold(enquiry_id), ?) > 0 OR instr(casefold(user_name), ?) > 0 "
                "OR instr(casefold(user_email), ?) > 0 OR instr(casefold(raw_message), ?) > 0)"
            )
            params.extend([term, term, term, term])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM enquiries {where_sql} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        with self._lock:
            with self._connect() as conn:
                if search and search.strip():
                    conn.create_function("casefold", 1, lambda value: (value or "").casefold(), deterministic=True)
                rows = conn.execute(sql, params).fetchall()
        return [self._row_to_enquiry(r) for r in rows]

    def lookup_customer_history(
        self,
        user_email: Optional[str] = None,
        enquiry_id: Optional[str] = None,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        self.ensure_initialized()
        with self._lock:
            with self._connect() as conn:
                if enquiry_id:
                    rows = conn.execute(
                        "SELECT * FROM enquiries WHERE enquiry_id = ? LIMIT ?",
                        (enquiry_id.strip(), limit),
                    ).fetchall()
                elif user_email:
                    rows = conn.execute(
                        "SELECT * FROM enquiries WHERE LOWER(user_email) = LOWER(?) ORDER BY created_at DESC, rowid DESC LIMIT ?",
                        (user_email.strip(), limit),
                    ).fetchall()
                else:
                    rows = []
        return [self._row_to_enquiry(r) for r in rows]

    def update_enquiry_routing(self, enquiry_id: str, routed_to: str):
        self.ensure_initialized()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE enquiries SET routed_to = ?, updated_at = ? WHERE enquiry_id = ?",
                    (routed_to, now, enquiry_id),
                )
                conn.commit()

    def update_enquiry_status(self, enquiry_id: str, status: str) -> Optional[Dict[str, Any]]:
        self.ensure_initialized()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE enquiries SET status = ?, updated_at = ? WHERE enquiry_id = ?",
                    (status, now, enquiry_id),
                )
                conn.commit()
        return self.get_enquiry(enquiry_id)

    def update_enquiry_execution_mode(self, enquiry_id: str, execution_mode: str):
        self.ensure_initialized()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE enquiries SET execution_mode = ?, updated_at = ? WHERE enquiry_id = ?",
                    (execution_mode, now, enquiry_id),
                )
                conn.commit()

    def create_escalation(
        self,
        enquiry_id: str,
        user_name: str,
        user_email: str,
        category: str,
        priority: str,
        reason: str,
    ) -> Dict[str, Any]:
        self.ensure_initialized()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO escalations (
                        enquiry_id, user_name, user_email, category, priority, reason, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'Pending Review', ?)
                    ON CONFLICT(enquiry_id) DO UPDATE SET
                        priority=excluded.priority,
                        reason=excluded.reason,
                        status='Pending Review'
                    """,
                    (enquiry_id, user_name, user_email, category, priority, reason, now),
                )
                conn.execute(
                    """
                    UPDATE enquiries
                    SET human_escalation_required = 1,
                        priority = ?,
                        escalation_reason = ?,
                        status = 'Escalated',
                        updated_at = ?
                    WHERE enquiry_id = ?
                    """,
                    (priority, reason, now, enquiry_id),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM escalations WHERE enquiry_id = ?", (enquiry_id,)
                ).fetchone()
        return dict(row) if row else {}

    def get_escalation(self, enquiry_id: str) -> Optional[Dict[str, Any]]:
        self.ensure_initialized()
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM escalations WHERE enquiry_id = ?", (enquiry_id,)).fetchone()
        return dict(row) if row else None

    def list_escalations(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        self.ensure_initialized()
        with self._lock:
            with self._connect() as conn:
                if status:
                    rows = conn.execute(
                        """
                        SELECT esc.*, enq.raw_message, enq.subject, enq.routed_to, enq.execution_mode
                        FROM escalations esc
                        LEFT JOIN enquiries enq ON esc.enquiry_id = enq.enquiry_id
                        WHERE esc.status = ?
                        ORDER BY esc.created_at DESC, esc.id DESC
                        """,
                        (status,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT esc.*, enq.raw_message, enq.subject, enq.routed_to, enq.execution_mode
                        FROM escalations esc
                        LEFT JOIN enquiries enq ON esc.enquiry_id = enq.enquiry_id
                        ORDER BY esc.created_at DESC, esc.id DESC
                        """
                    ).fetchall()
        return [dict(r) for r in rows]

    def update_escalation(
        self, enquiry_id: str, status: str, reviewer_notes: str = ""
    ) -> Optional[Dict[str, Any]]:
        self.ensure_initialized()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        resolved_at = now if status == "Resolved" else None
        ticket_status = "Resolved" if status == "Resolved" else "In Progress" if status == "Acknowledged" else "Escalated"

        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE escalations
                    SET status = ?, reviewer_notes = ?, resolved_at = COALESCE(?, resolved_at)
                    WHERE enquiry_id = ?
                    """,
                    (status, reviewer_notes, resolved_at, enquiry_id),
                )
                if cur.rowcount == 0:
                    return None
                conn.execute(
                    "UPDATE enquiries SET status = ?, updated_at = ? WHERE enquiry_id = ?",
                    (ticket_status, now, enquiry_id),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM escalations WHERE enquiry_id = ?", (enquiry_id,)
                ).fetchone()
        return dict(row) if row else None

    def add_message(
        self, session_id: str, role: str, content: str, enquiry_id: Optional[str] = None
    ):
        self.ensure_initialized()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO conversation_messages (session_id, role, content, enquiry_id, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (session_id, role, content, enquiry_id, now),
                )
                conn.commit()

    def get_session_messages(self, session_id: str, limit: int = 12) -> List[Dict[str, str]]:
        self.ensure_initialized()
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT role, content, enquiry_id, created_at
                    FROM conversation_messages
                    WHERE session_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (session_id, limit),
                ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def save_agent_traces(self, enquiry_id: str, traces: List[Dict[str, Any]]):
        self.ensure_initialized()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            with self._connect() as conn:
                for t in traces:
                    conn.execute(
                        """
                        INSERT INTO agent_traces (
                            enquiry_id, step_index, tool_name, tool_args_json,
                            tool_output_json, status, decision_summary, duration_ms, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            enquiry_id,
                            int(t.get("step_index", 0)),
                            t.get("tool_name", "unknown"),
                            json.dumps(t.get("tool_args", {}), ensure_ascii=False),
                            json.dumps(t.get("tool_output", {}), ensure_ascii=False),
                            t.get("status", "success"),
                            t.get("decision_summary", ""),
                            float(t.get("duration_ms", 0.0)),
                            now,
                        ),
                    )
                conn.commit()

    def get_agent_traces(self, enquiry_id: str) -> List[Dict[str, Any]]:
        self.ensure_initialized()
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM agent_traces WHERE enquiry_id = ? ORDER BY step_index ASC, id ASC",
                    (enquiry_id,),
                ).fetchall()
        results = []
        for r in rows:
            results.append(
                {
                    "step_index": r["step_index"],
                    "tool_name": r["tool_name"],
                    "tool_args": json.loads(r["tool_args_json"]),
                    "tool_output": json.loads(r["tool_output_json"]),
                    "status": r["status"],
                    "decision_summary": r["decision_summary"],
                    "duration_ms": r["duration_ms"],
                    "created_at": r["created_at"],
                }
            )
        return results

    def log_email(
        self,
        enquiry_id: str,
        recipient: str,
        department: str,
        subject: str,
        mode: str,
        status: str,
    ):
        self.ensure_initialized()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO email_logs (enquiry_id, recipient, department, subject, mode, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (enquiry_id, recipient, department, subject, mode, status, now),
                )
                conn.commit()

    def list_email_logs(self, limit: int = 50) -> List[Dict[str, Any]]:
        self.ensure_initialized()
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM email_logs ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _row_to_enquiry(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["human_escalation_required"] = bool(d.get("human_escalation_required", 0))
        return d


db_manager = DatabaseManager()
