import asyncio
import json
import logging
import re
import shlex
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from app.services.progress import ProgressEvent, ToolActivity, assistant_text

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[ProgressEvent], None]
TurnStartedCallback = Callable[[str, str], Awaitable[None]]
APP_SERVER_STREAM_LIMIT = 64 * 1024 * 1024
CANCEL_GRACE_SECONDS = 10.0
SENSITIVE_NAME = re.compile(
    r"(?:authorization|cookie|password|passwd|secret|token|api[_-]?key)", re.IGNORECASE
)


class AppServerError(RuntimeError):
    pass


class TurnStartTimeout(TimeoutError):
    def __init__(self, timeout_seconds: int):
        self.timeout_seconds = timeout_seconds
        super().__init__(f"turn/start timed out after {timeout_seconds}s")


class TurnExecutionTimeout(TimeoutError):
    def __init__(self, thread_id: str, turn_id: str, timeout_seconds: int):
        self.thread_id = thread_id
        self.turn_id = turn_id
        self.timeout_seconds = timeout_seconds
        super().__init__(f"turn {turn_id} timed out after {timeout_seconds}s")


@dataclass(frozen=True)
class TurnOutcome:
    thread_id: str
    turn_id: str
    status: str
    final_text: str
    error: str = ""


class CodexAppServer:
    def __init__(
        self,
        disable_mcp_servers: bool = True,
        cancel_grace_seconds: float = CANCEL_GRACE_SECONDS,
    ):
        self.disable_mcp_servers = disable_mcp_servers
        self.cancel_grace_seconds = cancel_grace_seconds
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._request_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, object]]] = {}
        self._turn_waiters: dict[str, asyncio.Future[TurnOutcome]] = {}
        self._turn_cancel_events: dict[str, asyncio.Event] = {}
        self._completed_turns: dict[str, TurnOutcome] = {}
        self._abandoned_turns: set[str] = set()
        self._agent_messages: dict[str, list[str]] = {}
        self._progress_callbacks: dict[str, ProgressCallback] = {}
        self._thread_progress_callbacks: dict[str, ProgressCallback] = {}
        self._write_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._stderr_lines: deque[str] = deque(maxlen=20)

    @property
    def is_ready(self) -> bool:
        return (
            self._process is not None
            and self._process.returncode is None
            and self._reader_task is not None
            and not self._reader_task.done()
        )

    async def start(self) -> None:
        async with self._lifecycle_lock:
            if self.is_ready:
                return
            await self._stop_unlocked()
            command = ["codex", "app-server"]
            if self.disable_mcp_servers:
                command.extend(["--config", "mcp_servers={}"])
            command.extend(["--listen", "stdio://"])
            self._process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=APP_SERVER_STREAM_LIMIT,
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
            await self._stop_unlocked()

    async def _stop_unlocked(self) -> None:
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
        self._completed_turns.clear()
        self._abandoned_turns.clear()
        self._turn_cancel_events.clear()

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

    async def start_turn(
        self,
        params: dict[str, object],
        timeout: int,
        on_progress: ProgressCallback | None = None,
        on_started: TurnStartedCallback | None = None,
    ) -> TurnOutcome:
        thread_id = params.get("threadId")
        if on_progress and isinstance(thread_id, str):
            self._thread_progress_callbacks[thread_id] = on_progress
        turn_id: str | None = None
        try:
            try:
                response = await self.request("turn/start", params, timeout=30)
            except TimeoutError as exc:
                raise TurnStartTimeout(30) from exc
            turn = response.get("turn")
            if not isinstance(turn, dict) or not isinstance(turn.get("id"), str):
                raise AppServerError("turn/start returned no turn id")
            turn_id = turn["id"]
            cancel_event = self._turn_cancel_events.setdefault(turn_id, asyncio.Event())
            if on_started and isinstance(thread_id, str):
                await on_started(thread_id, turn_id)
            if on_progress:
                self._progress_callbacks[turn_id] = on_progress
            completed = self._completed_turns.pop(turn_id, None)
            if completed:
                return completed
            future: asyncio.Future[TurnOutcome] = asyncio.get_running_loop().create_future()
            self._turn_waiters[turn_id] = future
            try:
                outcome, forced_cancel = await _await_turn_with_cancel_grace(
                    future,
                    cancel_event,
                    timeout=timeout,
                    cancel_grace_seconds=self.cancel_grace_seconds,
                )
            except TimeoutError as exc:
                self._abandoned_turns.add(turn_id)
                try:
                    await self.request(
                        "turn/interrupt",
                        {"threadId": thread_id, "turnId": turn_id},
                        timeout=5,
                    )
                except (AppServerError, TimeoutError):
                    logger.exception(
                        "codex_turn_interrupt_failed thread_id=%s turn_id=%s",
                        thread_id,
                        turn_id,
                    )
                raise TurnExecutionTimeout(str(thread_id), turn_id, timeout) from exc
            if forced_cancel or outcome is None:
                self._abandoned_turns.add(turn_id)
                messages = self._agent_messages.get(turn_id, [])
                logger.warning(
                    "codex_turn_cancel_grace_exceeded thread_id=%s turn_id=%s grace_s=%s",
                    thread_id,
                    turn_id,
                    self.cancel_grace_seconds,
                )
                return TurnOutcome(
                    thread_id=str(thread_id or ""),
                    turn_id=turn_id,
                    status="interrupted",
                    final_text=messages[-1] if messages else "",
                )
            return outcome
        finally:
            if turn_id:
                self._turn_waiters.pop(turn_id, None)
                self._turn_cancel_events.pop(turn_id, None)
                self._agent_messages.pop(turn_id, None)
                self._progress_callbacks.pop(turn_id, None)
            if on_progress and isinstance(thread_id, str):
                self._thread_progress_callbacks.pop(thread_id, None)

    async def interrupt_turn(self, thread_id: str, turn_id: str) -> None:
        cancel_event = self._turn_cancel_events.get(turn_id)
        if cancel_event is not None:
            cancel_event.set()
        await self.request(
            "turn/interrupt",
            {"threadId": thread_id, "turnId": turn_id},
            timeout=5,
        )

    async def _write(self, payload: dict[str, object]) -> None:
        process = self._process
        if not process or not process.stdin or process.returncode is not None:
            raise AppServerError("Codex app-server is not running")
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode()
        async with self._write_lock:
            process.stdin.write(raw)
            await process.stdin.drain()

    async def _read_stdout(self, stream: asyncio.StreamReader) -> None:
        read_error: Exception | None = None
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
        except Exception as exc:
            read_error = exc
            logger.exception("codex_app_server_response_reader_failed")
        finally:
            details = "\n".join(self._stderr_lines)
            reason = (
                f"{type(read_error).__name__}: {read_error}"
                if read_error
                else "response stream closed"
            )
            error = AppServerError(
                f"Codex app-server connection closed ({reason}): {details}"
            )
            process = self._process
            if process and process.returncode is None:
                logger.error("codex_app_server_response_stream_closed pid=%s", process.pid)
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
        turn_id = params.get("turnId")
        if isinstance(turn_id, str):
            progress = _progress_event(str(method), params)
            thread_id = params.get("threadId")
            callback = self._progress_callbacks.get(turn_id)
            if not callback and isinstance(thread_id, str):
                callback = self._thread_progress_callbacks.get(thread_id)
            if progress and callback:
                try:
                    callback(progress)
                except Exception:
                    logger.exception("codex_progress_callback_failed turn_id=%s", turn_id)
        if method == "item/completed":
            item = params.get("item")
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
        if turn_id in self._abandoned_turns:
            self._abandoned_turns.discard(turn_id)
            self._agent_messages.pop(turn_id, None)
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


