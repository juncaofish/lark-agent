import json
from pathlib import Path

from pydantic import SecretStr

from app.config import Settings
from app.database import Repository
from app.models import AgentResult, CommandResult, MessageEvent
from app.services.application import GatewayService
from app.services.status_card import build_progress_card, build_result_card


class FakeRunner:
    def __init__(self, result: CommandResult):
        self.result = result
        self.calls: list[tuple[str, ...]] = []

    async def run(self, argv: tuple[str, ...]) -> CommandResult:
        self.calls.append(tuple(argv))
        return self.result


class FakeFeishu:
    def __init__(self, fail_edit: bool = False):
        self.replies: list[tuple[str, str]] = []
        self.reactions_added: list[tuple[str, str]] = []
        self.reactions_removed: list[tuple[str, str]] = []
        self.card_replies: list[tuple[str, dict[str, object]]] = []
        self.card_updates: list[tuple[str, dict[str, object]]] = []
        self.fail_edit = fail_edit

    async def reply_text(self, message_id: str, text: str) -> str:
        self.replies.append((message_id, text))
        return f"reply_{len(self.replies)}"

    async def reply_card(self, message_id: str, card: dict[str, object]) -> str:
        self.card_replies.append((message_id, card))
        return f"card_{len(self.card_replies)}"

    async def update_card(self, message_id: str, card: dict[str, object]) -> None:
        if self.fail_edit:
            raise RuntimeError("edit failed")
        self.card_updates.append((message_id, card))

    async def add_reaction(self, message_id: str, emoji_type: str) -> str:
        self.reactions_added.append((message_id, emoji_type))
        return f"reaction_{len(self.reactions_added)}"

    async def remove_reaction(self, message_id: str, reaction_id: str) -> None:
        self.reactions_removed.append((message_id, reaction_id))


class FakeCodex:
    def __init__(self, result: AgentResult | None = None):
        self.result = result or AgentResult("completed", "已完成")
        self.calls: list[str] = []

    async def run(self, chat_id: str, query: str, on_progress=None) -> AgentResult:
        del chat_id
        self.calls.append(query)
        if on_progress:
            on_progress("调用工具：calendar / list_events")
            on_progress("工具结果：calendar / list_events · 成功，20ms")
        return self.result

    async def reset(self, chat_id: str) -> bool:
        del chat_id
        return True


def settings(tmp_path: Path) -> Settings:
    return Settings(
        allowed_senders=frozenset({"ou_allowed"}),
        admin_token=SecretStr("secret"),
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
    assert feishu.card_replies == [("om_1", build_progress_card([]))]
    assert feishu.card_updates == [
        (
            "card_1",
            build_progress_card(
                [
                    "调用工具：calendar / list_events",
                    "工具结果：calendar / list_events · 成功，20ms",
                ]
            ),
        ),
        ("card_1", build_result_card("今天有两个日程")),
    ]
    assert feishu.reactions_added == [
        ("om_1", "OnIt"),
        ("om_1", "Coffee"),
        ("card_1", "DONE"),
    ]
    assert feishu.reactions_removed == [
        ("om_1", "reaction_1"),
        ("om_1", "reaction_2"),
    ]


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

    assert feishu.card_replies == [("om_1", build_progress_card([]))]
    assert feishu.replies == [("om_1", "最终答案")]
    assert feishu.reactions_added == [
        ("om_1", "OnIt"),
        ("om_1", "Coffee"),
        ("reply_1", "DONE"),
    ]
    assert feishu.reactions_removed == [
        ("om_1", "reaction_1"),
        ("om_1", "reaction_2"),
    ]
