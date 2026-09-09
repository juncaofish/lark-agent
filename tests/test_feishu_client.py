import json
from pathlib import Path

from app.models import CommandResult
from app.services import feishu_client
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


async def test_download_image_uses_message_resource_api(tmp_path: Path, monkeypatch) -> None:
    image_dir = tmp_path / "images"
    monkeypatch.setattr(feishu_client, "IMAGE_DOWNLOAD_DIR", image_dir)
    runner = DownloadRunner()
    client = FeishuClient(runner)  # type: ignore[arg-type]

    path = await client.download_image("om_image", "img_v3_abc123")

    assert path.is_file()
    assert runner.calls[0][:7] == (
        "im",
        "+messages-resources-download",
        "--message-id",
        "om_image",
        "--file-key",
        "img_v3_abc123",
        "--type",
    )
    assert runner.calls[0][-2:] == ("--as", "bot")
    output = Path(runner.calls[0][runner.calls[0].index("--output") + 1])
    assert output.is_absolute()
    assert output.is_relative_to(image_dir)
