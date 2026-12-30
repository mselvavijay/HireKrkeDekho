import pytest

from services import groq_resume_extractor as gre


@pytest.mark.parametrize(
    "heading",
    [
        "Work & Internship Experience",
        "Work and Internship Experience",
        "Professional Experience",
        "Core Competencies",
        "Leadership & Achievements",
        "Leadership and Achievements",
        "Professional Summary",
        "Technical Expertise",
        "Personal Projects",
        "Skills / Tools",
        "Tools & Technologies",
        "Tools and Technologies",
    ],
)
def test_expanded_headings_preserve_body_after_two_line_header(heading):
    text = (
        "Example User\n"
        "example@example.com\n\n"
        f"{heading}\n"
        "Built ReviewLens AI with Python and FastAPI.\n"
        "Graduated in 2027.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, redaction_log = gre._mask_pii_before_groq(text)

    assert "header/contact block" in redaction_log
    assert heading in masked
    assert "Built ReviewLens AI with Python and FastAPI." in masked
    assert "Graduated in 2027." in masked
    assert "Example User" not in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


@pytest.mark.parametrize(
    "heading",
    [
        "1. EXPERIENCE",
        "02 EDUCATION",
        "EXPERIENCE:",
        "EXPERIENCE -",
        "EXPERIENCE –",
        "EXPERIENCE —",
        "SKILLS / TOOLS",
        "work & internship experience",
        "Education",
        "Technical Skills",
        "Positions of Responsibility",
    ],
)
def test_numbered_punctuated_and_existing_headings_are_recognized(heading):
    text = (
        "Example User\n"
        "example@example.com\n\n"
        f"{heading}\n"
        "Content line 1.\n"
    )
    masked, redaction_log = gre._mask_pii_before_groq(text)

    assert "header/contact block" in redaction_log
    assert heading in masked
    assert "Content line 1." in masked
    assert "Example User" not in masked


@pytest.mark.parametrize(
    "sentence",
    [
        "I have strong experience in Python.",
        "Led projects and achievements across teams.",
        "Worked on core competencies and technical expertise.",
    ],
)
def test_ordinary_sentences_do_not_match_as_section_headings(sentence):
    assert gre._STANDALONE_SECTION_HEADING_RE.search(sentence) is None
