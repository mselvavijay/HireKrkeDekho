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


def test_location_redaction_preserves_institution_city_and_blocks_repeated_value():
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
    assert "Hyderabad" in pii_vals
    assert gre._payload_contains_pii({"text": masked}, pii_vals)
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
        with pytest.raises(gre.PiiSecurityError):
            asyncio.run(gre.analyze_resume_with_groq(resume))

    assert calls == []
    assert "outcome=rejected" in caplog.text
    assert "groq_called=false" in caplog.text
    assert "failure_category=pii_block" in caplog.text
    assert "Example User" not in caplog.text
    assert "example@example.com" not in caplog.text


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
        with pytest.raises(gre.PiiSecurityError):
            asyncio.run(gre.analyze_resume_with_groq(resume))

    assert calls == []
    assert "outcome=rejected" in caplog.text
    assert "groq_called=false" in caplog.text
    assert "failure_category=pii_block" in caplog.text
    assert "Example User" not in caplog.text
    assert "example@example.com" not in caplog.text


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
        with pytest.raises(gre.PiiSecurityError):
            asyncio.run(gre.analyze_resume_with_groq(resume))

    assert calls == []
    assert "outcome=rejected" in caplog.text
    assert "groq_called=false" in caplog.text
    assert "failure_category=pii_block" in caplog.text
    assert "Example User" not in caplog.text
    assert "example@example.com" not in caplog.text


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


def test_labelled_pii_stores_value_without_label_and_detects_unlabelled_repeats():
    text = (
        "SUMMARY\n"
        "DOB: 15/08/2003\n"
        "PAN: ABCDE1234F\n"
        "Student ID: STU-9988\n"
        "Address: 123 Oak Lane, Sector 5\n"
        "Location: ExampleCity\n"
    )
    masked, pii_vals = gre.mask_pii(text)

    assert "15/08/2003" in pii_vals
    assert "DOB: 15/08/2003" not in pii_vals
    assert "ABCDE1234F" in pii_vals
    assert "PAN: ABCDE1234F" not in pii_vals
    assert "STU-9988" in pii_vals
    assert "Student ID: STU-9988" not in pii_vals
    assert "123 Oak Lane, Sector 5" in pii_vals
    assert "Address: 123 Oak Lane, Sector 5" not in pii_vals
    assert "ExampleCity" in pii_vals
    assert "Location: ExampleCity" not in pii_vals

    assert "DOB: PII_ID_" in masked
    assert "PAN: PII_ID_" in masked
    assert "Student ID: PII_ID_" in masked
    assert "Address: PII_ADDRESS_" in masked
    assert "Location: PII_ADDRESS_" in masked

    assert gre._payload_contains_pii({"text": "Born on 15/08/2003"}, pii_vals)
    assert gre._payload_contains_pii({"text": "ID ABCDE1234F"}, pii_vals)
    assert gre._payload_contains_pii({"text": "Code STU-9988"}, pii_vals)
    assert gre._payload_contains_pii({"text": "Lives at 123 Oak Lane, Sector 5"}, pii_vals)
    assert gre._payload_contains_pii({"text": "Based in ExampleCity"}, pii_vals)


def test_mask_pii_and_before_groq_consistency_for_emails_urls_handles_and_placeholders(monkeypatch):
    text = (
        "SUMMARY\n"
        "Reach me at dev.user@example.org or www.example-portfolio.dev/work\n"
        "LinkedIn: https://linkedin.com/in/example-dev\n"
        "GitHub: github.com/example-dev\n"
        "LinkedIn: @example_handle\n"
        "GitHub: @gh_handle\n"
        "DOB: 15/08/2003\n"
        "Born on 15/08/2003\n\n"
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI\n"
    )
    masked, pii_vals = gre.mask_pii(text)
    groq_masked, _ = gre._mask_pii_before_groq(text)

    assert "dev.user@example.org" in pii_vals
    assert "www.example-portfolio.dev/work" in pii_vals
    assert "https://linkedin.com/in/example-dev" in pii_vals
    assert "github.com/example-dev" in pii_vals
    assert "@example_handle" in pii_vals
    assert "@gh_handle" in pii_vals
    assert "15/08/2003" in pii_vals

    # Generated placeholders must never be recorded as PII values.
    assert not any(gre._PII_PLACEHOLDER_RE.fullmatch(val) for val in pii_vals)
    assert "PII_URL_" not in pii_vals

    # Masked text sent to Groq still contains the unlabelled repeat "15/08/2003",
    # so _payload_contains_pii() catches it and blocks the request.
    assert gre._payload_contains_pii({"text": groq_masked}, pii_vals)
    assert gre._payload_contains_pii({"text": masked}, pii_vals)

    clean_text = "\n".join(line for line in text.splitlines() if line != "Born on 15/08/2003")
    clean_masked, clean_pii = gre.mask_pii(clean_text)
    clean_groq_masked, _ = gre._mask_pii_before_groq(clean_text)
    assert not gre._payload_contains_pii({"text": clean_groq_masked}, clean_pii)
    assert not gre._payload_contains_pii({"text": clean_masked}, clean_pii)

    # Any unmasked detected value in an outgoing payload is blocked with PiiSecurityError.
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(calls))
    monkeypatch.setattr(
        gre,
        "_mask_pii_before_groq",
        lambda raw: ("SUMMARY\nGitHub: github.com/example-dev\n", []),
    )
    with pytest.raises(gre.PiiSecurityError):
        asyncio.run(gre.analyze_resume_with_groq(text))
    assert calls == []


