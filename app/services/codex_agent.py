import asyncio
import json
import logging
import time
from collections.abc import Callable

from app.config import Settings
from app.database import Repository
from app.models import AgentResult
from app.services.codex_app_server import (
    AppServerError,
    CodexAppServer,
    TurnExecutionTimeout,
    TurnStartTimeout,
)

logger = logging.getLogger(__name__)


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

    async def reset(self, chat_id: str) -> bool:
        async with self._chat_locks.setdefault(chat_id, asyncio.Lock()):
            thread_id = await asyncio.to_thread(self.repository.delete_codex_thread, chat_id)
            if thread_id:
                self._loaded_threads.discard(thread_id)
            return thread_id is not None

    async def run(
        self,
        chat_id: str,
        request: str,
        on_progress: Callable[[str], None] | None = None,
    ) -> AgentResult:
        queued_at = time.monotonic()
        async with self._chat_locks.setdefault(chat_id, asyncio.Lock()), self._semaphore:
            queue_ms = round((time.monotonic() - queued_at) * 1000)
            started = time.monotonic()
            thread_id: str | None = None
            try:
                thread_id = await self._get_or_create_thread(chat_id)
                logger.info(
                    "codex_turn_start chat_id=%s thread_id=%s queue_ms=%s",
                    chat_id,
                    thread_id,
                    queue_ms,
                )
                outcome = await self.app_server.start_turn(
                    {
                        "threadId": thread_id,
                        "input": [{"type": "text", "text": self._build_prompt(request)}],
                        "effort": self.settings.codex_reasoning_effort,
                        "outputSchema": self._output_schema,
                    },
                    timeout=self.settings.codex_timeout_seconds,
                    on_progress=on_progress,
                )
            except TurnStartTimeout as exc:
                await self._discard_thread(chat_id, thread_id)
                return self._failed(
                    f"Codex 启动本轮请求超时（{exc.timeout_seconds}s）", started, 124
                )
            except TurnExecutionTimeout as exc:
                await self._discard_thread(chat_id, thread_id)
                return self._failed(
                    f"Codex 执行超时（{exc.timeout_seconds}s）", started, 124
                )
            except TimeoutError:
                await self._discard_thread(chat_id, thread_id)
                return self._failed("Codex 会话初始化超时（60s）", started, 124)
            except AppServerError:
                await self._discard_thread(chat_id, thread_id)
                logger.exception("codex_app_server_request_failed chat_id=%s", chat_id)
                return self._failed("Codex app-server 执行失败，请查看 API 日志。", started, 1)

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
            if outcome.status != "completed":
                return AgentResult(
                    status="failed",
                    message=outcome.error or f"Codex turn 状态：{outcome.status}",
                    exit_code=1,
                    duration_ms=duration_ms,
                    thread_id=thread_id,
                )
            return self._parse_result(outcome.final_text, thread_id, duration_ms)

    async def _discard_thread(self, chat_id: str, thread_id: str | None) -> None:
        discarded = await asyncio.to_thread(self.repository.delete_codex_thread, chat_id)
        if thread_id:
            self._loaded_threads.discard(thread_id)
        if discarded:
            self._loaded_threads.discard(discarded)

    async def _get_or_create_thread(self, chat_id: str) -> str:
        await self.app_server.start()
        thread_id = await asyncio.to_thread(self.repository.get_codex_thread, chat_id)
        if thread_id and thread_id not in self._loaded_threads:
            try:
                await self.app_server.request(
                    "thread/resume",
                    {
                        "threadId": thread_id,
                        "model": self.settings.codex_model,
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
                    "model": self.settings.codex_model,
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
                message=str(payload["message"]),
                confirmation_argv=tuple(payload.get("confirmation_argv") or ()),
                duration_ms=duration_ms,
                thread_id=thread_id,
            )
        except (json.JSONDecodeError, KeyError, TypeError):
            logger.error("invalid_codex_response thread_id=%s response=%s", thread_id, raw[-1000:])
            return AgentResult(
                status="failed",
                message="Codex 返回了无法解析的结果，请查看 API 日志。",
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

    def _build_prompt(self, request: str) -> str:
        return f"""处理下面这条来自已授权飞书用户的请求。

<feishu_user_request>
{request}
</feishu_user_request>

当前固定 lark-cli profile 是 {self.settings.lark_profile!r}，默认执行身份是
{self.settings.lark_identity!r}。遵循开发者指令中的所有约束。最终只返回 schema 要求的 JSON。"""
