import asyncio
from pathlib import Path

from app.config import Settings
from app.database import Repository
from app.models import AgentResult
from app.services.agy_agent import AgyAgent
from app.services.codex_agent import CodexAgent
from app.services.codex_app_server import ProgressCallback
from app.services.model_catalog import (
    ModelOption,
    default_model_option,
    describe_selection,
)


class AgentRouter:
    """Routes per-chat agent calls between coexisting Codex and AGY backends."""

    def __init__(
        self,
        settings: Settings,
        repository: Repository,
        codex_agent: CodexAgent,
        agy_agent: AgyAgent,
    ):
        self.settings = settings
        self.repository = repository
        self.codex_agent = codex_agent
        self.agy_agent = agy_agent

    @property
    def is_ready(self) -> bool:
        if self.settings.agent_backend == "agy":
            return self.agy_agent.is_ready
        return self.codex_agent.is_ready

    async def start(self) -> None:
        if self.settings.agent_backend == "agy":
            await self.agy_agent.start()
        else:
            await self.codex_agent.start()

    async def stop(self) -> None:
        await asyncio.gather(self.codex_agent.stop(), self.agy_agent.stop())

    async def get_chat_selection(self, chat_id: str) -> tuple[ModelOption, bool]:
        pref = await asyncio.to_thread(self.repository.get_chat_model_preference, chat_id)
        if pref is None:
            return default_model_option(self.settings), False
        backend, model = pref
        return describe_selection(backend, model, self.settings), True

    async def set_chat_selection(self, chat_id: str, option: ModelOption) -> None:
        await asyncio.to_thread(
            self.repository.save_chat_model_preference,
            chat_id,
            option.backend,
            option.model,
        )

    async def clear_chat_selection(self, chat_id: str) -> ModelOption:
        await asyncio.to_thread(self.repository.delete_chat_model_preference, chat_id)
        return default_model_option(self.settings)

    async def reset(self, chat_id: str) -> bool:
        codex_reset, agy_reset = await asyncio.gather(
            self.codex_agent.reset(chat_id),
            self.agy_agent.reset(chat_id),
        )
        bridge_cleared = await asyncio.to_thread(self.repository.clear_bridge_turns, chat_id)
        return codex_reset or agy_reset or bridge_cleared

    async def interrupt(self, chat_id: str, request_id: str | None = None) -> bool:
        codex_interrupted = await self.codex_agent.interrupt(chat_id, request_id)
        agy_interrupted = await self.agy_agent.interrupt(chat_id, request_id)
        return codex_interrupted or agy_interrupted

    async def list_live_models(
        self,
    ) -> tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]]:
        codex_models: tuple[tuple[str, str], ...] = ()
        list_fn = getattr(self.codex_agent, "list_models", None)
        if callable(list_fn):
            codex_models = await list_fn(only_if_ready=True)
        agy_models: tuple[tuple[str, str], ...] = ()
        acp_server = getattr(self.agy_agent, "acp_server", None)
        if acp_server is not None:
            agy_models = tuple(getattr(acp_server, "available_models", ()) or ())
        return codex_models, agy_models

    async def read_codex_rate_limits(self) -> dict[str, object]:
        read_fn = getattr(self.codex_agent, "read_rate_limits", None)
        if callable(read_fn):
            return await read_fn()
        raise RuntimeError("Codex 额度接口未初始化")

    async def run(
        self,
        chat_id: str,
        request: str,
        request_id: str = "",
        on_progress: ProgressCallback | None = None,
        image_paths: tuple[Path, ...] = (),
        chat_type: str = "",
    ) -> AgentResult:
        option, _ = await self.get_chat_selection(chat_id)
        if option.backend == "agy":
            return await self.agy_agent.run(
                chat_id,
                request,
                request_id=request_id,
                on_progress=on_progress,
                image_paths=image_paths,
                model=option.model,
                chat_type=chat_type,
            )
        return await self.codex_agent.run(
            chat_id,
            request,
            request_id=request_id,
            on_progress=on_progress,
            image_paths=image_paths,
            model=option.model,
            chat_type=chat_type,
        )