async def _await_turn_with_cancel_grace(
    future: asyncio.Future[TurnOutcome],
    cancel_event: asyncio.Event,
    *,
    timeout: float,
    cancel_grace_seconds: float,
) -> tuple[TurnOutcome | None, bool]:
    if future.done():
        return future.result(), False
    if timeout <= 0:
        raise TimeoutError
    cancel_waiter = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait(
            {future, cancel_waiter},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done:
            raise TimeoutError
        if future in done:
            return future.result(), False
        try:
            outcome = await asyncio.wait_for(
                asyncio.shield(future), timeout=cancel_grace_seconds
            )
            return outcome, False
        except TimeoutError:
            return None, True
    finally:
        cancel_waiter.cancel()
        with suppress(asyncio.CancelledError):
            await cancel_waiter


def _progress_event(method: str, params: dict[str, object]) -> ProgressEvent | None:
    item = params.get("item")
    if not isinstance(item, dict) or method not in {"item/started", "item/completed"}:
        return None
    kind = item.get("type")
    if kind == "agentMessage":
        if method == "item/completed" and item.get("phase") == "commentary":
            text = item.get("text")
            if isinstance(text, str):
                return _display_value(assistant_text(text), 800, parse_json=False)
        return None
    if kind not in {
        "commandExecution",
        "mcpToolCall",
        "dynamicToolCall",
        "webSearch",
        "fileChange",
    }:
        return None
    item_id = item.get("id")
    if not isinstance(item_id, str) or not item_id:
        return _progress_text(method, params)
    running = method == "item/started"
    status = "running" if running else "completed"
    if not running:
        raw_status = item.get("status")
        if raw_status in {"failed", "declined"} or item.get("success") is False:
            status = "failed"
        elif raw_status == "interrupted":
            status = "interrupted"
        result = item.get("result")
        if item.get("error") or (isinstance(result, dict) and result.get("isError")):
            status = "failed"
    arguments: object = ""
    output: object = ""
    cwd = ""
    exit_code = item.get("exitCode")
    if kind == "commandExecution":
        name, _ = _command_parts(item)
        name = f"执行命令 · {name}" if name else "执行命令"
        command = item.get("command")
        arguments = (
            shlex.join(str(part) for part in command) if isinstance(command, list) else command
        )
        cwd = _display_value(item.get("cwd"), 300)
        output = item.get("aggregatedOutput")
        if not running and isinstance(exit_code, int) and exit_code != 0:
            status = "failed"
        elif not running and exit_code is None and status == "completed":
            status = "unknown"
    elif kind in {"mcpToolCall", "dynamicToolCall"}:
        name = _tool_name(item) or "工具调用"
        arguments = item.get("arguments")
        output = item.get("error") or item.get("result") or item.get("contentItems")
    elif kind == "webSearch":
        name = "网页搜索"
        arguments = item.get("query") or item.get("action")
    else:
        name = "修改文件"
        arguments = item.get("changes")
    duration = item.get("durationMs")
    return ToolActivity(
        item_id=item_id,
        name=_display_value(name, 100),
        status=status,
        arguments=_display_value(arguments, 1000),
        output=_display_value(output, 1600),
        cwd=cwd,
        exit_code=exit_code if isinstance(exit_code, int) else None,
        duration_ms=duration if isinstance(duration, int) else None,
    )


def _display_value(value: object, limit: int, *, parse_json: bool = True) -> str:
    """Redact before truncating; preserve line breaks in command/output previews."""
    if value is None:
        return ""
    if parse_json and isinstance(value, str):
        with suppress(json.JSONDecodeError):
            value = json.loads(value)
    value = _redact_value(value)
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    text = re.sub(
        r"(?im)^(\s*(?:authorization|cookie|set-cookie)\s*:\s*).*$",
        r"\1[已隐藏]",
        text,
    )
    text = re.sub(r"(?i)\bBearer\s+[^\s\"']+", "Bearer [已隐藏]", text)
    text = re.sub(
        r"(?i)([\w-]*(?:authorization|cookie|password|passwd|secret|token|api[_-]?key)"
        r"[\w-]*[\"']?\s*(?:[:=]\s*|\s+))(?:[\"'][^\"'\n]*[\"']|[^\s,;}]+)",
        r"\1[已隐藏]",
        text,
    )
    text = re.sub(r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_]+)\b", "[已隐藏]", text)
    return text if len(text) <= limit else text[:limit] + "\n…（内容已截断）"


