import pytest

from services import groq_resume_extractor as gre
from services import resume_extractor as rext


@pytest.mark.parametrize(
    "line",
    [
        "ReviewLens AI",
        "VIT Bhopal",
        "Play Store",
        "App Store",
        "Trustpilot",
        "Growth Intern",
        "Built growth analytics dashboards (Play Store, App Store, Trustpilot).",
    ],
)
def test_extract_skills_from_lines_excludes_nontechnical_proper_nouns_and_platforms(line):
    assert rext._extract_skills_from_lines([line]) == []


def test_extract_skills_from_lines_extracts_only_canonical_skill_from_project_sentence():
    skills = rext._extract_skills_from_lines(["Built ReviewLens AI using Python."])
    assert skills == ["Python"]


def test_extract_skills_from_lines_preserves_explicit_tech_and_stack_labels():
    lines = [
        "Technologies: Python, FastAPI, PostgreSQL",
        "Tech Stack: T5, BERT",
        "Tools: Git, Docker",
    ]
    extracted = rext._extract_skills_from_lines(lines)
    for expected in ("Python", "FastAPI", "PostgreSQL", "T5", "BERT", "Git", "Docker"):
        assert expected in extracted


def test_fallback_output_preserves_valid_skills_and_excludes_false_positives():
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n\n"
        "SKILLS\n"
        "Languages: Java, Python, SQL\n"
        "Frameworks & Concepts: FastAPI, PostgreSQL, Machine Learning, "
        "Natural Language Processing, REST API\n\n"
        "EXPERIENCE\n"
        "HireKrkeDekho\n"
        "Growth Intern\n"
        "Dec 2026 - Present\n"
        "- Built growth analytics dashboards (Play Store, App Store, Trustpilot).\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "- Built ReviewLens AI using Python and FastAPI.\n"
        "- Developed a legal question-answering system using T5 and BERT.\n"
    )

    fb = gre._build_local_fallback_output(synthetic_resume)
    all_skills = (
        fb["skills"]["programming_languages"]
        + fb["skills"]["frameworks"]
        + fb["skills"]["tools_and_libraries"]
        + fb["skills"]["concepts"]
    )
    strongest = fb["interview_context"]["strongest_skills"]

    for expected in (
        "Java",
        "Python",
        "SQL",
        "FastAPI",
        "PostgreSQL",
        "Machine Learning",
        "Natural Language Processing (NLP)",
        "T5",
        "BERT",
    ):
        assert expected in all_skills
    assert any(s in all_skills for s in ("REST", "REST API", "REST APIs"))

    for unwanted in (
        "ReviewLens AI",
        "VIT Bhopal",
        "Play Store",
        "App Store",
        "Trustpilot",
        "Growth Intern",
    ):
        assert unwanted not in all_skills
        assert unwanted not in strongest


