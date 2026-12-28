import asyncio
import json
from pathlib import Path

import pytest

from app.config import Settings
from app.database import Repository
from app.services.codex_agent import CodexAgent
from app.services.codex_app_server import (
    APP_SERVER_STREAM_LIMIT,
    AppServerError,
    CodexAppServer,
    TurnExecutionTimeout,
    TurnOutcome,
    TurnStartTimeout,
    _progress_text,
)


class FakeAppServer:
    is_ready = True

    def __init__(self):
        self.requests: list[tuple[str, dict[str, object]]] = []
        self.turn_thread_ids: list[str] = []
        self.turn_params: list[dict[str, object]] = []
        self.interrupts: list[tuple[str, str]] = []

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
        self, params: dict[str, object], timeout: int, on_progress=None, on_started=None
    ) -> TurnOutcome:
        del timeout
        del on_progress
        thread_id = str(params["threadId"])
        self.turn_thread_ids.append(thread_id)
        self.turn_params.append(params)
        turn_id = f"turn_{len(self.turn_thread_ids)}"
        if on_started:
            await on_started(thread_id, turn_id)
        return TurnOutcome(
            thread_id=thread_id,
            turn_id=turn_id,
            status="completed",
            final_text=json.dumps(
                {"status": "completed", "message": "完成", "confirmation_argv": []}
            ),
        )

    async def interrupt_turn(self, thread_id: str, turn_id: str) -> None:
        self.interrupts.append((thread_id, turn_id))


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


