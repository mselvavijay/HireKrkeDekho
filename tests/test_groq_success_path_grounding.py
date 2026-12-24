from datetime import datetime

from services import groq_resume_extractor as gre


def _make_payload(
    *,
    experience: list[dict] | None = None,
    graduation_year: int | None = 2027,
    candidate_category: str = "Fresher",
    experience_level: str = "Unknown",
) -> dict:
    return {
        "status": "valid",
        "candidate_category": candidate_category,
        "graduation_year": graduation_year,
        "skills": {
            "programming_languages": ["Python"],
            "frameworks": ["FastAPI"],
            "tools_and_libraries": [],
            "concepts": [],
        },
        "experience": experience or [],
        "projects": [],
        "achievements": [],
        "interview_context": {
            "experience_level": experience_level,
            "primary_domains": [],
            "strongest_skills": ["Python"],
            "interview_focus": ["Python"],
        },
    }


def test_employer_only_in_projects_is_flagged_and_not_experienced():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2026\n\n"
        "EXPERIENCE\n"
        "Other Corp\n"
        "Backend Developer\n"
        "Jan 2025 - Dec 2025\n\n"
        "PROJECTS\n"
        "Acme Labs\n"
        "Built a Python service.\n"
    )
    payload = _make_payload(
        experience=[
            {
                "company": "Acme Labs",
                "role": "Software Engineer",
                "duration": "Jan 2025 - Dec 2025",
                "responsibilities": ["Built backend APIs."],
                "technologies": ["Python"],
                "metrics": [],
            }
        ],
        graduation_year=2026,
        candidate_category="Experienced",
    )

    result = gre._apply_post_processing(payload, resume)

    exp = result["experience"][0]
    assert exp["needs_review"] is True
    assert exp["review_reason"] == "Employment employer is not grounded in resume text."
    assert result["candidate_category"] == "Fresher"


def test_grounded_full_time_employer_is_not_flagged_and_is_experienced():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2024\n\n"
        "EXPERIENCE\n"
        "Example Corp\n"
        "Software Engineer\n"
        "Jan 2024 - Dec 2024\n"
    )
    payload = _make_payload(
        experience=[
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": "Jan 2024 - Dec 2024",
                "responsibilities": ["Built backend APIs."],
                "technologies": ["Python"],
                "metrics": [],
            }
        ],
        graduation_year=2024,
        candidate_category="Experienced",
    )

    result = gre._apply_post_processing(payload, resume)

    assert "needs_review" not in result["experience"][0]
    assert result["candidate_category"] == "Experienced"


def test_grounded_internship_employer_is_not_flagged_and_is_internship_experienced():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2027\n\n"
        "INTERNSHIPS\n"
        "Example Studio\n"
        "Software Engineer Intern\n"
        "May 2025 - Aug 2025\n"
    )
    payload = _make_payload(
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
        graduation_year=2027,
        candidate_category="Internship Experienced",
    )

    result = gre._apply_post_processing(payload, resume)

    assert "needs_review" not in result["experience"][0]
    assert result["candidate_category"] == "Internship Experienced"


def test_existing_needs_review_and_review_reason_are_preserved():
    future_year = datetime.now().year + 2
    resume = (
        "EXPERIENCE\n"
        "Different Corp\n"
        "Software Engineer\n"
        f"Jan {future_year} - Dec {future_year}\n"
    )
    payload = _make_payload(
        experience=[
            {
                "company": "Unknown Corp",
                "role": "Software Engineer",
                "duration": "Jan 2024 - Dec 2024",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
                "needs_review": True,
                "review_reason": "Existing review reason.",
            }
        ],
        graduation_year=None,
    )

    result = gre._apply_post_processing(payload, resume)

    exp = result["experience"][0]
    assert exp["needs_review"] is True
    assert exp["review_reason"] == "Existing review reason."


