import pytest

from services import groq_resume_extractor as gre
from services import resume_extractor as rext


@pytest.mark.parametrize(
    "line",
    [
        "Jan 2025 - Dec 2025",
        "2024 - 2025",
        "GitHub Repository",
        "Source Code",
        "Live Demo",
        "Technologies Used",
        "Tech Stack",
        "Python, FastAPI, PostgreSQL",
        "GitHub: https://github.com/example/project",
        "GitHub Repository: https://github.com/example/project",
        "Demo: https://example.com",
        "Live Demo: https://example.com",
        "Source Code: https://github.com/example/project",
    ],
)
def test_metadata_dates_urls_and_skill_lists_are_not_project_headings(line):
    assert not rext._is_project_heading_line(line, current_has_body=False, current_has_name=True)
    assert not rext._is_project_heading_line(line, current_has_body=True, current_has_name=True)


def test_scenario_a_single_project_with_subtitle_and_metadata():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Legal document question-answering system\n"
        "Jan 2025 - Mar 2025\n"
        "GitHub Repository: https://github.com/example/reviewlens\n"
        "Technologies: Python, FastAPI, PostgreSQL\n"
        "Built a legal document retrieval and question-answering system using T5 and BERT.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    projects = fb["projects"]

    assert len(projects) == 1
    assert projects[0]["name"] == "ReviewLens AI"
    for tech in ("Python", "FastAPI", "PostgreSQL", "T5", "BERT"):
        assert tech in projects[0]["technologies"]
    assert any("legal document" in c.lower() for c in projects[0]["contributions"])


def test_scenario_b_two_genuine_projects():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built a legal document retrieval system using Python and FastAPI.\n"
        "Technologies: Python, FastAPI\n"
        "Flash Sale Platform\n"
        "Built a high-concurrency flash sale backend using Redis and Go.\n"
        "Technologies: Go, Redis\n"
    )
    fb = gre._build_local_fallback_output(resume)
    projects = fb["projects"]

    assert len(projects) == 2
    assert [p["name"] for p in projects] == ["ReviewLens AI", "Flash Sale Platform"]


def test_scenario_c_numbered_project_headings():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "1. ReviewLens AI\n"
        "Built a legal document retrieval system using Python.\n"
        "2. Flash Sale Platform\n"
        "Built a flash sale backend using Go and Redis.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    projects = fb["projects"]

    assert len(projects) == 2
    assert [p["name"] for p in projects] == ["ReviewLens AI", "Flash Sale Platform"]


def test_scenario_d_metadata_heavy_single_project_without_empty_names():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Jan 2025 - Mar 2025\n"
        "GitHub: https://github.com/example/reviewlens\n"
        "Live Demo: https://demo.example.com\n"
        "Tech Stack: Python, FastAPI, PostgreSQL\n"
        "Built a legal document retrieval system.\n"
        "Improved query latency by 40%.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    projects = fb["projects"]

    assert len(projects) == 1
    assert projects[0]["name"] == "ReviewLens AI"
    assert all(p["name"] for p in projects)
    for tech in ("Python", "FastAPI", "PostgreSQL"):
        assert tech in projects[0]["technologies"]
    assert any("40%" in m for m in projects[0]["metrics"])


def test_project_domain_metadata_maps_to_domain_without_splitting():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Domain: NLP\n"
        "Technologies: Python, FastAPI, PostgreSQL\n"
        "- Built legal QA system.\n"
        "- Achieved 91.6% accuracy.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    projects = fb["projects"]

    assert len(projects) == 1
    assert projects[0]["name"] == "ReviewLens AI"
    assert "domain" not in projects[0]
    assert fb["interview_context"]["primary_domains"] == ["NLP"]
    for tech in ("Python", "FastAPI", "PostgreSQL"):
        assert tech in projects[0]["technologies"]
    assert any("legal qa" in c.lower() for c in projects[0]["contributions"])
    assert any("91.6%" in m for m in projects[0]["metrics"])


def test_project_without_domain_line_retains_none_domain():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built legal QA system with Python.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    projects = fb["projects"]

    assert len(projects) == 1
    assert projects[0]["name"] == "ReviewLens AI"
    assert "domain" not in projects[0]


def test_multiple_projects_retain_separate_domain_metadata():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Domain: NLP\n"
        "Built legal QA system with Python.\n"
        "Flash Sale Platform\n"
        "Domain: Distributed Systems\n"
        "Built high-concurrency backend with Go and Redis.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    projects = fb["projects"]

    assert len(projects) == 2
    assert projects[0]["name"] == "ReviewLens AI"
    assert "domain" not in projects[0]
    assert projects[1]["name"] == "Flash Sale Platform"
    assert "domain" not in projects[1]
    assert fb["interview_context"]["primary_domains"] == ["NLP", "Distributed Systems"]


