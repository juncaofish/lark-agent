import re
import shlex
from dataclasses import dataclass

_MODEL_ARG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,80}$")
_MODEL_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._()-]{0,60}$")
_MODEL_LIST_WORDS = frozenset({"list", "ls", "列表"})
_USAGE_SCOPES = frozenset({"all", "agy", "codex", "全部"})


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
    changed = True
    while changed:
        changed = False
        for mention in mentions:
            name = mention.get("name")
            if isinstance(name, str) and name:
                marker = f"@{name}"
                if text.startswith(marker):
                    text = text[len(marker) :].lstrip(" ,:，：")
                    changed = True
    return text


def _parse_slash_command(text: str) -> ParsedInput | None:
    if not text.startswith("/") or "\n" in text:
        return None
    parts = text.split(maxsplit=1)
    cmd = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if cmd == "/help" and not rest:
        return ParsedInput("help")
    if cmd == "/status" and not rest:
        return ParsedInput("status")
    if cmd in {"/new", "/reset"} and not rest:
        return ParsedInput("reset")
    if cmd in {"/stop", "/cancel"} and not rest:
        return ParsedInput("stop")
    if cmd in {"/model", "/models"}:
        if not rest or rest.lower() in _MODEL_LIST_WORDS:
            return ParsedInput("model")
        return ParsedInput("model", query=rest)
    if cmd in {"/usage", "/quota"}:
        return ParsedInput("usage", query=rest)
    return None


def _parse_plain_builtin(body: str) -> ParsedInput | None:
    if "\n" in body:
        return None
    lowered = body.lower()
    if lowered in {"usage", "quota"} or body in {"额度", "配额"}:
        return ParsedInput("usage")
    parts = body.split()
    if len(parts) == 2:
        cmd_word, arg = parts
        if (
            cmd_word.lower() in {"usage", "quota"} or cmd_word in {"额度", "配额"}
        ) and arg.lower() in _USAGE_SCOPES:
            return ParsedInput("usage", query=arg)
        valid_arg = (
            bool(_MODEL_ARG_RE.fullmatch(arg))
            or arg in {"默认", "重置"}
            or arg.lower() in _MODEL_LIST_WORDS
        )
        if valid_arg and (
            cmd_word.lower() in {"model", "models"} or cmd_word in {"模型", "切换模型"}
        ):
            if arg.lower() in _MODEL_LIST_WORDS:
                return ParsedInput("model")
            return ParsedInput("model", query=arg)
    if len(parts) >= 3 and len(parts) <= 5 and parts[0] == "切换模型":
        tokens = parts[1:]
        if all(_MODEL_TOKEN_RE.fullmatch(tok) for tok in tokens):
            return ParsedInput("model", query=" ".join(tokens))
    return None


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
    model_commands = {"模型", "切换模型", "model", "models"}
    if text in model_commands or text in {
        f"{prefix} {command}" for command in model_commands
    } or text in {f"/{prefix} {command}" for command in model_commands}:
        return ParsedInput("model")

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
    body = next((text[len(item) :].strip() for item in expected if text.startswith(item)), None)
    if body is None:
        if require_prefix:
            return None
        body = text

    slash_parsed = _parse_slash_command(body)
    if slash_parsed is not None:
        return slash_parsed
    builtin_parsed = _parse_plain_builtin(body)
    if builtin_parsed is not None:
        return builtin_parsed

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