def test_missing_experience_headings_falls_back_to_full_text():
    resume = (
        "Worked at Example Corp as a Software Engineer from Jan 2024 to Dec 2024.\n"
        "Built backend APIs using Python and FastAPI.\n"
    )
    payload = _make_payload(
        experience=[
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": "Jan 2024 - Dec 2024",
                "responsibilities": ["Built backend APIs."],
                "technologies": ["Python"],
                "metrics": [],
            }
        ],
        graduation_year=None,
        candidate_category="Experienced",
    )

    result = gre._apply_post_processing(payload, resume)

    assert "needs_review" not in result["experience"][0]
    assert result["candidate_category"] == "Experienced"


def test_graduation_year_absent_from_education_becomes_none():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2026\n"
    )
    payload = _make_payload(graduation_year=2029)

    result = gre._apply_post_processing(payload, resume)

    assert result["graduation_year"] is None


def test_education_two_digit_range_preserves_graduation_year():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2023-27\n"
    )
    payload = _make_payload(graduation_year=2027)

    result = gre._apply_post_processing(payload, resume)

    assert result["graduation_year"] == 2027


def test_graduation_year_only_in_projects_becomes_none_when_education_exists():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University\n\n"
        "PROJECTS\n"
        "ReviewLens AI (2025)\n"
        "Built a Python NLP pipeline.\n"
    )
    payload = _make_payload(graduation_year=2025)

    result = gre._apply_post_processing(payload, resume)

    assert result["graduation_year"] is None


def test_empty_cleaned_text_skips_grounding_checks():
    payload = _make_payload(
        experience=[
            {
                "company": "Imaginary Corp",
                "role": "Software Engineer",
                "duration": "Jan 2024 - Dec 2024",
                "responsibilities": ["Built APIs."],
                "technologies": ["Python"],
                "metrics": [],
            }
        ],
        graduation_year=2028,
        candidate_category="Experienced",
    )

    result = gre._apply_post_processing(payload, "")

    assert "needs_review" not in result["experience"][0]
    assert result["candidate_category"] == "Experienced"
    assert result["graduation_year"] == 2028


def test_exact_skill_evidence_from_skills_and_projects_is_retained():
    skills_resume = "SKILLS\nPython\n"
    skills_payload = _make_payload()
    skills_payload["skills"]["programming_languages"] = ["Python"]
    skills_payload["skills"]["frameworks"] = []
    skills_payload["interview_context"]["strongest_skills"] = ["Python"]
    out_skills = gre._apply_post_processing(skills_payload, skills_resume)
    assert out_skills["skills"]["programming_languages"] == ["Python"]
    assert out_skills["interview_context"]["strongest_skills"] == ["Python"]

    project_resume = (
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Technologies: Python\n"
    )
    project_payload = _make_payload()
    project_payload["skills"]["programming_languages"] = ["Python"]
    project_payload["skills"]["frameworks"] = []
    project_payload["interview_context"]["strongest_skills"] = ["Python"]
    out_project = gre._apply_post_processing(project_payload, project_resume)
    assert out_project["skills"]["programming_languages"] == ["Python"]
    assert out_project["interview_context"]["strongest_skills"] == ["Python"]


def test_alias_and_dot_skills_are_preserved():
    resume = (
        "SKILLS\n"
        "Postgres, K8s, Node.js, REST API\n"
    )
    payload = _make_payload()
    payload["skills"] = {
        "programming_languages": [],
        "frameworks": ["Node.js"],
        "tools_and_libraries": ["PostgreSQL", "Kubernetes"],
        "concepts": ["REST APIs"],
    }
    payload["interview_context"]["strongest_skills"] = [
        "PostgreSQL",
        "Kubernetes",
        "Node.js",
        "REST APIs",
    ]
    result = gre._apply_post_processing(payload, resume)

    assert result["skills"]["frameworks"] == ["Node.js"]
    assert result["skills"]["tools_and_libraries"] == ["PostgreSQL", "Kubernetes"]
    assert result["skills"]["concepts"] == ["REST APIs"]
    assert result["interview_context"]["strongest_skills"] == [
        "PostgreSQL",
        "Kubernetes",
        "Node.js",
        "REST APIs",
    ]


