import asyncio
import json
import logging
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from app.models import CommandResult
from app.services.command_runner import CommandRunner

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BotIdentity:
    open_id: str = ""
    app_id: str = ""
    name: str = ""

    @property
    def ids(self) -> frozenset[str]:
        return frozenset(item for item in (self.open_id, self.app_id) if item)


class FeishuClient:
    def __init__(self, runner: CommandRunner):
        self.runner = runner
        self._bot_identity: BotIdentity | None = None
        self._bot_identity_lock = asyncio.Lock()

    async def get_bot_identity(self) -> BotIdentity:
        if self._bot_identity is not None and self._bot_identity.open_id:
            return self._bot_identity
        async with self._bot_identity_lock:
            if self._bot_identity is not None and self._bot_identity.open_id:
                return self._bot_identity
            info_result, whoami_result = await asyncio.gather(
                self.runner.run(("api", "GET", "/open-apis/bot/v3/info", "--as", "bot")),
                self.runner.run(("whoami", "--as", "bot")),
            )
            info_data = _optional_payload(info_result)
            bot_info = (
                info_data.get("bot")
                if isinstance(info_data.get("bot"), dict)
                else info_data
            )
            open_id = str(bot_info.get("open_id") or "").strip()
            if not open_id:
                await asyncio.sleep(0.3)
                retry_info = await self.runner.run(
                    ("api", "GET", "/open-apis/bot/v3/info", "--as", "bot")
                )
                retry_data = _optional_payload(retry_info)
                bot_info = (
                    retry_data.get("bot")
                    if isinstance(retry_data.get("bot"), dict)
                    else retry_data
                )
                open_id = str(bot_info.get("open_id") or "").strip()
            app_name = str(bot_info.get("app_name") or "").strip()
            whoami_data = _optional_payload(whoami_result)
            app_id = str(
                whoami_data.get("appId") or whoami_data.get("app_id") or ""
            ).strip()
            identity = BotIdentity(open_id=open_id, app_id=app_id, name=app_name)
            if identity.open_id:
                self._bot_identity = identity
            else:
                logger.warning(
                    "failed to resolve bot open_id via lark-cli (app_id=%s)",
                    identity.app_id,
                )
            return identity

    async def reply_text(self, message_id: str, text: str) -> str:
        key = sha256(f"{message_id}:{text}".encode()).hexdigest()[:32]
        result = await self.runner.run(
            (
                "im",
                "+messages-reply",
                "--message-id",
                message_id,
                "--text",
                text,
                "--as",
                "bot",
                "--idempotency-key",
                key,
            )
        )
        payload = _success_payload(result.exit_code, result.stdout, result.stderr)
        reply_id = _find_message_id(payload)
        if not reply_id:
            raise RuntimeError("lark-cli reply response is missing message_id")
        return reply_id

    async def send_text_to_user(self, user_id: str, text: str, event_id: str) -> str:
        key = sha256(f"{event_id}:{user_id}:{text}".encode()).hexdigest()[:32]
        result = await self.runner.run(
            (
                "im",
                "+messages-send",
                "--user-id",
                user_id,
                "--text",
                text,
                "--as",
                "bot",
                "--idempotency-key",
                key,
            )
        )
        payload = _success_payload(result.exit_code, result.stdout, result.stderr)
        chat_id = payload.get("chat_id")
        if not isinstance(chat_id, str) or not chat_id:
            raise RuntimeError("lark-cli send response is missing chat_id")
        return chat_id

    async def send_card_to_user(
        self, user_id: str, card: dict[str, object], event_id: str
    ) -> str:
        content = json.dumps(card, ensure_ascii=False, separators=(",", ":"))
        key = sha256(f"{event_id}:{user_id}:{content}".encode()).hexdigest()[:32]
        result = await self.runner.run(
            (
                "im",
                "+messages-send",
                "--user-id",
                user_id,
                "--msg-type",
                "interactive",
                "--content",
                content,
                "--as",
                "bot",
                "--idempotency-key",
                key,
            )
        )
        payload = _success_payload(result.exit_code, result.stdout, result.stderr)
        chat_id = payload.get("chat_id")
        if not isinstance(chat_id, str) or not chat_id:
            raise RuntimeError("lark-cli send card response is missing chat_id")
        return chat_id

    async def reply_card(self, message_id: str, card: dict[str, object]) -> str:
        content = json.dumps(card, ensure_ascii=False, separators=(",", ":"))
        key = sha256(f"{message_id}:{content}".encode()).hexdigest()[:32]
        result = await self.runner.run(
            (
                "im",
                "+messages-reply",
                "--message-id",
                message_id,
                "--msg-type",
                "interactive",
                "--content",
                content,
                "--as",
                "bot",
                "--idempotency-key",
                key,
            )
        )
        payload = _success_payload(result.exit_code, result.stdout, result.stderr)
        reply_id = _find_message_id(payload)
        if not reply_id:
            raise RuntimeError("lark-cli card reply response is missing message_id")
        return reply_id

    async def update_card(self, message_id: str, card: dict[str, object]) -> None:
        content = json.dumps(card, ensure_ascii=False, separators=(",", ":"))
        data = json.dumps({"content": content}, ensure_ascii=False, separators=(",", ":"))
        result = await self.runner.run(
            (
                "im",
                "messages",
                "patch",
                "--message-id",
                message_id,
                "--data",
                data,
                "--as",
                "bot",
            )
        )
        _success_payload(result.exit_code, result.stdout, result.stderr)

    async def add_reaction(self, message_id: str, emoji_type: str) -> str:
        result = await self.runner.run(
            (
                "im",
                "reactions",
                "create",
                "--message-id",
                message_id,
                "--data",
                json.dumps({"reaction_type": {"emoji_type": emoji_type}}),
                "--as",
                "bot",
            )
        )
        payload = _success_payload(result.exit_code, result.stdout, result.stderr)
        reaction_id = payload.get("reaction_id")
        if not isinstance(reaction_id, str) or not reaction_id:
            raise RuntimeError("lark-cli reaction response is missing reaction_id")
        return reaction_id

    async def remove_reaction(self, message_id: str, reaction_id: str) -> None:
        result = await self.runner.run(
            (
                "im",
                "reactions",
                "delete",
                "--message-id",
                message_id,
                "--reaction-id",
                reaction_id,
                "--as",
                "bot",
            )
        )
        _success_payload(result.exit_code, result.stdout, result.stderr)

    async def download_resource(
        self, message_id: str, key: str, kind: str, directory: Path
    ) -> Path:
        # Let the CLI infer the extension. Never use the sender's filename as a path.
        filename = sha256(key.encode()).hexdigest()
        result = await self.runner.run(
            (
                "im",
                "+messages-resources-download",
                "--message-id",
                message_id,
                "--file-key",
                key,
                "--type",
                kind,
                "--output",
                str(directory / filename),
                "--as",
                "bot",
            )
        )
        payload = _success_payload(result.exit_code, result.stdout, result.stderr)
        saved_path = payload.get("saved_path")
        if not isinstance(saved_path, str) or not saved_path:
            raise RuntimeError("lark-cli resource download response is missing saved_path")
        path = Path(saved_path).resolve()
        if path.parent != directory.resolve() or not path.is_file():
            raise RuntimeError("lark-cli resource download did not create a file")
        return path


