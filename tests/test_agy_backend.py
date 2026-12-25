import asyncio
import json
import sys
from pathlib import Path
from textwrap import dedent

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.database import Repository
from app.models import AgentResult, CardActionEvent, CommandResult, MenuEvent, MessageEvent
from app.services.agent_router import AgentRouter
from app.services.agy_acp_server import AgyAcpServer
from app.services.agy_agent import AgyAgent
from app.services.application import GatewayService
from app.services.command_policy import ParsedInput, parse_input
from app.services.feishu_client import FeishuClient
from app.services.model_catalog import (
    build_model_catalog,
    default_model_option,
    resolve_model_selection,
)
from app.services.progress import ProgressEvent, ToolActivity


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir(exist_ok=True)
    (agent_dir / "AGENTS.md").write_text("You are Buddy.", encoding="utf-8")
    (agent_dir / "response.schema.json").write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {
                    "status": {"type": "string"},
                    "message": {"type": "string"},
                    "confirmation_argv": {"type": "array"},
                },
                "required": ["status", "message", "confirmation_argv"],
            }
        ),
        encoding="utf-8",
    )
    params: dict[str, object] = {
        "_env_file": None,
        "allowed_senders": frozenset({"ou_allowed"}),
        "admin_token": SecretStr("secret"),
        "database_path": tmp_path / "gateway.db",
        "worker_heartbeat_file": tmp_path / "heartbeat",
        "worker_ready_file": tmp_path / "ready",
        "codex_agent_dir": agent_dir,
    }
    params.update(overrides)
    return Settings(**params)  # type: ignore[arg-type]