def _progress_text(method: str, params: dict[str, object]) -> str | None:
    item = params.get("item")
    if not isinstance(item, dict):
        return None
    item_type = str(item.get("type", ""))
    if method == "item/started":
        if item_type == "commandExecution":
            return _command_progress(item)
        if item_type == "mcpToolCall":
            return _tool_progress(item, "MCP 工具")
        if item_type == "dynamicToolCall":
            return _tool_progress(item, "动态工具")
        if item_type == "webSearch":
            query = _shorten(str(item.get("query") or ""))
            return f"调用工具：网页搜索\n参数：{query}" if query else "调用工具：网页搜索"
        if item_type == "fileChange":
            return "正在更新文件"
    if method == "item/completed":
        if item_type == "commandExecution":
            exit_code = item.get("exitCode")
            status = "成功" if exit_code == 0 else f"失败（退出码 {exit_code}）"
            name, _ = _command_parts(item)
            tool = f"命令 / {name}" if name else "命令"
            return f"工具结果：{tool} · {status}{_duration(item)}"
        if item_type in {"mcpToolCall", "dynamicToolCall"}:
            status = item.get("status")
            result = "成功" if status == "completed" else "失败"
            fallback = "MCP 工具" if item_type == "mcpToolCall" else "动态工具"
            return f"工具结果：{_tool_name(item) or fallback} · {result}{_duration(item)}"
        if item_type == "webSearch":
            return "资料检索完成，正在处理结果"
        if item_type == "fileChange":
            status = "成功" if item.get("status") == "completed" else "失败"
            return f"文件更新：{status}"
        if item_type == "agentMessage":
            return "正在整理最终结果"
    return None


