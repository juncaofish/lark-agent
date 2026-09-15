import json
from asyncio import StreamReader

from pydantic import SecretStr

from app.config import Settings
from app.models import CardActionEvent, MenuEvent, MessageEvent
from app.services.feishu_worker import EVENT_ROUTES, FeishuWorker


def test_worker_consumes_message_and_card_action_events() -> None:
    routes = {(event_key, url_attr): parser for event_key, url_attr, parser in EVENT_ROUTES}

    assert routes[("im.message.receive_v1", "internal_events_url")].__func__ is (
        MessageEvent.from_dict.__func__
    )
    assert routes[("card.action.trigger", "internal_card_actions_url")].__func__ is (
        CardActionEvent.from_dict.__func__
    )
    assert routes[("application.bot.menu_v6", "internal_menu_actions_url")].__func__ is (
        MenuEvent.from_dict.__func__
    )


def test_worker_removes_proxy_environment_when_proxy_is_disabled(
    monkeypatch,
) -> None:
    monkeypatch.setenv("LARK_CLI_NO_PROXY", "1")
    proxy_names = (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    )
    for name in proxy_names:
        monkeypatch.setenv(name, "http://127.0.0.1:7897")

    env = FeishuWorker._consumer_env()

    assert not set(proxy_names).intersection(env)


def test_worker_preserves_proxy_environment_when_proxy_is_enabled(
    monkeypatch,
) -> None:
    monkeypatch.setenv("LARK_CLI_NO_PROXY", "0")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7897")

    env = FeishuWorker._consumer_env()

    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7897"


def test_worker_is_ready_without_optional_menu_subscription(tmp_path) -> None:
    settings = Settings(
        allowed_senders=frozenset({"ou_1"}),
        admin_token=SecretStr("secret"),
        database_path=tmp_path / "gateway.db",
        worker_heartbeat_file=tmp_path / "heartbeat",
        worker_ready_file=tmp_path / "ready.json",
    )
    worker = FeishuWorker(settings)
    worker._ready_events.update({"im.message.receive_v1", "card.action.trigger"})
    worker._source_connected = True

    worker._update_ready_file()

    payload = json.loads(settings.worker_ready_file.read_text())
    assert payload["source_connected"] is True
    assert payload["event_keys"] == ["card.action.trigger", "im.message.receive_v1"]
    assert payload["optional_event_keys"] == ["application.bot.menu_v6"]


def test_worker_is_not_ready_before_event_source_connects(tmp_path) -> None:
    settings = Settings(
        allowed_senders=frozenset({"ou_1"}),
        admin_token=SecretStr("secret"),
        database_path=tmp_path / "gateway.db",
        worker_heartbeat_file=tmp_path / "heartbeat",
        worker_ready_file=tmp_path / "ready.json",
    )
    worker = FeishuWorker(settings)
    worker._ready_events.update({"im.message.receive_v1", "card.action.trigger"})

    worker._update_ready_file()

    assert not settings.worker_ready_file.exists()


def test_optional_menu_exit_does_not_clear_worker_readiness(tmp_path) -> None:
    settings = Settings(
        allowed_senders=frozenset({"ou_1"}),
        admin_token=SecretStr("secret"),
        database_path=tmp_path / "gateway.db",
        worker_heartbeat_file=tmp_path / "heartbeat",
        worker_ready_file=tmp_path / "ready.json",
    )
    worker = FeishuWorker(settings)
    worker._ready_events.update(
        {
            "im.message.receive_v1",
            "card.action.trigger",
            "application.bot.menu_v6",
        }
    )
    worker._source_connected = True
    worker._update_ready_file()

    worker._ready_events.discard("application.bot.menu_v6")
    worker._update_ready_file()

    assert settings.worker_ready_file.exists()


def test_required_event_exit_clears_worker_readiness(tmp_path) -> None:
    settings = Settings(
        allowed_senders=frozenset({"ou_1"}),
        admin_token=SecretStr("secret"),
        database_path=tmp_path / "gateway.db",
        worker_heartbeat_file=tmp_path / "heartbeat",
        worker_ready_file=tmp_path / "ready.json",
    )
    worker = FeishuWorker(settings)
    worker._ready_events.update({"im.message.receive_v1", "card.action.trigger"})
    worker._source_connected = True
    worker._update_ready_file()

    worker._ready_events.discard("im.message.receive_v1")
    worker._update_ready_file()

    assert not settings.worker_ready_file.exists()


async def test_source_reconnect_clears_worker_readiness(tmp_path) -> None:
    settings = Settings(
        allowed_senders=frozenset({"ou_1"}),
        admin_token=SecretStr("secret"),
        database_path=tmp_path / "gateway.db",
        worker_heartbeat_file=tmp_path / "heartbeat",
        worker_ready_file=tmp_path / "ready.json",
    )
    worker = FeishuWorker(settings)
    worker._ready_events.update({"im.message.receive_v1", "card.action.trigger"})
    stream = StreamReader()
    stream.feed_data(b"[source] feishu-websocket: connected\n")
    stream.feed_data(b"[source] feishu-websocket: reconnecting (attempt 1)\n")
    stream.feed_eof()

    await worker._watch_stderr(stream, "im.message.receive_v1")

    assert worker._source_connected is False
    assert not settings.worker_ready_file.exists()
