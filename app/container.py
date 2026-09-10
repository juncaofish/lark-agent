from functools import lru_cache

from app.config import get_settings
from app.database import Repository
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
def get_codex_agent() -> CodexAgent:
    return CodexAgent(get_settings(), get_repository(), get_codex_app_server())


@lru_cache
def get_service() -> GatewayService:
    settings = get_settings()
    runner = get_runner()
    return GatewayService(
        settings,
        get_repository(),
        runner,
        FeishuClient(runner),
        get_codex_agent(),
        GatewayRestarter(settings.lark_profile),
    )