def _tool_name(item: dict[str, object]) -> str:
    tool = _shorten(str(item.get("tool") or ""), 60)
    server = str(item.get("server") or item.get("namespace") or "")
    if server and tool:
        return f"{_shorten(server, 40)} / {tool}"
    return tool or _shorten(server, 40)


def _tool_progress(item: dict[str, object], fallback: str) -> str:
    name = _tool_name(item) or fallback
    arguments = _format_arguments(item.get("arguments"))
    return f"调用工具：{name}\n参数：{arguments}" if arguments else f"调用工具：{name}"


def _command_progress(item: dict[str, object]) -> str:
    name, arguments = _command_parts(item)
    if not name:
        return "调用工具：命令"
    return (
        f"调用工具：命令 / {name}\n参数：{arguments}" if arguments else f"调用工具：命令 / {name}"
    )


def _command_parts(item: dict[str, object]) -> tuple[str, str]:
    command = item.get("command")
    raw = (
        " ".join(str(part) for part in command) if isinstance(command, list) else str(command or "")
    )
    try:
        parts = shlex.split(raw)
    except ValueError:
        parts = raw.split()
    if (
        len(parts) >= 3
        and Path(parts[0]).name in {"bash", "sh", "zsh"}
        and parts[1] in {"-c", "-lc"}
    ):
        try:
            parts = shlex.split(parts[2])
        except ValueError:
            parts = parts[2].split()
    if not parts:
        return "", ""
    name = Path(parts[0]).name
    return name, _redact_cli_arguments(parts[1:])


def _format_arguments(value: object) -> str:
    if value in (None, {}, [], ""):
        return ""
    if isinstance(value, str):
        with suppress(json.JSONDecodeError):
            value = json.loads(value)
    redacted = _redact_value(value)
    try:
        text = json.dumps(redacted, ensure_ascii=False, separators=(",", ":"))
    except TypeError:
        text = str(redacted)
    return _shorten(text, 240)


def _redact_value(value: object, key: str = "") -> object:
    if key and SENSITIVE_NAME.search(key):
        return "[已隐藏]"
    if isinstance(value, dict):
        return {
            str(item_key): _redact_value(item, str(item_key)) for item_key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


def _redact_cli_arguments(arguments: list[str]) -> str:
    safe: list[str] = []
    hide_next = False
    for argument in arguments:
        if hide_next:
            safe.append("[已隐藏]")
            hide_next = False
            continue
        name, separator, value = argument.partition("=")
        if SENSITIVE_NAME.search(name):
            safe.append(f"{name}=[已隐藏]" if separator else name)
            hide_next = not separator
            continue
        safe.append(argument if not separator else f"{name}={value}")
    return _shorten(" ".join(safe), 240)


def _duration(item: dict[str, object]) -> str:
    duration = item.get("durationMs")
    return f"，{duration}ms" if isinstance(duration, int) else ""


def _shorten(text: str, limit: int = 100) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"
