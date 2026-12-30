import copy

from services.groq_resume_extractor import (
    _apply_post_processing,
    _build_local_fallback_output,
)
from services.resume_extractor import extract_projects, parse_resume_sections


def _base_payload(projects=None, experience=None, primary_domains=None):
    return {
        "status": "valid",
        "candidate_category": "Fresher",
        "graduation_year": 2026,
        "skills": {
            "programming_languages": ["Python"],
            "frameworks": [],
            "tools_and_libraries": [],
            "concepts": [],
        },
        "experience": copy.deepcopy(experience or []),
        "projects": copy.deepcopy(projects or []),
        "achievements": [],
        "interview_context": {
            "experience_level": "Entry Level",
            "primary_domains": list(primary_domains or []),
            "strongest_skills": ["Python"],
            "interview_focus": ["Python"],
        },
    }


def test_devops_synonym_normalizes_in_primary_domains_when_supported():
    payload = _base_payload(
        projects=[
            {
                "name": "Pipeline Engine",
                "technologies": ["Docker", "Jenkins", "SonarQube"],
                "contributions": ["Automated CI/CD build and deployment pipelines."],
                "metrics": [],
            }
        ],
        primary_domains=["DevOps"],
    )
    result = _apply_post_processing(payload, "")
    assert "domain" not in result["projects"][0]
    assert result["interview_context"]["primary_domains"] == ["DevOps / CI/CD"]


def test_nlp_synonym_normalizes_in_primary_domains_when_supported():
    payload = _base_payload(
        projects=[
            {
                "name": "Doc Analyzer",
                "technologies": ["Python", "spaCy", "BERT"],
                "contributions": ["Built text classification and sentiment analysis pipeline."],
                "metrics": [],
            }
        ],
        primary_domains=["NLP"],
    )
    result = _apply_post_processing(payload, "")
    assert "domain" not in result["projects"][0]
    assert result["interview_context"]["primary_domains"] == ["Natural Language Processing (NLP)"]


def test_narrow_task_label_replaced_by_computer_vision_in_primary_domains():
    payload = _base_payload(
        projects=[
            {
                "name": "Biometric Matcher",
                "technologies": ["Python", "OpenCV"],
                "contributions": ["Performed fingerprint ridge enhancement and image segmentation."],
                "metrics": [],
            }
        ],
        primary_domains=["Fingerprint Extraction"],
    )
    result = _apply_post_processing(payload, "")
    assert "domain" not in result["projects"][0]
    assert result["interview_context"]["primary_domains"] == ["Computer Vision"]


def test_application_purpose_labels_rejected_without_sufficient_evidence():
    payload = _base_payload(
        projects=[
            {
                "name": "Career Guidance Advisor",
                "technologies": ["Claude", "ChatGPT"],
                "contributions": ["Helped users organize study plans."],
                "metrics": [],
            },
            {
                "name": "Hiring Assistant",
                "technologies": ["Python", "FastAPI"],
                "contributions": ["Built candidate intake forms."],
                "metrics": [],
            },
        ],
        primary_domains=["Career Guidance", "Hiring Assistant", "Hiring"],
    )
    result = _apply_post_processing(payload, "")
    assert all("domain" not in p for p in result["projects"])
    assert result["interview_context"]["primary_domains"] == []


def test_application_purpose_replaced_when_technical_evidence_sufficient():
    payload = _base_payload(
        projects=[
            {
                "name": "Career Guidance Portal",
                "technologies": ["React", "FastAPI", "PostgreSQL"],
                "contributions": ["Built a full-stack web application with REST API endpoints."],
                "metrics": [],
            }
        ],
        primary_domains=["Career Guidance"],
    )
    result = _apply_post_processing(payload, "")
    assert "domain" not in result["projects"][0]
    assert result["interview_context"]["primary_domains"] == ["Full-Stack Web Development"]


def test_valid_explicit_technical_domains_preserved_in_primary_domains_when_supported():
    payload = _base_payload(
        projects=[
            {
                "name": "API Gateway",
                "technologies": ["FastAPI", "PostgreSQL", "Redis"],
                "contributions": ["Designed REST API endpoints and database caching."],
                "metrics": [],
            },
            {
                "name": "Cluster Coordinator",
                "technologies": ["Go", "gRPC"],
                "contributions": ["Implemented consensus replication across worker nodes."],
                "metrics": [],
            },
        ],
        primary_domains=["Backend Development", "Distributed Systems"],
    )
    result = _apply_post_processing(payload, "")
    assert all("domain" not in p for p in result["projects"])
    assert result["interview_context"]["primary_domains"] == [
        "Backend Development",
        "Distributed Systems",
    ]


