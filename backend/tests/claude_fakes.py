"""A fake Messages API client and reply builder, shared by the photo and note screening tests (no network)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import anthropic
import httpx2
from anthropic.types import Message

MODEL = "claude-haiku-5-5"
MESSAGES_URL = "https://api.anthropic.com/v1/messages"
# Errors a call can end in: the SDK's own, and STS refusing the identity token.
TIMEOUT_ERROR = anthropic.APITimeoutError(request=httpx2.Request("POST", MESSAGES_URL))
CONNECTION_ERROR = anthropic.APIConnectionError(request=httpx2.Request("POST", MESSAGES_URL))


def message(
    text: str | None, stop_reason: str = "end_turn", thinking: tuple[str, ...] = (), **extra: object
) -> Message:
    content = [{"type": "thinking", "thinking": summary, "signature": "sig"} for summary in thinking]
    content += [{"type": "text", "text": text}] if text is not None else []
    built = Message.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": MODEL,
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 2000, "output_tokens": 300},
            **extra,
        }
    )
    built._request_id = "req_test"
    return built


@dataclass
class FakeMessages:
    reply: Message | Exception
    calls: list[dict[str, Any]] = field(default_factory=list)

    def create(self, **kwargs: Any) -> Message:
        self.calls.append(kwargs)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@dataclass
class FakeClient:
    messages: FakeMessages