@pytest.mark.parametrize(
    "line",
    [
        "Python, FastAPI, PostgreSQL, LangChain, Mistral-7B",
        "Python, FastAPI, ChromaDB, Mistral-7B, Prompt Engineering",
        "Python, OpenCV, Image Processing",
        "Jenkins, SonarQube, Docker",
        "Python, FastAPI, PostgreSQL",
    ],
)
def test_partial_and_full_tech_stack_lines_are_not_project_headings(line):
    assert not rext._is_project_heading_line(line, current_has_body=False, current_has_name=True)
    assert not rext._is_project_heading_line(line, current_has_body=True, current_has_name=True)


def test_comma_separated_project_title_remains_project_heading():
    assert rext._is_project_heading_line(
        "AI Career Platform, Python Edition",
        current_has_body=True,
        current_has_name=True,
    )


@pytest.mark.parametrize(
    "line",
    [
        "Generative AI / Multi-Agent Systems",
        "Machine Learning / Speech Processing",
        "NLP | Full Stack Web Development",
        "Generative AI – Computer Vision",
    ],
)
def test_slash_and_pipe_dash_domain_subtitles_are_recognized(line):
    assert rext._is_domain_or_link_line(line)
    assert not rext._is_project_heading_line(line, current_has_body=False, current_has_name=True)


def test_slash_project_title_and_sentence_are_not_domain_subtitles():
    assert not rext._is_domain_or_link_line("CI/CD Pipeline for Automation Workflows")
    assert not rext._is_domain_or_link_line("Built a client/server tool using Python.")
    assert rext._is_project_heading_line(
        "CI/CD Pipeline for Automation Workflows",
        current_has_body=True,
        current_has_name=True,
    )


def test_resume_a_and_b_projects_retain_technologies_and_contributions_without_splitting():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "The Chamber of Secrets - Multi-Agent AI Debate System\n"
        "Generative AI / Multi-Agent Systems\n"
        "- Built multi-agent debate orchestrator with Python and LangChain.\n"
        "Full-Stack AI Career Guidance System\n"
        "Python, FastAPI, PostgreSQL, LangChain, Mistral-7B\n"
        "- Implemented career guidance APIs.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    projects = fb["projects"]

    assert len(projects) == 2
    assert projects[0]["name"] == "The Chamber of Secrets - Multi-Agent AI Debate System"
    assert "Python" in projects[0]["technologies"]
    assert any("debate orchestrator" in c.lower() for c in projects[0]["contributions"])

    assert projects[1]["name"] == "Full-Stack AI Career Guidance System"
    for tech in ("Python", "FastAPI", "PostgreSQL", "LangChain"):
        assert tech in projects[1]["technologies"]
    assert any("career guidance" in c.lower() for c in projects[1]["contributions"])


def test_synthesized_short_description_omitted_when_detailed_bullet_exists():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "GenAI Mobile App\n"
        "- Developed a Generative AI mobile application using Flutter and Gemini API.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    contributions = fb["projects"][0]["contributions"]

    assert contributions == [
        "Developed a Generative AI mobile application using Flutter and Gemini API."
    ]


@pytest.mark.parametrize(
    "features,expected",
    [
        (["Built REST APIs", "built rest apis"], ["Built REST APIs"]),
        (["Built  REST   APIs", "Built REST APIs"], ["Built  REST   APIs"]),
        (["Built REST APIs.", "Built REST APIs"], ["Built REST APIs."]),
    ],
)
def test_contribution_dedupe_handles_case_whitespace_and_trailing_punctuation(features, expected):
    assert gre._dedupe_project_contributions(None, features) == expected


def test_distinct_contributions_sharing_verbs_and_tech_are_preserved():
    features = [
        "Built FastAPI backend for user authentication.",
        "Built FastAPI backend for real-time analytics.",
    ]
    assert gre._dedupe_project_contributions(None, features) == features


def test_separate_prose_description_and_bullets_are_both_preserved():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Debate Platform\n"
        "An end-to-end multi-agent debate platform.\n"
        "- Built orchestrator with Python and LangChain.\n"
        "- Integrated Gemini API for structured scoring.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    contributions = fb["projects"][0]["contributions"]

    assert contributions == [
        "An end-to-end multi-agent debate platform.",
        "Built orchestrator with Python and LangChain.",
        "Integrated Gemini API for structured scoring.",
    ]


