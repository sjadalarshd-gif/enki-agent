import json
import sqlite3
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from config import DB_PATH, TIMEZONE

TZ = ZoneInfo(TIMEZONE)


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


class EnkiDB:
    def __init__(self, db_path=DB_PATH):
        self.db_path = str(db_path)
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL DEFAULT 'general',
                    key TEXT NOT NULL UNIQUE,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS monitors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    kind TEXT NOT NULL, -- 'reminder' | 'web_watch' | 'recurring_task'
                    name TEXT NOT NULL,
                    target TEXT NOT NULL, -- URL or prompt or reminder text
                    rule TEXT DEFAULT '', -- condition e.g. 'price < 500'
                    interval_minutes INTEGER DEFAULT 0,
                    next_run_at TEXT NOT NULL,
                    last_value TEXT DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    action_summary TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', -- 'pending' | 'approved' | 'rejected'
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    # --- Conversation history ---
    def add_message(self, chat_id: int, role: str, content: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO messages (chat_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                (chat_id, role, content[:16000], now_iso()),
            )
            # Keep last 60 messages per chat
            conn.execute(
                """
                DELETE FROM messages WHERE chat_id = ? AND id NOT IN (
                    SELECT id FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT 60
                )
                """,
                (chat_id, chat_id),
            )

    def get_recent_messages(self, chat_id: int, limit: int = 16) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT role, content, created_at FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
                (chat_id, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def clear_messages(self, chat_id: int) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))

    # --- Long-term memory ---
    def save_memory(self, key: str, value: str, category: str = "general") -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO memories (category, key, value, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    category = excluded.category,
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (category.strip() or "general", key.strip(), value.strip(), now_iso()),
            )

    def delete_memory(self, key: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM memories WHERE key = ?", (key.strip(),))
            return cur.rowcount > 0

    def list_memories(self, query: str = "") -> list[dict[str, Any]]:
        with self._conn() as conn:
            if query.strip():
                like = f"%{query.strip()}%"
                rows = conn.execute(
                    "SELECT id, category, key, value, updated_at FROM memories WHERE key LIKE ? OR value LIKE ? OR category LIKE ? ORDER BY updated_at DESC LIMIT 40",
                    (like, like, like),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, category, key, value, updated_at FROM memories ORDER BY updated_at DESC LIMIT 40"
                ).fetchall()
        return [dict(r) for r in rows]

    # --- Monitors & Reminders ---
    def add_monitor(
        self,
        chat_id: int,
        kind: str,
        name: str,
        target: str,
        next_run_at: str,
        rule: str = "",
        interval_minutes: int = 0,
    ) -> int:
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO monitors (chat_id, kind, name, target, rule, interval_minutes, next_run_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (chat_id, kind, name, target, rule, interval_minutes, next_run_at, now_iso()),
            )
            return int(cur.lastrowid)

    def list_monitors(self, chat_id: int | None = None, active_only: bool = True) -> list[dict[str, Any]]:
        q = "SELECT * FROM monitors WHERE 1=1"
        params: list[Any] = []
        if chat_id is not None:
            q += " AND chat_id = ?"
            params.append(chat_id)
        if active_only:
            q += " AND active = 1"
        q += " ORDER BY id DESC"
        with self._conn() as conn:
            rows = conn.execute(q, params).fetchall()
        return [dict(r) for r in rows]

    def get_due_monitors(self, current_iso: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM monitors WHERE active = 1 AND next_run_at <= ? ORDER BY next_run_at ASC",
                (current_iso,),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_monitor_after_run(
        self,
        monitor_id: int,
        next_run_at: str | None = None,
        last_value: str | None = None,
        deactivate: bool = False,
    ) -> None:
        with self._conn() as conn:
            if deactivate:
                conn.execute("UPDATE monitors SET active = 0 WHERE id = ?", (monitor_id,))
            else:
                conn.execute(
                    "UPDATE monitors SET next_run_at = COALESCE(?, next_run_at), last_value = COALESCE(?, last_value) WHERE id = ?",
                    (next_run_at, last_value, monitor_id),
                )

    def remove_monitor(self, monitor_id: int, chat_id: int | None = None) -> bool:
        with self._conn() as conn:
            if chat_id is not None:
                cur = conn.execute(
                    "UPDATE monitors SET active = 0 WHERE id = ? AND chat_id = ?",
                    (monitor_id, chat_id),
                )
            else:
                cur = conn.execute("UPDATE monitors SET active = 0 WHERE id = ?", (monitor_id,))
            return cur.rowcount > 0

    # --- Approvals ---
    def create_approval(self, approval_id: str, chat_id: int, summary: str, payload: dict[str, Any]) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO approvals (id, chat_id, action_summary, payload_json, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
                (approval_id, chat_id, summary, json.dumps(payload, ensure_ascii=False), now_iso()),
            )

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["payload"] = json.loads(d["payload_json"])
        return d

    def resolve_approval(self, approval_id: str, status: str) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE approvals SET status = ? WHERE id = ?", (status, approval_id))

    # --- Settings (Key-Value & JSON persistence) ---
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, now_iso()),
            )

    def get_json_setting(self, key: str, default: Any = None) -> Any:
        raw = self.get_setting(key)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except Exception:
            return default

    def set_json_setting(self, key: str, value: Any) -> None:
        self.set_setting(key, json.dumps(value, ensure_ascii=False))


db = EnkiDB()
