import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import groq
import httpx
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


def _make_failing_async_groq(exc: Exception):
    class _FailingCompletions:
        async def create(self, **kwargs):
            raise exc

    class _FailingAsyncGroq:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=_FailingCompletions())

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    return _FailingAsyncGroq


def _base_groq_payload(*, target_role=None, experience=None):
    resume_analysis = {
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
        resume_analysis["target_role"] = target_role

    return {
        "resume_analysis": resume_analysis,
        "interview_questions": [
            {
                "slot": 2,
                "category": "Core Competence",
                "question": "How do you structure a REST API in FastAPI?",
                "evaluation_focus": "Core Python and FastAPI fundamentals.",
            },
            {
                "slot": 3,
                "category": "Applied Proof",
                "question": (
                    "What did you build in your Backend Engineer role at Acme Tech?"
                    if experience
                    else "What did you build in ReviewLens AI?"
                ),
                "evaluation_focus": "Implementation ownership.",
            },
            {
                "slot": 4,
                "category": "Critical Thinking / Problem Solving",
                "question": "How would you debug a slow API endpoint?",
                "evaluation_focus": "Problem solving.",
            },
            {
                "slot": 5,
                "category": "Role Fit & Bar-Raiser",
                "question": "How do you handle technical feedback from teammates?",
                "evaluation_focus": "Collaboration and learning.",
            },
        ],
    }


def test_upload_resume_with_target_role_ml_engineer(monkeypatch, caplog):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(_base_groq_payload()))

    with caplog.at_level(logging.INFO, logger=gre.logger.name):
        res = client.post(
            "/interview/upload-resume",
            files={"file": ("resume.txt", STUDENT_RESUME.encode("utf-8"), "text/plain")},
            data={"target_role": "  ML Engineer  "},
        )

    assert res.status_code == 200
    body = res.json()
    assert "Resume extraction succeeded via Groq" in caplog.text
    assert "target_role" in body
    assert body["target_role"] == "ML Engineer"
    assert len(body["interview_questions"]) == 5


def test_upload_resume_with_target_role_java_developer(monkeypatch, caplog):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(_base_groq_payload()))

    with caplog.at_level(logging.INFO, logger=gre.logger.name):
        res = client.post(
            "/interview/upload-resume",
            files={"file": ("resume.txt", STUDENT_RESUME.encode("utf-8"), "text/plain")},
            data={"target_role": "Java Developer"},
        )

    assert res.status_code == 200
    body = res.json()
    assert "Resume extraction succeeded via Groq" in caplog.text
    assert "target_role" in body
    assert body["target_role"] == "Java Developer"
    assert len(body["interview_questions"]) == 5


def test_upload_resume_empty_target_role_without_resume_role_returns_null(monkeypatch, caplog):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(_base_groq_payload()))

    with caplog.at_level(logging.INFO, logger=gre.logger.name):
        res = client.post(
            "/interview/upload-resume",
            files={"file": ("resume.txt", STUDENT_RESUME.encode("utf-8"), "text/plain")},
            data={"target_role": "   "},
        )

    assert res.status_code == 200
    body = res.json()
    assert "Resume extraction succeeded via Groq" in caplog.text
    assert "target_role" in body
    assert body["target_role"] is None
    assert len(body["interview_questions"]) == 5


def test_upload_resume_empty_target_role_ignores_resume_job_title_returns_null(monkeypatch, caplog):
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

    with caplog.at_level(logging.INFO, logger=gre.logger.name):
        res = client.post(
            "/interview/upload-resume",
            files={"file": ("resume.txt", EXPERIENCED_RESUME.encode("utf-8"), "text/plain")},
        )

    assert res.status_code == 200
    body = res.json()
    assert "Resume extraction succeeded via Groq" in caplog.text
    assert "target_role" in body
    assert body["target_role"] is None
    assert len(body["interview_questions"]) == 5


def test_upload_resume_empty_target_role_ignores_groq_inferred_role_returns_null(monkeypatch, caplog):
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

    with caplog.at_level(logging.INFO, logger=gre.logger.name):
        res = client.post(
            "/interview/upload-resume",
            files={"file": ("resume.txt", EXPERIENCED_RESUME.encode("utf-8"), "text/plain")},
            data={"target_role": "   "},
        )

    assert res.status_code == 200
    body = res.json()
    assert "Resume extraction succeeded via Groq" in caplog.text
    assert "target_role" in body
    assert body["target_role"] is None
    assert len(body["interview_questions"]) == 5


def test_upload_resume_user_target_role_overrides_groq_inferred_role(monkeypatch, caplog):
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

    with caplog.at_level(logging.INFO, logger=gre.logger.name):
        res = client.post(
            "/interview/upload-resume",
            files={"file": ("resume.txt", EXPERIENCED_RESUME.encode("utf-8"), "text/plain")},
            data={"target_role": "ML Engineer"},
        )

    assert res.status_code == 200
    body = res.json()
    assert "Resume extraction succeeded via Groq" in caplog.text
    assert "target_role" in body
    assert body["target_role"] == "ML Engineer"
    assert len(body["interview_questions"]) == 5


