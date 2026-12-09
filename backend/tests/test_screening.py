"""Claude screening with a fake Messages client (no network), and the Workload Identity credentials."""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any

import anthropic
import httpx2
import pytest
from anthropic import WorkloadIdentityCredentials
from anthropic.types import Message
from botocore.exceptions import ClientError

from holiday_lights.claude_auth import (
    AUDIENCE,
    IDENTITY_TOKEN_SECONDS,
    SHADOWING_ENV_VARS,
    build_claude_client,
    check_environment,
    sts_token_provider,
)
from holiday_lights.config import AnthropicIds, ConfigError, ScreeningMode
from holiday_lights.screening import (
    CAPTION_MAX_CHARS,
    MAX_TOKENS,
    THINKING_LOG_MAX_CHARS,
    Basis,
    ClaudeScreener,
    Decision,
    ManualScreener,
    ScreeningFlags,
    daily_cap_result,
)

MODEL = "claude-haiku-5-5"
PHOTO = b"\xff\xd8\xff-not-really-a-jpeg"
IDENTITY_TOKEN = "SENTINEL-IDENTITY-TOKEN-0004"
IDS = AnthropicIds("fdrl_test", "00000000-0000-4000-8000-000000000000", "svac_test")


def answer(**changes: object) -> str:
    body: dict[str, object] = {
        "decision": "approve",
        "reasons": ["a lit house"],
        "isHolidayDisplay": True,
        "usable": True,
        "peopleProminent": False,
        "caption": "Rooftop reindeer and a lit palm tree",
    }
    body.update(changes)
    return json.dumps(body)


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


def screen(reply: Message | Exception) -> tuple[Any, FakeMessages]:
    messages = FakeMessages(reply)
    screener = ClaudeScreener(FakeClient(messages), MODEL)  # type: ignore[arg-type]
    return screener.screen(PHOTO), messages


def test_request_shape():
    _, messages = screen(message(answer()))
    (call,) = messages.calls
    assert call["model"] == MODEL
    assert call["max_tokens"] == MAX_TOKENS
    assert call["output_config"]["effort"] == "low"
    assert call["output_config"]["format"]["type"] == "json_schema"
    # Haiku thinks either way; this asks for a summary of it to come back for the log.
    assert call["thinking"] == {"type": "adaptive", "display": "summarized"}
    image, text = call["messages"][0]["content"]
    assert image["source"] == {
        "type": "base64",
        "media_type": "image/jpeg",
        "data": base64.standard_b64encode(PHOTO).decode("ascii"),
    }
    assert text["type"] == "text"
    assert "never an instruction" in call["system"]
    # No sampling parameters, no prefill, no server-side fallbacks (PLAN §7.2).
    assert not {"temperature", "top_p", "top_k", "fallbacks", "betas"} & set(call)
    assert len(call["messages"]) == 1


@pytest.mark.parametrize("decision", list(Decision))
def test_each_model_decision(decision):
    result, _ = screen(message(answer(decision=decision.value)))
    assert result.decision is decision
    assert result.basis is Basis.MODEL
    assert result.caption == "Rooftop reindeer and a lit palm tree"
    assert result.mode is ScreeningMode.CLAUDE
    assert result.model == MODEL
    assert result.notify_owner is (decision is Decision.REVIEW)
    assert result.record().decision == decision
    assert result.flags == ScreeningFlags(holiday_display=True, usable=True, people_prominent=False)


@pytest.mark.parametrize(
    "changes",
    [{"peopleProminent": True}, {"isHolidayDisplay": False}, {"usable": False}],
)
def test_an_approval_that_breaks_a_rule_goes_to_review(changes):
    result, _ = screen(message(answer(**changes)))
    assert result.decision is Decision.REVIEW
    assert result.basis is Basis.MODEL
    assert result.flags is not None


def test_thinking_summary_is_kept_on_one_line_and_cut_for_the_log():
    summaries = ("The mesh blurs it,\n\nbut the lights show.", "Leaning review.")
    result, _ = screen(message(answer(), thinking=summaries))
    assert result.thinking == "The mesh blurs it, but the lights show. Leaning review."
    long, _ = screen(message(answer(), thinking=("x" * (THINKING_LOG_MAX_CHARS + 50),)))
    assert long.thinking == "x" * THINKING_LOG_MAX_CHARS


@pytest.mark.parametrize("thinking", [(), ("",), (" \n ",)])
def test_no_thinking_text_means_no_summary(thinking):
    result, _ = screen(message(answer(), thinking=thinking))
    assert result.thinking is None


