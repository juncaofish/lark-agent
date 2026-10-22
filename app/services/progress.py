"""Structured, bounded tool activity shared by the event reader and card renderer."""

import json
from dataclasses import dataclass, field, replace


def assistant_text(text: str) -> str:
    """Unwrap gateway response envelopes, leaving ordinary text/JSON untouched."""
    for _ in range(3):
        candidate = text.strip()
        if candidate.startswith("```json\n") and candidate.endswith("```"):
            candidate = candidate[8:-3].strip()
        try:
            payload = json.loads(candidate)
        except (ValueError, TypeError):
            break
        if not (
            isinstance(payload, dict)
            and isinstance(payload.get("status"), str)
            and payload.get("status") in {"completed", "confirmation_required", "refused", "failed"}
            and isinstance(payload.get("message"), str)
            and set(payload) <= {"status", "message", "confirmation_argv"}
        ):
            break
        text = payload["message"]
    return text


@dataclass(frozen=True)
class ToolActivity:
    item_id: str
    name: str
    status: str = "running"
    arguments: str = ""
    output: str = ""
    cwd: str = ""
    exit_code: int | None = None
    duration_ms: int | None = None


ProgressEvent = str | ToolActivity


@dataclass
class ProgressState:
    calls: dict[str, ToolActivity] = field(default_factory=dict)
    messages: list[str] = field(default_factory=list)
    total_calls: int = 0

    def update(self, event: ProgressEvent) -> None:
        if isinstance(event, str):
            if not self.messages or self.messages[-1] != event:
                self.messages.append(event)
                self.messages[:] = self.messages[-6:]
            return
        previous = self.calls.get(event.item_id)
        if previous is None:
            self.total_calls += 1
        else:
            event = replace(
                event,
                arguments=event.arguments or previous.arguments,
                cwd=event.cwd or previous.cwd,
                output=event.output or previous.output,
            )
        self.calls[event.item_id] = event
        # Keep active calls, and a bounded window of completed calls.
        completed = [key for key, call in self.calls.items() if call.status != "running"]
        for key in completed[:-12]:
            del self.calls[key]

    def finish(self, interrupted: bool = False) -> None:
        for key, call in self.calls.items():
            if call.status == "running":
                self.calls[key] = replace(call, status="interrupted" if interrupted else "unknown")
