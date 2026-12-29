import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.database import Repository
from app.models import AgentResult, CardActionEvent, CommandResult, MenuEvent, MessageEvent
from app.services.application import GatewayService
from app.services.feishu_client import BotIdentity
from app.services.progress import ToolActivity
from app.services.status_card import (
    build_interrupted_card,
    build_new_session_card,
    build_progress_card,
    build_result_card,
)


class FakeRunner:
    def __init__(self, result: CommandResult, auth_result: CommandResult | None = None):
        self.result = result
        self.auth_result = auth_result
        self.calls: list[tuple[str, ...]] = []

    async def run(self, argv: tuple[str, ...]) -> CommandResult:
        self.calls.append(tuple(argv))
        if argv[:2] == ("auth", "login") and self.auth_result is not None:
            return self.auth_result
        return self.result


class FakeFeishu:
    def __init__(
        self,
        fail_edit: bool = False,
        edit_failures: int = 0,
        bot_identity: BotIdentity | None = None,
    ):
        self.replies: list[tuple[str, str]] = []
        self.reactions_added: list[tuple[str, str]] = []
        self.reactions_removed: list[tuple[str, str]] = []
        self.card_replies: list[tuple[str, dict[str, object]]] = []
        self.card_updates: list[tuple[str, dict[str, object]]] = []
        self.image_downloads: list[tuple[str, str]] = []
        self.sent_to_users: list[tuple[str, str, str]] = []
        self.fail_edit = fail_edit
        self.edit_failures = edit_failures
        self.card_update_attempted = asyncio.Event()
        self.downloads: list[Path] = []
        self.bot_identity = bot_identity or BotIdentity(
            open_id="ou_bot", app_id="cli_bot", name="Buddy"
        )

    async def get_bot_identity(self) -> BotIdentity:
        return self.bot_identity

    async def reply_text(self, message_id: str, text: str) -> str:
        self.replies.append((message_id, text))
        return f"reply_{len(self.replies)}"

    async def reply_card(self, message_id: str, card: dict[str, object]) -> str:
        self.card_replies.append((message_id, card))
        return f"card_{len(self.card_replies)}"

    async def update_card(self, message_id: str, card: dict[str, object]) -> None:
        self.card_update_attempted.set()
        if self.fail_edit:
            raise RuntimeError("edit failed")
        if self.edit_failures > 0:
            self.edit_failures -= 1
            raise RuntimeError("edit failed")
        self.card_updates.append((message_id, card))

    async def add_reaction(self, message_id: str, emoji_type: str) -> str:
        self.reactions_added.append((message_id, emoji_type))
        return f"reaction_{len(self.reactions_added)}"

    async def remove_reaction(self, message_id: str, reaction_id: str) -> None:
        self.reactions_removed.append((message_id, reaction_id))

    async def download_resource(self, message_id, key, kind, directory):
        if kind == "image":
            self.image_downloads.append((message_id, key))
        if key == "file_missing":
            raise RuntimeError("download failed")
        path = directory / (key + (".png" if kind == "image" else ".csv"))
        path.write_bytes(b"image" if kind == "image" else b"total\n42")
        self.downloads.append(path)
        return path

    async def send_text_to_user(self, user_id: str, text: str, event_id: str) -> str:
        self.sent_to_users.append((user_id, text, event_id))
        return "oc_1"


class FakeCodex:
    def __init__(self, result: AgentResult | None = None):
        self.result = result or AgentResult("completed", "已完成")
        self.calls: list[str] = []
        self.chat_contexts: list[tuple[str, str, str]] = []
        self.image_paths: list[tuple[Path, ...]] = []
        self.interrupts: list[tuple[str, str]] = []
        self.resets: list[str] = []
        self.interrupt_result = True

    async def run(
        self,
        chat_id: str,
        query: str,
        request_id: str = "",
        on_progress=None,
        image_paths: tuple[Path, ...] = (),
        chat_type: str = "",
    ) -> AgentResult:
        self.chat_contexts.append((chat_id, chat_type, request_id))
        self.calls.append(query)
        self.image_paths.append(image_paths)
        if on_progress:
            on_progress("调用工具：calendar / list_events")
            on_progress("工具结果：calendar / list_events · 成功，20ms")
        return self.result

    async def interrupt(self, chat_id: str, request_id: str | None = None) -> bool:
        self.interrupts.append((chat_id, request_id or ""))
        return self.interrupt_result

    async def reset(self, chat_id: str) -> bool:
        self.resets.append(chat_id)
        return True


class FakeRestarter:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    async def restart(self, user_id: str, event_id: str) -> None:
        self.calls.append((user_id, event_id))


def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        allowed_senders=frozenset({"ou_allowed"}),
        admin_token=SecretStr("secret"),
        agent_backend="codex",
        database_path=tmp_path / "gateway.db",
        worker_heartbeat_file=tmp_path / "heartbeat",
        worker_ready_file=tmp_path / "ready",
    )


def event(content: str, message_id: str = "om_1") -> MessageEvent:
    return MessageEvent(message_id, "ou_allowed", "oc_1", "p2p", "text", content)


def test_status_cards_use_buddy_branding() -> None:
    progress = build_progress_card([])
    result = build_result_card("完成")

    assert progress["header"]["title"]["content"] == "Buddy 正在处理"
    assert result["header"]["title"]["content"] == "Buddy 回复"


