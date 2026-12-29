import pytest

from app.services.command_policy import PolicyError, parse_input, strip_leading_mentions

DOMAINS = frozenset({"calendar", "task", "drive"})


def test_parses_command_without_shell_expansion() -> None:
    parsed = parse_input('lark task +create --summary "hello world"', "lark", DOMAINS)
    assert parsed is not None
    assert parsed.argv == ("task", "+create", "--summary", "hello world")


def test_strips_group_mention() -> None:
    parsed = parse_input(
        "@Gateway lark calendar +agenda",
        "lark",
        DOMAINS,
        ({"name": "Gateway"},),
    )
    assert parsed is not None
    assert parsed.argv == ("calendar", "+agenda")


@pytest.mark.parametrize(
    "command",
    [
        "lark auth status",
        "lark api GET /x",
        "lark drive +delete --yes",
        "lark calendar +agenda --as bot",
        "lark task +list --profile=other",
    ],
)
def test_rejects_unsafe_commands(command: str) -> None:
    with pytest.raises(PolicyError):
        parse_input(command, "lark", DOMAINS)


def test_ignores_unprefixed_message() -> None:
    assert parse_input("hello", "lark", DOMAINS) is None


def test_routes_natural_language_to_agent() -> None:
    parsed = parse_input("lark 帮我看看今天有哪些日程", "lark", DOMAINS)
    assert parsed is not None
    assert parsed.kind == "agent"
    assert parsed.query == "帮我看看今天有哪些日程"


def test_routes_unprefixed_natural_language_when_prefix_is_optional() -> None:
    parsed = parse_input("帮我看看今天有哪些日程", "lark", DOMAINS, require_prefix=False)
    assert parsed is not None
    assert parsed.kind == "agent"
    assert parsed.query == "帮我看看今天有哪些日程"


def test_parses_unprefixed_confirmation_when_prefix_is_optional() -> None:
    parsed = parse_input("confirm abc123", "lark", DOMAINS, require_prefix=False)
    assert parsed is not None
    assert parsed.kind == "confirm"
    assert parsed.approval_token == "abc123"


@pytest.mark.parametrize("command", ["新会话", "重启会话", "重新开始", "lark 新会话"])
def test_parses_session_reset_commands(command: str) -> None:
    parsed = parse_input(command, "lark", DOMAINS, require_prefix=False)

    assert parsed is not None
    assert parsed.kind == "reset"


@pytest.mark.parametrize("command", ["停止", "取消", "stop", "lark stop"])
def test_parses_stop_commands(command: str) -> None:
    parsed = parse_input(command, "lark", DOMAINS, require_prefix=False)

    assert parsed is not None
    assert parsed.kind == "stop"


def test_strip_leading_mentions_ignores_empty_name_and_strips_repeated_bot_mentions() -> None:
    assert (
        strip_leading_mentions(
            "@ResearchBuddy @ResearchBuddy /status",
            ({"name": ""}, {"name": "ResearchBuddy"}),
        )
        == "/status"
    )
    assert strip_leading_mentions("@王信智 你好", ({"name": ""},)) == "@王信智 你好"
