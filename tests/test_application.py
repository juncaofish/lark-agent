import json
from pathlib import Path

from pydantic import SecretStr

from app.config import Settings
from app.database import Repository
from app.models import AgentResult, CommandResult, MessageEvent
from app.services.application import GatewayService


class FakeRunner:
    def __init__(self, result: CommandResult):
        self.result = result
        self.calls: list[tuple[str, ...]] = []

    async def run(self, argv: tuple[str, ...]) -> CommandResult:
        self.calls.append(tuple(argv))
        return self.result


class FakeFeishu:
    def __init__(self):
        self.replies: list[tuple[str, str]] = []
        self.reactions_added: list[tuple[str, str]] = []
        self.reactions_removed: list[tuple[str, str]] = []

    async def reply_text(self, message_id: str, text: str) -> None:
        self.replies.append((message_id, text))

    async def add_reaction(self, message_id: str, emoji_type: str) -> str:
        self.reactions_added.append((message_id, emoji_type))
        return "reaction_1"

    async def remove_reaction(self, message_id: str, reaction_id: str) -> None:
        self.reactions_removed.append((message_id, reaction_id))


class FakeCodex:
    def __init__(self, result: AgentResult | None = None):
        self.result = result or AgentResult("completed", "已完成")
        self.calls: list[str] = []

    async def run(self, chat_id: str, query: str) -> AgentResult:
        del chat_id
        self.calls.append(query)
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
    assert feishu.replies == [("om_1", "今天有两个日程")]
    assert feishu.reactions_added == [("om_1", "OnIt")]
    assert feishu.reactions_removed == [("om_1", "reaction_1")]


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