def test_rag_llm_claude_chatgpt_langchain_alone_do_not_force_generative_ai():
    payload = _base_payload(
        projects=[
            {
                "name": "Doc Index",
                "technologies": ["Python", "RAG", "LLM"],
                "contributions": ["Structured internal metadata records."],
                "metrics": [],
            },
            {
                "name": "Search Index",
                "technologies": ["Python", "LangChain", "ChromaDB"],
                "contributions": ["Implemented semantic search and vector retrieval."],
                "metrics": [],
            },
            {
                "name": "Prompt Helper",
                "technologies": ["Claude", "ChatGPT"],
                "contributions": ["Reviewed customer feedback notes."],
                "metrics": [],
            },
        ],
        primary_domains=["Generative AI"],
    )
    result = _apply_post_processing(payload, "")
    assert all("domain" not in p for p in result["projects"])
    assert result["interview_context"]["primary_domains"] == []


def test_primary_domains_normalized_deduplicated_and_drop_ungrounded_automation():
    payload = _base_payload(
        projects=[
            {
                "name": "P1",
                "technologies": ["Docker", "Jenkins"],
                "contributions": ["Automated CI/CD pipelines."],
                "metrics": [],
            },
            {
                "name": "P2",
                "technologies": ["Python", "Scikit-learn"],
                "contributions": ["Trained classification model for churn prediction."],
                "metrics": [],
            },
            {
                "name": "P3",
                "technologies": ["OpenCV"],
                "contributions": ["Implemented image segmentation."],
                "metrics": [],
            },
            {
                "name": "P4",
                "technologies": ["FastAPI", "PostgreSQL"],
                "contributions": ["Built REST API endpoints."],
                "metrics": [],
            },
            {
                "name": "P5",
                "technologies": ["Power BI", "SQL"],
                "contributions": ["Built revenue analysis dashboard."],
                "metrics": [],
            },
            {
                "name": "P6",
                "technologies": ["spaCy", "NLTK"],
                "contributions": ["Built sentiment analysis pipeline."],
                "metrics": [],
            },
        ],
        primary_domains=[
            "devops",
            "DevOps / CI/CD",
            "Automation",
            "AI/ML",
            "Machine Learning",
            "Computer Vision",
            "Backend",
            "BI",
            "NLP",
        ],
    )
    result = _apply_post_processing(payload, "")
    assert all("domain" not in p for p in result["projects"])
    primary = result["interview_context"]["primary_domains"]
    assert "Automation" not in primary
    assert len(primary) == 5
    assert primary == [
        "DevOps / CI/CD",
        "Machine Learning",
        "Computer Vision",
        "Backend Development",
        "Data Analytics / Business Intelligence",
    ]


def test_primary_domains_include_supported_project_and_employment_domains():
    payload = _base_payload(
        projects=[
            {
                "name": "Vision App",
                "technologies": ["Python", "OpenCV"],
                "contributions": ["Built object detection pipeline for video frames."],
                "metrics": [],
            }
        ],
        experience=[
            {
                "company": "Acme Corp",
                "role": "DevOps Intern",
                "duration": "Jan 2025 - Jun 2025",
                "needs_review": False,
                "responsibilities": ["Maintained CI/CD deployment pipelines."],
                "technologies": ["Docker", "Jenkins"],
                "metrics": [],
            }
        ],
        primary_domains=[],
    )
    result = _apply_post_processing(payload, "")
    assert "domain" not in result["projects"][0]
    assert result["interview_context"]["primary_domains"] == [
        "Computer Vision",
        "DevOps / CI/CD",
    ]


def test_primary_domains_do_not_use_project_titles_alone():
    payload = _base_payload(
        projects=[
            {
                "name": "Computer Vision Generative AI DevOps Platform",
                "technologies": [],
                "contributions": [],
                "metrics": [],
            }
        ],
        primary_domains=["Computer Vision", "Generative AI", "DevOps"],
    )
    result = _apply_post_processing(payload, "")
    assert "domain" not in result["projects"][0]
    assert result["interview_context"]["primary_domains"] == []


