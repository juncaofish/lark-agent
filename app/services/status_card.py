import html
import re

_BARE_FEISHU_DOCUMENT_URL = re.compile(
    r"(?<!\()https://(?:[a-zA-Z0-9-]+\.)?"
    r"(?:feishu\.cn|larksuite\.com|doubao\.com)/"
    r"(?:docx|docs|wiki)/[^\s<>\])]+"
)


def build_progress_card(steps: list[str], elapsed_seconds: int = 0) -> dict[str, object]:
    details = "\n\n".join(f"**{index}.** {step}" for index, step in enumerate(steps[-6:], 1))
    elapsed_seconds = max(0, elapsed_seconds)
    spinner = ("◐", "◓", "◑", "◒")[elapsed_seconds % 4]
    hours, remainder = divmod(elapsed_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return _card(
        title="Buddy 正在处理",
        tag="进行中",
        template="blue",
        background="blue-50",
        foreground="blue",
        focus=f"光速施工中... {spinner} 已用时 {hours:02d}:{minutes:02d}:{seconds:02d}",
        details=details or "任务已接收，正在准备执行步骤",
    )


def build_result_card(text: str) -> dict[str, object]:
    return _card(
        title="Buddy 回复",
        tag="已完成",
        template="green",
        background="green-50",
        foreground="green",
        focus=None,
        details=_safe_markdown(text),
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
