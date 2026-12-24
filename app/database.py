import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe

import jieba

MEMORY_QUERY_STOP_WORDS = frozenset(
    {
        "一个",
        "一下",
        "之前",
        "什么",
        "可以",
        "告诉",
        "帮忙",
        "帮我",
        "怎么",
        "我们",
        "我想",
        "所有",
        "查看",
        "看看",
        "相关",
        "知道",
        "请问",
        "这个",
        "那个",
    }
)
MAX_MEMORY_QUERY_TERMS = 16


def _now() -> datetime:
    return datetime.now(UTC)


def _tokenize(text: str) -> str:
    return " ".join(
        token.strip().lower()
        for token in jieba.lcut_for_search(text)
        if token.strip() and token.strip().isalnum()
    )


def _memory_match_query(text: str) -> str:
    tokens = [
        token.strip().lower()
        for token in jieba.lcut_for_search(text)
        if token.strip().isalnum()
    ]
    meaningful = list(
        dict.fromkeys(
            token
            for token in tokens
            if len(token) > 1 and token not in MEMORY_QUERY_STOP_WORDS
        )
    )
    if not meaningful:
        meaningful = list(
            dict.fromkeys(token for token in tokens if token not in MEMORY_QUERY_STOP_WORDS)
        )
    return " OR ".join(f'"{token}"' for token in meaningful[:MAX_MEMORY_QUERY_TERMS])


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
                CREATE TABLE IF NOT EXISTS agy_sessions (
                    chat_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL UNIQUE,
                    turn_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_model_preferences (
                    chat_id TEXT PRIMARY KEY,
                    backend TEXT NOT NULL,
                    model TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_bridge_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    backend TEXT NOT NULL,
                    user_text TEXT NOT NULL,
                    assistant_text TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_backend_cursors (
                    chat_id TEXT NOT NULL,
                    backend TEXT NOT NULL,
                    last_turn_id INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (chat_id, backend)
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
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    sender_id TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    chat_type TEXT NOT NULL DEFAULT 'p2p'
                );
                CREATE TABLE IF NOT EXISTS memory_documents (
                    memory_date TEXT NOT NULL,
                    sender_id TEXT NOT NULL,
                    topic_slug TEXT NOT NULL DEFAULT 'daily',
                    title TEXT NOT NULL DEFAULT '每日总结',
                    path TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (memory_date, sender_id, topic_slug)
                );
                """
            )
            conv_columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(conversation_messages)")
            }
            if "chat_type" not in conv_columns:
                connection.executescript(
                    """
                    ALTER TABLE conversation_messages
                        ADD COLUMN chat_type TEXT NOT NULL DEFAULT 'p2p';
                    UPDATE conversation_messages
                    SET chat_type = 'group'
                    WHERE EXISTS (
                        SELECT 1 FROM user_chats
                        WHERE user_chats.user_id = conversation_messages.sender_id
                          AND user_chats.chat_id != conversation_messages.chat_id
                    );
                    """
                )
            columns = {
                str(row[1]) for row in connection.execute("PRAGMA table_info(memory_documents)")
            }
            if "topic_slug" not in columns:
                connection.executescript(
                    """
                    ALTER TABLE memory_documents RENAME TO memory_documents_legacy;
                    CREATE TABLE memory_documents (
                        memory_date TEXT NOT NULL,
                        sender_id TEXT NOT NULL,
                        topic_slug TEXT NOT NULL,
                        title TEXT NOT NULL,
                        path TEXT NOT NULL,
                        content TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY (memory_date, sender_id, topic_slug)
                    );
                    INSERT INTO memory_documents
                    (memory_date, sender_id, topic_slug, title, path, content, created_at)
                    SELECT memory_date, sender_id, 'daily', '每日总结',
                        memory_date || '.md', content, created_at
                    FROM memory_documents_legacy;
                    DROP TABLE memory_documents_legacy;
                    """
                )
            connection.execute("DROP TABLE IF EXISTS memory_fts")
            connection.execute(
                """CREATE VIRTUAL TABLE memory_fts USING fts5(
                    memory_date UNINDEXED,
                    sender_id UNINDEXED,
                    topic_slug UNINDEXED,
                    title,
                    content
                )"""
            )
            connection.execute("DELETE FROM memory_fts")
            for row in connection.execute(
                "SELECT memory_date, sender_id, topic_slug, title, content FROM memory_documents"
            ).fetchall():
                connection.execute(
                    """INSERT INTO memory_fts
                    (memory_date, sender_id, topic_slug, title, content) VALUES (?, ?, ?, ?, ?)""",
                    (row[0], row[1], row[2], _tokenize(str(row[3])), _tokenize(str(row[4]))),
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

    def has_execution(self, message_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM executions WHERE message_id = ? LIMIT 1",
                (message_id,),
            ).fetchone()
        return row is not None

    def record_conversation_message(
        self,
        message_id: str,
        chat_id: str,
        sender_id: str,
        role: str,
        content: str,
        chat_type: str = "p2p",
    ) -> None:
        if not content.strip():
            return
        normalized_type = chat_type if chat_type in {"p2p", "group"} else "p2p"
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO conversation_messages
                (message_id, chat_id, sender_id, role, content, created_at, chat_type)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    message_id,
                    chat_id,
                    sender_id,
                    role,
                    content.strip(),
                    _now().isoformat(),
                    normalized_type,
                ),
            )

    def get_conversation_messages(
        self,
        sender_id: str,
        start: datetime,
        end: datetime,
        *,
        chat_type: str = "p2p",
    ) -> list[dict[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT chat_id, role, content, created_at
                FROM conversation_messages
                WHERE sender_id = ? AND chat_type = ? AND created_at >= ? AND created_at < ?
                ORDER BY created_at, id""",
                (sender_id, chat_type, start.isoformat(), end.isoformat()),
            ).fetchall()
        return [
            {
                "chat_id": str(row[0]),
                "role": str(row[1]),
                "content": str(row[2]),
                "created_at": str(row[3]),
            }
            for row in rows
        ]

    def list_active_group_chats(
        self, allowed_senders: frozenset[str], start: datetime, end: datetime
    ) -> list[str]:
        if not allowed_senders:
            return []
        placeholders = ", ".join("?" for _ in allowed_senders)
        params = (*sorted(allowed_senders), start.isoformat(), end.isoformat())
        with self._connect() as connection:
            rows = connection.execute(
                f"""SELECT DISTINCT chat_id
                FROM conversation_messages
                WHERE chat_type = 'group'
                  AND sender_id IN ({placeholders})
                  AND created_at >= ? AND created_at < ?
                ORDER BY chat_id""",
                params,
            ).fetchall()
        return [str(row[0]) for row in rows if row[0]]

    def get_group_conversation_messages(
        self, chat_id: str, start: datetime, end: datetime
    ) -> list[dict[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT chat_id, sender_id, role, content, created_at
                FROM conversation_messages
                WHERE chat_id = ? AND chat_type = 'group'
                  AND created_at >= ? AND created_at < ?
                ORDER BY created_at, id""",
                (chat_id, start.isoformat(), end.isoformat()),
            ).fetchall()
        return [
            {
                "chat_id": str(row[0]),
                "sender_id": str(row[1]),
                "role": str(row[2]),
                "content": str(row[3]),
                "created_at": str(row[4]),
            }
            for row in rows
        ]

    def save_memory_document(
        self,
        memory_date: str,
        sender_id: str,
        topic_slug: str,
        title: str,
        path: str,
        content: str,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO memory_documents
                (memory_date, sender_id, topic_slug, title, path, content, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(memory_date, sender_id, topic_slug) DO UPDATE SET
                    title = excluded.title, path = excluded.path,
                    content = excluded.content, created_at = excluded.created_at""",
                (memory_date, sender_id, topic_slug, title, path, content, _now().isoformat()),
            )
            connection.execute(
                "DELETE FROM memory_fts WHERE memory_date = ? AND sender_id = ? AND topic_slug = ?",
                (memory_date, sender_id, topic_slug),
            )
            connection.execute(
                """INSERT INTO memory_fts
                (memory_date, sender_id, topic_slug, title, content) VALUES (?, ?, ?, ?, ?)""",
                (memory_date, sender_id, topic_slug, _tokenize(title), _tokenize(content)),
            )

    def has_memory_documents(self, memory_date: str, sender_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM memory_documents WHERE memory_date = ? AND sender_id = ? LIMIT 1",
                (memory_date, sender_id),
            ).fetchone()
        return row is not None

    def search_memory_documents(
        self, sender_id: str, query: str, limit: int = 5
    ) -> list[tuple[str, str, str, str, str]]:
        match_query = _memory_match_query(query)
        if not match_query:
            return []
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT memory_fts.memory_date, memory_fts.topic_slug,
                memory_documents.title, memory_documents.path, memory_documents.content
                FROM memory_fts
                JOIN memory_documents USING (memory_date, sender_id, topic_slug)
                WHERE memory_fts MATCH ? AND memory_fts.sender_id = ?
                ORDER BY bm25(memory_fts) LIMIT ?""",
                (match_query, sender_id, limit),
            ).fetchall()
        return [
            (str(memory_date), str(topic_slug), str(title), str(path), str(content))
            for memory_date, topic_slug, title, path, content in rows
        ]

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

    def get_agy_session(self, chat_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT session_id FROM agy_sessions WHERE chat_id = ?", (chat_id,)
            ).fetchone()
        return str(row[0]) if row else None

    def save_agy_session(self, chat_id: str, session_id: str) -> None:
        now = _now().isoformat()
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO agy_sessions
                (chat_id, session_id, turn_count, created_at, updated_at)
                VALUES (?, ?, 0, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    session_id = excluded.session_id,
                    turn_count = 0,
                    updated_at = excluded.updated_at""",
                (chat_id, session_id, now, now),
            )

    def record_agy_turn(self, chat_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE agy_sessions
                SET turn_count = turn_count + 1, updated_at = ?
                WHERE chat_id = ?""",
                (_now().isoformat(), chat_id),
            )

    def delete_agy_session(self, chat_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT session_id FROM agy_sessions WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            connection.execute("DELETE FROM agy_sessions WHERE chat_id = ?", (chat_id,))
        return str(row[0]) if row else None

    def get_chat_model_preference(self, chat_id: str) -> tuple[str, str] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT backend, model FROM chat_model_preferences WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
        if not row:
            return None
        return str(row[0]), str(row[1])

    def save_chat_model_preference(self, chat_id: str, backend: str, model: str) -> None:
        now = _now().isoformat()
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO chat_model_preferences
                (chat_id, backend, model, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    backend = excluded.backend,
                    model = excluded.model,
                    updated_at = excluded.updated_at""",
                (chat_id, backend, model, now),
            )

    def delete_chat_model_preference(self, chat_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM chat_model_preferences WHERE chat_id = ?",
                (chat_id,),
            )
        return cursor.rowcount > 0

    def record_bridge_turn(
        self,
        chat_id: str,
        backend: str,
        user_text: str,
        assistant_text: str,
    ) -> int:
        clean_user = user_text.strip()
        clean_assistant = assistant_text.strip()
        if not clean_user or not clean_assistant:
            return 0
        now = _now().isoformat()
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT INTO chat_bridge_turns
                (chat_id, backend, user_text, assistant_text, created_at)
                VALUES (?, ?, ?, ?, ?)""",
                (chat_id, backend, clean_user, clean_assistant, now),
            )
            turn_id = int(cursor.lastrowid or 0)
            connection.execute(
                """INSERT INTO chat_backend_cursors (chat_id, backend, last_turn_id)
                VALUES (?, ?, ?)
                ON CONFLICT(chat_id, backend) DO UPDATE SET
                    last_turn_id = excluded.last_turn_id""",
                (chat_id, backend, turn_id),
            )
        return turn_id

    def get_unsynced_bridge_turns(
        self,
        chat_id: str,
        target_backend: str,
        *,
        max_turns: int = 6,
        max_chars: int = 5000,
    ) -> list[dict[str, str]]:
        with self._connect() as connection:
            cursor_row = connection.execute(
                """SELECT last_turn_id FROM chat_backend_cursors
                WHERE chat_id = ? AND backend = ?""",
                (chat_id, target_backend),
            ).fetchone()
            last_turn_id = int(cursor_row[0]) if cursor_row else 0
            rows = connection.execute(
                """SELECT id, backend, user_text, assistant_text
                FROM chat_bridge_turns
                WHERE chat_id = ? AND id > ? AND backend != ?
                ORDER BY id DESC
                LIMIT ?""",
                (chat_id, last_turn_id, target_backend, max_turns),
            ).fetchall()
        selected: list[dict[str, str]] = []
        used_chars = 0
        for turn_id, backend, user_text, assistant_text in rows:
            u_str = str(user_text)
            a_str = str(assistant_text)
            if len(u_str) > 1200:
                u_str = u_str[:1200] + "…[已截断]"
            if len(a_str) > 1800:
                a_str = a_str[:1800] + "…[已截断]"
            entry_len = len(u_str) + len(a_str)
            if selected and used_chars + entry_len > max_chars:
                break
            selected.append(
                {
                    "id": str(turn_id),
                    "backend": str(backend),
                    "user_text": u_str,
                    "assistant_text": a_str,
                }
            )
            used_chars += entry_len
        selected.reverse()
        return selected

    def clear_bridge_turns(self, chat_id: str) -> bool:
        with self._connect() as connection:
            c1 = connection.execute(
                "DELETE FROM chat_bridge_turns WHERE chat_id = ?", (chat_id,)
            )
            c2 = connection.execute(
                "DELETE FROM chat_backend_cursors WHERE chat_id = ?", (chat_id,)
            )
        return (c1.rowcount + c2.rowcount) > 0

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.execute("PRAGMA journal_mode=WAL")
        return connection