def test_typo_correction_supports_pyhton_and_trailing_period_and_repeated_tokens():
    for snippet in ("SKILLS\nPyhton\n", "PROJECTS\nBuilt API with Pyhton.\n", "SKILLS\nPyhton, Pyhton\n"):
        payload = _make_payload()
        payload["skills"] = {
            "programming_languages": ["Python"],
            "frameworks": [],
            "tools_and_libraries": [],
            "concepts": [],
        }
        payload["interview_context"]["strongest_skills"] = ["Python"]
        result = gre._apply_post_processing(payload, snippet)
        assert result["skills"]["programming_languages"] == ["Python"]
        assert result["interview_context"]["strongest_skills"] == ["Python"]


def test_ambiguous_typo_candidates_and_multiword_fuzzy_skills_are_rejected():
    ambiguous_resume = "SKILLS\nPsthon, Pythom\n"
    ambiguous_payload = _make_payload()
    ambiguous_payload["skills"] = {
        "programming_languages": ["Python"],
        "frameworks": [],
        "tools_and_libraries": [],
        "concepts": [],
    }
    ambiguous_payload["interview_context"]["strongest_skills"] = ["Python"]
    out_amb = gre._apply_post_processing(ambiguous_payload, ambiguous_resume)
    assert out_amb["skills"]["programming_languages"] == []
    assert out_amb["interview_context"]["strongest_skills"] == []

    multiword_resume = "SKILLS\nMachin Learnng\n"
    multiword_payload = _make_payload()
    multiword_payload["skills"] = {
        "programming_languages": [],
        "frameworks": [],
        "tools_and_libraries": [],
        "concepts": ["Machine Learning"],
    }
    multiword_payload["interview_context"]["strongest_skills"] = ["Machine Learning"]
    out_mw = gre._apply_post_processing(multiword_payload, multiword_resume)
    assert out_mw["skills"]["concepts"] == []
    assert out_mw["interview_context"]["strongest_skills"] == []


def test_ordinary_prose_learning_only_and_company_description_skills_are_rejected():
    resume = (
        "SUMMARY\n"
        "Expanded reach across campus with flash animations.\n\n"
        "EXPERIENCE\n"
        "Example Corp\n"
        "Acme builds scalable tools using Kafka.\n"
        "Built backend services with Python; currently learning Rust.\n"
    )
    payload = _make_payload()
    payload["skills"] = {
        "programming_languages": ["Python", "Rust"],
        "frameworks": ["Flask", "React"],
        "tools_and_libraries": ["Kafka"],
        "concepts": [],
    }
    payload["interview_context"]["strongest_skills"] = [
        "Python",
        "Flask",
        "React",
        "Rust",
        "Kafka",
    ]
    result = gre._apply_post_processing(payload, resume)

    assert result["skills"]["programming_languages"] == ["Python"]
    assert result["skills"]["frameworks"] == []
    assert result["skills"]["tools_and_libraries"] == []
    assert result["interview_context"]["strongest_skills"] == ["Python"]


def test_positive_skill_survives_beside_comma_separated_learning_clause():
    resume = (
        "SUMMARY\n"
        "Currently learning Rust, Python experience in backend.\n"
    )
    payload = _make_payload()
    payload["skills"] = {
        "programming_languages": ["Python", "Rust"],
        "frameworks": [],
        "tools_and_libraries": [],
        "concepts": [],
    }
    payload["interview_context"]["strongest_skills"] = ["Python", "Rust"]
    result = gre._apply_post_processing(payload, resume)

    assert result["skills"]["programming_languages"] == ["Python"]
    assert result["interview_context"]["strongest_skills"] == ["Python"]


def test_known_limitation_mixed_tech_context_line_allows_prose_distance_one_match():
    # Documented Stage 18B-3 limitation: ordinary words on a tech-context line
    # enter fuzzy_evidence_tokens, so "reach" can validate "React".
    resume = (
        "PROJECTS\n"
        "Developed using Python to improve reach.\n"
    )
    payload = _make_payload()
    payload["skills"] = {
        "programming_languages": ["Python"],
        "frameworks": ["React"],
        "tools_and_libraries": [],
        "concepts": [],
    }
    payload["interview_context"]["strongest_skills"] = ["Python", "React"]
    result = gre._apply_post_processing(payload, resume)

    assert "Python" in result["skills"]["programming_languages"]
    assert "React" in result["skills"]["frameworks"]


