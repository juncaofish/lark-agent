import hashlib
import html
import json
import re
import shlex

from app.services.model_catalog import ModelOption
from app.services.progress import ProgressState

_BARE_FEISHU_DOCUMENT_URL = re.compile(
    r"(?<!\()https://(?:[a-zA-Z0-9-]+\.)?"
    r"(?:feishu\.cn|larksuite\.com|doubao\.com)/"
    r"(?:docx|docs|wiki)/[^\s<>\])]+"
)


def build_progress_card(
    steps: list[str],
    elapsed_seconds: int = 0,
    request_message_id: str = "",
    progress: ProgressState | None = None,
    model_tag: str = "",
) -> dict[str, object]:
    elapsed_seconds = max(0, elapsed_seconds)
    hours, remainder = divmod(elapsed_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    card = _card(
        title="Buddy 正在处理",
        tag="进行中",
        template="blue",
        background="blue-50",
        foreground="blue",
        focus=f"处理中 · 已用时 {hours:02d}:{minutes:02d}:{seconds:02d}",
        details=_safe_markdown(steps[-1])
        if steps
        else (
            "正在处理工具调用" if progress and progress.calls else "任务已接收，正在准备执行步骤"
        ),
        extra_tag=model_tag,
    )
    if progress and progress.calls:
        _append_activity(card, progress)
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
    text: str,
    authorization_url: str = "",
    authorization_id: str = "",
    progress: ProgressState | None = None,
    model_tag: str = "",
) -> dict[str, object]:
    card = _card(
        title="Buddy 回复",
        tag="已完成",
        template="green",
        background="green-50",
        foreground="green",
        focus=None,
        details=_safe_markdown(text),
        extra_tag=model_tag,
    )
    if progress and progress.calls:
        _append_activity(card, progress, finished=True)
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


def build_interrupted_card(
    text: str = "任务已中断。",
    progress: ProgressState | None = None,
    model_tag: str = "",
) -> dict[str, object]:
    card = _card(
        title="Buddy 已停止",
        tag="已中断",
        template="grey",
        background="grey-50",
        foreground="grey",
        focus=None,
        details=_safe_markdown(text),
        extra_tag=model_tag,
    )
    if progress and progress.calls:
        _append_activity(card, progress, finished=True)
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


def build_model_card(
    active: ModelOption,
    options: tuple[ModelOption, ...],
    *,
    is_custom: bool = False,
    switched: bool = False,
    notice: str = "",
) -> dict[str, object]:
    scope = "会话自定义" if is_custom else "全局默认"
    prefix = f"{_safe_markdown(notice)}\n\n" if notice else ""
    details = (
        f"{prefix}点击下方按钮立即切换当前会话的后端与模型"
        "（同后端切模型共享完整上下文，跨后端自动桥接最近对话记录）。\n"
        "也可直接发送：`model agy`、`model codex`、`model <模型ID>` 或 `model default`。"
    )
    card = _card(
        title="Buddy 模型切换",
        tag="已切换" if switched else "模型配置",
        template="green" if switched else "blue",
        background="green-50" if switched else "blue-50",
        foreground="green" if switched else "blue",
        focus=f"当前生效：{active.label}（{scope}）",
        details=details,
        extra_tag=active.short_label,
    )
    elements: list[dict[str, object]] = card["body"]["elements"]  # type: ignore[index,assignment]
    for index, option in enumerate(options):
        selected = option.backend == active.backend and option.model == active.model
        button_text = option.button_label or option.label
        elements.append(
            {
                "tag": "button",
                "element_id": f"mdl_{index}",
                "text": {
                    "tag": "plain_text",
                    "content": f"✓ {button_text}" if selected else button_text,
                },
                "type": "primary_filled" if selected else "default",
                "width": "fill",
                "behaviors": [
                    {
                        "type": "callback",
                        "value": {
                            "action": "select_model",
                            "model_key": option.key,
                        },
                    }
                ],
            }
        )
    if is_custom:
        elements.append(
            {
                "tag": "button",
                "element_id": "mdl_default",
                "text": {"tag": "plain_text", "content": "恢复全局默认"},
                "type": "default",
                "width": "fill",
                "behaviors": [
                    {
                        "type": "callback",
                        "value": {
                            "action": "select_model",
                            "model_key": "default",
                        },
                    }
                ],
            }
        )
    return card


