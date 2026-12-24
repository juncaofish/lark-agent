import json
from datetime import UTC, datetime
from pathlib import Path
from textwrap import dedent

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.database import Repository
from app.models import CardActionEvent, CommandResult, MenuEvent, MessageEvent
from app.services.agent_router import AgentRouter
from app.services.agy_acp_server import AgyAcpServer
from app.services.agy_agent import AgyAgent
from app.services.application import GatewayService
from app.services.codex_agent import CodexAgent
from app.services.codex_app_server import TurnOutcome
from app.services.command_policy import ParsedInput, parse_input
from app.services.model_catalog import (
    build_model_catalog_view,
    resolve_model_selection,
    search_model_options,
)
from app.services.usage_service import (
    UsageService,
    parse_agy_usage_json,
    parse_codex_rate_limits,
)

DOMAINS = frozenset({"calendar", "im", "task"})


def _make_settings(tmp_path: Path, **overrides: object) -> Settings:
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
        "allowed_senders": frozenset({"ou_allowed"}),
        "admin_token": SecretStr("secret"),
        "database_path": tmp_path / "gateway.db",
        "worker_heartbeat_file": tmp_path / "heartbeat",
        "worker_ready_file": tmp_path / "ready",
        "codex_agent_dir": agent_dir,
    }
    params.update(overrides)
    return Settings(**params)  # type: ignore[arg-type]


def test_slash_commands_parsing() -> None:
    assert parse_input("/model", "lark", DOMAINS, require_prefix=False) == ParsedInput("model")
    assert parse_input("/models", "lark", DOMAINS, require_prefix=False) == ParsedInput("model")
    assert parse_input("/model list", "lark", DOMAINS, require_prefix=False) == ParsedInput(
        "model"
    )
    assert parse_input(
        "/model GPT 6.3 Astra", "lark", DOMAINS, require_prefix=False
    ) == ParsedInput("model", query="GPT 6.3 Astra")
    assert parse_input(
        "/models opus high", "lark", DOMAINS, require_prefix=False
    ) == ParsedInput("model", query="opus high")
    assert parse_input(
        "切换模型 GPT 6.3 Astra", "lark", DOMAINS, require_prefix=False
    ) == ParsedInput("model", query="GPT 6.3 Astra")
    assert parse_input("/usage", "lark", DOMAINS, require_prefix=False) == ParsedInput("usage")
    assert parse_input("/quota", "lark", DOMAINS, require_prefix=False) == ParsedInput("usage")
    assert parse_input("/usage agy", "lark", DOMAINS, require_prefix=False) == ParsedInput(
        "usage", query="agy"
    )
    assert parse_input("额度", "lark", DOMAINS, require_prefix=False) == ParsedInput("usage")
    assert parse_input("lark usage codex", "lark", DOMAINS, require_prefix=True) == ParsedInput(
        "usage", query="codex"
    )
    assert parse_input("/new", "lark", DOMAINS, require_prefix=False) == ParsedInput("reset")
    assert parse_input("/stop", "lark", DOMAINS, require_prefix=False) == ParsedInput("stop")
    assert parse_input("/status", "lark", DOMAINS, require_prefix=False) == ParsedInput("status")
    assert parse_input("/help", "lark", DOMAINS, require_prefix=False) == ParsedInput("help")

    # Group @mention works seamlessly
    assert parse_input(
        "@Buddy /model neon-high",
        "lark",
        DOMAINS,
        ({"name": "Buddy"},),
        require_prefix=False,
    ) == ParsedInput("model", query="neon-high")
    assert parse_input(
        "@Buddy /usage",
        "lark",
        DOMAINS,
        ({"name": "Buddy"},),
        require_prefix=False,
    ) == ParsedInput("usage")

    # Unmentioned group chat without prefix ignores bare slash commands
    assert parse_input("/model", "lark", DOMAINS, require_prefix=True) is None
    assert parse_input("/usage", "lark", DOMAINS, require_prefix=True) is None

    # Natural language sentences must continue routing to agent
    nl_model = parse_input(
        "model architecture for transformer", "lark", DOMAINS, require_prefix=False
    )
    assert nl_model is not None and nl_model.kind == "agent"
    nl_quota = parse_input("额度不够了怎么升级套餐？", "lark", DOMAINS, require_prefix=False)
    assert nl_quota is not None and nl_quota.kind == "agent"


