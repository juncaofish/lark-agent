import asyncio
import json
import logging
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from app.config import Settings
from app.database import Repository
from app.models import AgentResult
from app.services.codex_app_server import (
    AppServerError,
    CodexAppServer,
    ProgressCallback,
    TurnExecutionTimeout,
    TurnStartTimeout,
)
from app.services.progress import assistant_text

logger = logging.getLogger(__name__)


@dataclass
class ActiveTurn:
    request_id: str
    thread_id: str = ""
    turn_id: str = ""
    cancel_requested: bool = False
    interrupt_sent: bool = False
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)


class CodexAgent:
    def __init__(
        self,
        settings: Settings,
        repository: Repository,
        app_server: CodexAppServer,
    ):
        self.settings = settings
        self.repository = repository
        self.app_server = app_server
        self._semaphore = asyncio.Semaphore(settings.codex_max_concurrent)
        self._chat_locks: dict[str, asyncio.Lock] = {}
        self._loaded_threads: set[str] = set()
        self._thread_models: dict[str, str] = {}
        self._active_turns: dict[str, list[ActiveTurn]] = {}
        self._cached_models: tuple[tuple[str, str], ...] = ()
        self._cached_models_at: float = 0.0
        agent_dir = settings.codex_agent_dir.resolve()
        self._output_schema = json.loads((agent_dir / "response.schema.json").read_text())
        self._developer_instructions = (agent_dir / "AGENTS.md").read_text()

    @property
    def is_ready(self) -> bool:
        return self.app_server.is_ready

    async def start(self) -> None:
        await self.app_server.start()

    async def stop(self) -> None:
        await self.app_server.stop()
        self._loaded_threads.clear()
        self._thread_models.clear()

    async def list_models(
        self, *, only_if_ready: bool = False, ttl_seconds: float = 300.0
    ) -> tuple[tuple[str, str], ...]:
        now = time.monotonic()
        if self._cached_models and (now - self._cached_models_at) < ttl_seconds:
            return self._cached_models
        if only_if_ready and not self.app_server.is_ready:
            return self._cached_models
        try:
            response = await self.app_server.request("model/list", {}, timeout=5)
        except Exception:
            logger.debug("codex_model_list_unavailable", exc_info=True)
            return self._cached_models
        raw_items = response.get("data")
        if not isinstance(raw_items, list):
            return self._cached_models
        parsed: list[tuple[str, str]] = []
        for entry in raw_items:
            if not isinstance(entry, dict) or entry.get("hidden") is True:
                continue
            model_id = entry.get("id") or entry.get("model")
            display = entry.get("displayName") or model_id
            if isinstance(model_id, str) and model_id:
                parsed.append((model_id, str(display or model_id)))
        if parsed:
            self._cached_models = tuple(parsed)
            self._cached_models_at = now
        return self._cached_models

    async def read_rate_limits(self) -> dict[str, object]:
        return await self.app_server.request("account/rateLimits/read", {}, timeout=8)

    async def reset(self, chat_id: str) -> bool:
        turns = list(self._active_turns.get(chat_id, ()))
        for active in turns:
            active.cancel_requested = True
            active.cancel_event.set()
            if active.thread_id and active.turn_id and not active.interrupt_sent:
                await self._interrupt_active(active)
        async with self._chat_locks.setdefault(chat_id, asyncio.Lock()):
            thread_id = await asyncio.to_thread(self.repository.delete_codex_thread, chat_id)
            if thread_id:
                self._loaded_threads.discard(thread_id)
                self._thread_models.pop(thread_id, None)
            return thread_id is not None or bool(turns)

    def _find_matching_turns(
        self, chat_id: str, request_id: str | None = None
    ) -> list[ActiveTurn]:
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
            if active.thread_id and active.turn_id and not active.interrupt_sent:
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
        queued_at = time.monotonic()
        active = ActiveTurn(request_id=request_id)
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
            thread_id: str | None = None

            async def turn_started(started_thread_id: str, turn_id: str) -> None:
                active.thread_id = started_thread_id
                active.turn_id = turn_id
                if active.cancel_requested and not active.interrupt_sent:
                    await self._interrupt_active(active)

            try:
                target_model = model or self.settings.codex_model
                thread_id = await self._get_or_create_thread(chat_id, model=target_model)
                if active.cancel_requested:
                    return AgentResult(
                        status="interrupted",
                        message="任务已中断。",
                        exit_code=130,
                        duration_ms=round((time.monotonic() - started) * 1000),
                        thread_id=thread_id,
                    )
                logger.info(
                    "codex_turn_start chat_id=%s thread_id=%s queue_ms=%s",
                    chat_id,
                    thread_id,
                    queue_ms,
                )
                turn_input: list[dict[str, object]] = [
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
                    turn_input.append(
                        {"type": "localImage", "path": str(image_path.resolve())}
                    )
                turn_params: dict[str, object] = {
                    "threadId": thread_id,
                    "input": turn_input,
                    "effort": self.settings.codex_reasoning_effort,
                    "outputSchema": self._output_schema,
                }
                previous_model = self._thread_models.get(thread_id)
                if (model and model != self.settings.codex_model) or (
                    previous_model is not None and previous_model != target_model
                ):
                    turn_params["model"] = target_model
                self._thread_models[thread_id] = target_model
                outcome = await self.app_server.start_turn(
                    turn_params,
                    timeout=self.settings.codex_timeout_seconds,
                    on_progress=on_progress,
                    on_started=turn_started,
                )
            except TurnStartTimeout as exc:
                await self._discard_thread(chat_id, thread_id)
                return self._failed(
                    f"Buddy 启动本轮请求超时（{exc.timeout_seconds}s）", started, 124
                )
            except TurnExecutionTimeout as exc:
                await self._discard_thread(chat_id, thread_id)
                return self._failed(
                    f"Buddy 执行超时（{exc.timeout_seconds}s）", started, 124
                )
            except TimeoutError:
                await self._discard_thread(chat_id, thread_id)
                return self._failed("Buddy 会话初始化超时（60s）", started, 124)
            except AppServerError as exc:
                await self._discard_thread(chat_id, thread_id)
                return self._app_server_failure(exc, chat_id, request_id, started)

            duration_ms = round((time.monotonic() - started) * 1000)
            await asyncio.to_thread(self.repository.record_codex_turn, chat_id)
            logger.info(
                "codex_turn_complete chat_id=%s thread_id=%s turn_id=%s status=%s duration_ms=%s",
                chat_id,
                thread_id,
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
                    thread_id=thread_id,
                )
            if outcome.status != "completed":
                return AgentResult(
                    status="failed",
                    message=outcome.error or f"Buddy 任务状态：{outcome.status}",
                    exit_code=1,
                    duration_ms=duration_ms,
                    thread_id=thread_id,
                )
            return self._parse_result(outcome.final_text, thread_id, duration_ms)
        finally:
            with suppress(ValueError):
                chat_turns.remove(active)
            if not chat_turns and self._active_turns.get(chat_id) is chat_turns:
                self._active_turns.pop(chat_id, None)
            if sem_acquired:
                self._semaphore.release()
            if lock_acquired:
                chat_lock.release()

    async def _interrupt_active(self, active: ActiveTurn) -> None:
        active.interrupt_sent = True
        try:
            await self.app_server.interrupt_turn(active.thread_id, active.turn_id)
        except Exception:
            active.interrupt_sent = False
            raise

    def _app_server_failure(
        self,
        exc: AppServerError,
        chat_id: str,
        request_id: str,
        started: float,
    ) -> AgentResult:
        error_id = secrets.token_hex(4).upper()
        reason, suggestion = _classify_app_server_error(str(exc))
        logger.exception(
            "codex_app_server_request_failed error_id=%s chat_id=%s request_id=%s",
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
            "本机日志：/root/lark-cli-gateway/logs/api.log",
            started,
            1,
        )

    async def _discard_thread(self, chat_id: str, thread_id: str | None) -> None:
        discarded = await asyncio.to_thread(self.repository.delete_codex_thread, chat_id)
        if thread_id:
            self._loaded_threads.discard(thread_id)
            self._thread_models.pop(thread_id, None)
        if discarded:
            self._loaded_threads.discard(discarded)
            self._thread_models.pop(discarded, None)

    async def _get_or_create_thread(self, chat_id: str, model: str | None = None) -> str:
        target_model = model or self.settings.codex_model
        await self.app_server.start()
        thread_id = await asyncio.to_thread(self.repository.get_codex_thread, chat_id)
        if thread_id and thread_id not in self._loaded_threads:
            try:
                await self.app_server.request(
                    "thread/resume",
                    {
                        "threadId": thread_id,
                        "model": target_model,
                        "cwd": str(self.settings.codex_agent_dir.resolve()),
                        "approvalPolicy": "never",
                        "sandbox": self.settings.codex_sandbox,
                        "config": self._thread_config(),
                        "developerInstructions": self._developer_instructions,
                        "excludeTurns": True,
                    },
                    timeout=60,
                )
                self._loaded_threads.add(thread_id)
                self._thread_models[thread_id] = target_model
                logger.info("codex_thread_resumed chat_id=%s thread_id=%s", chat_id, thread_id)
            except (AppServerError, TimeoutError):
                logger.exception(
                    "codex_thread_resume_failed chat_id=%s thread_id=%s; creating new thread",
                    chat_id,
                    thread_id,
                )
                await asyncio.to_thread(self.repository.delete_codex_thread, chat_id)
                thread_id = None
        if not thread_id:
            response = await self.app_server.request(
                "thread/start",
                {
                    "model": target_model,
                    "cwd": str(self.settings.codex_agent_dir.resolve()),
                    "approvalPolicy": "never",
                    "sandbox": self.settings.codex_sandbox,
                    "ephemeral": False,
                    "config": self._thread_config(),
                    "developerInstructions": self._developer_instructions,
                },
                timeout=60,
            )
            thread = response.get("thread")
            if not isinstance(thread, dict) or not isinstance(thread.get("id"), str):
                raise AppServerError("thread/start returned no thread id")
            thread_id = thread["id"]
            await asyncio.to_thread(self.repository.save_codex_thread, chat_id, thread_id)
            self._loaded_threads.add(thread_id)
            self._thread_models[thread_id] = target_model
            logger.info("codex_thread_created chat_id=%s thread_id=%s", chat_id, thread_id)
        return thread_id

    def _thread_config(self) -> dict[str, str]:
        return {
            "model_reasoning_effort": self.settings.codex_reasoning_effort,
            "network_access": self.settings.codex_network_access,
            "web_search": self.settings.codex_web_search,
        }

    def _parse_result(self, raw: str, thread_id: str, duration_ms: int) -> AgentResult:
        try:
            payload = json.loads(raw)
            return AgentResult(
                status=str(payload["status"]),
                message=assistant_text(str(payload["message"])),
                confirmation_argv=tuple(payload.get("confirmation_argv") or ()),
                duration_ms=duration_ms,
                thread_id=thread_id,
            )
        except (json.JSONDecodeError, KeyError, TypeError):
            error_id = secrets.token_hex(4).upper()
            logger.error(
                "invalid_codex_response error_id=%s thread_id=%s response=%s",
                error_id,
                thread_id,
                raw[-1000:],
            )
            return AgentResult(
                status="failed",
                message=(
                    "Buddy 返回了无法识别的结果。\n\n"
                    "建议：发送 /new 开启新会话后重试。\n"
                    f"错误编号：{error_id}\n"
                    "本机日志：/root/lark-cli-gateway/logs/api.log"
                ),
                exit_code=1,
                duration_ms=duration_ms,
                thread_id=thread_id,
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
            f"{self.settings.lark_identity!r}。遵循开发者指令中的所有约束。"
            "最终只返回 schema 要求的 JSON。"
        )


async def _acquire_with_cancel(
    resource: asyncio.Lock | asyncio.Semaphore,
    cancel_event: asyncio.Event,
) -> bool:
    if cancel_event.is_set():
        return False
    acquire_task = asyncio.create_task(resource.acquire())
    cancel_task = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait(
            {acquire_task, cancel_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if acquire_task in done:
            await acquire_task
            return True
        acquire_task.cancel()
        try:
            await acquire_task
        except asyncio.CancelledError:
            return False
        resource.release()
        return False
    except BaseException:
        if not acquire_task.done():
            acquire_task.cancel()
            with suppress(asyncio.CancelledError):
                await acquire_task
        elif not acquire_task.cancelled() and acquire_task.exception() is None:
            resource.release()
        raise
    finally:
        cancel_task.cancel()
        with suppress(asyncio.CancelledError):
            await cancel_task


def _format_chat_context(
    *, chat_id: str = "", chat_type: str = "", request_id: str = ""
) -> str:
    if not chat_type:
        return ""
    lines = [f"chat_type: {chat_type}"]
    if chat_id:
        lines.append(f"chat_id: {chat_id}")
    if request_id:
        lines.append(f"trigger_message_id: {request_id}")
    joined = "\n".join(lines)
    return f"\n<feishu_chat_context>\n{joined}\n</feishu_chat_context>\n"


def _classify_app_server_error(error: str) -> tuple[str, str]:
    normalized = error.lower()
    context_errors = ("context_length", "context window", "too many tokens")
    if any(value in normalized for value in context_errors):
        return "当前会话上下文过大。", "发送 /new 开启新会话后重试。"
    if any(value in normalized for value in ("rate_limit", "rate limit", "usage limit")):
        return "Codex 当前受到调用频率或额度限制。", "稍后重试；持续出现时检查 Codex 额度。"
    if any(value in normalized for value in ("unauthorized", "authentication", "login")):
        return "Codex 登录状态失效或缺少权限。", "在本机重新登录 Codex 后重试。"
    if any(value in normalized for value in ("connection closed", "broken pipe", "not running")):
        return "Codex 服务连接意外中断。", "发送 /new 开启新会话后重试。"
    return "Codex 服务返回异常。", "重试一次；若仍失败，请按错误编号查看日志。"