def test_description_not_word_boundary_prefix_is_preserved():
    result = gre._dedupe_project_contributions(
        "Developed a Generative AI app.",
        ["Developed a Generative AI application using Flutter."],
    )
    assert result == [
        "Developed a Generative AI app.",
        "Developed a Generative AI application using Flutter.",
    ]


def test_standalone_unlabelled_skill_stack_excluded_from_contributions_but_kept_in_technologies():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "CI/CD Pipeline Automation\n"
        "Jenkins, SonarQube, Docker\n"
        "- Automated build and quality-gate checks.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    project = fb["projects"][0]

    assert "Jenkins" in project["technologies"]
    assert "Docker" in project["technologies"]
    assert project["contributions"] == ["Automated build and quality-gate checks."]


@pytest.mark.parametrize(
    "line,expected_contrib,expected_techs",
    [
        (
            "Python, FastAPI, PostgreSQL, LangChain, Mistral-7B, Docker Built an LLM-powered career guidance app.",
            "Built an LLM-powered career guidance app.",
            ("Python", "FastAPI", "PostgreSQL", "LangChain", "Docker"),
        ),
        (
            "Python, FastAPI, ChromaDB, Mistral-7B, Prompt Engineering Generated resume-based technical interview questions.",
            "Generated resume-based technical interview questions.",
            ("Python", "FastAPI", "ChromaDB"),
        ),
        (
            "Python, OpenCV, Image Processing Developed a computer-vision pipeline for document scanning.",
            "Developed a computer-vision pipeline for document scanning.",
            ("Python", "OpenCV"),
        ),
    ],
)
def test_concatenated_stack_and_contribution_strips_stack_prefix_only(
    line, expected_contrib, expected_techs
):
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "AI System\n"
        f"{line}\n"
    )
    fb = gre._build_local_fallback_output(resume)
    project = fb["projects"][0]

    for tech in expected_techs:
        assert tech in project["technologies"]
    assert project["contributions"] == [expected_contrib]


@pytest.mark.parametrize(
    "prose",
    [
        "Used Python, FastAPI, and Docker to build scalable backend services.",
        "Built a career guidance API using Python, FastAPI, and PostgreSQL.",
    ],
)
def test_ordinary_prose_with_technologies_is_not_stripped(prose):
    assert rext._strip_leading_skill_stack(prose) == prose


@pytest.mark.parametrize(
    "subtitle",
    [
        "Computer Vision",
        "Generative AI / Multi-Agent Systems",
        "Generative AI | Multi-Agent Systems",
    ],
)
def test_standalone_domain_subtitle_is_captured(subtitle):
    text = (
        "PROJECTS\n"
        "Document Scanner Pipeline\n"
        f"{subtitle}\n"
        "- Built OCR and image preprocessing pipeline with Python and OpenCV.\n"
    )
    sections = rext.parse_resume_sections(text)
    projects = rext.extract_projects(sections)

    assert len(projects) == 1
    assert projects[0]["domain"] == subtitle


def test_explicit_domain_metadata_takes_precedence_over_subtitle():
    text = (
        "PROJECTS\n"
        "Legal QA System\n"
        "Generative AI / Multi-Agent Systems\n"
        "Domain: NLP\n"
        "- Built retrieval pipeline.\n"
    )
    sections = rext.parse_resume_sections(text)
    projects = rext.extract_projects(sections)

    assert len(projects) == 1
    assert projects[0]["domain"] == "NLP"


@pytest.mark.parametrize(
    "link_line",
    [
        "GitHub",
        "GitHub Link",
        "Live Demo",
        "Demo",
        "https://github.com/example/project",
    ],
)
def test_github_and_demo_links_do_not_become_domain(link_line):
    text = (
        "PROJECTS\n"
        "Career Guidance App\n"
        f"{link_line}\n"
        "- Built backend APIs with Python and FastAPI.\n"
    )
    sections = rext.parse_resume_sections(text)
    projects = rext.extract_projects(sections)

    assert len(projects) == 1
    assert projects[0]["domain"] is None


def test_project_without_explicit_domain_or_subtitle_remains_none():
    text = (
        "PROJECTS\n"
        "Automation Workflows\n"
        "Python, FastAPI\n"
        "- Automated internal workflows.\n"
    )
    sections = rext.parse_resume_sections(text)
    projects = rext.extract_projects(sections)

    assert len(projects) == 1
    assert projects[0]["domain"] is None


