import asyncio
import logging

from app.config import get_settings
from app.container import get_codex_agent, get_repository
from app.services.memory import MemoryService


async def run() -> None:
    settings = get_settings()
    repository = get_repository()
    codex = get_codex_agent()
    await codex.start()
    service = MemoryService(settings, repository, codex)
    try:
        while True:
            await service.generate_previous_day()
            await asyncio.sleep(settings.memory_worker_interval_seconds)
    finally:
        await codex.stop()


def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(run())


if __name__ == "__main__":
    main()
