from unittest.mock import AsyncMock

from pydantic import SecretStr

from app.config import Settings
from app.services.auto_updater import AutoUpdater, ProcessResult


class FakeFeishu:
    def __init__(self):
        self.messages: list[tuple[str, str, str]] = []

    async def send_text_to_user(self, user_id: str, text: str, event_id: str) -> str:
        self.messages.append((user_id, text, event_id))
        return "oc_1"


def settings(tmp_path) -> Settings:
    return Settings(
        allowed_senders=frozenset({"ou_1"}),
        admin_token=SecretStr("secret"),
        database_path=tmp_path / "gateway.db",
        worker_heartbeat_file=tmp_path / "heartbeat",
        worker_ready_file=tmp_path / "ready",
        auto_update_state_file=tmp_path / "update-state.json",
    )


async def test_no_update_does_not_validate_or_restart(tmp_path, monkeypatch) -> None:
    updater = AutoUpdater(settings(tmp_path))
    updater._write_state({"last_success": "a" * 40})
    monkeypatch.setattr(
        updater,
        "_git_output",
        AsyncMock(side_effect=["a" * 40, "a" * 40]),
    )
    monkeypatch.setattr(updater, "_run_checked", AsyncMock())
    validate = AsyncMock()
    restart = AsyncMock()
    monkeypatch.setattr(updater, "_validate_target", validate)
    monkeypatch.setattr(updater, "_apply_and_restart", restart)

    assert await updater.check_once() is False
    validate.assert_not_awaited()
    restart.assert_not_awaited()


async def test_fast_forward_update_validates_restarts_and_notifies(
    tmp_path, monkeypatch
) -> None:
    updater = AutoUpdater(settings(tmp_path))
    updater._write_state({"last_success": "a" * 40})
    feishu = FakeFeishu()
    updater.feishu = feishu  # type: ignore[assignment]
    monkeypatch.setattr(
        updater,
        "_git_output",
        AsyncMock(side_effect=["a" * 40, "b" * 40, ""]),
    )
    monkeypatch.setattr(updater, "_run_checked", AsyncMock())
    monkeypatch.setattr(
        updater, "_run", AsyncMock(return_value=ProcessResult(0, "", ""))
    )
    validate = AsyncMock()
    restart = AsyncMock()
    monkeypatch.setattr(updater, "_validate_target", validate)
    monkeypatch.setattr(updater, "_apply_and_restart", restart)

    assert await updater.check_once() is True
    validate.assert_awaited_once_with("b" * 40)
    restart.assert_awaited_once_with("b" * 40)
    assert feishu.messages == [
        (
            "ou_1",
            "Gateway 自动更新完成\naaaaaaa -> bbbbbbb\n状态：ready",
            f"auto-update:{'b' * 40}",
        )
    ]
    assert updater._read_state() == {
        "last_success": "b" * 40,
        "previous": "a" * 40,
        "last_notified": "b" * 40,
    }


async def test_dirty_workspace_blocks_update_and_deduplicates_failure(
    tmp_path, monkeypatch
) -> None:
    updater = AutoUpdater(settings(tmp_path))
    updater._write_state({"last_success": "a" * 40})
    feishu = FakeFeishu()
    updater.feishu = feishu  # type: ignore[assignment]
    monkeypatch.setattr(
        updater,
        "_git_output",
        AsyncMock(
            side_effect=[
                "a" * 40,
                "b" * 40,
                " M app/main.py",
                "a" * 40,
                "b" * 40,
                " M app/main.py",
            ]
        ),
    )
    monkeypatch.setattr(updater, "_run_checked", AsyncMock())

    assert await updater.check_once() is False
    assert await updater.check_once() is False
    assert len(feishu.messages) == 1
    assert "运行目录存在未提交修改" in feishu.messages[0][1]