def test_rest_api_variants_deduplicated_across_skills_and_projects():
    resume = (
        "EDUCATION\n"
        "Bachelor of Technology in Computer Science, 2027\n\n"
        "SKILLS\n"
        "REST API\n\n"
        "PROJECTS\n"
        "Service Gateway\n"
        "Technologies: REST APIs\n"
        "- Built backend gateway.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    concepts = fb["skills"]["concepts"]

    rest_entries = [s for s in concepts if "rest" in s.lower()]
    assert len(rest_entries) == 1


def test_nlp_alias_merged_and_strongest_skills_subset_of_final_skills():
    resume = (
        "EDUCATION\n"
        "Bachelor of Technology in Computer Science, 2027\n\n"
        "SKILLS\n"
        "NLP, Python\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Technologies: Natural Language Processing\n"
        "- Built text classification pipeline.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    concepts = fb["skills"]["concepts"]
    all_skills = (
        fb["skills"]["programming_languages"]
        + fb["skills"]["frameworks"]
        + fb["skills"]["tools_and_libraries"]
        + concepts
    )
    strongest = fb["interview_context"]["strongest_skills"]

    assert "Natural Language Processing (NLP)" in concepts
    assert "NLP" not in concepts
    assert "Natural Language Processing" not in concepts
    assert set(strongest).issubset(set(all_skills))


def test_distinct_java_javascript_and_project_only_skills_preserved():
    resume = (
        "EDUCATION\n"
        "Bachelor of Technology in Computer Science, 2027\n\n"
        "SKILLS\n"
        "Java, JavaScript\n\n"
        "PROJECTS\n"
        "Legal QA\n"
        "Technologies: T5, BERT\n"
        "- Built legal QA model.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    langs = fb["skills"]["programming_languages"]
    concepts = fb["skills"]["concepts"]

    assert "Java" in langs
    assert "JavaScript" in langs
    assert "T5" in concepts
    assert "BERT" in concepts


def test_fallback_uses_direct_and_project_skills_when_all_skills_omitted(monkeypatch):
    def _legacy_analyze_resume(_text: str) -> dict:
        return {
            "candidate_category": "Fresher",
            "graduation_year": 2027,
            "direct_skills": ["Python"],
            "project_skills": ["FastAPI"],
            "top_skills": ["Python", "FastAPI"],
            "employment_records": [],
            "projects": [],
        }

    monkeypatch.setattr(gre, "analyze_resume", _legacy_analyze_resume)
    resume = (
        "EDUCATION\n"
        "Bachelor of Technology in Computer Science, 2027\n\n"
        "SKILLS\n"
        "Python\n"
    )
    fb = gre._build_local_fallback_output(resume)

    assert "Python" in fb["skills"]["programming_languages"]
    assert "FastAPI" in fb["skills"]["frameworks"]


def test_colonless_category_headers_and_parenthesized_groups_in_fallback_skills():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, 2027\n\n"
        "SKILLS\n"
        "Backend & Frameworks FastAPI\n"
        "Vector Databases (FAISS, ChromaDB)\n"
        "Prompt Engineering\n"
        "Tools & Cloud Docker\n"
        "Large Language Models (LLMs), Data Structures, Data Science, Data Engineering, REST APIs, C++, CI/CD\n"
        "Unclosed (Skill\n"
        "TrailingParen)\n"
    )
    sections = rext.parse_resume_sections(resume)
    direct = rext.extract_direct_skills(sections)

    for expected in (
        "FastAPI",
        "FAISS",
        "ChromaDB",
        "Prompt Engineering",
        "Docker",
        "Large Language Models (LLMs)",
        "Data Structures",
        "Data Science",
        "Data Engineering",
        "C++",
        "CI/CD",
    ):
        assert expected in direct

    assert any(s in direct for s in ("REST", "REST API", "REST APIs"))
    assert "Backend & Frameworks FastAPI" not in direct
    assert "Prompt Engineering Tools & Cloud Docker" not in direct
    assert "Vector Databases (FAISS" not in direct
    assert "ChromaDB)" not in direct
    assert "Unclosed (Skill" not in direct
    assert "TrailingParen)" not in direct


def test_standalone_and_embedded_colonless_category_headers_do_not_leak_into_skills():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, 2027\n\n"
        "SKILLS\n"
        "Data\n"
        "Large Language Models (LLMs), Data Structures, Data Engineering\n"
        "AI & Data\n"
        "Vector Databases (FAISS, ChromaDB), Prompt Engineering Tools & Cloud Docker\n"
        "Tools & Cloud\n"
        "Kubernetes, Git\n"
    )
    sections = rext.parse_resume_sections(resume)
    direct = rext.extract_direct_skills(sections)

    for expected in (
        "Large Language Models (LLMs)",
        "Data Structures",
        "Data Engineering",
        "FAISS",
        "ChromaDB",
        "Prompt Engineering",
        "Docker",
        "Kubernetes",
        "Git",
    ):
        assert expected in direct

    for leaked in (
        "Data",
        "AI & Data",
        "Tools & Cloud",
        "Data Large Language Models (LLMs)",
        "Prompt Engineering Tools & Cloud Docker",
    ):
        assert leaked not in direct


def test_fallback_skill_groups_categorizes_tools_cloud_and_rpa_without_polluting_concepts():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, 2027\n\n"
        "SKILLS\n"
        "Python, FastAPI, Docker, SonarQube, AWS EC2, UiPath RPA, Cloud Computing, Data Structures, Prompt Engineering\n"
    )
    analysis = rext.analyze_resume(resume)
    fb = gre._apply_post_processing(gre._build_local_fallback_output(resume), resume)
    skills = fb["skills"]

    assert "Python" in skills["programming_languages"]
    assert "FastAPI" in skills["frameworks"]
    for tool in ("Docker", "SonarQube", "AWS EC2", "UiPath RPA"):
        assert tool in skills["tools_and_libraries"]
        assert tool not in skills["concepts"]
    for concept in ("Cloud Computing", "Data Structures", "Prompt Engineering"):
        assert concept in skills["concepts"]
        assert concept not in skills["tools_and_libraries"]

    combined = (
        skills["programming_languages"]
        + skills["frameworks"]
        + skills["tools_and_libraries"]
        + skills["concepts"]
    )
    assert len(combined) == len({s.casefold() for s in combined})
    assert {s.casefold() for s in combined} == {s.casefold() for s in analysis["all_skills"]}


