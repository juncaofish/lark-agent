import shlex
from dataclasses import dataclass


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class ParsedInput:
    kind: str
    argv: tuple[str, ...] = ()
    approval_token: str = ""
    query: str = ""


BLOCKED_COMMANDS = {"api", "auth", "config", "event", "profile", "skills", "update"}
BLOCKED_FLAGS = {"--as", "--profile", "--yes"}


def strip_leading_mentions(content: str, mentions: tuple[dict[str, object], ...]) -> str:
    text = content.strip()
    for mention in mentions:
        name = mention.get("name")
        if isinstance(name, str):
            marker = f"@{name}"
            if text.startswith(marker):
                text = text[len(marker) :].lstrip(" ,:，：")
    return text


def parse_input(
    content: str,
    prefix: str,
    allowed_domains: frozenset[str],
    mentions: tuple[dict[str, object], ...] = (),
    require_prefix: bool = True,
) -> ParsedInput | None:
    text = strip_leading_mentions(content, mentions)
    if text in {prefix, f"/{prefix}"} or (not require_prefix and text == "help"):
        return ParsedInput("help")
    if text in {f"{prefix} help", f"/{prefix} help"}:
        return ParsedInput("help")
    if text in {f"{prefix} status", f"/{prefix} status"} or (
        not require_prefix and text == "status"
    ):
        return ParsedInput("status")
    reset_commands = {"新会话", "重启会话", "重新开始", "new session"}
    if text in reset_commands or text in {
        f"{prefix} {command}" for command in reset_commands
    } or text in {f"/{prefix} {command}" for command in reset_commands}:
        return ParsedInput("reset")
    stop_commands = {"停止", "取消", "stop", "cancel"}
    if text in stop_commands or text in {
        f"{prefix} {command}" for command in stop_commands
    } or text in {f"/{prefix} {command}" for command in stop_commands}:
        return ParsedInput("stop")

    approval_parts = text.split()
    if (
        len(approval_parts) == 3
        and approval_parts[0].lstrip("/") == prefix
        and approval_parts[1] == "confirm"
    ):
        return ParsedInput("confirm", approval_token=approval_parts[2])
    if not require_prefix and len(approval_parts) == 2 and approval_parts[0] == "confirm":
        return ParsedInput("confirm", approval_token=approval_parts[1])

    expected = (f"{prefix} ", f"/{prefix} ")
    body = next((text[len(item) :] for item in expected if text.startswith(item)), None)
    if body is None:
        if require_prefix:
            return None
        body = text
    try:
        argv = tuple(shlex.split(body))
    except ValueError as exc:
        raise PolicyError(f"参数解析失败: {exc}") from exc
    explicit_cli = bool(argv and argv[0] == "lark-cli")
    if explicit_cli:
        argv = argv[1:]
    if not argv:
        return ParsedInput("help")
    if argv[0] in BLOCKED_COMMANDS:
        raise PolicyError(f"不允许通过 Gateway 调用 `{argv[0]}`")
    if not explicit_cli and argv[0] not in allowed_domains and argv[0] not in {"whoami", "schema"}:
        return ParsedInput("agent", query=body)
    validate_argv(argv, allowed_domains)
    return ParsedInput("command", argv=argv)


def validate_argv(argv: tuple[str, ...], allowed_domains: frozenset[str]) -> None:
    if not argv:
        raise PolicyError("空命令")
    if argv[0] in BLOCKED_COMMANDS:
        raise PolicyError(f"不允许通过 Gateway 调用 `{argv[0]}`")
    if argv[0] not in allowed_domains and argv[0] not in {"whoami", "schema"}:
        raise PolicyError(f"命令域 `{argv[0]}` 不在白名单")
    blocked_flag = next(
        (
            flag
            for flag in BLOCKED_FLAGS
            if any(arg == flag or arg.startswith(f"{flag}=") for arg in argv)
        ),
        None,
    )
    if blocked_flag:
        if blocked_flag == "--yes":
            raise PolicyError("不能在消息中直接传入 --yes；高风险命令必须走 confirm 流程")
        raise PolicyError(f"不能覆盖 Gateway 固定参数 `{blocked_flag}`")
