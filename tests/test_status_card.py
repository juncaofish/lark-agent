from app.services.status_card import (
    build_interrupted_card,
    build_new_session_card,
    build_progress_card,
    build_result_card,
)


def test_progress_card_uses_card_2_and_limits_steps() -> None:
    card = build_progress_card([f"步骤 {index}" for index in range(8)])

    assert card["schema"] == "2.0"
    assert card["header"]["template"] == "blue"  # type: ignore[index]
    details = card["body"]["elements"][1]["content"]  # type: ignore[index]
    assert "步骤 0" not in details
    assert "步骤 2" in details
    assert "步骤 7" in details


def test_empty_progress_card_uses_fast_status_copy() -> None:
    card = build_progress_card([])

    focus = card["body"]["elements"][0]["columns"][0]["elements"][0]["content"]  # type: ignore[index]
    details = card["body"]["elements"][1]["content"]  # type: ignore[index]
    assert "光速施工中... 🧱 已用时 00:00:00" in focus
    assert details == "任务已接收，正在准备执行步骤"
    assert "光速施工中..." not in details


def test_progress_card_formats_elapsed_time() -> None:
    card = build_progress_card([], elapsed_seconds=3661)

    focus = card["body"]["elements"][0]["columns"][0]["elements"][0]["content"]  # type: ignore[index]
    assert "光速施工中... 💨 已用时 01:01:01" in focus


def test_progress_card_animates_spinner_with_elapsed_time() -> None:
    frames = []
    for elapsed_seconds in range(4):
        card = build_progress_card([], elapsed_seconds=elapsed_seconds)
        focus = card["body"]["elements"][0]["columns"][0]["elements"][0]["content"]  # type: ignore[index]
        frames.append(focus)

    assert [frame.split("...")[1].strip().split()[0] for frame in frames] == [
        "🧱",
        "💨",
        "🧱",
        "💨",
    ]


def test_progress_card_has_bound_stop_button() -> None:
    card = build_progress_card([], request_message_id="om_request")

    button = card["body"]["elements"][-1]  # type: ignore[index]
    assert button == {
        "tag": "button",
        "element_id": "stop_task",
        "text": {"tag": "plain_text", "content": "停止"},
        "type": "danger",
        "size": "small",
        "behaviors": [
            {
                "type": "callback",
                "value": {
                    "action": "stop_codex",
                    "request_message_id": "om_request",
                },
            }
        ],
    }


def test_interrupted_card_replaces_stop_with_new_session_button() -> None:
    card = build_interrupted_card()

    assert card["header"]["title"]["content"] == "Buddy 已停止"  # type: ignore[index]
    elements = card["body"]["elements"]  # type: ignore[index]
    assert elements[0] == {"tag": "markdown", "content": "任务已中断。"}
    assert elements[1]["element_id"] == "new_session"
    assert elements[1]["behaviors"] == [
        {"type": "callback", "value": {"action": "reset_codex_session"}}
    ]


def test_result_card_has_confirmed_new_session_button() -> None:
    card = build_result_card("完成")

    button = card["body"]["elements"][-1]  # type: ignore[index]
    assert button["text"]["content"] == "开始新会话"
    assert button["type"] == "primary_filled"
    assert button["width"] == "fill"
    assert button["confirm"]["title"]["content"] == "开始新会话？"


def test_result_card_has_authorization_button() -> None:
    card = build_result_card(
        "缺少权限", "https://accounts.feishu.cn/authorize", "auth_123"
    )

    elements = card["body"]["elements"]  # type: ignore[index]
    assert elements[-3]["element_id"] == "authorize_user"
    assert elements[-2]["element_id"] == "complete_authorization"
    assert elements[-2]["behaviors"] == [
        {
            "type": "callback",
            "value": {"action": "complete_authorization", "authorization_id": "auth_123"},
        }
    ]
    assert elements[-3]["behaviors"] == [
        {"type": "open_url", "default_url": "https://accounts.feishu.cn/authorize"}
    ]


def test_new_session_card_has_no_action_button() -> None:
    card = build_new_session_card()

    assert card["header"]["title"]["content"] == "Buddy 新会话"  # type: ignore[index]
    assert card["body"]["elements"] == [  # type: ignore[index]
        {
            "tag": "markdown",
            "content": "上下文已清空，下一条消息将从全新会话开始。",
        }
    ]


def test_result_card_escapes_card_markup() -> None:
    card = build_result_card('完成 <at id="all"></at>')

    assert card["header"]["template"] == "green"  # type: ignore[index]
    elements = card["body"]["elements"]  # type: ignore[index]
    assert len(elements) == 2
    details = elements[0]["content"]
    assert details == '完成 &lt;at id="all"&gt;&lt;/at&gt;'


def test_result_card_preserves_titled_document_link() -> None:
    card = build_result_card("已创建：[项目方案](https://example.feishu.cn/docx/abc123)")

    details = card["body"]["elements"][0]["content"]  # type: ignore[index]
    assert details == "已创建：[项目方案](https://example.feishu.cn/docx/abc123)"


def test_result_card_labels_bare_feishu_document_link() -> None:
    card = build_result_card("https://example.feishu.cn/wiki/abc123")

    details = card["body"]["elements"][0]["content"]  # type: ignore[index]
    assert details == "[飞书文档](https://example.feishu.cn/wiki/abc123)"
