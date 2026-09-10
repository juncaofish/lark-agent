.PHONY: setup sync lint test check dev start stop restart status logs

setup:
	./scripts/setup.sh

sync:
	UV_DEFAULT_INDEX="$${UV_DEFAULT_INDEX:-https://mirrors.aliyun.com/pypi/simple}" uv sync --all-groups

lint:
	uv run --no-sync ruff check .

test:
	uv run --no-sync pytest -q

check: lint test

dev:
	./scripts/dev.sh

start:
	./scripts/start.sh

stop:
	./scripts/stop.sh

restart:
	./scripts/stop.sh
	./scripts/start.sh

status:
	./scripts/status.sh

logs:
	tail -n 100 -f logs/api.log logs/worker.log logs/memory.log logs/updater.log
