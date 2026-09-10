import asyncio
import logging

from app.config import get_settings
from app.services.auto_updater import AutoUpdater


def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if not settings.auto_update_enabled:
        logging.getLogger(__name__).info("auto updater is disabled")
        return
    asyncio.run(AutoUpdater(settings).run_forever())


if __name__ == "__main__":
    main()
