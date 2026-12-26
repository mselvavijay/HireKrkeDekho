import asyncio
from datetime import datetime
import json
import logging
from types import SimpleNamespace

import pytest

from services import groq_resume_extractor as gre


def _make_questions(overrides: dict[int, dict] | None = None) -> list[dict]:
    defaults = [
        {
            "slot": 2,
            "category": gre.INTERVIEW_QUESTION_CATEGORIES[1],
            "question": "How have you applied Python and FastAPI to build APIs?",
            "evaluation_focus": "Core Python and FastAPI fundamentals.",
        },
        {
            "slot": 3,
            "category": gre.INTERVIEW_QUESTION_CATEGORIES[2],
            "question": "Walk me through the architecture and trade-offs of ReviewLens AI.",
            "evaluation_focus": "Applied technical depth and ownership.",
        },
        {
            "slot": 4,
            "category": gre.INTERVIEW_QUESTION_CATEGORIES[3],
            "question": "How would you debug a FastAPI endpoint experiencing high latency?",
            "evaluation_focus": "Structured debugging and problem solving.",
        },
        {
            "slot": 5,
            "category": gre.INTERVIEW_QUESTION_CATEGORIES[4],
            "question": "How do you respond to feedback when collaborating on a project?",
            "evaluation_focus": "Adaptability, ownership, and teamwork.",
        },
    ]
    if overrides:
        for slot, patch in overrides.items():
            defaults[slot - 2].update(patch)
    return defaults


def _make_analysis(
    *,
    category: str = "Fresher",
    experience: list[dict] | None = None,
    projects: list[dict] | None = None,
    graduation_year: int | None = 2027,
) -> dict:
    return {
        "status": "valid",
        "candidate_category": category,
        "graduation_year": graduation_year,
        "skills": {
            "programming_languages": ["Python"],
            "frameworks": ["FastAPI"],
            "tools_and_libraries": [],
            "concepts": ["REST APIs"],
        },
        "experience": experience if experience is not None else [],
        "projects": (
            projects
            if projects is not None
            else [
                {
                    "name": "ReviewLens AI",
                    "technologies": ["Python", "FastAPI"],
                    "contributions": ["Built review analysis API."],
                    "metrics": [],
                }
            ]
        ),
        "achievements": [],
        "interview_context": {
            "experience_level": "Entry Level" if category != "Experienced" else "Unknown",
            "primary_domains": [],
            "strongest_skills": ["Python", "FastAPI"],
            "interview_focus": ["Python", "FastAPI", "REST APIs"],
        },
    }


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


# --- A. Question structure and progression ---


def test_four_valid_groq_questions_accepted_in_exact_order():
    questions = _make_questions()
    validated, err = gre._validate_interview_questions(questions, _make_analysis(category="Fresher"))

    assert err is None
    assert len(validated) == 4
    assert [q["slot"] for q in validated] == [2, 3, 4, 5]
    assert tuple(q["category"] for q in validated) == gre.GROQ_INTERVIEW_QUESTION_CATEGORIES


@pytest.mark.parametrize(
    "bad_questions,expected_reason",
    [
        (_make_questions()[:-1], "expected_4_got_3"),
        (_make_questions({2: {"slot": 3}}), "slot_2_order_mismatch"),
        (_make_questions({2: {"slot": True}}), "slot_2_invalid_slot_type"),
        (_make_questions({2: {"category": "Warm-up"}}), "slot_2_category_mismatch"),
        (_make_questions({3: {"question": "   "}}), "slot_3_empty_question"),
        (_make_questions({4: {"evaluation_focus": ""}}), "slot_4_empty_evaluation_focus"),
        (_make_questions({5: {"extra_field": "unexpected"}}), "slot_5_schema_invalid"),
    ],
)
def test_invalid_question_structure_is_rejected(bad_questions, expected_reason):
    validated, err = gre._validate_interview_questions(
        bad_questions,
        _make_analysis(category="Fresher"),
    )

    assert validated == []
    assert err == expected_reason


# --- B. Candidate eligibility ---


@pytest.mark.parametrize(
    "duration",
    [
        "Jan 2023 - Dec 2024",  # 24 months (1-2 years)
        "Jan 2021 - Dec 2024",  # 48 months (3-4 years)
        "Jan 2020 - Dec 2024",  # 60 months (5-6 years)
        "Jan 2019 - Dec 2024",  # 72 months (boundary)
    ],
)
def test_experienced_candidate_up_to_72_months_receives_five_questions(duration):
    analysis = _make_analysis(
        category="Experienced",
        experience=[
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": duration,
                "responsibilities": ["Built APIs."],
                "technologies": ["Python"],
                "metrics": [],
            }
        ],
    )
    validated, err = gre._validate_interview_questions(_make_questions(), analysis)

    assert err is None
    assert len(validated) == 4