def test_fuzzy_and_grouped_model_resolution(tmp_path: Path) -> None:
    config = _make_settings(tmp_path)

    # Human readable & multi-token resolution
    astra = resolve_model_selection("GPT 6.3 Astra", config)
    assert astra is not None
    assert (astra.backend, astra.model) == ("codex", "gpt-6.3-astra")
    assert astra.short_label == "Codex 6.3-Astra"

    astra_short = resolve_model_selection("6.3", config)
    assert astra_short is not None
    assert (astra_short.backend, astra_short.model) == ("codex", "gpt-6.3-astra")

    opus_high = resolve_model_selection("opus high", config)
    assert opus_high is not None
    assert (opus_high.backend, opus_high.model) == ("agy", "claude-opus-5-5-high")

    # "neon high" must match gemini-4-neon-high and NOT collide with xhigh
    neon_high = resolve_model_selection("neon high", config)
    assert neon_high is not None
    assert neon_high.model == "gemini-4-neon-high"

    helium = resolve_model_selection("helium-high", config)
    assert helium is not None
    assert helium.model == "gemini-helium-high"

    # Ambiguous partial query returns None from resolve_model_selection, multiple in search
    assert resolve_model_selection("6.2", config) is None
    candidates = search_model_options("6.2", config)
    assert {c.model for c in candidates} == {"gpt-6.2-astra", "gpt-6.2-sol"}

    view = build_model_catalog_view(
        config,
        live_codex_models=(("gpt-6.3-astra", "GPT-6.3-Astra"), ("gpt-6.4-nova", "GPT-6.4-Nova")),
    )
    assert any(g.group_id == "codex" for g in view.groups)
    assert any(g.group_id == "agy_gemini" for g in view.groups)
    assert any(g.group_id == "agy_claude" for g in view.groups)
    nova = resolve_model_selection("6.4 nova", config, extra_options=view.all_options)
    assert nova is not None
    assert (nova.backend, nova.model) == ("codex", "gpt-6.4-nova")


def test_usage_parsers_codex_and_agy() -> None:
    codex_payload: dict[str, object] = {
        "ordinaryUsageAllowed": True,
        "rateLimitsByLimitId": {
            "codex": {
                "limitId": "codex",
                "planType": "plus",
                "primary": {
                    "usedPercent": 4,
                    "windowDurationMins": 300,
                    "resetsAt": 1798086854,
                },
                "secondary": {
                    "usedPercent": 12.5,
                    "windowDurationMins": 10080,
                    "resetsAt": 1798374927,
                },
            }
        },
    }
    codex_snap = parse_codex_rate_limits(codex_payload)
    assert codex_snap.available is True
    assert codex_snap.plan == "Plus"
    assert len(codex_snap.groups) == 1
    b0, b1 = codex_snap.groups[0].buckets
    assert (b0.label, b0.remaining_percent) == ("5 小时额度", 96.0)
    assert (b1.label, b1.remaining_percent) == ("周额度", 87.5)

    agy_stdout = json.dumps(
        {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "description": "Models within this group: Gemini Neon, Gemini Carbon",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.682,
                                    "reset_time": "2026-12-25T05:03:14Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.873,
                                    "reset_time": "2026-12-24T04:58:26Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {
                                    "id": "3p-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 1,
                                }
                            ],
                        },
                    ]
                },
            },
        }
    )
    # Include leading spinner output before JSON
    agy_snap = parse_agy_usage_json("⠋ Fetching...\r" + agy_stdout)
    assert agy_snap.available is True
    assert len(agy_snap.groups) == 2
    # Sorted 5h first, weekly second
    assert agy_snap.groups[0].buckets[0].window == "5h"
    assert agy_snap.groups[0].buckets[0].remaining_percent == 87.3
    assert agy_snap.groups[0].buckets[1].window == "weekly"
    assert agy_snap.groups[0].buckets[1].remaining_percent == 68.2
    assert agy_snap.groups[1].buckets[0].remaining_percent == 100.0
    assert agy_snap.groups[1].buckets[0].reset_at is None


