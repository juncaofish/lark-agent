import asyncio
import base64
import json
import logging
import mimetypes
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from app.config import Settings
from app.database import Repository
from app.models import AgentResult
from app.services.agy_acp_server import AgyAcpServer
from app.services.codex_agent import _acquire_with_cancel, _format_chat_context
from app.services.codex_app_server import (
    AppServerError,
    ProgressCallback,
    TurnExecutionTimeout,
    TurnStartTimeout,
)
from app.services.progress import assistant_text

logger = logging.getLogger(__name__)

_VALID_STATUSES = frozenset({"completed", "confirmation_required", "refused", "failed"})


@dataclass
class ActiveAgyTurn:
    request_id: str
    session_id: str = ""
    turn_id: str = ""
    cancel_requested: bool = False
    interrupt_sent: bool = False
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)


class AgyAgent:
    def __init__(
        self,
        settings: Settings,
        repository: Repository,
        acp_server: AgyAcpServer,
    ):
        self.settings = settings
        self.repository = repository
        self.acp_server = acp_server
        self._semaphore = asyncio.Semaphore(settings.codex_max_concurrent)
        self._chat_locks: dict[str, asyncio.Lock] = {}
        self._loaded_sessions: set[str] = set()
        self._session_models: dict[str, str] = {}
        self._active_turns: dict[str, list[ActiveAgyTurn]] = {}
        agent_dir = settings.codex_agent_dir.resolve()
        self._developer_instructions = (agent_dir / "AGENTS.md").read_text()

    @property
    def is_ready(self) -> bool:
        return self.acp_server.is_ready

    async def start(self) -> None:
        await self.acp_server.start()

    async def stop(self) -> None:
        await self.acp_server.stop()
        self._loaded_sessions.clear()
        self._session_models.clear()

    async def reset(self, chat_id: str) -> bool:
        turns = list(self._active_turns.get(chat_id, ()))
        for active in turns:
            active.cancel_requested = True
            active.cancel_event.set()
            if active.session_id and not active.interrupt_sent:
                await self._interrupt_active(active)
        async with self._chat_locks.setdefault(chat_id, asyncio.Lock()):
            session_id = await asyncio.to_thread(self.repository.delete_agy_session, chat_id)
            if session_id:
                self._loaded_sessions.discard(session_id)
                self._session_models.pop(session_id, None)
                await self.acp_server.close_session(session_id)
            return session_id is not None or bool(turns)

    def _find_matching_turns(
        self, chat_id: str, request_id: str | None = None
    ) -> list[ActiveAgyTurn]:
        if chat_id:
            candidates = list(self._active_turns.get(chat_id, ()))
            if request_id is None:
                return candidates
            matched = [item for item in candidates if item.request_id == request_id]
            if matched:
                return matched
        if not request_id:
            return []
        return [
            item
            for turns in self._active_turns.values()
            for item in turns
            if item.request_id == request_id
        ]

    async def interrupt(self, chat_id: str, request_id: str | None = None) -> bool:
        matched = self._find_matching_turns(chat_id, request_id)
        if not matched:
            return False
        for active in matched:
            active.cancel_requested = True
            active.cancel_event.set()
            if active.session_id and not active.interrupt_sent:
                await self._interrupt_active(active)
        return True

    async def run(
        self,
        chat_id: str,
        request: str,
        request_id: str = "",
        on_progress: ProgressCallback | None = None,
        image_paths: tuple[Path, ...] = (),
        model: str | None = None,
        chat_type: str = "",
    ) -> AgentResult:
        target_model = model or self.settings.agy_model
        queued_at = time.monotonic()
        active = ActiveAgyTurn(request_id=request_id)
        chat_turns = self._active_turns.setdefault(chat_id, [])
        chat_turns.append(active)
        chat_lock = self._chat_locks.setdefault(chat_id, asyncio.Lock())
        lock_acquired = False
        sem_acquired = False
        try:
            lock_acquired = await _acquire_with_cancel(chat_lock, active.cancel_event)
            if not lock_acquired:
                return AgentResult(
                    status="interrupted",
                    message="任务已中断。",
                    exit_code=130,
                    duration_ms=round((time.monotonic() - queued_at) * 1000),
                )
            sem_acquired = await _acquire_with_cancel(self._semaphore, active.cancel_event)
            if not sem_acquired or active.cancel_requested:
                return AgentResult(
                    status="interrupted",
                    message="任务已中断。",
                    exit_code=130,
                    duration_ms=round((time.monotonic() - queued_at) * 1000),
                )
            queue_ms = round((time.monotonic() - queued_at) * 1000)
            started = time.monotonic()
            session_id: str | None = None

            async def turn_started(started_session_id: str, turn_id: str) -> None:
                active.session_id = started_session_id
                active.turn_id = turn_id
                if active.cancel_requested and not active.interrupt_sent:
                    await self._interrupt_active(active)

            try:
                session_id = await self._get_or_create_session(chat_id, target_model)
                if active.cancel_requested:
                    return AgentResult(
                        status="interrupted",
                        message="任务已中断。",
                        exit_code=130,
                        duration_ms=round((time.monotonic() - started) * 1000),
                        thread_id=session_id,
                    )
                logger.info(
                    "agy_turn_start chat_id=%s session_id=%s model=%s queue_ms=%s",
                    chat_id,
                    session_id,
                    target_model,
                    queue_ms,
                )
                prompt_blocks: list[dict[str, object]] = [
                    {
                        "type": "text",
                        "text": self._build_prompt(
                            request,
                            chat_id=chat_id,
                            chat_type=chat_type,
                            request_id=request_id,
                        ),
                    }
                ]
                for image_path in image_paths:
                    prompt_blocks.append(_encode_image_block(image_path))
                outcome = await self.acp_server.start_turn(
                    session_id=session_id,
                    prompt=prompt_blocks,
                    timeout=self.settings.codex_timeout_seconds,
                    on_progress=on_progress,
                    on_started=turn_started,
                )
            except TurnStartTimeout as exc:
                await self._discard_session(chat_id, session_id)
                return self._failed(
                    f"Buddy 启动本轮请求超时（{exc.timeout_seconds}s）", started, 124
                )
            except TurnExecutionTimeout as exc:
                await self._discard_session(chat_id, session_id)
                return self._failed(
                    f"Buddy 执行超时（{exc.timeout_seconds}s）", started, 124
                )
            except TimeoutError:
                await self._discard_session(chat_id, session_id)
                return self._failed("Buddy 会话初始化超时（60s）", started, 124)
            except AppServerError as exc:
                await self._discard_session(chat_id, session_id)
                return self._server_failure(exc, chat_id, request_id, started)

            duration_ms = round((time.monotonic() - started) * 1000)
            await asyncio.to_thread(self.repository.record_agy_turn, chat_id)
            logger.info(
                "agy_turn_complete chat_id=%s session_id=%s turn_id=%s status=%s duration_ms=%s",
                chat_id,
                session_id,
                outcome.turn_id,
                outcome.status,
                duration_ms,
            )
            if outcome.status in {"interrupted", "cancelled", "canceled"}:
                return AgentResult(
                    status="interrupted",
                    message="任务已中断。",
                    exit_code=130,
                    duration_ms=duration_ms,
                    thread_id=session_id,
                )
            if outcome.status != "completed":
                return AgentResult(
                    status="failed",
                    message=outcome.error or f"Buddy 任务状态：{outcome.status}",
                    exit_code=1,
                    duration_ms=duration_ms,
                    thread_id=session_id,
                )
            return self._parse_result(
                outcome.final_text, session_id, duration_ms, outcome.exit_codes
            )
        finally:
            with suppress(ValueError):
                chat_turns.remove(active)
            if not chat_turns and self._active_turns.get(chat_id) is chat_turns:
                self._active_turns.pop(chat_id, None)
            if sem_acquired:
                self._semaphore.release()
            if lock_acquired:
                chat_lock.release()

    async def _interrupt_active(self, active: ActiveAgyTurn) -> None:
        active.interrupt_sent = True
        try:
            await self.acp_server.cancel_session(active.session_id)
        except Exception:
            active.interrupt_sent = False
            raise

    async def _discard_session(self, chat_id: str, session_id: str | None) -> None:
        discarded = await asyncio.to_thread(self.repository.delete_agy_session, chat_id)
        for item in (session_id, discarded):
            if item:
                self._loaded_sessions.discard(item)
                self._session_models.pop(item, None)

    async def _get_or_create_session(self, chat_id: str, target_model: str) -> str:
        await self.acp_server.start()
        cwd = str(self.settings.codex_agent_dir.resolve())
        session_id = await asyncio.to_thread(self.repository.get_agy_session, chat_id)
        if session_id and session_id not in self._loaded_sessions:
            try:
                await self.acp_server.resume_session(session_id, cwd)
                self._loaded_sessions.add(session_id)
                logger.info("agy_session_resumed chat_id=%s session_id=%s", chat_id, session_id)
            except (AppServerError, TimeoutError):
                logger.exception(
                    "agy_session_resume_failed chat_id=%s session_id=%s; creating new session",
                    chat_id,
                    session_id,
                )
                await asyncio.to_thread(self.repository.delete_agy_session, chat_id)
                session_id = None
        if not session_id:
            session_id = await self.acp_server.create_session(cwd, self._developer_instructions)
            await asyncio.to_thread(self.repository.save_agy_session, chat_id, session_id)
            self._loaded_sessions.add(session_id)
            logger.info("agy_session_created chat_id=%s session_id=%s", chat_id, session_id)
        if self._session_models.get(session_id) != target_model:
            await self.acp_server.set_model(session_id, target_model)
            self._session_models[session_id] = target_model
        return session_id

    def _parse_result(
        self,
        raw: str,
        session_id: str,
        duration_ms: int,
        exit_codes: tuple[int, ...] = (),
    ) -> AgentResult:
        payload = _extract_json_envelope(raw)
        if payload is not None:
            return AgentResult(
                status=str(payload["status"]),
                message=assistant_text(str(payload["message"])),
                confirmation_argv=tuple(str(x) for x in (payload.get("confirmation_argv") or ())),
                duration_ms=duration_ms,
                thread_id=session_id,
            )
        cleaned = raw.strip()
        if cleaned and 10 not in exit_codes:
            return AgentResult(
                status="completed",
                message=assistant_text(cleaned),
                duration_ms=duration_ms,
                thread_id=session_id,
            )
        error_id = secrets.token_hex(4).upper()
        logger.error(
            "invalid_agy_response error_id=%s session_id=%s response=%s",
            error_id,
            session_id,
            raw[-1000:],
        )
        return AgentResult(
            status="failed",
            message=(
                "Buddy 返回了无法识别的结果。\n\n"
                "建议：发送 /new 开启新会话后重试。\n"
                f"错误编号：{error_id}\n"
                "本机日志：logs/api.log"
            ),
            exit_code=1,
            duration_ms=duration_ms,
            thread_id=session_id,
        )

    def _server_failure(
        self,
        exc: AppServerError,
        chat_id: str,
        request_id: str,
        started: float,
    ) -> AgentResult:
        error_id = secrets.token_hex(4).upper()
        reason, suggestion = _classify_agy_error(str(exc))
        logger.exception(
            "agy_acp_request_failed error_id=%s chat_id=%s request_id=%s",
            error_id,
            chat_id,
            request_id,
            exc_info=exc,
        )
        return self._failed(
            "Buddy 暂时无法完成本次任务。\n\n"
            f"原因：{reason}\n"
            f"建议：{suggestion}\n"
            f"错误编号：{error_id}\n"
            "本机日志：logs/api.log",
            started,
            1,
        )

    def _failed(self, message: str, started: float, exit_code: int) -> AgentResult:
        return AgentResult(
            status="failed",
            message=message,
            exit_code=exit_code,
            duration_ms=round((time.monotonic() - started) * 1000),
        )

    def _build_prompt(
        self,
        request: str,
        *,
        chat_id: str = "",
        chat_type: str = "",
        request_id: str = "",
    ) -> str:
        context_section = _format_chat_context(
            chat_id=chat_id, chat_type=chat_type, request_id=request_id
        )
        return (
            "处理下面这条来自已授权飞书用户的请求。\n"
            f"{context_section}\n"
            "<feishu_user_request>\n"
            f"{request}\n"
            "</feishu_user_request>\n\n"
            f"当前固定 lark-cli profile 是 {self.settings.lark_profile!r}，默认执行身份是\n"
            f"{self.settings.lark_identity!r}。遵循开发者指令中的所有约束。\n"
            "最终必须只输出一个合法 JSON 对象（不要用 Markdown 代码围栏包裹），"
            "严格包含以下三个字段：\n"
            '{"status": "completed" | "confirmation_required" | "refused" | "failed",\n'
            '  "message": "给用户的中文回复", "confirmation_argv": []}'
        )


