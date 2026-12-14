from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from minicpm_network_doctor.agent import (
    NetworkDoctor,
    NetworkDoctorError,
    StepLimitError,
    ToolEvent,
    _build_partial_text,
    _internal_tools_named,
    _is_unsupported_reasoning_effort,
    _is_unsupported_tool_choice,
    _response_message,
    _section_body,
)
from minicpm_network_doctor.prompt import load_system_prompt


class BadRequestError(Exception):
    """Minimal stand-in for openai.BadRequestError, avoiding a real openai import."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def test_system_prompt_requires_corroboration_for_fake_ip() -> None:
    prompt = load_system_prompt().lower()

    assert "path/topology evidence only" in prompt
    assert "does not by itself prove" in prompt
    assert "controlled direct/bypass" in prompt
    assert "strong evidence of dns hijacking" not in prompt


def test_system_prompt_limits_what_tcp_success_to_a_fake_ip_proves() -> None:
    prompt = load_system_prompt()

    assert "only proves that the local proxy accepted" in prompt
    assert "no information about the real upstream" in prompt
    assert "mapped path is reachable" not in prompt


def test_system_prompt_offers_the_read_only_controlled_comparison_tools() -> None:
    prompt = load_system_prompt()

    assert 'resolver="doh:cloudflare"' in prompt
    assert "inspect_tls" in prompt and "address" in prompt
    assert "Controlled comparison" in prompt


def _tool_call(name: str, arguments: dict, call_id: str = "call-1") -> SimpleNamespace:
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=json.dumps(arguments)),
    )


def _response(
    *,
    content: str | None = None,
    tool_calls=None,
    reasoning_content: str | None = None,
) -> SimpleNamespace:
    message = SimpleNamespace(
        content=content,
        tool_calls=tool_calls or [],
        reasoning_content=reasoning_content,
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class FakeCompletions:
    def __init__(self, responses: list[SimpleNamespace]) -> None:
        self.responses = iter(responses)
        self.requests: list[dict] = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return next(self.responses)


def _client(responses: list[SimpleNamespace]) -> SimpleNamespace:
    completions = FakeCompletions(responses)
    return SimpleNamespace(
        chat=SimpleNamespace(completions=completions),
        fake_completions=completions,
    )


def test_agent_executes_tool_then_returns_answer(monkeypatch) -> None:
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})]),
            _response(content="Diagnosis: DNS works."),
        ]
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {
            "ok": True,
            "tool": name,
            "host": arguments["host"],
        },
    )

    result = NetworkDoctor(fake, system_prompt="test prompt").diagnose("Check example.com")

    assert result.text == "Diagnosis: DNS works."
    assert result.model_turns == 2
    assert result.tool_events[0].name == "resolve_dns"
    second_request = fake.fake_completions.requests[1]
    assert second_request["messages"][-1]["role"] == "tool"
    assert second_request["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False
    assert second_request["reasoning_effort"] == "none"


def test_duplicate_tool_call_is_not_executed_twice(monkeypatch) -> None:
    call = _tool_call("resolve_dns", {"host": "example.com"})
    fake = _client(
        [
            _response(tool_calls=[call]),
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"}, "call-2")]),
            _response(content="Done."),
        ]
    )
    executed: list[str] = []

    def execute(name, arguments, **kwargs):  # noqa: ARG001
        executed.append(name)
        return {"ok": True}

    monkeypatch.setattr("minicpm_network_doctor.agent.execute_tool", execute)
    result = NetworkDoctor(fake, max_steps=3, system_prompt="test prompt").diagnose(
        "Check example.com DNS"
    )

    assert executed == ["resolve_dns"]
    assert result.tool_events[1].result["error"] == "duplicate_tool_call"


def test_repeated_same_tool_returns_partial_diagnosis(monkeypatch) -> None:
    """When the model calls the same tool 3 turns in a row, stop and return a
    structured partial diagnosis instead of looping until max_steps."""
    # Each turn returns a resolve_dns call; different hosts so they are not
    # deduplicated, but the repeated tool name triggers the streak detector.
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "a.com"}, "c1")]),
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "b.com"}, "c2")]),
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "c.com"}, "c3")]),
        ]
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments.get("host")},
    )

    result = NetworkDoctor(fake, max_steps=6, system_prompt="test prompt").diagnose(
        "Check a.com, b.com, and c.com"
    )

    assert result.model_turns == 3
    assert len(result.tool_events) == 3
    assert "did not converge" in result.text
    assert "resolve_dns" in result.text


def test_empty_query_is_rejected() -> None:
    with pytest.raises(ValueError):
        NetworkDoctor(_client([]), system_prompt="test prompt").diagnose(" ")


def test_first_turn_forces_tool_choice_required(monkeypatch) -> None:
    """Turn 1 must request tool_choice='required'; later turns use 'auto'."""
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "x.com"})]),
            _response(content="Done."),
        ]
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True},
    )

    NetworkDoctor(fake, system_prompt="test prompt").diagnose("Check x.com")

    requests = fake.fake_completions.requests
    assert requests[0]["tool_choice"] == "required"
    assert requests[1]["tool_choice"] == "auto"


def test_required_falls_back_to_auto_when_unsupported(monkeypatch) -> None:
    """If the backend rejects tool_choice='required', retry the first turn with 'auto'."""
    requests: list[dict] = []

    class FailingThenOk:
        def __init__(self) -> None:
            self.failed = False

        def create(self, **kwargs):
            requests.append(kwargs)
            if kwargs.get("tool_choice") == "required" and not self.failed:
                self.failed = True
                raise BadRequestError("tool_choice 'required' is not supported")
            return _response(tool_calls=[_tool_call("resolve_dns", {"host": "y.com"})])

    class ThenAnswer:
        def create(self, **kwargs):
            requests.append(kwargs)
            return _response(content="Done.")

    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True},
    )

    # First turn: required fails -> fallback to auto -> tool call.
    # Second turn: auto -> answer.
    first = FailingThenOk()
    second = ThenAnswer()
    calls = 0

    def create(**kwargs):
        nonlocal calls
        calls += 1
        return first.create(**kwargs) if calls <= 2 else second.create(**kwargs)

    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    result = NetworkDoctor(fake, system_prompt="test prompt").diagnose("Check y.com")

    choices = [r["tool_choice"] for r in requests]
    assert choices[0] == "required"  # first attempt
    assert "auto" in choices  # fallback appeared
    assert result.text == "Done."


def test_is_unsupported_tool_choice_detects_400() -> None:
    assert _is_unsupported_tool_choice(BadRequestError("tool_choice invalid")) is True


def test_is_unsupported_tool_choice_ignores_other_errors() -> None:
    assert _is_unsupported_tool_choice(RuntimeError("connection reset")) is False
    assert _is_unsupported_tool_choice(BadRequestError("invalid model name")) is False


def test_reasoning_effort_falls_back_only_for_specific_backend_error(monkeypatch) -> None:
    requests = []

    class Completions:
        def create(self, **kwargs):
            requests.append(kwargs)
            if "reasoning_effort" in kwargs:
                raise BadRequestError("reasoning_effort is unsupported")
            if len(requests) == 2:
                return _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})])
            return _response(content="Done.")

    fake = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    result = NetworkDoctor(fake, system_prompt="test prompt").diagnose("example.com")

    assert result.text == "Done."
    assert "reasoning_effort" in requests[0]
    assert "reasoning_effort" not in requests[1]
    assert _is_unsupported_reasoning_effort(BadRequestError("invalid model")) is False


def test_response_message_rejects_empty_or_malformed_choices() -> None:
    with pytest.raises(NetworkDoctorError, match="no completion choices"):
        _response_message(SimpleNamespace(choices=[]))
    with pytest.raises(NetworkDoctorError, match="without a message"):
        _response_message(SimpleNamespace(choices=[SimpleNamespace()]))


def test_build_partial_text_has_four_sections() -> None:
    events = (
        ToolEvent("resolve_dns", {"host": "a.com"}, {"ok": True, "host": "a.com", "addresses": []}),
        ToolEvent("test_tcp", {"host": "a.com", "port": 443}, {"ok": False, "error": "refused"}),
    )
    text = _build_partial_text(events, reason="test reason")
    assert "Diagnosis:" in text
    assert "Evidence:" in text
    assert "Recommended action:" in text
    assert "Verification:" in text
    assert "resolve_dns" in text
    assert "test_tcp" in text
    assert "refused" in text


def test_plain_answer_without_evidence_is_rejected_then_retried(monkeypatch) -> None:
    fake = _client(
        [
            _response(content="It is probably DNS."),
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})]),
            _response(
                content=(
                    "Diagnosis: DNS works.\n\nEvidence: public IP.\n\n"
                    "Recommended action: no change.\n\nVerification: dig example.com"
                )
            ),
        ]
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    result = NetworkDoctor(fake, system_prompt="test prompt").diagnose("Check example.com")

    assert result.model_turns == 3
    assert result.warnings == ("backend_ignored_required_tool_choice",)
    assert [request["tool_choice"] for request in fake.fake_completions.requests] == [
        "required",
        "required",
        "auto",
    ]


def test_repeated_plain_answers_without_evidence_raise_step_limit() -> None:
    fake = _client([_response(content="Guess one"), _response(content="Guess two")])

    with pytest.raises(StepLimitError, match="no usable tool evidence"):
        NetworkDoctor(fake, max_steps=2, system_prompt="test prompt").diagnose("Check example.com")


def test_tool_call_budget_and_progress_callback(monkeypatch) -> None:
    calls = [
        _tool_call("resolve_dns", {"host": "example.com", "port": 440 + index}, f"c{index}")
        for index in range(5)
    ]
    fake = _client([_response(tool_calls=calls), _response(content="Done.")])
    executed = []
    observed = []

    def execute(name, arguments, **kwargs):
        executed.append(arguments["port"])
        return {"ok": True, "host": arguments["host"]}

    monkeypatch.setattr("minicpm_network_doctor.agent.execute_tool", execute)
    result = NetworkDoctor(
        fake,
        system_prompt="test prompt",
        on_tool_event=observed.append,
    ).diagnose("Check example.com")

    assert executed == [440, 441, 442, 443]
    assert len(observed) == 5
    assert result.tool_events[-1].result["error"] == "tool_call_limit_exceeded"
    assert "model_answer_missing_required_sections" in result.warnings


def test_query_requires_explicit_target_and_has_size_limit() -> None:
    doctor = NetworkDoctor(_client([]), system_prompt="test prompt")

    with pytest.raises(ValueError, match="must include"):
        doctor.diagnose("npm install times out")
    with pytest.raises(ValueError, match="8000"):
        doctor.diagnose("example.com " + "x" * 8_000)


def test_result_json_has_stable_envelope(monkeypatch) -> None:
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})]),
            _response(content="Done."),
        ]
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    payload = NetworkDoctor(fake, system_prompt="test prompt").diagnose("example.com").as_dict()

    assert payload["schema_version"] == 1
    assert payload["status"] == "complete"
    assert payload["targets"] == ["example.com"]
    assert payload["warnings"] == ["model_answer_missing_required_sections"]


def test_thinking_mode_gets_a_larger_token_budget(monkeypatch) -> None:
    """MiniCPM5-2B thinking chains ran 1.1k-25.5k characters on llama-server.

    At 2048 the model exhausts the budget on reasoning_content, is cut off by
    finish_reason=length, and never emits a tool call or an answer.
    """
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})]),
            _response(content="Diagnosis: ok.\nEvidence:\nRecommended action:\nVerification:"),
        ]
    )

    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )
    NetworkDoctor(fake, thinking=True, system_prompt="test prompt").diagnose("Check example.com")

    assert fake.fake_completions.requests[0]["max_tokens"] == 8192


def test_plain_mode_keeps_a_smaller_token_budget(monkeypatch) -> None:
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})]),
            _response(content="Diagnosis: ok.\nEvidence:\nRecommended action:\nVerification:"),
        ]
    )

    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )
    NetworkDoctor(fake, system_prompt="test prompt").diagnose("Check example.com")

    assert fake.fake_completions.requests[0]["max_tokens"] == 2048


def test_explicit_max_tokens_overrides_the_thinking_default(monkeypatch) -> None:
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})]),
            _response(content="Diagnosis: ok.\nEvidence:\nRecommended action:\nVerification:"),
        ]
    )

    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )
    NetworkDoctor(fake, thinking=True, max_tokens=4096, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    assert fake.fake_completions.requests[0]["max_tokens"] == 4096


def test_max_tokens_rejects_out_of_range_values() -> None:
    doctor = NetworkDoctor(_client([]), system_prompt="test prompt")

    with pytest.raises(ValueError, match="max_tokens"):
        doctor.__class__(doctor.client, system_prompt="test prompt", max_tokens=8)
    with pytest.raises(ValueError, match="max_tokens"):
        doctor.__class__(doctor.client, system_prompt="test prompt", max_tokens=99_999)


def test_truncated_thinking_turn_keeps_evidence_as_partial(monkeypatch) -> None:
    """A turn cut off by finish_reason=length must not discard collected evidence.

    On llama.cpp the model writes its chain of thought to reasoning_content and can
    spend the whole budget there, leaving both content and tool_calls empty. Raising
    would throw away every tool result gathered so far.
    """
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})]),
            _response(content=None, tool_calls=[], reasoning_content="counting " * 400),
        ]
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    result = NetworkDoctor(fake, max_steps=4, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    assert result.status == "partial"
    assert "model_response_truncated_by_budget" in result.warnings
    assert result.tool_events[0].name == "resolve_dns"
    assert "resolve_dns" in result.text


def test_truncated_first_turn_still_reports_missing_evidence(monkeypatch) -> None:
    """With no evidence yet, a truncated turn must not fabricate a partial diagnosis."""
    fake = _client([_response(content=None, tool_calls=[], reasoning_content="thinking")])
    monkeypatch.setattr("minicpm_network_doctor.agent.execute_tool", lambda *a, **k: {"ok": True})

    with pytest.raises(StepLimitError, match="no usable tool evidence"):
        NetworkDoctor(fake, max_steps=3, system_prompt="test prompt").diagnose("Check example.com")


def test_empty_response_without_reasoning_is_still_an_error(monkeypatch) -> None:
    fake = _client([_response(content=None, tool_calls=[])])

    with pytest.raises(NetworkDoctorError, match="neither text nor tool calls"):
        NetworkDoctor(fake, max_steps=2, system_prompt="test prompt").diagnose("Check example.com")


def test_synthesis_nudge_sent_after_evidence_turns(monkeypatch) -> None:
    """After 3 turns with evidence, a nudge message is injected to force synthesis."""
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"}, "c1")]),
            _response(tool_calls=[_tool_call("test_tcp", {"host": "example.com"}, "c2")]),
            _response(tool_calls=[_tool_call("test_http", {"url": "https://example.com"}, "c3")]),
            _response(content="Diagnosis: done."),
        ]
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True},
    )

    result = NetworkDoctor(fake, max_steps=6, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    assert result.model_turns == 4
    # The 4th request should contain the synthesis nudge as the last user message
    fourth_request = fake.fake_completions.requests[3]
    last_msg = fourth_request["messages"][-1]
    assert last_msg["role"] == "user"
    assert "Do not call any more tools" in last_msg["content"]


def test_synthesis_nudge_not_sent_before_threshold(monkeypatch) -> None:
    """With only 2 evidence turns, the nudge should not appear."""
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"}, "c1")]),
            _response(tool_calls=[_tool_call("test_tcp", {"host": "example.com"}, "c2")]),
            _response(content="Diagnosis: done."),
        ]
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True},
    )

    result = NetworkDoctor(fake, max_steps=6, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    assert result.model_turns == 3
    # No nudge in any request
    for req in fake.fake_completions.requests:
        for msg in req["messages"]:
            assert "Do not call any more tools" not in (msg.get("content") or "")


class _TimeoutError(Exception):
    """Stand-in for an API timeout exception."""


def test_timeout_with_evidence_returns_partial(monkeypatch) -> None:
    """A timeout after evidence is collected returns a partial diagnosis, not an error."""
    fake = _client(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"}, "c1")]),
        ]
    )
    call_count = 0

    def sometimes_timeout_create(**kwargs):
        nonlocal call_count
        call_count += 1
        fake.fake_completions.requests.append(kwargs)
        if call_count > 1:
            raise _TimeoutError("Request timed out.")
        return next(fake.fake_completions.responses)

    fake.chat.completions.create = sometimes_timeout_create
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True},
    )

    result = NetworkDoctor(fake, max_steps=6, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    assert result.status == "partial"
    assert "model_request_timed_out" in result.warnings
    assert "timed out" in result.text
    assert len(result.tool_events) == 1


def test_timeout_without_evidence_still_raises(monkeypatch) -> None:
    """A timeout on the very first turn (no evidence) is still a fatal error."""
    fake = _client([])

    def timeout_create(**kwargs):
        raise _TimeoutError("Request timed out.")

    fake.chat.completions.create = timeout_create

    with pytest.raises(NetworkDoctorError, match="request failed"):
        NetworkDoctor(fake, max_steps=2, system_prompt="test prompt").diagnose("Check example.com")


GOOD_ANSWER = (
    "Diagnosis: DNS works.\n\n"
    "Evidence: resolve_dns returned 104.16.1.1 and test_http returned 200.\n\n"
    "Recommended action: none.\n\n"
    "Verification: curl -I https://example.com --max-time 10"
)


def _answer_with_verification(verification: str) -> str:
    return (
        "Diagnosis: DNS works.\n\n"
        "Evidence: resolve_dns returned 104.16.1.1.\n\n"
        "Recommended action: none.\n\n"
        f"Verification: {verification}"
    )


def _first_turn(fake) -> SimpleNamespace:
    return fake


def _tool_then(*answers: str):
    return [
        _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})]),
        *[_response(content=answer) for answer in answers],
    ]


def test_section_body_stops_at_the_next_required_section() -> None:
    text = "Diagnosis: a\nEvidence: b\nRecommended action: c\nVerification: curl -I x"

    assert _section_body(text, "Verification:").strip() == "curl -I x"
    assert _section_body(text, "Evidence:").strip() == "b"
    assert _section_body("Diagnosis: no verification here", "Verification:") == ""


def test_internal_tool_detection_uses_whole_words() -> None:
    assert _internal_tools_named("run test_http https://x now") == ["test_http"]
    assert _internal_tools_named("run TEST_HTTP please") == ["test_http"]
    assert _internal_tools_named("inspect_proxy_environment and inspect_tls") == [
        "inspect_proxy_environment",
        "inspect_tls",
    ]
    # Near-misses must not fire: a longer identifier, a hyphenated label, or our own CLI name.
    assert _internal_tools_named("test_httpd and test-http and minicpm-network-doctor") == []
    assert _internal_tools_named("curl -I https://example.com") == []


def test_verification_naming_an_internal_tool_is_repaired_once(monkeypatch) -> None:
    fake = _client(
        _tool_then(
            _answer_with_verification("run test_http https://example.com"),
            _answer_with_verification("curl -I https://example.com --max-time 10"),
        )
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    result = NetworkDoctor(fake, max_steps=6, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    assert result.status == "complete"
    assert result.model_turns == 3
    assert result.warnings == ()
    assert "curl -I https://example.com" in result.text
    repair_request = fake.fake_completions.requests[2]
    repair_prompt = repair_request["messages"][-1]["content"]
    assert repair_request["messages"][-1]["role"] == "user"
    assert "test_http" in repair_prompt
    assert "shell command the user can run" in repair_prompt


def test_verification_repair_is_attempted_only_once(monkeypatch) -> None:
    stubborn = _answer_with_verification("run test_http https://example.com")
    fake = _client(_tool_then(stubborn, stubborn, GOOD_ANSWER))
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    result = NetworkDoctor(fake, max_steps=6, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    # tool turn + first answer + one repair; the third scripted answer is never requested.
    assert len(fake.fake_completions.requests) == 3
    assert result.model_turns == 3
    assert result.warnings == ("verification_names_internal_tool",)
    assert result.status == "complete"


def test_verification_repair_needs_a_turn_left_in_the_budget(monkeypatch) -> None:
    fake = _client(
        _tool_then(
            _answer_with_verification("run test_http https://example.com"),
            _answer_with_verification("curl -I https://example.com"),
        )
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    result = NetworkDoctor(fake, max_steps=2, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    assert result.model_turns == 2
    assert len(fake.fake_completions.requests) == 2
    assert result.warnings == ("verification_names_internal_tool",)


def test_tool_names_in_the_evidence_section_do_not_trigger_a_repair(monkeypatch) -> None:
    fake = _client(_tool_then(GOOD_ANSWER))
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    result = NetworkDoctor(fake, system_prompt="test prompt").diagnose("Check example.com")

    assert len(fake.fake_completions.requests) == 2
    assert result.warnings == ()
    assert "resolve_dns" in result.text


def test_recommended_action_naming_an_internal_tool_is_repaired(monkeypatch) -> None:
    bad = (
        "Diagnosis: DNS works.\n\n"
        "Evidence: resolve_dns returned 104.16.1.1.\n\n"
        "Recommended action: run inspect_proxy_environment to look for a proxy.\n\n"
        "Verification: curl -I https://example.com"
    )
    good = (
        "Diagnosis: DNS works.\n\n"
        "Evidence: resolve_dns returned 104.16.1.1.\n\n"
        "Recommended action: unset HTTPS_PROXY in this shell, then re-run npm.\n\n"
        "Verification: curl -I https://example.com"
    )
    fake = _client(_tool_then(bad, good))
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    result = NetworkDoctor(fake, max_steps=6, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    assert result.warnings == ()
    assert "HTTPS_PROXY" in result.text
    repair_prompt = fake.fake_completions.requests[2]["messages"][-1]["content"]
    assert "Recommended action" in repair_prompt
    assert "inspect_proxy_environment" in repair_prompt


def test_both_actionable_sections_are_reported_when_the_repair_fails(monkeypatch) -> None:
    stubborn = (
        "Diagnosis: DNS works.\n\n"
        "Evidence: test_http returned 200.\n\n"
        "Recommended action: run inspect_proxy_environment.\n\n"
        "Verification: run test_tcp example.com 443"
    )
    fake = _client(_tool_then(stubborn, stubborn))
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    result = NetworkDoctor(fake, max_steps=6, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    assert set(result.warnings) == {
        "verification_names_internal_tool",
        "recommended_action_names_internal_tool",
    }
    assert result.status == "complete"
    # One repair only, so the third scripted answer is never requested.
    assert len(fake.fake_completions.requests) == 3


def test_the_same_offence_is_repaired_only_once_across_sections(monkeypatch) -> None:
    """Verification and Recommended action share one repair budget."""

    verification_only = (
        "Diagnosis: DNS works.\n\n"
        "Evidence: resolve_dns returned 104.16.1.1.\n\n"
        "Recommended action: none.\n\n"
        "Verification: run test_http https://example.com"
    )
    action_only = (
        "Diagnosis: DNS works.\n\n"
        "Evidence: resolve_dns returned 104.16.1.1.\n\n"
        "Recommended action: run inspect_tls example.com.\n\n"
        "Verification: curl -I https://example.com"
    )
    fake = _client(_tool_then(verification_only, action_only, GOOD_ANSWER))
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    result = NetworkDoctor(fake, max_steps=6, system_prompt="test prompt").diagnose(
        "Check example.com"
    )

    assert len(fake.fake_completions.requests) == 3
    assert result.warnings == ("recommended_action_names_internal_tool",)


def _failing_client(turns_before_failure: int, error: Exception):
    """A client that answers with tool calls, then raises on the failing turn."""
    responses = [
        _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"}, f"c{i}")])
        for i in range(turns_before_failure)
    ]
    completions = FakeCompletions(responses)

    def create(**kwargs):
        completions.requests.append(kwargs)
        try:
            return next(completions.responses)
        except StopIteration:
            raise error from None

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
    )
    return client, completions


def test_request_failure_reports_the_turns_spent(monkeypatch) -> None:
    client, completions = _failing_client(2, RuntimeError("connection reset"))
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    with pytest.raises(NetworkDoctorError) as caught:
        NetworkDoctor(client, max_steps=6, system_prompt="test prompt").diagnose(
            "Check example.com"
        )

    assert caught.value.model_turns == 3
    assert len(completions.requests) == 3


def test_empty_completion_failure_reports_the_turn(monkeypatch) -> None:
    client, completions = _failing_client(1, RuntimeError("unused"))
    # Second turn returns an empty message instead of raising.
    completions.responses = iter(
        [
            _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})]),
            _response(content=None, tool_calls=[]),
        ]
    )
    monkeypatch.setattr(
        "minicpm_network_doctor.agent.execute_tool",
        lambda name, arguments, **kwargs: {"ok": True, "host": arguments["host"]},
    )

    with pytest.raises(NetworkDoctorError, match="neither text nor tool calls") as caught:
        NetworkDoctor(client, max_steps=6, system_prompt="test prompt").diagnose(
            "Check example.com"
        )

    assert caught.value.model_turns == 2


def test_step_limit_reports_the_turn_budget(monkeypatch) -> None:
    """No usable evidence at all: the hard failure still says how many turns it spent."""

    def create(**kwargs):  # noqa: ARG001
        return _response(tool_calls=[_tool_call("resolve_dns", {"host": "example.com"})])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    def unusable(name, arguments, **kwargs):  # noqa: ARG001
        raise ValueError("bad arguments")

    monkeypatch.setattr("minicpm_network_doctor.agent.execute_tool", unusable)

    with pytest.raises(StepLimitError) as caught:
        NetworkDoctor(client, max_steps=2, system_prompt="test prompt").diagnose(
            "Check example.com"
        )

    assert caught.value.model_turns == 2