def _write_fake_acp_script(tmp_path: Path) -> Path:
    script = tmp_path / "fake_agy.py"
    script.write_text(
        dedent(
            """\
            #!/usr/bin/env python3
            import json
            import sys
            import time

            if sys.argv[1:2] != ["acp"]:
                sys.exit(2)

            sessions = 0
            for raw in sys.stdin:
                msg = json.loads(raw)
                method = msg.get("method")
                req_id = msg.get("id")
                params = msg.get("params") or {}
                if method == "initialize":
                    out = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"protocolVersion": 1, "agentCapabilities": {}},
                    }
                    sys.stdout.write(json.dumps(out) + "\\n")
                    sys.stdout.flush()
                elif method == "session/new":
                    sessions += 1
                    out = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"sessionId": f"agy-sess-{sessions}"},
                    }
                    sys.stdout.write(json.dumps(out) + "\\n")
                    sys.stdout.flush()
                elif method in ("session/resume", "session/set_model", "session/close"):
                    if params.get("sessionId") == "broken-session":
                        out = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32000, "message": "not found"},
                        }
                    else:
                        out = {"jsonrpc": "2.0", "id": req_id, "result": {}}
                    sys.stdout.write(json.dumps(out) + "\\n")
                    sys.stdout.flush()
                elif method == "session/prompt":
                    sid = params["sessionId"]
                    blocks = params.get("prompt") or []
                    text = blocks[0].get("text", "") if blocks else ""
                    has_img = any(b.get("type") == "image" for b in blocks)
                    if "hang_on_cancel" in text:
                        # Consume session/cancel but intentionally never send a prompt result
                        cancel_line = sys.stdin.readline()
                        cancel_msg = json.loads(cancel_line)
                        assert cancel_msg.get("method") == "session/cancel"
                        time.sleep(5)
                        continue
                    if "cancel_me" in text:
                        # Wait for session/cancel notification
                        cancel_line = sys.stdin.readline()
                        cancel_msg = json.loads(cancel_line)
                        assert cancel_msg.get("method") == "session/cancel"
                        out = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {"stopReason": "cancelled"},
                        }
                        sys.stdout.write(json.dumps(out) + "\\n")
                        sys.stdout.flush()
                        continue

                    # Step 1 commentary
                    sys.stdout.write(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "method": "session/update",
                                "params": {
                                    "sessionId": sid,
                                    "update": {
                                        "sessionUpdate": "agent_message_chunk",
                                        "messageId": "step-1",
                                        "content": {"type": "text", "text": "正在查询日历"},
                                    },
                                },
                            }
                        )
                        + "\\n"
                    )
                    # Step 2 tool call + completion
                    sys.stdout.write(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "method": "session/update",
                                "params": {
                                    "sessionId": sid,
                                    "update": {
                                        "sessionUpdate": "tool_call",
                                        "toolCallId": "call_1",
                                        "name": "run_command",
                                        "kind": "execute",
                                        "status": "in_progress",
                                        "args": {"CommandLine": "lark-cli calendar +agenda"},
                                    },
                                },
                            }
                        )
                        + "\\n"
                    )
                    exit_code = 10 if "exit10_bad" in text else 0
                    sys.stdout.write(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "method": "session/update",
                                "params": {
                                    "sessionId": sid,
                                    "update": {
                                        "sessionUpdate": "tool_call_update",
                                        "toolCallId": "call_1",
                                        "name": "run_command",
                                        "kind": "execute",
                                        "status": "completed",
                                        "args": {"CommandLine": "lark-cli calendar +agenda"},
                                        "rawOutput": {
                                            "output": (
                                                f"Command exited with code {exit_code}.\\n\\n"
                                                "Command output:\\nagenda_ok\\n"
                                            ),
                                            "exit_code": exit_code,
                                        },
                                    },
                                },
                            }
                        )
                        + "\\n"
                    )
                    if "exit10_bad" in text:
                        reply_text = "非 JSON 文本"
                    elif "plain_reply" in text:
                        reply_text = "这是一条普通文本回复"
                    else:
                        msg_val = "收到图片" if has_img else "今日无会议"
                        reply_text = (
                            "```json\\n"
                            + json.dumps(
                                {
                                    "status": "completed",
                                    "message": msg_val,
                                    "confirmation_argv": [],
                                },
                                ensure_ascii=False,
                            )
                            + "\\n```"
                        )
                    sys.stdout.write(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "method": "session/update",
                                "params": {
                                    "sessionId": sid,
                                    "update": {
                                        "sessionUpdate": "agent_message_chunk",
                                        "messageId": "step-3",
                                        "content": {"type": "text", "text": reply_text},
                                    },
                                },
                            }
                        )
                        + "\\n"
                    )
                    sys.stdout.write(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "result": {"stopReason": "end_turn"},
                            }
                        )
                        + "\\n"
                    )
                    sys.stdout.flush()
            """
        ),
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def test_model_catalog_resolution(tmp_path: Path) -> None:
    config = _settings(tmp_path)
    assert [opt.key for opt in build_model_catalog(config)] == [
        "codex",
        "agy-neon-medium",
        "agy-carbon-medium",
        "agy-hydrogen-medium",
    ]
    default_opt = default_model_option(config)
    assert default_opt.backend == "agy"
    assert default_opt.model == "gemini-4-neon-medium"
    agy_opt = resolve_model_selection("agy", config)
    assert agy_opt is not None
    assert agy_opt.backend == "agy"
    assert agy_opt.model == "gemini-4-neon-medium"

    neon_opt = resolve_model_selection("neon-high", config)
    assert neon_opt is not None
    assert neon_opt.model == "gemini-4-neon-high"

    full_opt = resolve_model_selection("claude-opus-5-5-high", config)
    assert full_opt is not None
    assert full_opt.backend == "agy"
    assert full_opt.model == "claude-opus-5-5-high"

    custom_codex = resolve_model_selection("codex:o3-pro", config)
    assert custom_codex is not None
    assert custom_codex.backend == "codex"
    assert custom_codex.model == "o3-pro"

    assert resolve_model_selection("unknown_model", config) is None


def test_command_policy_model_commands() -> None:
    domains = frozenset({"calendar", "im", "task"})
    assert parse_input("模型", "lark", domains, require_prefix=False) == ParsedInput("model")
    assert parse_input("lark model", "lark", domains, require_prefix=True) == ParsedInput("model")
    assert parse_input("model agy", "lark", domains, require_prefix=False) == ParsedInput(
        "model", query="agy"
    )
    assert parse_input("模型 neon-high", "lark", domains, require_prefix=False) == ParsedInput(
        "model", query="neon-high"
    )
    assert parse_input("切换模型 默认", "lark", domains, require_prefix=False) == ParsedInput(
        "model", query="默认"
    )
    # Natural language sentences starting with 模型 must still go to the AI agent
    natural = parse_input("模型训练报告放在哪个文档里？", "lark", domains, require_prefix=False)
    assert natural is not None
    assert natural.kind == "agent"


async def test_agy_agent_end_to_end_and_cancel(tmp_path: Path) -> None:
    fake_agy = _write_fake_acp_script(tmp_path)
    config = _settings(tmp_path, agy_bin=str(fake_agy))
    repository = Repository(config.database_path)
    repository.initialize()
    server = AgyAcpServer(agy_bin=str(fake_agy))
    # Run via python interpreter explicitly if needed, script has shebang
    assert sys.executable
    agent = AgyAgent(config, repository, server)
    events: list[ProgressEvent] = []
    img = tmp_path / "sample.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    try:
        result = await agent.run(
            "oc_chat_1",
            "查一下今天日程",
            request_id="req_1",
            on_progress=events.append,
            image_paths=(img,),
            model="gemini-4-neon-medium",
        )
        assert result.status == "completed"
        assert result.message == "收到图片"
        assert repository.get_agy_session("oc_chat_1") == "agy-sess-1"
        assert any(isinstance(e, str) and "正在查询日历" in e for e in events)
        tool_events = [e for e in events if isinstance(e, ToolActivity)]
        assert len(tool_events) == 2
        assert tool_events[0].status == "running"
        assert tool_events[0].name == "执行命令 · lark-cli"
        assert tool_events[1].status == "completed"
        assert tool_events[1].output == "agenda_ok"
        assert tool_events[1].exit_code == 0

        # Plain-text fallback works when no exit-code-10 tool occurred
        plain = await agent.run("oc_chat_1", "plain_reply")
        assert plain.status == "completed"
        assert plain.message == "这是一条普通文本回复"

        # Exit-code-10 without valid JSON envelope must fail safely
        unsafe = await agent.run("oc_chat_1", "exit10_bad")
        assert unsafe.status == "failed"

        # Cancel mid-turn
        task = asyncio.create_task(agent.run("oc_chat_1", "cancel_me", request_id="req_cancel"))
        for _ in range(50):
            await asyncio.sleep(0.02)
            if await agent.interrupt("oc_chat_1", "req_cancel"):
                break
        cancelled = await task
        assert cancelled.status == "interrupted"
        assert cancelled.exit_code == 130

        # Cancel grace fallback when ACP ignores session/cancel
        server.cancel_grace_seconds = 0.05
        hung_started = asyncio.Event()
        orig_start_turn = server.start_turn

        async def wrapped_start_turn(*args, **kwargs):
            orig_cb = kwargs.get("on_started")

            async def notify_started(sid: str, tid: str) -> None:
                if orig_cb:
                    await orig_cb(sid, tid)
                hung_started.set()

            kwargs["on_started"] = notify_started
            return await orig_start_turn(*args, **kwargs)

        server.start_turn = wrapped_start_turn  # type: ignore[method-assign]
        hung_task = asyncio.create_task(
            agent.run("oc_chat_1", "hang_on_cancel", request_id="req_hung")
        )
        await asyncio.wait_for(hung_started.wait(), timeout=2)
        # Queue a second turn behind req_hung and cancel the queued turn immediately
        queued_task = asyncio.create_task(
            agent.run("oc_chat_1", "plain_reply", request_id="req_queued")
        )
        await asyncio.sleep(0)
        assert await agent.interrupt("oc_chat_1", "req_queued")
        queued_res = await asyncio.wait_for(queued_task, timeout=1)
        assert queued_res.status == "interrupted"

        assert await agent.interrupt("oc_chat_1", "req_hung")
        hung_res = await asyncio.wait_for(hung_task, timeout=1)
        assert hung_res.status == "interrupted"
        assert hung_res.exit_code == 130
        server.start_turn = orig_start_turn  # type: ignore[method-assign]

        # Reset clears SQLite session
        assert await agent.reset("oc_chat_1") is True
        assert repository.get_agy_session("oc_chat_1") is None
    finally:
        await agent.stop()


async def test_agent_router_switches_per_chat_and_isolates_sessions(tmp_path: Path) -> None:
    config = _settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()

    class StubBackend:
        def __init__(self, name: str):
            self.name = name
            self.is_ready = True
            self.calls: list[tuple[str, str, str | None, str]] = []
            self.resets: list[str] = []

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def reset(self, chat_id: str) -> bool:
            self.resets.append(chat_id)
            return True

        async def interrupt(self, chat_id: str, request_id: str | None = None) -> bool:
            del chat_id, request_id
            return False

        async def run(
            self,
            chat_id: str,
            request: str,
            request_id: str = "",
            on_progress=None,
            image_paths=(),
            model: str | None = None,
            chat_type: str = "",
        ) -> AgentResult:
            del request_id, on_progress, image_paths
            self.calls.append((chat_id, request, model, chat_type))
            return AgentResult("completed", f"{self.name}:{model}")

    codex_stub = StubBackend("codex")
    agy_stub = StubBackend("agy")
    router = AgentRouter(
        config,
        repository,
        codex_stub,  # type: ignore[arg-type]
        agy_stub,  # type: ignore[arg-type]
    )

    res1 = await router.run("oc_1", "hello")
    assert res1.message == "agy:gemini-4-neon-medium"

    codex_option = resolve_model_selection("codex", config)
    assert codex_option is not None
    await router.set_chat_selection("oc_1", codex_option)
    res_codex = await router.run("oc_1", "on_codex")
    assert res_codex.message == f"codex:{config.codex_model}"

    agy_option = resolve_model_selection("agy-neon-high", config)
    assert agy_option is not None
    await router.set_chat_selection("oc_1", agy_option)

    res2 = await router.run("oc_1", "world", chat_type="group")
    assert res2.message == "agy:gemini-4-neon-high"
    assert agy_stub.calls[-1] == ("oc_1", "world", "gemini-4-neon-high", "group")
    agy_prompt = AgyAgent(
        config,
        repository,
        AgyAcpServer(agy_bin="agy"),
    )._build_prompt("总结群聊", chat_id="oc_1", chat_type="group", request_id="om_1")
    assert "<feishu_chat_context>" in agy_prompt
    assert "chat_type: group" in agy_prompt
    assert "chat_id: oc_1" in agy_prompt
    assert "trigger_message_id: om_1" in agy_prompt
    await router.reset("oc_1")
    assert agy_stub.resets == ["oc_1"]
    assert codex_stub.resets == ["oc_1"]


@pytest.mark.asyncio
async def test_cross_backend_incremental_bridge_and_reset_guardrails(tmp_path: Path) -> None:
    config = _settings(tmp_path, agent_backend="codex")
    repository = Repository(config.database_path)
    repository.initialize()

    class RecordingBackend:
        def __init__(self, name: str):
            self.name = name
            self.is_ready = True
            self.prompts: list[str] = []
            self.resets: list[str] = []
            self.next_result = AgentResult("completed", f"{name} 回复")

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def reset(self, chat_id: str) -> bool:
            self.resets.append(chat_id)
            return True

        async def interrupt(self, chat_id: str, request_id: str | None = None) -> bool:
            del chat_id, request_id
            return False

        async def run(
            self,
            chat_id: str,
            request: str,
            request_id: str = "",
            on_progress=None,
            image_paths=(),
            model: str | None = None,
            chat_type: str = "",
        ) -> AgentResult:
            del chat_id, request_id, on_progress, image_paths, model, chat_type
            self.prompts.append(request)
            return self.next_result

    class StubFeishu:
        async def reply_text(self, message_id: str, text: str) -> str:
            del message_id, text
            return "om_r"

        async def reply_card(self, message_id: str, card: dict[str, object]) -> str:
            del message_id, card
            return "om_c"

        async def update_card(self, message_id: str, card: dict[str, object]) -> None:
            del message_id, card

        async def send_card_to_user(
            self, user_id: str, card: dict[str, object], event_id: str
        ) -> str:
            del user_id, card, event_id
            return "oc_1"

        async def add_reaction(self, message_id: str, emoji_type: str) -> str:
            del message_id, emoji_type
            return "rx"

        async def remove_reaction(self, message_id: str, reaction_id: str) -> None:
            del message_id, reaction_id

    class StubRunner:
        async def run(self, argv: tuple[str, ...]) -> CommandResult:
            return CommandResult(argv, 0, '{"ok":true,"data":{}}', "", 1)

    codex_backend = RecordingBackend("Codex")
    agy_backend = RecordingBackend("AGY")
    router = AgentRouter(
        config,
        repository,
        codex_backend,  # type: ignore[arg-type]
        agy_backend,  # type: ignore[arg-type]
    )
    service = GatewayService(
        config,
        repository,
        StubRunner(),  # type: ignore[arg-type]
        StubFeishu(),  # type: ignore[arg-type]
        router,  # type: ignore[arg-type]
    )

    # 1. Turn 1 on Codex (no bridge history yet)
    codex_backend.next_result = AgentResult("completed", "下午3点有架构评审会")
    await service.handle_message(
        MessageEvent("m1", "ou_allowed", "oc_1", "p2p", "text", "今天下午有什么会")
    )
    assert "<cross_backend_history>" not in codex_backend.prompts[-1]

    # 2. Failed turn on Codex must NOT pollute bridge history
    codex_backend.next_result = AgentResult("failed", "内部错误", exit_code=1)
    await service.handle_message(
        MessageEvent("m2", "ou_allowed", "oc_1", "p2p", "text", "这条会失败")
    )

    # 3. Switch to AGY -> Turn 3 receives Turn 1 (and NOT failed Turn 2)
    await service.handle_message(
        MessageEvent("m3", "ou_allowed", "oc_1", "p2p", "text", "model agy")
    )
    agy_backend.next_result = AgentResult("completed", "已为你查到评审会议程")
    await service.handle_message(
        MessageEvent("m4", "ou_allowed", "oc_1", "p2p", "text", "帮我看看刚才那个会的议程")
    )
    assert "<cross_backend_history>" in agy_backend.prompts[-1]
    assert "下午3点有架构评审会" in agy_backend.prompts[-1]
    assert "内部错误" not in agy_backend.prompts[-1]

    # 4. Consecutive Turn 4 on AGY (even switching AGY models) must NOT re-inject
    await service.handle_message(
        MessageEvent("m5", "ou_allowed", "oc_1", "p2p", "text", "model neon-high")
    )
    await service.handle_message(
        MessageEvent("m6", "ou_allowed", "oc_1", "p2p", "text", "再总结成三点")
    )
    assert "<cross_backend_history>" not in agy_backend.prompts[-1]

    # 5. Switch back to Codex -> receives ONLY the AGY delta turns
    await service.handle_message(
        MessageEvent("m7", "ou_allowed", "oc_1", "p2p", "text", "model codex")
    )
    codex_backend.next_result = AgentResult("completed", "好的")
    await service.handle_message(
        MessageEvent("m8", "ou_allowed", "oc_1", "p2p", "text", "继续")
    )
    assert "<cross_backend_history>" in codex_backend.prompts[-1]
    assert "已为你查到评审会议程" in codex_backend.prompts[-1]
    assert "下午3点有架构评审会" not in codex_backend.prompts[-1]

    # 6. Reset (`新会话`) clears both backends AND wipes bridge turns (no zombie history)
    await service.handle_message(
        MessageEvent("m9", "ou_allowed", "oc_1", "p2p", "text", "新会话")
    )
    assert codex_backend.resets == ["oc_1"]
    assert agy_backend.resets == ["oc_1"]
    await service.handle_message(
        MessageEvent("m10", "ou_allowed", "oc_1", "p2p", "text", "model agy")
    )
    await service.handle_message(
        MessageEvent("m11", "ou_allowed", "oc_1", "p2p", "text", "全新话题")
    )
    assert "<cross_backend_history>" not in agy_backend.prompts[-1]


@pytest.mark.asyncio
async def test_feishu_model_menu_card_and_chat_switching(tmp_path: Path) -> None:
    config = _settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()

    class StubFeishu:
        def __init__(self) -> None:
            self.card_replies: list[tuple[str, dict[str, object]]] = []
            self.card_updates: list[tuple[str, dict[str, object]]] = []
            self.sent_cards: list[tuple[str, dict[str, object], str]] = []
            self.replies: list[tuple[str, str]] = []

        async def reply_text(self, message_id: str, text: str) -> str:
            self.replies.append((message_id, text))
            return "om_reply"

        async def reply_card(self, message_id: str, card: dict[str, object]) -> str:
            self.card_replies.append((message_id, card))
            return "om_card"

        async def update_card(self, message_id: str, card: dict[str, object]) -> None:
            self.card_updates.append((message_id, card))

        async def send_card_to_user(
            self, user_id: str, card: dict[str, object], event_id: str
        ) -> str:
            self.sent_cards.append((user_id, card, event_id))
            return "oc_1"

        async def add_reaction(self, message_id: str, emoji_type: str) -> str:
            del message_id, emoji_type
            return "rx_1"

        async def remove_reaction(self, message_id: str, reaction_id: str) -> None:
            del message_id, reaction_id

    class StubRunner:
        def __init__(self) -> None:
            self.calls: list[tuple[str, ...]] = []

        async def run(self, argv: tuple[str, ...]) -> CommandResult:
            self.calls.append(argv)
            return CommandResult(argv, 0, '{"ok":true,"data":{"chat_id":"oc_1"}}', "", 1)

    class StubAgent:
        async def run(self, chat_id: str, query: str, **kwargs: object) -> AgentResult:
            del chat_id, query, kwargs
            return AgentResult("completed", "来自 AGY 的回复")

        async def interrupt(self, chat_id: str, request_id: str | None = None) -> bool:
            del chat_id, request_id
            return False

        async def reset(self, chat_id: str) -> bool:
            del chat_id
            return True

    feishu = StubFeishu()
    runner = StubRunner()
    service = GatewayService(
        config,
        repository,
        runner,  # type: ignore[arg-type]
        feishu,  # type: ignore[arg-type]
        StubAgent(),  # type: ignore[arg-type]
    )

    # 1. Menu `switch_model` sends interactive model card
    await service.handle_menu_action(MenuEvent("evt_m1", "switch_model", "ou_allowed"))
    assert len(feishu.sent_cards) == 1
    assert feishu.sent_cards[0][1]["header"]["title"]["content"] == "Buddy 模型切换"  # type: ignore[index]

    # 2. Submenu `model:agy-carbon-low` switches preference directly
    await service.handle_menu_action(MenuEvent("evt_m2", "model:agy-carbon-low", "ou_allowed"))
    assert repository.get_chat_model_preference("oc_1") == ("agy", "gemini-4-carbon-low")

    # 3. Interactive card button click switches to `agy-neon-high` and updates card in place
    await service.handle_card_action(
        CardActionEvent(
            event_id="evt_c1",
            operator_id="ou_allowed",
            message_id="om_card",
            chat_id="oc_1",
            action_tag="button",
            action_value=json.dumps({"action": "select_model", "model_key": "agy-neon-high"}),
        )
    )
    assert repository.get_chat_model_preference("oc_1") == ("agy", "gemini-4-neon-high")
    assert feishu.card_updates[-1][1]["header"]["text_tag_list"][0]["text"]["content"] == "已切换"  # type: ignore[index]

    # 4. Subsequent natural-language query displays model tag on progress & final cards
    await service.handle_message(
        MessageEvent("om_q1", "ou_allowed", "oc_1", "p2p", "text", "帮我总结一下")
    )
    tags = feishu.card_updates[-1][1]["header"]["text_tag_list"]  # type: ignore[index]
    assert [t["text"]["content"] for t in tags] == ["已完成", "AGY Neon-High"]

    # 5. Chat command `model default` clears custom preference
    await service.handle_message(
        MessageEvent("om_q2", "ou_allowed", "oc_1", "p2p", "text", "model default")
    )
    assert repository.get_chat_model_preference("oc_1") is None
    assert len(build_model_catalog(config)) == 4

    # 6. Verify FeishuClient.send_card_to_user CLI invocation
    real_feishu = FeishuClient(runner)  # type: ignore[arg-type]
    sent_chat = await real_feishu.send_card_to_user("ou_allowed", {"schema": "2.0"}, "evt_x")
    assert sent_chat == "oc_1"
    assert "--msg-type" in runner.calls[-1]
    assert "interactive" in runner.calls[-1]
