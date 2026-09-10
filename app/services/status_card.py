import html
import re

_BARE_FEISHU_DOCUMENT_URL = re.compile(
    r"(?<!\()https://(?:[a-zA-Z0-9-]+\.)?"
    r"(?:feishu\.cn|larksuite\.com|doubao\.com)/"
    r"(?:docx|docs|wiki)/[^\s<>\])]+"
)


def build_progress_card(
    steps: list[str], elapsed_seconds: int = 0, request_message_id: str = ""
) -> dict[str, object]:
    details = "\n\n".join(f"**{index}.** {step}" for index, step in enumerate(steps[-6:], 1))
    elapsed_seconds = max(0, elapsed_seconds)
    animation_frame = ("🧱", "💨")[elapsed_seconds % 2]
    hours, remainder = divmod(elapsed_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    card = _card(
        title="Buddy 正在处理",
        tag="进行中",
        template="blue",
        background="blue-50",
        foreground="blue",
        focus=f"光速施工中... {animation_frame} 已用时 {hours:02d}:{minutes:02d}:{seconds:02d}",
        details=details or "任务已接收，正在准备执行步骤",
    )
    if request_message_id:
        card["body"]["elements"].append(  # type: ignore[index]
            {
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
                            "request_message_id": request_message_id,
                        },
                    }
                ],
            }
        )
    return card


def build_result_card(
    text: str, authorization_url: str = "", authorization_id: str = ""
) -> dict[str, object]:
    card = _card(
        title="Buddy 回复",
        tag="已完成",
        template="green",
        background="green-50",
        foreground="green",
        focus=None,
        details=_safe_markdown(text),
    )
    if authorization_url:
        card["body"]["elements"].append(  # type: ignore[index]
            {
                "tag": "button",
                "element_id": "authorize_user",
                "text": {"tag": "plain_text", "content": "开通权限"},
                "type": "primary_filled",
                "width": "fill",
                "behaviors": [{"type": "open_url", "default_url": authorization_url}],
            }
        )
        if authorization_id:
            card["body"]["elements"].append(  # type: ignore[index]
                {
                    "tag": "button",
                    "element_id": "complete_authorization",
                    "text": {"tag": "plain_text", "content": "我已完成授权"},
                    "type": "default",
                    "width": "fill",
                    "behaviors": [
                        {
                            "type": "callback",
                            "value": {
                                "action": "complete_authorization",
                                "authorization_id": authorization_id,
                            },
                        }
                    ],
                }
            )
    _append_new_session_button(card)
    return card


def build_interrupted_card(text: str = "任务已中断。") -> dict[str, object]:
    card = _card(
        title="Buddy 已停止",
        tag="已中断",
        template="grey",
        background="grey-50",
        foreground="grey",
        focus=None,
        details=_safe_markdown(text),
    )
    _append_new_session_button(card)
    return card


def build_new_session_card() -> dict[str, object]:
    return _card(
        title="Buddy 新会话",
        tag="已就绪",
        template="blue",
        background="blue-50",
        foreground="blue",
        focus=None,
        details="上下文已清空，下一条消息将从全新会话开始。",
    )


def _append_new_session_button(card: dict[str, object]) -> None:
    card["body"]["elements"].append(  # type: ignore[index]
        {
            "tag": "button",
            "element_id": "new_session",
            "text": {"tag": "plain_text", "content": "开始新会话"},
            "type": "primary_filled",
            "width": "fill",
            "behaviors": [
                {"type": "callback", "value": {"action": "reset_codex_session"}}
            ],
            "confirm": {
                "title": {"tag": "plain_text", "content": "开始新会话？"},
                "text": {
                    "tag": "plain_text",
                    "content": "当前上下文将被清空，正在执行的任务也会停止。",
                },
            },
        }
    )


def _card(
    *,
    title: str,
    tag: str,
    template: str,
    background: str,
    foreground: str,
    focus: str | None,
    details: str,
) -> dict[str, object]:
    elements: list[dict[str, object]] = []
    if focus is not None:
        elements.append(
            {
                "tag": "column_set",
                "flex_mode": "none",
                "background_style": background,
                "columns": [
                    {
                        "tag": "column",
                        "width": "weighted",
                        "weight": 1,
                        "padding": "12px",
                        "elements": [
                            {
                                "tag": "markdown",
                                "content": f"**<font color='{foreground}'>{focus}</font>**",
                            }
                        ],
                    }
                ],
            }
        )
    elements.append({"tag": "markdown", "content": details})

    return {
        "schema": "2.0",
        "config": {
            "update_multi": True,
            "width_mode": "default",
            "summary": {"content": title},
        },
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": template,
            "icon": {"tag": "standard_icon", "token": "ai-common_colorful"},
            "text_tag_list": [
                {
                    "tag": "text_tag",
                    "text": {"tag": "plain_text", "content": tag},
                    "color": template,
                }
            ],
        },
        "body": {
            "direction": "vertical",
            "padding": "12px 12px 20px 12px",
            "vertical_spacing": "12px",
            "elements": elements,
        },
    }


def _safe_markdown(text: str) -> str:
    escaped = html.escape(text, quote=False)
    return _BARE_FEISHU_DOCUMENT_URL.sub(r"[飞书文档](\g<0>)", escaped)
