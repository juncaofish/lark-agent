import asyncio
import json
import logging
import re
import shlex
import shutil
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from app.services.codex_app_server import (
    APP_SERVER_STREAM_LIMIT,
    AppServerError,
    ProgressCallback,
    TurnExecutionTimeout,
    TurnStartedCallback,
    _display_value,
    _redact_cli_arguments,
)
from app.services.progress import ProgressEvent, ToolActivity, assistant_text

logger = logging.getLogger(__name__)

CANCEL_GRACE_SECONDS = 10.0

_EXIT_CODE_HEADER_RE = re.compile(
    r"^Command exited with code (-?\d+)\.\r?\n(?:\r?\nCommand output:\r?\n)?",
    re.DOTALL,
)


@dataclass(frozen=True)
class AgyTurnOutcome:
    session_id: str
    turn_id: str
    status: str
    final_text: str
    error: str = ""
    exit_codes: tuple[int, ...] = ()


@dataclass
class _SessionTurnState:
    turn_id: str
    on_progress: ProgressCallback | None = None
    current_message_id: str = ""
    message_blocks: list[list[str]] = field(default_factory=list)
    emitted_block_count: int = 0
    tool_started_at: dict[str, float] = field(default_factory=dict)
    exit_codes: list[int] = field(default_factory=list)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)

    def append_message_chunk(self, message_id: str, text: str) -> None:
        if not text:
            return
        effective_id = message_id or "__default__"
        if not self.message_blocks or effective_id != self.current_message_id:
            self._emit_pending_commentary()
            self.current_message_id = effective_id
            self.message_blocks.append([text])
        else:
            self.message_blocks[-1].append(text)

    def flush_commentary_before_tool(self) -> None:
        self._emit_pending_commentary()

    def _emit_pending_commentary(self) -> None:
        if not self.on_progress:
            self.emitted_block_count = len(self.message_blocks)
            return
        while self.emitted_block_count < len(self.message_blocks):
            block_text = "".join(self.message_blocks[self.emitted_block_count]).strip()
            self.emitted_block_count += 1
            if not block_text or _looks_like_json_envelope(block_text):
                continue
            cleaned = _display_value(assistant_text(block_text), 800, parse_json=False)
            if cleaned:
                try:
                    self.on_progress(cleaned)
                except Exception:
                    logger.exception("agy_progress_callback_failed turn_id=%s", self.turn_id)

    def final_text(self) -> str:
        for block in reversed(self.message_blocks):
            joined = "".join(block).strip()
            if joined:
                return joined
        return ""


