import json
from pathlib import Path

from app.config import Settings
from app.database import Repository
from app.services.codex_agent import CodexAgent
from app.services.codex_app_server import TurnOutcome, _progress_text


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

    async def start_turn(
        self, params: dict[str, object], timeout: int, on_progress=None
    ) -> TurnOutcome:
        del timeout
        del on_progress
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
    assert server.requests[0][1]["config"] == {
        "model_reasoning_effort": "low",
        "network_access": "enabled",
        "web_search": "live",
    }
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
    assert server.requests[0][1]["config"] == {
        "model_reasoning_effort": "low",
        "network_access": "enabled",
        "web_search": "live",
    }
    assert server.turn_thread_ids == ["thread_existing"]


def test_formats_command_progress() -> None:
    started = _progress_text(
        "item/started",
        {"item": {"type": "commandExecution", "command": "lark-cli calendar +agenda"}},
    )
    completed = _progress_text(
        "item/completed",
        {
            "item": {
                "type": "commandExecution",
                "command": "lark-cli calendar +agenda",
                "exitCode": 0,
                "durationMs": 42,
            }
        },
    )

    assert started == "调用工具：命令 / lark-cli\n参数：calendar +agenda"
    assert completed == "工具结果：命令 / lark-cli · 成功，42ms"


def test_formats_named_tool_failure() -> None:
    progress = _progress_text(
        "item/completed",
        {
            "item": {
                "type": "mcpToolCall",
                "server": "calendar",
                "tool": "list_events",
                "status": "failed",
                "durationMs": 18,
            }
        },
    )

    assert progress == "工具结果：calendar / list_events · 失败，18ms"


def test_formats_and_redacts_tool_arguments() -> None:
    progress = _progress_text(
        "item/started",
        {
            "item": {
                "type": "mcpToolCall",
                "server": "calendar",
                "tool": "list_events",
                "arguments": {
                    "start": "2026-09-08",
                    "credentials": {"access_token": "secret-value"},
                },
            }
        },
    )

    assert progress == (
        "调用工具：calendar / list_events\n"
        '参数：{"start":"2026-09-08","credentials":{"access_token":"[已隐藏]"}}'
    )
    assert "secret-value" not in progress


def test_command_progress_redacts_sensitive_flags() -> None:
    progress = _progress_text(
        "item/started",
        {
            "item": {
                "type": "commandExecution",
                "command": "lark-cli task list --token private --page-size=20",
            }
        },
    )

    assert progress == (
        "调用工具：命令 / lark-cli\n参数：task list --token [已隐藏] --page-size=20"
    )
    assert "private" not in progress


def test_empty_tool_fields_have_no_placeholder() -> None:
    progress = _progress_text(
        "item/started", {"item": {"type": "dynamicToolCall", "arguments": {}}}
    )

    assert progress == "调用工具：动态工具"
    assert "未知" not in progress


def test_string_json_arguments_are_redacted() -> None:
    progress = _progress_text(
        "item/started",
        {
            "item": {
                "type": "dynamicToolCall",
                "tool": "fetch",
                "arguments": '{"url":"https://example.com","api_key":"private"}',
            }
        },
    )

    assert progress == ('调用工具：fetch\n参数：{"url":"https://example.com","api_key":"[已隐藏]"}')
    assert "private" not in progress