def _append_activity(
    card: dict[str, object], progress: ProgressState, finished: bool = False
) -> None:
    labels = {
        "running": "◌ 执行中",
        "completed": "✓ 成功",
        "failed": "✕ 失败",
        "interrupted": "■ 已中断",
        "unknown": "— 未收到完成结果",
    }
    calls = list(progress.calls.values())
    # Prioritize active calls when the card cannot fit the whole history.
    selected = (sorted(calls, key=lambda call: call.status == "running"))[-12:]
    panels = []
    order = {
        "tool_" + hashlib.sha256(call.item_id.encode()).hexdigest()[:15]: index
        for index, call in enumerate(calls)
    }
    budget = min(18000, max(0, 27000 - len(json.dumps(card, ensure_ascii=False).encode())))
    for call in reversed(selected):
        label = labels.get(call.status, "— 未知状态")
        duration = ""
        if call.duration_ms is not None:
            elapsed = (
                f"{call.duration_ms}ms"
                if call.duration_ms < 1000
                else f"{call.duration_ms / 1000:.1f}s"
            )
            duration = f" · {elapsed}"
        details = []
        command = call.name.startswith("执行命令")
        arguments = call.arguments
        if command:
            try:
                parts = shlex.split(arguments)
                if (
                    len(parts) == 3
                    and parts[0].rsplit("/", 1)[-1] in {"sh", "bash", "zsh"}
                    and parts[1] in {"-c", "-lc"}
                ):
                    arguments = parts[2]
            except ValueError:
                pass
        for title, value, language in (
            ("命令" if command else "参数", arguments, "bash" if command else "json"),
            ("工作目录", call.cwd, "text"),
            ("输出" if command else "返回结果", call.output, "text"),
        ):
            if value:
                # A fence longer than any embedded run keeps tool text literal.
                fence = "`" * max(
                    3, max((len(run) + 1 for run in re.findall(r"`+", value)), default=3)
                )
                details.append(f"**{title}**\n{fence}{language}\n{value}\n{fence}")
        if call.exit_code is not None:
            details.append(f"退出码：{call.exit_code}")
        panel = {
            "tag": "collapsible_panel",
            "element_id": "tool_" + hashlib.sha256(call.item_id.encode()).hexdigest()[:15],
            "expanded": False,
            "header": {
                "title": {"tag": "plain_text", "content": f"{label} · {call.name}{duration}"}
            },
            "elements": [{"tag": "markdown", "content": "\n\n".join(details) or "暂无详细信息"}],
        }
        size = len(json.dumps(panel, ensure_ascii=False).encode())
        if size > budget:
            break
        budget -= size
        panels.insert(0, panel)
    panels.sort(key=lambda panel: order[panel["element_id"]])
    omitted = progress.total_calls - len(panels)
    if omitted:
        panels.insert(
            0,
            {
                "tag": "markdown",
                "content": f"展示最近及进行中的 {len(panels)} 次调用，另有 {omitted} 次未展示。",
            },
        )
    section = {
        "tag": "collapsible_panel",
        "element_id": "tool_activity",
        "expanded": not finished,
        "header": {
            "title": {
                "tag": "plain_text",
                "content": f"执行记录 · {progress.total_calls} 次工具调用",
            }
        },
        "elements": panels,
    }
    card["body"]["elements"].append(section)  # type: ignore[index]


def _append_new_session_button(card: dict[str, object]) -> None:
    card["body"]["elements"].append(  # type: ignore[index]
        {
            "tag": "button",
            "element_id": "new_session",
            "text": {"tag": "plain_text", "content": "开始新会话"},
            "type": "primary_filled",
            "width": "fill",
            "behaviors": [{"type": "callback", "value": {"action": "reset_codex_session"}}],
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
    extra_tag: str = "",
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
    text_tags: list[dict[str, object]] = [
        {
            "tag": "text_tag",
            "text": {"tag": "plain_text", "content": tag},
            "color": template,
        }
    ]
    if extra_tag:
        text_tags.append(
            {
                "tag": "text_tag",
                "text": {"tag": "plain_text", "content": extra_tag},
                "color": "neutral",
            }
        )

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
            "text_tag_list": text_tags,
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