def test_ground_skills_false_and_empty_text_preserve_normalization_behavior():
    resume = "SKILLS\nPython\n"
    payload = _make_payload()
    payload["skills"] = {
        "programming_languages": ["Python", "Haskell"],
        "frameworks": [],
        "tools_and_libraries": [],
        "concepts": [],
    }
    payload["interview_context"]["strongest_skills"] = ["Python", "Haskell"]

    out_disabled = gre._apply_post_processing(payload, resume, ground_skills=False)
    assert out_disabled["skills"]["programming_languages"] == ["Python", "Haskell"]
    assert out_disabled["interview_context"]["strongest_skills"] == ["Python", "Haskell"]

    empty_payload = _make_payload()
    empty_payload["skills"] = {
        "programming_languages": ["Python", "Haskell"],
        "frameworks": [],
        "tools_and_libraries": [],
        "concepts": [],
    }
    empty_payload["interview_context"]["strongest_skills"] = ["Python", "Haskell"]

    out_empty = gre._apply_post_processing(empty_payload, "")
    assert out_empty["skills"]["programming_languages"] == ["Python", "Haskell"]
    assert out_empty["interview_context"]["strongest_skills"] == ["Python", "Haskell"]


def test_project_and_experience_technologies_are_grounded_in_order():
    resume = (
        "SKILLS\n"
        "Python, Postgres, FastAPI\n\n"
        "EXPERIENCE\n"
        "Example Corp\n"
        "Software Engineer\n"
        "Jan 2024 - Dec 2024\n"
        "- Built backend services with Python and Postgres.\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "- Developed REST API using FastAPI, Python, and Postgres.\n"
    )
    payload = _make_payload(
        experience=[
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": "Jan 2024 - Dec 2024",
                "responsibilities": ["Built backend services."],
                "technologies": ["Jenkins", "Python", "Terraform", "PostgreSQL"],
                "metrics": [],
            }
        ],
        graduation_year=None,
        candidate_category="Experienced",
    )
    payload["projects"] = [
        {
            "name": "ReviewLens AI",
            "technologies": ["Kubernetes", "PostgreSQL", "Jenkins", "FastAPI", "Python"],
            "contributions": ["Developed REST API service."],
            "metrics": [],
        }
    ]
    payload["interview_context"]["primary_domains"] = []

    result = gre._apply_post_processing(payload, resume)

    assert result["projects"][0]["technologies"] == ["PostgreSQL", "FastAPI", "Python"]
    assert result["experience"][0]["technologies"] == ["Python", "PostgreSQL"]
    assert "DevOps / CI/CD" not in result["interview_context"]["primary_domains"]


def test_ground_skills_false_and_empty_text_preserve_project_and_experience_technologies():
    resume = "SKILLS\nPython\n"

    def _build_payload() -> dict:
        payload = _make_payload(
            experience=[
                {
                    "company": "Example Corp",
                    "role": "Software Engineer",
                    "duration": "Jan 2024 - Dec 2024",
                    "responsibilities": ["Built APIs."],
                    "technologies": ["Python", "Kubernetes"],
                    "metrics": [],
                }
            ],
            graduation_year=None,
            candidate_category="Experienced",
        )
        payload["projects"] = [
            {
                "name": "ReviewLens AI",
                "technologies": ["Kubernetes", "Python"],
                "contributions": ["Built APIs."],
                "metrics": [],
            }
        ]
        return payload

    out_disabled = gre._apply_post_processing(_build_payload(), resume, ground_skills=False)
    assert out_disabled["projects"][0]["technologies"] == ["Kubernetes", "Python"]
    assert out_disabled["experience"][0]["technologies"] == ["Python", "Kubernetes"]

    out_empty = gre._apply_post_processing(_build_payload(), "")
    assert out_empty["projects"][0]["technologies"] == ["Kubernetes", "Python"]
    assert out_empty["experience"][0]["technologies"] == ["Python", "Kubernetes"]


