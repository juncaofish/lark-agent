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
