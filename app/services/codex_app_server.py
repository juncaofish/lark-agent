import asyncio
import json
import logging
from collections import deque
from contextlib import suppress
from dataclasses import dataclass

logger = logging.getLogger(__name__)


class AppServerError(RuntimeError):
    pass


@dataclass(frozen=True)
class TurnOutcome:
    thread_id: str
    turn_id: str
    status: str
    final_text: str
    error: str = ""


class CodexAppServer:
    def __init__(self, disable_mcp_servers: bool = True):
        self.disable_mcp_servers = disable_mcp_servers
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._request_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, object]]] = {}
        self._turn_waiters: dict[str, asyncio.Future[TurnOutcome]] = {}
        self._completed_turns: dict[str, TurnOutcome] = {}
        self._agent_messages: dict[str, list[str]] = {}
        self._write_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._stderr_lines: deque[str] = deque(maxlen=20)

    @property
    def is_ready(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def start(self) -> None:
        async with self._lifecycle_lock:
            if self.is_ready:
                return
            command = ["codex", "app-server"]
            if self.disable_mcp_servers:
                command.extend(["--config", "mcp_servers={}"])
            command.extend(["--listen", "stdio://"])
            self._process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            assert self._process.stdout and self._process.stderr
            self._reader_task = asyncio.create_task(self._read_stdout(self._process.stdout))
            self._stderr_task = asyncio.create_task(self._read_stderr(self._process.stderr))
            await self.request(
                "initialize",
                {
                    "clientInfo": {"name": "lark-cli-gateway", "version": "0.1.0"},
                    "capabilities": {"experimentalApi": True},
                },
                timeout=15,
            )
            await self.notify("initialized", {})
            logger.info("codex_app_server_ready pid=%s", self._process.pid)

    async def stop(self) -> None:
        async with self._lifecycle_lock:
            process = self._process
            self._process = None
            if process and process.stdin:
                process.stdin.close()
                with suppress(BrokenPipeError):
                    await process.stdin.wait_closed()
            if process and process.returncode is None:
                try:
                    await asyncio.wait_for(process.wait(), timeout=5)
                except TimeoutError:
                    process.terminate()
                    await process.wait()
            for task in (self._reader_task, self._stderr_task):
                if task:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            self._reader_task = None
            self._stderr_task = None

    async def request(
        self, method: str, params: dict[str, object], timeout: int = 30
    ) -> dict[str, object]:
        if not self.is_ready and method != "initialize":
            await self.start()
        self._request_id += 1
        request_id = self._request_id
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._write({"id": request_id, "method": method, "params": params})
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            self._pending.pop(request_id, None)

    async def notify(self, method: str, params: dict[str, object]) -> None:
        await self._write({"method": method, "params": params})

    async def start_turn(self, params: dict[str, object], timeout: int) -> TurnOutcome:
        response = await self.request("turn/start", params, timeout=30)
        turn = response.get("turn")
        if not isinstance(turn, dict) or not isinstance(turn.get("id"), str):
            raise AppServerError("turn/start returned no turn id")
        turn_id = turn["id"]
        completed = self._completed_turns.pop(turn_id, None)
        if completed:
            return completed
        future = asyncio.get_running_loop().create_future()
        self._turn_waiters[turn_id] = future
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            self._turn_waiters.pop(turn_id, None)
            self._agent_messages.pop(turn_id, None)

    async def _write(self, payload: dict[str, object]) -> None:
        process = self._process
        if not process or not process.stdin or process.returncode is not None:
            raise AppServerError("Codex app-server is not running")
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode()
        async with self._write_lock:
            process.stdin.write(raw)
            await process.stdin.drain()

    async def _read_stdout(self, stream: asyncio.StreamReader) -> None:
        try:
            async for raw_line in stream:
                try:
                    payload = json.loads(raw_line)
                except json.JSONDecodeError:
                    logger.error("codex_app_server_invalid_json line=%r", raw_line[-500:])
                    continue
                if "id" in payload and ("result" in payload or "error" in payload):
                    self._handle_response(payload)
                elif "method" in payload and "id" in payload:
                    await self._handle_server_request(payload)
                elif "method" in payload:
                    self._handle_notification(payload)
        finally:
            details = "\n".join(self._stderr_lines)
            error = AppServerError(f"Codex app-server connection closed: {details}")
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(error)
            for future in self._turn_waiters.values():
                if not future.done():
                    future.set_exception(error)

    def _handle_response(self, payload: dict[str, object]) -> None:
        request_id = payload.get("id")
        future = self._pending.get(request_id) if isinstance(request_id, int) else None
        if not future or future.done():
            return
        error = payload.get("error")
        if error:
            future.set_exception(AppServerError(json.dumps(error, ensure_ascii=False)))
            return
        result = payload.get("result")
        future.set_result(result if isinstance(result, dict) else {})

    async def _handle_server_request(self, payload: dict[str, object]) -> None:
        request_id = payload.get("id")
        method = str(payload.get("method", ""))
        if "requestApproval" in method and isinstance(request_id, int):
            await self._write({"id": request_id, "result": {"decision": "decline"}})
            logger.warning("codex_app_server_declined_approval method=%s", method)
            return
        if isinstance(request_id, int):
            await self._write(
                {
                    "id": request_id,
                    "error": {"code": -32601, "message": f"unsupported request: {method}"},
                }
            )

    def _handle_notification(self, payload: dict[str, object]) -> None:
        method = payload.get("method")
        params = payload.get("params")
        if not isinstance(params, dict):
            return
        if method == "item/completed":
            item = params.get("item")
            turn_id = params.get("turnId")
            if (
                isinstance(item, dict)
                and item.get("type") == "agentMessage"
                and isinstance(item.get("text"), str)
                and isinstance(turn_id, str)
            ):
                self._agent_messages.setdefault(turn_id, []).append(item["text"])
            return
        if method != "turn/completed":
            return
        turn = params.get("turn")
        thread_id = params.get("threadId")
        if not isinstance(turn, dict) or not isinstance(thread_id, str):
            return
        turn_id = turn.get("id")
        if not isinstance(turn_id, str):
            return
        error = turn.get("error")
        error_text = str(error.get("message", "")) if isinstance(error, dict) else ""
        messages = self._agent_messages.get(turn_id, [])
        outcome = TurnOutcome(
            thread_id=thread_id,
            turn_id=turn_id,
            status=str(turn.get("status", "failed")),
            final_text=messages[-1] if messages else "",
            error=error_text,
        )
        future = self._turn_waiters.get(turn_id)
        if future and not future.done():
            future.set_result(outcome)
        else:
            self._completed_turns[turn_id] = outcome

    async def _read_stderr(self, stream: asyncio.StreamReader) -> None:
        async for raw_line in stream:
            line = raw_line.decode(errors="replace").rstrip()
            self._stderr_lines.append(line)
            logger.info("codex_app_server: %s", line)
