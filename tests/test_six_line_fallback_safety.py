import pytest

from services import groq_resume_extractor as gre


def test_three_line_contact_header_without_heading_preserves_project():
    text = (
        "Example User\n"
        "example@example.com\n"
        "+91 98765 43210\n"
        "Built ReviewLens AI using Python and FastAPI.\n"
        "Graduated in 2027.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" not in masked
    assert "example@example.com" not in masked
    assert "+91 98765 43210" not in masked
    assert "Built ReviewLens AI using Python and FastAPI." in masked
    assert "Graduated in 2027." in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


def test_six_line_split_contact_header_without_heading_preserves_project():
    text = (
        "Example User\n"
        "example@example.com\n"
        "+91 98765 43210\n"
        "Location: Hyderabad\n"
        "github.com/example_user\n"
        "linkedin.com/in/example-user\n"
        "Built ReviewLens AI using Python.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    for sensitive in (
        "Example User",
        "example@example.com",
        "+91 98765 43210",
        "Hyderabad",
        "github.com/example_user",
        "linkedin.com/in/example-user",
    ):
        assert sensitive not in masked
    assert "Built ReviewLens AI using Python." in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_curriculum_vitae_header_without_heading_preserves_project():
    text = (
        "CURRICULUM VITAE\n"
        "Example User\n"
        "example@example.com\n"
        "Built ReviewLens AI.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "CURRICULUM VITAE" not in masked
    assert "Example User" not in masked
    assert "example@example.com" not in masked
    assert "Built ReviewLens AI." in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


@pytest.mark.parametrize("label", ["Name", "Candidate"])
def test_explicit_name_and_candidate_labels_without_heading_preserve_project(label):
    text = (
        f"{label}: Example User\n"
        "example@example.com\n"
        "Built ReviewLens AI.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" not in masked
    assert "example@example.com" not in masked
    assert "Built ReviewLens AI." in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


@pytest.mark.parametrize(
    "content",
    [
        "Motivated CS student building AI tools in Python.\nGraduated in 2027.\n",
        "Built ReviewLens AI using FastAPI and React.\nImproved latency by 40%.\n",
        "Won Codeverse Hackathon 2025 (Top 10 Finalist).\nPublished paper on NLP.\n",
        "Python, FastAPI, Docker, PostgreSQL, React.\nExperience with REST APIs.\n",
        "Selected Highlights\nBuilt ReviewLens AI\nWon Codeverse Hackathon\n",
    ],
)
def test_headingless_summary_projects_achievements_skills_and_unrecognized_headings_preserved(content):
    _, pii_vals = gre.mask_pii(content)
    masked, _ = gre._mask_pii_before_groq(content)

    assert pii_vals == []
    assert masked == content.strip()
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_contact_followed_by_content_within_first_six_lines_preserves_content():
    text = (
        "Example User\n"
        "example@example.com\n"
        "Built ReviewLens AI\n"
        "Used Python and FastAPI\n"
        "Won Codeverse Hackathon\n"
        "Graduated 2027\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" not in masked
    assert "example@example.com" not in masked
    for kept in (
        "Built ReviewLens AI",
        "Used Python and FastAPI",
        "Won Codeverse Hackathon",
        "Graduated 2027",
    ):
        assert kept in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_bare_candidate_name_repeated_in_body_without_heading_is_redacted():
    text = (
        "Example User\n"
        "example@example.com\n"
        "Built ReviewLens AI.\n"
        "Awarded to Example User at Codeverse Hackathon.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" in pii_vals
    assert "Example User" not in masked
    assert "Awarded to [REDACTED] at Codeverse Hackathon." in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


def test_project_and_org_names_resembling_person_names_without_heading_preserved():
    text = (
        "ReviewLens AI\n"
        "Codeverse Hackathon\n"
        "Built with Python and FastAPI.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert pii_vals == []
    assert "ReviewLens AI" in masked
    assert "Codeverse Hackathon" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_existing_recognized_heading_behavior_unchanged():
    text = (
        "Example User\n"
        "Location: Hyderabad\n\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
        "Built with Python.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, redaction_log = gre._mask_pii_before_groq(text)

    assert "header/contact block" in redaction_log
    assert masked.startswith("PROJECTS\n")
    assert "Example User" not in masked
    assert "Hyderabad" not in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


@pytest.mark.parametrize(
    ("text", "expected_kept"),
    [
        (
            "Built ReviewLens AI\nexample@example.com\nDeployed on cloud.\n",
            "Built ReviewLens AI",
        ),
        (
            "+91 98765 43210\nBuilt ReviewLens AI using Python\nGraduated in 2027.\n",
            "Built ReviewLens AI using Python",
        ),
        (
            "example@example.com\nDeveloped ReviewLens AI\nImproved latency.\n",
            "Developed ReviewLens AI",
        ),
    ],
)
def test_action_led_lines_with_contact_context_are_not_treated_as_names(text, expected_kept):
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert expected_kept in masked
    assert expected_kept not in pii_vals
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)