async def test_sends_local_image_as_turn_input(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    repository = Repository(settings.database_path)
    repository.initialize()
    server = FakeAppServer()
    agent = CodexAgent(settings, repository, server)  # type: ignore[arg-type]
    image_path = tmp_path / "image.png"

    await agent.run("oc_1", "分析图片", image_paths=(image_path,))

    assert server.turn_params[0]["input"] == [
        {"type": "text", "text": agent._build_prompt("分析图片")},
        {"type": "localImage", "path": str(image_path.resolve())},
    ]


async def test_includes_feishu_chat_context_when_chat_type_is_present(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    repository = Repository(settings.database_path)
    repository.initialize()
    server = FakeAppServer()
    agent = CodexAgent(settings, repository, server)  # type: ignore[arg-type]

    await agent.run(
        "oc_group_9",
        "总结群里刚才的讨论",
        request_id="om_trigger_9",
        chat_type="group",
    )

    prompt_text = server.turn_params[0]["input"][0]["text"]  # type: ignore[index]
    assert "<feishu_chat_context>" in prompt_text
    assert "chat_type: group" in prompt_text
    assert "chat_id: oc_group_9" in prompt_text
    assert "trigger_message_id: om_trigger_9" in prompt_text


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


async def test_serializes_turns_for_same_chat(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    repository = Repository(settings.database_path)
    repository.initialize()
    server = FakeAppServer()
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def start_turn(params, timeout, on_progress=None, on_started=None):
        del timeout, on_progress
        server.turn_thread_ids.append(str(params["threadId"]))
        turn_id = f"turn_{len(server.turn_thread_ids)}"
        if on_started:
            await on_started(str(params["threadId"]), turn_id)
        if len(server.turn_thread_ids) == 1:
            first_started.set()
            await release_first.wait()
        return TurnOutcome(
            thread_id=str(params["threadId"]),
            turn_id=turn_id,
            status="completed",
            final_text=json.dumps({"status": "completed", "message": "完成"}),
        )

    server.start_turn = start_turn  # type: ignore[method-assign]
    agent = CodexAgent(settings, repository, server)  # type: ignore[arg-type]

    first = asyncio.create_task(agent.run("oc_1", "第一个请求"))
    await first_started.wait()
    second = asyncio.create_task(agent.run("oc_1", "第二个请求"))
    await asyncio.sleep(0)

    assert server.turn_thread_ids == ["thread_1"]
    release_first.set()
    await asyncio.gather(first, second)
    assert server.turn_thread_ids == ["thread_1", "thread_1"]


@pytest.mark.parametrize(
    ("error", "expected_message"),
    [
        (TurnStartTimeout(30), "Buddy 启动本轮请求超时（30s）"),
        (TurnExecutionTimeout("thread_1", "turn_1", 3600), "Buddy 执行超时（3600s）"),
    ],
)
async def test_timeout_discards_thread(
    tmp_path: Path, error: TimeoutError, expected_message: str
) -> None:
    settings = make_settings(tmp_path)
    repository = Repository(settings.database_path)
    repository.initialize()
    server = FakeAppServer()

    async def start_turn(params, timeout, on_progress=None, on_started=None):
        del params, timeout, on_progress, on_started
        raise error

    server.start_turn = start_turn  # type: ignore[method-assign]
    agent = CodexAgent(settings, repository, server)  # type: ignore[arg-type]

    result = await agent.run("oc_1", "请求")

    assert result.message == expected_message
    assert result.exit_code == 124
    assert repository.get_codex_thread("oc_1") is None


async def test_app_server_failure_has_actionable_message_and_error_id(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    repository = Repository(settings.database_path)
    repository.initialize()
    server = FakeAppServer()

    async def start_turn(params, timeout, on_progress=None, on_started=None):
        del params, timeout, on_progress, on_started
        raise AppServerError("Codex app-server connection closed")

    server.start_turn = start_turn  # type: ignore[method-assign]
    agent = CodexAgent(settings, repository, server)  # type: ignore[arg-type]

    result = await agent.run("oc_1", "请求", request_id="om_1")

    assert "原因：Codex 服务连接意外中断。" in result.message
    assert "建议：发送 /new 开启新会话后重试。" in result.message
    assert "错误编号：" in result.message
    assert "本机日志：/root/lark-cli-gateway/logs/api.log" in result.message


def test_app_server_stream_limit_supports_large_image_events() -> None:
    assert APP_SERVER_STREAM_LIMIT == 64 * 1024 * 1024


async def test_interrupts_app_server_turn_on_execution_timeout() -> None:
    server = CodexAppServer()
    requests: list[tuple[str, dict[str, object], int]] = []

    async def request(method, params, timeout=30):
        requests.append((method, params, timeout))
        if method == "turn/start":
            return {"turn": {"id": "turn_1"}}
        return {}

    server.request = request  # type: ignore[method-assign]

    with pytest.raises(TurnExecutionTimeout):
        await server.start_turn({"threadId": "thread_1"}, timeout=0)

    assert requests == [
        ("turn/start", {"threadId": "thread_1"}, 30),
        ("turn/interrupt", {"threadId": "thread_1", "turnId": "turn_1"}, 5),
    ]


async def test_interrupts_matching_active_request(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    repository = Repository(settings.database_path)
    repository.initialize()
    server = FakeAppServer()
    started = asyncio.Event()
    interrupted = asyncio.Event()

    async def start_turn(params, timeout, on_progress=None, on_started=None):
        del timeout, on_progress
        thread_id = str(params["threadId"])
        if on_started:
            await on_started(thread_id, "turn_1")
        started.set()
        await interrupted.wait()
        return TurnOutcome(thread_id, "turn_1", "interrupted", "")

    async def interrupt_turn(thread_id: str, turn_id: str) -> None:
        server.interrupts.append((thread_id, turn_id))
        interrupted.set()

    server.start_turn = start_turn  # type: ignore[method-assign]
    server.interrupt_turn = interrupt_turn  # type: ignore[method-assign]
    agent = CodexAgent(settings, repository, server)  # type: ignore[arg-type]

    task = asyncio.create_task(agent.run("oc_1", "长任务", request_id="om_1"))
    await started.wait()

    assert not await agent.interrupt("oc_1", "om_other")
    assert await agent.interrupt("oc_1", "om_1")
    result = await task

    assert server.interrupts == [("thread_1", "turn_1")]
    assert result.status == "interrupted"
    assert result.exit_code == 130


async def test_interrupts_queued_turn_without_waiting_for_active_turn(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    repository = Repository(settings.database_path)
    repository.initialize()
    server = FakeAppServer()
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def start_turn(params, timeout, on_progress=None, on_started=None):
        del timeout, on_progress
        thread_id = str(params["threadId"])
        server.turn_thread_ids.append(thread_id)
        turn_id = f"turn_{len(server.turn_thread_ids)}"
        if on_started:
            await on_started(thread_id, turn_id)
        if turn_id == "turn_1":
            first_started.set()
            await release_first.wait()
        return TurnOutcome(
            thread_id,
            turn_id,
            "completed",
            json.dumps({"status": "completed", "message": "完成"}),
        )

    server.start_turn = start_turn  # type: ignore[method-assign]
    agent = CodexAgent(settings, repository, server)  # type: ignore[arg-type]

    first = asyncio.create_task(agent.run("oc_1", "第一个请求", request_id="om_1"))
    await first_started.wait()
    second = asyncio.create_task(agent.run("oc_1", "第二个请求", request_id="om_2"))
    await asyncio.sleep(0)

    # Interrupt queued om_2 (even with empty chat_id fallback) while om_1 is still running
    assert await agent.interrupt("", "om_2")
    second_result = await asyncio.wait_for(second, timeout=1)
    assert second_result.status == "interrupted"
    assert second_result.exit_code == 130
    assert server.turn_thread_ids == ["thread_1"]

    release_first.set()
    first_result = await first
    assert first_result.status == "completed"


async def test_codex_cancel_grace_unblocks_when_backend_never_completes() -> None:
    server = CodexAppServer(cancel_grace_seconds=0.05)

    async def request(method, params, timeout=30):
        del params, timeout
        if method == "turn/start":
            return {"turn": {"id": "turn_hung"}}
        return {}

    server.request = request  # type: ignore[method-assign]

    async def on_started(thread_id: str, turn_id: str) -> None:
        asyncio.get_running_loop().call_later(
            0.01,
            lambda: asyncio.create_task(server.interrupt_turn(thread_id, turn_id)),
        )

    outcome = await asyncio.wait_for(
        server.start_turn({"threadId": "thread_1"}, timeout=60, on_started=on_started),
        timeout=1,
    )
    assert outcome.status == "interrupted"
    assert "turn_hung" in server._abandoned_turns


async def test_reset_interrupts_active_turn_and_deletes_thread(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    repository = Repository(settings.database_path)
    repository.initialize()
    server = FakeAppServer()
    started = asyncio.Event()
    interrupted = asyncio.Event()

    async def start_turn(params, timeout, on_progress=None, on_started=None):
        del timeout, on_progress
        thread_id = str(params["threadId"])
        if on_started:
            await on_started(thread_id, "turn_1")
        started.set()
        await interrupted.wait()
        return TurnOutcome(thread_id, "turn_1", "interrupted", "")

    async def interrupt_turn(thread_id: str, turn_id: str) -> None:
        server.interrupts.append((thread_id, turn_id))
        interrupted.set()

    server.start_turn = start_turn  # type: ignore[method-assign]
    server.interrupt_turn = interrupt_turn  # type: ignore[method-assign]
    agent = CodexAgent(settings, repository, server)  # type: ignore[arg-type]
    running = asyncio.create_task(agent.run("oc_1", "长任务", request_id="om_1"))

    await started.wait()
    assert await agent.reset("oc_1")
    await running

    assert server.interrupts == [("thread_1", "turn_1")]
    assert repository.get_codex_thread("oc_1") is None


async def test_app_server_is_not_ready_after_response_stream_closes() -> None:
    server = CodexAppServer()
    server._process = type("Process", (), {"returncode": None})()  # type: ignore[assignment]
    server._reader_task = asyncio.create_task(asyncio.sleep(0))

    await server._reader_task

    assert not server.is_ready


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
