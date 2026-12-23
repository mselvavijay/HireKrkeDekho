import pytest

from services import groq_resume_extractor as gre
from services import resume_extractor as rext


@pytest.mark.parametrize(
    "heading",
    [
        "Leadership & Achievements",
        "Leadership and Achievements",
        "Leadership",
        "Positions of Responsibility",
        "Awards & Achievements",
        "Awards and Achievements",
        "Honors and Awards",
        "Honours and Awards",
        "Extracurricular Activities",
        "Extracurriculars",
        "Certifications",
        "Awards",
        "Achievements",
    ],
)
def test_leadership_and_achievement_headings_map_to_certifications(heading):
    text = f"EXPERIENCE\nExample Corp\n\n{heading}\nSample item\n"
    sections = rext.parse_resume_sections(text)

    assert "Sample item" in sections.get("certifications", [])
    assert "Sample item" not in sections.get("experience", [])


def test_student_with_internship_and_leadership_achievements_fallback():
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n\n"
        "EXPERIENCE\n"
        "HireKrkeDekho\n"
        "AI Product and Growth Intern\n"
        "Dec 2026 - Present\n"
        "- Worked on product growth.\n\n"
        "Leadership & Achievements\n"
        "PR Team Member | Blockchain Club | VIT Bhopal | Jan 2025 - Dec 2025\n"
        "- Managed outreach for campus events.\n"
        "- Winner, Codeverse Hackathon 2025 (Top 10 Finalist).\n"
        "- Finalist, National Innovation Challenge 2025.\n"
    )

    fb = gre._apply_post_processing(
        gre._build_local_fallback_output(synthetic_resume),
        synthetic_resume,
    )

    roles = [rec.get("role") for rec in fb["experience"]]
    companies = [rec.get("company") for rec in fb["experience"]]
    assert "PR Team Member" not in roles
    assert "Blockchain Club" not in companies
    assert "Leadership & Achievements" not in companies
    assert "Winner, Codeverse Hackathon 2025 (Top 10 Finalist)." in fb["achievements"]
    assert "Finalist, National Innovation Challenge 2025." in fb["achievements"]
    assert fb["candidate_category"] == "Internship Experienced"


def test_full_time_employee_with_leadership_achievements_fallback():
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, Example University, 2023\n\n"
        "EXPERIENCE\n"
        "Example Corp\n"
        "Software Engineer\n"
        "Jul 2023 - Present\n"
        "- Built backend APIs in Python.\n\n"
        "Leadership & Achievements\n"
        "Tech Club Lead | Example University | 2022 - 2023\n"
        "- Won Smart India Hackathon 2022.\n"
    )

    fb = gre._apply_post_processing(
        gre._build_local_fallback_output(synthetic_resume),
        synthetic_resume,
    )

    assert len(fb["experience"]) == 1
    assert fb["experience"][0]["company"] == "Example Corp"
    assert fb["experience"][0]["role"] == "Software Engineer"
    assert "Won Smart India Hackathon 2022." in fb["achievements"]
    assert fb["candidate_category"] == "Experienced"


@pytest.mark.parametrize(
    ("heading", "expected_key"),
    [
        ("Volunteering", "volunteering"),
        ("Volunteer Experience", "volunteering"),
        ("Volunteer Work", "volunteering"),
        ("Community Service", "volunteering"),
        ("Publications", "publications"),
    ],
)
def test_volunteering_and_publications_terminate_experience_section(heading, expected_key):
    text = f"EXPERIENCE\nExample Corp\n\n{heading}\nSample non-employment item\n"
    sections = rext.parse_resume_sections(text)

    assert "Sample non-employment item" in sections.get(expected_key, [])
    assert "Sample non-employment item" not in sections.get("experience", [])
    assert "Sample non-employment item" not in sections.get("certifications", [])