@pytest.mark.asyncio
async def test_codex_mid_thread_model_switch_back_to_default(tmp_path: Path) -> None:
    config = _make_settings(tmp_path)
    repository = Repository(config.database_path)
    repository.initialize()

    class StubAppServer:
        is_ready = True

        def __init__(self) -> None:
            self.turn_params: list[dict[str, object]] = []

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def request(
            self, method: str, params: dict[str, object], timeout: int = 30
        ) -> dict[str, object]:
            del timeout
            if method == "thread/start":
                return {"thread": {"id": "th_1"}}
            if method == "model/list":
                return {
                    "data": [
                        {"id": "gpt-6.3-astra", "displayName": "GPT-6.3-Astra", "hidden": False},
                        {"id": "hidden-m", "displayName": "Hidden", "hidden": True},
                    ]
                }
            if method == "account/rateLimits/read":
                return {
                    "rateLimits": {
                        "planType": "plus",
                        "primary": {"usedPercent": 15, "windowDurationMins": 300},
                    }
                }
            return {"thread": {"id": params.get("threadId", "th_1")}}

        async def start_turn(
            self, params: dict[str, object], timeout: int, on_progress=None, on_started=None
        ) -> TurnOutcome:
            del timeout, on_progress
            self.turn_params.append(params)
            if on_started:
                await on_started(str(params["threadId"]), "t_1")
            return TurnOutcome(
                str(params["threadId"]),
                "t_1",
                "completed",
                json.dumps({"status": "completed", "message": "ok", "confirmation_argv": []}),
            )

    server = StubAppServer()
    agent = CodexAgent(config, repository, server)  # type: ignore[arg-type]

    models = await agent.list_models(only_if_ready=True)
    assert models == (("gpt-6.3-astra", "GPT-6.3-Astra"),)

    # Turn 1 on custom model gpt-6.3-astra
    await agent.run("oc_1", "hi", model="gpt-6.3-astra")
    assert server.turn_params[-1].get("model") == "gpt-6.3-astra"

    # Turn 2 switching back to settings.codex_model on the SAME thread must pass model override
    await agent.run("oc_1", "back", model=config.codex_model)
    assert server.turn_params[-1].get("model") == config.codex_model