def test_location_in_institution_system_prompt_word_and_target_role_do_not_false_block(monkeypatch):
    resume = (
        "SUMMARY\n"
        "Location: Hyderabad\n"
        "Student ID: slot\n\n"
        "EDUCATION\n"
        "B.Tech CSE, Example University, Hyderabad, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built with Python and FastAPI.\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(calls))

    result = asyncio.run(
        gre.analyze_resume_with_groq(resume, target_role="Hyderabad Backend Engineer")
    )

    assert len(calls) == 1
    assert result["status"] == "valid"
    assert result["target_role"] == "Hyderabad Backend Engineer"
    assert result["projects"][0]["name"] == "ReviewLens AI"

    # Genuinely unmasked location or ID on a non-institution line must still raise PiiSecurityError.
    calls.clear()
    monkeypatch.setattr(
        gre,
        "_mask_pii_before_groq",
        lambda raw: ("SUMMARY\nLocation: Hyderabad\nEDUCATION\nB.Tech CSE\n", []),
    )
    with pytest.raises(gre.PiiSecurityError):
        asyncio.run(gre.analyze_resume_with_groq(resume))
    assert calls == []


def test_location_in_experience_company_not_false_blocked_while_unmasked_summary_blocked(monkeypatch):
    resume = (
        "Example User\n"
        "example@example.com\n"
        "Location: Bangalore\n\n"
        "EXPERIENCE\n"
        "Software Engineer, Acme Corp, Bangalore\n"
        "Jan 2022 - Present\n"
        "- Built backend APIs with Python and FastAPI.\n\n"
        "SKILLS\n"
        "Python, FastAPI\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(calls))

    result = asyncio.run(gre.analyze_resume_with_groq(resume))
    assert len(calls) == 1
    assert result["status"] == "valid"
    sent_prompt = calls[0]["messages"][1]["content"]
    assert "Example User" not in sent_prompt
    assert "example@example.com" not in sent_prompt
    assert "Acme Corp, Bangalore" in sent_prompt

    # Unmasked bare location in SUMMARY (not an employer or institution line) must still be blocked.
    assert gre._outgoing_resume_has_pii(
        "SUMMARY\nBased in Bangalore\n",
        ["Bangalore"],
        {"bangalore"},
    )
    # Explicit Location: label on any line must still be blocked if unmasked.
    assert gre._outgoing_resume_has_pii(
        "EXPERIENCE\nLocation: Bangalore\n",
        ["Bangalore"],
        {"bangalore"},
    )


def test_repeated_pii_already_masked_and_body_pii_single_pass(monkeypatch):
    text = (
        "Example User\n"
        "dev@example.com | +91 98765 43210\n"
        "123 Main Street\n"
        "LinkedIn: https://linkedin.com/in/example-user\n"
        "GitHub: https://github.com/example-user\n\n"
        "EXPERIENCE\n"
        "Backend Engineer, Acme Corp\n"
        "Jan 2023 - Present\n"
        "- Contact dev@example.com or +91 98765 43210 for escalations at 123 Main Street\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "- Built with Python and FastAPI; reach out at dev@example.com.\n"
    )

    typed_masked, typed_pii = gre.mask_pii(text)
    assert typed_masked.count("PII_EMAIL_1") == 3
    assert typed_masked.count("PII_PHONE_1") == 2
    assert typed_masked.count("PII_ADDRESS_1") == 2
    assert "dev@example.com" not in typed_masked
    assert "+91 98765 43210" not in typed_masked
    assert "123 Main Street" not in typed_masked
    assert "linkedin.com/in/example-user" not in typed_masked
    assert "github.com/example-user" not in typed_masked

    # Idempotency on already-masked content
    remasked_typed, remasked_pii = gre.mask_pii(typed_masked)
    assert remasked_typed == typed_masked
    assert remasked_pii == []

    groq_masked, _ = gre._mask_pii_before_groq(text)
    remasked_groq, remasked_log = gre._mask_pii_before_groq(groq_masked)
    assert "Acme Corp" in groq_masked
    assert "ReviewLens AI" in groq_masked
    assert not gre._payload_contains_pii({"text": groq_masked}, typed_pii)
    assert remasked_groq == groq_masked
    assert remasked_log == ["header/contact block"]

    # Verify analyze_resume_with_groq runs _mask_pii_core only once (no duplicate scan)
    core_calls = 0
    orig_core = gre._mask_pii_core

    def _counting_core(*args, **kwargs):
        nonlocal core_calls
        core_calls += 1
        return orig_core(*args, **kwargs)

    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(gre, "_mask_pii_core", _counting_core)
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq(calls))

    asyncio.run(gre.analyze_resume_with_groq(text))
    assert core_calls == 1
    assert len(calls) == 1