@pytest.mark.parametrize(
    "duration",
    [
        "Jan 2018 - Dec 2024",  # 84 months (> 72 months)
        "Jan 2019 - Jan 2025",  # 73 months (> 72 months)
        "7 years",
        None,
        "",
        "Recently",
    ],
)
def test_experienced_candidate_over_72_months_or_unreliable_duration_receives_empty_questions(duration):
    analysis = _make_analysis(
        category="Experienced",
        experience=[
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": duration,
                "responsibilities": ["Built APIs."],
                "technologies": ["Python"],
                "metrics": [],
            }
        ],
    )
    validated, err = gre._validate_interview_questions(_make_questions(), analysis)

    assert err is None
    assert validated == []


def test_fresher_rejects_duplicate_questions():
    dup_questions = _make_questions()
    dup_questions[2]["question"] = dup_questions[0]["question"]
    validated_dup, err_dup = gre._validate_interview_questions(
        dup_questions,
        _make_analysis(category="Fresher"),
    )
    assert validated_dup == []
    assert err_dup == "slot_4_duplicate_question"


@pytest.mark.parametrize("category", ["Fresher", "Internship Experienced"])
def test_fresher_and_internship_experienced_receive_five_questions(category):
    exp = (
        [
            {
                "company": "Example Studio",
                "role": "Software Engineer Intern",
                "duration": "May 2025 - Aug 2025",
                "responsibilities": ["Built FastAPI endpoints."],
                "technologies": ["FastAPI"],
                "metrics": [],
            }
        ]
        if category == "Internship Experienced"
        else []
    )
    validated, err = gre._validate_interview_questions(
        _make_questions(),
        _make_analysis(category=category, experience=exp),
    )

    assert err is None
    assert len(validated) == 4


