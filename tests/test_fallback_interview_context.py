from services import groq_resume_extractor as gre


def test_explicit_single_project_domain_populates_primary_domains_and_focus():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "SKILLS\nPython, FastAPI\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Domain: NLP\n"
        "Built legal QA system with Python and FastAPI.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    ic = fb["interview_context"]

    assert ic["primary_domains"] == ["NLP"]
    assert ic["interview_focus"][0] == "NLP"
    assert "Python" in ic["interview_focus"]
    assert "FastAPI" in ic["interview_focus"]


def test_multiple_explicit_project_domains_preserve_order():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "SKILLS\nPython, Go\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Domain: NLP\n"
        "Built legal QA system.\n"
        "Flash Sale Platform\n"
        "Domain: Distributed Systems\n"
        "Built high-concurrency backend.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    ic = fb["interview_context"]

    assert ic["primary_domains"] == ["NLP", "Distributed Systems"]
    assert ic["interview_focus"][:2] == ["NLP", "Distributed Systems"]


def test_duplicate_domains_are_whitespace_normalized_and_case_deduplicated():
    domains, focus = gre._derive_fallback_interview_context(
        projects=[
            {"domain": "  NLP  ", "technologies": []},
            {"domain": "nlp", "technologies": []},
            {"domain": "Distributed   Systems", "technologies": []},
        ],
        experience=[],
        strongest_skills=["Python"],
    )

    assert domains == ["NLP", "Distributed Systems"]
    assert focus == ["NLP", "Distributed Systems", "Python"]


def test_primary_domains_capped_at_five():
    domains, _ = gre._derive_fallback_interview_context(
        projects=[{"domain": f"Domain {i}", "technologies": []} for i in range(1, 8)],
        experience=[],
        strongest_skills=[],
    )

    assert domains == ["Domain 1", "Domain 2", "Domain 3", "Domain 4", "Domain 5"]


def test_technical_skills_without_domain_leave_primary_domains_empty():
    resume = (
        "EDUCATION\n"
        "Bachelor of Technology in Computer Science, 2027\n\n"
        "SKILLS\n"
        "Python, SQL, FastAPI\n"
    )
    fb = gre._build_local_fallback_output(resume)
    ic = fb["interview_context"]

    assert ic["primary_domains"] == []
    assert set(ic["interview_focus"]) == {"Python", "SQL", "FastAPI"}


def test_prose_description_without_domain_does_not_invent_domain():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built a legal document management system using Python.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    ic = fb["interview_context"]

    assert ic["primary_domains"] == []
    assert "Python" in ic["interview_focus"]


def test_project_technologies_contribute_to_interview_focus():
    domains, focus = gre._derive_fallback_interview_context(
        projects=[{"domain": "NLP", "technologies": ["T5", "BERT", "FastAPI"]}],
        experience=[],
        strongest_skills=["Python"],
    )

    assert domains == ["NLP"]
    assert focus == ["NLP", "Python", "T5", "BERT", "FastAPI"]


def test_experience_technologies_contribute_to_interview_focus():
    domains, focus = gre._derive_fallback_interview_context(
        projects=[],
        experience=[{"technologies": ["Docker", "Kubernetes"]}],
        strongest_skills=["Python", "FastAPI"],
    )

    assert domains == []
    assert focus == ["Python", "FastAPI", "Docker", "Kubernetes"]


def test_interview_focus_capped_at_six_and_case_deduplicated():
    domains, focus = gre._derive_fallback_interview_context(
        projects=[{"domain": "NLP", "technologies": ["python", "T5", "BERT", "PyTorch"]}],
        experience=[{"technologies": ["Docker", "Redis", "PostgreSQL"]}],
        strongest_skills=["Python", "FastAPI"],
    )

    assert domains == ["NLP"]
    assert len(focus) == 6
    assert focus == ["NLP", "Python", "FastAPI", "T5", "BERT", "PyTorch"]


def test_insufficient_evidence_returns_empty_domains_and_focus():
    domains, focus = gre._derive_fallback_interview_context(
        projects=[{"domain": None, "technologies": []}],
        experience=[{"technologies": []}],
        strongest_skills=[],
    )

    assert domains == []
    assert focus == []


def test_explicit_and_inferred_project_domains_populate_primary_domains_with_dedupe_and_cap():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Retail BI\n"
        "Domain: data analytics / business intelligence\n"
        "Technologies: SQL, Power BI\n"
        "- Built revenue dashboards.\n"
        "Sales BI\n"
        "Technologies: SQL, MySQL, Power BI\n"
        "- Built category performance dashboards and KPI reporting.\n"
        "DocQA\n"
        "Technologies: Python, T5, BERT\n"
        "- Built document question-answering pipeline.\n"
        "VisionQC\n"
        "Technologies: Python, OpenCV\n"
        "- Built fingerprint ridge extraction pipeline.\n"
        "ReleaseOps\n"
        "Technologies: Jenkins, Docker, SonarQube\n"
        "- Automated CI/CD deployment pipeline.\n"
        "TeamPortal\n"
        "Technologies: React, FastAPI, PostgreSQL\n"
        "- Built responsive web application with REST API endpoints.\n"
        "ChurnGuard\n"
        "Technologies: Python, Scikit-learn, XGBoost\n"
        "- Trained customer churn prediction models.\n"
        "AmbiguousApp\n"
        "Technologies: React, FastAPI, PostgreSQL, Docker, Jenkins, OpenCV\n"
        "- Built web dashboard, CI/CD deployment, and image detection.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    ic = fb["interview_context"]

    assert len(ic["primary_domains"]) == 5
    assert ic["primary_domains"] == [
        "data analytics / business intelligence",
        "Natural Language Processing (NLP)",
        "Computer Vision",
        "DevOps / CI/CD",
        "Full-Stack Web Development",
    ]
    assert all("domain" not in p for p in fb["projects"])

