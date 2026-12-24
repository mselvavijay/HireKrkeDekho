import asyncio
import io
import json
from types import SimpleNamespace

from docx import Document
import pytest
from fastapi.testclient import TestClient

from app import app
from services import groq_resume_extractor as gre


def _valid_student_internship_json() -> str:
    return json.dumps(
        {
            "resume_analysis": {
                "status": "valid",
                "candidate_category": "Internship Experienced",
                "graduation_year": 2027,
                "skills": {
                    "programming_languages": ["Python"],
                    "frameworks": ["FastAPI"],
                    "tools_and_libraries": ["Git"],
                    "concepts": ["REST APIs"],
                },
                "experience": [
                    {
                        "company": "HireKrkeDekho",
                        "role": "AI Product and Growth Intern",
                        "duration": "Dec 2026 – Present",
                        "responsibilities": ["Worked on AI product growth"],
                        "technologies": ["Python", "FastAPI"],
                        "metrics": [],
                    }
                ],
                "projects": [
                    {
                        "name": "ReviewLens AI",
                        "technologies": ["Python", "FastAPI"],
                        "contributions": ["Built review analysis service"],
                        "metrics": [],
                    }
                ],
                "achievements": [],
                "interview_context": {
                    "experience_level": "Entry Level",
                    "primary_domains": ["Backend"],
                    "strongest_skills": ["Python", "FastAPI"],
                    "interview_focus": ["REST APIs", "Python"],
                },
            },
            "interview_questions": [
                {
                    "slot": 1,
                    "category": "Warm-up",
                    "question": "Tell me about your background and the projects you have worked on.",
                    "evaluation_focus": "Background and career direction.",
                },
                {
                    "slot": 2,
                    "category": "Core Competence",
                    "question": "How have you applied Python and FastAPI when building REST APIs?",
                    "evaluation_focus": "Core Python and FastAPI fundamentals.",
                },
                {
                    "slot": 3,
                    "category": "Applied Proof",
                    "question": "Walk me through your contributions on ReviewLens AI and the decisions you made.",
                    "evaluation_focus": "Applied technical contribution and ownership.",
                },
                {
                    "slot": 4,
                    "category": "Critical Thinking / Problem Solving",
                    "question": "Suppose an API endpoint becomes slow under traffic. How would you diagnose it?",
                    "evaluation_focus": "Structured problem solving.",
                },
                {
                    "slot": 5,
                    "category": "Role Fit & Bar-Raiser",
                    "question": "How do you incorporate feedback when working with a team?",
                    "evaluation_focus": "Feedback handling and collaboration.",
                },
            ],
        }
    )


def _make_fake_async_groq(content: str | None, calls: list[dict], finish_reason: str = "stop"):
    class _FakeCompletions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason=finish_reason,
                        message=SimpleNamespace(content=content),
                    )
                ]
            )

    class _FakeAsyncGroq:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=_FakeCompletions())

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    return _FakeAsyncGroq


def test_upload_resume_heading_based_strips_pii_from_outgoing_payload_and_preserves_content(
    monkeypatch,
):
    resume_text = (
        "Name: Example User\n"
        "example@example.com | +91 98765 43210\n"
        "DOB: 15/08/2003 | PAN: ABCDE1234F\n\n"
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n\n"
        "EXPERIENCE\n"
        "HireKrkeDekho\n"
        "AI Product and Growth Intern\n"
        "Dec 2026 – Present\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built with Python and FastAPI.\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_valid_student_internship_json(), calls),
    )

    client = TestClient(app)
    res = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", resume_text.encode("utf-8"), "text/plain")},
    )

    assert res.status_code == 200
    assert len(calls) == 1

    outgoing_text = json.dumps(calls[0]["messages"], ensure_ascii=False)
    for sensitive in (
        "Example User",
        "example@example.com",
        "+91 98765 43210",
        "15/08/2003",
        "ABCDE1234F",
    ):
        assert sensitive not in outgoing_text

    for expected_content in (
        "VIT Bhopal",
        "HireKrkeDekho",
        "AI Product and Growth Intern",
        "ReviewLens AI",
    ):
        assert expected_content in outgoing_text

    body = res.json()
    assert body["candidate_category"] == "Internship Experienced"
    assert body["graduation_year"] == 2027
    assert body["experience"][0]["company"] == "HireKrkeDekho"
    assert body["experience"][0]["role"] == "AI Product and Growth Intern"


def test_upload_resume_short_headingless_preserves_content_in_outgoing_payload(
    monkeypatch,
):
    # Inline labels satisfy validate_resume_content() while exercising the hybrid
    # six-line fallback (no standalone section heading).
    resume_text = (
        "Example User\n"
        "example@example.com\n"
        "Projects: Built ReviewLens AI using Python.\n"
        "Skills: Python, FastAPI\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_valid_student_internship_json(), calls),
    )

    client = TestClient(app)
    res = client.post(
        "/interview/upload-resume",
        files={"file": ("short_resume.txt", resume_text.encode("utf-8"), "text/plain")},
    )

    assert res.status_code == 200
    assert len(calls) == 1

    outgoing_text = json.dumps(calls[0]["messages"], ensure_ascii=False)
    assert "Example User" not in outgoing_text
    assert "example@example.com" not in outgoing_text
    assert "Built ReviewLens AI using Python." in outgoing_text


