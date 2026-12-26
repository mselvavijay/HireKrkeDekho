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
    assert out["interview_context"]["experience_level"] == "Mid Level"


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


def test_future_end_date_is_flagged_and_does_not_establish_senior_level():
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2023,
        experience=[
            {
                "company": "Example Corp",
                "role": "Senior Software Engineer",
                "duration": "Jan 2024 - Dec 2030",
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
    assert gre._estimate_verified_experience_months(data["experience"]) <= 36


def test_parenthetical_explicit_duration_not_double_counted_and_overlaps_merged():
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2020,
        experience=[
            {
                "company": "Alpha Corp",
                "role": "Software Engineer",
                "duration": "Jan 2021 - Dec 2023 (3 years)",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
            {
                "company": "Beta Corp",
                "role": "Senior Software Engineer",
                "duration": "Jan 2022 - Dec 2024 (3 years)",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
        ],
        experience_level="Senior Level",
    )
    assert gre._estimate_verified_experience_months(data["experience"]) == 48
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Mid Level"


def test_numeric_date_ranges_supported_and_invalid_or_reversed_ignored():
    for valid_range in ("01/2019 - 12/2025", "2019-01 - 2025-12"):
        data = _base_payload(
            candidate_category="Experienced",
            graduation_year=2018,
            experience=[
                {
                    "company": "Example Corp",
                    "role": "Senior Software Engineer",
                    "duration": valid_range,
                    "responsibilities": [],
                    "technologies": [],
                    "metrics": [],
                }
            ],
            experience_level="Senior Level",
        )
        assert gre._estimate_verified_experience_months(data["experience"]) == 84
        out = gre._apply_post_processing(data, "")
        assert out["interview_context"]["experience_level"] == "Senior Level"

    for invalid_range in ("13/2019 - 12/2025", "2019-00 - 2025-12", "12/2024 - 01/2020", "2024-12 - 2020-01"):
        assert gre._estimate_verified_experience_months([{"duration": invalid_range}]) == 0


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
    assert out["interview_context"]["experience_level"] == "Entry Level"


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
    assert out["interview_context"]["experience_level"] == "Entry Level"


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
    assert out["interview_context"]["experience_level"] == "Entry Level"


def test_experienced_with_six_years_preserves_senior_level():
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2018,
        experience=[
            {
                "company": "Example Corp",
                "role": "Senior Software Engineer",
                "duration": "Jan 2019 - Dec 2024",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Senior Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Senior Level"


def test_experienced_with_two_non_overlapping_three_year_roles_preserves_senior_level():
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2018,
        experience=[
            {
                "company": "Alpha Corp",
                "role": "Software Engineer",
                "duration": "Jan 2019 - Dec 2021",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
            {
                "company": "Beta Corp",
                "role": "Senior Software Engineer",
                "duration": "Jan 2022 - Dec 2024",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
        ],
        experience_level="Senior Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Senior Level"


def test_experienced_with_overlapping_three_year_roles_does_not_preserve_senior_level():
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2021,
        experience=[
            {
                "company": "Alpha Corp",
                "role": "Software Engineer",
                "duration": "Jan 2022 - Dec 2024",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
            {
                "company": "Beta Corp",
                "role": "Senior Software Engineer",
                "duration": "Jan 2022 - Dec 2024",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
        ],
        experience_level="Senior Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Mid Level"


def test_experienced_with_missing_duration_does_not_preserve_senior_level():
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2018,
        experience=[
            {
                "company": "Alpha Corp",
                "role": "Senior Software Engineer",
                "duration": None,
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


def test_future_end_date_is_flagged_and_does_not_establish_senior_level():
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2023,
        experience=[
            {
                "company": "Example Corp",
                "role": "Senior Software Engineer",
                "duration": "Jan 2024 - Dec 2030",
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
    assert gre._estimate_verified_experience_months(data["experience"]) <= 36


def test_parenthetical_explicit_duration_not_double_counted_and_overlaps_merged():
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2020,
        experience=[
            {
                "company": "Alpha Corp",
                "role": "Software Engineer",
                "duration": "Jan 2021 - Dec 2023 (3 years)",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
            {
                "company": "Beta Corp",
                "role": "Senior Software Engineer",
                "duration": "Jan 2022 - Dec 2024 (3 years)",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
        ],
        experience_level="Senior Level",
    )
    assert gre._estimate_verified_experience_months(data["experience"]) == 48
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Mid Level"


def test_numeric_date_ranges_supported_and_invalid_or_reversed_ignored():
    for valid_range in ("01/2019 - 12/2025", "2019-01 - 2025-12"):
        data = _base_payload(
            candidate_category="Experienced",
            graduation_year=2018,
            experience=[
                {
                    "company": "Example Corp",
                    "role": "Senior Software Engineer",
                    "duration": valid_range,
                    "responsibilities": [],
                    "technologies": [],
                    "metrics": [],
                }
            ],
            experience_level="Senior Level",
        )
        assert gre._estimate_verified_experience_months(data["experience"]) == 84
        out = gre._apply_post_processing(data, "")
        assert out["interview_context"]["experience_level"] == "Senior Level"

    for invalid_range in ("13/2019 - 12/2025", "2019-00 - 2025-12", "12/2024 - 01/2020", "2024-12 - 2020-01"):
        assert gre._estimate_verified_experience_months([{"duration": invalid_range}]) == 0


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


def test_future_end_date_is_flagged_and_does_not_establish_senior_level():
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2023,
        experience=[
            {
                "company": "Example Corp",
                "role": "Senior Software Engineer",
                "duration": "Jan 2024 - Dec 2030",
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
    assert gre._estimate_verified_experience_months(data["experience"]) <= 36


def test_parenthetical_explicit_duration_not_double_counted_and_overlaps_merged():
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2020,
        experience=[
            {
                "company": "Alpha Corp",
                "role": "Software Engineer",
                "duration": "Jan 2021 - Dec 2023 (3 years)",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
            {
                "company": "Beta Corp",
                "role": "Senior Software Engineer",
                "duration": "Jan 2022 - Dec 2024 (3 years)",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
        ],
        experience_level="Senior Level",
    )
    assert gre._estimate_verified_experience_months(data["experience"]) == 48
    out = gre._apply_post_processing(data, "")
    assert out["candidate_category"] == "Experienced"
    assert out["interview_context"]["experience_level"] == "Mid Level"


def test_numeric_date_ranges_supported_and_invalid_or_reversed_ignored():
    for valid_range in ("01/2019 - 12/2025", "2019-01 - 2025-12"):
        data = _base_payload(
            candidate_category="Experienced",
            graduation_year=2018,
            experience=[
                {
                    "company": "Example Corp",
                    "role": "Senior Software Engineer",
                    "duration": valid_range,
                    "responsibilities": [],
                    "technologies": [],
                    "metrics": [],
                }
            ],
            experience_level="Senior Level",
        )
        assert gre._estimate_verified_experience_months(data["experience"]) == 84
        out = gre._apply_post_processing(data, "")
        assert out["interview_context"]["experience_level"] == "Senior Level"

    for invalid_range in ("13/2019 - 12/2025", "2019-00 - 2025-12", "12/2024 - 01/2020", "2024-12 - 2020-01"):
        assert gre._estimate_verified_experience_months([{"duration": invalid_range}]) == 0


def test_experienced_duration_thresholds_deterministic(monkeypatch):
    fixed_now = datetime(2026, 12, 25, 12, 0, 0)
    monkeypatch.setattr(gre, "_current_reference_datetime", lambda: fixed_now)

    cases = [
        ("Jan 2026 - Dec 2026", "Entry Level"),   # 12 months
        ("Feb 2025 - Dec 2026", "Entry Level"),   # 23 months
        ("Jan 2025 - Dec 2026", "Mid Level"),     # 24 months
        ("Jan 2024 - Dec 2026", "Mid Level"),     # 36 months
        ("Feb 2022 - Dec 2026", "Mid Level"),     # 59 months
        ("Jan 2022 - Dec 2026", "Senior Level"),  # 60 months
    ]
    for duration, expected_level in cases:
        data = _base_payload(
            candidate_category="Experienced",
            graduation_year=2018,
            experience=[
                {
                    "company": "TechNova Solutions",
                    "role": "Software Engineer",
                    "duration": duration,
                    "responsibilities": [],
                    "technologies": [],
                    "metrics": [],
                }
            ],
            experience_level="Unknown",
        )
        out = gre._apply_post_processing(data, "")
        assert out["interview_context"]["experience_level"] == expected_level


def test_experienced_ongoing_present_uses_reference_date_deterministically(monkeypatch):
    monkeypatch.setattr(gre, "_current_reference_datetime", lambda: datetime(2026, 12, 25))
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2024,
        experience=[
            {
                "company": "TechNova Solutions",
                "role": "Software Engineer",
                "duration": "July 2025 – Present",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            }
        ],
        experience_level="Unknown",
    )
    out = gre._apply_post_processing(data, "")
    assert out["interview_context"]["experience_level"] == "Entry Level"

    monkeypatch.setattr(gre, "_current_reference_datetime", lambda: datetime(2027, 6, 1))
    out_later = gre._apply_post_processing(data, "")
    assert out_later["interview_context"]["experience_level"] == "Mid Level"


def test_experienced_groq_override_ignored_and_internships_excluded(monkeypatch):
    monkeypatch.setattr(gre, "_current_reference_datetime", lambda: datetime(2026, 12, 25))
    data = _base_payload(
        candidate_category="Experienced",
        graduation_year=2024,
        experience=[
            {
                "company": "TechNova Solutions",
                "role": "Software Engineer",
                "duration": "Jan 2026 - Dec 2026",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
            {
                "company": "Past Co",
                "role": "Software Engineering Intern",
                "duration": "Jan 2022 - Dec 2025",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
            {
                "company": "Campus Org",
                "role": "Volunteer Lead",
                "duration": "Jan 2020 - Dec 2025",
                "responsibilities": [],
                "technologies": [],
                "metrics": [],
            },
        ],
        experience_level="Senior Level",
    )
    out = gre._apply_post_processing(data, "")
    assert out["interview_context"]["experience_level"] == "Entry Level"


def test_experienced_invalid_or_missing_dates_yield_unknown():
    for bad_duration in (None, "", "13/2024 - 12/2025", "2025-01 - 2024-01"):
        data = _base_payload(
            candidate_category="Experienced",
            graduation_year=2020,
            experience=[
                {
                    "company": "TechNova Solutions",
                    "role": "Software Engineer",
                    "duration": bad_duration,
                    "responsibilities": [],
                    "technologies": [],
                    "metrics": [],
                }
            ],
            experience_level="Mid Level",
        )
        out = gre._apply_post_processing(data, "")
        assert out["interview_context"]["experience_level"] == "Unknown"


def test_local_fallback_applies_same_experience_level_mapping(monkeypatch):
    monkeypatch.setattr(gre, "_current_reference_datetime", lambda: datetime(2026, 12, 25))
    resume = (
        "EDUCATION\nB.Tech CSE, Example University, 2024\n\n"
        "SKILLS\nPython, FastAPI\n\n"
        "EXPERIENCE\nTechNova Solutions\nSoftware Engineer\n"
        "July 2025 - Present\n- Built FastAPI REST APIs.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert fb["candidate_category"] == "Experienced"
    assert fb["interview_context"]["experience_level"] == "Entry Level"


