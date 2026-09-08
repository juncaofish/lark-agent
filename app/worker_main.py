import asyncio
import logging

from app.config import get_settings
from app.services.feishu_worker import FeishuWorker


def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    worker = FeishuWorker(settings)
    try:
        asyncio.run(worker.run_forever())
    except KeyboardInterrupt:
        worker.stop()


if __name__ == "__main__":
    main()