class AgyAcpServer:
    def __init__(
        self,
        agy_bin: str = "agy",
        disable_mcp_servers: bool = True,
        cancel_grace_seconds: float = CANCEL_GRACE_SECONDS,
    ):
        self.agy_bin = agy_bin
        self.disable_mcp_servers = disable_mcp_servers
        self.cancel_grace_seconds = cancel_grace_seconds
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._request_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, object]]] = {}
        self._active_sessions: dict[str, _SessionTurnState] = {}
        self._write_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._stderr_lines: deque[str] = deque(maxlen=20)
        self.available_models: tuple[tuple[str, str], ...] = ()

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
            resolved_bin = shutil.which(self.agy_bin)
            if not resolved_bin and self.agy_bin == "agy":
                candidate = Path.home() / ".local" / "bin" / "agy"
                if candidate.is_file():
                    resolved_bin = str(candidate)
            command = [
                resolved_bin or self.agy_bin,
                "acp",
                "--stdio",
                "--dangerously-skip-permissions",
            ]
            try:
                self._process = await asyncio.create_subprocess_exec(
                    *command,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    limit=APP_SERVER_STREAM_LIMIT,
                )
            except FileNotFoundError as exc:
                raise AppServerError(f"AGY executable not found: {self.agy_bin}") from exc
            assert self._process.stdout and self._process.stderr
            self._reader_task = asyncio.create_task(self._read_stdout(self._process.stdout))
            self._stderr_task = asyncio.create_task(self._read_stderr(self._process.stderr))
            await self.request(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "lark-cli-gateway", "version": "0.1.0"},
                },
                timeout=15,
            )
            logger.info("agy_acp_server_ready pid=%s", self._process.pid)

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
        self._active_sessions.clear()

    async def request(
        self, method: str, params: dict[str, object], timeout: int = 30
    ) -> dict[str, object]:
        if not self.is_ready and method != "initialize":
            await self.start()
        self._request_id += 1
        request_id = self._request_id
        future: asyncio.Future[dict[str, object]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._write(
                {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
            )
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            self._pending.pop(request_id, None)

    async def notify(self, method: str, params: dict[str, object]) -> None:
        if not self.is_ready:
            return
        await self._write({"jsonrpc": "2.0", "method": method, "params": params})

    async def create_session(self, cwd: str, developer_instructions: str) -> str:
        params: dict[str, object] = {
            "cwd": cwd,
            "_meta": {
                "antigravity": {
                    "systemPrompt": {"append": developer_instructions},
                }
            },
        }
        if self.disable_mcp_servers:
            params["mcpServers"] = []
        response = await self.request("session/new", params, timeout=60)
        self._record_available_models(response)
        session_id = response.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise AppServerError("session/new returned no sessionId")
        return session_id

    async def resume_session(self, session_id: str, cwd: str) -> None:
        params: dict[str, object] = {"sessionId": session_id, "cwd": cwd}
        if self.disable_mcp_servers:
            params["mcpServers"] = []
        response = await self.request("session/resume", params, timeout=60)
        self._record_available_models(response)

    def _record_available_models(self, response: dict[str, object]) -> None:
        models_obj = response.get("models")
        if not isinstance(models_obj, dict):
            return
        raw_list = models_obj.get("availableModels")
        if not isinstance(raw_list, list):
            return
        parsed: list[tuple[str, str]] = []
        for entry in raw_list:
            if not isinstance(entry, dict):
                continue
            model_id = entry.get("modelId")
            name = entry.get("name")
            if isinstance(model_id, str) and model_id:
                parsed.append((model_id, str(name or model_id)))
        if parsed:
            self.available_models = tuple(parsed)

    async def set_model(self, session_id: str, model: str) -> None:
        await self.request(
            "session/set_model",
            {"sessionId": session_id, "modelId": model},
            timeout=15,
        )

    async def close_session(self, session_id: str) -> None:
        if not self.is_ready:
            return
        with suppress(AppServerError, TimeoutError):
            await self.request("session/close", {"sessionId": session_id}, timeout=5)

    async def cancel_session(self, session_id: str) -> None:
        state = self._active_sessions.get(session_id)
        if state is not None:
            state.cancel_event.set()
        await self.notify("session/cancel", {"sessionId": session_id})

    async def start_turn(
        self,
        session_id: str,
        prompt: list[dict[str, object]],
        timeout: int,
        on_progress: ProgressCallback | None = None,
        on_started: TurnStartedCallback | None = None,
    ) -> AgyTurnOutcome:
        if not self.is_ready:
            await self.start()
        self._request_id += 1
        request_id = self._request_id
        turn_id = f"agy-turn-{request_id}"
        state = _SessionTurnState(turn_id=turn_id, on_progress=on_progress)
        self._active_sessions[session_id] = state
        future: asyncio.Future[dict[str, object]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._write(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "session/prompt",
                    "params": {"sessionId": session_id, "prompt": prompt},
                }
            )
            if on_started:
                await on_started(session_id, turn_id)
            try:
                result, forced_cancel = await _await_with_cancel_grace(
                    future,
                    state.cancel_event,
                    timeout=timeout,
                    cancel_grace_seconds=self.cancel_grace_seconds,
                )
            except TimeoutError as exc:
                with suppress(AppServerError):
                    await self.cancel_session(session_id)
                raise TurnExecutionTimeout(session_id, turn_id, timeout) from exc
            if forced_cancel or result is None:
                logger.warning(
                    "agy_turn_cancel_grace_exceeded session_id=%s turn_id=%s grace_s=%s",
                    session_id,
                    turn_id,
                    self.cancel_grace_seconds,
                )
                status = "interrupted"
            else:
                stop_reason = str(result.get("stopReason", "end_turn"))
                if stop_reason in {"cancelled", "canceled", "interrupted"}:
                    status = "interrupted"
                elif stop_reason == "end_turn":
                    status = "completed"
                else:
                    status = stop_reason
            return AgyTurnOutcome(
                session_id=session_id,
                turn_id=turn_id,
                status=status,
                final_text=state.final_text(),
                exit_codes=tuple(state.exit_codes),
            )
        finally:
            self._pending.pop(request_id, None)
            if self._active_sessions.get(session_id) is state:
                self._active_sessions.pop(session_id, None)

    async def _write(self, payload: dict[str, object]) -> None:
        process = self._process
        if not process or not process.stdin or process.returncode is not None:
            raise AppServerError("AGY ACP server is not running")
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
                    logger.error("agy_acp_invalid_json line=%r", raw_line[-500:])
                    continue
                if "id" in payload and ("result" in payload or "error" in payload):
                    self._handle_response(payload)
                elif "method" in payload and "id" in payload:
                    await self._handle_server_request(payload)
                elif "method" in payload:
                    self._handle_notification(payload)
        except Exception as exc:
            read_error = exc
            logger.exception("agy_acp_response_reader_failed")
        finally:
            details = "\n".join(self._stderr_lines)
            reason = (
                f"{type(read_error).__name__}: {read_error}"
                if read_error
                else "response stream closed"
            )
            error = AppServerError(f"AGY ACP connection closed ({reason}): {details}")
            for future in self._pending.values():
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
        params = payload.get("params")
        if method == "session/request_permission" and isinstance(request_id, int):
            option_id = _select_allow_option(params if isinstance(params, dict) else {})
            if option_id:
                await self._write(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {"outcome": {"outcome": "selected", "optionId": option_id}},
                    }
                )
            else:
                await self._write(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {"outcome": {"outcome": "cancelled"}},
                    }
                )
            return
        if isinstance(request_id, int):
            await self._write(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": f"unsupported request: {method}"},
                }
            )

    def _handle_notification(self, payload: dict[str, object]) -> None:
        if payload.get("method") != "session/update":
            return
        params = payload.get("params")
        if not isinstance(params, dict):
            return
        session_id = params.get("sessionId")
        update = params.get("update")
        if not isinstance(session_id, str) or not isinstance(update, dict):
            return
        state = self._active_sessions.get(session_id)
        if not state:
            return
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content")
            if isinstance(content, dict) and content.get("type") == "text":
                text = content.get("text")
                if isinstance(text, str):
                    message_id = str(update.get("messageId") or "")
                    state.append_message_chunk(message_id, text)
            return
        if kind not in {"tool_call", "tool_call_update"}:
            return
        state.flush_commentary_before_tool()
        event, exit_code = _agy_progress_event(update, state.tool_started_at)
        if exit_code is not None:
            state.exit_codes.append(exit_code)
        if event and state.on_progress:
            try:
                state.on_progress(event)
            except Exception:
                logger.exception("agy_progress_callback_failed turn_id=%s", state.turn_id)

    async def _read_stderr(self, stream: asyncio.StreamReader) -> None:
        async for raw_line in stream:
            line = raw_line.decode(errors="replace").rstrip()
            self._stderr_lines.append(line)
            logger.info("agy_acp: %s", line)


