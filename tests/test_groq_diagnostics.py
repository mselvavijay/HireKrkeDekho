import asyncio
import json
import logging
from types import SimpleNamespace

import groq
import httpx
import pytest
from pydantic import ValidationError

from services import groq_resume_extractor as gre


SYNTHETIC_RESUME = (
    "EDUCATION\n"
    "B.Tech in Computer Science, Example Institute, 2027\n\n"
    "SKILLS\n"
    "Python, FastAPI, SQL\n\n"
    "PROJECTS\n"
    "Task Tracker\n"
    "Built a REST API service with Python and FastAPI.\n"
)

_DUMMY_REQUEST = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")


def _make_fake_async_groq(outcome, calls: list[dict]):
    class _FakeCompletions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    class _FakeAsyncGroq:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=_FakeCompletions())

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    return _FakeAsyncGroq


def _fake_completion_response(content: str, finish_reason: str = "stop"):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason=finish_reason,
                message=SimpleNamespace(content=content),
            )
        ]
    )


def _validation_error() -> ValidationError:
    try:
        gre.ResumeExtractionOutput.model_validate({})
    except ValidationError as exc:
        return exc
    raise AssertionError("Expected ValidationError")


def test_groq_failure_category_mapping():
    status_429 = groq.APIStatusError(
        "Rate limit exceeded",
        response=httpx.Response(429, request=_DUMMY_REQUEST),
        body=None,
    )
    timeout_err = groq.APITimeoutError(request=_DUMMY_REQUEST)
    json_err = json.JSONDecodeError("Expecting value", "{bad", 1)
    val_err = _validation_error()

    assert gre._groq_failure_category(timeout_err) == "timeout"
    assert gre._groq_failure_category(status_429) == "api_error"
    assert (
        gre._groq_failure_category(
            gre._GroqResponseParseError(ValueError("truncated"), finish_reason="length")
        )
        == "response_truncated"
    )
    assert (
        gre._groq_failure_category(gre._GroqResponseParseError(json_err, finish_reason="stop"))
        == "json_parse_error"
    )
    assert (
        gre._groq_failure_category(gre._GroqResponseParseError(val_err, finish_reason="stop"))
        == "schema_validation_error"
    )
    assert (
        gre._groq_failure_category(
            gre.PiiSecurityError("Resume could not be processed due to privacy protection checks.")
        )
        == "pii_block"
    )
    assert (
        gre._groq_failure_category(
            ValueError("groq request blocked: unmasked PII detected in outgoing payload")
        )
        == "pii_block"
    )
    assert (
        gre._groq_failure_category(
            ValueError("There is no usable resume text left after privacy filtering.")
        )
        == "empty_after_pii_mask"
    )
    assert gre._groq_failure_category(RuntimeError("boom")) == "unexpected_error"


def test_missing_api_key_logs_diagnostic_without_calling_groq(monkeypatch, caplog):
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(RuntimeError("unused"), calls))

    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        result = asyncio.run(gre.analyze_resume_with_groq(SYNTHETIC_RESUME))

    assert result["status"] == "valid"
    assert calls == []
    assert "groq_called=false" in caplog.text
    assert "model=openai/gpt-oss-120b" in caplog.text
    assert "failure_category=missing_api_key" in caplog.text


def test_location_label_does_not_trigger_pii_block(monkeypatch, caplog):
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(groq.APIConnectionError(request=_DUMMY_REQUEST), calls),
    )

    resume_with_body_location = SYNTHETIC_RESUME + "\nLocation: ExampleCity\n"
    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        result = asyncio.run(gre.analyze_resume_with_groq(resume_with_body_location))

    assert result["status"] == "valid"
    assert result["target_role"] is None
    assert len(calls) == 1
    assert "groq_called=true" in caplog.text
    assert "model=openai/gpt-oss-120b" in caplog.text
    assert "failure_category=api_error" in caplog.text
    assert "failure_category=pii_block" not in caplog.text


def test_empty_after_pii_mask_logs_diagnostic_and_rejects_before_api_call(monkeypatch, caplog):
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "_mask_pii_before_groq", lambda text: ("", ["header/contact block"]))
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(RuntimeError("unused"), calls))

    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        with pytest.raises(ValueError, match="no usable resume text"):
            asyncio.run(gre.analyze_resume_with_groq(SYNTHETIC_RESUME))

    assert calls == []
    assert "outcome=rejected" in caplog.text
    assert "groq_called=false" in caplog.text
    assert "model=openai/gpt-oss-120b" in caplog.text
    assert "failure_category=empty_after_pii_mask" in caplog.text


@pytest.mark.parametrize(
    ("outcome", "expected_category", "expected_status", "expected_finish"),
    [
        (
            groq.APITimeoutError(request=_DUMMY_REQUEST),
            "timeout",
            "unavailable",
            "unavailable",
        ),
        (
            groq.APIStatusError(
                "Rate limit exceeded",
                response=httpx.Response(429, request=_DUMMY_REQUEST),
                body=None,
            ),
            "api_error",
            "429",
            "unavailable",
        ),
        (
            _fake_completion_response('{"status": "valid"}', finish_reason="length"),
            "response_truncated",
            "unavailable",
            "length",
        ),
        (
            _fake_completion_response("{not-valid-json", finish_reason="stop"),
            "json_parse_error",
            "unavailable",
            "stop",
        ),
        (
            _fake_completion_response("{}", finish_reason="stop"),
            "schema_validation_error",
            "unavailable",
            "stop",
        ),
    ],
)
def test_api_stage_failures_set_groq_called_true_and_log_category(
    monkeypatch,
    caplog,
    outcome,
    expected_category,
    expected_status,
    expected_finish,
):
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(outcome, calls))

    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        result = asyncio.run(gre.analyze_resume_with_groq(SYNTHETIC_RESUME))

    assert result["status"] == "valid"
    assert result["target_role"] is None
    assert len(calls) == 1
    assert "groq_called=true" in caplog.text
    assert "model=openai/gpt-oss-120b" in caplog.text
    assert f"http_status={expected_status}" in caplog.text
    assert f"failure_category={expected_category}" in caplog.text
    assert f"finish_reason={expected_finish}" in caplog.text


