import asyncio
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

import services.groq_resume_extractor as groq_extractor
from routers.interview import router as interview_router


RESUME_TEXT = """Asha Sharma | asha.sharma@example.com | +91 9876543210
Education
Bachelor of Science, Example University, 2024

Skills
Python, SQL, FastAPI

Projects
Resume Analyzer
Built a resume parsing application using Python and FastAPI.
"""

VALID_GROQ_RESULT = {
    "status": "valid",
    "candidate_category": "Fresher",
    "graduation_year": None,
    "target_role": None,
    "skills": {
        "programming_languages": ["Python"],
        "frameworks": ["FastAPI"],
        "tools_and_libraries": [],
        "concepts": ["SQL"],
    },
    "experience": [],
    "projects": [],
    "achievements": [],
    "interview_context": {
        "experience_level": "Entry Level",
        "primary_domains": [],
        "strongest_skills": ["Python", "FastAPI"],
        "interview_focus": [],
    },
}


def _groq_response(content: str, finish_reason: str = "stop"):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason=finish_reason,
                message=SimpleNamespace(content=content),
            )
        ]
    )


def _install_fake_groq(monkeypatch, response_factory, captured_payloads=None):
    class FakeGroqClient:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create)
            )

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def create(self, **payload):
            if captured_payloads is not None:
                captured_payloads.append(payload)
            response = response_factory()
            if isinstance(response, Exception):
                raise response
            return response

    monkeypatch.setattr(groq_extractor, "AsyncGroq", FakeGroqClient)


def test_clean_resume_text_joins_hyphenated_line_wraps():
    assert groq_extractor._clean_resume_text("Develop-\nment") == "Development"


def test_standalone_pii_filter_removes_header_and_masks_contact_details():
    masked, redactions = groq_extractor._mask_pii_before_groq(
        "Asha Sharma\nasha@example.com\nSkills\nPython\nPhone: +1 415 555 2671"
    )

    assert "Asha Sharma" not in masked
    assert "asha@example.com" not in masked
    assert "+1 415 555 2671" not in masked
    assert "Python" in masked
    assert redactions


def test_structured_schema_matches_existing_pydantic_model():
    schema = groq_extractor._groq_structured_output_schema()

    assert set(schema["properties"]) == set(
        groq_extractor.ResumeExtractionOutput.model_fields
    )
    assert schema == groq_extractor.RESUME_SCHEMA

    def assert_strict_objects(node):
        if isinstance(node, dict):
            if "type" in node or "anyOf" in node:
                assert set(node).issubset(
                    {
                        "type",
                        "properties",
                        "required",
                        "additionalProperties",
                        "items",
                        "anyOf",
                        "enum",
                    }
                )
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            assert "$ref" not in node
            for value in node.values():
                assert_strict_objects(value)
        elif isinstance(node, list):
            for value in node:
                assert_strict_objects(value)

    assert_strict_objects(schema)


