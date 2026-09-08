import json
from pathlib import Path

from app.config import Settings
from app.database import Repository
from app.services.codex_agent import CodexAgent
from app.services.codex_app_server import TurnOutcome


class FakeAppServer:
    is_ready = True

    def __init__(self):
        self.requests: list[tuple[str, dict[str, object]]] = []
        self.turn_thread_ids: list[str] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def request(
        self, method: str, params: dict[str, object], timeout: int = 30
    ) -> dict[str, object]:
        del timeout
        self.requests.append((method, params))
        if method == "thread/start":
            return {"thread": {"id": "thread_1"}}
        return {"thread": {"id": params["threadId"]}}

    async def start_turn(self, params: dict[str, object], timeout: int) -> TurnOutcome:
        del timeout
        thread_id = str(params["threadId"])
        self.turn_thread_ids.append(thread_id)
        return TurnOutcome(
            thread_id=thread_id,
            turn_id=f"turn_{len(self.turn_thread_ids)}",
            status="completed",
            final_text=json.dumps(
                {"status": "completed", "message": "完成", "confirmation_argv": []}
            ),
        )


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        allowed_senders=frozenset({"ou_1"}),
        admin_token="secret",
        database_path=tmp_path / "gateway.db",
        codex_agent_dir=Path("agent"),
    )


async def test_reuses_one_thread_for_same_chat(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    repository = Repository(settings.database_path)
    repository.initialize()
    server = FakeAppServer()
    agent = CodexAgent(settings, repository, server)  # type: ignore[arg-type]

    first = await agent.run("oc_1", "第一个请求")
    second = await agent.run("oc_1", "第二个请求")

    assert first.thread_id == "thread_1"
    assert second.thread_id == "thread_1"
    assert [method for method, _ in server.requests] == ["thread/start"]
    assert server.turn_thread_ids == ["thread_1", "thread_1"]
    assert repository.get_codex_thread("oc_1") == "thread_1"


async def test_resumes_persisted_thread_after_restart(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    repository = Repository(settings.database_path)
    repository.initialize()
    repository.save_codex_thread("oc_1", "thread_existing")
    server = FakeAppServer()
    agent = CodexAgent(settings, repository, server)  # type: ignore[arg-type]

    result = await agent.run("oc_1", "继续")

    assert result.thread_id == "thread_existing"
    assert server.requests[0][0] == "thread/resume"
    assert server.turn_thread_ids == ["thread_existing"]
