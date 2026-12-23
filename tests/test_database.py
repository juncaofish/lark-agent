from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.database import Repository


def test_message_deduplication(tmp_path: Path) -> None:
    repository = Repository(tmp_path / "gateway.db")
    repository.initialize()
    assert repository.claim_message("om_1", "ou_1") is True
    assert repository.claim_message("om_1", "ou_1") is False


def test_approval_is_single_use_and_sender_bound(tmp_path: Path) -> None:
    repository = Repository(tmp_path / "gateway.db")
    repository.initialize()
    token = repository.create_approval("ou_1", "om_1", ("drive", "+delete"), "delete", 600)
    assert repository.consume_approval(token, "ou_2") is None
    assert repository.consume_approval(token, "ou_1") == ("drive", "+delete")
    assert repository.consume_approval(token, "ou_1") is None


def test_codex_thread_is_persisted_per_chat(tmp_path: Path) -> None:
    repository = Repository(tmp_path / "gateway.db")
    repository.initialize()

    repository.save_codex_thread("oc_1", "thread_1")
    repository.record_codex_turn("oc_1")

    assert repository.get_codex_thread("oc_1") == "thread_1"
    assert repository.get_codex_thread("oc_2") is None
    assert repository.delete_codex_thread("oc_1") == "thread_1"
    assert repository.get_codex_thread("oc_1") is None


def test_user_chat_mapping_and_menu_deduplication(tmp_path: Path) -> None:
    repository = Repository(tmp_path / "gateway.db")
    repository.initialize()

    repository.save_user_chat("ou_1", "oc_1")
    repository.save_user_chat("ou_1", "oc_2")

    assert repository.get_user_chat("ou_1") == "oc_2"
    assert repository.claim_menu_event("evt_1", "ou_1") is True
    assert repository.claim_menu_event("evt_1", "ou_1") is False


def test_conversation_messages_are_stored_and_memory_is_searchable(tmp_path: Path) -> None:
    repository = Repository(tmp_path / "gateway.db")
    repository.initialize()
    repository.record_conversation_message("om_1", "oc_1", "ou_1", "user", "讨论项目部署")
    repository.record_conversation_message("reply_1", "oc_1", "ou_1", "assistant", "部署方案已确定")
    start = datetime.now(UTC) - timedelta(minutes=1)
    end = datetime.now(UTC) + timedelta(minutes=1)

    messages = repository.get_conversation_messages("ou_1", start, end)
    repository.save_memory_document(
        "2026-09-10", "ou_1", "project-deployment", "项目部署", "2026-09-10/project-deployment.md",
        "# 项目部署\n\n方案已确定",
    )

    assert [item["role"] for item in messages] == ["user", "assistant"]
    assert repository.search_memory_documents("ou_1", "部署") == [
        (
            "2026-09-10", "project-deployment", "项目部署", "2026-09-10/project-deployment.md",
            "# 项目部署\n\n方案已确定",
        )
    ]
    assert repository.search_memory_documents("ou_other", "部署") == []


def test_memory_search_uses_chinese_segmentation_and_bm25_order(tmp_path: Path) -> None:
    repository = Repository(tmp_path / "gateway.db")
    repository.initialize()
    repository.save_memory_document(
        "2026-09-08", "ou_1", "deployment", "部署", "08.md", "项目部署方案和项目上线记录"
    )
    repository.save_memory_document(
        "2026-09-09", "ou_1", "travel", "出行", "09.md", "天气和周末出行安排"
    )
    repository.save_memory_document(
        "2026-09-10", "ou_1", "deployment", "部署", "10.md", "项目部署方案已确定"
    )

    matches = repository.search_memory_documents("ou_1", "项目部署方案")

    assert {item[0] for item in matches} == {"2026-09-10", "2026-09-08"}


def test_memory_search_does_not_require_natural_language_filler_terms(tmp_path: Path) -> None:
    repository = Repository(tmp_path / "gateway.db")
    repository.initialize()
    repository.save_memory_document(
        "2026-09-10",
        "ou_1",
        "deployment",
        "项目部署",
        "deployment.md",
        "项目部署方案已确定",
    )

    matches = repository.search_memory_documents("ou_1", "帮我看看之前的项目部署方案")

    assert [item[1] for item in matches] == ["deployment"]


def test_migrates_legacy_conversation_messages_chat_type_from_user_chats(
    tmp_path: Path,
) -> None:
    import sqlite3

    db_path = tmp_path / "legacy.db"
    now = datetime.now(UTC).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE user_chats (
                user_id TEXT PRIMARY KEY,
                chat_id TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE conversation_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                sender_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute("INSERT INTO user_chats VALUES (?, ?, ?)", ("ou_1", "oc_p2p", now))
        conn.execute(
            "INSERT INTO conversation_messages "
            "(message_id, chat_id, sender_id, role, content, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("m1", "oc_p2p", "ou_1", "user", "私聊内容", now),
        )
        conn.execute(
            "INSERT INTO conversation_messages "
            "(message_id, chat_id, sender_id, role, content, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("m2", "oc_grp_1", "ou_1", "user", "群聊内容", now),
        )

    repository = Repository(db_path)
    repository.initialize()
    start = datetime.now(UTC) - timedelta(minutes=1)
    end = datetime.now(UTC) + timedelta(minutes=1)

    p2p_msgs = repository.get_conversation_messages("ou_1", start, end, chat_type="p2p")
    assert [m["content"] for m in p2p_msgs] == ["私聊内容"]
    assert repository.list_active_group_chats(frozenset({"ou_1"}), start, end) == [
        "oc_grp_1"
    ]
    grp_msgs = repository.get_group_conversation_messages("oc_grp_1", start, end)
    assert [m["content"] for m in grp_msgs] == ["群聊内容"]