def test_groq_request_uses_masked_text_and_existing_schema(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    captured_payloads = []
    _install_fake_groq(
        monkeypatch,
        lambda: _groq_response(json.dumps(VALID_GROQ_RESULT)),
        captured_payloads,
    )

    result = asyncio.run(
        groq_extractor.analyze_resume_with_groq(RESUME_TEXT)
    )

    assert_output_contract(result)
    assert result == VALID_GROQ_RESULT
    assert len(captured_payloads) == 1
    payload_text = json.dumps(captured_payloads[0])
    assert "asha.sharma@example.com" not in payload_text
    assert "+91 9876543210" not in payload_text
    assert "Asha Sharma" not in payload_text
    response_format = captured_payloads[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert set(response_format["json_schema"]["schema"]["properties"]) == set(
        groq_extractor.ResumeExtractionOutput.model_fields
    )


def assert_output_contract(result):
    assert set(result) == set(groq_extractor.RESUME_SCHEMA["properties"])
    validated = groq_extractor.ResumeExtractionOutput.model_validate(result)
    assert validated.model_dump() == result


@pytest.mark.parametrize(
    ("content", "finish_reason"),
    [
        ("{invalid json", "stop"),
        (json.dumps({**VALID_GROQ_RESULT, "unexpected": True}), "stop"),
        (json.dumps(VALID_GROQ_RESULT), "length"),
    ],
)
def test_invalid_or_truncated_groq_output_uses_new_schema_fallback(
    monkeypatch, content, finish_reason
):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    _install_fake_groq(
        monkeypatch,
        lambda: _groq_response(content, finish_reason),
    )

    result = asyncio.run(
        groq_extractor.analyze_resume_with_groq(RESUME_TEXT)
    )

    assert_output_contract(result)
    assert result["status"] == "valid"


def test_missing_groq_key_returns_new_schema_fallback(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    result = asyncio.run(
        groq_extractor.analyze_resume_with_groq(RESUME_TEXT)
    )

    assert_output_contract(result)
    assert result["status"] == "valid"
    assert result["skills"]["programming_languages"] == ["Python", "SQL"]
    assert result["skills"]["frameworks"] == ["FastAPI"]
    assert result["projects"][0]["name"] == "Resume Analyzer"


def test_fallback_preserves_supported_achievement(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    text = RESUME_TEXT + "\nAchievements\nWon first place in a coding competition.\n"

    result = asyncio.run(
        groq_extractor.analyze_resume_with_groq(text)
    )

    assert_output_contract(result)
    assert result["achievements"] == ["Won first place in a coding competition."]


def test_request_error_returns_new_schema_fallback(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    _install_fake_groq(
        monkeypatch,
        lambda: httpx.TimeoutException("request timed out"),
    )

    result = asyncio.run(
        groq_extractor.analyze_resume_with_groq(RESUME_TEXT)
    )

    assert_output_contract(result)
    assert result["status"] == "valid"


def test_existing_resume_validation_still_rejects_non_resume_text(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    with pytest.raises(ValueError, match="does not appear to be a valid resume"):
        asyncio.run(groq_extractor.analyze_resume_with_groq("Just a short note."))


def _make_test_client() -> TestClient:
    app = FastAPI()
    app.include_router(interview_router)
    return TestClient(app)


def test_upload_route_groq_success(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    captured_payloads = []
    _install_fake_groq(
        monkeypatch,
        lambda: _groq_response(json.dumps(VALID_GROQ_RESULT)),
        captured_payloads,
    )
    client = _make_test_client()

    response = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", RESUME_TEXT.encode("utf-8"), "text/plain")},
    )

    assert response.status_code == 200
    body = response.json()
    assert_output_contract(body)
    assert body == VALID_GROQ_RESULT
    assert len(captured_payloads) == 1
    payload_text = json.dumps(captured_payloads[0])
    assert "asha.sharma@example.com" not in payload_text
    assert "+91 9876543210" not in payload_text
    assert "Asha Sharma" not in payload_text


def test_upload_route_groq_failure_triggers_local_fallback(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    _install_fake_groq(
        monkeypatch,
        lambda: httpx.TimeoutException("request timed out"),
    )
    client = _make_test_client()

    response = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", RESUME_TEXT.encode("utf-8"), "text/plain")},
    )

    assert response.status_code == 200
    body = response.json()
    assert_output_contract(body)
    assert body["status"] == "valid"
    assert body["skills"]["programming_languages"] == ["Python", "SQL"]
    assert body["skills"]["frameworks"] == ["FastAPI"]
    assert body["projects"][0]["name"] == "Resume Analyzer"


def test_upload_route_invalid_json_triggers_local_fallback(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    _install_fake_groq(
        monkeypatch,
        lambda: _groq_response("{invalid json", "stop"),
    )
    client = _make_test_client()

    response = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", RESUME_TEXT.encode("utf-8"), "text/plain")},
    )

    assert response.status_code == 200
    body = response.json()
    assert_output_contract(body)
    assert body["status"] == "valid"


def test_upload_route_future_experience_flags_needs_review_and_validates(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    future_result = {
        **VALID_GROQ_RESULT,
        "experience": [
            {
                "company": "Future Corp",
                "role": "ML Engineer",
                "duration": "Jan 2099 - Present",
                "responsibilities": ["Built models"],
                "technologies": ["Python"],
                "metrics": [],
            }
        ],
    }
    _install_fake_groq(
        monkeypatch,
        lambda: _groq_response(json.dumps(future_result)),
    )
    client = _make_test_client()

    response = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", RESUME_TEXT.encode("utf-8"), "text/plain")},
    )

    assert response.status_code == 200
    body = response.json()
    validated = groq_extractor.ResumeExtractionOutput.model_validate(body)
    assert validated.experience[0].needs_review is True
    assert validated.experience[0].review_reason == "Employment start year is in the future."


def test_upload_route_both_groq_and_fallback_failure_returns_502(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    _install_fake_groq(
        monkeypatch,
        lambda: httpx.TimeoutException("request timed out"),
    )
    monkeypatch.setattr(
        groq_extractor,
        "_build_local_fallback_output",
        lambda _text: (_ for _ in ()).throw(RuntimeError("fallback crashed")),
    )
    client = _make_test_client()

    response = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", RESUME_TEXT.encode("utf-8"), "text/plain")},
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "Resume extraction failed. Please try again."


def test_upload_route_non_resume_text_returns_422(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    client = _make_test_client()
    short_text = "Just a short note with no resume sections at all.\n" * 3

    response = client.post(
        "/interview/upload-resume",
        files={"file": ("note.txt", short_text.encode("utf-8"), "text/plain")},
    )

    assert response.status_code == 422
