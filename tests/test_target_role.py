import json
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app
import services.groq_resume_extractor as gre


client = TestClient(app)

STUDENT_RESUME = (
    "EDUCATION\n"
    "B.Tech Computer Science, 2027\n\n"
    "SKILLS\n"
    "Python, FastAPI, SQL\n\n"
    "PROJECTS\n"
    "ReviewLens AI\n"
    "Built a REST API service with Python and FastAPI.\n"
)

EXPERIENCED_RESUME = (
    "EDUCATION\n"
    "B.Tech Computer Science, 2022\n\n"
    "EXPERIENCE\n"
    "Backend Engineer | Acme Tech | 2022 - 2025\n"
    "- Built scalable REST APIs in Python and FastAPI.\n\n"
    "SKILLS\n"
    "Python, FastAPI, PostgreSQL\n"
)


def _make_fake_async_groq(payload: dict):
    class _FakeCompletions:
        async def create(self, **kwargs):
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="stop",
                        message=SimpleNamespace(content=json.dumps(payload)),
                    )
                ]
            )

    class _FakeAsyncGroq:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=_FakeCompletions())

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    return _FakeAsyncGroq


def _base_groq_payload(*, target_role=None, experience=None):
    payload = {
        "status": "valid",
        "candidate_category": "Fresher" if not experience else "Experienced",
        "graduation_year": 2027 if not experience else 2022,
        "skills": {
            "programming_languages": ["Python"],
            "frameworks": ["FastAPI"],
            "tools_and_libraries": [],
            "concepts": ["REST APIs"],
        },
        "experience": experience or [],
        "projects": [],
        "achievements": [],
        "interview_context": {
            "experience_level": "Entry Level" if not experience else "Mid Level",
            "primary_domains": ["Backend"],
            "strongest_skills": ["Python"],
            "interview_focus": ["REST APIs"],
        },
    }
    if target_role is not None:
        payload["target_role"] = target_role
    return payload


def test_upload_resume_with_target_role_ml_engineer(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(_base_groq_payload()))

    res = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", STUDENT_RESUME.encode("utf-8"), "text/plain")},
        data={"target_role": "  ML Engineer  "},
    )

    assert res.status_code == 200
    assert res.json()["target_role"] == "ML Engineer"


def test_upload_resume_with_target_role_java_developer(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(_base_groq_payload()))

    res = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", STUDENT_RESUME.encode("utf-8"), "text/plain")},
        data={"target_role": "Java Developer"},
    )

    assert res.status_code == 200
    assert res.json()["target_role"] == "Java Developer"


def test_upload_resume_empty_target_role_without_resume_role_returns_null(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(_base_groq_payload()))

    res = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", STUDENT_RESUME.encode("utf-8"), "text/plain")},
        data={"target_role": "   "},
    )

    assert res.status_code == 200
    assert res.json()["target_role"] is None


def test_upload_resume_empty_target_role_preserves_resume_derived_role(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    exp = [
        {
            "company": "Acme Tech",
            "role": "Backend Engineer",
            "duration": "2022 - 2025",
            "responsibilities": ["Built scalable REST APIs in Python and FastAPI."],
            "technologies": ["Python", "FastAPI"],
            "metrics": [],
        }
    ]
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_base_groq_payload(experience=exp)),
    )

    res = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", EXPERIENCED_RESUME.encode("utf-8"), "text/plain")},
    )

    assert res.status_code == 200
    assert res.json()["target_role"] == "Backend Engineer"


def test_upload_resume_user_target_role_overrides_groq_inferred_role(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    exp = [
        {
            "company": "Acme Tech",
            "role": "Backend Engineer",
            "duration": "2022 - 2025",
            "responsibilities": ["Built scalable REST APIs in Python and FastAPI."],
            "technologies": ["Python", "FastAPI"],
            "metrics": [],
        }
    ]
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(_base_groq_payload(target_role="Backend Engineer", experience=exp)),
    )

    res = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", EXPERIENCED_RESUME.encode("utf-8"), "text/plain")},
        data={"target_role": "ML Engineer"},
    )

    assert res.status_code == 200
    assert res.json()["target_role"] == "ML Engineer"