def test_existing_fallback_inference_unchanged_without_project_domain_key():
    resume_text = (
        "SKILLS\n"
        "Python, OpenCV\n\n"
        "PROJECTS\n"
        "Image Enhancer\n"
        "Python, OpenCV\n"
        "- Built super-resolution imaging pipeline for fingerprint analysis.\n"
    )
    sections = parse_resume_sections(resume_text)
    projects = extract_projects(sections)
    assert projects[0]["domain"] == "Computer Vision"
    fallback = _build_local_fallback_output(resume_text)
    assert "domain" not in fallback["projects"][0]
    assert fallback["interview_context"]["primary_domains"] == ["Computer Vision"]


def test_cross_project_evidence_cannot_combine_for_primary_domains():
    payload = _base_payload(
        projects=[
            {
                "name": "Project One",
                "technologies": ["OpenCV"],
                "contributions": ["Configured local environment."],
                "metrics": [],
            },
            {
                "name": "Project Two",
                "technologies": ["FastAPI"],
                "contributions": ["Built image upload endpoint."],
                "metrics": [],
            },
        ],
        primary_domains=["Computer Vision"],
    )
    result = _apply_post_processing(payload, "")
    assert all("domain" not in p for p in result["projects"])
    assert result["interview_context"]["primary_domains"] == []


def test_employment_tech_cannot_combine_with_unrelated_project_contribution():
    payload = _base_payload(
        projects=[
            {
                "name": "Web Portal",
                "technologies": ["FastAPI"],
                "contributions": ["Built image upload portal for users."],
                "metrics": [],
            }
        ],
        experience=[
            {
                "company": "Acme Labs",
                "role": "Software Intern",
                "duration": "Jan 2025 - Jun 2025",
                "needs_review": False,
                "responsibilities": ["Maintained internal tooling."],
                "technologies": ["OpenCV"],
                "metrics": [],
            }
        ],
        primary_domains=["Computer Vision"],
    )
    result = _apply_post_processing(payload, "")
    assert "domain" not in result["projects"][0]
    assert result["interview_context"]["primary_domains"] == []


def test_docker_alone_does_not_establish_devops_while_two_devops_tools_do():
    docker_only = _base_payload(
        projects=[
            {
                "name": "Containerized App",
                "technologies": ["Docker"],
                "contributions": ["Packaged service for deployment."],
                "metrics": [],
            }
        ],
        primary_domains=["DevOps"],
    )
    res_single = _apply_post_processing(docker_only, "")
    assert "domain" not in res_single["projects"][0]
    assert res_single["interview_context"]["primary_domains"] == []

    two_tools = _base_payload(
        projects=[
            {
                "name": "CI Platform",
                "technologies": ["Docker", "Jenkins"],
                "contributions": ["Automated CI/CD build pipelines."],
                "metrics": [],
            }
        ],
        primary_domains=["DevOps"],
    )
    res_two = _apply_post_processing(two_tools, "")
    assert "domain" not in res_two["projects"][0]
    assert res_two["interview_context"]["primary_domains"] == ["DevOps / CI/CD"]


def test_niche_domains_rejected_on_arbitrary_non_empty_evidence():
    payload = _base_payload(
        projects=[
            {
                "name": "Generic Tool 1",
                "technologies": ["Python"],
                "contributions": ["Built helper script."],
                "metrics": [],
            },
            {
                "name": "Generic Tool 2",
                "technologies": ["Python"],
                "contributions": ["Built helper script."],
                "metrics": [],
            },
            {
                "name": "Generic Tool 3",
                "technologies": ["Python"],
                "contributions": ["Built helper script."],
                "metrics": [],
            },
            {
                "name": "Generic Tool 4",
                "technologies": ["Python"],
                "contributions": ["Built helper script."],
                "metrics": [],
            },
        ],
        primary_domains=[
            "Distributed Systems",
            "Embedded Systems",
            "Multi-Agent Systems",
            "Speech Processing",
        ],
    )
    result = _apply_post_processing(payload, "")
    assert all("domain" not in proj for proj in result["projects"])
    assert result["interview_context"]["primary_domains"] == []
