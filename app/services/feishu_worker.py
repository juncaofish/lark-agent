import asyncio
import json
import logging
import os
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import httpx

from app.config import Settings
from app.models import CardActionEvent, MenuEvent, MessageEvent

logger = logging.getLogger(__name__)
EVENT_ROUTES = (
    ("im.message.receive_v1", "internal_events_url", MessageEvent.from_dict),
    ("card.action.trigger", "internal_card_actions_url", CardActionEvent.from_dict),
    ("application.bot.menu_v6", "internal_menu_actions_url", MenuEvent.from_dict),
)
REQUIRED_EVENT_KEYS = frozenset(
    {"im.message.receive_v1", "card.action.trigger"}
)
PROXY_ENV_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


class FeishuWorker:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._stopping = False
        self._http: httpx.AsyncClient | None = None
        self._ready_events: set[str] = set()
        self._source_connected = False

    async def run_forever(self) -> None:
        self.settings.worker_ready_file.unlink(missing_ok=True)
        self._http = httpx.AsyncClient(timeout=10, trust_env=False)
        try:
            await asyncio.gather(
                *(
                    self._consume_forever(event_key, url_attr, parser)
                    for event_key, url_attr, parser in EVENT_ROUTES
                )
            )
        finally:
            self.settings.worker_ready_file.unlink(missing_ok=True)
            await self._http.aclose()
            self._http = None

    async def _consume_forever(
        self,
        event_key: str,
        url_attr: str,
        parser: Callable[[dict[str, Any]], MessageEvent | CardActionEvent | MenuEvent],
    ) -> None:
        backoff = 1
        while not self._stopping:
            exit_code = await self._run_consumer(event_key, url_attr, parser)
            if self._stopping:
                return
            logger.error(
                "event consumer exited event_key=%s code=%s; restarting in %ss",
                event_key,
                exit_code,
                backoff,
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _run_consumer(
        self,
        event_key: str,
        url_attr: str,
        parser: Callable[[dict[str, Any]], MessageEvent | CardActionEvent | MenuEvent],
    ) -> int:
        env = self._consumer_env()
        env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
        env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
        command = [
            "lark-cli",
            "event",
            "consume",
            event_key,
            "--as",
            "bot",
        ]
        if self.settings.lark_profile:
            command.extend(["--profile", self.settings.lark_profile])
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        assert process.stdout and process.stderr
        stderr_task = asyncio.create_task(self._watch_stderr(process.stderr, event_key))
        heartbeat_task = asyncio.create_task(self._heartbeat_loop(process))
        try:
            async for raw_line in process.stdout:
                self._touch_heartbeat()
                try:
                    payload = json.loads(raw_line)
                    event = parser(payload)
                except (json.JSONDecodeError, ValueError):
                    logger.exception("discarding invalid event event_key=%s", event_key)
                    continue
                asyncio.create_task(self._handle(event, getattr(self.settings, url_attr)))
            return await process.wait()
        finally:
            self._ready_events.discard(event_key)
            self._update_ready_file()
            if process.stdin:
                process.stdin.close()
            if process.returncode is None:
                with suppress(TimeoutError):
                    await asyncio.wait_for(process.wait(), timeout=5)
                if process.returncode is None:
                    process.terminate()
                    await process.wait()
            stderr_task.cancel()
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await stderr_task
            with suppress(asyncio.CancelledError):
                await heartbeat_task

    @staticmethod
    def _consumer_env() -> dict[str, str]:
        env = os.environ.copy()
        if env.get("LARK_CLI_NO_PROXY", "").lower() in {"1", "true", "yes"}:
            for name in PROXY_ENV_VARS:
                env.pop(name, None)
        return env

    async def _watch_stderr(self, stream: asyncio.StreamReader, event_key: str) -> None:
        async for raw_line in stream:
            line = raw_line.decode(errors="replace").rstrip()
            if line.startswith(f"[event] ready event_key={event_key}"):
                self._ready_events.add(event_key)
                self._update_ready_file()
                self._touch_heartbeat()
                logger.info("event consumer ready event_key=%s", event_key)
            elif line.startswith("[source] feishu-websocket: connected"):
                self._source_connected = True
                self._update_ready_file()
                self._touch_heartbeat()
                logger.info("event source connected")
            elif line.startswith("[source] feishu-websocket: reconnecting"):
                self._source_connected = False
                self._update_ready_file()
                logger.warning("event source disconnected: %s", line)
            else:
                logger.info("lark-event: %s", line)

    async def _handle(
        self, event: MessageEvent | CardActionEvent | MenuEvent, url: str
    ) -> None:
        assert self._http is not None
        for attempt in range(3):
            try:
                response = await self._http.post(
                    url,
                    json=asdict(event),
                    headers={"Authorization": f"Bearer {self.settings.get_admin_token()}"},
                )
                response.raise_for_status()
                logger.info("event_forwarded event_id=%s", self._event_id(event))
                return
            except httpx.HTTPError:
                if attempt == 2:
                    logger.exception("event_forward_failed event_id=%s", self._event_id(event))
                    return
                await asyncio.sleep(0.5 * (attempt + 1))

    @staticmethod
    def _event_id(event: MessageEvent | CardActionEvent | MenuEvent) -> str:
        return event.message_id if isinstance(event, MessageEvent) else event.event_id

    async def _heartbeat_loop(self, process: asyncio.subprocess.Process) -> None:
        while process.returncode is None:
            self._touch_heartbeat()
            await asyncio.sleep(10)

    def _touch_heartbeat(self) -> None:
        self.settings.worker_heartbeat_file.parent.mkdir(parents=True, exist_ok=True)
        self.settings.worker_heartbeat_file.touch()

    def _update_ready_file(self) -> None:
        ready_file = self.settings.worker_ready_file
        if not self._source_connected or not REQUIRED_EVENT_KEYS.issubset(
            self._ready_events
        ):
            ready_file.unlink(missing_ok=True)
            return
        ready_file.parent.mkdir(parents=True, exist_ok=True)
        ready_file.write_text(
            json.dumps(
                {
                    "ready_at": datetime.now(UTC).isoformat(),
                    "source_connected": True,
                    "event_keys": sorted(self._ready_events),
                    "optional_event_keys": sorted(
                        event_key
                        for event_key, _, _ in EVENT_ROUTES
                        if event_key not in REQUIRED_EVENT_KEYS
                    ),
                }
            )
            + "\n"
        )

    def stop(self) -> None:
        self._stopping = True
