from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.container import get_codex_agent
from app.main import app


class ReadyCodex:
    is_ready = True


def test_health_and_readiness(tmp_path: Path) -> None:
    heartbeat = tmp_path / "heartbeat"
    ready = tmp_path / "ready"
    database = tmp_path / "gateway.db"
    heartbeat.touch()
    ready.touch()
    database.touch()
    app.dependency_overrides[get_settings] = lambda: Settings(
        allowed_senders=frozenset({"ou_1"}),
        admin_token="secret",
        database_path=database,
        worker_heartbeat_file=heartbeat,
        worker_ready_file=ready,
    )
    app.dependency_overrides[get_codex_agent] = ReadyCodex
    try:
        client = TestClient(app)
        assert client.get("/health").status_code == 200
        assert client.get("/readyz").status_code == 200
    finally:
        app.dependency_overrides.clear()
