import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe


def _now() -> datetime:
    return datetime.now(UTC)


class Repository:
    def __init__(self, path: Path):
        self.path = path

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS processed_messages (
                    message_id TEXT PRIMARY KEY,
                    sender_id TEXT NOT NULL,
                    processed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS executions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT NOT NULL,
                    sender_id TEXT NOT NULL,
                    argv_json TEXT NOT NULL,
                    exit_code INTEGER NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    token TEXT PRIMARY KEY,
                    sender_id TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    argv_json TEXT NOT NULL,
                    action TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used_at TEXT
                );
                CREATE TABLE IF NOT EXISTS codex_sessions (
                    chat_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL UNIQUE,
                    turn_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS user_chats (
                    user_id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS processed_menu_events (
                    event_id TEXT PRIMARY KEY,
                    operator_id TEXT NOT NULL,
                    processed_at TEXT NOT NULL
                );
                """
            )

    def claim_message(self, message_id: str, sender_id: str) -> bool:
        try:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO processed_messages VALUES (?, ?, ?)",
                    (message_id, sender_id, _now().isoformat()),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def claim_menu_event(self, event_id: str, operator_id: str) -> bool:
        try:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO processed_menu_events VALUES (?, ?, ?)",
                    (event_id, operator_id, _now().isoformat()),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def save_user_chat(self, user_id: str, chat_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO user_chats (user_id, chat_id, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    chat_id = excluded.chat_id,
                    updated_at = excluded.updated_at""",
                (user_id, chat_id, _now().isoformat()),
            )

    def get_user_chat(self, user_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT chat_id FROM user_chats WHERE user_id = ?", (user_id,)
            ).fetchone()
        return str(row[0]) if row else None

    def record_execution(
        self,
        message_id: str,
        sender_id: str,
        argv: tuple[str, ...],
        exit_code: int,
        duration_ms: int,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO executions
                (message_id, sender_id, argv_json, exit_code, duration_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    message_id,
                    sender_id,
                    json.dumps(argv),
                    exit_code,
                    duration_ms,
                    _now().isoformat(),
                ),
            )

    def create_approval(
        self,
        sender_id: str,
        message_id: str,
        argv: tuple[str, ...],
        action: str,
        ttl_seconds: int,
    ) -> str:
        token = token_urlsafe(6).replace("-", "").replace("_", "")[:8]
        expires_at = _now() + timedelta(seconds=ttl_seconds)
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO approvals
                (token, sender_id, message_id, argv_json, action, expires_at, used_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL)""",
                (token, sender_id, message_id, json.dumps(argv), action, expires_at.isoformat()),
            )
        return token

    def consume_approval(self, token: str, sender_id: str) -> tuple[str, ...] | None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT argv_json, expires_at FROM approvals
                WHERE token = ? AND sender_id = ? AND used_at IS NULL""",
                (token, sender_id),
            ).fetchone()
            if row is None or datetime.fromisoformat(row[1]) <= _now():
                return None
            connection.execute(
                "UPDATE approvals SET used_at = ? WHERE token = ?", (_now().isoformat(), token)
            )
        return tuple(json.loads(row[0]))

    def stats(self) -> dict[str, int]:
        with self._connect() as connection:
            messages = connection.execute("SELECT COUNT(*) FROM processed_messages").fetchone()[0]
            executions = connection.execute("SELECT COUNT(*) FROM executions").fetchone()[0]
            sessions = connection.execute("SELECT COUNT(*) FROM codex_sessions").fetchone()[0]
        return {
            "processed_messages": messages,
            "executions": executions,
            "codex_sessions": sessions,
        }

    def get_codex_thread(self, chat_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT thread_id FROM codex_sessions WHERE chat_id = ?", (chat_id,)
            ).fetchone()
        return str(row[0]) if row else None

    def save_codex_thread(self, chat_id: str, thread_id: str) -> None:
        now = _now().isoformat()
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO codex_sessions
                (chat_id, thread_id, turn_count, created_at, updated_at)
                VALUES (?, ?, 0, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    thread_id = excluded.thread_id,
                    turn_count = 0,
                    updated_at = excluded.updated_at""",
                (chat_id, thread_id, now, now),
            )

    def record_codex_turn(self, chat_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE codex_sessions
                SET turn_count = turn_count + 1, updated_at = ?
                WHERE chat_id = ?""",
                (_now().isoformat(), chat_id),
            )

    def delete_codex_thread(self, chat_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT thread_id FROM codex_sessions WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            connection.execute("DELETE FROM codex_sessions WHERE chat_id = ?", (chat_id,))
        return str(row[0]) if row else None

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.execute("PRAGMA journal_mode=WAL")
        return connection
