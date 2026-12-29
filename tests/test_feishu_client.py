import json
from pathlib import Path

import pytest

from app.models import CommandResult
from app.services.feishu_client import BotIdentity, FeishuClient


class DownloadRunner:
    def __init__(self):
        self.calls: list[tuple[str, ...]] = []

    async def run(self, argv: tuple[str, ...]) -> CommandResult:
        self.calls.append(argv)
        output = Path(argv[argv.index("--output") + 1]).with_suffix(".png")
        output.write_bytes(b"image")
        stdout = json.dumps({"ok": True, "data": {"saved_path": str(output)}})
        return CommandResult(argv, 0, stdout, "", 1)


class SendRunner:
    def __init__(self):
        self.calls: list[tuple[str, ...]] = []

    async def run(self, argv: tuple[str, ...]) -> CommandResult:
        self.calls.append(argv)
        return CommandResult(argv, 0, json.dumps({"ok": True, "data": {"chat_id": "oc_1"}}), "", 1)


@pytest.mark.parametrize(("kind", "key"), [("image", "img_v3_abc123"), ("file", "file_v3_doc")])
async def test_download_resource_uses_message_resource_api(tmp_path: Path, kind, key) -> None:
    runner = DownloadRunner()
    client = FeishuClient(runner)  # type: ignore[arg-type]

    path = await client.download_resource("om_image", key, kind, tmp_path)

    assert path.is_file()
    assert runner.calls[0][:8] == (
        "im",
        "+messages-resources-download",
        "--message-id",
        "om_image",
        "--file-key",
        key,
        "--type",
        kind,
    )
    assert runner.calls[0][-2:] == ("--as", "bot")
    output = Path(runner.calls[0][runner.calls[0].index("--output") + 1])
    assert output.is_absolute()
    assert output.is_relative_to(tmp_path)


async def test_send_text_to_user_uses_bot_direct_message() -> None:
    runner = SendRunner()
    client = FeishuClient(runner)  # type: ignore[arg-type]

    chat_id = await client.send_text_to_user("ou_1", "已暂停", "evt_1")

    assert chat_id == "oc_1"
    assert runner.calls[0][:7] == (
        "im",
        "+messages-send",
        "--user-id",
        "ou_1",
        "--text",
        "已暂停",
        "--as",
    )


async def test_get_bot_identity_resolves_and_caches_open_id_and_app_id() -> None:
    calls: list[tuple[str, ...]] = []

    class BotInfoRunner:
        async def run(self, argv: tuple[str, ...]) -> CommandResult:
            calls.append(argv)
            if argv == ("api", "GET", "/open-apis/bot/v3/info", "--as", "bot"):
                return CommandResult(
                    argv,
                    0,
                    json.dumps(
                        {
                            "ok": True,
                            "data": {
                                "app_name": "ResearchBuddy",
                                "open_id": "ou_bot_123",
                            },
                        }
                    ),
                    "",
                    1,
                )
            if argv == ("whoami", "--as", "bot"):
                return CommandResult(
                    argv,
                    0,
                    json.dumps({"appId": "cli_app_456", "identity": "bot"}),
                    "",
                    1,
                )
            raise AssertionError(f"unexpected argv: {argv}")

    client = FeishuClient(BotInfoRunner())  # type: ignore[arg-type]

    first = await client.get_bot_identity()
    second = await client.get_bot_identity()

    assert first == BotIdentity(
        open_id="ou_bot_123", app_id="cli_app_456", name="ResearchBuddy"
    )
    assert first.ids == frozenset({"ou_bot_123", "cli_app_456"})
    assert second == first
    assert len(calls) == 2


async def test_get_bot_identity_does_not_cache_missing_open_id_across_failures(
    monkeypatch,
) -> None:
    import asyncio as _asyncio

    async def _fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(_asyncio, "sleep", _fast_sleep)
    info_attempts = 0

    class FlakyBotInfoRunner:
        async def run(self, argv: tuple[str, ...]) -> CommandResult:
            nonlocal info_attempts
            if argv == ("api", "GET", "/open-apis/bot/v3/info", "--as", "bot"):
                info_attempts += 1
                if info_attempts <= 2:
                    return CommandResult(argv, 1, "", "network error", 1)
                return CommandResult(
                    argv,
                    0,
                    json.dumps(
                        {
                            "ok": True,
                            "data": {"bot": {"open_id": "ou_recovered", "app_name": "Buddy"}},
                        }
                    ),
                    "",
                    1,
                )
            return CommandResult(argv, 0, json.dumps({"appId": "cli_1"}), "", 1)

    client = FeishuClient(FlakyBotInfoRunner())  # type: ignore[arg-type]

    failed = await client.get_bot_identity()
    assert failed.open_id == ""
    assert failed.app_id == "cli_1"

    recovered = await client.get_bot_identity()
    assert recovered == BotIdentity(open_id="ou_recovered", app_id="cli_1", name="Buddy")
