from services import groq_resume_extractor as gre


def _base_payload(
    *,
    programming_languages: list[str] | None = None,
    frameworks: list[str] | None = None,
    tools_and_libraries: list[str] | None = None,
    concepts: list[str] | None = None,
    strongest_skills: list[str] | None = None,
) -> dict:
    return {
        "status": "valid",
        "candidate_category": "Fresher",
        "graduation_year": 2027,
        "skills": {
            "programming_languages": programming_languages if programming_languages is not None else [],
            "frameworks": frameworks if frameworks is not None else [],
            "tools_and_libraries": tools_and_libraries if tools_and_libraries is not None else [],
            "concepts": concepts if concepts is not None else [],
        },
        "experience": [],
        "projects": [],
        "achievements": [],
        "interview_context": {
            "experience_level": "Entry Level",
            "primary_domains": [],
            "strongest_skills": strongest_skills if strongest_skills is not None else [],
            "interview_focus": [],
        },
    }


def test_duplicate_python_across_categories_keeps_highest_priority_occurrence():
    data = _base_payload(
        programming_languages=["Python"],
        frameworks=["FastAPI", "python"],
        tools_and_libraries=["PYTHON", "Docker"],
        concepts=["  Python  ", "REST APIs"],
        strongest_skills=["Python"],
    )
    out = gre._apply_post_processing(data, "")

    assert out["skills"]["programming_languages"] == ["Python"]
    assert out["skills"]["frameworks"] == ["FastAPI"]
    assert out["skills"]["tools_and_libraries"] == ["Docker"]
    assert out["skills"]["concepts"] == ["REST APIs"]


def test_same_category_duplicates_and_whitespace_variants_preserve_first_casing():
    data = _base_payload(
        programming_languages=["  python  ", "Python", "PYTHON", "Java", "JavaScript"],
        concepts=["REST   API", "rest api", "REST APIs"],
    )
    out = gre._apply_post_processing(data, "")

    assert out["skills"]["programming_languages"] == ["python", "Java", "JavaScript"]
    assert out["skills"]["concepts"] == ["REST API", "REST APIs"]


def test_strongest_skills_deduplicated_whitespace_normalized_and_capped_at_five():
    data = _base_payload(
        programming_languages=["Python", "Java", "SQL"],
        frameworks=["FastAPI", "React"],
        tools_and_libraries=["Docker", "Git"],
        strongest_skills=[
            "  Python  ",
            "python",
            "FastAPI",
            "SQL",
            "Docker",
            "React",
            "Git",
            "Java",
        ],
    )
    out = gre._apply_post_processing(data, "")

    assert out["interview_context"]["strongest_skills"] == [
        "Python",
        "FastAPI",
        "SQL",
        "Docker",
        "React",
    ]


def test_missing_interview_context_handled_safely_by_normalize_groq_skills():
    data = {
        "skills": {
            "programming_languages": ["Python", "python"],
            "frameworks": [],
            "tools_and_libraries": ["Python"],
            "concepts": [],
        }
    }
    gre.normalize_groq_skills(data)

    assert data["skills"]["programming_languages"] == ["Python"]
    assert data["skills"]["tools_and_libraries"] == []


def test_empty_skill_lists_remain_valid_after_post_processing():
    data = _base_payload()
    out = gre._apply_post_processing(data, "")

    assert out["skills"] == {
        "programming_languages": [],
        "frameworks": [],
        "tools_and_libraries": [],
        "concepts": [],
    }
    assert out["interview_context"]["strongest_skills"] == []


def test_unsupported_strongest_skill_is_removed_while_supported_ones_remain():
    data = _base_payload(
        programming_languages=["Python"],
        frameworks=["FastAPI"],
        strongest_skills=["Kubernetes", "  python  ", "FastAPI", "GraphQL"],
    )
    out = gre._apply_post_processing(data, "")

    assert out["interview_context"]["strongest_skills"] == ["python", "FastAPI"]


def test_project_and_experience_only_technologies_support_strongest_skills():
    data = _base_payload(
        programming_languages=["Python"],
        strongest_skills=["Python", "T5", "Docker", "UnsupportedTool"],
    )
    data["projects"] = [
        {
            "name": "ReviewLens AI",
            "technologies": ["  T5  "],
            "contributions": ["Built QA model"],
            "metrics": [],
        }
    ]
    data["experience"] = [
        {
            "company": "Example Corp",
            "role": "Software Engineer",
            "duration": "2024 - Present",
            "responsibilities": [],
            "technologies": ["Docker"],
            "metrics": [],
        }
    ]
    out = gre._apply_post_processing(data, "")

    assert out["interview_context"]["strongest_skills"] == ["Python", "T5", "Docker"]


def test_typo_corrected_skill_in_categories_is_retained_in_strongest_skills():
    data = _base_payload(
        programming_languages=["Python"],
        strongest_skills=["Python"],
    )
    out = gre._apply_post_processing(
        data,
        "EDUCATION\nB.Tech 2027\nSKILLS\nPyhton\n",
    )

    assert out["skills"]["programming_languages"] == ["Python"]
    assert out["interview_context"]["strongest_skills"] == ["Python"]


def test_malformed_projects_experience_and_interview_context_do_not_crash():
    data = {
        "skills": {
            "programming_languages": ["Python"],
            "frameworks": [],
            "tools_and_libraries": [],
            "concepts": [],
        },
        "projects": ["not-a-dict", {"technologies": "not-a-list"}],
        "experience": None,
        "interview_context": {"strongest_skills": ["Python", "AbsentSkill"]},
    }
    gre.normalize_groq_skills(data)

    assert data["interview_context"]["strongest_skills"] == ["Python"]


def test_unbalanced_parentheses_sanitized_while_balanced_and_special_chars_preserved():
    data = _base_payload(
        programming_languages=["Programming Languages Python", "C++"],
        frameworks=["Backend & Frameworks FastAPI", "Frameworks & Libraries FastAPI"],
        tools_and_libraries=["Vector Databases (FAISS", "ChromaDB)", "Tools & Cloud Docker"],
        concepts=[
            "Large Language Models (LLMs)",
            "Data Structures",
            "Data Engineering",
            "Data Science",
            "CI/CD",
            "REST APIs",
        ],
        strongest_skills=["Vector Databases (FAISS", "ChromaDB)", "Backend & Frameworks FastAPI"],
    )
    out = gre._apply_post_processing(data, "")

    assert out["skills"]["programming_languages"] == ["Python", "C++"]
    assert out["skills"]["frameworks"] == ["FastAPI"]
    assert out["skills"]["tools_and_libraries"] == ["FAISS", "ChromaDB", "Docker"]
    assert out["skills"]["concepts"] == [
        "Large Language Models (LLMs)",
        "Data Structures",
        "Data Engineering",
        "Data Science",
        "CI/CD",
        "REST APIs",
    ]
    assert out["interview_context"]["strongest_skills"] == ["FAISS", "ChromaDB", "FastAPI"]


def test_unrepairable_malformed_skill_is_rejected_from_categories_and_strongest_skills():
    data = _base_payload(
        programming_languages=["Python", "Unrecognized (Broken"],
        strongest_skills=["Unrecognized (Broken", "Python"],
    )
    out = gre._apply_post_processing(data, "")

    assert out["skills"]["programming_languages"] == ["Python"]
    assert out["interview_context"]["strongest_skills"] == ["Python"]


