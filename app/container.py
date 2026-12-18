from functools import lru_cache

from app.config import get_settings
from app.database import Repository
from app.services.agent_router import AgentRouter
from app.services.agy_acp_server import AgyAcpServer
from app.services.agy_agent import AgyAgent
from app.services.application import GatewayService
from app.services.codex_agent import CodexAgent
from app.services.codex_app_server import CodexAppServer
from app.services.command_runner import CommandRunner
from app.services.feishu_client import FeishuClient
from app.services.gateway_restarter import GatewayRestarter


@lru_cache
def get_repository() -> Repository:
    settings = get_settings()
    repository = Repository(settings.database_path)
    repository.initialize()
    return repository


@lru_cache
def get_runner() -> CommandRunner:
    settings = get_settings()
    return CommandRunner(
        timeout_seconds=settings.command_timeout_seconds,
        max_concurrent=settings.max_concurrent_commands,
        profile=settings.lark_profile,
    )


@lru_cache
def get_codex_app_server() -> CodexAppServer:
    settings = get_settings()
    return CodexAppServer(disable_mcp_servers=settings.codex_disable_mcp_servers)


@lru_cache
def get_agy_acp_server() -> AgyAcpServer:
    settings = get_settings()
    return AgyAcpServer(
        agy_bin=settings.agy_bin,
        disable_mcp_servers=settings.codex_disable_mcp_servers,
    )


@lru_cache
def get_raw_codex_agent() -> CodexAgent:
    return CodexAgent(get_settings(), get_repository(), get_codex_app_server())


@lru_cache
def get_agy_agent() -> AgyAgent:
    return AgyAgent(get_settings(), get_repository(), get_agy_acp_server())


@lru_cache
def get_codex_agent() -> AgentRouter:
    return AgentRouter(
        get_settings(),
        get_repository(),
        get_raw_codex_agent(),
        get_agy_agent(),
    )


@lru_cache
def get_service() -> GatewayService:
    settings = get_settings()
    runner = get_runner()
    return GatewayService(
        settings,
        get_repository(),
        runner,
        FeishuClient(runner),
        get_codex_agent(),  # type: ignore[arg-type]
        GatewayRestarter(settings.lark_profile),
    )