def test_ground_groq_skills_handles_malformed_project_and_experience_entries():
    resume = "SKILLS\nPython, FastAPI\n"
    sections = gre.parse_resume_sections(resume)
    data = {
        "skills": {
            "programming_languages": ["Python", "Haskell"],
            "frameworks": ["FastAPI"],
            "tools_and_libraries": [],
            "concepts": [],
        },
        "projects": ["not-a-dict", {"technologies": "not-a-list"}],
        "experience": None,
        "interview_context": {"strongest_skills": ["Python", "Haskell"]},
    }

    gre.ground_groq_skills(data, sections, resume)

    assert data["skills"]["programming_languages"] == ["Python"]
    assert data["skills"]["frameworks"] == ["FastAPI"]
    assert data["interview_context"]["strongest_skills"] == ["Python"]


def test_ground_groq_metrics_removes_invented_and_prevents_substring_match():
    resume = (
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Improved throughput by 145%, accuracy 45.5%, and ratio 1.45.\n"
    )
    payload = _make_payload(
        experience=[
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": "Jan 2024 - Dec 2024",
                "responsibilities": ["Improved throughput by 145%."],
                "technologies": ["Python"],
                "metrics": ["Saved 90% time", "145% throughput", "45% faster"],
            }
        ],
        graduation_year=None,
        candidate_category="Experienced",
    )
    payload["projects"] = [
        {
            "name": "ReviewLens AI",
            "technologies": ["Python"],
            "contributions": ["Improved service performance."],
            "metrics": ["45% faster", "145% throughput", "45.5% accuracy", "1.45 ratio", "90% fewer errors"],
        }
    ]

    result = gre._apply_post_processing(payload, resume)

    assert result["projects"][0]["metrics"] == ["145% throughput", "45.5% accuracy", "1.45 ratio"]
    assert result["experience"][0]["metrics"] == ["145% throughput"]


def test_ground_groq_metrics_preserves_qualitative_decimals_and_multiple_comma_groups():
    resume = (
        "PROJECTS\n"
        "Served 1,000,000 users across 10, 20 regions with 91.6% accuracy.\n"
    )
    payload = _make_payload(graduation_year=None)
    payload["projects"] = [
        {
            "name": "Scale Service",
            "technologies": ["Python"],
            "contributions": ["Built distributed pipeline."],
            "metrics": [
                "Reduced manual effort",
                "91.6% accuracy",
                "Served 1000000 users",
                "Handled 1020 regions",
                "Invented 99.9%",
            ],
        }
    ]

    result = gre._apply_post_processing(payload, resume)

    assert result["projects"][0]["metrics"] == [
        "Reduced manual effort",
        "91.6% accuracy",
        "Served 1000000 users",
    ]


def test_internship_only_employer_with_non_intern_role_is_flagged():
    resume = (
        "INTERNSHIPS\n"
        "Example Studio\n"
        "Software Engineer Intern\n"
        "May 2025 - Aug 2025\n"
    )
    payload = _make_payload(
        experience=[
            {
                "company": "Example Studio",
                "role": "Software Engineer",
                "duration": "May 2025 - Aug 2025",
                "responsibilities": ["Built FastAPI endpoints."],
                "technologies": ["FastAPI"],
                "metrics": [],
            }
        ],
        graduation_year=None,
        candidate_category="Experienced",
    )

    result = gre._apply_post_processing(payload, resume)

    exp = result["experience"][0]
    assert exp["needs_review"] is True
    assert exp["review_reason"] == "Employment role conflicts with resume internship section."
    assert result["candidate_category"] == "Fresher"


