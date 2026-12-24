import json

import pytest

from app.models import CardActionEvent, MenuEvent


def test_parses_card_action_event() -> None:
    payload = {
        "event_id": "evt_1",
        "operator_id": "ou_1",
        "message_id": "om_card_card",
        "chat_id": "oc_1",
        "action_tag": "button",
        "action_value": json.dumps(
            {"action": "stop_codex", "request": "om_request"}
        ),
    }

    event = CardActionEvent.from_dict(payload)

    assert event.event_id == "evt_1"
    assert event.action_tag == "button"


def test_card_action_event_allows_missing_chat_id() -> None:
    payload = {
        "event_id": "evt_no_chat",
        "operator_id": "ou_1",
        "message_id": "om_card",
        "action_tag": "button",
        "action_value": json.dumps({"action": "stop_codex", "request_message_id": "om_1"}),
    }

    event = CardActionEvent.from_dict(payload)

    assert event.chat_id == ""


def test_rejects_incomplete_card_action_event() -> None:
    with pytest.raises(ValueError, match="action_value"):
        CardActionEvent.from_dict(
            {
                "event_id": "evt_1",
                "operator_id": "ou_1",
                "message_id": "om_card",
                "chat_id": "oc_1",
                "action_tag": "button",
            }
        )


def test_parses_menu_event() -> None:
    event = MenuEvent.from_dict(
        {"event_id": "evt_menu", "event_key": "pause_session", "operator_id": "ou_1"}
    )

    assert event.event_key == "pause_session"
    assert event.operator_id == "ou_1"