@pytest.mark.parametrize("empty_content", [None, ""])
def test_analyze_resume_with_groq_empty_response_falls_back_without_extra_call(
    monkeypatch,
    empty_content,
):
    resume_text = (
        "EDUCATION\n"
        "B.Tech in Computer Science, Example University, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI, SQL\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built a REST API service with Python and FastAPI.\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(empty_content, calls),
    )

    result = asyncio.run(gre.analyze_resume_with_groq(resume_text))

    assert len(calls) == 1
    assert result["status"] == "valid"
    assert result["target_role"] is None
    assert result["interview_context"]["primary_domains"] == []
    focus = result["interview_context"]["interview_focus"]
    assert {"Python", "FastAPI", "SQL"}.issubset(set(focus))
    assert set(focus).issubset({"Python", "FastAPI", "SQL", "REST", "REST API", "REST APIs"})


def test_upload_docx_footer_bare_candidate_name_is_redacted_and_order_preserved(monkeypatch):
    doc = Document()
    doc.add_paragraph("EDUCATION")
    doc.add_paragraph("B.Tech CSE, VIT Bhopal, 2027")
    doc.add_paragraph("PROJECTS")
    doc.add_paragraph("ReviewLens AI")
    doc.add_paragraph("Built with Python and FastAPI.")
    doc.sections[0].footer.paragraphs[0].text = "Example User"

    buf = io.BytesIO()
    doc.save(buf)
    docx_bytes = buf.getvalue()

    extracted = gre.extract_docx_text(docx_bytes)
    assert extracted.index("EDUCATION") < extracted.index("Example User")

    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_valid_student_internship_json(), calls),
    )

    client = TestClient(app)
    res = client.post(
        "/interview/upload-resume",
        files={
            "file": (
                "resume.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )

    assert res.status_code == 200
    assert len(calls) == 1
    outgoing_text = json.dumps(calls[0]["messages"], ensure_ascii=False)
    assert "Example User" not in outgoing_text
    assert "--- Footer ---" not in outgoing_text
    assert "VIT Bhopal" in outgoing_text
    assert "ReviewLens AI" in outgoing_text


def test_upload_docx_footer_preserves_non_pii_and_redacts_distinct_header_and_footer_names(
    monkeypatch,
):
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Header Person"
    doc.add_paragraph("EDUCATION")
    doc.add_paragraph("B.Tech CSE, VIT Bhopal, 2027")
    doc.add_paragraph("PROJECTS")
    doc.add_paragraph("ReviewLens AI")
    doc.add_paragraph("Built with Python and FastAPI.")
    footer = doc.sections[0].footer
    footer.paragraphs[0].text = "Footer Person"
    footer.add_paragraph("Page 1 of 1")

    buf = io.BytesIO()
    doc.save(buf)
    docx_bytes = buf.getvalue()

    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_valid_student_internship_json(), calls),
    )

    client = TestClient(app)
    res = client.post(
        "/interview/upload-resume",
        files={
            "file": (
                "resume_two_names.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )

    assert res.status_code == 200
    assert len(calls) == 1
    outgoing_text = json.dumps(calls[0]["messages"], ensure_ascii=False)
    assert "Header Person" not in outgoing_text
    assert "Footer Person" not in outgoing_text
    assert "--- Footer ---" not in outgoing_text
    assert "Page 1 of 1" in outgoing_text
    assert "VIT Bhopal" in outgoing_text
    assert "ReviewLens AI" in outgoing_text


@pytest.mark.parametrize(
    ("target_role", "expected_role"),
    [
        ("  Backend Engineer  ", "Backend Engineer"),
        ("   ", None),
        ("", None),
        (None, None),
    ],
)
def test_upload_resume_accepts_optional_target_role_without_injecting_into_evidence(
    monkeypatch,
    target_role,
    expected_role,
):
    resume_text = (
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built with Python and FastAPI.\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_valid_student_internship_json(), calls),
    )

    client = TestClient(app)
    post_kwargs = {
        "files": {"file": ("resume.txt", resume_text.encode("utf-8"), "text/plain")},
    }
    if target_role is not None:
        post_kwargs["data"] = {"target_role": target_role}

    res = client.post("/interview/upload-resume", **post_kwargs)

    assert res.status_code == 200
    assert len(calls) == 1
    user_content = calls[0]["messages"][1]["content"]
    before_resume, resume_section = user_content.split("RESUME TEXT:\n", 1)
    assert "Backend Engineer" not in resume_section
    assert "ReviewLens AI" in resume_section

    body = res.json()
    assert "target_role" in body
    if expected_role is not None:
        assert "TARGET ROLE (user-provided metadata, NOT resume evidence): Backend Engineer" in before_resume
        assert body["target_role"] == expected_role
    else:
        assert "TARGET ROLE" not in before_resume
        assert body["target_role"] is None


@pytest.mark.parametrize(
    ("raw_role", "expected"),
    [
        ("Backend\nEngineer", "Backend Engineer"),
        ("Backend\r\n\t Engineer", "Backend Engineer"),
        ("Backend\x00\x1fEngineer\x7f", "Backend Engineer"),
        (" \t\r\n\x00 ", None),
        ("A" * 150, "A" * 120),
        (("A" * 119) + " B", "A" * 119),
    ],
)
def test_normalize_target_role_sanitizes_control_chars_whitespace_and_length(raw_role, expected):
    assert gre._normalize_target_role(raw_role) == expected