def test_full_time_employer_unaffected_and_fallback_isolated_with_non_empty_text():
    both_sections_resume = (
        "INTERNSHIPS\n"
        "Example Studio\n"
        "Software Engineer Intern\n"
        "May 2024 - Aug 2024\n\n"
        "EXPERIENCE\n"
        "Example Studio\n"
        "Software Engineer\n"
        "Sep 2024 - Dec 2024\n"
    )
    both_payload = _make_payload(
        experience=[
            {
                "company": "Example Studio",
                "role": "Software Engineer",
                "duration": "Sep 2024 - Dec 2024",
                "responsibilities": ["Built backend services."],
                "technologies": ["Python"],
                "metrics": [],
            }
        ],
        graduation_year=None,
        candidate_category="Experienced",
    )

    out_both = gre._apply_post_processing(both_payload, both_sections_resume)
    assert "needs_review" not in out_both["experience"][0]
    assert out_both["candidate_category"] == "Experienced"

    fallback_resume = (
        "INTERNSHIPS\n"
        "Example Studio\n"
        "Software Engineer Intern\n"
        "May 2025 - Aug 2025\n"
        "Improved throughput by 145%.\n"
    )
    fallback_payload = _make_payload(
        experience=[
            {
                "company": "Example Studio",
                "role": "Software Engineer",
                "duration": "May 2025 - Aug 2025",
                "responsibilities": ["Built backend services."],
                "technologies": ["Python"],
                "metrics": ["45% faster"],
            }
        ],
        graduation_year=None,
        candidate_category="Experienced",
    )

    out_fallback = gre._apply_post_processing(
        fallback_payload,
        fallback_resume,
        ground_skills=False,
    )
    assert "needs_review" not in out_fallback["experience"][0]
    assert out_fallback["candidate_category"] == "Experienced"
    assert out_fallback["experience"][0]["metrics"] == ["45% faster"]


def test_interview_focus_is_normalized_deduplicated_and_capped_at_six():
    resume = "SKILLS\nPython, FastAPI\n"
    payload = _make_payload(graduation_year=None)
    payload["interview_context"]["interview_focus"] = [
        "  System   Design  ",
        "",
        "   ",
        "REST APIs",
        "rest   apis",
        "Python",
        "FastAPI",
        "Database Indexing",
        "Caching Strategies",
        "Distributed Tracing",
    ]

    result = gre._apply_post_processing(payload, resume)

    assert result["interview_context"]["interview_focus"] == [
        "System Design",
        "REST APIs",
        "Python",
        "FastAPI",
        "Database Indexing",
        "Caching Strategies",
    ]


def test_interview_focus_handles_malformed_and_missing_context_safely():
    missing_ic = {}
    gre.normalize_groq_interview_focus(missing_ic)
    assert missing_ic == {}

    none_ic = {"interview_context": None}
    gre.normalize_groq_interview_focus(none_ic)
    assert none_ic == {"interview_context": None}

    missing_focus = {"interview_context": {}}
    gre.normalize_groq_interview_focus(missing_focus)
    assert missing_focus == {"interview_context": {}}

    none_focus = {"interview_context": {"interview_focus": None}}
    gre.normalize_groq_interview_focus(none_focus)
    assert none_focus == {"interview_context": {"interview_focus": None}}

    mixed = {"interview_context": {"interview_focus": [None, 123, "  Python  ", ""]}}
    gre.normalize_groq_interview_focus(mixed)
    assert mixed["interview_context"]["interview_focus"] == ["Python"]


def test_target_role_cannot_validate_unsupported_skills_or_experience():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI\n"
    )
    payload = _make_payload(
        experience=[
            {
                "company": "Kubernetes Corp",
                "role": "Kubernetes Engineer",
                "duration": "Jan 2024 - Dec 2024",
                "responsibilities": ["Managed clusters."],
                "technologies": ["Kubernetes"],
                "metrics": [],
            }
        ],
        graduation_year=2027,
        candidate_category="Experienced",
    )
    payload["skills"]["tools_and_libraries"] = ["Kubernetes"]
    payload["target_role"] = "Kubernetes Engineer"

    result = gre._apply_post_processing(payload, resume, target_role="Kubernetes Engineer")

    assert result["target_role"] == "Kubernetes Engineer"
    assert result["skills"]["tools_and_libraries"] == []
    assert result["experience"][0]["needs_review"] is True
    assert result["candidate_category"] == "Fresher"
