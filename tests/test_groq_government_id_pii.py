import pytest

from services import groq_resume_extractor as gre


@pytest.mark.parametrize(
    ("line", "expected_redacted"),
    [
        ("DOB: 15/08/2003", "DOB: [REDACTED]"),
        ("Date of Birth: 15 Aug, 2003", "Date of Birth: [REDACTED]"),
        ("DOB 15/08/2003", "DOB [REDACTED]"),
    ],
)
def test_dob_formats_are_redacted_preserving_label_and_next_line(line, expected_redacted):
    text = f"SUMMARY\n{line}\nEDUCATION\nB.Tech CSE\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert len(pii_vals) == 1
    assert expected_redacted in masked
    assert "EDUCATION\nB.Tech CSE" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


@pytest.mark.parametrize("aadhaar", ["1234 5678 9012", "1234-5678-9012"])
def test_aadhaar_formats_are_detected_redacted_and_guarded(aadhaar):
    text = f"SUMMARY\n{aadhaar}\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert aadhaar in pii_vals
    assert aadhaar not in masked
    assert "[REDACTED]" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


@pytest.mark.parametrize("pan", ["ABCDE1234F", "abcde1234f"])
def test_pan_case_insensitive_detection_redaction_and_guard(pan):
    text = f"SUMMARY\n{pan}\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert pan in pii_vals
    assert pan not in masked
    assert "[REDACTED]" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


@pytest.mark.parametrize(
    ("line", "expected_redacted", "secret_val"),
    [
        ("Passport: A1234567", "Passport: [REDACTED]", "A1234567"),
        ("Roll No: 2026CS001", "Roll No: [REDACTED]", "2026CS001"),
        ("Registration No: REG-2026-991", "Registration No: [REDACTED]", "REG-2026-991"),
        ("Student ID: STU-9042", "Student ID: [REDACTED]", "STU-9042"),
    ],
)
def test_explicit_identifiers_preserve_labels_and_redact_values(line, expected_redacted, secret_val):
    text = f"SUMMARY\n{line}\nPROJECTS\nReviewLens AI\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert secret_val in pii_vals
    assert line not in pii_vals
    assert expected_redacted in masked
    assert secret_val not in masked
    assert "PROJECTS\nReviewLens AI" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


@pytest.mark.parametrize(
    "benign",
    [
        "2025-2026",
        "Dec 2026 – Present",
        "125000000 revenue",
        "91.6% accuracy",
        "8.9 CGPA",
        "Version 2.8.1",
        "Top 10 Finalist",
        "Top 50 Finalist",
        "127.0.0.1",
    ],
)
def test_legitimate_numbers_dates_versions_and_ips_are_preserved(benign):
    text = f"PROJECTS\n{benign}\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert pii_vals == []
    assert benign in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


@pytest.mark.parametrize("sep", [" | ", "; "])
def test_multiple_identifiers_on_single_line_preserve_unrelated_fields(sep):
    text = (
        "SUMMARY\n"
        f"DOB: 15/08/2003{sep}Gender: Male{sep}Roll No: 2026CS001{sep}Batch: 2027\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "DOB: [REDACTED]" in masked
    assert "Roll No: [REDACTED]" in masked
    assert "Gender: Male" in masked
    assert "Batch: 2027" in masked
    assert "15/08/2003" not in masked
    assert "2026CS001" not in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


@pytest.mark.parametrize(
    ("line", "expected_redacted"),
    [
        ("Gender: Male | DOB: 15/08/2003", "Gender: Male | DOB: [REDACTED]"),
        ("Gender: Male; Date of Birth: 15/08/2003", "Gender: Male; Date of Birth: [REDACTED]"),
    ],
)
def test_midline_dob_formats_are_redacted_preserving_other_fields_and_next_line(
    line, expected_redacted
):
    text = f"SUMMARY\n{line}\nEDUCATION\nB.Tech CSE\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert len(pii_vals) == 1
    assert expected_redacted in masked
    assert "15/08/2003" not in masked
    assert "EDUCATION\nB.Tech CSE" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


@pytest.mark.parametrize(
    ("text", "expected_masked", "forbidden"),
    [
        (
            "Awarded to Example User (DOB: 15/08/2003, example@example.com, +91 98765 43210) at Codeverse Hackathon.",
            "Awarded to Example User (DOB: [REDACTED], [REDACTED], [REDACTED]) at Codeverse Hackathon.",
            ("15/08/2003", "example@example.com", "+91 98765 43210"),
        ),
        (
            "Awarded to Example User (Date of Birth: 15 Aug, 2003, example@example.com) at Codeverse Hackathon.",
            "Awarded to Example User (Date of Birth: [REDACTED], [REDACTED]) at Codeverse Hackathon.",
            ("15 Aug, 2003", "2003", "example@example.com"),
        ),
        (
            "Winner (Roll No: 2026CS001) at Codeverse Hackathon.",
            "Winner (Roll No: [REDACTED]) at Codeverse Hackathon.",
            ("2026CS001",),
        ),
        (
            "Winner (Student ID: STU-9042, Top 10 Finalist) at Codeverse Hackathon.",
            "Winner (Student ID: [REDACTED], Top 10 Finalist) at Codeverse Hackathon.",
            ("STU-9042",),
        ),
    ],
)
def test_parenthesized_dob_and_explicit_id_preserve_trailing_text(
    text, expected_masked, forbidden
):
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert masked == expected_masked
    assert "at Codeverse Hackathon." in masked
    for secret in forbidden:
        assert secret not in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