async def test_executes_and_replies(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    result = CommandResult(("whoami",), 0, '{"ok":true}', "", 12)
    runner = FakeRunner(result)
    feishu = FakeFeishu()
    service = GatewayService(config, repository, runner, feishu, FakeCodex())  # type: ignore[arg-type]

    await service.handle_message(event("lark whoami"))

    assert runner.calls == [("whoami",)]
    assert '{"ok":true}' in feishu.replies[0][1]
    messages = repository.get_conversation_messages(
        "ou_allowed",
        datetime.now(UTC) - timedelta(minutes=1),
        datetime.now(UTC) + timedelta(minutes=1),
    )
    assert [message["role"] for message in messages] == ["user"]


async def test_high_risk_command_requires_same_sender_confirmation(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    error = {
        "ok": False,
        "error": {
            "type": "confirmation",
            "subtype": "confirmation_required",
            "risk": "high-risk-write",
            "action": "drive +delete",
        },
    }
    result = CommandResult(("drive", "+delete"), 10, "", json.dumps(error), 10)
    runner = FakeRunner(result)
    feishu = FakeFeishu()
    service = GatewayService(config, repository, runner, feishu, FakeCodex())  # type: ignore[arg-type]

    await service.handle_message(event("lark drive +delete --token x"))

    assert "尚未执行" in feishu.replies[0][1]
    assert "lark confirm" in feishu.replies[0][1]


async def test_missing_scope_reply_card_has_authorization_link(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    error = json.dumps(
        {
            "ok": False,
            "error": {
                "type": "permission",
                "subtype": "missing_scopes",
                "missing_scopes": ["docx:document:create"],
                "message": "missing user scope",
            },
        }
    )
    runner = FakeRunner(
        CommandResult(("docs", "+create"), 1, "", error, 10),
            CommandResult(
                ("auth", "login"),
                0,
                json.dumps(
                    {
                        "verification_url": "https://accounts.feishu.cn/authorize",
                        "device_code": "device-code",
                    }
                ),
            "",
            10,
        ),
    )
    feishu = FakeFeishu()
    service = GatewayService(config, repository, runner, feishu, FakeCodex())  # type: ignore[arg-type]

    await service.handle_message(event("lark docs +create"))

    assert feishu.replies == []
    card = feishu.card_replies[0][1]
    elements = card["body"]["elements"]  # type: ignore[index]
    assert elements[-2]["element_id"] == "authorize_user"
    assert elements[-1]["element_id"] == "complete_authorization"
    assert runner.calls[-1] == (
        "auth",
        "login",
        "--scope",
        "docx:document:create",
        "--no-wait",
        "--json",
    )


async def test_unauthorized_sender_is_ignored(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    result = CommandResult(("whoami",), 0, "", "", 1)
    runner = FakeRunner(result)
    feishu = FakeFeishu()
    service = GatewayService(config, repository, runner, feishu, FakeCodex())  # type: ignore[arg-type]
    incoming = MessageEvent("om_2", "ou_other", "oc_1", "p2p", "text", "lark whoami")

    await service.handle_message(incoming)

    assert runner.calls == []
    assert feishu.replies == []


async def test_natural_language_uses_codex(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu = FakeFeishu()
    codex = FakeCodex(AgentResult("completed", "今天有两个日程", duration_ms=20))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]

    await service.handle_message(event("帮我看看今天有哪些日程"))

    assert codex.calls == ["帮我看看今天有哪些日程"]
    assert feishu.replies == []
    assert feishu.card_replies == [
        ("om_1", build_progress_card([], request_message_id="om_1"))
    ]
    assert feishu.card_updates == [
        (
            "card_1",
            build_progress_card(
                [
                    "调用工具：calendar / list_events",
                    "工具结果：calendar / list_events · 成功，20ms",
                ],
                request_message_id="om_1",
            ),
        ),
        ("card_1", build_result_card("今天有两个日程")),
    ]
    assert feishu.reactions_added == [
        ("om_1", "OnIt"),
        ("om_1", "Coffee"),
        ("card_1", "DONE"),
        ("card_1", "PARTY"),
        ("om_1", "CheckMark"),
    ]
    assert feishu.reactions_removed == [
        ("om_1", "reaction_1"),
        ("om_1", "reaction_2"),
    ]


async def test_image_message_is_downloaded_and_sent_to_codex(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu = FakeFeishu()
    codex = FakeCodex(AgentResult("completed", "图片里是一只猫"))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]
    incoming = MessageEvent(
        "om_image", "ou_allowed", "oc_1", "p2p", "image", "![Image](img_v3_abc123)"
    )

    await service.handle_message(incoming)

    assert feishu.image_downloads == [("om_image", "img_v3_abc123")]
    assert codex.calls == ["请分析用户发送的这张图片，并直接说明图片中的内容。"]
    (image_path,) = feishu.downloads
    assert codex.image_paths == [(image_path,)]
    assert not image_path.exists()
    assert ("card_1", "PARTY") in feishu.reactions_added


async def test_group_image_without_mention_is_ignored(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu = FakeFeishu()
    codex = FakeCodex()
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]
    incoming = MessageEvent(
        "om_image", "ou_allowed", "oc_1", "group", "image", "![Image](img_v3_abc123)"
    )

    await service.handle_message(incoming)

    assert feishu.image_downloads == []
    assert codex.calls == []


async def test_post_message_sends_text_and_all_images_to_codex(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu = FakeFeishu()
    codex = FakeCodex(AgentResult("completed", "两张图片的差异是..."))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]
    content = "请比较这两张图\n![Image](img_v3_first)\n![Image](img_v3_second)"
    incoming = MessageEvent("om_post", "ou_allowed", "oc_1", "p2p", "post", content)

    await service.handle_message(incoming)

    assert feishu.image_downloads == [
        ("om_post", "img_v3_first"),
        ("om_post", "img_v3_second"),
    ]
    assert codex.calls == [f"请结合用户发送的文字和图片处理请求。\n\n{content}"]
    assert codex.image_paths == [tuple(feishu.downloads)]
    assert all(not path.exists() for path in feishu.downloads)


async def test_unmentioned_group_message_is_ignored_without_prefix(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu = FakeFeishu()
    codex = FakeCodex()
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]
    incoming = MessageEvent("om_group", "ou_allowed", "oc_1", "group", "text", "帮我查日程")

    await service.handle_message(incoming)

    assert codex.calls == []
    assert feishu.replies == []


async def test_agent_falls_back_to_final_reply_when_status_edit_fails(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu = FakeFeishu(fail_edit=True)
    codex = FakeCodex(AgentResult("completed", "最终答案", duration_ms=20))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]

    await service.handle_message(event("帮我处理任务"))

    assert feishu.card_replies == [
        ("om_1", build_progress_card([], request_message_id="om_1"))
    ]
    assert feishu.replies == [("om_1", "最终答案")]
    assert feishu.reactions_added == [
        ("om_1", "OnIt"),
        ("om_1", "Coffee"),
        ("reply_1", "DONE"),
        ("reply_1", "PARTY"),
        ("om_1", "CheckMark"),
    ]
    assert feishu.reactions_removed == [
        ("om_1", "reaction_1"),
        ("om_1", "reaction_2"),
    ]


async def test_status_stream_retries_after_transient_card_update_failure(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu(edit_failures=1)
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        FakeCodex(),  # type: ignore[arg-type]
    )
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    queue.put_nowait("调用工具：calendar / list_events")

    stream = asyncio.create_task(service._stream_status("card_1", "om_1", queue))
    await asyncio.wait_for(feishu.card_update_attempted.wait(), timeout=2)
    feishu.card_update_attempted.clear()
    await asyncio.wait_for(feishu.card_update_attempted.wait(), timeout=2)
    queue.put_nowait(None)
    await asyncio.wait_for(stream, timeout=1)

    assert len(feishu.card_updates) == 1
    message_id, card = feishu.card_updates[0]
    assert message_id == "card_1"
    details = card["body"]["elements"][1]["content"]  # type: ignore[index]
    assert details == "调用工具：calendar / list_events"


async def test_status_stream_batches_progress_until_refresh_is_due(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        FakeCodex(),  # type: ignore[arg-type]
    )
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    stream = asyncio.create_task(service._stream_status("card_1", "om_1", queue))

    queue.put_nowait("调用工具：calendar / list_events")
    await asyncio.sleep(0)
    assert feishu.card_updates == []

    queue.put_nowait(None)
    await asyncio.wait_for(stream, timeout=1)
    assert len(feishu.card_updates) == 1


async def test_failed_agent_reply_uses_facepalm_reaction(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu = FakeFeishu()
    codex = FakeCodex(AgentResult("failed", "任务执行失败", exit_code=1))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]

    await service.handle_message(event("帮我处理任务"))

    assert ("card_1", "FACEPALM") in feishu.reactions_added
    assert ("card_1", "DONE") not in feishu.reactions_added
    assert ("card_1", "PARTY") not in feishu.reactions_added


async def test_agent_permission_failure_adds_authorization_button(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(
        CommandResult((), 0, "", "", 1),
        CommandResult(
            ("auth", "login"),
            0,
            json.dumps(
                {
                    "verification_url": "https://accounts.feishu.cn/authorize",
                    "device_code": "device-code",
                }
            ),
            "",
            10,
        ),
    )
    feishu = FakeFeishu()
    codex = FakeCodex(AgentResult("failed", "缺少 task:task:write 权限", exit_code=1))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]

    await service.handle_message(event("帮我创建一个待办"))

    elements = feishu.card_updates[-1][1]["body"]["elements"]  # type: ignore[index]
    assert elements[-2]["element_id"] == "authorize_user"
    assert elements[-1]["element_id"] == "complete_authorization"


async def test_authorized_stop_card_action_interrupts_matching_request(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    codex = FakeCodex()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        FakeFeishu(),
        codex,  # type: ignore[arg-type]
    )
    action = CardActionEvent(
        "evt_1",
        "ou_allowed",
        "om_card",
        "oc_1",
        "button",
        json.dumps({"action": "stop_codex", "request_message_id": "om_1"}),
    )

    await service.handle_card_action(action)

    assert codex.interrupts == [("oc_1", "om_1")]


async def test_stop_card_action_recovers_orphaned_progress_card_after_restart(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    # Simulate an orphaned request claimed before a service restart with no execution row
    repository.claim_message("om_orphan", "ou_allowed")
    repository.record_conversation_message(
        "om_orphan", "oc_1", "ou_allowed", "user", "长耗时任务", "p2p"
    )
    feishu = FakeFeishu()
    codex = FakeCodex()
    codex.interrupt_result = False
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
    )
    action = CardActionEvent(
        "evt_orphan_stop",
        "ou_allowed",
        "om_orphan_card",
        "oc_1",
        "button",
        json.dumps({"action": "stop_codex", "request_message_id": "om_orphan"}),
    )

    await service.handle_card_action(action)

    assert codex.interrupts == [("oc_1", "om_orphan")]
    assert feishu.card_updates == [
        (
            "om_orphan_card",
            build_interrupted_card("任务已中断（服务已重启或原执行连接已结束）。"),
        )
    ]


async def test_stop_card_action_does_not_overwrite_already_completed_card(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    codex = FakeCodex(AgentResult("completed", "完整结果报告"))
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
    )
    await service.handle_message(event("分析结果", message_id="om_done"))
    updates_before = len(feishu.card_updates)

    codex.interrupt_result = False
    late_stop = CardActionEvent(
        "evt_late_stop",
        "ou_allowed",
        "card_1",
        "oc_1",
        "button",
        json.dumps({"action": "stop_codex", "request_message_id": "om_done"}),
    )
    await service.handle_card_action(late_stop)

    assert len(feishu.card_updates) == updates_before
    assert feishu.card_updates[-1] == ("card_1", build_result_card("完整结果报告"))


async def test_stop_card_action_shows_immediate_stopping_feedback_while_running(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    in_turn = asyncio.Event()
    allow_exit = asyncio.Event()

    class BlockingCodex(FakeCodex):
        async def run(self, chat_id: str, query: str, **kwargs: object) -> AgentResult:
            del chat_id, query, kwargs
            in_turn.set()
            await allow_exit.wait()
            return AgentResult("interrupted", "任务已中断。", exit_code=130)

    codex = BlockingCodex()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
    )
    msg_task = asyncio.create_task(service.handle_message(event("长任务", message_id="om_live")))
    await asyncio.wait_for(in_turn.wait(), timeout=2)
    feishu.card_update_attempted.clear()

    stop_action = CardActionEvent(
        "evt_live_stop",
        "ou_allowed",
        "card_1",
        "oc_1",
        "button",
        json.dumps({"action": "stop_codex", "request_message_id": "om_live"}),
    )
    await service.handle_card_action(stop_action)
    await asyncio.wait_for(feishu.card_update_attempted.wait(), timeout=2)

    # Immediate feedback card renders "Buddy 正在停止" without the danger stop button
    stopping_card_id, stopping_card = feishu.card_updates[-1]
    assert stopping_card_id == "card_1"
    assert stopping_card["header"]["title"]["content"] == "Buddy 正在停止"  # type: ignore[index]
    assert all(
        el.get("element_id") != "stop_task"
        for el in stopping_card["body"]["elements"]  # type: ignore[index]
    )

    allow_exit.set()
    await asyncio.wait_for(msg_task, timeout=2)
    assert feishu.card_updates[-1] == ("card_1", build_interrupted_card())


async def test_gateway_shutdown_cancellation_closes_progress_card(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    in_turn = asyncio.Event()

    class ForeverCodex(FakeCodex):
        async def run(self, chat_id: str, query: str, **kwargs: object) -> AgentResult:
            del chat_id, query, kwargs
            in_turn.set()
            await asyncio.Future()
            return AgentResult("completed", "never")

    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        ForeverCodex(),  # type: ignore[arg-type]
    )
    msg_task = asyncio.create_task(
        service.handle_message(event("将被服务重启打断的任务", message_id="om_shutdown"))
    )
    await asyncio.wait_for(in_turn.wait(), timeout=2)

    msg_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await msg_task

    assert feishu.card_updates[-1] == (
        "card_1",
        build_interrupted_card("Gateway 服务重启或停止，当前任务已中断。"),
    )
    assert feishu.reactions_removed == [
        ("om_shutdown", "reaction_1"),
        ("om_shutdown", "reaction_2"),
    ]


async def test_unauthorized_stop_card_action_is_ignored(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    codex = FakeCodex()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        FakeFeishu(),
        codex,  # type: ignore[arg-type]
    )
    action = CardActionEvent(
        "evt_1",
        "ou_other",
        "om_card",
        "oc_1",
        "button",
        json.dumps({"action": "stop_codex", "request_message_id": "om_1"}),
    )

    await service.handle_card_action(action)

    assert codex.interrupts == []


async def test_new_session_card_action_resets_context_and_updates_card(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    codex = FakeCodex()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
    )
    action = CardActionEvent(
        "evt_reset",
        "ou_allowed",
        "om_card",
        "oc_1",
        "button",
        json.dumps({"action": "reset_codex_session"}),
    )

    await service.handle_card_action(action)

    assert codex.resets == ["oc_1"]
    assert feishu.card_updates == [("om_card", build_new_session_card())]


async def test_stop_message_interrupts_without_starting_an_agent_turn(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    codex = FakeCodex()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
    )

    await service.handle_message(event("停止"))

    assert codex.interrupts == [("oc_1", "")]
    assert codex.calls == []
    assert feishu.replies == [("om_1", "正在停止当前任务。")]
    assert feishu.reactions_added == []


async def test_interrupted_agent_uses_interrupted_card_without_reaction(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    codex = FakeCodex(AgentResult("interrupted", "任务已中断。", exit_code=130))
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
    )

    await service.handle_message(event("长任务"))

    assert feishu.card_updates[-1] == ("card_1", build_interrupted_card())
    assert all(message_id != "card_1" for message_id, _ in feishu.reactions_added)
    assert ("om_1", "CheckMark") not in feishu.reactions_added


async def test_pause_session_menu_interrupts_current_p2p_turn(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    repository.save_user_chat("ou_allowed", "oc_1")
    feishu = FakeFeishu()
    codex = FakeCodex()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
        FakeRestarter(),  # type: ignore[arg-type]
    )

    await service.handle_menu_action(MenuEvent("evt_pause", "pause_session", "ou_allowed"))

    assert codex.interrupts == [("oc_1", "")]
    assert feishu.sent_to_users == [
        ("ou_allowed", "正在暂停当前任务。", "evt_pause")
    ]


async def test_new_session_menu_resets_context_and_is_deduplicated(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    repository.save_user_chat("ou_allowed", "oc_1")
    feishu = FakeFeishu()
    codex = FakeCodex()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
        FakeRestarter(),  # type: ignore[arg-type]
    )
    menu_event = MenuEvent("evt_new", "new_session", "ou_allowed")

    await service.handle_menu_action(menu_event)
    await service.handle_menu_action(menu_event)

    assert codex.resets == ["oc_1"]
    assert feishu.sent_to_users == [
        ("ou_allowed", "已新建会话，下一条消息将使用全新上下文。", "evt_new")
    ]


async def test_menu_resolves_existing_p2p_chat_after_upgrade(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    codex = FakeCodex()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
        FakeRestarter(),  # type: ignore[arg-type]
    )

    await service.handle_menu_action(MenuEvent("evt_new", "new_session", "ou_allowed"))

    assert codex.resets == ["oc_1"]
    assert repository.get_user_chat("ou_allowed") == "oc_1"
    assert feishu.sent_to_users == [
        ("ou_allowed", "正在新建会话。", "evt_new:resolve"),
        ("ou_allowed", "已新建会话，下一条消息将使用全新上下文。", "evt_new"),
    ]


async def test_restart_menu_schedules_restart_after_notification(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    restarter = FakeRestarter()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        FakeCodex(),  # type: ignore[arg-type]
        restarter,  # type: ignore[arg-type]
    )

    await service.handle_menu_action(
        MenuEvent("evt_restart", "restart_service", "ou_allowed")
    )

    assert feishu.sent_to_users == [
        ("ou_allowed", "Gateway 正在重启，请稍候。", "evt_restart")
    ]
    assert restarter.calls == [("ou_allowed", "evt_restart")]


async def test_unauthorized_menu_action_is_ignored(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    restarter = FakeRestarter()
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        FakeCodex(),  # type: ignore[arg-type]
        restarter,  # type: ignore[arg-type]
    )

    await service.handle_menu_action(MenuEvent("evt_bad", "restart_service", "ou_other"))

    assert feishu.sent_to_users == []
    assert restarter.calls == []


@pytest.mark.parametrize("status", ["completed", "interrupted"])
async def test_structured_calls_survive_final_card(tmp_path: Path, status: str) -> None:
    from app.services.progress import ToolActivity

    class ToolCodex(FakeCodex):
        async def run(
            self,
            chat_id,
            query,
            request_id="",
            on_progress=None,
            image_paths=(),
            chat_type="",
        ):
            del chat_id, query, request_id, image_paths, chat_type
            on_progress(ToolActivity("call_1", "执行命令 · pwd", arguments="pwd"))
            if status == "completed":
                on_progress(
                    ToolActivity(
                        "call_1", "执行命令 · pwd", status="completed", output="/work", exit_code=0
                    )
                )
            return AgentResult(status, "完成" if status == "completed" else "任务已中断。")

    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    service = GatewayService(
        config, repository, FakeRunner(CommandResult((), 0, "", "", 1)), feishu, ToolCodex()
    )
    await service.handle_message(event("查看目录"))
    final = feishu.card_updates[-1][1]
    record = final["body"]["elements"][1]
    assert record["tag"] == "collapsible_panel"
    assert record["expanded"] is False
    assert len(record["elements"]) == 1
    call = record["elements"][0]
    assert ("成功" if status == "completed" else "已中断") in call["header"]["title"]["content"]
    assert "pwd" in call["elements"][0]["content"]
    assert all(el.get("element_id") != "new_session" for el in final["body"]["elements"])


@pytest.mark.parametrize("mixed", [False, True])
async def test_file_available_during_analysis_and_removed_after(tmp_path: Path, mixed: bool):
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()

    class Reader(FakeCodex):
        async def run(self, chat_id, query, **kwargs):
            files = json.loads(query.split("\n附件：")[1])
            assert files[0]["name"] == "../预算.csv"
            path = Path(files[0]["path"])
            assert path.read_text() == "total\n42"
            assert path == feishu.downloads[-1]
            return await super().run(chat_id, query, **kwargs)

    codex = Reader()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]
    content = '<file key="file_v3_data" name="../预算.csv"/>'
    if mixed:
        content = "对照图表核对预算\n![Image](img_test)\n" + content
    msg = MessageEvent("om_f", "ou_allowed", "oc_1", "p2p", "post" if mixed else "file", content)
    await service.handle_message(msg)
    assert len(codex.calls) == 1
    if mixed:
        assert "对照图表核对预算" in codex.calls[0]
        assert codex.image_paths == [(feishu.downloads[0],)]
    assert not feishu.downloads[-1].parent.exists()


async def test_partial_download_cleaned_and_unauthorized_files_ignored(tmp_path: Path):
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu, codex = FakeFeishu(), FakeCodex()
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]
    file = '<file key="file_missing"/>'
    await service.handle_message(MessageEvent("a", "ou_unknown", "oc_1", "p2p", "file", file))
    await service.handle_message(MessageEvent("b", "ou_allowed", "oc_1", "group", "file", file))
    assert not feishu.replies and not feishu.downloads
    content = "![Image](img_first)" + file
    await service.handle_message(MessageEvent("c", "ou_allowed", "oc_1", "p2p", "post", content))
    assert "下载失败" in feishu.replies[0][1]
    assert not feishu.downloads[0].parent.exists()
    assert not codex.calls


async def test_group_mention_passes_chat_context_to_agent(tmp_path: Path) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu, codex = FakeFeishu(), FakeCodex(AgentResult("completed", "群聊结论如下"))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]

    group_msg = MessageEvent(
        message_id="om_grp_1",
        sender_id="ou_allowed",
        chat_id="oc_group_1",
        chat_type="group",
        message_type="text",
        content="@Buddy 总结一下刚才群里讨论的结论",
        mentions=({"name": "Buddy"},),
    )
    await service.handle_message(group_msg)

    assert codex.calls == ["总结一下刚才群里讨论的结论"]
    assert codex.chat_contexts == [("oc_group_1", "group", "om_grp_1")]


async def test_group_messages_not_mentioning_bot_are_strictly_ignored(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult(("whoami",), 0, '{"ok":true}', "", 1))
    feishu = FakeFeishu(
        bot_identity=BotIdentity(
            open_id="ou_bot_real", app_id="cli_bot_real", name="ResearchBuddy"
        )
    )
    codex = FakeCodex(AgentResult("completed", "不应触发"))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]

    ignored_events = [
        # 1. Allowed sender @mentions another colleague in the group
        MessageEvent(
            message_id="om_g_other_user",
            sender_id="ou_allowed",
            chat_id="oc_group_1",
            chat_type="group",
            message_type="text",
            content="@王信智 好的，CrossCodeEval可以扩充进来",
            mentions=(
                {"id": "ou_colleague_1", "key": "@_user_1", "name": "王信智"},
            ),
        ),
        # 2. Allowed sender @mentions a human whose display name matches the bot's name
        MessageEvent(
            message_id="om_g_same_name_human",
            sender_id="ou_allowed",
            chat_id="oc_group_1",
            chat_type="group",
            message_type="text",
            content="@ResearchBuddy 你好",
            mentions=(
                {"id": "ou_human_impostor", "key": "@_user_1", "name": "ResearchBuddy"},
            ),
        ),
        # 3. Another user @mentions the allowed sender ("其它人@我")
        MessageEvent(
            message_id="om_g_mention_me",
            sender_id="ou_colleague_1",
            chat_id="oc_group_1",
            chat_type="group",
            message_type="text",
            content="@曹军 看下这个评测集",
            mentions=(
                {"id": "ou_allowed", "key": "@_user_1", "name": "曹军"},
            ),
        ),
        # 4. Allowed sender @mentions @所有人
        MessageEvent(
            message_id="om_g_mention_all",
            sender_id="ou_allowed",
            chat_id="oc_group_1",
            chat_type="group",
            message_type="text",
            content="@所有人 下午三点同步",
            mentions=({"key": "@_all", "name": "所有人"},),
        ),
        # 5. Allowed sender sends prefixed or builtin commands in group without @bot
        MessageEvent(
            message_id="om_g_cli_no_at",
            sender_id="ou_allowed",
            chat_id="oc_group_1",
            chat_type="group",
            message_type="text",
            content="lark whoami",
        ),
        MessageEvent(
            message_id="om_g_stop_no_at",
            sender_id="ou_allowed",
            chat_id="oc_group_1",
            chat_type="group",
            message_type="text",
            content="停止",
        ),
        MessageEvent(
            message_id="om_g_slash_no_at",
            sender_id="ou_allowed",
            chat_id="oc_group_1",
            chat_type="group",
            message_type="text",
            content="/model",
        ),
        # 6. Allowed sender sends rich post with image while @mentioning a colleague
        MessageEvent(
            message_id="om_g_post_other",
            sender_id="ou_allowed",
            chat_id="oc_group_1",
            chat_type="group",
            message_type="post",
            content="@王信智 看这张图\n![Image](img_v3_other)",
            mentions=(
                {"id": "ou_colleague_1", "key": "@_user_1", "name": "王信智"},
            ),
        ),
    ]

    for item in ignored_events:
        await service.handle_message(item)

    assert codex.calls == []
    assert runner.calls == []
    assert feishu.replies == []
    assert feishu.card_replies == []
    assert feishu.reactions_added == []
    assert feishu.image_downloads == []


