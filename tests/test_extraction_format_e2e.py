import asyncio
import io
import json
from types import SimpleNamespace

from docx import Document
from fastapi.testclient import TestClient
import fitz

from app import app
from services import groq_resume_extractor as gre


def _make_fake_async_groq(content: str, calls: list[dict], finish_reason: str = "stop"):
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


def _build_pdf_bytes(page_texts: list[str]) -> bytes:
    with fitz.open() as pdf:
        for text in page_texts:
            page = pdf.new_page()
            if text:
                page.insert_text((72, 72), text)
        return pdf.tobytes()


def _valid_mock_questions() -> list[dict]:
    return [
        {
            "slot": 1,
            "category": "Warm-up",
            "question": "Tell me about your background and the technical areas you are focusing on.",
            "evaluation_focus": "Background clarity and role direction.",
        },
        {
            "slot": 2,
            "category": "Core Competence",
            "question": "How have you applied Python and FastAPI in your projects?",
            "evaluation_focus": "Core Python and FastAPI fundamentals.",
        },
        {
            "slot": 3,
            "category": "Applied Proof",
            "question": "Walk me through the architecture and key decisions behind ReviewLens AI.",
            "evaluation_focus": "Project ownership and technical trade-offs.",
        },
        {
            "slot": 4,
            "category": "Critical Thinking / Problem Solving",
            "question": "How would you debug a FastAPI endpoint experiencing high latency?",
            "evaluation_focus": "Structured debugging and problem solving.",
        },
        {
            "slot": 5,
            "category": "Role Fit & Bar-Raiser",
            "question": "How do you approach learning a new tool when working on a group project?",
            "evaluation_focus": "Learning agility and collaboration.",
        },
    ]


def _valid_mock_response_json() -> str:
    return json.dumps(
        {
            "resume_analysis": {
                "status": "valid",
                "candidate_category": "Fresher",
                "graduation_year": 2027,
                "skills": {
                    "programming_languages": ["Python"],
                    "frameworks": ["FastAPI"],
                    "tools_and_libraries": ["Git"],
                    "concepts": ["REST APIs"],
                },
                "experience": [],
                "projects": [
                    {
                        "name": "ReviewLens AI",
                        "technologies": ["Python", "FastAPI"],
                        "contributions": ["Built review analysis service."],
                        "metrics": [],
                    }
                ],
                "achievements": [],
                "interview_context": {
                    "experience_level": "Entry Level",
                    "primary_domains": [],
                    "strongest_skills": ["Python", "FastAPI"],
                    "interview_focus": ["Python", "FastAPI", "REST APIs"],
                },
            },
            "interview_questions": _valid_mock_questions(),
        }
    )


def test_pdf_single_and_multipage_upload_handles_markers_hyphen_wrap_and_pii(monkeypatch):
    single_pdf = _build_pdf_bytes(
        [
            "Example User\n"
            "example@example.com | +91 98765 43210\n\n"
            "EDUCATION\n"
            "B.Tech CSE, Example University, 2027\n\n"
            "SKILLS\n"
            "Python, FastAPI, Git\n\n"
            "PROJECTS\n"
            "ReviewLens AI\n"
            "Backend de-\nvelopment using Python and FastAPI.\n"
        ]
    )
    multi_pdf = _build_pdf_bytes(
        [
            "Example User\n"
            "example@example.com\n\n"
            "EDUCATION\n"
            "B.Tech CSE, Example University, 2027\n\n"
            "SKILLS\n"
            "Python, FastAPI\n",
            "PROJECTS\n"
            "ReviewLens AI\n"
            "Backend de-\nvelopment using FastAPI.\n",
        ]
    )

    multi_extracted = gre.extract_pdf_text(multi_pdf)
    assert "--- Page 1 ---" in multi_extracted
    assert "--- Page 2 ---" in multi_extracted
    assert "development" in gre.clean_extracted_text(multi_extracted)

    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_valid_mock_response_json(), calls),
    )

    client = TestClient(app)
    for filename, pdf_bytes in (("single.pdf", single_pdf), ("multi.pdf", multi_pdf)):
        calls.clear()
        res = client.post(
            "/interview/upload-resume",
            files={"file": (filename, pdf_bytes, "application/pdf")},
        )
        assert res.status_code == 200
        assert len(calls) == 1
        outgoing = json.dumps(calls[0]["messages"], ensure_ascii=False)
        for sensitive in ("Example User", "example@example.com", "+91 98765 43210"):
            assert sensitive not in outgoing
        assert "development" in outgoing
        assert "ReviewLens AI" in outgoing