def test_student_with_internship_and_volunteering_remains_student():
    synthetic_resume = (
        "EDUCATION\n"
        "B.E. CSE, VIT Bhopal, 2027\n\n"
        "EXPERIENCE\n"
        "Example Web Studio\n"
        "Web Development Intern\n"
        "May 2026 - Aug 2026\n"
        "- Built frontend features.\n\n"
        "VOLUNTEERING\n"
        "Campus Volunteer | Red Cross Society | Jan 2025 - Dec 2025\n"
        "- Organized campus drives.\n"
    )
    fb = gre._apply_post_processing(
        gre._build_local_fallback_output(synthetic_resume),
        synthetic_resume,
    )

    roles = [rec.get("role") for rec in fb["experience"]]
    companies = [rec.get("company") for rec in fb["experience"]]
    assert len(fb["experience"]) == 1
    assert fb["experience"][0]["role"] == "Web Development Intern"
    assert fb["experience"][0]["company"] == "Example Web Studio"
    assert "Campus Volunteer" not in roles
    assert "Red Cross Society" not in companies
    assert fb["candidate_category"] == "Internship Experienced"
    assert fb["interview_context"]["experience_level"] == "Entry Level"


def test_publications_after_experience_do_not_create_employment():
    synthetic_resume = (
        "EDUCATION\n"
        "B.E. CSE, VIT Bhopal, 2027\n\n"
        "EXPERIENCE\n"
        "Example Web Studio\n"
        "Web Development Intern\n"
        "May 2026 - Aug 2026\n"
        "- Built frontend features.\n\n"
        "PUBLICATIONS\n"
        "Legal QA Systems | IEEE Conference | Jan 2025 - Mar 2025\n"
        "- Co-authored paper on retrieval-augmented generation.\n"
    )
    fb = gre._apply_post_processing(
        gre._build_local_fallback_output(synthetic_resume),
        synthetic_resume,
    )

    assert len(fb["experience"]) == 1
    assert fb["experience"][0]["role"] == "Web Development Intern"
    assert fb["candidate_category"] == "Internship Experienced"
    assert fb["interview_context"]["experience_level"] == "Entry Level"


def test_wrapped_achievement_continuation_is_merged():
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n\n"
        "ACHIEVEMENTS\n"
        "- Earned recognition at the Q1 2026 All-Hands for Python OCR and RPA tools that reduced manual engineering\n"
        "effort by 80%.\n"
    )
    fb = gre._build_local_fallback_output(synthetic_resume)

    assert fb["achievements"] == [
        "Earned recognition at the Q1 2026 All-Hands for Python OCR and RPA tools that reduced manual engineering effort by 80%."
    ]


def test_separate_achievement_bullets_are_not_merged():
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n\n"
        "ACHIEVEMENTS\n"
        "- Won First Place at Codeverse Hackathon 2025\n"
        "- Awarded Best Project in AI Track\n"
    )
    fb = gre._build_local_fallback_output(synthetic_resume)

    assert fb["achievements"] == [
        "Won First Place at Codeverse Hackathon 2025",
        "Awarded Best Project in AI Track",
    ]


def test_achievement_does_not_merge_section_heading_or_date_metadata():
    lines = [
        "- Won First Place at Codeverse Hackathon 2025",
        "Jan 2026",
        "Issued: Codeverse",
        "PROJECTS",
        "effort by 80%.",
    ]
    assert gre._merge_wrapped_achievement_lines(lines) == lines


def test_continuation_without_preceding_achievement_is_not_promoted():
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n\n"
        "CERTIFICATIONS\n"
        "- Completed AWS Cloud Practitioner course\n"
        "with hands-on labs in EC2 and S3.\n"
    )
    fb = gre._build_local_fallback_output(synthetic_resume)

    assert fb["achievements"] == []



@pytest.mark.parametrize(
    "location_line",
    [
        "Hyderabad, India",
        "Hyderabad, Telangana, India",
        "Bengaluru, Karnataka",
        "New York, NY",
        "Hyderabad | India",
        "Remote",
        "Hyderabad, Remote",
        "Hyderabad | Remote",
    ],
)
def test_location_lines_do_not_create_false_employment_records(location_line):
    assert rext._is_standalone_location_line(location_line) is True
    assert rext._is_employment_header_line(location_line) is False
    assert rext._extract_local_header_entities([location_line]) == ("", "", "")

    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2027\n\n"
        "EXPERIENCE\n"
        f"{location_line}\n"
        "- Built backend services in Python.\n"
    )
    fb = gre._apply_post_processing(
        gre._build_local_fallback_output(synthetic_resume),
        synthetic_resume,
    )
    assert fb["experience"] == []