def test_eligibility_uses_final_post_processed_category(monkeypatch):
    future_year = datetime.now().year + 2
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "EXPERIENCE\n"
        "Future Corp\n"
        "Software Engineer\n"
        f"Jan {future_year} - Dec {future_year}\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built with Python and FastAPI.\n"
    )
    analysis = _make_analysis(
        category="Experienced",
        experience=[
            {
                "company": "Future Corp",
                "role": "Software Engineer",
                "duration": f"Jan {future_year} - Dec {future_year}",
                "responsibilities": ["Built APIs."],
                "technologies": ["Python"],
                "metrics": [],
            }
        ],
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(
            json.dumps({"resume_analysis": analysis, "interview_questions": _make_questions()}),
            calls,
        ),
    )

    result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert len(calls) == 1
    assert result["experience"][0]["needs_review"] is True
    assert result["candidate_category"] == "Fresher"
    assert len(result["interview_questions"]) == 5
    assert result["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert [q["slot"] for q in result["interview_questions"]] == [1, 2, 3, 4, 5]


# --- C. Employment evidence safeguards ---


@pytest.mark.parametrize(
    "question,expected_reason",
    [
        ("Tell me about your internship.", "slot_3_unsupported_internship_reference"),
        ("What results did you achieve during your internship?", "slot_3_unsupported_internship_reference"),
        ("What did you do in your previous job?", "slot_3_unsupported_full_time_reference"),
        ("Describe your professional experience.", "slot_3_unsupported_full_time_reference"),
        ("How did you collaborate with your colleagues at work?", "slot_3_unsupported_full_time_reference"),
    ],
)
def test_fresher_rejects_unsupported_experience_references(question, expected_reason):
    questions = _make_questions({3: {"question": question}})
    validated, err = gre._validate_interview_questions(questions, _make_analysis(category="Fresher"))

    assert validated == []
    assert err == expected_reason


def test_internship_experienced_allows_verified_internship_and_rejects_full_time():
    analysis = _make_analysis(
        category="Internship Experienced",
        experience=[
            {
                "company": "Example Studio",
                "role": "Software Engineer Intern",
                "duration": "May 2025 - Aug 2025",
                "responsibilities": ["Built FastAPI endpoints."],
                "technologies": ["FastAPI"],
                "metrics": [],
            }
        ],
    )
    allowed_q = _make_questions({3: {"question": "Tell me about your internship deliverables at Example Studio."}})
    validated, err = gre._validate_interview_questions(allowed_q, analysis)
    assert err is None
    assert len(validated) == 4

    rejected_q = _make_questions({3: {"question": "What did you do in your previous job?"}})
    validated_ft, err_ft = gre._validate_interview_questions(rejected_q, analysis)
    assert validated_ft == []
    assert err_ft == "slot_3_unsupported_full_time_reference"


def test_ungrounded_employer_flagged_and_rejected_in_question():
    analysis = _make_analysis(
        category="Fresher",
        experience=[
            {
                "company": "Imaginary Corp",
                "role": "Software Engineer",
                "duration": "Jan 2024 - Dec 2024",
                "responsibilities": ["Built services."],
                "technologies": ["Python"],
                "metrics": [],
                "needs_review": True,
                "review_reason": "Employment employer is not grounded in resume text.",
            }
        ],
    )
    questions = _make_questions({3: {"question": "What did you build at imaginary corp?"}})
    validated, err = gre._validate_interview_questions(questions, analysis)

    assert validated == []
    assert err == "slot_3_unverified_employer_reference"


# --- D. Metric validation ---


@pytest.mark.parametrize(
    "bad_question",
    [
        "How did you improve performance by 40%?",
        "How did you achieve a 3x speedup in your API?",
        "How did you improve latency by 40x?",
    ],
)
def test_unsupported_or_unit_mismatched_metrics_rejected(bad_question):
    analysis = _make_analysis(
        category="Fresher",
        projects=[
            {
                "name": "ReviewLens AI",
                "technologies": ["Python", "FastAPI"],
                "contributions": ["Built API."],
                "metrics": ["40% faster"],
            }
        ],
    )
    if "40%" in bad_question:
        analysis["projects"][0]["metrics"] = []

    questions = _make_questions({3: {"question": bad_question}})
    validated, err = gre._validate_interview_questions(questions, analysis)

    assert validated == []
    assert err == "slot_3_unsupported_metric_reference"


def test_grounded_project_and_verified_experience_metrics_and_percent_normalization():
    analysis = _make_analysis(
        category="Internship Experienced",
        experience=[
            {
                "company": "Example Studio",
                "role": "Software Engineer Intern",
                "duration": "May 2025 - Aug 2025",
                "responsibilities": ["Improved query throughput."],
                "technologies": ["Python"],
                "metrics": ["3x faster queries"],
            }
        ],
        projects=[
            {
                "name": "ReviewLens AI",
                "technologies": ["Python", "FastAPI"],
                "contributions": ["Improved accuracy."],
                "metrics": ["91.6% accuracy"],
            }
        ],
    )
    questions = _make_questions(
        {
            2: {"question": "How did you achieve a 3x speedup during your internship?"},
            3: {"question": "How did you achieve 91.6 percent accuracy in ReviewLens AI?"},
        }
    )
    validated, err = gre._validate_interview_questions(questions, analysis)

    assert err is None
    assert len(validated) == 4


def test_coursework_cgpa_and_unrelated_numbers_do_not_validate_performance_metrics():
    resume_text = (
        "EDUCATION\n"
        "B.Tech CSE, CGPA 8.5, Scored 90% in coursework.\n"
        "Team of 5 members.\n"
    )
    analysis = _make_analysis(category="Fresher")
    questions = _make_questions({3: {"question": "How did you reduce latency by 90%?"}})

    validated, err = gre._validate_interview_questions(questions, analysis, cleaned_text=resume_text)

    assert validated == []
    assert err == "slot_3_unsupported_metric_reference"


def test_supported_metric_values_excludes_needs_review_experience():
    analysis = _make_analysis(
        category="Fresher",
        experience=[
            {
                "company": "Imaginary Corp",
                "role": "Software Engineer",
                "duration": "Jan 2024 - Dec 2024",
                "responsibilities": [],
                "technologies": [],
                "metrics": ["40% faster"],
                "needs_review": True,
                "review_reason": "Employment employer is not grounded in resume text.",
            }
        ],
    )
    assert gre._supported_metric_values(analysis) == set()


# --- E. Hypothetical clause handling ---


@pytest.mark.parametrize(
    "mixed_question",
    [
        "You improved latency by 40%, how would you scale it further?",
        "You improved latency by 40% in your project — how would you scale it further?",
    ],
)
def test_mixed_past_claim_and_hypothetical_clause_rejects_unsupported_metric(mixed_question):
    questions = _make_questions({4: {"question": mixed_question}})
    validated, err = gre._validate_interview_questions(questions, _make_analysis(category="Fresher"))

    assert validated == []
    assert err == "slot_4_unsupported_metric_reference"


@pytest.mark.parametrize(
    "hypothetical_question",
    [
        "Suppose with Python, FastAPI, and Redis, you improved accuracy by 50%?",
        "How would you improve performance by 40%?",
        "Suppose latency increases by 50%. How would you debug it?",
        "Imagine you were responsible for a service. How would you improve it?",
        "How would you collaborate with colleagues?",
    ],
)
def test_hypothetical_questions_are_preserved(hypothetical_question):
    questions = _make_questions({4: {"question": hypothetical_question}})
    validated, err = gre._validate_interview_questions(questions, _make_analysis(category="Fresher"))

    assert err is None
    assert len(validated) == 4


def test_clause_splitter_preserves_decimals_and_thousands_separators():
    clauses = [
        clause.strip()
        for clause in gre._QUESTION_CLAUSE_SPLIT_RE.split(
            "You improved accuracy to 91.6% across 1,000,000 records, how would you scale it?"
        )
        if clause.strip()
    ]
    assert len(clauses) == 2
    assert "91.6%" in clauses[0]
    assert "1,000,000" in clauses[0]
    assert clauses[1].lower().startswith("how would you")


# --- F. Independent question validation ---


def test_invalid_questions_preserve_valid_groq_extraction(monkeypatch, caplog):
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built with Python and FastAPI.\n"
    )
    analysis = _make_analysis(category="Fresher")
    analysis["graduation_year"] = 2027
    analysis["achievements"] = ["Groq-only extraction marker"]
    invalid_questions = _make_questions()[:-1]
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(
            json.dumps({"resume_analysis": analysis, "interview_questions": invalid_questions}),
            calls,
        ),
    )

    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert len(calls) == 1
    assert result["status"] == "valid"
    assert result["graduation_year"] == 2027
    assert result["projects"][0]["name"] == "ReviewLens AI"
    assert result["achievements"] == ["Groq-only extraction marker"]
    assert len(result["interview_questions"]) == 5
    assert result["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert result["interview_questions"][1]["question"] == gre.FALLBACK_Q2_PROJECT_TEXT
    assert result["interview_questions"][2]["question"] == gre.FALLBACK_Q3_CONTRIBUTION_TEXT
    assert result["interview_questions"][3]["question"] in gre.FALLBACK_Q4_BEHAVIOURAL_BANK
    assert result["interview_questions"][4]["question"] in gre.FALLBACK_Q5_SITUATIONAL_BANK
    assert "stage=interview_questions outcome=dropped" in caplog.text
    assert "expected_4_got_3" in caplog.text
    assert "outcome=fallback" not in caplog.text
    assert "failure_category=" not in caplog.text


# --- G. Combined response and fallback ---


def test_successful_combined_response_makes_single_call_and_flattens_output(monkeypatch):
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2027\n\n"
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
        _make_fake_async_groq(
            json.dumps(
                {
                    "resume_analysis": _make_analysis(category="Fresher"),
                    "interview_questions": _make_questions(),
                }
            ),
            calls,
        ),
    )

    result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert len(calls) == 1
    assert "resume_analysis" not in result
    assert result["status"] == "valid"
    assert result["question_generation_source"] == "groq"
    assert len(result["interview_questions"]) == 5
    assert result["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert [q["slot"] for q in result["interview_questions"]] == [1, 2, 3, 4, 5]
    assert result["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert [q["slot"] for q in result["interview_questions"]] == [1, 2, 3, 4, 5]
    assert result["interview_questions"][1:] == _make_questions()
    sent_system_prompt = calls[0]["messages"][0]["content"]
    sent_user_prompt = calls[0]["messages"][1]["content"]
    assert gre.FIXED_INTRO_QUESTION_TEXT not in sent_system_prompt
    assert gre.FIXED_INTRO_QUESTION_TEXT not in sent_user_prompt
    assert "four interview questions" in sent_user_prompt
    q_items_schema = calls[0]["response_format"]["json_schema"]["schema"]["properties"]["interview_questions"]["items"]
    assert "anyOf" not in q_items_schema
    assert q_items_schema["type"] == "object"
    assert q_items_schema["additionalProperties"] is False
    assert q_items_schema["required"] == ["slot", "category", "question", "evaluation_focus"]
    assert q_items_schema["properties"]["slot"]["enum"] == [2, 3, 4, 5]
    assert q_items_schema["properties"]["category"]["enum"] == list(gre.GROQ_INTERVIEW_QUESTION_CATEGORIES)
    assert 'slot 5 = "Role Fit & Bar-Raiser"' in sent_system_prompt
    assert "never paraphrase or alter category names" in sent_system_prompt


def test_per_slot_schema_and_validator_enforce_exact_slot_category_pairs():
    q_items_schema = gre.COMBINED_RESUME_SCHEMA["properties"]["interview_questions"]["items"]
    assert "anyOf" not in q_items_schema
    assert q_items_schema["properties"]["slot"] == {"type": "integer", "enum": [2, 3, 4, 5]}
    assert q_items_schema["properties"]["category"] == {
        "type": "string",
        "enum": [
            "Core Competence",
            "Applied Proof",
            "Critical Thinking / Problem Solving",
            "Role Fit & Bar-Raiser",
        ],
    }

    # All four valid combinations are accepted
    validated, err = gre._validate_interview_questions(
        _make_questions(),
        _make_analysis(category="Fresher"),
    )
    assert err is None
    assert len(validated) == 4

    # Incorrect slot/category combinations and paraphrased categories are rejected
    for slot, bad_category in (
        (2, "Applied Proof"),
        (3, "Core Competence"),
        (4, "Role Fit & Bar-Raiser"),
        (5, "Role Fit and Bar-Raiser"),
        (5, "Behavioral / Role Fit"),
    ):
        bad_qs = _make_questions({slot: {"category": bad_category}})
        rejected, reason = gre._validate_interview_questions(
            bad_qs,
            _make_analysis(category="Fresher"),
        )
        assert rejected == []
        assert reason in {f"slot_{slot}_category_mismatch", f"slot_{slot}_schema_invalid"}


def test_missing_resume_analysis_falls_back_with_empty_questions(monkeypatch, caplog):
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2027\n\n"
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
        _make_fake_async_groq(json.dumps({"interview_questions": _make_questions()}), calls),
    )

    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert len(calls) == 1
    assert result["status"] == "valid"
    assert result["question_generation_source"] == "fallback"
    assert len(result["interview_questions"]) == 5
    assert result["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert result["interview_questions"][1]["question"] == gre.FALLBACK_Q2_PROJECT_TEXT
    assert result["interview_questions"][2]["question"] == gre.FALLBACK_Q3_CONTRIBUTION_TEXT
    assert result["interview_questions"][3]["question"] in gre.FALLBACK_Q4_BEHAVIOURAL_BANK
    assert result["interview_questions"][4]["question"] in gre.FALLBACK_Q5_SITUATIONAL_BANK
    assert "outcome=fallback" in caplog.text


# --- H. Q5 incident safeguard ---


@pytest.mark.parametrize(
    "q5_question",
    [
        "Think about a challenging bug you encountered. How did you fix it?",
        "Recall a difficult failure you faced. What did you learn?",
        "Can you describe a bug you previously experienced?",
    ],
)
@pytest.mark.parametrize(
    "resume_text",
    [
        "Skills: Debugging",
        "SKILLS\nDebugging\n\nPROJECTS\nReviewLens AI\nBuilt with Python.",
    ],
)
def test_q5_rejects_unsupported_past_incident_phrasings(q5_question, resume_text):
    questions = _make_questions({5: {"question": q5_question}})
    validated, err = gre._validate_interview_questions(
        questions,
        _make_analysis(category="Fresher"),
        cleaned_text=resume_text,
    )

    assert validated == []
    assert err == "slot_5_unsupported_incident_reference"


def test_q5_preserves_hypothetical_incident_question():
    questions = _make_questions(
        {5: {"question": "Suppose you encounter a challenging bug. How would you investigate it?"}}
    )
    validated, err = gre._validate_interview_questions(
        questions,
        _make_analysis(category="Fresher"),
        cleaned_text="SKILLS\nPython\n\nPROJECTS\nReviewLens AI\nBuilt with Python.",
    )

    assert err is None
    assert len(validated) == 4


def test_q5_accepts_past_incident_when_project_documents_debugging():
    resume_text = (
        "PROJECTS\n"
        "ReviewLens AI\n"
        "- Debugged race condition in worker queue.\n"
    )
    questions = _make_questions(
        {5: {"question": "Think about a challenging bug you encountered. How did you fix it?"}}
    )
    validated, err = gre._validate_interview_questions(
        questions,
        _make_analysis(category="Fresher"),
        cleaned_text=resume_text,
    )

    assert err is None
    assert len(validated) == 4


@pytest.mark.parametrize("slot", [2, 3, 4])
def test_incident_safeguard_applies_only_to_slot_5(slot):
    questions = _make_questions(
        {slot: {"question": "Think about a challenging bug you encountered. How did you fix it?"}}
    )
    validated, err = gre._validate_interview_questions(
        questions,
        _make_analysis(category="Fresher"),
        cleaned_text="SKILLS\nPython\n\nPROJECTS\nReviewLens AI\nBuilt with Python.",
    )

    assert err is None
    assert len(validated) == 4


def test_q5_incident_rejection_preserves_valid_groq_extraction(monkeypatch, caplog):
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built with Python and FastAPI.\n"
    )
    analysis = _make_analysis(category="Fresher")
    analysis["achievements"] = ["Groq-only extraction marker"]
    questions = _make_questions(
        {5: {"question": "Think about a challenging bug you encountered. How did you fix it?"}}
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(
            json.dumps({"resume_analysis": analysis, "interview_questions": questions}),
            calls,
        ),
    )

    with caplog.at_level(logging.WARNING, logger=gre.logger.name):
        result = asyncio.run(gre.analyze_resume_with_groq(resume))

    assert len(calls) == 1
    assert result["achievements"] == ["Groq-only extraction marker"]
    assert len(result["interview_questions"]) == 5
    assert result["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert result["interview_questions"][1]["question"] == gre.FALLBACK_Q2_PROJECT_TEXT
    assert result["interview_questions"][2]["question"] == gre.FALLBACK_Q3_CONTRIBUTION_TEXT
    assert result["interview_questions"][3]["question"] in gre.FALLBACK_Q4_BEHAVIOURAL_BANK
    assert result["interview_questions"][4]["question"] in gre.FALLBACK_Q5_SITUATIONAL_BANK
    assert "slot_5_unsupported_incident_reference" in caplog.text
    assert "outcome=fallback" not in caplog.text


# --- I. Experienced candidate safeguards and end-to-end ---


def test_experienced_candidate_rejects_unverified_employer_and_unsupported_metric_and_q5_incident():
    analysis = _make_analysis(
        category="Experienced",
        experience=[
            {
                "company": "Verified Corp",
                "role": "Software Engineer",
                "duration": "Jan 2022 - Dec 2024",
                "responsibilities": ["Built FastAPI services."],
                "technologies": ["Python", "FastAPI"],
                "metrics": [],
            },
            {
                "company": "Unverified Labs",
                "role": "Backend Developer",
                "duration": "Jan 2021 - Dec 2021",
                "responsibilities": ["Worked on backend."],
                "technologies": ["Python"],
                "metrics": [],
                "needs_review": True,
            },
        ],
    )

    bad_employer_q = _make_questions(
        {5: {"question": "What technical decisions did you make at Unverified Labs?"}}
    )
    validated_emp, err_emp = gre._validate_interview_questions(bad_employer_q, analysis)
    assert validated_emp == []
    assert err_emp == "slot_5_unverified_employer_reference"

    bad_metric_q = _make_questions(
        {3: {"question": "How did you reduce latency by 45% in ReviewLens AI?"}}
    )
    validated_met, err_met = gre._validate_interview_questions(bad_metric_q, analysis)
    assert validated_met == []
    assert err_met == "slot_3_unsupported_metric_reference"

    bad_incident_q = _make_questions(
        {5: {"question": "Describe a challenging bug you encountered and how you resolved it."}}
    )
    validated_inc, err_inc = gre._validate_interview_questions(
        bad_incident_q,
        analysis,
        cleaned_text="EXPERIENCE\nVerified Corp\nSoftware Engineer\nJan 2022 - Dec 2024\nBuilt FastAPI services.",
    )
    assert validated_inc == []
    assert err_inc == "slot_5_unsupported_incident_reference"


def test_experienced_candidate_end_to_end_single_groq_call(monkeypatch):
    resume = (
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "EXPERIENCE\n"
        "Verified Corp\n"
        "Software Engineer\n"
        "Jan 2021 - Dec 2024\n"
        "Built REST APIs with FastAPI and Python.\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built review analysis API.\n"
    )
    analysis = _make_analysis(
        category="Experienced",
        experience=[
            {
                "company": "Verified Corp",
                "role": "Software Engineer",
                "duration": "Jan 2021 - Dec 2024",
                "responsibilities": ["Built REST APIs with FastAPI and Python."],
                "technologies": ["Python", "FastAPI"],
                "metrics": [],
            }
        ],
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(
            json.dumps({"resume_analysis": analysis, "interview_questions": _make_questions()}),
            calls,
        ),
    )

    result = asyncio.run(gre.analyze_resume_with_groq(resume, target_role="Backend Engineer"))

    assert len(calls) == 1
    assert result["candidate_category"] == "Experienced"
    assert result["target_role"] == "Backend Engineer"
    assert len(result["interview_questions"]) == 5
    assert result["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert [q["slot"] for q in result["interview_questions"]] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("bad_duration", [None, "", "Recently"])
def test_experienced_candidate_mixed_parseable_and_unparseable_duration_returns_empty(bad_duration):
    analysis = _make_analysis(
        category="Experienced",
        experience=[
            {
                "company": "Verified Corp",
                "role": "Software Engineer",
                "duration": "Jan 2022 - Dec 2024",
                "responsibilities": ["Built APIs."],
                "technologies": ["Python"],
                "metrics": [],
            },
            {
                "company": "Another Corp",
                "role": "Backend Engineer",
                "duration": bad_duration,
                "responsibilities": ["Maintained services."],
                "technologies": ["Python"],
                "metrics": [],
            },
        ],
    )
    validated, err = gre._validate_interview_questions(_make_questions(), analysis)

    assert err is None
    assert validated == []


def test_experienced_candidate_overlapping_four_year_records_is_eligible():
    analysis = _make_analysis(
        category="Experienced",
        experience=[
            {
                "company": "Corp A",
                "role": "Software Engineer",
                "duration": "Jan 2021 - Dec 2024",
                "responsibilities": ["Built APIs."],
                "technologies": ["Python"],
                "metrics": [],
            },
            {
                "company": "Corp B",
                "role": "Backend Consultant",
                "duration": "Jan 2021 - Dec 2024",
                "responsibilities": ["Designed services."],
                "technologies": ["FastAPI"],
                "metrics": [],
            },
        ],
    )
    validated, err = gre._validate_interview_questions(_make_questions(), analysis)

    assert err is None
    assert len(validated) == 4


def test_experienced_candidate_non_overlapping_four_year_records_is_ineligible():
    analysis = _make_analysis(
        category="Experienced",
        experience=[
            {
                "company": "Corp A",
                "role": "Software Engineer",
                "duration": "Jan 2017 - Dec 2020",
                "responsibilities": ["Built APIs."],
                "technologies": ["Python"],
                "metrics": [],
            },
            {
                "company": "Corp B",
                "role": "Senior Software Engineer",
                "duration": "Jan 2021 - Dec 2024",
                "responsibilities": ["Scaled services."],
                "technologies": ["FastAPI"],
                "metrics": [],
            },
        ],
    )
    validated, err = gre._validate_interview_questions(_make_questions(), analysis)

    assert err is None
    assert validated == []


def test_experienced_candidate_eligibility_ignores_needs_review_and_internship_records():
    analysis = _make_analysis(
        category="Experienced",
        experience=[
            {
                "company": "Verified Corp",
                "role": "Software Engineer",
                "duration": "Jan 2022 - Dec 2024",
                "responsibilities": ["Built APIs."],
                "technologies": ["Python"],
                "metrics": [],
            },
            {
                "company": "Unverified Labs",
                "role": "Software Engineer",
                "duration": None,
                "responsibilities": ["Worked on backend."],
                "technologies": ["Python"],
                "metrics": [],
                "needs_review": True,
            },
            {
                "company": "Early Studio",
                "role": "Software Engineer Intern",
                "duration": "5 years",
                "responsibilities": ["Assisted with testing."],
                "technologies": ["Python"],
                "metrics": [],
            },
        ],
    )
    validated, err = gre._validate_interview_questions(_make_questions(), analysis)

    assert err is None
    assert len(validated) == 4


def test_experienced_candidate_over_72_months_end_to_end_single_groq_call(monkeypatch):
    resume = (
        "SKILLS\n"
        "Python, FastAPI\n\n"
        "EXPERIENCE\n"
        "Verified Corp\n"
        "Senior Software Engineer\n"
        "Jan 2017 - Dec 2024\n"
        "Built REST APIs with FastAPI and Python.\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built review analysis API.\n"
    )
    analysis = _make_analysis(
        category="Experienced",
        experience=[
            {
                "company": "Verified Corp",
                "role": "Senior Software Engineer",
                "duration": "Jan 2017 - Dec 2024",
                "responsibilities": ["Built REST APIs with FastAPI and Python."],
                "technologies": ["Python", "FastAPI"],
                "metrics": [],
            }
        ],
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(
        gre,
        "AsyncGroq",
        _make_fake_async_groq(
            json.dumps({"resume_analysis": analysis, "interview_questions": _make_questions()}),
            calls,
        ),
    )

    result = asyncio.run(gre.analyze_resume_with_groq(resume, target_role="Backend Engineer"))

    assert len(calls) == 1
    assert result["candidate_category"] == "Experienced"
    assert result["target_role"] == "Backend Engineer"
    assert result["experience"][0]["company"] == "Verified Corp"
    assert result["interview_questions"] == [gre.FIXED_INTRO_QUESTION]


def test_five_question_fallback_behaviour_and_banks(monkeypatch):
    # Direct builder tests: slots, categories, Q1-Q3 fixed, Q4 bank independent of target_role,
    # Q5 conditional on target_role, Q4 != Q5.
    with_role = gre.build_fallback_interview_questions("Backend Engineer")
    assert len(with_role) == 5
    assert [q["slot"] for q in with_role] == [1, 2, 3, 4, 5]
    assert tuple(q["category"] for q in with_role) == gre.INTERVIEW_QUESTION_CATEGORIES
    assert with_role[0] == gre.FIXED_INTRO_QUESTION
    assert with_role[1]["question"] == "Could you walk me through one of your strongest projects?"
    assert with_role[2]["question"] == "What was your specific role and contribution to the project you just described?"
    assert with_role[3]["question"] in gre.FALLBACK_Q4_BEHAVIOURAL_BANK
    assert with_role[4]["question"] == "Why are you interested in this role, and what makes you a good fit for it?"
    assert all(isinstance(q["evaluation_focus"], str) and q["evaluation_focus"].strip() for q in with_role)

    for empty_role in (None, "", "   "):
        without_role = gre.build_fallback_interview_questions(empty_role)
        assert len(without_role) == 5
        assert [q["slot"] for q in without_role] == [1, 2, 3, 4, 5]
        assert tuple(q["category"] for q in without_role) == gre.INTERVIEW_QUESTION_CATEGORIES
        assert without_role[0] == gre.FIXED_INTRO_QUESTION
        assert without_role[1]["question"] == gre.FALLBACK_Q2_PROJECT_TEXT
        assert without_role[2]["question"] == gre.FALLBACK_Q3_CONTRIBUTION_TEXT
        assert without_role[3]["question"] in gre.FALLBACK_Q4_BEHAVIOURAL_BANK
        assert without_role[4]["question"] in gre.FALLBACK_Q5_SITUATIONAL_BANK
        assert without_role[3]["question"] != without_role[4]["question"]

    # Q4 and Q5 never duplicate even if random.choice returns a colliding value
    orig_choice = gre.random.choice
    monkeypatch.setattr(
        gre.random,
        "choice",
        lambda seq: seq[0],
    )
    deduped = gre.build_fallback_interview_questions(None)
    assert deduped[3]["question"] != deduped[4]["question"]
    monkeypatch.setattr(gre.random, "choice", orig_choice)

    # Missing GROQ_API_KEY triggers 5-question fallback without calling Groq
    resume = (
        "EDUCATION\nB.Tech CSE, Example University, 2027\n\n"
        "SKILLS\nPython, FastAPI\n\n"
        "PROJECTS\nReviewLens AI\nBuilt with Python and FastAPI.\n"
    )
    calls: list[dict] = []
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq("{}", calls))
    missing_key_res = asyncio.run(gre.analyze_resume_with_groq(resume, target_role="Backend Engineer"))
    assert calls == []
    assert missing_key_res["question_generation_source"] == "fallback"
    assert len(missing_key_res["interview_questions"]) == 5
    assert missing_key_res["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert missing_key_res["interview_questions"][4]["question"] == gre.FALLBACK_Q5_ROLE_FIT_TEXT

    # Invalid Groq JSON triggers fallback once without making an extra Groq request
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setattr(gre, "AsyncGroq", _make_fake_async_groq("{invalid json", calls))
    invalid_json_res = asyncio.run(gre.analyze_resume_with_groq(resume, target_role="   "))
    assert len(calls) == 1
    assert invalid_json_res["question_generation_source"] == "fallback"
    assert len(invalid_json_res["interview_questions"]) == 5
    assert invalid_json_res["interview_questions"][0] == gre.FIXED_INTRO_QUESTION
    assert invalid_json_res["interview_questions"][4]["question"] in gre.FALLBACK_Q5_SITUATIONAL_BANK
