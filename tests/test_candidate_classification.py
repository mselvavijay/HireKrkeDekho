from datetime import datetime

import pytest

from services.groq_resume_extractor import (
    _has_verified_experience,
    normalize_candidate_category,
)


def test_student_with_internship_only_is_internship_experienced():
    future_year = datetime.now().year + 1
    payload = {
        "candidate_category": "Fresher",
        "graduation_year": future_year,
        "experience": [
            {
                "company": "HireKrkeDekho",
                "role": "AI Product and Growth Intern",
                "duration": f"Dec {datetime.now().year} – Present",
            }
        ],
    }

    normalize_candidate_category(payload)

    assert payload["candidate_category"] == "Internship Experienced"


def test_graduate_with_multiple_internships_only_is_internship_experienced():
    past_year = datetime.now().year - 1
    payload = {
        "candidate_category": "Fresher",
        "graduation_year": past_year,
        "experience": [
            {
                "company": "Example Corp",
                "role": "Software Engineering Intern",
                "duration": f"May {past_year} – Aug {past_year}",
            },
            {
                "company": "Beta Labs",
                "role": "Data Science Intern",
                "duration": f"Sep {past_year} – Dec {past_year}",
            },
        ],
    }

    normalize_candidate_category(payload)

    assert payload["candidate_category"] == "Internship Experienced"


def test_student_with_projects_only_is_fresher():
    future_year = datetime.now().year + 1
    payload = {
        "candidate_category": "Experienced",
        "graduation_year": future_year,
        "experience": [],
    }

    normalize_candidate_category(payload)

    assert payload["candidate_category"] == "Fresher"


def test_needs_review_employment_does_not_qualify():
    payload = {
        "candidate_category": "Experienced",
        "graduation_year": datetime.now().year - 1,
        "experience": [
            {
                "company": "Future Corp",
                "role": "Software Engineer",
                "needs_review": True,
            },
            {
                "company": "Missing Role Corp",
                "role": "",
            },
        ],
    }

    normalize_candidate_category(payload)

    assert payload["candidate_category"] == "Fresher"


def test_graduate_with_full_time_software_engineer_is_experienced():
    past_year = datetime.now().year - 2
    payload = {
        "candidate_category": "Fresher",
        "graduation_year": past_year,
        "experience": [
            {
                "company": "Example Corp",
                "role": "Software Engineer",
                "duration": f"Jul {past_year} – Present",
            }
        ],
    }

    normalize_candidate_category(payload)

    assert payload["candidate_category"] == "Experienced"


def test_working_professional_pursuing_future_degree_is_experienced():
    future_year = datetime.now().year + 1
    payload = {
        "candidate_category": "Fresher",
        "graduation_year": future_year,
        "experience": [
            {
                "company": "Example Corp",
                "role": "Backend Engineer",
                "duration": f"Jan {datetime.now().year - 2} – Present",
            }
        ],
    }

    normalize_candidate_category(payload)

    assert payload["candidate_category"] == "Experienced"


def test_mixed_internship_and_full_time_experience_is_experienced():
    future_year = datetime.now().year + 1
    payload = {
        "candidate_category": "Fresher",
        "graduation_year": future_year,
        "experience": [
            {
                "company": "HireKrkeDekho",
                "role": "AI Product and Growth Intern",
            },
            {
                "company": "Example Corp",
                "role": "Software Engineer",
            },
        ],
    }

    normalize_candidate_category(payload)

    assert payload["candidate_category"] == "Experienced"


@pytest.mark.parametrize(
    "role",
    [
        "AI Product and Growth Intern",
        "Software Engineering Internship",
        "Graduate Trainee",
        "Software Apprentice",
        "Engineering Apprenticeship",
        "Co-op Software Engineer",
    ],
)
def test_internship_roles_are_not_verified_full_time_experience(role):
    assert not _has_verified_experience([{"company": "Example Corp", "role": role}])


def test_missing_company_is_not_verified():
    assert not _has_verified_experience([{"company": "", "role": "Software Engineer"}])
    assert not _has_verified_experience([{"company": None, "role": "Software Engineer"}])


def test_missing_role_is_not_verified():
    assert not _has_verified_experience([{"company": "Example Corp", "role": ""}])
    assert not _has_verified_experience([{"company": "Example Corp", "role": None}])


def test_needs_review_record_is_not_verified():
    assert not _has_verified_experience(
        [{"company": "Example Corp", "role": "Software Engineer", "needs_review": True}]
    )


def test_empty_experience_list_is_not_verified():
    assert not _has_verified_experience([])