@pytest.mark.parametrize(
    "employer_name",
    [
        "Bank of India",
        "State Bank of India",
        "Hyderabad Tech Solutions Pvt Ltd",
        "India Mart Corp",
    ],
)
def test_legitimate_employers_with_location_words_are_preserved(employer_name):
    assert rext._is_standalone_location_line(employer_name) is False

    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2023\n\n"
        "EXPERIENCE\n"
        f"{employer_name}\n"
        "Software Engineer\n"
        "Jan 2024 - Present\n"
        "- Built scalable backend APIs.\n"
    )
    fb = gre._apply_post_processing(
        gre._build_local_fallback_output(synthetic_resume),
        synthetic_resume,
    )
    assert len(fb["experience"]) == 1
    assert fb["experience"][0]["company"] == employer_name
    assert fb["experience"][0]["role"] == "Software Engineer"


def test_location_after_date_does_not_leak_into_employment_responsibilities():
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2026\n\n"
        "EXPERIENCE\n"
        "Baker Hughes\n"
        "Intern - Digital Technology\n"
        "Oct 2025 – Sep 2026\n"
        "Hyderabad, India\n"
        "- Built Python automation tools for internal engineering workflows.\n"
        "- Integrated REST APIs to streamline telemetry reporting.\n"
    )
    fb = gre._apply_post_processing(
        gre._build_local_fallback_output(synthetic_resume),
        synthetic_resume,
    )
    assert len(fb["experience"]) == 1
    exp = fb["experience"][0]
    assert exp["company"] == "Baker Hughes"
    assert exp["role"] == "Intern - Digital Technology"
    assert exp["duration"] == "Oct 2025 – Sep 2026"
    assert all("Hyderabad, India" not in r for r in exp["responsibilities"])
    assert any("Built Python automation tools" in r for r in exp["responsibilities"])
    assert any("Integrated REST APIs" in r for r in exp["responsibilities"])


def test_wrapped_responsibility_continuation_merges_into_single_sentence():
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, VIT Bhopal, 2026\n\n"
        "EXPERIENCE\n"
        "Baker Hughes\n"
        "Intern - Digital Technology\n"
        "Oct 2025 – Sep 2026\n"
        "- Built Python automation tools that use OCR to extract\n"
        "targeted data.\n"
    )
    fb = gre._apply_post_processing(
        gre._build_local_fallback_output(synthetic_resume),
        synthetic_resume,
    )
    assert len(fb["experience"]) == 1
    assert fb["experience"][0]["responsibilities"] == [
        "Built Python automation tools that use OCR to extract targeted data."
    ]


def test_separate_bullets_remain_separate_responsibilities():
    merged = rext._merge_wrapped_responsibility_lines([
        "- Built Python automation tools",
        "- Integrated REST APIs",
    ])
    assert merged == [
        "- Built Python automation tools",
        "- Integrated REST APIs",
    ]


def test_complete_unbulleted_sentences_remain_separate():
    merged = rext._merge_wrapped_responsibility_lines([
        "Built Python automation tools.",
        "integrated REST APIs.",
    ])
    assert merged == [
        "Built Python automation tools.",
        "integrated REST APIs.",
    ]


def test_hyphenated_responsibility_line_wrap_is_reconstructed():
    merged = rext._merge_wrapped_responsibility_lines([
        "- Built Python auto-",
        "mation tools for OCR extraction.",
    ])
    assert merged == [
        "- Built Python automation tools for OCR extraction.",
    ]


def test_location_metadata_is_not_merged_into_responsibility():
    merged = rext._merge_wrapped_responsibility_lines([
        "Built Python automation tools",
        "Hyderabad, India",
    ])
    assert merged == [
        "Built Python automation tools",
        "Hyderabad, India",
    ]


