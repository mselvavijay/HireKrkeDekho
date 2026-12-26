import asyncio
import json
import logging
from datetime import datetime
from types import SimpleNamespace

import groq
import httpx

from services import groq_resume_extractor as gre


_DUMMY_REQUEST = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")


def _make_429_async_groq(calls: list[dict]):
    err = groq.APIStatusError(
        "Rate limit exceeded",
        response=httpx.Response(429, request=_DUMMY_REQUEST),
        body=None,
    )

    class _FakeCompletions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            raise err

    class _FakeAsyncGroq:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=_FakeCompletions())

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    return _FakeAsyncGroq


def _flattened_skills(result: dict) -> list[str]:
    skills = result["skills"]
    return (
        skills["programming_languages"]
        + skills["frameworks"]
        + skills["tools_and_libraries"]
        + skills["concepts"]
    )


def test_scenario_a_student_with_internship_and_leadership_fallback(monkeypatch):
    future_year = datetime.now().year + 1
    resume = (
        "Example Student\n"
        "student@example.com\n\n"
        "EDUCATION\n"
        f"B.E. CSE, VIT Bhopal, {future_year}\n\n"
        "SKILLS\n"
        "JavaScript, React\n\n"
        "EXPERIENCE\n"
        "Example Web Studio\n"
        "Web Development Intern\n"
        f"May {datetime.now().year} - Aug {datetime.now().year}\n"
        "- Built responsive frontend components using React.\n\n"
        "PROJECTS\n"
        "Campus Portal\n"
        "Built a student portal using JavaScript and React.\n\n"
        "Leadership & Achievements\n"
        "PR Team Member | Blockchain Club | VIT Bhopal | Jan 2025 - Dec 2025\n"
        "- Coordinated campus technical workshops.\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_429_async_groq(calls))

    result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert len(calls) == 1
    assert result["status"] == "valid"
    assert result["candidate_category"] == "Internship Experienced"
    assert result["interview_context"]["experience_level"] == "Entry Level"
    assert not gre._has_verified_experience(result["experience"])

    roles = [rec.get("role") for rec in result["experience"]]
    companies = [rec.get("company") for rec in result["experience"]]
    assert "PR Team Member" not in roles
    assert "Blockchain Club" not in companies

    assert len(result["projects"]) == 1
    assert result["projects"][0]["name"] == "Campus Portal"

    all_skills = _flattened_skills(result)
    assert all_skills.count("JavaScript") == 1
    assert all_skills.count("React") == 1


def test_scenario_b_experienced_candidate_and_skill_deduplication_fallback(monkeypatch):
    past_year = datetime.now().year - 3
    resume = (
        "Example Engineer\n"
        "engineer@example.com\n\n"
        "EDUCATION\n"
        f"B.Tech CSE, Example University, {past_year}\n\n"
        "SKILLS\n"
        "Python, PostgreSQL\n\n"
        "EXPERIENCE\n"
        "Example Corp\n"
        "Software Engineer\n"
        f"Jul {past_year} - Present\n"
        "- Built backend microservices in Python.\n\n"
        "PROJECTS\n"
        "Order Service\n"
        "Technologies: Python, Docker, PostgreSQL\n"
        "- Containerized API services with Docker and PostgreSQL.\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_429_async_groq(calls))

    result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert len(calls) == 1
    assert result["status"] == "valid"
    assert result["candidate_category"] == "Experienced"
    assert result["interview_context"]["experience_level"] == "Mid Level"
    assert len(result["experience"]) == 1
    assert result["experience"][0]["company"] == "Example Corp"
    assert result["experience"][0]["role"] == "Software Engineer"

    all_skills = _flattened_skills(result)
    assert all_skills.count("Python") == 1
    assert all_skills.count("PostgreSQL") == 1
    assert "Docker" in all_skills
    assert set(result["interview_context"]["strongest_skills"]).issubset(set(all_skills))


def test_scenario_c_project_metadata_aliases_domains_and_pii_masking_fallback(monkeypatch):
    future_year = datetime.now().year + 1
    resume = (
        "Example Candidate\n"
        "candidate@example.com | +91 98765 43210\n\n"
        "EDUCATION\n"
        f"B.Tech CSE, VIT Bhopal, {future_year}\n\n"
        "SKILLS\n"
        "NLP, Python\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Legal document question-answering system\n"
        "Jan 2025 - Mar 2025\n"
        "Domain: NLP\n"
        "GitHub Repository: https://github.com/example/reviewlens\n"
        "Technologies Used: Python, T5, BERT\n"
        "- Built a Natural Language Processing pipeline for legal QA.\n"
        "- Achieved 91.6% accuracy.\n\n"
        "ACHIEVEMENTS\n"
        "- Winner, Codeverse Hackathon 2025 (Top 10 Finalist).\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_429_async_groq(calls))

    result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert len(calls) == 1
    outgoing_text = json.dumps(calls[0]["messages"], ensure_ascii=False)
    for sensitive in ("Example Candidate", "candidate@example.com", "+91 98765 43210"):
        assert sensitive not in outgoing_text

    assert result["status"] == "valid"
    assert len(result["projects"]) == 1
    proj = result["projects"][0]
    assert proj["name"] == "ReviewLens AI"
    assert "domain" not in proj
    assert "T5" in proj["technologies"]
    assert "BERT" in proj["technologies"]
    assert any("91.6%" in m for m in proj["metrics"])

    concepts = result["skills"]["concepts"]
    assert "Natural Language Processing (NLP)" in concepts
    assert "NLP" not in concepts
    assert "Natural Language Processing" not in concepts
    assert "T5" in concepts
    assert "BERT" in concepts

    ic = result["interview_context"]
    assert ic["primary_domains"] == ["Natural Language Processing (NLP)"]
    assert "NLP" in ic["interview_focus"]
    assert "Python" in ic["interview_focus"]
    assert "Winner, Codeverse Hackathon 2025 (Top 10 Finalist)." in result["achievements"]


def test_fallback_sanitizes_pii_in_experience_projects_and_achievements(monkeypatch):
    future_year = datetime.now().year + 1
    resume = (
        "Example User\n"
        "example@example.com | +91 98765 43210\n\n"
        "EDUCATION\n"
        f"B.Tech CSE, VIT Bhopal, {future_year}\n\n"
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "EXPERIENCE\n"
        "Example Corp\n"
        "Software Engineer Intern\n"
        f"May {datetime.now().year} - Aug {datetime.now().year}\n"
        "- Built REST APIs with Example User; contact example@example.com or +91 98765 43210.\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Technologies Used: Python, FastAPI\n"
        "- Built by Example User (example@example.com, +91 98765 43210) with FastAPI.\n"
        "- Achieved 91.6% accuracy reported to example@example.com and +91 98765 43210 by Example User.\n\n"
        "ACHIEVEMENTS\n"
        "- Awarded to Example User (DOB: 15/08/2003, example@example.com, +91 98765 43210) at Codeverse Hackathon.\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_429_async_groq(calls))

    result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert len(calls) == 1
    exp_resps = " ".join(result["experience"][0]["responsibilities"])
    exp_metrics = " ".join(result["experience"][0]["metrics"])
    proj_contribs = " ".join(result["projects"][0]["contributions"])
    proj_metrics = " ".join(result["projects"][0]["metrics"])
    ach_text = " ".join(result["achievements"])

    for sensitive in ("Example User", "example@example.com", "+91 98765 43210"):
        assert sensitive not in exp_resps
        assert sensitive not in exp_metrics
        assert sensitive not in proj_contribs
        assert sensitive not in proj_metrics
        assert sensitive not in ach_text
    assert "15/08/2003" not in ach_text

    assert "Built REST APIs" in exp_resps
    assert result["projects"][0]["name"] == "ReviewLens AI"
    assert "FastAPI" in proj_contribs
    assert "91.6%" in proj_metrics
    assert "Codeverse Hackathon" in ach_text


def test_fallback_wholly_redacted_company_and_role_become_none():
    assert gre._sanitize_fallback_entity("Example User", ["Example User"]) is None
    assert gre._sanitize_fallback_entity("example@example.com", []) is None
    assert gre._sanitize_fallback_entity("Example Corp", ["Example User"]) == "Example Corp"

    data = {
        "status": "valid",
        "candidate_category": "Experienced",
        "graduation_year": 2027,
        "skills": {
            "programming_languages": ["Python"],
            "frameworks": [],
            "tools_and_libraries": [],
            "concepts": [],
        },
        "experience": [
            {
                "company": gre._sanitize_fallback_entity("Example User", ["Example User"]),
                "role": gre._sanitize_fallback_entity("+91 98765 43210", []),
                "duration": "Jan 2025 - Dec 2025",
                "responsibilities": ["Built backend APIs."],
                "technologies": ["Python"],
                "metrics": [],
            }
        ],
        "projects": [],
        "achievements": [],
        "interview_context": {
            "experience_level": "Unknown",
            "primary_domains": [],
            "strongest_skills": ["Python"],
            "interview_focus": ["Python"],
        },
    }
    processed = gre._apply_post_processing(data, "")
    assert processed["experience"][0]["company"] is None
    assert processed["experience"][0]["role"] is None
    assert processed["candidate_category"] == "Fresher"


def test_fallback_on_api_error_is_sanitized_and_pii_block_raises_422(monkeypatch, caplog):
    from fastapi.testclient import TestClient
    from app import app

    future_year = datetime.now().year + 1
    resume = (
        "Example User\n"
        "example@example.com | +91 98765 43210\n\n"
        "EDUCATION\n"
        f"B.Tech CSE, VIT Bhopal, {future_year}\n\n"
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "- Built by Example User, contact example@example.com or +91 98765 43210.\n\n"
        "ACHIEVEMENTS\n"
        "- Winner, Codeverse Hackathon awarded to Example User (DOB: 15/08/2003).\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_429_async_groq(calls))

    # 1. Recoverable 429 API error returns sanitized fallback.
    result = asyncio.run(gre.analyze_resume_with_groq(resume))
    assert len(calls) == 1
    blob = json.dumps(result, ensure_ascii=False)
    for sensitive in ("Example User", "example@example.com", "+91 98765 43210", "15/08/2003"):
        assert sensitive not in blob
    assert result["projects"][0]["name"] == "ReviewLens AI"
    assert any("Codeverse Hackathon" in item for item in result["achievements"])

    # 2. PII security violation blocks Groq and returns HTTP 422 without exposing PII.
    calls.clear()
    monkeypatch.setattr(gre, "_mask_pii_before_groq", lambda text: (text, []))
    client = TestClient(app)
    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        res_422 = client.post(
            "/interview/upload-resume",
            files={"file": ("resume.txt", resume.encode("utf-8"), "text/plain")},
        )
    assert res_422.status_code == 422
    assert calls == []
    for sensitive in ("Example User", "example@example.com", "+91 98765 43210", "15/08/2003"):
        assert sensitive not in res_422.text
        assert sensitive not in caplog.text

    # 3. Empty text after privacy filtering returns HTTP 422.
    monkeypatch.setattr(gre, "_mask_pii_before_groq", lambda text: ("", ["header/contact block"]))
    res_empty = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", resume.encode("utf-8"), "text/plain")},
    )
    assert res_empty.status_code == 422
    assert calls == []

    # 4. Unexpected programming error returns HTTP 502 with generic detail.
    monkeypatch.undo()
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "_mask_pii_before_groq", lambda text: (_ for _ in ()).throw(RuntimeError("internal bug")))
    res_502 = client.post(
        "/interview/upload-resume",
        files={"file": ("resume.txt", resume.encode("utf-8"), "text/plain")},
    )
    assert res_502.status_code == 502
    assert res_502.json()["detail"] == "Resume extraction failed. Please try again."


def test_sanitize_fallback_entity_preserves_ordinary_label_words():
    assert gre._sanitize_fallback_entity("City", []) == "City"
    assert gre._sanitize_fallback_entity("Email", []) == "Email"
    assert gre._sanitize_fallback_entity("Portfolio", []) == "Portfolio"
    assert gre._sanitize_fallback_entity("[REDACTED]", []) is None
    assert (
        gre._sanitize_fallback_entity("Example Corp - Example User", ["Example User"])
        == "Example Corp - [REDACTED]"
    )


def test_fallback_preserves_target_role_without_altering_evidence(monkeypatch):
    resume = (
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
    monkeypatch.setattr(gre, "AsyncGroq", _make_429_async_groq(calls))

    result = asyncio.run(
        gre.analyze_resume_with_groq(resume, target_role="  Kubernetes Architect  ")
    )

    assert len(calls) == 1
    assert result["target_role"] == "Kubernetes Architect"
    assert "Kubernetes" not in _flattened_skills(result)
    assert result["experience"] == []
