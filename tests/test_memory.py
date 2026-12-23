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


async def test_separates_p2p_personal_memory_from_each_group_chat_memory(
    tmp_path: Path,
) -> None:
    class ScopedCodex:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []
            self.resets: list[str] = []

        async def run(self, chat_id: str, request: str) -> AgentResult:
            self.calls.append((chat_id, request))
            if "个人私密体检安排" in request:
                body = (
                    '[{"topic_slug":"personal-health","title":"个人体检",'
                    '"summary":"确定了周六个人私密体检安排。"}]'
                )
            elif "A群架构方案" in request:
                body = (
                    '[{"topic_slug":"arch-plan","title":"A群架构",'
                    '"summary":"讨论了A群架构方案与接口拆分。"}]'
                )
            else:
                body = (
                    '[{"topic_slug":"ops-duty","title":"B群值班",'
                    '"summary":"排定了B群值班表与告警策略。"}]'
                )
            return AgentResult("completed", body)

        async def reset(self, chat_id: str) -> bool:
            self.resets.append(chat_id)
            return True

    settings = Settings(
        allowed_senders=frozenset({"ou_1"}),
        admin_token=SecretStr("secret"),
        database_path=tmp_path / "gateway.db",
        memory_dir=tmp_path / "memory",
    )
    repository = Repository(settings.database_path)
    repository.initialize()
    repository.record_conversation_message(
        "om_p1", "oc_p2p", "ou_1", "user", "帮我记一下个人私密体检安排", "p2p"
    )
    repository.record_conversation_message(
        "om_g1", "oc_grp_a", "ou_1", "user", "总结一下A群架构方案", "group"
    )
    repository.record_conversation_message(
        "om_g2", "oc_grp_b", "ou_1", "user", "整理一下B群值班表", "group"
    )

    codex = ScopedCodex()
    service = MemoryService(settings, repository, codex)  # type: ignore[arg-type]
    today = date.today()

    assert await service.generate_for_date(today) == 3
    memory_dir = tmp_path / "memory" / today.isoformat()
    index_text = (memory_dir / "index.md").read_text(encoding="utf-8")
    assert "## 用户 ou_1" in index_text
    assert "## 群聊 oc_grp_a" in index_text
    assert "## 群聊 oc_grp_b" in index_text
    assert (memory_dir / "ou_1-personal-health.md").is_file()
    assert (memory_dir / "group-oc_grp_a-arch-plan.md").is_file()
    assert (memory_dir / "group-oc_grp_b-ops-duty.md").is_file()

    # Personal P2P query sees ONLY personal P2P memory
    p2p_ctx = service.search_context(
        "ou_1", "体检 架构 值班", chat_id="oc_p2p", chat_type="p2p"
    )
    assert "个人私密体检安排" in p2p_ctx
    assert "A群架构方案" not in p2p_ctx
    assert "B群值班表" not in p2p_ctx

    # Group A query sees ONLY Group A memory
    grp_a_ctx = service.search_context(
        "ou_1", "体检 架构 值班", chat_id="oc_grp_a", chat_type="group"
    )
    assert "A群架构方案" in grp_a_ctx
    assert "个人私密体检安排" not in grp_a_ctx
    assert "B群值班表" not in grp_a_ctx

    # Group B query sees ONLY Group B memory
    grp_b_ctx = service.search_context(
        "ou_1", "体检 架构 值班", chat_id="oc_grp_b", chat_type="group"
    )
    assert "B群值班表" in grp_b_ctx
    assert "个人私密体检安排" not in grp_b_ctx
    assert "A群架构方案" not in grp_b_ctx
