import json

import pytest

from app.services.codex_app_server import CodexAppServer, _display_value, _progress_event
from app.services.progress import ProgressState, ToolActivity
from app.services.status_card import build_progress_card, build_result_card


def test_notification_updates_same_call_and_keeps_repeated_invocations() -> None:
    server = CodexAppServer()
    state = ProgressState()
    server._thread_progress_callbacks["thread"] = state.update
    for item_id in ("one", "two"):
        for method in ("item/started", "item/completed"):
            server._handle_notification(
                {
                    "method": method,
                    "params": {
                        "threadId": "thread",
                        "turnId": "turn",
                        "item": {
                            "id": item_id,
                            "type": "commandExecution",
                            "command": "pwd",
                            "cwd": "/work",
                            "exitCode": 0,
                            "durationMs": 800,
                            "aggregatedOutput": "/work\n" if method == "item/completed" else None,
                        },
                    },
                }
            )
    assert state.total_calls == 2
    assert len(state.calls) == 2
    assert all(call.status == "completed" for call in state.calls.values())
    card = build_progress_card([], progress=state)
    panels = card["body"]["elements"][2]["elements"]
    assert len(panels) == 2
    assert panels[0]["element_id"] != panels[1]["element_id"]
    assert panels[0]["expanded"] is False
    assert "800ms" in panels[0]["header"]["title"]["content"]
    assert "退出码" in panels[0]["elements"][0]["content"]
    assert "/work" in panels[0]["elements"][0]["content"]


@pytest.mark.parametrize(
    "value",
    [
        {"password": "private-value", "nested": {"access_token": "private-value"}},
        'curl --api-key "private-value" https://example.com',
        "PASSWORD=private-value command",
        "Authorization: Bearer private-value",
        '{"content": [{"text": "token=private-value"}]}',
        "https://example.com?token=private-value",
    ],
)
def test_details_redact_sensitive_values(value: object) -> None:
    assert "private-value" not in _display_value(value, 2000)


def test_output_is_redacted_before_truncation_and_preserves_lines() -> None:
    text = _display_value("first\npassword=" + "private" * 500 + "\nlast", 40)
    assert "private" not in text
    assert text == "first\npassword=[已隐藏]\nlast"
    assert "内容已截断" in _display_value("line\n" * 100, 30)


@pytest.mark.parametrize(
    ("kind", "extra"),
    [
        ("commandExecution", {"exitCode": 1, "aggregatedOutput": "not found"}),
        ("mcpToolCall", {"status": "failed", "error": {"message": "not found"}}),
        (
            "dynamicToolCall",
            {
                "status": "completed",
                "success": False,
                "contentItems": [{"type": "inputText", "text": "not found"}],
            },
        ),
    ],
)
def test_failed_tool_keeps_error_details(kind: str, extra: dict) -> None:
    event = _progress_event("item/completed", {"item": {"id": "x", "type": kind, **extra}})
    assert isinstance(event, ToolActivity)
    assert event.status == "failed"
    assert "not found" in event.output


def test_commentary_does_not_claim_final_answer_is_being_prepared() -> None:
    assert (
        _progress_event(
            "item/completed",
            {
                "item": {
                    "type": "agentMessage",
                    "phase": "commentary",
                    "text": "正在检查日程。",
                }
            },
        )
        == "正在检查日程。"
    )
    assert (
        _progress_event(
            "item/completed",
            {
                "item": {
                    "type": "agentMessage",
                    "phase": "final_answer",
                    "text": "完成。",
                }
            },
        )
        is None
    )


def test_partial_completion_keeps_arguments_and_interrupted_calls() -> None:
    state = ProgressState()
    state.update(ToolActivity("a", "search", arguments="query", cwd="/work"))
    state.update(ToolActivity("b", "search"))
    state.update(ToolActivity("a", "search", status="completed", output="found"))
    state.finish(interrupted=True)
    assert state.calls["a"].arguments == "query"
    assert state.calls["a"].cwd == "/work"
    assert state.calls["a"].status == "completed"
    assert state.calls["b"].status == "interrupted"


def test_card_limits_bytes_and_preserves_active_call_and_literal_output() -> None:
    state = ProgressState()
    state.update(ToolActivity("active", "still running", arguments="<at id='all'>"))
    for i in range(100):
        state.update(
            ToolActivity(str(i), "search", status="completed", output="中_*`[link](url)" * 200)
        )
    assert len(state.calls) == 13
    card = build_result_card("结果" * 3000, progress=state)
    serialized = json.dumps(card, ensure_ascii=False)
    assert len(serialized.encode()) < 30000
    assert "still running" in serialized
    assert "```text" in serialized
    assert "&#95;" not in serialized
    assert "另有" in serialized
    assert card["body"]["elements"][1]["expanded"] is False


@pytest.mark.parametrize("kind", ["webSearch", "fileChange"])
def test_search_and_file_changes_have_inspectable_arguments(kind: str) -> None:
    event = _progress_event(
        "item/started",
        {
            "item": {
                "id": "x",
                "type": kind,
                "query": "example query",
                "changes": [{"path": "app.py", "diff": "+example change"}],
            }
        },
    )
    assert isinstance(event, ToolActivity)
    assert "example" in event.arguments


def test_new_completion_does_not_reorder_visible_calls() -> None:
    state = ProgressState()
    state.update(ToolActivity("a", "first"))
    state.update(ToolActivity("b", "second", status="completed"))
    panels = build_progress_card([], progress=state)["body"]["elements"][2]["elements"]
    assert "first" in panels[0]["header"]["title"]["content"]
    assert "second" in panels[1]["header"]["title"]["content"]


def test_mcp_error_result_is_not_shown_as_success() -> None:
    event = _progress_event(
        "item/completed",
        {
            "item": {
                "id": "x",
                "type": "mcpToolCall",
                "status": "completed",
                "result": {"isError": True, "content": [{"type": "text", "text": "failed"}]},
            }
        },
    )
    assert event.status == "failed"


def test_cookie_header_redacts_all_values() -> None:
    assert _display_value("Cookie: session=private; key=private", 100) == "Cookie: [已隐藏]"


def test_assistant_response_envelope_displays_only_message() -> None:
    from app.services.progress import assistant_text

    body = "已完成检查。\n\n- 下一步运行测试"
    envelope = json.dumps({"message": body, "status": "completed", "confirmation_argv": []})
    assert assistant_text(envelope) == body
    assert assistant_text("```json\n" + envelope + "\n```") == body
    assert _progress_event("item/completed", {"item": {
        "type": "agentMessage", "phase": "commentary", "text": envelope,
    }}) == body


@pytest.mark.parametrize("text", [
    "正常回复。\n保留换行。", '{"status":"completed"}',
    '{"message":"业务数据","status":"completed","count":2}',
    '{"message":"业务数据","status":[]}',
])
def test_assistant_text_preserves_non_envelope_content(text: str) -> None:
    from app.services.progress import assistant_text

    assert assistant_text(text) == text


def test_nested_final_message_is_unwrapped_without_changing_control_fields() -> None:
    from app.services.codex_agent import CodexAgent

    raw = json.dumps({"status": "confirmation_required", "confirmation_argv": ["task", "delete"],
                      "message": json.dumps({"status": "completed", "message": "请确认删除。"})})
    result = CodexAgent._parse_result(None, raw, "thread", 1)
    assert result.message == "请确认删除。"
    assert result.status == "confirmation_required"
    assert result.confirmation_argv == ("task", "delete")