def test_general_ampersand_category_headers_do_not_merge_adjacent_skills():
    resume = (
        "EDUCATION\n"
        "B.Tech CSE, 2027\n\n"
        "SKILLS\n"
        "Strategy & Research\n"
        "Business & Competitor Research, RICE Prioritization\n"
        "AI & Productivity\n"
        "ChatGPT, Claude, Google Sheets & Slides, MS Excel & PowerPoint\n"
        "RICE Prioritization AI & Productivity ChatGPT\n"
        "Technical & Languages\n"
        "Generative AI, Data Science, Productivity Tools\n"
    )
    analysis = rext.analyze_resume(resume)
    all_skills = analysis["all_skills"]

    for expected in (
        "Business & Competitor Research",
        "RICE Prioritization",
        "ChatGPT",
        "Claude",
        "Google Sheets & Slides",
        "MS Excel & PowerPoint",
        "Generative AI",
        "Data Science",
        "Productivity Tools",
    ):
        assert expected in all_skills

    for leaked in (
        "Strategy & Research",
        "AI & Productivity",
        "Technical & Languages",
        "RICE Prioritization AI & Productivity ChatGPT",
    ):
        assert leaked not in all_skills


def test_strongest_skills_parenthesized_sql_and_tool_evidence_ranking():
    assert rext._classify_skill_priority("SQL (MySQL)") == rext._classify_skill_priority("SQL") == 1
    assert rext._classify_skill_priority("Power BI (DAX)") == 2
    assert rext._classify_skill_priority("AWS EC2") == 2

    resume = (
        "EDUCATION\nB.Tech CSE, 2027\n\n"
        "SKILLS\n"
        "Java, Python, SQL (MySQL), Power BI (DAX), Docker, Workflow Mapping\n\n"
        "PROJECTS\n"
        "Sales Analytics\n"
        "Technologies: SQL (MySQL), Power BI, Python\n"
        "- Built Power BI dashboards and SQL queries for Workflow Mapping.\n"
        "Ops Automation\n"
        "Technologies: Docker, Power BI\n"
        "- Containerized Workflow Mapping reports with Docker and Power BI.\n"
    )
    fb = gre._build_local_fallback_output(resume)
    strongest = fb["interview_context"]["strongest_skills"]

    assert len(strongest) <= 5
    assert len(strongest) == len({s.casefold() for s in strongest})
    assert "SQL (MySQL)" in strongest
    assert "SQL" not in strongest
    assert "Power BI (DAX)" in strongest
    assert "Power BI" not in strongest
    assert "Python" in strongest
    assert "Docker" in strongest
    assert "Workflow Mapping" not in strongest
    assert "Java" not in strongest

    # Verify original all_skills and skills categories remain unchanged
    analysis = rext.analyze_resume(resume)
    assert "SQL (MySQL)" in analysis["all_skills"]
    assert "Power BI (DAX)" in analysis["all_skills"]
    assert fb["skills"]["programming_languages"] == ["Java", "Python"]
    assert "Docker" in fb["skills"]["tools_and_libraries"]
    assert "SQL (MySQL)" in fb["skills"]["concepts"]
    assert "Power BI (DAX)" in fb["skills"]["concepts"]

    # Verify Power BI (DAX) outranks weakly evidenced Java when both fit in top 5
    smaller_resume = (
        "EDUCATION\nB.Tech CSE, 2027\n\n"
        "SKILLS\nJava, Python, Power BI (DAX)\n\n"
        "PROJECTS\nBI App\nTechnologies: Power BI\n- Built Power BI dashboards.\n"
    )
    smaller_strongest = gre._build_local_fallback_output(smaller_resume)["interview_context"]["strongest_skills"]
    assert smaller_strongest.index("Power BI (DAX)") < smaller_strongest.index("Java")

    # Verify independently extracted SQL/MySQL and Power BI/DAX remain distinct
    distinct_resume = (
        "EDUCATION\nB.Tech CSE, 2027\n\n"
        "SKILLS\nSQL, MySQL, Power BI, DAX\n\n"
        "PROJECTS\nReporting\nTechnologies: SQL, MySQL, Power BI, DAX\n- Built DAX measures.\n"
    )
    distinct_strongest = gre._build_local_fallback_output(distinct_resume)["interview_context"]["strongest_skills"]
    assert "SQL" in distinct_strongest
    assert "MySQL" in distinct_strongest
    assert "Power BI" in distinct_strongest
    assert "DAX" in distinct_strongest