_DUMMY_GROQ_ERR = groq.APIConnectionError(
    request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
)


def test_fallback_explicit_target_role_overrides_resume_role(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _make_failing_async_groq(_DUMMY_GROQ_ERR))

    res = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", EXPERIENCED_RESUME.encode("utf-8"), "text/plain")},
        data={"target_role": "  ML Engineer  "},
    )

    assert res.status_code == 200
    body = res.json()
    assert "target_role" in body
    assert body["target_role"] == "ML Engineer"
    assert len(body["interview_questions"]) == 5
    assert body["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert body["interview_questions"][4]["question"] == gre.FALLBACK_Q5_ROLE_FIT_TEXT


def test_fallback_empty_target_role_without_resume_role_returns_null(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _make_failing_async_groq(_DUMMY_GROQ_ERR))

    res = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", STUDENT_RESUME.encode("utf-8"), "text/plain")},
        data={"target_role": "   "},
    )

    assert res.status_code == 200
    body = res.json()
    assert "target_role" in body
    assert body["target_role"] is None
    assert len(body["interview_questions"]) == 5
    assert body["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert body["interview_questions"][4]["question"] in gre.FALLBACK_Q5_SITUATIONAL_BANK


def test_fallback_empty_target_role_ignores_resume_job_title_returns_null(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _make_failing_async_groq(_DUMMY_GROQ_ERR))

    res = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", EXPERIENCED_RESUME.encode("utf-8"), "text/plain")},
    )

    assert res.status_code == 200
    body = res.json()
    assert "target_role" in body
    assert body["target_role"] is None
    assert len(body["interview_questions"]) == 5
    assert body["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert body["interview_questions"][4]["question"] in gre.FALLBACK_Q5_SITUATIONAL_BANK


def test_single_groq_http_attempt_no_retries_and_lazy_fallback(monkeypatch):
    init_kwargs: list[dict] = []
    create_calls: list[dict] = []
    fallback_calls: list[str] = []

    class _TrackingCompletions:
        async def create(self, **kwargs):
            create_calls.append(kwargs)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="stop",
                        message=SimpleNamespace(content=json.dumps(_base_groq_payload())),
                    )
                ]
            )

    class _TrackingAsyncGroq:
        def __init__(self, *args, **kwargs):
            init_kwargs.append(kwargs)
            self.chat = SimpleNamespace(completions=_TrackingCompletions())

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    orig_fallback = gre._build_local_fallback_output

    def _spy_fallback(text, **kwargs):
        fallback_calls.append(text)
        return orig_fallback(text, **kwargs)

    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _TrackingAsyncGroq)
    monkeypatch.setattr(gre, "_build_local_fallback_output", _spy_fallback)

    res = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", STUDENT_RESUME.encode("utf-8"), "text/plain")},
        data={"target_role": "Backend Engineer"},
    )

    assert res.status_code == 200
    assert len(init_kwargs) == 1
    assert init_kwargs[0]["max_retries"] == 0
    assert len(create_calls) == 1
    assert fallback_calls == []


def test_failed_and_invalid_groq_responses_make_only_one_http_attempt(monkeypatch):
    for outcome in (_DUMMY_GROQ_ERR, "{not-json"):
        init_kwargs: list[dict] = []
        create_calls: list[dict] = []

        class _FailOrInvalidCompletions:
            async def create(self, **kwargs):
                create_calls.append(kwargs)
                if isinstance(outcome, Exception):
                    raise outcome
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            finish_reason="stop",
                            message=SimpleNamespace(content=outcome),
                        )
                    ]
                )

        class _FailOrInvalidAsyncGroq:
            def __init__(self, *args, **kwargs):
                init_kwargs.append(kwargs)
                self.chat = SimpleNamespace(completions=_FailOrInvalidCompletions())

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

        monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
        monkeypatch.setattr(gre, "AsyncGroq", _FailOrInvalidAsyncGroq)

        res = client.post(
            "/interview/upload-resume",
            files={"file": ("resume.txt", STUDENT_RESUME.encode("utf-8"), "text/plain")},
            data={"target_role": "Backend Engineer"},
        )

        assert res.status_code == 200
        assert len(init_kwargs) == 1
        assert init_kwargs[0]["max_retries"] == 0
        assert len(create_calls) == 1
        body = res.json()
        assert body["target_role"] == "Backend Engineer"
        assert len(body["interview_questions"]) == 5
        assert body["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
        assert body["interview_questions"][4]["question"] == gre.FALLBACK_Q5_ROLE_FIT_TEXT
