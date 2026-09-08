.PHONY: sync lint test check dev start stop status logs

sync:
	uv sync --all-groups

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

status:
	./scripts/status.sh

logs:
	tail -n 100 -f logs/api.log logs/worker.log