async def _await_with_cancel_grace(
    future: asyncio.Future[dict[str, object]],
    cancel_event: asyncio.Event,
    *,
    timeout: float,
    cancel_grace_seconds: float,
) -> tuple[dict[str, object] | None, bool]:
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
            result = await asyncio.wait_for(
                asyncio.shield(future), timeout=cancel_grace_seconds
            )
            return result, False
        except TimeoutError:
            return None, True
    finally:
        cancel_waiter.cancel()
        with suppress(asyncio.CancelledError):
            await cancel_waiter


def _select_allow_option(params: dict[str, object]) -> str | None:
    options = params.get("options")
    if not isinstance(options, list):
        return None
    for option in options:
        if not isinstance(option, dict):
            continue
        kind = str(option.get("kind") or "")
        option_id = option.get("optionId")
        if kind.startswith("allow") and isinstance(option_id, str) and option_id:
            return option_id
    return None


def _looks_like_json_envelope(text: str) -> bool:
    stripped = text.strip()
    return stripped.startswith("{") or stripped.startswith("```json")


def _agy_progress_event(
    update: dict[str, object], started_map: dict[str, float]
) -> tuple[ProgressEvent | None, int | None]:
    tool_id = update.get("toolCallId")
    if not isinstance(tool_id, str) or not tool_id:
        return None, None
    raw_status = str(update.get("status") or "in_progress")
    if raw_status in {"in_progress", "pending"}:
        status = "running"
        started_map.setdefault(tool_id, time.monotonic())
        duration_ms: int | None = None
    else:
        started_at = started_map.pop(tool_id, None)
        duration_ms = (
            round((time.monotonic() - started_at) * 1000) if started_at is not None else None
        )
        if raw_status == "completed":
            status = "completed"
        elif raw_status in {"cancelled", "canceled", "interrupted"}:
            status = "interrupted"
        else:
            status = "failed"

    raw_name = str(update.get("name") or "")
    tool_kind = str(update.get("kind") or "")
    args_obj = update.get("args")
    if not isinstance(args_obj, dict):
        raw_input = update.get("rawInput")
        args_obj = raw_input if isinstance(raw_input, dict) else {}

    output_value, exit_code = _extract_tool_output(update)
    if status == "completed" and isinstance(exit_code, int) and exit_code != 0:
        status = "failed"

    name, arguments, cwd = _format_agy_tool(raw_name, tool_kind, args_obj, update)
    activity = ToolActivity(
        item_id=tool_id,
        name=_display_value(name, 100),
        status=status,
        arguments=_display_value(arguments, 1000),
        output=_display_value(output_value, 1600) if status != "running" else "",
        cwd=_display_value(cwd, 300),
        exit_code=exit_code if status != "running" else None,
        duration_ms=duration_ms,
    )
    return activity, (exit_code if status != "running" else None)


