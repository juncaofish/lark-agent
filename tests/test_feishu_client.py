import json
from pathlib import Path

import pytest

from app.models import CommandResult
from app.services.feishu_client import FeishuClient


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