def test_empty_pdf_upload_returns_422(monkeypatch):
    empty_pdf = _build_pdf_bytes([""])
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_valid_mock_response_json(), calls),
    )

    client = TestClient(app)
    res = client.post(
        "/interview/upload-resume",
        files={"file": ("empty.pdf", empty_pdf, "application/pdf")},
    )

    assert res.status_code == 422
    assert calls == []


def test_docx_body_table_upload_extracts_and_forwards_table_content(monkeypatch):
    doc = Document()
    table = doc.add_table(rows=3, cols=2)
    rows = [
        ("SKILLS:", "Python, FastAPI, Git"),
        ("EDUCATION:", "B.Tech CSE, Example University, 2027"),
        ("EXPERIENCE:", "Example Corp - Backend Developer"),
    ]
    for row_idx, (label, value) in enumerate(rows):
        table.cell(row_idx, 0).text = label
        table.cell(row_idx, 1).text = value

    buf = io.BytesIO()
    doc.save(buf)
    docx_bytes = buf.getvalue()

    extracted = gre.extract_docx_text(docx_bytes)
    assert "SKILLS: | Python, FastAPI, Git" in extracted
    assert "EDUCATION: | B.Tech CSE, Example University, 2027" in extracted
    assert "EXPERIENCE: | Example Corp - Backend Developer" in extracted

    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_valid_mock_response_json(), calls),
    )

    client = TestClient(app)
    res = client.post(
        "/interview/upload-resume",
        files={
            "file": (
                "table_resume.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )

    assert res.status_code == 200
    assert len(calls) == 1
    outgoing = json.dumps(calls[0]["messages"], ensure_ascii=False)
    assert "Python, FastAPI, Git" in outgoing
    assert "Example University, 2027" in outgoing
    assert "Example Corp - Backend Developer" in outgoing


def test_analyze_resume_with_groq_success_applies_all_grounding_safeguards(monkeypatch):
    resume = (
        "Example User\n"
        "example@example.com\n\n"
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2026\n\n"
        "SKILLS\n"
        "Python, FastAPI, Postgres\n\n"
        "INTERNSHIPS\n"
        "Example Studio\n"
        "Software Engineer Intern\n"
        "May 2025 - Aug 2025\n"
        "- Built backend APIs with Python and Postgres.\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "- Developed REST API using FastAPI and Python.\n"
        "- Improved throughput by 145%.\n"
    )
    mocked_payload = json.dumps(
        {
            "resume_analysis": {
                "status": "valid",
                "candidate_category": "Experienced",
                "graduation_year": 2029,
                "skills": {
                    "programming_languages": ["Python", "Haskell"],
                    "frameworks": ["FastAPI"],
                    "tools_and_libraries": ["PostgreSQL"],
                    "concepts": ["REST APIs"],
                },
                "experience": [
                    {
                        "company": "Imaginary Corp",
                        "role": "Software Engineer",
                        "duration": "Jan 2024 - Dec 2024",
                        "responsibilities": ["Built services."],
                        "technologies": ["Jenkins", "Python"],
                        "metrics": ["45% faster", "145% throughput"],
                    },
                    {
                        "company": "Example Studio",
                        "role": "Software Engineer",
                        "duration": "May 2025 - Aug 2025",
                        "responsibilities": ["Built backend APIs."],
                        "technologies": ["Python", "Kubernetes"],
                        "metrics": ["145% throughput", "Saved 30 hours"],
                    },
                ],
                "projects": [
                    {
                        "name": "ReviewLens AI",
                        "technologies": ["Kubernetes", "FastAPI", "Python"],
                        "contributions": ["Built REST API service."],
                        "metrics": ["45% faster", "145% throughput"],
                    }
                ],
                "achievements": [],
                "interview_context": {
                    "experience_level": "Senior Level",
                    "primary_domains": [],
                    "strongest_skills": ["Python", "Haskell", "FastAPI"],
                    "interview_focus": [
                        "  System   Design  ",
                        "",
                        "REST APIs",
                        "rest apis",
                        "Python",
                        "FastAPI",
                        "PostgreSQL",
                        "Caching",
                        "Observability",
                    ],
                },
            },
            "interview_questions": _valid_mock_questions(),
        }
    )

    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(mocked_payload, calls),
    )

    result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert len(calls) == 1
    assert result["graduation_year"] is None
    assert result["experience"][0]["needs_review"] is True
    assert result["experience"][0]["review_reason"] == "Employment employer is not grounded in resume text."
    assert result["experience"][1]["needs_review"] is True
    assert result["experience"][1]["review_reason"] == "Employment role conflicts with resume internship section."
    assert result["candidate_category"] == "Fresher"
    assert result["interview_context"]["experience_level"] == "Entry Level"
    assert result["skills"]["programming_languages"] == ["Python"]
    assert result["skills"]["tools_and_libraries"] == ["PostgreSQL"]
    assert result["projects"][0]["technologies"] == ["FastAPI", "Python"]
    assert result["experience"][0]["technologies"] == ["Python"]
    assert result["experience"][1]["technologies"] == ["Python"]
    assert result["projects"][0]["metrics"] == ["145% throughput"]
    assert result["experience"][0]["metrics"] == ["145% throughput"]
    assert result["experience"][1]["metrics"] == ["145% throughput"]
    assert "DevOps / CI/CD" not in result["interview_context"]["primary_domains"]
    assert result["interview_context"]["strongest_skills"] == ["Python", "FastAPI"]
    assert result["interview_context"]["interview_focus"] == [
        "System Design",
        "REST APIs",
        "Python",
        "FastAPI",
        "PostgreSQL",
        "Caching",
    ]


def test_mixed_metric_removed_and_intern_volunteer_roles_not_flagged():
    resume = (
        "INTERNSHIPS\n"
        "Example Studio\n"
        "Software Engineer Intern\n"
        "May 2025 - Aug 2025\n"
        "Campus Club\n"
        "Campus Volunteer\n"
        "Jan 2025 - Apr 2025\n"
        "Improved throughput by 145%.\n"
    )
    payload = {
        "status": "valid",
        "candidate_category": "Internship Experienced",
        "graduation_year": None,
        "skills": {
            "programming_languages": ["Python"],
            "frameworks": [],
            "tools_and_libraries": [],
            "concepts": [],
        },
        "experience": [
            {
                "company": "Example Studio",
                "role": "Software Engineer Intern",
                "duration": "May 2025 - Aug 2025",
                "responsibilities": ["Improved throughput by 145%."],
                "technologies": [],
                "metrics": ["145% across 99 nodes", "145% throughput"],
            },
            {
                "company": "Campus Club",
                "role": "Campus Volunteer",
                "duration": "Jan 2025 - Apr 2025",
                "responsibilities": ["Coordinated events."],
                "technologies": [],
                "metrics": [],
            },
        ],
        "projects": [],
        "achievements": [],
        "interview_context": {
            "experience_level": "Entry Level",
            "primary_domains": [],
            "strongest_skills": ["Python"],
            "interview_focus": ["Python"],
        },
    }

    result = gre._apply_post_processing(payload, resume)

    assert "needs_review" not in result["experience"][0]
    assert "needs_review" not in result["experience"][1]
    assert result["candidate_category"] == "Internship Experienced"
    assert result["experience"][0]["metrics"] == ["145% throughput"]