@pytest.mark.parametrize("heading", ["Technologies Used", "Technologies"])
def test_colonless_tech_heading_followed_by_list_extracts_technologies_only(heading):
    text = (
        "EDUCATION\nB.Tech 2027\n\n"
        "SKILLS\nSQL\n\n"
        "PROJECTS\n"
        "Career Guidance API\n"
        f"{heading}\n"
        "Python, FastAPI, MongoDB, Mistral-7B\n"
        "- Built backend recommendation endpoints.\n"
    )
    sections = rext.parse_resume_sections(text)
    projects = rext.extract_projects(sections)
    direct = rext.extract_direct_skills(sections)

    assert len(projects) == 1
    for tech in ("Python", "FastAPI", "MongoDB", "Mistral-7B"):
        assert tech in projects[0]["technologies"]
        assert tech not in direct
    joined_text = " ".join([projects[0]["description"]] + projects[0]["features_or_contributions"])
    assert heading not in joined_text
    assert "Built backend recommendation endpoints." in projects[0]["features_or_contributions"]


def test_wrapped_technologies_line_extracts_all_technologies_without_leaking():
    text = (
        "PROJECTS\n"
        "Legal QA Platform\n"
        "Technologies: Python, FastAPI,\n"
        "MongoDB, Mistral-7B\n"
        "Built a legal document retrieval pipeline for enterprise teams.\n"
    )
    sections = rext.parse_resume_sections(text)
    projects = rext.extract_projects(sections)

    assert len(projects) == 1
    for tech in ("Python", "FastAPI", "MongoDB", "Mistral-7B"):
        assert tech in projects[0]["technologies"]
    assert "Built a legal document retrieval pipeline for enterprise teams." in projects[0]["description"]
    assert "Mistral-7B" not in projects[0]["description"]
    assert projects[0]["features_or_contributions"] == []


@pytest.mark.parametrize(
    "tech_block",
    [
        "Technologies Used\nPython, FastAPI, MongoDB, Mistral-7B",
        "Technologies\nPython, FastAPI, MongoDB, Mistral-7B",
        "Technologies: Python, FastAPI,\nMongoDB, Mistral-7B",
    ],
)
def test_project_technologies_and_all_skills_stay_consistent(tech_block):
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "SKILLS\nSQL\n\n"
        "PROJECTS\n"
        "Career Guidance API\n"
        f"{tech_block}\n"
        "- Built backend recommendation endpoints.\n"
    )
    analysis = rext.analyze_resume(resume)
    fb = gre._build_local_fallback_output(resume)

    proj_techs = analysis["projects"][0]["technologies"]
    all_fallback_skills = (
        fb["skills"]["programming_languages"]
        + fb["skills"]["frameworks"]
        + fb["skills"]["tools_and_libraries"]
        + fb["skills"]["concepts"]
    )

    assert "Mistral-7B" in proj_techs
    assert "Mistral-7B" in analysis["project_skills"]
    assert "Mistral-7B" in analysis["all_skills"]
    assert "Mistral-7B" in all_fallback_skills
    assert "Mistral-7B" not in analysis["direct_skills"]
    assert "SQL" in analysis["direct_skills"]
    assert len(proj_techs) == len({t.lower() for t in proj_techs})
    assert len(analysis["all_skills"]) == len({s.lower() for s in analysis["all_skills"]})


def test_qualitative_improving_deployment_reliability_stays_contribution_not_metric():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "DeployFlow\n"
        "- Containerized microservices with Docker, improving deployment reliability.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    proj = fb["projects"][0]
    assert proj["metrics"] == []
    assert any("improving deployment reliability" in c.lower() for c in proj["contributions"])


def test_qualitative_reduced_manual_effort_and_increased_efficiency_not_metric():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "AutoOps\n"
        "- Automated release checks. Reduced manual effort and increased efficiency.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    proj = fb["projects"][0]
    assert proj["metrics"] == []
    assert any("reduced manual effort and increased efficiency" in c.lower() for c in proj["contributions"])


def test_quantitative_improved_accuracy_by_40_percent_remains_metric():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "VisionQC\n"
        "- Refined preprocessing pipeline, improved accuracy by 40%.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    proj = fb["projects"][0]
    assert any("40%" in m for m in proj["metrics"])


def test_quantitative_achieved_91_6_percent_accuracy_remains_metric():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "LegalQA\n"
        "- Fine-tuned BERT classifier and achieved 91.6% accuracy.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    proj = fb["projects"][0]
    assert any("91.6% accuracy" in m.lower() for m in proj["metrics"])


def test_mixed_qualitative_and_quantitative_outcomes_preserved_correctly():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "CloudSync\n"
        "- Containerized services with Docker, improving deployment reliability.\n"
        "- Added Redis caching, reducing API latency by 40%.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    proj = fb["projects"][0]
    assert any("40%" in m for m in proj["metrics"])
    assert all("deployment reliability" not in m.lower() for m in proj["metrics"])
    assert any("improving deployment reliability" in c.lower() for c in proj["contributions"])
    assert any("added redis caching" in c.lower() for c in proj["contributions"])


