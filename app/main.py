import asyncio
import logging
import shutil
import time
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, status

from app.config import Settings, get_settings
from app.container import get_codex_agent, get_repository, get_service
from app.models import CardActionEvent, MenuEvent, MessageEvent
from app.services.agent_router import AgentRouter
from app.services.application import GatewayService
from app.services.codex_agent import CodexAgent

logger = logging.getLogger(__name__)
_processing_tasks: set[asyncio.Task[None]] = set()


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=settings.log_level,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
    else:
        logging.getLogger("app").setLevel(settings.log_level)
    get_repository()
    codex = get_codex_agent()
    await codex.start()
    try:
        yield
    finally:
        for task in _processing_tasks:
            task.cancel()
        if _processing_tasks:
            await asyncio.gather(*_processing_tasks, return_exceptions=True)
        await codex.stop()


app = FastAPI(title="Lark CLI Gateway", version="0.1.0", lifespan=lifespan)
SettingsDependency = Annotated[Settings, Depends(get_settings)]
CodexDependency = Annotated[CodexAgent | AgentRouter, Depends(get_codex_agent)]
ServiceDependency = Annotated[GatewayService, Depends(get_service)]


def require_admin(
    settings: SettingsDependency,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    expected = f"Bearer {settings.get_admin_token()}"
    if authorization != expected:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid token")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readiness(settings: SettingsDependency, codex: CodexDependency) -> dict[str, object]:
    ready_file = settings.worker_ready_file
    heartbeat = settings.worker_heartbeat_file
    worker_ready = ready_file.exists() and heartbeat.exists()
    heartbeat_age = time.time() - heartbeat.stat().st_mtime if heartbeat.exists() else None
    worker_ready = worker_ready and heartbeat_age is not None and heartbeat_age < 30
    details = {
        "lark_cli": shutil.which("lark-cli") is not None,
        "database": settings.database_path.exists(),
        "worker": worker_ready,
        "codex_app_server": codex.is_ready,
        "agent_backend": settings.agent_backend,
        "heartbeat_age_seconds": round(heartbeat_age, 1) if heartbeat_age is not None else None,
    }
    if not all(
        (
            details["lark_cli"],
            details["database"],
            details["worker"],
            details["codex_app_server"],
        )
    ):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=details)
    return {"status": "ready", **details}


@app.get("/admin/stats", dependencies=[Depends(require_admin)])
def stats() -> dict[str, int]:
    return get_repository().stats()


@app.post(
    "/internal/events",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin)],
)
async def receive_event(payload: dict[str, object], service: ServiceDependency) -> dict[str, str]:
    try:
        event = MessageEvent.from_dict(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    task = asyncio.create_task(_process_event(event, service))
    _processing_tasks.add(task)
    task.add_done_callback(_processing_tasks.discard)
    return {"status": "accepted", "message_id": event.message_id}


@app.post(
    "/internal/card-actions",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin)],
)
async def receive_card_action(
    payload: dict[str, object], service: ServiceDependency
) -> dict[str, str]:
    try:
        event = CardActionEvent.from_dict(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    task = asyncio.create_task(_process_card_action(event, service))
    _processing_tasks.add(task)
    task.add_done_callback(_processing_tasks.discard)
    return {"status": "accepted", "event_id": event.event_id}


@app.post(
    "/internal/menu-actions",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin)],
)
async def receive_menu_action(
    payload: dict[str, object], service: ServiceDependency
) -> dict[str, str]:
    try:
        event = MenuEvent.from_dict(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    task = asyncio.create_task(_process_menu_action(event, service))
    _processing_tasks.add(task)
    task.add_done_callback(_processing_tasks.discard)
    return {"status": "accepted", "event_id": event.event_id}


async def _process_event(event: MessageEvent, service: GatewayService) -> None:
    started = asyncio.get_running_loop().time()
    try:
        await service.handle_message(event)
        logger.info(
            "message_processed message_id=%s chat_id=%s duration_ms=%s",
            event.message_id,
            event.chat_id,
            round((asyncio.get_running_loop().time() - started) * 1000),
        )
    except Exception:
        logger.exception("message_processing_failed message_id=%s", event.message_id)


async def _process_card_action(
    event: CardActionEvent, service: GatewayService
) -> None:
    try:
        await service.handle_card_action(event)
    except Exception:
        logger.exception("card_action_processing_failed event_id=%s", event.event_id)


async def _process_menu_action(event: MenuEvent, service: GatewayService) -> None:
    try:
        await service.handle_menu_action(event)
    except Exception:
        logger.exception("menu_action_processing_failed event_id=%s", event.event_id)