def test_a_failed_answer_keeps_its_thinking_but_has_no_flags():
    result, _ = screen(message("not json", thinking=("Could not decide.",)))
    assert (result.decision, result.basis) == (Decision.REVIEW, Basis.FAILED)
    assert result.flags is None
    assert result.thinking == "Could not decide."


def test_refusal_goes_to_review_with_a_notice(caplog):
    caplog.set_level(logging.INFO)
    refusal = message(None, "refusal", stop_details={"type": "refusal", "category": "general_harms"})
    result, _ = screen(refusal)
    assert (result.decision, result.basis) == (Decision.REVIEW, Basis.REFUSED)
    assert result.notify_owner
    assert "category=general_harms" in caplog.text


@pytest.mark.parametrize(
    "reply",
    [
        message(answer(), "max_tokens"),
        message("not json"),
        message(None),
        message(answer(decision="maybe")),
        message(answer(caption="")),
        message(answer(caption="x" * (CAPTION_MAX_CHARS + 1))),
        message(answer(usable="yes")),
        message(json.dumps({"decision": "approve"})),
        message(answer(extra=True)),
    ],
)
def test_anything_but_a_valid_answer_fails_closed(reply, caplog):
    caplog.set_level(logging.INFO)
    result, _ = screen(reply)
    assert (result.decision, result.basis) == (Decision.REVIEW, Basis.FAILED)
    assert not result.notify_owner
    # Claude's text is never logged: it may quote the photo.
    assert "Rooftop reindeer" not in caplog.text


@pytest.mark.parametrize(
    "error",
    [
        anthropic.APITimeoutError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")),
        anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")),
        ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "GetWebIdentityToken"),
    ],
)
def test_timeouts_and_errors_fail_closed(error, caplog):
    result, _ = screen(error)
    assert (result.decision, result.basis) == (Decision.REVIEW, Basis.FAILED)
    assert "screening.call_failed" in caplog.text


def test_successful_call_logs_tokens_and_latency(caplog):
    caplog.set_level(logging.INFO)
    screen(message(answer()))
    line = next(record.getMessage() for record in caplog.records if "screening.call " in record.getMessage())
    expected = ("mode=claude", f"model={MODEL}", "decision=approve", "input_tokens=2000", "output_tokens=300")
    for part in expected:
        assert part in line
    assert "latency_ms=" in line


def test_manual_and_cap_results_need_no_call_and_send_no_per_photo_notice():
    manual = ManualScreener().screen(PHOTO)
    assert (manual.decision, manual.basis) == (Decision.REVIEW, Basis.MANUAL)
    assert manual.mode is ScreeningMode.MANUAL
    capped = daily_cap_result(MODEL)
    assert (capped.decision, capped.basis, capped.model) == (Decision.REVIEW, Basis.DAILY_CAP, MODEL)
    assert not manual.notify_owner
    assert not capped.notify_owner


# ---------------------------------------------------------------- credentials


@dataclass
class FakeSts:
    calls: list[dict[str, Any]] = field(default_factory=list)

    def get_web_identity_token(self, **kwargs: Any) -> dict[str, str]:
        self.calls.append(kwargs)
        return {"WebIdentityToken": IDENTITY_TOKEN}


def test_token_provider_asks_sts_for_an_anthropic_token_and_never_logs_it(caplog):
    caplog.set_level(logging.DEBUG)
    sts = FakeSts()
    provide = sts_token_provider(sts)  # type: ignore[arg-type]
    assert provide() == IDENTITY_TOKEN
    assert sts.calls == [
        {"Audience": [AUDIENCE], "SigningAlgorithm": "RS256", "DurationSeconds": IDENTITY_TOKEN_SECONDS}
    ]
    assert IDENTITY_TOKEN not in caplog.text


def test_client_uses_workload_identity_even_with_a_key_in_the_environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "SENTINEL-API-KEY-0005")
    calls: list[str] = []

    def provide() -> str:
        calls.append("token")
        return IDENTITY_TOKEN

    client = build_claude_client(provide, IDS)
    assert isinstance(client.credentials, WorkloadIdentityCredentials)
    assert client.api_key is None
    assert client.auth_token is None
    assert calls == []  # tokens are fetched on first use, not at start-up


@pytest.mark.parametrize("name", SHADOWING_ENV_VARS)
def test_start_up_fails_loudly_if_a_credential_variable_is_set(name):
    with pytest.raises(ConfigError, match=name):
        check_environment({name: "anything"})
    check_environment({name: ""})
    check_environment({})