def _error_message(raw: str) -> str:
    try:
        payload = json.loads(raw)
        error = payload.get("error", {})
        return str(error.get("message") or error.get("hint") or "lark-cli reply failed")
    except json.JSONDecodeError:
        return raw[-500:] or "lark-cli reply failed"


def _success_payload(exit_code: int, stdout: str, stderr: str) -> dict[str, object]:
    if exit_code != 0:
        raise RuntimeError(_error_message(stderr))
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("lark-cli returned invalid JSON") from exc
    if envelope.get("ok") is False:
        raise RuntimeError(_error_message(stdout))
    data = envelope.get("data", envelope)
    if not isinstance(data, dict):
        raise RuntimeError("lark-cli returned invalid data")
    return data


def _optional_payload(result: CommandResult) -> dict[str, object]:
    if result.exit_code != 0 or not result.stdout:
        return {}
    try:
        envelope = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {}
    if not isinstance(envelope, dict) or envelope.get("ok") is False:
        return {}
    data = envelope.get("data", envelope)
    return data if isinstance(data, dict) else {}


def _find_message_id(payload: dict[str, object]) -> str | None:
    direct = payload.get("message_id")
    if isinstance(direct, str) and direct:
        return direct
    message = payload.get("message")
    if isinstance(message, dict):
        nested = message.get("message_id")
        if isinstance(nested, str) and nested:
            return nested
    return None
