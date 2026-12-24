import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from services import groq_resume_extractor as gre


def _valid_groq_json() -> str:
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
                    "question": "Tell me about your background and interest in backend development.",
                    "evaluation_focus": "Background and career direction.",
                },
                {
                    "slot": 2,
                    "category": "Core Competence",
                    "question": "How do you use Python and FastAPI to design REST APIs?",
                    "evaluation_focus": "Core language and framework fundamentals.",
                },
                {
                    "slot": 3,
                    "category": "Applied Proof",
                    "question": "Walk me through your implementation of ReviewLens AI.",
                    "evaluation_focus": "Project contribution and design choices.",
                },
                {
                    "slot": 4,
                    "category": "Critical Thinking / Problem Solving",
                    "question": "How would you troubleshoot failing requests in a backend API service?",
                    "evaluation_focus": "Practical debugging approach.",
                },
                {
                    "slot": 5,
                    "category": "Role Fit & Bar-Raiser",
                    "question": "How do you stay adaptable when requirements change during a project?",
                    "evaluation_focus": "Ownership and adaptability.",
                },
            ],
        }
    )


def _make_fake_async_groq(calls: list[dict]):
    class _FakeCompletions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="stop",
                        message=SimpleNamespace(content=_valid_groq_json()),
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


def test_location_redaction_preserves_institution_city_and_avoids_false_block():
    text = (
        "SUMMARY\n"
        "Location: Hyderabad\n"
        "EDUCATION\n"
        "Example University, Hyderabad\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Location: [REDACTED]" in masked
    assert "Example University, Hyderabad" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": "Location: Hyderabad"}, pii_vals)


@pytest.mark.parametrize(
    "ip_addr",
    ["127.0.0.1", "10.0.0.1", "192.168.1.1", "0.0.0.0", "8.8.8.8", "203.0.114.5"],
)
def test_ipv4_technical_examples_are_preserved_without_pii_block(ip_addr):
    text = f"PROJECTS\nConfigured proxy endpoint {ip_addr} for local testing.\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert ip_addr in masked
    assert ip_addr not in pii_vals
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


@pytest.mark.parametrize(
    "header",
    [
        "Example User\nexample@example.com\n",
        "CURRICULUM VITAE\nExample User\nexample@example.com\n",
        "RESUME\nexample@example.com\n+91 98765 43210\nhttps://github.com/example_user\nExample User\n",
    ],
)
def test_bare_candidate_name_in_first_five_header_lines_is_masked(header):
    text = (
        f"{header}\n"
        "SUMMARY\n"
        "Awarded to Example User at Codeverse Hackathon.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" in pii_vals
    assert "Example User" not in masked
    assert "Awarded to [REDACTED] at Codeverse Hackathon." in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_body_name_not_inferred_and_headings_companies_institutions_preserved():
    text = (
        "Technical Skills\n"
        "Python, FastAPI\n\n"
        "Work Experience\n"
        "HireKrkeDekho\n\n"
        "Academic Details\n"
        "VIT Bhopal\n"
        "Example University, Hyderabad\n\n"
        "Positions of Responsibility\n"
        "Worked with Example Partner on ReviewLens AI.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert pii_vals == []
    for preserved in (
        "Technical Skills",
        "Work Experience",
        "HireKrkeDekho",
        "Academic Details",
        "VIT Bhopal",
        "Example University, Hyderabad",
        "Positions of Responsibility",
        "Example Partner",
        "ReviewLens AI",
    ):
        assert preserved in masked


def test_explicit_name_and_candidate_labels_do_not_consume_next_line():
    text = (
        "SUMMARY\n"
        "Name: Example User\n"
        "Built ReviewLens AI\n"
        "Candidate: Another Person\n"
        "Built Pokeblock Quest\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" in pii_vals
    assert "Another Person" in pii_vals
    assert "Name: [REDACTED]\nBuilt ReviewLens AI" in masked
    assert "Candidate: [REDACTED]\nBuilt Pokeblock Quest" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_social_contact_redaction_and_date_version_preservation():
    text = (
        "SUMMARY\n"
        "Email: example.user+tag@example.com\n"
        "in.linkedin.com/in/example-user\n"
        "https://github.com/example_user\n"
        "GitHub: example_user\n"
        "LinkedIn: @example_user\n"
        "(555) 123-4567\n"
        "+91 98765 43210\n"
        "EXPERIENCE\n"
        "2025-2026\n"
        "Dec 2026 – Present\n"
        "Version 2.8.1\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    for sensitive in (
        "example.user+tag@example.com",
        "in.linkedin.com/in/example-user",
        "https://github.com/example_user",
        "example_user",
        "@example_user",
        "(555) 123-4567",
        "+91 98765 43210",
    ):
        assert sensitive not in masked
    assert "2025-2026" in masked
    assert "Dec 2026 – Present" in masked
    assert "Version 2.8.1" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_fail_closed_guard_blocks_unredacted_pii_and_allows_clean_payload(monkeypatch, caplog):
    resume = (
        "CURRICULUM VITAE\n"
        "Example User\n"
        "example@example.com\n\n"
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n"
        "Example University, Hyderabad\n\n"
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built service on 127.0.0.1 in 2025-2026.\n"
    )

    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(calls))

    result = asyncio.run(gre.analyze_resume_with_groq(resume))
    assert len(calls) == 1
    assert result["projects"][0]["name"] == "ReviewLens AI"

    # Bypass redaction to verify _payload_contains_pii() remains fail-closed.
    calls.clear()
    monkeypatch.setattr(gre, "_mask_pii_before_groq", lambda text: (text, []))
    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        blocked_result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert calls == []
    assert blocked_result["status"] == "valid"
    assert "groq_called=false" in caplog.text
    assert "failure_category=pii_block" in caplog.text


def test_fail_closed_guard_blocks_post_heading_contact_anchored_name(monkeypatch, caplog):
    resume = (
        "SUMMARY\n"
        "Backend developer building Python APIs.\n"
        "Example User\n"
        "example@example.com\n\n"
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built service with Python and FastAPI.\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(calls))
    monkeypatch.setattr(
        gre,
        "_mask_pii_before_groq",
        lambda text: ("SUMMARY\nBackend developer.\nexample user\n", []),
    )

    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        blocked_result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert calls == []
    assert blocked_result["status"] == "valid"
    assert "groq_called=false" in caplog.text
    assert "failure_category=pii_block" in caplog.text


def test_fail_closed_guard_blocks_case_variant_name_before_api_call(monkeypatch, caplog):
    resume = (
        "CURRICULUM VITAE\n"
        "Example User\n"
        "example@example.com\n\n"
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built service with Python and FastAPI.\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(calls))
    monkeypatch.setattr(
        gre,
        "_mask_pii_before_groq",
        lambda text: ("EDUCATION\nB.Tech CSE\nexample user\n", []),
    )

    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        blocked_result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert calls == []
    assert blocked_result["status"] == "valid"
    assert "groq_called=false" in caplog.text
    assert "failure_category=pii_block" in caplog.text


def test_long_numeric_metrics_preserved_and_phone_numbers_still_redacted():
    text = (
        "PROJECTS\n"
        "Revenue increased by 125000000\n"
        "2025-2026\n"
        "Version 2.8.1\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Revenue increased by 125000000" in masked
    assert "2025-2026" in masked
    assert "Version 2.8.1" in masked
    assert "125000000" not in pii_vals
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)

    for phone in ("987654321012", "1234567890", "+91 98765 43210"):
        phone_text = f"SUMMARY\n{phone}\n"
        _, phone_pii = gre.mask_pii(phone_text)
        phone_masked, _ = gre._mask_pii_before_groq(phone_text)
        assert phone in phone_pii
        assert phone not in phone_masked
        assert not gre._payload_contains_pii({"text": phone_masked}, phone_pii)
        assert gre._payload_contains_pii({"text": phone}, phone_pii)


def test_long_id_mask_regex_removed():
    assert not hasattr(gre, "_LONG_ID_MASK_RE")