def test_mixed_qualitative_and_quantitative_clause_in_single_sentence():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "CloudSync\n"
        "- Improving deployment reliability and reducing latency by 40%.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    proj = fb["projects"][0]
    assert proj["metrics"] == ["Reducing latency by 40%."]
    assert any("improving deployment reliability" in c.lower() for c in proj["contributions"])
    assert all("deployment reliability" not in m.lower() for m in proj["metrics"])


@pytest.mark.parametrize(
    "heading",
    [
        "ReviewLens AI | Machine Learning",
        "ReviewLens AI - Machine Learning",
        "ReviewLens AI (Machine Learning)",
        "ReviewLens AI: Machine Learning",
    ],
)
def test_inline_project_heading_domain_labels_preserved_in_fallback(heading):
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        f"{heading}\n"
        "- Built legal document QA pipeline with Python and LangChain.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    proj = fb["projects"][0]
    assert proj["name"] == "ReviewLens AI"
    assert "domain" not in proj
    assert fb["interview_context"]["primary_domains"] == ["Machine Learning"]
    assert all("machine learning" not in c.lower() for c in proj["contributions"])
    assert "Machine Learning" not in proj["technologies"]


def test_project_heading_without_recognized_domain_keeps_none_domain():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "ReviewLens AI - Legal Assistant\n"
        "- Built legal document QA pipeline with Python and LangChain.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    proj = fb["projects"][0]
    assert proj["name"] == "ReviewLens AI - Legal Assistant"
    assert "domain" not in proj
    assert fb["interview_context"]["primary_domains"] == []


@pytest.mark.parametrize(
    "project_block,expected_domain",
    [
        (
            "Biometric Matcher\nTechnologies: Python, OpenCV\n- Built fingerprint ridge extraction and image-processing pipeline.\n",
            "Computer Vision",
        ),
        (
            "ReleaseOps\nTechnologies: Jenkins, Docker, SonarQube\n- Automated CI/CD build and deployment checks.\n",
            "DevOps / CI/CD",
        ),
        (
            "Resume Assistant\nTechnologies: Python, ChromaDB, RAG\n- Implemented vector retrieval for resume question-answering.\n",
            "Generative AI",
        ),
        (
            "DocQA\nTechnologies: Python, T5, BERT\n- Built document question-answering pipeline.\n",
            "Natural Language Processing (NLP)",
        ),
        (
            "TeamPortal\nTechnologies: React, FastAPI, PostgreSQL\n- Built responsive web application with REST API endpoints.\n",
            "Full-Stack Web Development",
        ),
        (
            "ChurnGuard\nTechnologies: Python, Scikit-learn, XGBoost\n- Trained customer churn prediction and classification models.\n",
            "Machine Learning",
        ),
    ],
)
def test_conservative_project_domain_inference_by_evidence(project_block, expected_domain):
    resume = f"EDUCATION\nB.Tech 2027\n\nPROJECTS\n{project_block}"
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    assert "domain" not in fb["projects"][0]
    assert fb["interview_context"]["primary_domains"] == [expected_domain]


def test_explicit_inline_and_metadata_domains_override_inference():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Biometric Matcher\n"
        "Domain: Embedded Systems\n"
        "Technologies: Python, OpenCV\n"
        "- Built fingerprint ridge extraction and image-processing pipeline.\n"
        "ReleaseOps | Cloud Computing\n"
        "Technologies: Jenkins, Docker, SonarQube\n"
        "- Automated CI/CD build and deployment checks.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert "domain" not in fb["projects"][0]
    assert "domain" not in fb["projects"][1]
    assert fb["interview_context"]["primary_domains"] == ["Embedded Systems", "Cloud Computing"]


def test_title_only_generic_tech_and_ambiguous_projects_remain_none_domain():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Generative AI Computer Vision Platform\n"
        "Technologies: Python, FastAPI\n"
        "- Built internal service endpoints.\n"
        "OmniPlatform\n"
        "Technologies: React, FastAPI, PostgreSQL, Docker, Jenkins, OpenCV\n"
        "- Built responsive web dashboard with REST APIs, CI/CD deployment, and image detection.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert "domain" not in fb["projects"][0]
    assert "domain" not in fb["projects"][1]
    assert fb["interview_context"]["primary_domains"] == []