def test_nonsuffixed_company_wrapped_solutions_prose_and_bullet_stripping():
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, 2027\n\n"
        "EXPERIENCE\n"
        "AI Product and Growth Intern\n"
        "Dec 2026 – Present\n"
        "HireKrkeDekho\n"
        "Remote\n"
        "- Researched early-stage workflows and user journeys to pinpoint manual bottlenecks,\n"
        "scope AI-assisted solutions, and draft structured\n"
        "briefs and requirements.\n"
        "• Coordinated across product and growth tracks to test prototypes and share concise updates.\n"
    )
    fb = gre._apply_post_processing(
        gre._build_local_fallback_output(synthetic_resume),
        synthetic_resume,
    )
    assert len(fb["experience"]) == 1
    exp = fb["experience"][0]
    assert exp["company"] == "HireKrkeDekho"
    assert exp["role"] == "AI Product and Growth Intern"
    assert exp["duration"] == "Dec 2026 – Present"
    assert exp["responsibilities"] == [
        "Researched early-stage workflows and user journeys to pinpoint manual bottlenecks, scope AI-assisted solutions, and draft structured briefs and requirements.",
        "Coordinated across product and growth tracks to test prototypes and share concise updates.",
    ]


@pytest.mark.parametrize(
    "org_name",
    [
        "Acme Solutions",
        "Vertex Systems",
        "Northstar Services",
        "Apex Technologies",
    ],
)
def test_legitimate_org_names_with_indicator_words_remain_supported(org_name):
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, 2025\n\n"
        "EXPERIENCE\n"
        f"{org_name}\n"
        "Software Engineer\n"
        "Jan 2025 - Present\n"
        "- Built backend services in Python.\n"
    )
    fb = gre._apply_post_processing(
        gre._build_local_fallback_output(synthetic_resume),
        synthetic_resume,
    )
    assert len(fb["experience"]) == 1
    assert fb["experience"][0]["company"] == org_name
    assert fb["experience"][0]["responsibilities"] == ["Built backend services in Python."]


@pytest.mark.parametrize(
    "heading",
    [
        "Leadership and Achievements",
        "Positions of Responsibility",
        "Extracurricular Activities",
    ],
)
def test_leadership_roles_preserved_across_recognized_headings(heading):
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, 2026\n\n"
        "EXPERIENCE\n"
        "Acme Labs\n"
        "Software Intern\n"
        "Jan 2026 - Mar 2026\n"
        "- Built internal API endpoints.\n\n"
        "PROJECTS\n"
        "InsightApp\n"
        "- Implemented data ingestion pipeline.\n\n"
        f"{heading}\n"
        "- PR Team Member, Blockchain Club (Jan 2024 - Aug 2025): Built partner pipelines and led outreach\n"
        "with campus sponsors.\n"
        "- Student Lead, Robotics Society: Organized 3 campus workshops with 200+ attendees.\n"
        "- Club Coordinator, Coding Guild: Coordinated weekly mentoring sessions.\n"
        "- Event Coordinator, Tech Fest: Managed 50+ volunteers across tracks.\n"
        "- Won First Place at National Hackathon 2025.\n"
    )
    fb = gre._build_local_fallback_output(synthetic_resume)
    achievements = fb["achievements"]
    assert any("PR Team Member, Blockchain Club" in a and "campus sponsors." in a for a in achievements)
    assert any("Student Lead, Robotics Society" in a and "200+ attendees." in a for a in achievements)
    assert any("Club Coordinator, Coding Guild" in a for a in achievements)
    assert any("Event Coordinator, Tech Fest" in a for a in achievements)
    assert "Won First Place at National Hackathon 2025." in achievements
    assert all("Built internal API endpoints" not in a for a in achievements)
    assert all("Implemented data ingestion pipeline" not in a for a in achievements)


def test_duplicate_leadership_entries_deduplicated_across_headings():
    synthetic_resume = (
        "EDUCATION\n"
        "B.Tech CSE, 2026\n\n"
        "LEADERSHIP\n"
        "- Vice President, Debate Society: Led campus initiatives and inter-college events.\n\n"
        "ACHIEVEMENTS\n"
        "- Vice President, Debate Society: Led campus initiatives and inter-college events.\n"
    )
    fb = gre._build_local_fallback_output(synthetic_resume)
    assert fb["achievements"] == [
        "Vice President, Debate Society: Led campus initiatives and inter-college events."
    ]