def _extract_json_envelope(raw: str) -> dict[str, object] | None:
    candidate = raw.strip()
    if candidate.startswith("```"):
        first_newline = candidate.find("\n")
        if first_newline != -1:
            candidate = candidate[first_newline + 1 :]
        if candidate.rstrip().endswith("```"):
            candidate = candidate.rstrip()[:-3].strip()
    for text in (candidate, _slice_outer_braces(candidate)):
        if not text:
            continue
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            continue
        if (
            isinstance(payload, dict)
            and payload.get("status") in _VALID_STATUSES
            and isinstance(payload.get("message"), str)
            and isinstance(payload.get("confirmation_argv", []), list)
        ):
            return payload
    return None


def _slice_outer_braces(text: str) -> str:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return ""
    return text[start : end + 1]


def _encode_image_block(image_path: Path) -> dict[str, object]:
    resolved = image_path.resolve()
    data = resolved.read_bytes()
    mime_type, _ = mimetypes.guess_type(resolved.name)
    if not mime_type or not mime_type.startswith("image/"):
        mime_type = _sniff_image_mime(data)
    return {
        "type": "image",
        "mimeType": mime_type,
        "data": base64.b64encode(data).decode("ascii"),
    }


def _sniff_image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def _classify_agy_error(error: str) -> tuple[str, str]:
    normalized = error.lower()
    if any(v in normalized for v in ("context_length", "context window", "too many tokens")):
        return "当前会话上下文过大。", "发送 /new 开启新会话后重试。"
    if any(v in normalized for v in ("quota", "rate_limit", "rate limit", "resource_exhausted")):
        return "AGY 当前模型受到调用频率或额度限制。", "可发送 `模型` 切换到其他模型，或稍后重试。"
    if any(v in normalized for v in ("unauthorized", "authentication", "unauthenticated", "login")):
        return "AGY 登录状态失效或缺少权限。", "在本机执行 `agy login` 重新登录后重试。"
    disconnect_markers = ("not found", "connection closed", "broken pipe", "not running")
    if any(v in normalized for v in disconnect_markers):
        return "AGY ACP 服务连接意外中断。", "发送 /new 开启新会话后重试。"
    return "AGY 服务返回异常。", "重试一次；若仍失败，请按错误编号查看日志。"
