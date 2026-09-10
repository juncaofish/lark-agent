from app.models import CardActionEvent, MenuEvent, MessageEvent
from app.services.feishu_worker import EVENT_ROUTES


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