def _extract_tool_output(update: dict[str, object]) -> tuple[object, int | None]:
    exit_code: int | None = None
    output_value: object = ""
    raw_output = update.get("rawOutput")
    if isinstance(raw_output, dict):
        raw_code = raw_output.get("exit_code")
        if isinstance(raw_code, int):
            exit_code = raw_code
        output_value = (
            raw_output.get("output")
            if "output" in raw_output
            else (raw_output.get("result") if "result" in raw_output else raw_output)
        )
    elif raw_output is not None:
        output_value = raw_output

    if not output_value:
        content = update.get("content")
        if isinstance(content, list):
            texts: list[str] = []
            for entry in content:
                if not isinstance(entry, dict):
                    continue
                inner = entry.get("content")
                if isinstance(inner, dict) and isinstance(inner.get("text"), str):
                    texts.append(inner["text"])
                elif isinstance(entry.get("text"), str):
                    texts.append(entry["text"])
            if texts:
                output_value = "\n".join(texts)

    if isinstance(output_value, str):
        match = _EXIT_CODE_HEADER_RE.match(output_value)
        if match:
            if exit_code is None:
                with suppress(ValueError):
                    exit_code = int(match.group(1))
            output_value = output_value[match.end() :].rstrip()
    return output_value, exit_code


def _format_agy_tool(
    raw_name: str,
    tool_kind: str,
    args: dict[str, object],
    update: dict[str, object],
) -> tuple[str, object, str]:
    if raw_name == "run_command" or tool_kind == "execute":
        command_line = str(args.get("CommandLine") or args.get("command") or "")
        cmd_bin = _extract_command_binary(command_line)
        display_name = f"执行命令 · {cmd_bin}" if cmd_bin else "执行命令"
        cwd = str(args.get("Cwd") or args.get("cwd") or "")
        return display_name, command_line or args, cwd
    if raw_name == "search_web":
        return "网页搜索", args.get("query") or args, ""
    if raw_name in {
        "edit_file",
        "write_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "sed_file",
    } or tool_kind == "edit":
        path = args.get("Path") or args.get("TargetFile")
        return "修改文件", path or args, ""
    if raw_name in {"read_file", "view_file", "list_dir", "find_by_name", "grep_search"}:
        return f"读取 · {raw_name}", args, ""
    fallback = raw_name or str(update.get("title") or "工具调用")
    return fallback, args, ""


def _extract_command_binary(command_line: str) -> str:
    if not command_line.strip():
        return ""
    try:
        parts = shlex.split(command_line)
    except ValueError:
        parts = command_line.split()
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
        return ""
    _redact_cli_arguments(parts[1:])
    return Path(parts[0]).name
