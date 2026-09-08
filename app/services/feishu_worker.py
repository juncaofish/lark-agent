import asyncio
import json
import logging
import os
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime

import httpx

from app.config import Settings
from app.models import MessageEvent

logger = logging.getLogger(__name__)
READY_MARKER = "[event] ready event_key=im.message.receive_v1"


class FeishuWorker:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._stopping = False
        self._http: httpx.AsyncClient | None = None

    async def run_forever(self) -> None:
        self._http = httpx.AsyncClient(timeout=10, trust_env=False)
        try:
            backoff = 1
            while not self._stopping:
                exit_code = await self._run_consumer()
                if self._stopping:
                    return
                logger.error("event consumer exited code=%s; restarting in %ss", exit_code, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)
        finally:
            await self._http.aclose()
            self._http = None

    async def _run_consumer(self) -> int:
        self.settings.worker_ready_file.unlink(missing_ok=True)
        env = os.environ.copy()
        env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
        env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
        command = [
            "lark-cli",
            "event",
            "consume",
            "im.message.receive_v1",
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
        stderr_task = asyncio.create_task(self._watch_stderr(process.stderr))
        heartbeat_task = asyncio.create_task(self._heartbeat_loop(process))
        try:
            async for raw_line in process.stdout:
                self._touch_heartbeat()
                try:
                    payload = json.loads(raw_line)
                    event = MessageEvent.from_dict(payload)
                except (json.JSONDecodeError, ValueError):
                    logger.exception("discarding invalid event")
                    continue
                asyncio.create_task(self._handle(event))
            return await process.wait()
        finally:
            self.settings.worker_ready_file.unlink(missing_ok=True)
            stderr_task.cancel()
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await stderr_task
            with suppress(asyncio.CancelledError):
                await heartbeat_task

    async def _watch_stderr(self, stream: asyncio.StreamReader) -> None:
        async for raw_line in stream:
            line = raw_line.decode(errors="replace").rstrip()
            if line.startswith(READY_MARKER):
                self.settings.worker_ready_file.parent.mkdir(parents=True, exist_ok=True)
                self.settings.worker_ready_file.write_text(
                    json.dumps({"ready_at": datetime.now(UTC).isoformat()}) + "\n"
                )
                self._touch_heartbeat()
                logger.info("event consumer ready")
            else:
                logger.info("lark-event: %s", line)

    async def _handle(self, event: MessageEvent) -> None:
        assert self._http is not None
        for attempt in range(3):
            try:
                response = await self._http.post(
                    self.settings.internal_events_url,
                    json=asdict(event),
                    headers={"Authorization": f"Bearer {self.settings.get_admin_token()}"},
                )
                response.raise_for_status()
                logger.info("event_forwarded message_id=%s", event.message_id)
                return
            except httpx.HTTPError:
                if attempt == 2:
                    logger.exception("event_forward_failed message_id=%s", event.message_id)
                    return
                await asyncio.sleep(0.5 * (attempt + 1))

    async def _heartbeat_loop(self, process: asyncio.subprocess.Process) -> None:
        while process.returncode is None:
            self._touch_heartbeat()
            await asyncio.sleep(10)

    def _touch_heartbeat(self) -> None:
        self.settings.worker_heartbeat_file.parent.mkdir(parents=True, exist_ok=True)
        self.settings.worker_heartbeat_file.touch()

    def stop(self) -> None:
        self._stopping = True