def test_models_and_algorithms_metadata_extracted_without_polluting_candidate_skills():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Churn Predictor\n"
        "Models: Decision Tree, Random Forest, CustomUnrecognizedAlgo\n"
        "- Built churn scoring workflow.\n"
        "Fraud Detector\n"
        "Algorithms: Logistic Regression, SVM\n"
        "- Evaluated classification thresholds.\n"
    )
    analysis = rext.analyze_resume(resume)
    projects = analysis["projects"]
    assert projects[0]["models_or_algorithms"] == ["Decision Tree", "Random Forest"]
    assert projects[0]["technologies"] == []
    assert projects[1]["models_or_algorithms"] == ["Logistic Regression", "SVM"]
    assert projects[1]["technologies"] == []
    for algo in ("Decision Tree", "Random Forest", "Logistic Regression", "SVM"):
        assert algo not in analysis["all_skills"]


def test_technologies_plus_models_metadata_and_wrapped_lists_preserve_algorithms():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Customer Retention\n"
        "Technologies: Python, Scikit-learn\n"
        "Models: Decision Tree\n"
        "- Trained retention model.\n"
        "Demand Forecaster\n"
        "Technologies: Python, Pandas,\n"
        "Decision Tree, Gradient Boosting\n"
        "- Forecasted weekly demand.\n"
    )
    analysis = rext.analyze_resume(resume)
    p0, p1 = analysis["projects"]
    assert p0["technologies"] == ["Python", "Scikit-learn"]
    assert p0["models_or_algorithms"] == ["Decision Tree"]
    assert "Decision Tree" not in analysis["all_skills"]

    assert p1["technologies"] == ["Python", "Pandas"]
    assert p1["models_or_algorithms"] == ["Decision Tree", "Gradient Boosting"]
    assert "Python" in analysis["all_skills"]
    assert "Pandas" in analysis["all_skills"]
    assert "Gradient Boosting" not in analysis["all_skills"]

    fb = gre._build_local_fallback_output(resume)
    assert "Decision Tree" in fb["projects"][0]["technologies"]
    assert "Gradient Boosting" in fb["projects"][1]["technologies"]


def test_classical_algorithm_in_prose_extracted_and_generic_tree_ignored():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Churn Scoring\n"
        "- Trained a Decision Tree classifier with Linear Regression and K-Means clustering.\n"
        "DSA Visualizer\n"
        "- Built a binary search tree visualizer for interview prep.\n"
    )
    analysis = rext.analyze_resume(resume)
    p0, p1 = analysis["projects"]
    assert p0["models_or_algorithms"] == ["Decision Tree", "Linear Regression", "K-Means"]
    for algo in ("Decision Tree", "Linear Regression", "K-Means"):
        assert algo not in analysis["all_skills"]
    assert p1["models_or_algorithms"] == []
    assert p1["technologies"] == []
    assert "tree" not in [s.lower() for s in analysis["all_skills"]]


@pytest.mark.parametrize(
    "project_block,expected_domain",
    [
        (
            "Retail Tracker\nTechnologies: SQL, MySQL, Power BI\n- Built revenue analysis and category performance dashboards with SLA monitoring.\n",
            "Data Analytics / Business Intelligence",
        ),
        (
            "Retention Insights\nTechnologies: Python, Pandas, Power BI\n- Analyzed customer behavior, drop-off drivers, and dashboard reporting.\n",
            "Data Analytics / Business Intelligence",
        ),
        (
            "Inventory DB\nTechnologies: SQL, MySQL\n- Implemented database queries and CRUD operations.\n",
            None,
        ),
        (
            "Batch ETL\nTechnologies: Python, Pandas, NumPy\n- Ran generic data processing pipelines.\n",
            None,
        ),
        (
            "Market EDA\nTechnologies: Python, Pandas, NumPy, Matplotlib\n- Performed exploratory data analysis with statistical summaries and data visualization.\n",
            "Data Analytics / Business Intelligence",
        ),
        (
            "Plot Only\nTechnologies: Python, Matplotlib\n- Performed exploratory data analysis and data visualization.\n",
            None,
        ),
        (
            "Risk Classifier\nTechnologies: Python, Pandas, Scikit-learn\nModels: Logistic Regression, Decision Tree\n- Trained and evaluated prediction and classification models.\n",
            "Machine Learning",
        ),
        (
            "Churn Hybrid\nTechnologies: Power BI, Scikit-learn\nModels: Decision Tree\n- Built dashboard reporting and customer churn prediction models.\n",
            None,
        ),
    ],
)
def test_data_analytics_bi_vs_ml_and_negative_domain_inference(project_block, expected_domain):
    resume = f"EDUCATION\nB.Tech 2027\n\nPROJECTS\n{project_block}"
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    assert "domain" not in fb["projects"][0]
    assert fb["interview_context"]["primary_domains"] == ([expected_domain] if expected_domain else [])