@pytest.mark.asyncio
async def test_gateway_slash_model_and_usage_end_to_end(tmp_path: Path) -> None:
    fake_agy = tmp_path / "fake_agy_usage.py"
    fake_agy.write_text(
        dedent(
            """\
            #!/usr/bin/env python3
            import json
            import sys

            if sys.argv[1:2] == ["usage"]:
                print(json.dumps({
                    "status": "SUCCESS",
                    "command": {
                        "name": "usage",
                        "data": {
                            "groups": [{
                                "name": "Gemini Models",
                                "buckets": [{
                                    "id": "g-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.12,
                                    "reset_time": "2026-12-24T12:00:00Z",
                                }]
                            }]
                        }
                    }
                }))
                sys.exit(0)
            sys.exit(1)
            """
        ),
        encoding="utf-8",
    )
    fake_agy.chmod(0o755)

    config = _make_settings(tmp_path, agy_bin=str(fake_agy))
    repository = Repository(config.database_path)
    repository.initialize()

    class StubFeishu:
        def __init__(self) -> None:
            self.card_replies: list[tuple[str, dict[str, object]]] = []
            self.card_updates: list[tuple[str, dict[str, object]]] = []
            self.sent_cards: list[tuple[str, dict[str, object], str]] = []

        async def reply_text(self, message_id: str, text: str) -> str:
            del message_id, text
            return "om_txt"

        async def reply_card(self, message_id: str, card: dict[str, object]) -> str:
            self.card_replies.append((message_id, card))
            return "om_card_1"

        async def update_card(self, message_id: str, card: dict[str, object]) -> None:
            self.card_updates.append((message_id, card))

        async def send_card_to_user(
            self, user_id: str, card: dict[str, object], event_id: str
        ) -> str:
            self.sent_cards.append((user_id, card, event_id))
            return "oc_1"

        async def add_reaction(self, message_id: str, emoji_type: str) -> str:
            del message_id, emoji_type
            return "rx"

        async def remove_reaction(self, message_id: str, reaction_id: str) -> None:
            del message_id, reaction_id

    class StubRunner:
        async def run(self, argv: tuple[str, ...]) -> CommandResult:
            return CommandResult(argv, 0, '{"ok":true,"data":{}}', "", 1)

    class StubCodexAppServer:
        is_ready = True

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def request(
            self, method: str, params: dict[str, object], timeout: int = 30
        ) -> dict[str, object]:
            del params, timeout
            if method == "model/list":
                return {
                    "data": [
                        {"id": "gpt-6.3-astra", "displayName": "GPT-6.3-Astra", "hidden": False},
                        {"id": "gpt-6.2-astra", "displayName": "GPT-6.2-Astra", "hidden": False},
                        {"id": "gpt-6.2-sol", "displayName": "GPT-6.2-Sol", "hidden": False},
                    ]
                }
            if method == "account/rateLimits/read":
                return {
                    "ordinaryUsageAllowed": True,
                    "rateLimits": {
                        "planType": "plus",
                        "primary": {
                            "usedPercent": 6,
                            "windowDurationMins": 300,
                            "resetsAt": int(datetime(2026, 12, 24, 8, 0, tzinfo=UTC).timestamp()),
                        },
                    },
                }
            return {}

    codex_agent = CodexAgent(config, repository, StubCodexAppServer())  # type: ignore[arg-type]
    agy_agent = AgyAgent(config, repository, AgyAcpServer(agy_bin=str(fake_agy)))
    router = AgentRouter(config, repository, codex_agent, agy_agent)
    feishu = StubFeishu()
    usage_service = UsageService(
        agy_bin=str(fake_agy), codex_reader=router.read_codex_rate_limits
    )
    service = GatewayService(
        config,
        repository,
        StubRunner(),  # type: ignore[arg-type]
        feishu,  # type: ignore[arg-type]
        router,  # type: ignore[arg-type]
        usage=usage_service,
    )

    # 1. `/model GPT 6.3 Astra` switches immediately to Codex gpt-6.3-astra
    await service.handle_message(
        MessageEvent("m_s1", "ou_allowed", "oc_1", "p2p", "text", "/model GPT 6.3 Astra")
    )
    assert repository.get_chat_model_preference("oc_1") == ("codex", "gpt-6.3-astra")
    switched_card = feishu.card_replies[-1][1]
    assert switched_card["header"]["text_tag_list"][0]["text"]["content"] == "已切换"  # type: ignore[index]
    assert switched_card["header"]["text_tag_list"][1]["text"]["content"] == "Codex 6.3-Astra"  # type: ignore[index]

    # 2. Ambiguous `/models 6.2` lists matching candidate buttons without mutating selection
    await service.handle_message(
        MessageEvent("m_s2", "ou_allowed", "oc_1", "p2p", "text", "/models 6.2")
    )
    assert repository.get_chat_model_preference("oc_1") == ("codex", "gpt-6.3-astra")
    ambig_card = feishu.card_replies[-1][1]
    cand_ids = [
        el.get("element_id")
        for el in ambig_card["body"]["elements"]  # type: ignore[index]
        if isinstance(el, dict) and str(el.get("element_id", "")).startswith("mdl_cand_")
    ]
    assert len(cand_ids) == 2

    # 3. Switch to AGY model via `/model opus high`, then run `/usage`
    await service.handle_message(
        MessageEvent("m_s3", "ou_allowed", "oc_1", "p2p", "text", "/model opus high")
    )
    assert repository.get_chat_model_preference("oc_1") == ("agy", "claude-opus-5-5-high")

    await service.handle_message(
        MessageEvent("m_s4", "ou_allowed", "oc_1", "p2p", "text", "/usage")
    )
    usage_card = feishu.card_replies[-1][1]
    assert usage_card["header"]["title"]["content"] == "Buddy 额度与用量"  # type: ignore[index]
    # Active backend is AGY with 12% remaining -> orange warning badge
    assert usage_card["header"]["template"] == "orange"  # type: ignore[index]
    body_md = usage_card["body"]["elements"][1]["content"]  # type: ignore[index]
    assert "Gemini Models" in body_md
    assert "剩余 12.0%" in body_md
    assert "Codex · Plus" in body_md
    assert "剩余 94.0%" in body_md
    # Active backend (AGY) appears before Codex
    assert body_md.index("AGY") < body_md.index("Codex · Plus")

    # 4. Card action `open_model_picker` flips usage card into model picker card in place
    await service.handle_card_action(
        CardActionEvent(
            event_id="evt_open_mdl",
            operator_id="ou_allowed",
            message_id="om_card_1",
            chat_id="oc_1",
            action_tag="button",
            action_value=json.dumps({"action": "open_model_picker"}),
        )
    )
    assert feishu.card_updates[-1][1]["header"]["title"]["content"] == "Buddy 模型切换"  # type: ignore[index]

    # 5. Card action `refresh_usage` shows loading card then updates with live usage card
    await service.handle_card_action(
        CardActionEvent(
            event_id="evt_ref_usage",
            operator_id="ou_allowed",
            message_id="om_card_1",
            chat_id="oc_1",
            action_tag="button",
            action_value=json.dumps({"action": "refresh_usage", "scope": "codex"}),
        )
    )
    assert feishu.card_updates[-2][1]["header"]["text_tag_list"][0]["text"]["content"] == "查询中"  # type: ignore[index]
    refreshed_md = feishu.card_updates[-1][1]["body"]["elements"][1]["content"]  # type: ignore[index]
    assert "Codex · Plus" in refreshed_md
    assert "Gemini Models" not in refreshed_md

    # 6. Menu event `usage` sends usage card to user
    await service.handle_menu_action(MenuEvent("evt_menu_u1", "usage", "ou_allowed"))
    assert feishu.sent_cards[-1][1]["header"]["title"]["content"] == "Buddy 额度与用量"  # type: ignore[index]