@pytest.mark.parametrize("bot_id", ["ou_bot_real", "cli_bot_real"])
async def test_group_message_mentioning_bot_alongside_colleague_is_handled(
    tmp_path: Path, bot_id: str
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu = FakeFeishu(
        bot_identity=BotIdentity(
            open_id="ou_bot_real", app_id="cli_bot_real", name="ResearchBuddy"
        )
    )
    codex = FakeCodex(AgentResult("completed", "已查明"))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]

    await service.handle_message(
        MessageEvent(
            message_id=f"om_g_both_{bot_id}",
            sender_id="ou_allowed",
            chat_id="oc_group_1",
            chat_type="group",
            message_type="text",
            content="@ResearchBuddy @王信智 帮我们核对一下去污染集合",
            mentions=(
                {"id": bot_id, "key": "@_user_1", "name": "ResearchBuddy"},
                {"id": "ou_colleague_1", "key": "@_user_2", "name": "王信智"},
            ),
        )
    )

    assert codex.calls == ["@王信智 帮我们核对一下去污染集合"]
    assert len(feishu.card_replies) == 1


async def test_bot_console_permission_failure_skips_user_oauth_button(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    runner = FakeRunner(
        CommandResult((), 0, "", "", 1),
        CommandResult(
            ("auth", "login"),
            0,
            json.dumps(
                {
                    "verification_url": "https://accounts.feishu.cn/authorize",
                    "device_code": "device-code",
                }
            ),
            "",
            10,
        ),
    )
    feishu = FakeFeishu()
    codex = FakeCodex(
        AgentResult(
            "failed",
            "机器人缺少应用权限 im:message:readonly 与 im:chat:readonly，"
            "请前往飞书开发者后台开通并发布新版本。",
            exit_code=1,
        )
    )
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]

    await service.handle_message(
        MessageEvent(
            message_id="om_grp_2",
            sender_id="ou_allowed",
            chat_id="oc_group_1",
            chat_type="group",
            message_type="text",
            content="@Buddy 看看群历史",
            mentions=({"name": "Buddy"},),
        )
    )

    assert runner.calls == []
    elements = feishu.card_updates[-1][1]["body"]["elements"]  # type: ignore[index]
    assert all(item.get("element_id") != "authorize_user" for item in elements)