def test_explicit_domain_overrides_bi_inference_and_populates_primary_domains():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Retail Tracker\n"
        "Domain: E-Commerce Operations\n"
        "Technologies: SQL, MySQL, Power BI\n"
        "- Built revenue analysis and category performance dashboards.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert "domain" not in fb["projects"][0]
    assert fb["interview_context"]["primary_domains"] == ["E-Commerce Operations"]


def test_specific_domain_preserved_when_bi_tool_or_dashboard_also_present():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "OpsMonitor\n"
        "Technologies: Jenkins, Docker, Power BI\n"
        "- Automated CI/CD deployment pipeline and SLA monitoring dashboard.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert "domain" not in fb["projects"][0]
    assert fb["interview_context"]["primary_domains"] == ["DevOps / CI/CD"]


@pytest.mark.parametrize(
    "project_block,expected_domain",
    [
        (
            "Semantic Index\nTechnologies: Python, FAISS\n- Built embeddings, semantic search, and information retrieval pipeline.\n",
            None,
        ),
        (
            "SupportBot\nTechnologies: Python, GPT, LangChain\n- Built conversational AI chatbot with prompt engineering.\n",
            "Generative AI",
        ),
        (
            "OpinionMiner\nTechnologies: Python, NLTK, spaCy, BERT\n- Implemented tokenization, sentiment analysis, and text classification.\n",
            "Natural Language Processing (NLP)",
        ),
        (
            "BriefGen\nTechnologies: Python, T5, Transformers\n- Built document summarization pipeline.\n",
            "Natural Language Processing (NLP)",
        ),
        (
            "PolicyRAG\nTechnologies: Python, LangChain, ChromaDB, BERT\n- Implemented RAG vector retrieval for document question-answering.\n",
            "Generative AI",
        ),
        (
            "HybridNLP\nTechnologies: Python, LangChain, ChromaDB, BERT\n- Built RAG pipeline with NER and text classification.\n",
            None,
        ),
    ],
)
def test_genai_and_nlp_refinement_cases(project_block, expected_domain):
    resume = f"EDUCATION\nB.Tech 2027\n\nPROJECTS\n{project_block}"
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    assert "domain" not in fb["projects"][0]
    assert fb["interview_context"]["primary_domains"] == ([expected_domain] if expected_domain else [])


def test_standalone_dates_and_date_metadata_do_not_leak_into_projects():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Telemetry Collector\n"
        "October 2026\n"
        "Project Period: 2025\n"
        "Timeline: Jan 2025 - Mar 2025\n"
        "Built telemetry ingestion pipeline in 2025 using Python.\n"
        "- Reduced ingestion errors by 25%.\n"
        "2024 - 2025\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 1
    proj = fb["projects"][0]
    assert proj["name"] == "Telemetry Collector"
    joined_contribs = " ".join(proj["contributions"]).lower()
    assert "october 2026" not in joined_contribs
    assert "project period" not in joined_contribs
    assert "2024 - 2025" not in joined_contribs
    assert any("2025 using python" in c.lower() for c in proj["contributions"])


def test_pipe_and_date_prefixed_technology_lines_preserve_tech_without_false_headings():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "API Gateway\n"
        "October 2025 | Python | FastAPI\n"
        "- Built rate-limited gateway endpoints.\n"
        "Churn Predictor\n"
        "Python | Pandas | Scikit-learn\n"
        "- Trained churn classification pipeline.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 2
    assert fb["projects"][0]["name"] == "API Gateway"
    assert "Python" in fb["projects"][0]["technologies"]
    assert "FastAPI" in fb["projects"][0]["technologies"]
    assert all("october 2025" not in c.lower() for c in fb["projects"][0]["contributions"])

    assert fb["projects"][1]["name"] == "Churn Predictor"
    for tech in ("Python", "Pandas", "Scikit-learn"):
        assert tech in fb["projects"][1]["technologies"]


def test_unbulleted_subtitles_and_consecutive_headings_handled_accurately():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Customer Churn Analysis\n"
        "Customer Retention and Predictive Analytics\n"
        "Analyzed customer records to identify churn patterns.\n"
        "VisionQC\n"
        "Final Year Project\n"
        "Machine Learning\n"
        "- Built defect detection pipeline with OpenCV.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 2

    p0, p1 = fb["projects"]
    assert p0["name"] == "Customer Churn Analysis"
    assert any("analyzed customer records" in c.lower() for c in p0["contributions"])

    assert p1["name"] == "VisionQC"
    assert "domain" not in p1
    assert fb["interview_context"]["primary_domains"] == ["Machine Learning"]
    assert all("final year project" not in c.lower() for c in p1["contributions"])
    assert any("defect detection" in c.lower() for c in p1["contributions"])