async def test_local_commit_ahead_of_remote_waits_without_failure(
    tmp_path, monkeypatch
) -> None:
    updater = AutoUpdater(settings(tmp_path))
    updater._write_state({"last_success": "a" * 40})
    feishu = FakeFeishu()
    updater.feishu = feishu  # type: ignore[assignment]
    monkeypatch.setattr(
        updater,
        "_git_output",
        AsyncMock(side_effect=["b" * 40, "a" * 40, ""]),
    )
    monkeypatch.setattr(updater, "_run_checked", AsyncMock())
    monkeypatch.setattr(
        updater,
        "_run",
        AsyncMock(
            side_effect=[
                ProcessResult(1, "", ""),
                ProcessResult(0, "", ""),
            ]
        ),
    )

    assert await updater.check_once() is False
    assert feishu.messages == []


async def test_pending_success_notification_is_retried_without_restart(
    tmp_path, monkeypatch
) -> None:
    updater = AutoUpdater(settings(tmp_path))
    updater._write_state({"last_success": "b" * 40, "previous": "a" * 40})
    feishu = FakeFeishu()
    updater.feishu = feishu  # type: ignore[assignment]
    monkeypatch.setattr(
        updater,
        "_git_output",
        AsyncMock(side_effect=["b" * 40, "b" * 40]),
    )
    monkeypatch.setattr(updater, "_run_checked", AsyncMock())
    restart = AsyncMock()
    monkeypatch.setattr(updater, "_apply_and_restart", restart)

    assert await updater.check_once() is False
    restart.assert_not_awaited()
    assert len(feishu.messages) == 1
    assert updater._read_state()["last_notified"] == "b" * 40


async def test_already_checked_out_update_reports_last_success_as_previous(
    tmp_path, monkeypatch
) -> None:
    updater = AutoUpdater(settings(tmp_path))
    updater._write_state({"last_success": "a" * 40})
    feishu = FakeFeishu()
    updater.feishu = feishu  # type: ignore[assignment]
    monkeypatch.setattr(
        updater,
        "_git_output",
        AsyncMock(side_effect=["b" * 40, "b" * 40, ""]),
    )
    monkeypatch.setattr(updater, "_run_checked", AsyncMock())
    monkeypatch.setattr(
        updater, "_run", AsyncMock(return_value=ProcessResult(0, "", ""))
    )
    monkeypatch.setattr(updater, "_validate_target", AsyncMock())
    monkeypatch.setattr(updater, "_apply_and_restart", AsyncMock())

    assert await updater.check_once() is True
    assert "aaaaaaa -> bbbbbbb" in feishu.messages[0][1]


def test_updater_removes_proxy_environment_for_uv_when_proxy_is_disabled(
    tmp_path, monkeypatch
) -> None:
    updater = AutoUpdater(settings(tmp_path))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:7897")

    env = updater._subprocess_env("uv")

    assert "HTTP_PROXY" not in env
    assert "HTTPS_PROXY" not in env
    assert "ALL_PROXY" not in env


def test_updater_preserves_proxy_environment_for_uv_when_enabled(
    tmp_path, monkeypatch
) -> None:
    configured = settings(tmp_path).model_copy(update={"dependency_use_proxy": True})
    updater = AutoUpdater(configured)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7897")

    env = updater._subprocess_env("uv")

    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7897"


def test_updater_preserves_proxy_environment_for_git(tmp_path, monkeypatch) -> None:
    updater = AutoUpdater(settings(tmp_path))
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7897")

    env = updater._subprocess_env("git")

    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7897"


def test_updater_error_detail_keeps_actionable_cause(tmp_path) -> None:
    updater = AutoUpdater(settings(tmp_path))
    result = ProcessResult(
        1,
        "",
        "Failed to fetch package\nConnection refused\npackage depends on certifi\n",
    )

    detail = updater._error_detail(result)

    assert detail == (
        "Failed to fetch package\nConnection refused\npackage depends on certifi"
    )
