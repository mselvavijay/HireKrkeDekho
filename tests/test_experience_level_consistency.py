from datetime import datetime

from services import groq_resume_extractor as gre


def _base_payload(
    *,
    candidate_category: str = "Fresher",
    graduation_year: int | None = None,
    experience: list[dict] | None = None,
    experience_level: str = "Unknown",
) -> dict:
    return {
        "status": "valid",
        "candidate_category": candidate_category,
        "graduation_year": graduation_year,
        "skills": {
            "programming_languages": ["Python"],
            "frameworks": [],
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


def test_fresher_with_groq_senior_level_normalized_to_entry_level():
    future_year = datetime.now().year + 1
    data = _base_payload(
        candidate_category="Fresher",
        graduation_year=future_year,
        experience_level="Senior Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Fresher"
    assert out["interview_context"]["experience_level"] == "Entry Level"


def test_fresher_with_groq_unknown_normalized_to_entry_level():
    past_year = datetime.now().year - 1
    data = _base_payload(
        candidate_category="Fresher",
        graduation_year=past_year,
        experience_level="Unknown",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Fresher"
    assert out["interview_context"]["experience_level"] == "Entry Level"


def test_student_with_internship_only_has_entry_level():
    future_year = datetime.now().year + 1
    data = _base_payload(
        candidate_category="Internship Experienced",
        graduation_year=future_year,
        experience=[
            {
                "company": "HireKrkeDekho",
                "role": "AI Product and Growth Intern",
                "duration": f"Dec {datetime.now().year} – Present",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Mid Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Internship Experienced"
    assert out["interview_context"]["experience_level"] == "Entry Level"


def test_student_with_internship_and_leadership_fallback_has_entry_level():
    future_year = datetime.now().year + 1
    resume = (
        f"EDUCATION\nB.Tech CSE, VIT Bhopal, {future_year}\n\n"
        "EXPERIENCE\nHireKrkeDekho\nAI Product and Growth Intern\n"
        f"Dec {datetime.now().year} - Present\n- Growth work.\n\n"
        "Leadership & Achievements\n"
        "PR Team Member | Blockchain Club | Jan 2025 - Dec 2025\n"
        "- Winner, Codeverse Hackathon 2025.\n"
    )
    fb = gre._apply_post_processing(gre._build_local_fallback_output(resume), resume)
    assert fb["candidate_category"] == "Internship Experienced"
    assert fb["interview_context"]["experience_level"] == "Entry Level"


def test_experienced_with_unsupported_entry_level_does_not_keep_entry_level():
    past_year = datetime.now().year - 2
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=past_year,
        experience=[
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": f"Jul {past_year} – Present",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Entry Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] != "Entry Level"
    assert out["interview_context"]["experience_level"] == "Unknown"


def test_experienced_with_supported_mid_level_preserves_mid_level():
    past_year = datetime.now().year - 3
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=past_year,
        experience=[
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": f"Jul {past_year} – Present",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Mid Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Mid Level"


def test_experienced_with_unsupported_senior_level_not_preserved():
    past_year = datetime.now().year - 1
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=past_year,
        experience=[
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": f"Jul {past_year} – Present",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Senior Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Unknown"


def test_fresher_without_experience_normalizes_to_entry_level():
    data = _base_payload(
        candidate_category="Fresher",
        graduation_year=None,
        experience=[],
        experience_level="Mid Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Fresher"
    assert out["interview_context"]["experience_level"] == "Entry Level"


def test_missing_interview_context_handled_safely():
    data = {
        "candidate_category": "Fresher",
        "graduation_year": datetime.now().year + 1,
        "experience": [],
    }
    gre.normalize_candidate_category(data)
    gre.normalize_experience_level(data)
    assert data["candidate_category"] == "Fresher"


def test_future_employment_record_does_not_establish_seniority():
    future_year = datetime.now().year + 1
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=future_year,
        experience=[
            {
                "company": "Example Corp",
                "role": "Senior Software Engineer",
                "duration": f"Jan {future_year} – Present",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Senior Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["experience"][0]["needs_review"] is True
    assert out["candidate_category"] == "Fresher"
    assert out["interview_context"]["experience_level"] == "Entry Level"


def test_two_short_verified_roles_do_not_preserve_senior_level():
    past_year = datetime.now().year - 1
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=past_year,
        experience=[
            {
                "company": "Alpha Corp",
                "role": "Junior Developer",
                "duration": f"Jan {past_year} – Mar {past_year}",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
            {
                "company": "Beta Corp",
                "role": "Software Engineer",
                "duration": f"Apr {past_year} – Jun {past_year}",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
        ],
        experience_level="Senior Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Unknown"


def test_senior_sounding_title_with_short_duration_does_not_preserve_senior_level():
    past_year = datetime.now().year - 1
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=past_year,
        experience=[
            {
                "company": "Example Corp",
                "role": "Senior Software Engineer",
                "duration": "2 months",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Senior Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Unknown"


def test_student_with_internship_and_campus_volunteer_is_internship_experienced():
    future_year = datetime.now().year + 1
    data = _base_payload(
        candidate_category="Fresher",
        graduation_year=future_year,
        experience=[
            {
                "company": "HireKrkeDekho",
                "role": "AI Product and Growth Intern",
                "duration": f"Dec {datetime.now().year} – Present",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
            {
                "company": "Red Cross Society",
                "role": "Campus Volunteer",
                "duration": f"Jan {datetime.now().year - 1} – Dec {datetime.now().year - 1}",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
        ],
        experience_level="Entry Level",
    )
    out = gre._apply_post_processing(data, "")
    assert len(out["experience"]) == 2
    assert out["experience"][1]["role"] == "Campus Volunteer"
    assert out["candidate_category"] == "Internship Experienced"
    assert out["interview_context"]["experience_level"] == "Entry Level"


def test_student_with_volunteer_coordinator_remains_fresher():
    future_year = datetime.now().year + 1
    data = _base_payload(
        candidate_category="Fresher",
        graduation_year=future_year,
        experience=[
            {
                "company": "Community Org",
                "role": "Volunteer Coordinator",
                "duration": f"Jan {datetime.now().year - 1} – Dec {datetime.now().year - 1}",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Mid Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Fresher"
    assert out["interview_context"]["experience_level"] == "Entry Level"


def test_student_with_full_time_software_engineer_becomes_experienced():
    future_year = datetime.now().year + 1
    data = _base_payload(
        candidate_category="Fresher",
        graduation_year=future_year,
        experience=[
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": f"Jan {datetime.now().year - 1} – Present",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Mid Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Mid Level"


def test_volunteer_text_in_company_or_responsibility_does_not_exclude_full_time_role():
    past_year = datetime.now().year - 2
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=past_year,
        experience=[
            {
                "company": "Volunteer Match Foundation",
                "role": "Software Engineer",
                "duration": f"Jul {past_year} – Present",
                "responsibilities": ["Built platform for volunteer onboarding."],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Mid Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Mid Level"


