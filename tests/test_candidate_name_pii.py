import pytest

from services import groq_resume_extractor as gre


@pytest.mark.parametrize("label", ["Name", "Candidate"])
@pytest.mark.parametrize(
    "name",
    [
        "Mounika SelvaVijay",
        "MOUNIKA SELVAVIJAY",
        "mounika selvavijay",
        "P. Mounika",
        "Mounika P.",
        "Mounika de Silva",
        "Mounika van der Berg",
        "One Two Three Four Five Six",
    ],
)
def test_explicit_name_and_candidate_labels_support_variants_and_preserve_next_line(label, name):
    text = f"SUMMARY\n{label}: {name}\nPROJECTS\nReviewLens AI\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert name in pii_vals
    assert f"{label}: [REDACTED]" in masked
    assert name not in masked
    assert "PROJECTS\nReviewLens AI" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


@pytest.mark.parametrize(
    "name",
    [
        "Mounika SelvaVijay",
        "MOUNIKA SELVAVIJAY",
        "mounika selvavijay",
        "P. Mounika",
        "Mounika P.",
        "Mounika de Silva",
        "Mounika van der Berg",
        "One Two Three Four Five Six",
    ],
)
def test_bare_header_names_and_case_insensitive_body_repeats_are_redacted(name):
    repeated = name.swapcase()
    text = (
        f"{name}\n"
        "example@example.com\n\n"
        "SUMMARY\n"
        f"Awarded to {repeated} at Codeverse Hackathon.\n"
        "EDUCATION\n"
        "VIT Bhopal\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert name in pii_vals
    assert "Awarded to [REDACTED] at Codeverse Hackathon." in masked
    assert "EDUCATION\nVIT Bhopal" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


def test_bare_header_name_on_eighth_nonempty_line_is_detected_and_redacted():
    header = "\n".join(
        [
            "RESUME",
            "example@example.com",
            "+91 98765 43210",
            "github.com/example_user",
            "linkedin.com/in/example-user",
            "DOB: 15/08/2003",
            "Location: Hyderabad",
            "Example User",
        ]
    )
    text = f"{header}\n\nSUMMARY\nAwarded to Example User at Codeverse Hackathon.\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" in pii_vals
    assert "Awarded to [REDACTED] at Codeverse Hackathon." in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_body_labelled_name_and_unlabelled_repeat_are_both_redacted():
    text = (
        "SUMMARY\n"
        "Name: Example User\n"
        "Example User worked on the project.\n"
        "Built ReviewLens AI.\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" in pii_vals
    assert "Name: [REDACTED]" in masked
    assert "[REDACTED] worked on the project." in masked
    assert "Example User" not in masked
    assert "Built ReviewLens AI." in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": text}, pii_vals)


def test_headings_institutions_companies_roles_and_projects_are_preserved():
    text = (
        "Technical Skills\n"
        "Python, FastAPI\n\n"
        "Education\n"
        "VIT Bhopal\n\n"
        "Experience\n"
        "HireKrkeDekho\n"
        "AI Product and Growth Intern\n\n"
        "Projects\n"
        "ReviewLens AI\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert pii_vals == []
    for preserved in (
        "Technical Skills",
        "VIT Bhopal",
        "HireKrkeDekho",
        "AI Product and Growth Intern",
        "ReviewLens AI",
    ):
        assert preserved in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


@pytest.mark.parametrize(
    "variant",
    ["Example User", "example user", "EXAMPLE USER"],
)
def test_payload_contains_pii_matches_case_insensitively(variant):
    assert gre._payload_contains_pii({"text": f"Awarded to {variant}."}, ["Example User"])


def test_payload_contains_pii_handles_empty_values_and_clean_payload():
    payload = {"text": "Built ReviewLens AI using Python and FastAPI."}
    assert not gre._payload_contains_pii(payload, [])
    assert not gre._payload_contains_pii(payload, None)
    assert not gre._payload_contains_pii(payload, [""])
    assert not gre._payload_contains_pii(payload, ["Example User"])


@pytest.mark.parametrize(
    "line",
    [
        "Example User | example@example.com | +91 98765 43210",
        "Example User • example@example.com • +91 98765 43210",
        "Example User; example@example.com; +91 98765 43210",
        "Example User   example@example.com   +91 98765 43210",
    ],
)
def test_name_beside_contact_details_is_detected_and_redacted(line):
    text = f"{line}\n\nSUMMARY\nBuilt ReviewLens AI using Python.\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" in pii_vals
    assert "Example User" not in masked
    assert "example@example.com" not in masked
    assert "+91 98765 43210" not in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
    assert gre._payload_contains_pii({"text": "example user"}, pii_vals)


def test_bare_name_after_first_heading_with_nearby_contact_is_detected():
    text = (
        "SUMMARY\n"
        "Motivated CS student building backend systems.\n"
        "Example User\n"
        "example@example.com\n"
        "PROJECTS\n"
        "ReviewLens AI\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" in pii_vals
    assert "Example User" not in masked
    assert "example@example.com" not in masked
    assert "ReviewLens AI" in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_headingless_resume_with_name_beside_contact_is_consistent():
    text = (
        "Example User | example@example.com\n"
        "Built ReviewLens AI using Python and FastAPI.\n"
        "Awarded to Example User at Codeverse Hackathon.\n"
    )
    pii_masked, pii_vals = gre.mask_pii(text)
    groq_masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" in pii_vals
    assert "example@example.com" in pii_vals
    assert "Example User" not in pii_masked
    assert "Example User" not in groq_masked
    assert "Built ReviewLens AI using Python and FastAPI." in groq_masked
    assert not gre._payload_contains_pii({"text": groq_masked}, pii_vals)


def test_project_and_company_names_near_contact_details_are_preserved():
    text = (
        "EXPERIENCE\n"
        "Acme Labs\n"
        "contact@acmelabs.example\n"
        "Built ReviewLens AI\n"
        "reviewlens@example.com\n"
    )
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Acme Labs" not in pii_vals
    assert "ReviewLens AI" not in pii_vals
    assert "Acme Labs" in masked
    assert "ReviewLens AI" in masked
    assert "contact@acmelabs.example" not in masked
    assert "reviewlens@example.com" not in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_multispace_name_contact_detected_after_clean_resume_text():
    raw = "Example User   example@example.com   +91 98765 43210\n\nSUMMARY\nBuilt ReviewLens AI.\n"
    cleaned = gre._clean_resume_text(raw)
    _, pii_vals = gre.mask_pii(cleaned)
    masked, _ = gre._mask_pii_before_groq(cleaned)

    assert "Example User" in pii_vals
    assert "Example User" not in masked
    assert "example@example.com" not in masked
    assert "+91 98765 43210" not in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


@pytest.mark.parametrize(
    ("line", "secret_val"),
    [
        ("Example User | DOB: 15/08/2003", "15/08/2003"),
        ("Example User | Roll No: 2026CS001", "2026CS001"),
    ],
)
def test_name_beside_dob_and_id_labels_is_detected_without_treating_label_as_name(
    line, secret_val
):
    text = f"{line}\n\nSUMMARY\nAwarded to Example User at Codeverse Hackathon.\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    assert "Example User" in pii_vals
    assert secret_val not in pii_vals
    assert "Example User" not in masked
    assert "Awarded to [REDACTED] at Codeverse Hackathon." in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


@pytest.mark.parametrize(
    "line",
    [
        "ReviewLens AI | Python",
        "Acme Labs | Remote",
    ],
)
def test_preheading_delimiter_separated_company_or_project_is_not_treated_as_name(line):
    text = f"{line}\nexample@example.com\n\nSUMMARY\nBuilt backend services.\n"
    _, pii_vals = gre.mask_pii(text)
    masked, _ = gre._mask_pii_before_groq(text)

    entity = line.split("|")[0].strip()
    assert entity not in pii_vals
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)


def test_crlf_input_produces_consistent_masking_and_pii_values():
    lf_text = "Example User\nexample@example.com\n\nSUMMARY\nAwarded to Example User.\n"
    crlf_text = lf_text.replace("\n", "\r\n")

    _, lf_pii = gre.mask_pii(lf_text)
    _, crlf_pii = gre.mask_pii(crlf_text)
    lf_masked, _ = gre._mask_pii_before_groq(lf_text)
    crlf_masked, _ = gre._mask_pii_before_groq(crlf_text)

    assert crlf_pii == lf_pii
    assert crlf_masked == lf_masked
    assert "Example User" in crlf_pii
    assert not gre._payload_contains_pii({"text": crlf_masked}, crlf_pii)


@pytest.mark.parametrize(
    "contact",
    [
        "in.linkedin.com/in/example-user",
        "+44 20 7946 0958",
    ],
)
def test_inline_social_subdomain_and_international_phone_after_clean_resume_text(contact):
    raw = f"Example User   {contact}\n\nSUMMARY\nBuilt ReviewLens AI.\n"
    cleaned = gre._clean_resume_text(raw)
    _, pii_vals = gre.mask_pii(cleaned)
    masked, _ = gre._mask_pii_before_groq(cleaned)

    assert "Example User" in pii_vals
    assert "Example User" not in masked
    assert contact not in masked
    assert not gre._payload_contains_pii({"text": masked}, pii_vals)