async def test_group_chat_isolates_memory_from_personal_p2p_and_other_groups(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    repository.save_memory_document(
        "2026-12-22",
        "ou_allowed",
        "personal-plan",
        "个人计划",
        "2026-12-22/ou_allowed-personal-plan.md",
        "# 个人计划\n\n私密年度预算规划",
    )
    repository.save_memory_document(
        "2026-12-22",
        "group:oc_group_a",
        "group-a-plan",
        "A群计划",
        "2026-12-22/group-oc_group_a-group-a-plan.md",
        "# A群计划\n\nA群年度预算里程碑",
    )
    repository.save_memory_document(
        "2026-12-22",
        "group:oc_group_b",
        "group-b-plan",
        "B群计划",
        "2026-12-22/group-oc_group_b-group-b-plan.md",
        "# B群计划\n\nB群年度预算采购单",
    )
    runner = FakeRunner(CommandResult((), 0, "", "", 1))
    feishu, codex = FakeFeishu(), FakeCodex(AgentResult("completed", "好的"))
    service = GatewayService(config, repository, runner, feishu, codex)  # type: ignore[arg-type]

    # 1. Group A query only injects Group A memory, never personal P2P or Group B
    await service.handle_message(
        MessageEvent(
            message_id="om_ga",
            sender_id="ou_allowed",
            chat_id="oc_group_a",
            chat_type="group",
            message_type="text",
            content="@Buddy 查一下年度预算",
            mentions=({"name": "Buddy"},),
        )
    )
    assert "A群年度预算里程碑" in codex.calls[-1]
    assert "私密年度预算规划" not in codex.calls[-1]
    assert "B群年度预算采购单" not in codex.calls[-1]

    # 2. P2P query only injects personal P2P memory, never Group A or Group B
    await service.handle_message(
        MessageEvent(
            message_id="om_p2p",
            sender_id="ou_allowed",
            chat_id="oc_p2p_1",
            chat_type="p2p",
            message_type="text",
            content="查一下年度预算",
        )
    )
    assert "私密年度预算规划" in codex.calls[-1]
    assert "A群年度预算里程碑" not in codex.calls[-1]
    assert "B群年度预算采购单" not in codex.calls[-1]

    # 3. Conversation records carry distinct chat_type so tonight's summary stays split
    start = datetime.now(UTC) - timedelta(minutes=1)
    end = datetime.now(UTC) + timedelta(minutes=1)
    p2p_records = repository.get_conversation_messages(
        "ou_allowed", start, end, chat_type="p2p"
    )
    group_a_records = repository.get_group_conversation_messages("oc_group_a", start, end)
    assert [r["chat_id"] for r in p2p_records] == ["oc_p2p_1", "oc_p2p_1"]
    assert [r["chat_id"] for r in group_a_records] == ["oc_group_a", "oc_group_a"]


async def test_checkmark_is_absent_while_working_and_added_on_completion(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    in_flight_reactions: list[tuple[str, str]] = []

    class ObservingCodex(FakeCodex):
        async def run(self, chat_id: str, query: str, **kwargs: object) -> AgentResult:
            del chat_id, query, kwargs
            in_flight_reactions.extend(feishu.reactions_added)
            return AgentResult("completed", "处理完成")

    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        ObservingCodex(),  # type: ignore[arg-type]
    )

    await service.handle_message(event("执行任务"))

    assert in_flight_reactions == [("om_1", "OnIt"), ("om_1", "Coffee")]
    assert feishu.reactions_removed == [("om_1", "reaction_1"), ("om_1", "reaction_2")]
    assert feishu.reactions_added[-1] == ("om_1", "CheckMark")


async def test_medium_long_agent_reply_fits_single_card_without_truncation(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    # 6,000 Chinese chars (> old 3,500 limit, < 24 KB card content budget)
    reply_text = "这是一段超过三千五百字但未超单卡上限的完整回复。" * 260
    assert len(reply_text) == 6240
    codex = FakeCodex(AgentResult("completed", reply_text, duration_ms=50))
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
    )

    await service.handle_message(event("生成详细分析"))

    # Only the initial progress card was created via reply_card; no extra continuation card.
    assert len(feishu.card_replies) == 1
    final_card_id, final_card = feishu.card_updates[-1]
    assert final_card_id == "card_1"
    final_markdown = final_card["body"]["elements"][0]["content"]  # type: ignore[index]
    assert final_markdown == reply_text
    assert "输出已截断" not in final_markdown


async def test_very_long_agent_reply_splits_into_continuation_cards(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    feishu = FakeFeishu()
    paragraphs = [
        f"第 {idx} 节：这里是详细的架构设计与排查结论，确保完整送达不丢失任何关键段落。"
        for idx in range(1, 520)
    ]
    full_reply = "\n\n".join(paragraphs)
    assert len(full_reply) > 19_000
    class ToolEmittingCodex(FakeCodex):
        async def run(
            self,
            chat_id: str,
            query: str,
            request_id: str = "",
            on_progress=None,
            image_paths: tuple[Path, ...] = (),
            chat_type: str = "",
        ) -> AgentResult:
            del chat_id, query, request_id, image_paths, chat_type
            if on_progress:
                on_progress(
                    ToolActivity(
                        item_id="tool_1",
                        name="执行命令：git log",
                        status="completed",
                        exit_code=0,
                        duration_ms=15,
                    )
                )
            return self.result

    codex = ToolEmittingCodex(AgentResult("completed", full_reply, duration_ms=80))
    service = GatewayService(
        config,
        repository,
        FakeRunner(CommandResult((), 0, "", "", 1)),
        feishu,
        codex,  # type: ignore[arg-type]
    )

    await service.handle_message(event("输出完整长篇报告"))

    # card_1 is the initial progress card updated with chunk 1/N;
    # card_2..card_N are continuation cards sent via reply_card.
    total_chunks = len(feishu.card_replies)
    assert total_chunks >= 3

    _, first_final_card = feishu.card_updates[-1]
    assert (
        first_final_card["header"]["text_tag_list"][0]["text"]["content"]  # type: ignore[index]
        == f"已完成 · 1/{total_chunks}"
    )
    first_ids = [el.get("element_id") for el in first_final_card["body"]["elements"]]  # type: ignore[index]
    assert "tool_activity" in first_ids
    assert "new_session" not in first_ids

    all_contents = [first_final_card["body"]["elements"][0]["content"]]  # type: ignore[index]
    for idx, (reply_to, cont_card) in enumerate(feishu.card_replies[1:], start=2):
        assert reply_to == "om_1"
        assert (
            cont_card["header"]["text_tag_list"][0]["text"]["content"]  # type: ignore[index]
            == f"已完成 · {idx}/{total_chunks}"
        )
        all_contents.append(cont_card["body"]["elements"][0]["content"])  # type: ignore[index]
        cont_ids = [el.get("element_id") for el in cont_card["body"]["elements"]]  # type: ignore[index]
        assert "new_session" not in cont_ids

    joined = "\n".join(all_contents)
    assert "第 1 节：" in joined
    assert "第 519 节：" in joined
    assert "输出已截断" not in joined
    # Completion reactions are attached to the last continuation card
    last_card_id = f"card_{total_chunks}"
    assert (last_card_id, "DONE") in feishu.reactions_added
    assert (last_card_id, "PARTY") in feishu.reactions_added


async def test_long_cli_command_output_splits_instead_of_truncating(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()
    long_stdout = "\n".join(f"item-{i}: 飞书日程与文档记录详情数据条目" for i in range(700))
    runner = FakeRunner(CommandResult(("calendar", "list"), 0, long_stdout, "", 35))
    feishu = FakeFeishu()
    service = GatewayService(config, repository, runner, feishu, FakeCodex())  # type: ignore[arg-type]

    await service.handle_message(event("lark calendar list"))

    assert len(feishu.replies) >= 2
    assert feishu.replies[0][1].startswith(f"[1/{len(feishu.replies)}]\n")
    combined = "\n".join(text for _, text in feishu.replies)
    assert "item-0:" in combined
    assert "item-699:" in combined
    assert "耗时：35ms" in feishu.replies[-1][1]
    assert "输出已截断" not in combined