def test_inline_colon_subtitle_and_mixed_subtitle_tech_metadata_do_not_split():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "InsightScope: Competitive Intelligence & Business Cases\n"
        "October 2026\n"
        "Evidence-Backed Problem Discovery & Solution Sizing, Claude, ChatGPT, RICE\n"
        "- Synthesized public customer feedback using Claude and ChatGPT.\n"
        "- Converted raw findings into RICE-prioritized business cases.\n"
        "StoreMetrics Dashboard\n"
        "May 2026\n"
        "Commercial KPI Diagnostics & Opportunity Sizing, SQL (MySQL), Power BI, MS Excel\n"
        "- Built interactive Power BI dashboards across revenue and SLA metrics.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 2

    p0, p1 = fb["projects"]
    assert p0["name"] == "InsightScope"
    assert "Claude" in p0["technologies"]
    assert "ChatGPT" in p0["technologies"]
    assert "RICE" not in p0["technologies"]
    assert all("competitive intelligence" not in c.lower() for c in p0["contributions"])
    assert all("evidence-backed" not in c.lower() for c in p0["contributions"])
    assert any("synthesized public customer feedback" in c.lower() for c in p0["contributions"])
    assert any("rice-prioritized" in c.lower() for c in p0["contributions"])

    assert p1["name"] == "StoreMetrics Dashboard"
    for tech in ("SQL", "MySQL", "Power BI", "MS Excel"):
        assert tech in p1["technologies"]
    assert all("commercial kpi diagnostics" not in c.lower() for c in p1["contributions"])
    assert any("built interactive power bi dashboards" in c.lower() for c in p1["contributions"])


def test_quantitative_count_stops_before_subordinating_conjunctions_and_preserves_parenthetical_metric():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Retention Analytics\n"
        "- Examined 3,300+ customer records while learning Python (Pandas, Scikit-learn, Matplotlib) "
        "to identify churn drivers (91.6% Decision Tree accuracy) and presented clear Power BI summaries "
        "for stakeholder decisions.\n"
        "Support Triage\n"
        "- Processed 1,500+ support tickets that required automated routing, improving triage speed by 30%.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 2

    p0, p1 = fb["projects"]
    assert "3,300+ customer records" in p0["metrics"]
    assert all("records while" not in m.lower() for m in p0["metrics"])
    assert "91.6% Decision Tree accuracy" in p0["metrics"]
    assert len(p0["metrics"]) == len({m.lower() for m in p0["metrics"]})
    assert any(
        "examined 3,300+ customer records while learning python" in c.lower()
        and "identify churn drivers and presented clear power bi summaries" in c.lower()
        for c in p0["contributions"]
    )

    assert "1,500+ support tickets" in p1["metrics"]
    assert all("tickets that" not in m.lower() for m in p1["metrics"])
    assert any("30%" in m for m in p1["metrics"])
    assert any("processed 1,500+ support tickets that required automated routing" in c.lower() for c in p1["contributions"])


def test_mixed_subtitle_with_proficiency_prefixed_tech_does_not_leak_and_preserves_prose():
    resume = (
        "EDUCATION\nB.Tech 2027\n\n"
        "PROJECTS\n"
        "Behavior Analytics\n"
        "March 2026\n"
        "Risk Segmentation & Visual Reporting, Learning Python, Power BI\n"
        "- Examined customer records while learning Python and Power BI.\n"
        "Sales Diagnostics\n"
        "Commercial KPI Diagnostics & Opportunity Sizing, SQL (MySQL), Power BI, MS Excel\n"
        "- Built revenue dashboards.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    assert len(fb["projects"]) == 2

    p0, p1 = fb["projects"]
    assert p0["name"] == "Behavior Analytics"
    assert "Python" in p0["technologies"]
    assert "Power BI" in p0["technologies"]
    assert "Learning Python" not in p0["technologies"]
    assert all("risk segmentation" not in c.lower() for c in p0["contributions"])
    assert any("examined customer records while learning python" in c.lower() for c in p0["contributions"])

    assert p1["name"] == "Sales Diagnostics"
    for tech in ("SQL", "MySQL", "Power BI", "MS Excel"):
        assert tech in p1["technologies"]
    assert all("commercial kpi diagnostics" not in c.lower() for c in p1["contributions"])



















