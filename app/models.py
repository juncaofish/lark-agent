import json
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class MessageEvent:
    message_id: str
    sender_id: str
    chat_id: str
    chat_type: str
    message_type: str
    content: str
    sender_type: str = "user"
    mentions: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "MessageEvent":
        if payload.get("message_type") in ("image", "file", "post") and isinstance(
            payload.get("content"), dict
        ):
            payload = {**payload, "content": json.dumps(payload["content"], ensure_ascii=False)}
        required = ("message_id", "sender_id", "chat_id", "chat_type", "message_type", "content")
        missing = [key for key in required if not isinstance(payload.get(key), str)]
        if missing:
            raise ValueError(f"invalid event fields: {', '.join(missing)}")
        mentions = payload.get("mentions") or []
        return cls(
            message_id=payload["message_id"],
            sender_id=payload["sender_id"],
            chat_id=payload["chat_id"],
            chat_type=payload["chat_type"],
            message_type=payload["message_type"],
            content=payload["content"],
            sender_type=str(payload.get("sender_type", "user")),
            mentions=tuple(item for item in mentions if isinstance(item, dict)),
        )


@dataclass(frozen=True)
class CardActionEvent:
    event_id: str
    operator_id: str
    message_id: str
    chat_id: str
    action_tag: str
    action_value: str

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "CardActionEvent":
        normalized = dict(payload)
        if normalized.get("chat_id") is None:
            normalized["chat_id"] = ""
        required = (
            "event_id",
            "operator_id",
            "message_id",
            "chat_id",
            "action_tag",
            "action_value",
        )
        missing = [key for key in required if not isinstance(normalized.get(key), str)]
        if missing:
            raise ValueError(f"invalid card action fields: {', '.join(missing)}")
        return cls(**{key: normalized[key] for key in required})


@dataclass(frozen=True)
class MenuEvent:
    event_id: str
    event_key: str
    operator_id: str

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "MenuEvent":
        required = ("event_id", "event_key", "operator_id")
        missing = [key for key in required if not isinstance(payload.get(key), str)]
        if missing:
            raise ValueError(f"invalid menu event fields: {', '.join(missing)}")
        return cls(**{key: payload[key] for key in required})


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False


@dataclass(frozen=True)
class AgentResult:
    status: str
    message: str
    confirmation_argv: tuple[str, ...] = ()
    exit_code: int = 0
    duration_ms: int = 0
    thread_id: str = ""