def test_unexpected_programming_error_logs_exception_and_reraises(monkeypatch, caplog):
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(RuntimeError("unexpected failure"), calls))

    with caplog.at_level(logging.ERROR, logger=gre.logger.name):
        with pytest.raises(RuntimeError, match="unexpected failure"):
            asyncio.run(gre.analyze_resume_with_groq(SYNTHETIC_RESUME))

    assert len(calls) == 1
    assert "outcome=error" in caplog.text
    assert "groq_called=true" in caplog.text
    assert "failure_category=unexpected_error" in caplog.text


def test_call_groq_single_uses_max_completion_tokens_8192_without_max_tokens(monkeypatch):
    valid_json = json.dumps(
        {
            "resume_analysis": {
                "status": "valid",
                "candidate_category": "Fresher",
                "graduation_year": 2027,
                "skills": {
                    "programming_languages": ["Python"],
                    "frameworks": ["FastAPI"],
                    "tools_and_libraries": [],
                    "concepts": ["REST APIs"],
                },
                "experience": [],
                "projects": [],
                "achievements": [],
                "interview_context": {
                    "experience_level": "Entry Level",
                    "primary_domains": ["Backend"],
                    "strongest_skills": ["Python"],
                    "interview_focus": ["REST APIs"],
                },
            },
            "interview_questions": [
                {
                    "slot": 1,
                    "category": "Warm-up",
                    "question": "Tell me about your background and the kind of backend work you want to pursue.",
                    "evaluation_focus": "Background and career direction.",
                },
                {
                    "slot": 2,
                    "category": "Core Competence",
                    "question": "Explain how you structure a REST API using Python and FastAPI.",
                    "evaluation_focus": "Core Python and FastAPI fundamentals.",
                },
                {
                    "slot": 3,
                    "category": "Applied Proof",
                    "question": "Walk me through the Task Tracker API you built and the key design choices you made.",
                    "evaluation_focus": "Practical implementation and trade-offs.",
                },
                {
                    "slot": 4,
                    "category": "Critical Thinking / Problem Solving",
                    "question": "How would you debug a slow endpoint in a FastAPI service?",
                    "evaluation_focus": "Debugging and problem-solving approach.",
                },
                {
                    "slot": 5,
                    "category": "Role Fit & Bar-Raiser",
                    "question": "How do you handle feedback when collaborating on a technical project?",
                    "evaluation_focus": "Learning agility and collaboration.",
                },
            ],
        }
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_fake_completion_response(valid_json, finish_reason="stop"), calls),
    )

    result = asyncio.run(gre.analyze_resume_with_groq(SYNTHETIC_RESUME))

    assert result["status"] == "valid"
    assert result["target_role"] is None
    assert len(calls) == 1
    assert calls[0]["max_completion_tokens"] == 8192
    assert "max_tokens" not in calls[0]


def test_http_413_logs_request_sizes_and_sanitized_provider_error_and_falls_back(
    monkeypatch, caplog
):
    resume_with_pii = (
        "Candidate: Priya Sharma\n"
        "priya@example.com | +91 98765 43210\n\n"
        + SYNTHETIC_RESUME
    )
    long_msg = (
        "Request too large for model `openai/gpt-oss-120b` on tokens per minute (TPM): "
        "Limit 8000, Requested 9200. Echoed priya@example.com and gsk_secret1234567890 "
        + ("x" * 300)
    )
    err_413 = groq.APIStatusError(
        long_msg,
        response=httpx.Response(413, request=_DUMMY_REQUEST),
        body={
            "error": {
                "message": long_msg,
                "type": "tokens",
                "code": "rate_limit_exceeded",
            }
        },
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "gsk_live_test_secret_999999")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(err_413, calls))

    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        result = asyncio.run(gre.analyze_resume_with_groq(resume_with_pii))

    assert len(calls) == 1
    assert result["status"] == "valid"
    assert result["interview_questions"] == []

    diag_logs = [rec.getMessage() for rec in caplog.records if "groq_diagnostic" in rec.getMessage()]
    assert len(diag_logs) == 2

    primary_log = diag_logs[0]
    assert "model=openai/gpt-oss-120b" in primary_log
    assert "http_status=413" in primary_log
    assert "system_prompt_chars=" in primary_log
    assert "schema_chars=" in primary_log
    assert "resume_chars=" in primary_log
    assert "payload_bytes=" in primary_log
    assert "provider_error_type=tokens" in primary_log
    assert "provider_error_code=rate_limit_exceeded" in primary_log
    assert "provider_error_message=" in primary_log
    assert "..." in primary_log

    joined_logs = "\n".join(diag_logs)
    assert "priya@example.com" not in joined_logs
    assert "gsk_live_test_secret_999999" not in joined_logs
    assert "gsk_secret1234567890" not in joined_logs
    assert "Task Tracker" not in joined_logs
    assert diag_logs[1].count("provider_error_message=") == 0
