import json
from datetime import date
from pathlib import Path

from pydantic import SecretStr

from app.config import Settings
from app.database import Repository
from app.models import AgentResult
from app.services.codex_agent import CodexAgent
from app.services.memory import MemoryService, TopicMemory, _parse_topics


class FakeCodex:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.resets: list[str] = []

    async def run(self, chat_id: str, request: str) -> AgentResult:
        self.calls.append((chat_id, request))
        return AgentResult(
            "completed",
            '[{"topic_slug":"project-deployment","title":"项目部署",'
            '"summary":"完成了项目部署讨论。"}]',
        )

    async def reset(self, chat_id: str) -> bool:
        self.resets.append(chat_id)
        return True


async def test_generates_daily_memory_and_is_idempotent(tmp_path: Path) -> None:
    settings = Settings(
        allowed_senders=frozenset({"ou_1"}),
        admin_token=SecretStr("secret"),
        database_path=tmp_path / "gateway.db",
        memory_dir=tmp_path / "memory",
    )
    repository = Repository(settings.database_path)
    repository.initialize()
    repository.record_conversation_message(
        "om_1", "oc_1", "ou_1", "user", "请讨论项目部署方案"
    )
    repository.record_conversation_message(
        "reply_1", "oc_1", "ou_1", "assistant", "可以采用滚动发布"
    )
    codex = FakeCodex()
    service = MemoryService(settings, repository, codex)  # type: ignore[arg-type]

    assert await service.generate_for_date(date.today()) == 1
    memory_dir = tmp_path / "memory" / date.today().isoformat()
    assert (memory_dir / "index.md").read_text() == (
        f"# {date.today().isoformat()}\n\n## 用户 ou_1\n\n"
        "- [项目部署](ou_1-project-deployment.md)\n"
        "  - 完成了项目部署讨论。\n"
    )
    assert (memory_dir / "ou_1-project-deployment.md").read_text() == (
        "# 项目部署\n\n完成了项目部署讨论。\n"
    )
    assert await service.generate_for_date(date.today()) == 0
    assert len(codex.calls) == 1
    assert "message 字段的值必须是序列化后的 JSON 数组" in codex.calls[0][1]


def test_topic_payload_survives_real_codex_agent_response_contract() -> None:
    topic_payload = (
        '[{"topic_slug":"project-deployment","title":"项目部署",'
        '"summary":"部署方案已确定。"}]'
    )
    raw_response = json.dumps(
        {"status": "completed", "message": topic_payload, "confirmation_argv": []}
    )
    agent = object.__new__(CodexAgent)

    result = agent._parse_result(raw_response, "thread_memory", 10)

    assert _parse_topics(result.message) == [
        TopicMemory("project-deployment", "项目部署", "部署方案已确定。")
    ]
