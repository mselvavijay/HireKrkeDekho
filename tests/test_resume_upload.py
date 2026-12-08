import asyncio
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient
from docx import Document
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from app import app
from services.resume_extractor import (
    EmploymentCandidateBlock,
    _build_local_candidate_record,
    _choose_pdf_space_width,
    _dates_match,
    _extract_employment_records_locally,
    _extract_entities_from_block_headers,
    _extract_pdf,
    _split_employment_blocks,
    _verify_candidate_block_record,
    _verify_employer_in_block,
    _verify_title_in_block,
    classify_candidate,
    extract_employment_candidate_blocks,
    normalize_text,
    parse_resume_sections,
    validate_resume_content,
)
from services.groq_resume_extractor import (
    ExtractedEmploymentRecord,
    GroqResumeExtraction,
    _build_analysis_from_groq,
    _match_groq_record_to_block,
    _post_groq_with_429_retry,
)

client = TestClient(app)


@pytest.fixture(autouse=True)
def _clear_groq_key_by_default(monkeypatch):
    """Keep existing deterministic tests offline even when GROQ_API_KEY is set in .env."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

CURRENT_YEAR = datetime.now().year

# Minimal 1x1 PNG bytes for DOCX embedded image tests.
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def make_file(content: bytes, filename: str, content_type: str = "application/octet-stream"):
    return (filename, io.BytesIO(content), content_type)


def assert_upload_response_omits_internal_fields(data):
    assert {
        "filename",
        "file_type",
        "extracted_text",
        "character_count",
    }.isdisjoint(data)


_GROQ_DIAGNOSTIC_VALUES = {
    "stage": {
        "primary_extraction",
        "configuration",
        "analysis_assembly",
    },
    "outcome": {"success", "failure", "fallback", "complete"},
    "request_success": {"true", "false", "not_attempted"},
    "exception_class": {
        "none",
        "HTTPStatusError",
        "ReadTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "ConnectTimeout",
        "ConnectError",
        "NetworkError",
        "RemoteProtocolError",
        "LocalProtocolError",
        "UnsupportedProtocol",
        "RequestError",
        "TimeoutException",
        "ValidationError",
        "JSONDecodeError",
        "KeyError",
        "IndexError",
        "TypeError",
        "ValueError",
        "AttributeError",
    },
    "failure_category": {
        "none",
        "timeout",
        "http_status",
        "request_error",
        "schema_validation",
        "invalid_json",
        "invalid_response",
        "unexpected_error",
        "api_key_not_configured",
    },
    "finish_reason": {
        "stop",
        "length",
        "content_filter",
        "tool_calls",
        "function_call",
        "other",
        "unavailable",
    },
    "response_parsed": {"true", "false"},
    "retry_attempted": {"true", "false"},
    "retry_reason": {
        "retry_after_within_budget",
        "retry_after_missing",
        "retry_after_invalid",
        "retry_after_exceeds_budget",
        "retry_limit_reached",
    },
}


def _filter_groq_diagnostic_message(message: str) -> dict[str, str] | None:
    if not message.startswith("groq_diagnostic "):
        return None

    fields: dict[str, str] = {}
    allowed_fields = (
        set(_GROQ_DIAGNOSTIC_VALUES) | {"http_status"}
    )
    for token in message.split()[1:]:
        key, separator, value = token.partition("=")
        if not separator or "=" in value or key not in allowed_fields or key in fields:
            return None
        if key in _GROQ_DIAGNOSTIC_VALUES and value not in _GROQ_DIAGNOSTIC_VALUES[key]:
            return None
        if key == "http_status" and value != "unavailable":
            if not re.fullmatch(r"[0-9]{3}", value) or not 100 <= int(value) <= 599:
                return None
        fields[key] = value

    if "stage" not in fields:
        return None
    if "retry_attempted" in fields:
        if set(fields) != {"stage", "retry_attempted", "retry_reason", "http_status"}:
            return None
    elif "outcome" not in fields:
        return None
    return fields


@pytest.mark.parametrize("http_status", ["200", "429", "503"])
def test_groq_diagnostic_filter_accepts_numeric_http_status(http_status):
    fields = _filter_groq_diagnostic_message(
        "groq_diagnostic stage=primary_extraction outcome=failure "
        f"request_success=false http_status={http_status} exception_class=HTTPStatusError "
        "failure_category=http_status finish_reason=unavailable response_parsed=false"
    )

    assert fields is not None
    assert fields["http_status"] == http_status
    assert fields["request_success"] == "false"
    assert fields["response_parsed"] == "false"
    assert set(fields) == {
        "stage",
        "outcome",
        "request_success",
        "http_status",
        "exception_class",
        "failure_category",
        "finish_reason",
        "response_parsed",
    }


def test_groq_diagnostic_filter_rejects_private_or_unallowlisted_fields():
    safe_event = (
        "groq_diagnostic stage=primary_extraction outcome=success "
        "request_success=true http_status=200 exception_class=none "
        "failure_category=none finish_reason=stop response_parsed=true"
    )
    fields = _filter_groq_diagnostic_message(safe_event)

    assert fields is not None
    assert set(fields) <= (
        set(_GROQ_DIAGNOSTIC_VALUES) | {"http_status"}
    )
    for private_field in (
        "resume_text=synthetic-content",
        "skill_name=synthetic-name",
        "evidence_quote=synthetic-quote",
        "employment_detail=synthetic-role",
        "api_key=synthetic-secret",
        "authorization=synthetic-header",
    ):
        assert _filter_groq_diagnostic_message(f"{safe_event} {private_field}") is None
    assert _filter_groq_diagnostic_message(
        safe_event.replace("http_status=200", "http_status=600")
    ) is None


@pytest.mark.parametrize(
    (
        "statuses",
        "retry_after",
        "retry_budget",
        "expected_calls",
        "expected_reason",
        "expected_retry_attempted",
    ),
    [
        ([429, 200], "0.01", None, 2, "retry_after_within_budget", "true"),
        ([429, 429], "0", None, 2, "retry_limit_reached", "false"),
        ([429], None, None, 1, "retry_after_missing", "false"),
        (
            [429],
            "PRIVATE_RETRY_HEADER_MARKER",
            None,
            1,
            "retry_after_invalid",
            "false",
        ),
        ([429], "-1", None, 1, "retry_after_invalid", "false"),
        ([429], "5.01", None, 1, "retry_after_exceeds_budget", "false"),
        ([429], "0.2", "0.1", 1, "retry_after_exceeds_budget", "false"),
        ([503], "0", None, 1, None, None),
    ],
)
def test_groq_429_retry_is_bounded_and_privacy_safe(
    monkeypatch,
    caplog,
    statuses,
    retry_after,
    retry_budget,
    expected_calls,
    expected_reason,
    expected_retry_attempted,
):
    monkeypatch.delenv("GROQ_MAX_RETRY_WAIT_SECONDS", raising=False)
    if retry_budget is not None:
        monkeypatch.setenv("GROQ_MAX_RETRY_WAIT_SECONDS", retry_budget)
    calls = []

    class FakeClient:
        async def post(self, url, headers=None, json=None):
            calls.append(url)
            status = statuses[min(len(calls) - 1, len(statuses) - 1)]
            response_headers = {}
            if retry_after is not None:
                response_headers["Retry-After"] = retry_after
            return httpx.Response(
                status,
                headers=response_headers,
                request=httpx.Request("POST", url),
            )

    with caplog.at_level("INFO", logger="services.groq_resume_extractor"):
        response = asyncio.run(
            _post_groq_with_429_retry(
                FakeClient(),
                stage="primary_extraction",
                headers={"Authorization": "Bearer PRIVATE_API_KEY_MARKER"},
                payload={"resume": "PRIVATE_RESUME_MARKER"},
            )
        )

    assert response.status_code == statuses[min(expected_calls - 1, len(statuses) - 1)]
    assert len(calls) == expected_calls
    diagnostic_events = [
        record.getMessage()
        for record in caplog.records
        if "groq_diagnostic" in record.getMessage()
    ]
    assert "PRIVATE_API_KEY_MARKER" not in caplog.text
    assert "PRIVATE_RESUME_MARKER" not in caplog.text
    assert "retry_after=" not in caplog.text
    assert "Retry-After" not in caplog.text
    if retry_after not in (None, "0"):
        assert retry_after not in caplog.text

    if expected_reason is None:
        assert diagnostic_events == []
        return

    parsed_events = [_filter_groq_diagnostic_message(event) for event in diagnostic_events]
    assert all(event is not None for event in parsed_events)
    final_event = parsed_events[-1]
    assert final_event == {
        "stage": "primary_extraction",
        "retry_attempted": expected_retry_attempted,
        "retry_reason": expected_reason,
        "http_status": "429",
    }


def test_groq_429_retry_does_not_retry_transport_failures(monkeypatch, caplog):
    calls = []

    class FakeClient:
        async def post(self, url, headers=None, json=None):
            calls.append(url)
            raise httpx.ReadTimeout(
                "PRIVATE_TRANSPORT_ERROR",
                request=httpx.Request("POST", url),
            )

    with caplog.at_level("INFO", logger="services.groq_resume_extractor"):
        with pytest.raises(httpx.ReadTimeout):
            asyncio.run(
                _post_groq_with_429_retry(
                    FakeClient(),
                    stage="primary_extraction",
                    headers={},
                    payload={},
                )
            )

    assert len(calls) == 1
    assert "groq_diagnostic" not in caplog.text
    assert "PRIVATE_TRANSPORT_ERROR" not in caplog.text


def test_groq_primary_extraction_uses_bounded_429_retry(monkeypatch, caplog):
    monkeypatch.setenv("GROQ_API_KEY", "PRIVATE_API_KEY_MARKER")
    monkeypatch.delenv("GROQ_MAX_RETRY_WAIT_SECONDS", raising=False)
    payload = {
        "candidate_category": "Experienced",
        "direct_skills": ["Python"],
        "projects": [],
    }
    request_count = 0
    retry_after = "0.137"

    async def fake_post(self, url, headers=None, **kwargs):
        nonlocal request_count
        request_count += 1
        request = httpx.Request("POST", url)
        if request_count == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": retry_after},
                request=request,
            )
        return _mock_groq_response(url, payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    text = (
        "SUMMARY\nSynthetic software engineer.\n\n"
        "SKILLS\nPython\n\n"
        "EXPERIENCE\nSoftware Engineer | Fictional Systems | 2022 - Present\n"
        "Built synthetic services using Python.\n\n"
        "EDUCATION\nB.S. Computer Science, Fictional Institute, 2021\n"
    )
    with caplog.at_level("INFO", logger="services.groq_resume_extractor"):
        response = client.post(
            "/interview/upload-resume",
            files={"file": make_file(text.encode("utf-8"), "bounded_retry.txt", "text/plain")},
        )

    assert response.status_code == 200
    result = response.json()
    assert result["extraction_source"] == "groq"
    assert result["direct_skills"] == ["Python"]
    assert request_count == 2

    retry_events = [
        _filter_groq_diagnostic_message(record.getMessage())
        for record in caplog.records
        if "groq_diagnostic" in record.getMessage()
        and "retry_attempted=" in record.getMessage()
    ]
    assert retry_events == [
        {
            "stage": "primary_extraction",
            "retry_attempted": "true",
            "retry_reason": "retry_after_within_budget",
            "http_status": "429",
        },
    ]
    assert retry_after not in caplog.text
    assert "PRIVATE_API_KEY_MARKER" not in caplog.text
    assert "Python" not in caplog.text
    assert "synthetic services" not in caplog.text.lower()


def _mock_groq_response(url, primary_payload, request_kwargs):
    return httpx.Response(
        200,
        json={
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(primary_payload)}}
            ]
        },
        request=httpx.Request("POST", url),
    )


def make_pdf_bytes(text: str, num_images: int = 0, video_annot: bool = False) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    resources = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    if num_images > 0:
        xobjs = DictionaryObject()
        for idx in range(num_images):
            img = DecodedStreamObject()
            img.set_data(b"\xff\x00\x00")
            img.update(
                {
                    NameObject("/Type"): NameObject("/XObject"),
                    NameObject("/Subtype"): NameObject("/Image"),
                    NameObject("/Width"): NumberObject(1),
                    NameObject("/Height"): NumberObject(1),
                    NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
                    NameObject("/BitsPerComponent"): NumberObject(8),
                }
            )
            xobjs[NameObject(f"/Im{idx}")] = writer._add_object(img)
        resources[NameObject("/XObject")] = xobjs
    page[NameObject("/Resources")] = resources

    escaped_lines = [
        line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        for line in text.splitlines()
    ]
    ops = " ".join(f"({line}) Tj T*" for line in escaped_lines)
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 72 720 Td 14 TL {ops} ET".encode("latin-1", "replace"))
    page[NameObject("/Contents")] = writer._add_object(stream)

    if video_annot:
        annot = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/RichMedia"),
                NameObject("/Rect"): ArrayObject(
                    [NumberObject(0), NumberObject(0), NumberObject(10), NumberObject(10)]
                ),
            }
        )
        page[NameObject("/Annots")] = ArrayObject([writer._add_object(annot)])

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def make_docx_bytes(lines: list[str], num_images: int = 0, include_video: bool = False) -> bytes:
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    if num_images == 0 and not include_video:
        return buf.getvalue()

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        for idx in range(num_images):
            zout.writestr(f"word/media/image{idx + 1}.png", _TINY_PNG)
        if include_video:
            zout.writestr("word/media/intro.mp4", b"fake-mp4-video-stream")
    return out.getvalue()


def sample_resume_text(grad_year: int | None = None, experience_block: str = "") -> str:
    edu_line = f"B.Tech in Computer Science, ABC University ({grad_year})" if grad_year else "B.Tech in Computer Science, ABC University"
    parts = [
        "John Doe",
        "Portfolio: https://example.com/johndoe",
        "",
        "Education",
        edu_line,
        "",
        "Skills",
        "Java, Python, SQL",
        "",
        "Projects",
        "Developed a web application using React, FastAPI, and MongoDB.",
    ]
    if experience_block:
        parts.extend(["", experience_block])
    return "\n".join(parts)


# --- Valid format & media count tests ---

def test_valid_txt_resume():
    txt = sample_resume_text(grad_year=CURRENT_YEAR + 1).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "resume.txt", "text/plain")})
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["validation_status"] == "valid"
    assert_upload_response_omits_internal_fields(data)
    assert data["direct_skills"] == ["Java", "Python", "SQL"]
    assert data["project_skills"] == ["React", "FastAPI", "MongoDB"]


def test_valid_pdf_resume():
    pdf_bytes = make_pdf_bytes(sample_resume_text(grad_year=CURRENT_YEAR + 1))
    response = client.post("/interview/upload-resume", files={"file": make_file(pdf_bytes, "resume.pdf", "application/pdf")})
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["validation_status"] == "valid"
    assert_upload_response_omits_internal_fields(data)
    assert data["direct_skills"] == ["Java", "Python", "SQL"]
    assert data["project_skills"] == ["React", "FastAPI", "MongoDB"]


def test_valid_docx_resume():
    docx_bytes = make_docx_bytes(sample_resume_text(grad_year=CURRENT_YEAR + 1).splitlines())
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(docx_bytes, "resume.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["validation_status"] == "valid"
    assert_upload_response_omits_internal_fields(data)


def test_pdf_with_one_profile_photo_accepted():
    pdf_bytes = make_pdf_bytes(sample_resume_text(grad_year=CURRENT_YEAR + 1), num_images=1)
    response = client.post("/interview/upload-resume", files={"file": make_file(pdf_bytes, "photo.pdf", "application/pdf")})
    assert response.status_code == 200
    assert response.json()["validation_status"] == "valid"


def test_pdf_with_multiple_images_rejected():
    pdf_bytes = make_pdf_bytes(sample_resume_text(grad_year=CURRENT_YEAR + 1), num_images=2)
    response = client.post("/interview/upload-resume", files={"file": make_file(pdf_bytes, "multi.pdf", "application/pdf")})
    assert response.status_code == 400
    assert "at most 1 embedded image" in response.json()["detail"].lower()


def test_docx_with_one_image_accepted():
    docx_bytes = make_docx_bytes(sample_resume_text(grad_year=CURRENT_YEAR + 1).splitlines(), num_images=1)
    response = client.post("/interview/upload-resume", files={"file": make_file(docx_bytes, "photo.docx")})
    assert response.status_code == 200
    assert response.json()["validation_status"] == "valid"


def test_docx_with_multiple_images_rejected():
    docx_bytes = make_docx_bytes(sample_resume_text(grad_year=CURRENT_YEAR + 1).splitlines(), num_images=2)
    response = client.post("/interview/upload-resume", files={"file": make_file(docx_bytes, "multi.docx")})
    assert response.status_code == 400
    assert "at most 1 embedded image" in response.json()["detail"].lower()


# --- Emoji & video validation tests ---

def test_resume_with_emojis_rejected():
    text = sample_resume_text(grad_year=CURRENT_YEAR + 1) + "\nSummary\nPassionate developer 🚀🔥"
    response = client.post("/interview/upload-resume", files={"file": make_file(text.encode("utf-8"), "emoji.txt")})
    assert response.status_code == 400
    assert "emoji" in response.json()["detail"].lower()


def test_resume_with_ordinary_bullets_and_currency_accepted():
    text = (
        "Education\n"
        f"• B.Tech Computer Science ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "• Python, SQL, FastAPI\n\n"
        "Projects\n"
        "• Built salary tracker (₹15 LPA) – FastAPI & PostgreSQL\n"
    )
    response = client.post("/interview/upload-resume", files={"file": make_file(text.encode("utf-8"), "bullets.txt")})
    assert response.status_code == 200
    assert response.json()["validation_status"] == "valid"


def test_pdf_and_docx_with_embedded_video_rejected():
    pdf_video = make_pdf_bytes(sample_resume_text(grad_year=CURRENT_YEAR + 1), video_annot=True)
    res_pdf = client.post("/interview/upload-resume", files={"file": make_file(pdf_video, "video.pdf", "application/pdf")})
    assert res_pdf.status_code == 400
    assert "video" in res_pdf.json()["detail"].lower()

    docx_video = make_docx_bytes(sample_resume_text(grad_year=CURRENT_YEAR + 1).splitlines(), include_video=True)
    res_docx = client.post("/interview/upload-resume", files={"file": make_file(docx_video, "video.docx")})
    assert res_docx.status_code == 400
    assert "video" in res_docx.json()["detail"].lower()


# --- Content-level non-resume rejection tests ---

def test_non_resume_pdf_rejected():
    menu_pdf = make_pdf_bytes("Bella Italia Restaurant Menu\nStarters\nGarlic Bread - $6\nMain Course\nMargherita Pizza - $14\nDesserts\nTiramisu - $8")
    response = client.post("/interview/upload-resume", files={"file": make_file(menu_pdf, "menu.pdf", "application/pdf")})
    assert response.status_code == 400
    assert "valid resume" in response.json()["detail"].lower()


def test_non_resume_docx_rejected():
    book_docx = make_docx_bytes([
        "Chapter 1: The Dawn of Time",
        "It was a bright cold day in April, and the clocks were striking thirteen.",
        "The protagonist reflected on his life experience and skills in survival.",
    ])
    response = client.post("/interview/upload-resume", files={"file": make_file(book_docx, "book.docx")})
    assert response.status_code == 400
    assert "valid resume" in response.json()["detail"].lower()


def test_non_resume_txt_and_single_keyword_rejected():
    random_txt = b"Hello world!\nThis is a random text document with no resume structure."
    res_random = client.post("/interview/upload-resume", files={"file": make_file(random_txt, "random.txt")})
    assert res_random.status_code == 400
    assert "valid resume" in res_random.json()["detail"].lower()

    single_kw = b"Skills\nPython, SQL, communication"
    res_single = client.post("/interview/upload-resume", files={"file": make_file(single_kw, "single.txt")})
    assert res_single.status_code == 400
    assert "valid resume" in res_single.json()["detail"].lower()


# --- Candidate classification tests ---

def test_classification_fresher_future_graduation():
    future_year = CURRENT_YEAR + 1
    txt = sample_resume_text(grad_year=future_year).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "fresher.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["candidate_category"] == "Fresher"
    assert data["graduation_year"] == future_year
    assert data["experience_evidence"] == []


def test_classification_experienced_with_professional_experience():
    past_year = CURRENT_YEAR - 2
    txt = sample_resume_text(
        grad_year=past_year,
        experience_block="Experience\nSoftware Engineer at Acme Corp (2024 - Present)\nBuilt backend APIs with Python.",
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "exp.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["candidate_category"] == "Experienced"
    assert data["graduation_year"] == past_year
    assert len(data["experience_evidence"]) >= 1


def test_deterministic_fallback_extracts_undated_employment_without_projects():
    text = (
        "John Doe\n"
        "Portfolio: https://example.com/johndoe\n\n"
        "Education\n"
        f"B.Tech in Computer Science, ABC University ({CURRENT_YEAR - 2})\n\n"
        "Experience\n"
        "Software Engineer — Acme Corp\n\n"
        "Projects\n"
        "Personal Budget Tracker\n"
        "• Built a budgeting application with Python.\n\n"
        "Skills\n"
        "Python, SQL\n"
    ).encode("utf-8")

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "undated_experience.txt", "text/plain")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["extraction_source"] == "fallback"
    assert data["candidate_category"] == "Experienced"
    assert data["experience_evidence"] == ["Software Engineer, Acme Corp"]
    assert len(data["employment_records"]) == 1
    record = data["employment_records"][0]
    assert record["job_title"] == "Software Engineer"
    assert record["employer"] == "Acme Corp"
    assert record["start_date"] == ""
    assert record["end_date"] == ""
    assert record["dates"] == ""
    assert record["is_current"] is None
    assert "Personal Budget Tracker" not in str(record)


def test_stage4_6_mixed_dated_and_undated_employment_extracted_separately():
    text = (
        "John Doe\n"
        "Education\n"
        f"B.Tech in Computer Science, ABC University ({CURRENT_YEAR - 2})\n\n"
        "Experience\n"
        "Software Engineer \u2014 Acme Corp\n"
        "Jan 2022 \u2013 Dec 2023\n"
        "Backend Developer \u2014 BetaTech\n\n"
        "Projects\n"
        "Personal Budget Tracker\n"
        "\u2022 Built a budgeting application with Python.\n\n"
        "Skills\n"
        "Python, SQL\n"
    ).encode("utf-8")

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "mixed_employment.txt", "text/plain")},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data["employment_records"]) == 2
    records = {record["job_title"]: record for record in data["employment_records"]}
    assert set(records) == {"Software Engineer", "Backend Developer"}
    assert records["Software Engineer"]["employer"] == "Acme Corp"
    assert records["Software Engineer"]["dates"] == "Jan 2022 \u2013 Dec 2023"
    assert records["Software Engineer"]["is_current"] is False
    assert records["Backend Developer"]["employer"] == "BetaTech"
    assert records["Backend Developer"]["dates"] == ""
    assert records["Backend Developer"]["start_date"] == ""
    assert records["Backend Developer"]["end_date"] == ""
    assert records["Backend Developer"]["is_current"] is None
    assert "Personal Budget Tracker" not in str(data["employment_records"])
    assert any("Software Engineer" in item for item in data["experience_evidence"])
    assert any("Backend Developer" in item for item in data["experience_evidence"])


def test_stage4_6_separate_line_undated_title_and_employer_extracted():
    text = (
        "John Doe\n"
        "Education\n"
        f"B.Tech in Computer Science, ABC University ({CURRENT_YEAR - 2})\n\n"
        "Experience\n"
        "Software Engineer\n"
        "Acme Corp\n\n"
        "Projects\n"
        "Personal Budget Tracker\n"
        "\u2022 Built a budgeting application with Python.\n\n"
        "Skills\n"
        "Python, SQL\n"
    ).encode("utf-8")

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "separate_line_undated.txt", "text/plain")},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data["employment_records"]) == 1
    record = data["employment_records"][0]
    assert record["job_title"] == "Software Engineer"
    assert record["employer"] == "Acme Corp"
    assert record["dates"] == ""
    assert record["start_date"] == ""
    assert record["end_date"] == ""
    assert record["is_current"] is None
    assert "Personal Budget Tracker" not in str(data["employment_records"])


def test_classification_experienced_with_internship():
    past_year = CURRENT_YEAR - 1
    txt = sample_resume_text(
        grad_year=past_year,
        experience_block="Internships\nBackend Engineering Intern at TechStart (6 months)",
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "intern.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["candidate_category"] == "Experienced"
    assert data["graduation_year"] == past_year
    assert any("Intern" in item for item in data["experience_evidence"])


def test_classification_graduated_but_not_experienced():
    past_year = CURRENT_YEAR - 1
    txt = sample_resume_text(grad_year=past_year).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "grad_no_exp.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["candidate_category"] == "Graduated but not Experienced"
    assert data["graduation_year"] == past_year
    assert data["experience_evidence"] == []


def test_missing_or_ambiguous_graduation_year():
    txt = sample_resume_text(grad_year=None).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "no_year.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["graduation_year"] is None
    assert data["experience_evidence"] == []
    assert data["candidate_category"] == "Fresher"


def test_education_without_degree_is_needs_review():
    text = (
        "Education\n"
        "Higher Secondary Schooling\n\n"
        "Skills\n"
        "Python, SQL\n\n"
        "Projects\n"
        "Built a REST API with FastAPI.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "no_degree.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["graduation_year"] is None
    assert data["experience_evidence"] == []
    assert data["candidate_category"] == "Needs Review"


def test_degree_without_year_with_explicit_completion_is_graduated():
    """Degree listed without year but with explicit completion wording is Graduated but not Experienced."""
    text = (
        "Education\n"
        "B.E. in Computer Science Engineering, Graduated\n\n"
        "Skills\n"
        "Python, React\n\n"
        "Projects\n"
        "Web App\n"
        "• Built a web app with React\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "degree_graduated_no_year.txt")})
    print("\nSTATUS:", response.status_code)
    print("BODY:", response.text)

    assert response.status_code == 200
    data = response.json()
    assert data["graduation_year"] is None
    assert data["experience_evidence"] == []
    assert data["candidate_category"] == "Graduated but not Experienced"


def test_summary_and_project_statements_not_counted_as_experience():
    """General summary claims, skill claims, and project descriptions must not become experience evidence."""
    text = (
        "Education\n"
        f"B.Tech in Computer Science ({CURRENT_YEAR + 1})\n\n"
        "Summary\n"
        "Hands-on experience in Python, Artificial Intelligence, and full-stack development.\n\n"
        "Experience\n"
        "Hands-on experience in Python, Artificial Intelligence...\n"
        "Developed AI and NLP applications...\n"
        "Developed full-stack applications...\n\n"
        "Skills\n"
        "Python, React, FastAPI\n\n"
        "Projects\n"
        "AI Platform\n"
        "• Developed AI and NLP applications using Python\n"
        "• Developed full-stack applications with React\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "summary_not_exp.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["experience_evidence"] == []
    assert data["candidate_category"] == "Fresher"


def test_worked_with_and_lone_job_title_not_counted_as_experience():
    """Lines like 'Worked with Python and React' or lone titles like 'Software Engineer' without org/dates do not count."""
    text = (
        "Education\n"
        f"B.Tech in Computer Science ({CURRENT_YEAR + 1})\n\n"
        "Experience\n"
        "Worked with Python and React\n"
        "Software Engineer\n\n"
        "Skills\n"
        "Python, React\n\n"
        "Projects\n"
        "Portfolio\n"
        "• Built web app with React\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "not_exp.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["experience_evidence"] == []
    assert data["candidate_category"] == "Fresher"


def test_negative_or_seeking_internship_statements_not_counted_as_experience():
    """Negative or seeking statements about internships and bare keyword must not count as experience."""
    text = (
        "Education\n"
        f"B.Tech in Computer Science ({CURRENT_YEAR + 1})\n\n"
        "Internships\n"
        "No internship experience\n"
        "Looking for an internship\n"
        "Internship opportunities in Python\n"
        "Internship\n\n"
        "Skills\n"
        "Python, React\n\n"
        "Projects\n"
        "Portfolio\n"
        "• Built web app with React\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "seeking_intern.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["experience_evidence"] == []
    assert data["candidate_category"] == "Fresher"


def test_missing_graduation_year_with_pursuing_evidence():
    txt = (
        "Education\n"
        "Pursuing B.Tech in Computer Science, ABC University\n\n"
        "Skills\n"
        "Python, SQL\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "pursuing.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["graduation_year"] is None
    assert data["experience_evidence"] == []
    assert data["candidate_category"] == "Fresher"


def test_missing_graduation_year_with_experience_evidence():
    txt = sample_resume_text(
        grad_year=None,
        experience_block="Internships\nSoftware Engineering Intern at Acme Labs",
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "exp_no_year.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["graduation_year"] is None
    assert len(data["experience_evidence"]) >= 1
    assert data["candidate_category"] == "Experienced"


# --- Separate skills extraction tests ---

def test_direct_and_project_skills_extracted_separately():
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR - 1})\n\n"
        "Skills\n"
        "Java, Python, SQL\n\n"
        "Projects\n"
        "Developed a web application using React, FastAPI, and MongoDB.\n"
        "Built another microservice with Python and Docker.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "skills.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["direct_skills"] == ["Java", "Python", "SQL"]
    assert data["project_skills"] == ["React", "FastAPI", "MongoDB", "Python", "Docker"]
    assert data["all_skills"] == ["Java", "Python", "SQL", "React", "FastAPI", "MongoDB", "Docker"]


# --- Existing file size, corrupted-file, and normalization tests ---

def test_unsupported_extension():
    response = client.post("/interview/upload-resume", files={"file": make_file(b"data", "image.jpg", "image/jpeg")})
    assert response.status_code == 400
    assert "Unsupported file type" in response.json()["detail"]


def test_empty_file():
    response = client.post("/interview/upload-resume", files={"file": make_file(b"", "empty.txt", "text/plain")})
    assert response.status_code == 400
    assert "Empty file" in response.json()["detail"]


def test_exact_5mb_and_oversized_file():
    base = sample_resume_text(grad_year=CURRENT_YEAR + 1).encode("utf-8") + b"\n"
    padding = b" " * (5 * 1024 * 1024 - len(base))
    res_exact = client.post("/interview/upload-resume", files={"file": make_file(base + padding, "max.txt", "text/plain")})
    assert res_exact.status_code == 200

    oversized = b"a" * (5 * 1024 * 1024 + 1)
    res_big = client.post("/interview/upload-resume", files={"file": make_file(oversized, "too_big.txt", "text/plain")})
    assert res_big.status_code == 413
    assert "File too large" in res_big.json()["detail"]


def test_corrupted_pdf_docx_and_mismatched_txt():
    bad_pdf = client.post("/interview/upload-resume", files={"file": make_file(b"not a pdf", "bad.pdf", "application/pdf")})
    assert bad_pdf.status_code == 400
    assert "valid PDF" in bad_pdf.json()["detail"]

    bad_docx = client.post("/interview/upload-resume", files={"file": make_file(b"not a docx", "bad.docx", "application/octet-stream")})
    assert bad_docx.status_code == 400
    assert "valid DOCX" in bad_docx.json()["detail"]

    mismatched_txt = client.post("/interview/upload-resume", files={"file": make_file(b"%PDF-1.4\nfake", "fake.txt", "text/plain")})
    assert mismatched_txt.status_code == 400


def test_scanned_pdf_and_whitespace_only_rejected():
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    res_pdf = client.post("/interview/upload-resume", files={"file": make_file(buf.getvalue(), "scanned.pdf", "application/pdf")})
    assert res_pdf.status_code == 400
    assert "no readable text" in res_pdf.json()["detail"].lower()

    res_ws = client.post("/interview/upload-resume", files={"file": make_file(b"   \r\n\t  \n", "blank.txt", "text/plain")})
    assert res_ws.status_code == 400
    assert "no readable text" in res_ws.json()["detail"].lower()


def test_normalize_text_and_unicode():
    assert normalize_text("  SUMMARY  \r\n\r\n\x00- Python\t\t& FastAPI\r\n") == "SUMMARY\n\n- Python & FastAPI"


def test_normalize_text_replaces_non_breaking_spaces():
    """NBSP and narrow NBSP become ordinary spaces so tokens split correctly."""
    assert normalize_text("Java\u00a0Script") == "Java Script"
    assert normalize_text("Python\u202fSQL") == "Python SQL"
    assert "\u00a0" not in normalize_text("Python\u00a0\u00a0SQL")


def test_normalize_text_preserves_zero_width_characters():
    """Zero-width characters can carry meaning, so they are preserved as extracted."""
    assert normalize_text("Java\u200bScript") == "Java\u200bScript"
    assert normalize_text("Python\u200c\u200dSQL") == "Python\u200c\u200dSQL"
    assert normalize_text("\ufeffSUMMARY") == "\ufeffSUMMARY"
    assert normalize_text("Node\u2060.js") == "Node\u2060.js"


def test_normalize_text_preserves_replacement_characters():
    """U+FFFD is not rewritten into a guessed dash."""
    assert normalize_text("A \ufffd B") == "A \ufffd B"
    assert "\u2013" not in normalize_text("A \ufffd B")


def test_normalize_text_preserves_hyphens_and_dashes():
    """Genuine hyphens and dashes are never rewritten."""
    assert normalize_text("full-time") == "full-time"
    assert normalize_text("A – B") == "A – B"
    assert normalize_text("A — B") == "A — B"


def test_normalize_text_applies_unicode_nfc():
    """Decomposed sequences are composed under NFC without changing meaning."""
    decomposed = "Cafe\u0301"
    assert normalize_text(decomposed) == "Caf\u00e9"
    assert normalize_text("e\u0301") == "\u00e9"


def test_normalize_text_preserves_technical_terms():
    """C++, C#, .NET and Node.js survive normalization byte-for-byte."""
    text = "C++, C#, .NET, Node.js, C++ and C# and .NET and Node.js"
    assert normalize_text(text) == text


def test_normalize_text_preserves_genuine_question_marks():
    """A real question mark is never rewritten to an en dash."""
    assert normalize_text("TALQS ? Transformer-based Legal QA") == "TALQS ? Transformer-based Legal QA"
    assert normalize_text("Is the pipeline ready ? Yes") == "Is the pipeline ready ? Yes"
    assert "\u2013" not in normalize_text("Ready ? Set ? Go")


def test_normalize_text_preserves_paragraph_boundaries():
    """Blank lines that separate paragraphs are kept (collapsed to one, never removed)."""
    assert normalize_text("SUMMARY\n\nBuilt APIs.\n\nSKILLS\nPython") == "SUMMARY\n\nBuilt APIs.\n\nSKILLS\nPython"
    assert normalize_text("\n\nA\n\n\n\nB\n\n") == "A\n\nB"


def test_normalize_text_collapses_runs_of_blank_lines_consistently():
    """Any run of blank (or whitespace-only) lines becomes exactly one boundary."""
    assert normalize_text("A\n\n\n\n\nB") == "A\n\nB"
    assert normalize_text("A\n \n\t\nB") == "A\n\nB"
    assert normalize_text("A\n\nB\n\nC") == "A\n\nB\n\nC"


def test_docx_paragraphs_stay_on_separate_lines():
    """Adjacent DOCX paragraphs are not merged into a single line."""
    from services.resume_extractor import extract_text_from_file

    content = make_docx_bytes(["SUMMARY", "SKILLS", "Python"])
    text = extract_text_from_file("resume.docx", content)

    assert text == "SUMMARY\nSKILLS\nPython"
    assert "SUMMARY SKILLS" not in text


def test_docx_heading_and_text_not_merged_into_one_line():
    """A heading and the following paragraph stay on separate lines."""
    from services.resume_extractor import extract_text_from_file

    content = make_docx_bytes(["EDUCATION", "B.Tech CS 2024", "", "SKILLS", "Python"])
    text = extract_text_from_file("edu.docx", content)

    assert "EDUCATION B.Tech CS 2024" not in text
    assert text.splitlines()[:2] == ["EDUCATION", "B.Tech CS 2024"]


def test_docx_table_text_and_separation_preserved():
    """Table rows keep their tab-separated cells and their own lines."""
    from services.resume_extractor import extract_text_from_file

    doc = Document()
    doc.add_paragraph("SKILLS")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Python"
    table.cell(0, 1).text = "SQL"
    table.cell(1, 0).text = "AWS"
    table.cell(1, 1).text = "Docker"
    buf = io.BytesIO()
    doc.save(buf)

    text = extract_text_from_file("table.docx", buf.getvalue())

    assert text == "SKILLS\nPython\tSQL\nAWS\tDocker"


def _make_pdf_with_pages(page_lines: list[list[str]]) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    for lines in page_lines:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        escaped = [
            line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            for line in lines
        ]
        ops = " ".join(f"({line}) Tj T*" for line in escaped)
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td 14 TL {ops} ET".encode("latin-1", "replace"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_pdf_pages_use_original_single_newline_separator():
    """The original PDF page separator is kept; no extra blank line is injected."""
    from services.resume_extractor import extract_text_from_file

    content = _make_pdf_with_pages([["SUMMARY"], ["SKILLS", "Python"]])
    raw = extract_text_from_file("pages.pdf", content)

    # pypdf already terminates each page with a newline, so the join adds no extra one.
    assert "\n\n\n" not in raw
    assert "\n\n" in raw

    # Normalization still yields exactly one paragraph boundary between pages.
    text = normalize_text(raw)
    parts = text.split("\n\n")
    assert len(parts) == 2
    assert parts[0].strip() == "SUMMARY"
    assert parts[1].splitlines()[:2] == ["SKILLS", "Python"]


def test_single_page_pdf_keeps_adjacent_lines():
    """A single-page PDF keeps its lines without an extra blank boundary."""
    from services.resume_extractor import extract_text_from_file

    content = make_pdf_bytes("SUMMARY\nSKILLS\nPython")
    text = extract_text_from_file("one_page.pdf", content)

    assert "SUMMARY\nSKILLS\nPython" in text


def test_normalize_text_does_not_join_across_blank_line():
    """A paragraph boundary is never crossed by the hyphen repair."""
    assert normalize_text("Java-\n\nScript") == "Java-\n\nScript"


def test_normalize_text_does_not_join_short_prefix_continuation():
    """A short prefix fragment such as 'Co-' never joins, so 'Co-Founder' survives."""
    assert normalize_text("Co-\nFounder") == "Co-\nFounder"
    assert normalize_text("Re-\nBuild") == "Re-\nBuild"


def test_normalize_text_does_not_join_after_digit():
    """A hyphen after a digit (e.g. a year range) is left alone."""
    assert normalize_text("2020-\n2021") == "2020-\n2021"


def test_normalize_text_does_not_join_before_bullet():
    """A bulleted continuation line is never merged into the previous line."""
    assert normalize_text("Summary-\n• Item") == "Summary-\n• Item"


def test_normalize_text_unwrap_preserves_technical_terms():
    """Stage A guarantees still hold after the hyphen repair."""
    text = "C++, C#, .NET, Node.js"
    assert normalize_text(text) == text
    assert normalize_text("C++-\nNode.js") == "C++-\nNode.js"


def test_normalize_text_keeps_single_line_compound():
    """An ordinary hyphenated compound on one line is unchanged."""
    assert normalize_text("full-time") == "full-time"
    assert normalize_text("A full-time role") == "A full-time role"


# --- Improved direct skill extraction tests ---

def test_direct_skills_strip_category_prefixes_and_normalize():
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Languages: Python, JS, Java-\n"
        "Script, HTML, HTML5\n"
        "Web: React, Express, Express JS, Node.js\n"
        "AI/ML: Artificial Intelligence, NLP\n"
        "Database & Tools: MySQL, Git\n"
        "Core: Data Structures and\n"
        "Algorithms, OOPs\n\n"
        "Projects\n"
        "Built a portfolio site using HTML and CSS.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "prefs.txt")})
    assert response.status_code == 200
    skills = response.json()["direct_skills"]
    assert skills == [
        "Python",
        "JavaScript",
        "HTML",
        "HTML5",
        "React",
        "Express.js",
        "Node.js",
        "Artificial Intelligence",
        "Natural Language Processing (NLP)",
        "MySQL",
        "Git",
        "Data Structures and Algorithms",
        "OOP",
    ]
    assert "AI" not in skills
    assert not any(":" in s for s in skills)


def test_direct_skills_newline_separated():
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python\n"
        "MySQL\n"
        "Docker\n\n"
        "Projects\n"
        "Built a CLI tool in Python.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "nl.txt")})
    assert response.status_code == 200
    assert response.json()["direct_skills"] == ["Python", "MySQL", "Docker"]


# --- Improved project skill extraction tests ---

def test_project_skills_extract_explicit_ml_and_web_tech_without_inference():
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python, Docker, Kubernetes\n\n"
        "Projects\n"
        "Image Super-Resolution: Implemented SRCNN and CNN models using PyTorch, NumPy, and Pandas.\n"
        "TALQS: Built a question answering system using T5, BERT, Transformer models, NLP, and Information retrieval.\n"
        "Web App: Built full-stack app with React, Node.js, Express, Express JS, HTML, CSS, JS.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "proj.txt")})
    assert response.status_code == 200
    data = response.json()
    ps = data["project_skills"]
    for expected in [
        "SRCNN", "CNN", "PyTorch", "NumPy", "Pandas",
        "T5", "BERT", "Transformer models", "Natural Language Processing (NLP)",
        "Information retrieval", "React", "Node.js", "Express.js",
        "HTML", "CSS", "JavaScript",
    ]:
        assert expected in ps
    # Direct skills not mentioned in projects must not be copied/inferred into project_skills.
    assert "Docker" not in ps
    assert "Kubernetes" not in ps
    # No duplicate Express.js or JavaScript.
    assert ps.count("Express.js") == 1
    assert ps.count("JavaScript") == 1
    assert data["experience_evidence"] == []


def test_all_skills_combines_direct_and_project_skills_without_duplicates():
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "JavaScript, Node.js, Express.js, HTML\n\n"
        "Projects\n"
        "Built a service with JS, Node.js, Express, HTML5, and PyTorch.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "all_skills.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["direct_skills"] == ["JavaScript", "Node.js", "Express.js", "HTML"]
    assert data["project_skills"] == ["JavaScript", "Node.js", "Express.js", "HTML5", "PyTorch"]
    assert data["all_skills"] == ["JavaScript", "Node.js", "Express.js", "HTML", "HTML5", "PyTorch"]
    assert "overall_skills" not in data


# --- Additional classification edge-case tests ---

def test_classification_current_graduation_year_without_and_with_experience():
    no_exp = sample_resume_text(grad_year=CURRENT_YEAR).encode("utf-8")
    res_no_exp = client.post("/interview/upload-resume", files={"file": make_file(no_exp, "curr_no_exp.txt")})
    assert res_no_exp.status_code == 200
    assert res_no_exp.json()["candidate_category"] == "Fresher"
    assert res_no_exp.json()["graduation_year"] == CURRENT_YEAR

    with_exp = sample_resume_text(
        grad_year=CURRENT_YEAR,
        experience_block="Experience\nSoftware Engineer Intern at ExampleCo (2025)",
    ).encode("utf-8")
    res_with_exp = client.post("/interview/upload-resume", files={"file": make_file(with_exp, "curr_exp.txt")})
    assert res_with_exp.status_code == 200
    assert res_with_exp.json()["candidate_category"] == "Experienced"
    assert res_with_exp.json()["graduation_year"] == CURRENT_YEAR


def test_classification_current_year_range_without_completion_is_fresher():
    """Degree range like 2022-2026 alone does not prove degree completion without explicit wording."""
    text = (
        "Education\n"
        f"B.Tech in Computer Science ({CURRENT_YEAR - 4} - {CURRENT_YEAR})\n\n"
        "Skills\n"
        "Python, SQL\n\n"
        "Projects\n"
        "Built a REST API with FastAPI.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "curr_range_fresher.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["graduation_year"] == CURRENT_YEAR
    assert data["candidate_category"] == "Fresher"
    assert data["experience_evidence"] == []


def test_classification_current_year_with_explicit_completion_is_graduated():
    """Current year degree with explicit completion wording is classified as graduated."""
    text = (
        "Education\n"
        f"B.Tech in Computer Science, Graduated {CURRENT_YEAR}\n\n"
        "Skills\n"
        "Python, SQL\n\n"
        "Projects\n"
        "Built a REST API with FastAPI.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "curr_graduated.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["graduation_year"] == CURRENT_YEAR
    assert data["candidate_category"] == "Graduated but not Experienced"
    assert data["experience_evidence"] == []


def test_ongoing_education_range_classified_as_fresher_without_inventing_year():
    text = (
        "Education\n"
        f"B.Tech in Computer Science, ABC University ({CURRENT_YEAR - 2} - Present)\n\n"
        "Skills\n"
        "Python, SQL\n\n"
        "Projects\n"
        "Built a REST API with FastAPI.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "ongoing.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["graduation_year"] is None
    assert data["candidate_category"] == "Fresher"
    assert data["experience_evidence"] == []


def test_projects_and_achievements_alone_do_not_count_as_experience():
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR - 1})\n\n"
        "Skills\n"
        "Python, React\n\n"
        "Projects\n"
        "Worked as lead developer on campus portal using React and Node.js.\n\n"
        "Achievements\n"
        "Won Smart India Hackathon 2024.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "proj_only.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["experience_evidence"] == []
    assert data["candidate_category"] == "Graduated but not Experienced"


# --- Frontend structured resume analysis integration tests ---

def test_consultation_page_has_structured_resume_analysis_markup_and_js():
    html_res = client.get("/consultation")
    assert html_res.status_code == 200
    html = html_res.text
    for elem_id in [
        "resume_analysis_panel",
        "resume_meta_validation",
        "resume_meta_filename",
        "resume_meta_filetype",
        "resume_meta_charcount",
        "resume_candidate_category",
        "resume_graduation_year",
        "resume_experience_evidence",
        "resume_direct_skills",
        "resume_project_skills",
        "resume_extracted_details",
        "resume_extracted",
    ]:
        assert f'id="{elem_id}"' in html
    assert "View Extracted Resume Text" in html

    js_res = client.get("/static/app.js")
    assert js_res.status_code == 200
    js = js_res.text
    assert "renderResumeAnalysis" in js
    assert "resetResumeResults" in js
    assert "Analyzing..." in js
    assert "Upload failed:" in js
    for private_response_field in (
        "data.filename",
        "data.file_type",
        "data.extracted_text",
        "data.character_count",
    ):
        assert private_response_field not in js


# --- Structured project extraction tests ---

def test_structured_projects_extracted_separately_with_models_and_results():
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python, Docker, Kubernetes\n\n"
        "Projects\n"
        "Image Super-Resolution using SRCNN\n"
        "• Enhance low-resolution images using SRCNN and CNN\n"
        "• Trained and evaluated the model on image samples\n"
        "• Approximately 30% improvement in PSNR\n"
        "Tech Stack: PyTorch, NumPy, Pandas\n\n"
        "TALQS: Built a question answering system using T5, BERT, Transformer models, NLP, and Information retrieval.\n"
        "• Implemented passage ranking and answer generation\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "structured_proj.txt")})
    assert response.status_code == 200
    data = response.json()
    projects = data["projects"]
    assert len(projects) == 2

    p1 = projects[0]
    assert p1["project_name"] == "Image Super-Resolution using SRCNN"
    assert p1["description"]  # concise description generated from bullets
    assert p1["project_name"] not in p1["description"]  # no title repetition
    assert p1["technologies"] == ["PyTorch", "NumPy", "Pandas"]
    assert p1["models_or_algorithms"] == ["SRCNN", "CNN"]
    assert "Enhance low-resolution images using SRCNN and CNN" in p1["features_or_contributions"]
    assert "Trained and evaluated the model on image samples" in p1["features_or_contributions"]
    assert p1["reported_results"] == ["Approximately 30% improvement in PSNR"]
    # Direct skills not in this project must not leak into it.
    assert "Docker" not in p1["technologies"]
    assert "T5" not in p1["models_or_algorithms"]

    p2 = projects[1]
    assert p2["project_name"] == "TALQS"
    assert "question answering system" in p2["description"]
    assert p2["models_or_algorithms"] == ["T5", "BERT", "Transformer models"]
    assert "Natural Language Processing (NLP)" in p2["technologies"]
    assert "Information retrieval" in p2["technologies"]
    assert "Implemented passage ranking and answer generation" in p2["features_or_contributions"]
    assert p2["reported_results"] == []
    # Technologies from p1 must not leak into p2.
    assert "PyTorch" not in p2["technologies"]
    assert "SRCNN" not in p2["models_or_algorithms"]

    # Existing all_skills behavior remains unchanged.
    assert "Docker" in data["all_skills"]
    assert "PyTorch" in data["all_skills"]
    assert "T5" in data["all_skills"]


def test_structured_project_missing_details_returns_empty_fields_without_invention():
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python, SQL\n\n"
        "Projects\n"
        "Developed a simple personal notes tracker.\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "minimal_proj.txt")})
    assert response.status_code == 200
    data = response.json()
    assert len(data["projects"]) == 1
    proj = data["projects"][0]
    assert proj["project_name"] == ""
    assert proj["description"] == "Developed a simple personal notes tracker."
    assert proj["technologies"] == []
    assert proj["models_or_algorithms"] == []
    assert proj["features_or_contributions"] == []
    assert proj["reported_results"] == []
    assert proj["quantitative_details"] == []


def test_actual_pdf_resume_three_projects_and_wrapped_lines():
    text = (
        "Education\n"
        f"B.Tech in Computer Science ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Languages: Python, JS, HTML, CSS\n"
        "Database & Tools: MySQL, Docker\n\n"
        "Projects\n"
        "Image Super-Resolution using SRCNN | Deep Learning / Computer Vision | https://github.com/user/srcnn\n"
        "• Implemented SRCNN architecture in PyTorch to enhance low-resolution\n"
        "images across 1,000+ image samples\n"
        "• Achieved approximately 30% improvement in visual quality using NumPy and Pandas\n\n"
        "TALQS – Transformer-based Architecture for Legal Question Answering\n"
        "and Summarization\n"
        "Generative AI / NLP\n"
        "https://github.com/user/talqs\n"
        "• Built a legal NLP pipeline using T5, BERT, and Transformer models for\n"
        "Information retrieval over 500+ legal documents/text samples\n\n"
        "Online Book Library Management System | Full Stack Web Development\n"
        "• Built 10+ responsive pages with React, HTML, CSS, and JS\n"
        "• Developed 5+ REST APIs using Node.js and Express JS\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "actual_resume.txt")})
    assert response.status_code == 200
    projects = response.json()["projects"]
    assert [p["project_name"] for p in projects] == [
        "Image Super-Resolution using SRCNN",
        "TALQS – Transformer-based Architecture for Legal Question Answering and Summarization",
        "Online Book Library Management System",
    ]

    p1, p2, p3 = projects
    assert "Deep Learning" not in p1["project_name"]
    assert "TALQS" not in p1["description"]
    assert "https://github.com" not in p1["description"]
    assert p1["description"]  # concise description auto-generated
    assert p1["project_name"] not in p1["description"]  # no title repetition
    assert "Natural Language Processing (NLP)" not in p1["technologies"]
    assert "Docker" not in p1["technologies"]
    assert p1["models_or_algorithms"] == ["SRCNN"]
    assert p1["technologies"] == ["PyTorch", "NumPy", "Pandas"]
    assert p1["features_or_contributions"] == [
        "Implemented SRCNN architecture in PyTorch to enhance low-resolution images across 1,000+ image samples"
    ]
    assert p1["reported_results"] == [
        "Achieved approximately 30% improvement in visual quality using NumPy and Pandas"
    ]
    assert p1["quantitative_details"] == ["1,000+ image samples"]

    assert "Generative AI" not in p2["project_name"]
    assert "https://github.com" not in p2["description"]
    assert p2["description"]  # concise description auto-generated
    assert p2["models_or_algorithms"] == ["T5", "BERT", "Transformer models"]
    assert "Natural Language Processing (NLP)" in p2["technologies"]
    assert "Information retrieval" in p2["technologies"]
    assert "PyTorch" not in p2["technologies"]
    assert p2["features_or_contributions"] == [
        "Built a legal NLP pipeline using T5, BERT, and Transformer models for Information retrieval over 500+ legal documents/text samples"
    ]
    assert p2["reported_results"] == []
    assert p2["quantitative_details"] == ["500+ legal documents/text samples"]

    assert "Full Stack Web Development" not in p3["project_name"]
    assert p3["description"]  # concise description auto-generated
    assert set(p3["technologies"]) >= {"React", "HTML", "CSS", "JavaScript", "Node.js", "Express.js"}
    assert "T5" not in p3["models_or_algorithms"]
    assert p3["features_or_contributions"] == [
        "Built 10+ responsive pages with React, HTML, CSS, and JS",
        "Developed 5+ REST APIs using Node.js and Express JS",
    ]
    assert p3["reported_results"] == []
    assert p3["quantitative_details"] == ["10+ responsive pages", "5+ REST APIs"]

    # No duplicate complete sentences across description, features_or_contributions, and reported_results.
    for proj in projects:
        f_set = set(proj["features_or_contributions"])
        r_set = set(proj["reported_results"])
        q_set = set(proj["quantitative_details"])
        assert f_set.isdisjoint(r_set)
        assert f_set.isdisjoint(q_set)
        assert r_set.isdisjoint(q_set)



# --- Focused cleanup tests for domain labels, descriptions, and result separation ---

def test_domain_labels_stripped_from_project_names():
    """Category labels like 'Deep Learning / Computer Vision' must not appear in project_name."""
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python\n\n"
        "Projects\n"
        "MyProject | Deep Learning / Computer Vision | https://github.com/u/p\n"
        "• Trained a model\n\n"
        "Another | Full Stack Web Development\n"
        "• Built pages\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "domain_label.txt")})
    assert response.status_code == 200
    projects = response.json()["projects"]
    assert projects[0]["project_name"] == "MyProject"
    assert "Deep Learning" not in projects[0]["project_name"]
    assert "Computer Vision" not in projects[0]["project_name"]
    assert projects[1]["project_name"] == "Another"
    assert "Full Stack" not in projects[1]["project_name"]


def test_wrapped_talqs_title_merges_correctly():
    """TALQS title split across two lines should merge into one project_name."""
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python\n\n"
        "Projects\n"
        "TALQS \u2013 Transformer-based Architecture for Legal Question Answering\n"
        "and Summarization\n"
        "Generative AI / NLP\n"
        "\u2022 Built a legal NLP pipeline using T5, BERT, and Transformer models\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "wrapped_talqs.txt")})
    assert response.status_code == 200
    projects = response.json()["projects"]
    assert len(projects) == 1
    p = projects[0]
    assert p["project_name"] == "TALQS \u2013 Transformer-based Architecture for Legal Question Answering and Summarization"
    assert "Generative AI" not in p["project_name"]
    assert "NLP" not in p["project_name"]
    assert "Transformer models" in p["models_or_algorithms"]


def test_concise_description_generated_when_no_explicit_description():
    """When no separate description text exists, a concise summary is generated from bullets."""
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python\n\n"
        "Projects\n"
        "WeatherApp\n"
        "\u2022 Built a weather dashboard using React and OpenWeatherMap API\n"
        "\u2022 Deployed to AWS with Docker containers\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "auto_desc.txt")})
    assert response.status_code == 200
    proj = response.json()["projects"][0]
    assert proj["description"]  # not empty
    assert proj["project_name"] not in proj["description"]  # no title repetition
    assert "weather dashboard" in proj["description"].lower()
    assert "React" in proj["description"]


def test_concise_description_preserves_numeric_details_and_tools():
    """Short prefixes before 'with' or 'using' keep leading numbers and technologies."""
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python, React, FastAPI\n\n"
        "Projects\n"
        "Portal\n"
        "\u2022 Built 10+ responsive pages with React and Tailwind CSS\n"
        "\u2022 Developed 5+ REST endpoints using FastAPI\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "numeric_desc.txt")})
    assert response.status_code == 200
    proj = response.json()["projects"][0]
    assert "10+" in proj["description"]
    assert "React" in proj["description"]


def test_concise_description_condenses_long_clauses():
    """Bullets with long descriptive prefixes (>= 5 words) condense trailing modifier clauses."""
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python, Docker\n\n"
        "Projects\n"
        "CloudDeployer\n"
        "\u2022 Designed and deployed an automated testing pipeline for continuous integration across multiple staging environments\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "long_clause.txt")})
    assert response.status_code == 200
    proj = response.json()["projects"][0]
    assert proj["description"] == "Designed and deployed an automated testing pipeline."


def test_performance_claims_separated_from_contributions():
    """Bullets with performance claims go to reported_results, not features_or_contributions."""
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python\n\n"
        "Projects\n"
        "Optimizer\n"
        "\u2022 Redesigned the caching layer using Redis\n"
        "\u2022 Achieved 40% reduction in latency\n"
        "\u2022 Improved throughput by 2x with connection pooling\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "perf_claims.txt")})
    assert response.status_code == 200
    proj = response.json()["projects"][0]
    assert "Redesigned the caching layer using Redis" in proj["features_or_contributions"]
    assert any("40% reduction in latency" in r for r in proj["reported_results"])
    assert any("throughput" in r for r in proj["reported_results"])
    # Performance claims must not also appear in features.
    for r in proj["reported_results"]:
        assert r not in proj["features_or_contributions"]


def test_transformer_models_in_talqs_skills():
    """Transformer models must appear in models_or_algorithms when explicitly mentioned."""
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python\n\n"
        "Projects\n"
        "TALQS: Built a question answering system using T5, BERT, Transformer models, NLP.\n"
        "\u2022 Implemented passage ranking and answer generation\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "transformer_skills.txt")})
    assert response.status_code == 200
    proj = response.json()["projects"][0]
    assert "Transformer models" in proj["models_or_algorithms"]
    assert "T5" in proj["models_or_algorithms"]
    assert "BERT" in proj["models_or_algorithms"]


def test_pdf_two_column_undelimited_domain_labels_and_wrapped_titles():
    """PDF extraction often drops '|' delimiters and places right-column domain badges inline."""
    text = (
        "Education\n"
        f"B.Tech in Computer Science ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python, JS, HTML, CSS, MySQL, Docker\n\n"
        "Projects\n"
        "Image Super-Resolution using SRCNN Deep Learning / Computer Vision\n"
        "\u2022 Implemented SRCNN architecture in PyTorch to enhance low-resolution images across 1,000+ image samples with approximately 30% improvement in image clarity\n"
        "\u2022 Processed datasets using NumPy and Pandas\n\n"
        "TALQS \u2013 Transformer-based Architecture for Legal Question Answering Generative AI / NLP\n"
        "and Summarization\n"
        "\u2022 Built a legal NLP pipeline using T5, BERT, and Transformer models for Information retrieval over 500+ legal documents/text samples\n\n"
        "Online Book Library Management System Full Stack Web Development\n"
        "\u2022 Built 10+ responsive pages with React, HTML, CSS, and JS\n"
        "\u2022 Developed 5+ REST APIs using Node.js and Express JS\n"
    )
    pdf_bytes = make_pdf_bytes(text)
    response = client.post("/interview/upload-resume", files={"file": make_file(pdf_bytes, "actual_layout.pdf", "application/pdf")})
    assert response.status_code == 200
    projects = response.json()["projects"]

    assert [p["project_name"] for p in projects] == [
        "Image Super-Resolution using SRCNN",
        "TALQS ? Transformer-based Architecture for Legal Question Answering and Summarization",
        "Online Book Library Management System",
    ]

    p1, p2, p3 = projects
    assert p1["models_or_algorithms"] == ["SRCNN"]
    assert p1["technologies"] == ["PyTorch", "NumPy", "Pandas"]
    assert p1["features_or_contributions"] == [
        "Implemented SRCNN architecture in PyTorch to enhance low-resolution images across 1,000+ image samples",
        "Processed datasets using NumPy and Pandas",
    ]
    assert p1["reported_results"] == [
        "With approximately 30% improvement in image clarity",
    ]
    assert p1["quantitative_details"] == ["1,000+ image samples"]
    assert all("30%" not in f for f in p1["features_or_contributions"])

    assert p2["models_or_algorithms"] == ["T5", "BERT", "Transformer models"]
    assert "Natural Language Processing (NLP)" in p2["technologies"]
    assert "Information retrieval" in p2["technologies"]
    assert p2["quantitative_details"] == ["500+ legal documents/text samples"]

    assert set(p3["technologies"]) >= {"React", "HTML", "CSS", "JavaScript", "Node.js", "Express.js"}
    assert p3["quantitative_details"] == ["10+ responsive pages", "5+ REST APIs"]


def test_preposition_domain_title_not_stripped_and_domain_line_between_wrapped_title():
    """Titles like 'Sentiment Analysis using Deep Learning' stay intact; standalone domain lines do not break wrapped titles."""
    text = (
        "Education\n"
        f"B.Tech CS ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python\n\n"
        "Projects\n"
        "Sentiment Analysis using Deep Learning\n"
        "\u2022 Trained classifier on reviews, resulting in 25% improvement in accuracy\n\n"
        "TALQS \u2013 Transformer-based Architecture for Legal Question Answering\n"
        "Generative AI / NLP\n"
        "and Summarization\n"
        "\u2022 Built a legal pipeline using T5 and Transformer models\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "edge_titles.txt")})
    assert response.status_code == 200
    projects = response.json()["projects"]

    assert projects[0]["project_name"] == "Sentiment Analysis using Deep Learning"
    assert projects[0]["features_or_contributions"] == ["Trained classifier on reviews"]
    assert projects[0]["reported_results"] == ["Resulting in 25% improvement in accuracy"]

    assert projects[1]["project_name"] == "TALQS \u2013 Transformer-based Architecture for Legal Question Answering and Summarization"
    assert "Natural Language Processing (NLP)" not in projects[1]["technologies"]
    assert projects[1]["models_or_algorithms"] == ["T5", "Transformer models"]


def test_ocr_spaced_section_headings_parsed_and_validated():
    """OCR-spaced headings like 'E D U C A T I O N' and 'S K I L L S' should parse into sections without altering content."""
    text = (
        "Jane Smith\n"
        "C O N T A C T\n"
        "jane@example.com | +91 9876543210\n\n"
        "E D U C A T I O N\n"
        f"B.Tech in Computer Science, XYZ Institute ({CURRENT_YEAR + 1})\n\n"
        "S K I L L S\n"
        "Python, FastAPI, PostgreSQL\n\n"
        "P R O J E C T S\n"
        "Smart Task Tracker\n"
        "\u2022 Built a REST API backend using FastAPI and PostgreSQL\n"
    )
    sections = parse_resume_sections(text)
    assert sections["header"] == ["Jane Smith"]
    assert sections["contact"] == ["jane@example.com | +91 9876543210"]
    assert sections["education"] == [f"B.Tech in Computer Science, XYZ Institute ({CURRENT_YEAR + 1})"]
    assert sections["skills"] == ["Python, FastAPI, PostgreSQL"]
    assert sections["projects"] == [
        "Smart Task Tracker",
        "\u2022 Built a REST API backend using FastAPI and PostgreSQL",
    ]

    validated = validate_resume_content(text, sections)
    assert set(validated.keys()) >= {"education", "skills", "projects", "contact"}

    pdf_bytes = make_pdf_bytes(text)
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(pdf_bytes, "ocr_headings.pdf", "application/pdf")},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["validation_status"] == "valid"
    assert data["direct_skills"] == ["Python", "FastAPI", "PostgreSQL"]
    assert data["projects"][0]["project_name"] == "Smart Task Tracker"
    assert data["projects"][0]["technologies"] == ["REST", "FastAPI", "PostgreSQL"]


def test_ocr_spaced_multiword_and_inline_headings_preserve_content_spaces():
    """Multi-word OCR headings and inline 'S K I L L S : ...' headings normalize only the heading part."""
    text = (
        "E D U C A T I O N : B.E. in Information Technology (2023)\n"
        "T E C H N I C A L S K I L L S\n"
        "Java, Spring Boot, MySQL\n"
        "W O R K E X P E R I E N C E\n"
        "Software Engineer at Acme Corp (2023 - Present)\n"
    )
    sections = parse_resume_sections(text)
    assert sections["education"] == ["B.E. in Information Technology (2023)"]
    assert sections["skills"] == ["Java, Spring Boot, MySQL"]
    assert sections["experience"] == ["Software Engineer at Acme Corp (2023 - Present)"]
    validate_resume_content(text, sections)


def test_pdf_question_mark_dash_and_bullet_distinguished():
    """Genuine inline ' ? ' survives normalization while line-start '? ' remains a bullet prefix."""
    raw = (
        "Education\n"
        f"B.Tech CS (2024 ? {CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python\n\n"
        "Projects\n"
        "TALQS ? Transformer-based Legal QA\n"
        "? Built retrieval pipeline using T5\n"
    )
    normalized = normalize_text(raw)
    assert "TALQS ? Transformer-based Legal QA" in normalized
    assert "? Built retrieval pipeline using T5" in normalized

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(raw.encode("utf-8"), "qmark_dash_bullet.txt")},
    )
    assert response.status_code == 200
    proj = response.json()["projects"][0]
    assert proj["project_name"] == "TALQS ? Transformer-based Legal QA"
    assert proj["features_or_contributions"] == ["Built retrieval pipeline using T5"]


def test_education_terms_excluded_from_direct_skills_and_two_digit_year_range_parsed():
    """Education terms must not leak into direct_skills; Educational Qualification & 2022-26 ranges parse cleanly."""
    text = (
        "Educational Qualification\n"
        f"B.Tech in Computer Science (2022-{str(CURRENT_YEAR + 1)[-2:]})\n"
        "CSE Higher Secondary, MPC\n\n"
        "Skills\n"
        "Python, SQL, CSE Higher Secondary, MPC, CGPA 8.5\n\n"
        "Projects\n"
        "Inventory Tracker\n"
        "\u2022 Built inventory APIs using Python and SQL\n"
    ).encode("utf-8")
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "edu_skills_boundary.txt")},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["graduation_year"] == CURRENT_YEAR + 1
    assert data["candidate_category"] == "Fresher"
    assert data["direct_skills"] == ["Python", "SQL"]
    assert "CSE Higher Secondary" not in data["direct_skills"]
    assert "MPC" not in data["direct_skills"]


def test_consecutive_paragraph_projects_without_bullets_split_cleanly():
    """Consecutive projects with prose descriptions (no bullets) must keep separate names and descriptions."""
    text = (
        "Education\n"
        f"B.Tech in Computer Science ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python, React, Node.js\n\n"
        "Projects\n"
        "Image Super resolution using srcnn\n"
        "This Project utilizes the Super-resolution convolution neural\n"
        "network to upscale low-resolution images while preserving details.\n"
        "Implemented training pipeline using PyTorch and NumPy.\n"
        "Pedro\u2019s pizzeria\n"
        "I have developed Pizzeria, a modern and user-friendly pizza\n"
        "delivery application with React and Node.js.\n"
    ).encode("utf-8")
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "paragraph_projects.txt")},
    )
    assert response.status_code == 200
    projects = response.json()["projects"]
    assert len(projects) == 2

    p1, p2 = projects
    assert p1["project_name"] == "Image Super resolution using srcnn"
    assert p1["description"].startswith("This Project utilizes")
    assert "Pedro" not in p1["description"]
    assert p1["models_or_algorithms"] == ["SRCNN"]
    assert p1["technologies"] == ["PyTorch", "NumPy"]
    assert p1["features_or_contributions"] == ["Implemented training pipeline using PyTorch and NumPy"]

    assert p2["project_name"] == "Pedro\u2019s pizzeria"
    assert p2["description"].startswith("I have developed Pizzeria")
    assert set(p2["technologies"]) >= {"React", "Node.js"}


def test_vertical_skills_not_merged_by_education_line_and_two_col_projects_split():
    """Vertical skills must not collapse when another line has commas; leading links must not create empty projects."""
    text = (
        "Education\n"
        "CSE Higher Secondary\n"
        "MPC\n\n"
        "Skills\n"
        "HTML\n"
        "CSS\n"
        "JavaScript\n"
        "React\n"
        "Java\n"
        "CSE Higher Secondary, MPC\n\n"
        "Projects\n"
        "https://github.com/example/portfolio\n"
        "Image Super resolution using srcnn\n"
        "Pedro\u2019s pizzeria\n"
        "This Project utilizes the Super-resolution convolution neural network to upscale low-resolution images while preserving details.\n"
        "I have developed Pizzeria, a modern and user-friendly pizza delivery application using React and JavaScript.\n"
    ).encode("utf-8")
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "two_col_vertical_skills.txt")},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["graduation_year"] is None
    assert data["direct_skills"] == ["HTML", "CSS", "JavaScript", "React", "Java"]

    projects = data["projects"]
    assert len(projects) == 2
    assert projects[0]["project_name"] == "Image Super resolution using srcnn"
    assert projects[0]["description"].startswith("This Project utilizes")
    assert projects[0]["models_or_algorithms"] == ["SRCNN"]
    assert projects[1]["project_name"] == "Pedro\u2019s pizzeria"
    assert projects[1]["description"].startswith("I have developed Pizzeria")
    assert projects[1]["technologies"] == ["React", "JavaScript"]


# --- Mocked Groq semantic extraction & fallback tests ---

def test_groq_extraction_success_and_pydantic_normalization(monkeypatch):
    """When GROQ_API_KEY is set and Groq returns valid JSON, response uses Groq output and extraction_source='groq'."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    captured_auth = {}

    groq_payload = {
        "candidate_category": "Fresher",
        "graduation_year": 2027,
        "experience_evidence": [],
        "direct_skills": ["  python  ", "JavaScript", "React", "Python", "sql", "SQL"],
        "projects": [
            {
                "project_name": "TALQS",
                "description": "Legal question answering and summarization system.",
                "technologies": ["PyTorch", "React", "Natural Language Processing (NLP)"],
                "models_or_algorithms": ["T5", "BERT", "Transformer models"],
                "features_or_contributions": ["Built retrieval pipeline"],
                "reported_results": ["Improved F1 by 12%"],
                "quantitative_details": ["500+ legal documents"],
            }
        ],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        captured_auth["header"] = (headers or {}).get("Authorization")
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    txt = (
        "John Doe\n"
        "Portfolio: https://example.com/johndoe\n\n"
        "Education\n"
        f"B.Tech in Computer Science, ABC University ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python, JavaScript, React, SQL\n\n"
        "Projects\n"
        "TALQS\n"
        "Legal question answering and summarization system.\n"
        "Technologies: PyTorch, React, Natural Language Processing (NLP)\n"
        "Models: T5, BERT, Transformer models\n"
        "Built retrieval pipeline\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "groq_ok.txt", "text/plain")})
    assert response.status_code == 200
    data = response.json()
    assert captured_auth["header"] == "Bearer test-secret-groq-key"
    assert "test-secret-groq-key" not in response.text
    assert data["extraction_source"] == "groq"
    assert data["validation_status"] == "valid"
    assert data["candidate_category"] == "Fresher"
    assert data["graduation_year"] == 2027
    assert data["direct_skills"] == ["Python", "JavaScript", "React", "SQL"]
    assert data["project_skills"] == [
        "PyTorch",
        "React",
        "Natural Language Processing (NLP)",
        "T5",
        "BERT",
        "Transformer models",
    ]
    assert data["all_skills"] == [
        "Python",
        "JavaScript",
        "React",
        "SQL",
        "PyTorch",
        "Natural Language Processing (NLP)",
        "T5",
        "BERT",
        "Transformer models",
    ]
    assert "overall_skills" not in data
    assert data["projects"][0]["project_name"] == "TALQS"


def test_groq_primary_extraction_uses_one_open_client(monkeypatch):
    """Primary extraction uses its request-scoped AsyncClient before it is closed."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    groq_payload = {
        "candidate_category": "Fresher",
        "direct_skills": ["OpenTelemetry Collector"],
        "projects": [],
    }
    request_states = []

    async def fake_post(self, url, headers=None, **kwargs):
        request_states.append((id(self), self.is_closed))
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    text = (
        "SUMMARY\n"
        "Synthetic platform engineer experienced with observability systems.\n\n"
        "SKILLS\n"
        "OpenTelemetry Collector\n\n"
        "EXPERIENCE\n"
        "Platform Engineer | 2022 - Present\n"
        "Instrumented synthetic services with OpenTelemetry Collector.\n\n"
        "EDUCATION\n"
        "B.S. Computer Science, Fictional Institute, 2021\n"
    ).encode("utf-8")
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "client_lifecycle.txt", "text/plain")},
    )
    data = response.json()

    assert response.status_code == 200
    assert data["success"] is True
    assert data["extraction_source"] == "groq"
    assert data["direct_skills"] == ["OpenTelemetry Collector"]
    assert len(request_states) == 1
    assert all(not is_closed for _, is_closed in request_states)


@pytest.mark.parametrize(
    ("mode", "expected_request_success", "expected_http_status", "expected_parsed", "expected_category"),
    [
        ("timeout", "false", "unavailable", "false", "timeout"),
        ("rate_limit", "false", "429", "false", "http_status"),
        ("invalid_json", "true", "200", "false", "invalid_json"),
        ("bad_schema", "true", "200", "false", "schema_validation"),
    ],
)
def test_groq_fallback_on_errors_and_invalid_responses(
    monkeypatch,
    caplog,
    mode,
    expected_request_success,
    expected_http_status,
    expected_parsed,
    expected_category,
):
    """Timeouts, HTTP errors/rate limits, malformed JSON, and schema errors fall back cleanly and log safely."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    async def fake_post(self, url, headers=None, **kwargs):
        req = httpx.Request("POST", url)
        if mode == "timeout":
            raise httpx.ReadTimeout("Request timed out", request=req)
        if mode == "rate_limit":
            return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}}, request=req)
        if mode == "invalid_json":
            return httpx.Response(
                200,
                json={"choices": [{"finish_reason": "length", "message": {"content": "not-json{"}}]},
                request=req,
            )
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": '{"candidate_category": "InvalidCategory"}'}}]},
            request=req,
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    txt = sample_resume_text(grad_year=CURRENT_YEAR + 1).encode("utf-8")
    with caplog.at_level("WARNING", logger="services.groq_resume_extractor"):
        response = client.post("/interview/upload-resume", files={"file": make_file(txt, "fallback.txt", "text/plain")})
    assert response.status_code == 200
    data = response.json()
    assert data["extraction_source"] == "fallback"
    assert data["validation_status"] == "valid"
    assert data["direct_skills"] == ["Java", "Python", "SQL"]
    assert data["project_skills"] == ["React", "FastAPI", "MongoDB"]
    fallback_event = next(
        record.getMessage()
        for record in caplog.records
        if "groq_diagnostic" in record.getMessage() and "outcome=fallback" in record.getMessage()
    )
    assert f"request_success={expected_request_success}" in fallback_event
    assert f"http_status={expected_http_status}" in fallback_event
    assert f"response_parsed={expected_parsed}" in fallback_event
    assert f"failure_category={expected_category}" in fallback_event
    assert "test-secret-groq-key" not in caplog.text
    assert "John Doe" not in caplog.text


def test_groq_not_called_when_local_validation_fails(monkeypatch):
    """Invalid/emoji resumes must fail locally without calling Groq."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    async def fail_if_called(self, url, headers=None, json=None):
        raise AssertionError("Groq API should not be called when local validation rejects the resume")

    monkeypatch.setattr(httpx.AsyncClient, "post", fail_if_called)

    bad_txt = "John Doe\nEducation\nB.Tech CS\nSkills\nPython 🚀\n".encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(bad_txt, "emoji.txt", "text/plain")})
    assert response.status_code == 400


def test_groq_generic_skill_deduplication_preserves_distinct_skills_and_versions(monkeypatch):
    """Generic deduplication collapses whitespace/casing duplicates without merging distinct skills/versions."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    groq_payload = {
        "candidate_category": "Fresher",
        "graduation_year": None,
        "experience_evidence": [],
        "direct_skills": ["  java ", "Java", "JavaScript", "HTML", "HTML5", "  css  ", "CSS", "CSS3"],
        "projects": [
            {
                "project_name": "Web Portal",
                "description": "Built a responsive portal.",
                "technologies": ["JavaScript", "HTML5", "CustomInternalSDK"],
                "models_or_algorithms": [],
                "features_or_contributions": ["Built responsive UI"],
                "reported_results": [],
                "quantitative_details": [],
            }
        ],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    txt = (
        "John Doe\n"
        "Portfolio: https://example.com/johndoe\n\n"
        "Education\n"
        f"B.Tech in Computer Science, ABC University ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Java, JavaScript, HTML, HTML5, CSS, CSS3\n\n"
        "Projects\n"
        "Web Portal\n"
        "Built a responsive portal.\n"
        "Technologies: JavaScript, HTML5, CustomInternalSDK\n"
    ).encode("utf-8")
    groq_res = client.post("/interview/upload-resume", files={"file": make_file(txt, "dedup.txt", "text/plain")})
    assert groq_res.status_code == 200
    groq_data = groq_res.json()

    assert groq_data["extraction_source"] == "groq"
    assert groq_data["direct_skills"] == ["Java", "JavaScript", "HTML", "HTML5", "CSS", "CSS3"]
    assert groq_data["project_skills"] == ["JavaScript", "HTML5", "CustomInternalSDK"]
    assert groq_data["all_skills"] == ["Java", "JavaScript", "HTML", "HTML5", "CSS", "CSS3", "CustomInternalSDK"]

    # Compare response keys against fallback mode.
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    fallback_res = client.post("/interview/upload-resume", files={"file": make_file(txt, "dedup.txt", "text/plain")})
    assert fallback_res.status_code == 200
    fallback_data = fallback_res.json()
    assert fallback_data["extraction_source"] == "fallback"
    assert set(groq_data.keys()) == set(fallback_data.keys())


def test_groq_filters_summary_claims_from_experience_and_unconfirmed_graduation(monkeypatch):
    """Groq output with summary statements in experience_evidence or unconfirmed graduation is sanitized."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    groq_payload = {
        "candidate_category": "Experienced",
        "graduation_year": None,
        "experience_evidence": [
            "Hands-on experience in Python, Artificial Intelligence, and machine learning",
            "Developed AI and NLP applications",
            "Developed full-stack applications",
        ],
        "direct_skills": ["Python", "SQL"],
        "projects": [],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    txt = sample_resume_text(grad_year=None).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "groq_filter.txt", "text/plain")})
    assert response.status_code == 200
    data = response.json()
    assert data["extraction_source"] == "groq"
    assert data["experience_evidence"] == []
    assert data["candidate_category"] == "Fresher"


def test_groq_reconciles_experienced_to_graduated_when_completion_confirmed_without_year(monkeypatch):
    """When Groq returns Experienced but experience is stripped, candidate is Graduated if degree is confirmed."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    groq_payload = {
        "candidate_category": "Experienced",
        "graduation_year": None,
        "experience_evidence": [
            "Worked with Python and React",
            "Software Engineer",
        ],
        "direct_skills": ["Python", "SQL"],
        "projects": [],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    text = (
        "Education\n"
        "B.E. in Computer Science Engineering, Graduated\n\n"
        "Skills\n"
        "Python, SQL\n\n"
        "Projects\n"
        "Web App\n"
        "• Built a web app with React\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(text, "groq_reconcile.txt")})
    assert response.status_code == 200
    data = response.json()
    assert data["extraction_source"] == "groq"
    assert data["experience_evidence"] == []
    assert data["candidate_category"] == "Graduated but not Experienced"


def test_shared_employer_one_employer_multiple_roles():
    """1. One employer followed by multiple roles (structural inheritance)."""
    lines = [
        "Acme Systems Corporation",
        "RF Systems Engineer",
        "May 2014 to Current",
        "Designed and analyzed RF system architectures.",
        "System Data Analyst",
        "August 2011 to December 2013",
        "Performed data analytics on system metrics.",
        "Electrical/Validation Engineer",
        "May 2011 to August 2011",
        "Validated electrical hardware circuits.",
    ]
    blocks = _split_employment_blocks(lines)
    assert len(blocks) == 3

    for i, b in enumerate(blocks):
        assert b.parent_employer == "Acme Systems Corporation"
        assert b.parent_employer_evidence == "Acme Systems Corporation"
        title, emp = _extract_entities_from_block_headers(b)
        assert emp == "Acme Systems Corporation"
        local_rec = _build_local_candidate_record(b)
        canon = _verify_candidate_block_record(local_rec, b)
        assert canon is not None
        assert local_rec["employer"] == "Acme Systems Corporation"
        assert local_rec["employer_evidence"] == "Acme Systems Corporation"
        assert local_rec["is_verified"] is True

    assert "RF Systems Engineer" in blocks[0].headers
    assert blocks[1].headers == ["System Data Analyst"]
    assert blocks[2].headers == ["Electrical/Validation Engineer"]


def test_shared_employer_and_role_same_line():
    """2. Employer and role on same line."""
    lines = [
        "Acme Systems, RF Systems Engineer",
        "May 2014 to Current",
        "Led RF design and testing.",
        "System Data Analyst",
        "August 2011 to December 2013",
        "Analyzed system data feeds.",
        "Electrical Engineer",
        "May 2011 to August 2011",
        "Tested electrical circuits.",
    ]
    blocks = _split_employment_blocks(lines)
    assert len(blocks) == 3

    for i, b in enumerate(blocks):
        title, emp = _extract_entities_from_block_headers(b)
        assert "Acme Systems" in emp
        local_rec = _build_local_candidate_record(b)
        canon = _verify_candidate_block_record(local_rec, b)
        assert canon is not None
        assert "Acme Systems" in local_rec["employer"]


def test_shared_employer_and_role_separate_lines():
    """3. Employer and role on separate lines."""
    lines = [
        "Global Tech Solutions",
        "Senior Infrastructure Engineer",
        "2020 to Present",
        "Maintained cloud infrastructure.",
        "Junior Systems Administrator",
        "2018 to 2020",
        "Administered Linux servers.",
    ]
    blocks = _split_employment_blocks(lines)
    assert len(blocks) == 2

    for i, b in enumerate(blocks):
        title, emp = _extract_entities_from_block_headers(b)
        assert "Global Tech Solutions" in emp
        local_rec = _build_local_candidate_record(b)
        canon = _verify_candidate_block_record(local_rec, b)
        assert canon is not None
        assert "Global Tech Solutions" in local_rec["employer"]


def test_shared_employer_multiple_employers_separate_groups():
    """4. Multiple employers with separate role groups."""
    lines = [
        "Acme Systems",
        "Senior Engineer",
        "2020 to Present",
        "Led engineering team.",
        "Associate Engineer",
        "2018 to 2020",
        "Developed core features.",
        "Beta Technologies Inc",
        "Systems Analyst",
        "2016 to 2018",
        "Analyzed business data.",
        "Junior Developer",
        "2014 to 2016",
        "Built internal web tools.",
    ]
    blocks = _split_employment_blocks(lines)
    assert len(blocks) == 4

    # Blocks 0 and 1 belong to Acme Systems
    assert "Acme Systems" in _extract_entities_from_block_headers(blocks[0])[1]
    assert "Acme Systems" in _extract_entities_from_block_headers(blocks[1])[1]

    # Blocks 2 and 3 belong to Beta Technologies Inc
    assert "Beta Technologies" in _extract_entities_from_block_headers(blocks[2])[1]
    assert "Beta Technologies" in _extract_entities_from_block_headers(blocks[3])[1]


def test_shared_employer_conflicting_child_employer():
    """5. Child role with an explicitly conflicting different employer."""
    lines = [
        "Acme Systems",
        "Senior Engineer",
        "2020 to Present",
        "Led architecture.",
        "Contractor at Delta Labs",
        "2018 to 2020",
        "Built microservices for client.",
    ]
    blocks = _split_employment_blocks(lines)
    assert len(blocks) == 2

    # Block 0 has Acme Systems
    assert "Acme Systems" in _extract_entities_from_block_headers(blocks[0])[1]

    # Block 1 has Delta Labs, does NOT inherit Acme Systems
    b1_title, b1_emp = _extract_entities_from_block_headers(blocks[1])
    assert "Delta Labs" in b1_emp or "Delta Labs" in blocks[1].headers[0]
    assert "Acme Systems" not in b1_emp


def test_shared_employer_overlapping_dates():
    """6. Overlapping employment dates under shared employer."""
    lines = [
        "Acme Systems",
        "RF Systems Engineer",
        "May 2011 to Current",
        "Designed antenna arrays.",
        "Electrical Engineer",
        "May 2011 to August 2011",
        "Tested board layout and voltage.",
    ]
    blocks = _split_employment_blocks(lines)
    assert len(blocks) == 2

    # Groq returns record for role 2 with date overlapping role 1
    rec = ExtractedEmploymentRecord(
        job_title="Electrical Engineer",
        employer="Acme Systems",
        start_date="2011-05",
        end_date="2011-08",
        date_evidence="May 2011 to August 2011",
        title_evidence="Electrical Engineer",
        employer_evidence="Acme Systems",
    )
    assert _match_groq_record_to_block(rec, blocks[1], blocks) is True
    assert _match_groq_record_to_block(rec, blocks[0], blocks) is False


def test_shared_employer_missing_responsibilities():
    """7. Missing responsibilities on child blocks with verified title and inherited employer."""
    lines = [
        "Acme Systems",
        "RF Systems Engineer",
        "May 2014 to Current",
        "Led RF hardware design.",
        "System Data Analyst",
        "August 2011 to December 2013",
        # Notice: zero bullet points/responsibilities for this role
        "Electrical Engineer",
        "May 2011 to August 2011",
        "Tested prototype boards.",
    ]
    blocks = _split_employment_blocks(lines)
    assert len(blocks) == 3
    assert len(blocks[1].responsibilities) == 0

    local_rec = _build_local_candidate_record(blocks[1])
    canon = _verify_candidate_block_record(local_rec, blocks[1])
    assert canon is not None
    assert "System Data Analyst" in canon
    assert "Acme Systems" in canon


def test_shared_employer_year_only_groq_dates():
    """8. Shared employer with year-only Groq dates."""
    lines = [
        "Acme Systems",
        "RF Systems Engineer",
        "May 2014 to Current",
        "Led RF development.",
        "System Data Analyst",
        "August 2011 to December 2013",
        "Analyzed telemetry data.",
    ]
    blocks = _split_employment_blocks(lines)
    assert len(blocks) == 2

    groq_rec = ExtractedEmploymentRecord(
        job_title="System Data Analyst",
        employer="Acme Systems",
        start_date="2011",
        end_date="2013",
        date_evidence="2011 to 2013",
        title_evidence="System Data Analyst",
        employer_evidence="Acme Systems",
        responsibility_evidence=["Analyzed telemetry data."],
    )
    parsed = GroqResumeExtraction(
        candidate_category="Experienced",
        graduation_year=None,
        direct_skills=["RF", "Telemetry"],
        employment_records=[groq_rec],
        projects=[],
    )

    analysis = _build_analysis_from_groq(
        parsed,
        text="\n".join(lines),
        candidate_blocks=blocks,
        sections={"experience": lines},
    )

    assert analysis["candidate_category"] == "Experienced"
    grounded = analysis["employment_records"]
    assert len(grounded) == 2
    emp_names = [r["employer"] for r in grounded]
    assert all("Acme Systems" in e for e in emp_names)


def test_subsection_heading_inside_experience_does_not_switch_section():
    """1. Subsection labels (e.g. 'Technologies:', 'Key Projects:') inside experience do not switch current_section."""
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "RF Systems Engineer\n"
        "Telecom Global Corp - Richardson, TX\n"
        "May 2014 to Current\n"
        "• Responsible for RF network optimization.\n"
        "• Technologies: LTE, UMTS, CDMA, Spectrum Analyzers\n"
        "• Key Projects: Managed 5G small cell rollout\n"
        "• Summary: Spearheaded link budget analysis\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert "skills" not in sections
    assert "projects" not in sections
    # Experience retains all lines including the inline subsection contents
    assert len(sections["experience"]) >= 7


def test_multiple_roles_continue_after_subsection_headings():
    """2. Roles following subsection headings stay in experience and form candidate blocks."""
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "RF Systems Engineer\n"
        "Telecom Global Corp - Richardson, TX\n"
        "May 2014 to Current\n"
        "• Responsible for RF network design.\n"
        "• Technologies: LTE, CDMA, MATLAB\n"
        "System Data Analyst\n"
        "Telecom Global Corp - Richardson, TX\n"
        "August 2011 to December 2013\n"
        "• Extracted and analyzed telemetry.\n"
        "Electrical/Validation Engineer\n"
        "Telecom Global Corp - Richardson, TX\n"
        "May 2011 to August 2011\n"
        "• Hardware validation and test.\n"
    )
    sections = parse_resume_sections(text)
    assert "skills" not in sections
    assert "projects" not in sections
    blocks = _split_employment_blocks(sections["experience"])
    assert len(blocks) == 3
    dates = [b.date_str for b in blocks]
    assert "May 2014 to Current" in dates
    assert "August 2011 to December 2013" in dates
    assert "May 2011 to August 2011" in dates


def test_genuine_education_heading_properly_terminates_experience():
    """3. Genuine top-level Education heading transitions current_section out of experience."""
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "RF Systems Engineer\n"
        "Telecom Global Corp - Richardson, TX\n"
        "May 2014 to Current\n"
        "• Technologies: LTE, 5G\n"
        "EDUCATION\n"
        "Bachelor of Science in Electrical Engineering\n"
        "University of Texas at Dallas - 2011\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert "education" in sections
    assert len(sections["education"]) == 2
    assert "Bachelor of Science in Electrical Engineering" in sections["education"][0]


def test_genuine_skills_and_projects_sections_not_mistaken_for_employment():
    """4. Genuine standalone Skills and Projects sections transition properly and are not candidate employment blocks."""
    text = (
        "EXPERIENCE\n"
        "Software Engineer\n"
        "Acme Corp\n"
        "January 2020 to Present\n"
        "• Developed backend APIs.\n"
        "PROJECTS\n"
        "Cloud Storage Platform\n"
        "• Built distributed storage using Go and Docker.\n"
        "SKILLS\n"
        "Python, Go, Docker, PostgreSQL\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert "projects" in sections
    assert "skills" in sections
    exp_blocks = _split_employment_blocks(sections["experience"])
    proj_blocks = _split_employment_blocks(sections["projects"])
    skills_blocks = _split_employment_blocks(sections["skills"])
    assert len(exp_blocks) == 1
    assert len(proj_blocks) == 0
    assert len(skills_blocks) == 0


def test_multiple_employers_and_shared_employer_roles_with_subsections():
    """5. Multiple employers and shared-employer roles with internal subsections parse accurately."""
    text = (
        "EXPERIENCE\n"
        "Acme Networks\n"
        "Network Architect\n"
        "June 2018 to Present\n"
        "• Tools: Wireshark, Cisco IOS\n"
        "Systems Administrator\n"
        "January 2015 to May 2018\n"
        "• Managed router fleets.\n"
        "Beta Labs\n"
        "QA Engineer\n"
        "June 2013 to December 2014\n"
        "• Automation scripts.\n"
    )
    sections = parse_resume_sections(text)
    blocks = _split_employment_blocks(sections["experience"])
    assert len(blocks) == 3
    # Check parent employer inheritance and distinction
    assert blocks[0].parent_employer == "Acme Networks"
    assert blocks[1].parent_employer == "Acme Networks"
    assert blocks[2].parent_employer == "Beta Labs"


def test_no_duplicate_employment_records_after_pipeline():
    """6. Verified employment records contain no duplicate block IDs or canonical entries."""
    lines = [
        "RF Systems Engineer",
        "Telecom Global Corp - Richardson, TX",
        "May 2014 to Current",
        "• Responsible for RF design.",
        "System Data Analyst",
        "Telecom Global Corp - Richardson, TX",
        "August 2011 to December 2013",
        "• Extracted telemetry.",
    ]
    blocks = _split_employment_blocks(lines)
    assert len(blocks) == 2
    parsed = GroqResumeExtraction(
        candidate_category="Experienced",
        graduation_year=None,
        direct_skills=["RF"],
        employment_records=[],
        projects=[],
    )
    analysis = _build_analysis_from_groq(
        parsed,
        text="\n".join(lines),
        candidate_blocks=blocks,
        sections={"experience": lines},
    )
    records = analysis["employment_records"]
    assert len(records) == 2
    block_ids = [r["block_id"] for r in records]
    assert len(block_ids) == len(set(block_ids))


def test_unfamiliar_job_titles_without_known_keywords():
    """1. Unfamiliar non-dictionary job titles with valid employer and date anchors are verified."""
    from services.resume_extractor import extract_employment_candidate_blocks, _build_local_candidate_record, _verify_candidate_block_record
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "Acoustic Consultant\n"
        "Soundwave Engineering LLC\n"
        "March 2019 to Present\n"
        "• Analyzed architectural noise isolation and reverberation.\n"
        "• Configured measurement microphones and frequency analyzers.\n"
        "Drilling Fluids Specialist\n"
        "Apex Petroleum Services\n"
        "June 2015 to February 2019\n"
        "• Monitored borehole fluid rheology and chemical composition.\n"
        "• Supervised field mud testing and filtration control.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections)
    assert len(blocks) == 2
    verified = []
    for b in blocks:
        rec = _build_local_candidate_record(b)
        canon = _verify_candidate_block_record(rec, b, sections=sections)
        if canon:
            verified.append(canon)
    assert len(verified) == 2
    assert any("Acoustic Consultant" in v for v in verified)
    assert any("Drilling Fluids Specialist" in v for v in verified)


def test_genuine_employment_containing_project_words():
    """2. Genuine employment roles containing words like GitHub, repo, Kaggle, dataset in bullets are accepted."""
    from services.resume_extractor import extract_employment_candidate_blocks, _build_local_candidate_record, _verify_candidate_block_record
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "Senior Data Scientist\n"
        "Alpha Tech Labs\n"
        "January 2021 to Current\n"
        "• Maintained team GitHub repository and public Kaggle benchmark datasets.\n"
        "• Developed interactive customer demo applications.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections)
    assert len(blocks) == 1
    rec = _build_local_candidate_record(blocks[0])
    canon = _verify_candidate_block_record(rec, blocks[0], sections=sections)
    assert canon is not None
    assert "Senior Data Scientist" in canon
    assert "Alpha Tech Labs" in canon


def test_concurrent_overlapping_jobs_different_employers():
    """3. Two legitimate overlapping jobs at different employers are both preserved."""
    from services.resume_extractor import extract_employment_candidate_blocks, _build_local_candidate_record, _verify_candidate_block_record
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "Senior Consultant\n"
        "Alpha Solutions LLC\n"
        "January 2020 to December 2022\n"
        "• Managed client cloud migration initiatives.\n"
        "Advisory Specialist\n"
        "Beta Innovations Inc\n"
        "January 2020 to December 2022\n"
        "• Strategic advisor on enterprise AI governance.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections)
    assert len(blocks) == 2
    verified = []
    for b in blocks:
        rec = _build_local_candidate_record(b)
        canon = _verify_candidate_block_record(rec, b, sections=sections)
        if canon:
            verified.append(canon)
    assert len(verified) == 2
    assert any("Alpha Solutions LLC" in v for v in verified)
    assert any("Beta Innovations Inc" in v for v in verified)


def test_duplicate_prevention_across_sections():
    """4. Duplicate blocks found across sections are deduplicated without discarding distinct roles."""
    from services.resume_extractor import extract_employment_candidate_blocks
    sections = {
        "experience": [
            "Software Engineer",
            "Acme Corp",
            "January 2021 to Present",
            "• Built microservices in Python.",
        ],
        "projects": [
            # Exact duplicate of role 1 appearing in projects
            "Software Engineer",
            "Acme Corp",
            "January 2021 to Present",
            "• Built microservices in Python.",
            # Distinct second role misrouted into projects
            "Systems Analyst",
            "Acme Corp",
            "June 2018 to December 2020",
            "• Monitored backend servers.",
        ]
    }
    blocks = extract_employment_candidate_blocks(sections)
    # Must contain exactly 2 blocks (duplicate Software Engineer dropped, Systems Analyst retained)
    assert len(blocks) == 2
    dates = [b.date_str for b in blocks]
    assert "January 2021 to Present" in dates
    assert "June 2018 to December 2020" in dates


def test_stage4_7_same_dated_role_in_experience_and_internships_deduplicated():
    text = (
        "John Doe\n"
        "Education\n"
        f"B.Tech in Computer Science, ABC University ({CURRENT_YEAR - 2})\n\n"
        "Experience\n"
        "Software Engineer \u2014 Acme Corp\n"
        "Jan 2022 \u2013 Dec 2023\n"
        "\u2022 Built backend services for customer accounts.\n\n"
        "Internships\n"
        "Software Engineer \u2014 Acme Corp\n"
        "Jan 2022 \u2013 Dec 2023\n"
        "\u2022 Built backend services for customer accounts.\n\n"
        "Skills\n"
        "Python, SQL\n"
    ).encode("utf-8")

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "duplicate_primary_role.txt", "text/plain")},
    )

    assert response.status_code == 200
    records = response.json()["employment_records"]
    assert len(records) == 1
    assert records[0]["job_title"] == "Software Engineer"
    assert records[0]["employer"] == "Acme Corp"
    assert records[0]["dates"] == "Jan 2022 \u2013 Dec 2023"

    sections = parse_resume_sections(text.decode("utf-8"))
    groq_analysis = _build_analysis_from_groq(
        GroqResumeExtraction(employment_records=[], education_records=[], direct_skills=[]),
        text=text.decode("utf-8"),
        sections=sections,
    )
    assert len(groq_analysis["employment_records"]) == 1


def test_stage4_7_different_dated_roles_across_primary_sections_preserved():
    text = (
        "John Doe\n"
        "Education\n"
        f"B.Tech in Computer Science, ABC University ({CURRENT_YEAR - 2})\n\n"
        "Experience\n"
        "Software Engineer \u2014 Acme Corp\n"
        "Jan 2022 \u2013 Dec 2023\n"
        "\u2022 Built backend services for customer accounts.\n\n"
        "Internships\n"
        "Software Engineer \u2014 Acme Corp\n"
        "Jan 2020 \u2013 Dec 2021\n"
        "\u2022 Built internal automation for support teams.\n\n"
        "Skills\n"
        "Python, SQL\n"
    ).encode("utf-8")

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "distinct_primary_roles.txt", "text/plain")},
    )

    assert response.status_code == 200
    records = response.json()["employment_records"]
    assert len(records) == 2
    assert {record["dates"] for record in records} == {
        "Jan 2022 \u2013 Dec 2023",
        "Jan 2020 \u2013 Dec 2021",
    }


def test_stage4_7_distinct_undated_primary_occurrences_are_preserved():
    text = (
        "John Doe\n"
        "Education\n"
        f"B.Tech in Computer Science, ABC University ({CURRENT_YEAR - 2})\n\n"
        "Experience\n"
        "Software Engineer \u2014 Acme Corp\n"
        "\u2022 Built payment reconciliation services for clients.\n\n"
        "Internships\n"
        "Software Engineer \u2014 Acme Corp\n"
        "\u2022 Designed observability dashboards for distributed services.\n\n"
        "Skills\n"
        "Python, SQL\n"
    ).encode("utf-8")

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "distinct_undated_primary_roles.txt", "text/plain")},
    )

    assert response.status_code == 200
    records = response.json()["employment_records"]
    assert len(records) == 2
    assert all(record["dates"] == "" for record in records)
    assert all(record["is_current"] is None for record in records)
    assert len({record["canonical_evidence"] for record in records}) == 1


def test_stage4_7_projects_are_not_employment_records():
    text = (
        "John Doe\n"
        "Education\n"
        f"B.Tech in Computer Science, ABC University ({CURRENT_YEAR - 2})\n\n"
        "Projects\n"
        "Personal Budget Tracker\n"
        "Jan 2022 \u2013 Dec 2023\n"
        "\u2022 Built a budgeting application with Python.\n\n"
        "Skills\n"
        "Python, SQL\n"
    ).encode("utf-8")

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "project_only_resume.txt", "text/plain")},
    )

    assert response.status_code == 200
    assert response.json()["employment_records"] == []


def test_parent_employer_inheritance_across_intervening_subsections():
    """5. Parent employer context is preserved across intervening internal subsection headings."""
    from services.resume_extractor import extract_employment_candidate_blocks, _build_local_candidate_record, _verify_candidate_block_record
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "Global Telecom Solutions\n"
        "Senior RF Engineer\n"
        "May 2015 to Current\n"
        "• Lead antenna array deployment.\n"
        "• Key Projects: Metro 5G small-cell installation\n"
        "RF Validation Engineer\n"
        "June 2012 to April 2015\n"
        "• Circuit testing and lab automation.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 2
    # Second role inherits parent employer despite intervening subsection heading
    assert blocks[1].parent_employer == "Global Telecom Solutions"
    rec1 = _build_local_candidate_record(blocks[1])
    canon1 = _verify_candidate_block_record(rec1, blocks[1], sections=sections)
    assert canon1 is not None
    assert "Global Telecom Solutions" in canon1


def test_project_and_education_timelines_not_mistaken_for_employment():
    """6. Project and education timelines with date ranges must not produce employment records."""
    from services.resume_extractor import extract_employment_candidate_blocks, _build_local_candidate_record, _verify_candidate_block_record
    text = (
        "EDUCATION\n"
        "University of Texas at Dallas\n"
        "Master of Science in Computer Science - 2018 to 2020\n"
        "• Master Thesis: Deep learning for computer vision.\n"
        "PROJECTS\n"
        "OpenSource CLI - January 2022 to March 2022\n"
        "• Personal developer tool built using Python.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections)
    verified = []
    for b in blocks:
        rec = _build_local_candidate_record(b)
        canon = _verify_candidate_block_record(rec, b, sections=sections)
        if canon:
            verified.append(canon)
    assert len(verified) == 0


def test_synthetic_10265057_benchmark_three_roles_and_thesis_exclusion():
    """7. Synthetic benchmark modeled after 10265057 layout extracts 3 employment roles and excludes thesis."""
    from services.resume_extractor import extract_employment_candidate_blocks, _build_local_candidate_record, _verify_candidate_block_record
    text = (
        "John Doe\n"
        "RF Systems Engineer\n"
        "Dallas, TX\n\n"
        "PROFESSIONAL EXPERIENCE\n\n"
        "RF Systems Engineer May 2014 to Current\n"
        "Telecom Global Corp - Richardson, TX\n"
        "• Developed RF communication systems and link budget calculations.\n"
        "• Monitored and measured manufacturing processes.\n"
        "Key Projects\n"
        "• Managed 5G small cell rollout across metro regions.\n\n"
        "System Data Analyst August 2011 to December 2013\n"
        "Telecom Global Corp - Richardson, TX\n"
        "• Analyzed large-scale cellular telemetry data.\n"
        "• Maintained data reporting pipelines.\n\n"
        "Electrical/Validation Engineer May 2011 to August 2011\n"
        "Telecom Global Corp - Richardson, TX\n"
        "• Performed PCBA board testing across EVT and DVT phases.\n"
        "• Automated signal integrity test scripts.\n\n"
        "EDUCATION\n"
        "Bachelor of Science in Electrical Engineering - 2011\n"
        "University of Texas at Dallas\n"
        "Master Thesis Project: RF Transceivers - 2010 to 2011\n"
        "• MATLAB simulation of quadrature modulators.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections)
    assert len(blocks) == 3

    verified = []
    for b in blocks:
        rec = _build_local_candidate_record(b)
        canon = _verify_candidate_block_record(rec, b, sections=sections)
        if canon:
            verified.append(canon)

    assert len(verified) == 3
    # Check that all 3 employment roles are verified
    assert any("RF Systems Engineer" in v for v in verified)
    assert any("System Data Analyst" in v for v in verified)
    assert any("Electrical/Validation Engineer" in v for v in verified)
    # Check that Master Thesis Project is excluded
    assert not any("Thesis" in v for v in verified)


def test_repeated_section_heading_text_earlier_in_resume():
    """1. Heading word appearing in earlier summary prose does not disrupt section mapping or line provenance."""
    from services.resume_extractor import (
        _parse_resume_sections_with_provenance,
        extract_employment_candidate_blocks,
    )
    text = (
        "SUMMARY\n"
        "Experienced engineer who delivered multiple enterprise projects on time.\n"
        "EXPERIENCE\n"
        "Senior Software Engineer\n"
        "Acme Systems LLC\n"
        "May 2020 to Current\n"
        "• Built backend microservices.\n"
        "PROJECTS\n"
        "Cloud Storage Tool\n"
        "• Distributed blob storage.\n"
    )
    sections, provenance = _parse_resume_sections_with_provenance(text)
    assert "experience" in sections
    assert "projects" in sections
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 1
    # Line indices must be global, non-negative, and strictly greater than SUMMARY lines
    assert blocks[0].start_line_idx >= 3


def test_secondary_employment_block_with_same_section_parent():
    """2. Secondary block in projects inherits an employer header located within that same section."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
        _build_local_candidate_record,
        _verify_candidate_block_record,
    )
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "RF Systems Engineer\n"
        "First Company Corp\n"
        "May 2016 to Current\n"
        "• RF network optimization.\n"
        "PROJECTS\n"
        "Key Projects\n"
        "• 5G core deployment\n"
        "Second Telecom Corp\n"
        "Field Test Engineer\n"
        "January 2013 to April 2016\n"
        "• Drive test data collection and RF analysis.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 2
    # Second block in projects correctly acquires Second Telecom Corp (same-section parent), not First Company Corp
    assert blocks[1].parent_employer == "Second Telecom Corp"
    rec1 = _build_local_candidate_record(blocks[1])
    canon1 = _verify_candidate_block_record(rec1, blocks[1], sections=sections)
    assert canon1 is not None
    assert "Second Telecom Corp" in canon1


def test_dated_personal_project_with_no_employer_excluded():
    """3. Dated personal project in projects without an employer is discarded and does not inherit from experience."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
        _build_local_candidate_record,
        _verify_candidate_block_record,
    )
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "RF Systems Engineer\n"
        "Acme Telecom Inc\n"
        "May 2015 to Current\n"
        "• Antenna design and link budget analysis.\n"
        "PROJECTS\n"
        "Personal Portfolio WebApp\n"
        "January 2021 to March 2021\n"
        "• Developed responsive React web application with automated testing.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    # The personal project must NOT be admitted as an employment candidate block
    assert len(blocks) == 1
    assert blocks[0].headers[0] == "RF Systems Engineer"


def test_two_distinct_assignments_same_title_employer_dates_different_duties():
    """4. Two roles with identical title, employer, and date range but distinct duties are both preserved."""
    from services.resume_extractor import (
        extract_employment_candidate_blocks,
        _build_local_candidate_record,
        _verify_candidate_block_record,
    )
    sections = {
        "experience": [
            "Technical Specialist",
            "Acme Telecom Corp",
            "January 2020 to December 2022",
            "• Handled deployment of 5G antennas and base stations across metro regions.",
            "Technical Specialist",
            "Acme Telecom Corp",
            "January 2020 to December 2022",
            "• Managed procurement, vendor contracts, and hardware supply chain logistics.",
        ]
    }
    blocks = extract_employment_candidate_blocks(sections)
    assert len(blocks) == 2
    # Verify both records independently pass verification
    rec0 = _build_local_candidate_record(blocks[0])
    canon0 = _verify_candidate_block_record(rec0, blocks[0], sections=sections)
    rec1 = _build_local_candidate_record(blocks[1])
    canon1 = _verify_candidate_block_record(rec1, blocks[1], sections=sections)
    assert canon0 is not None
    assert canon1 is not None


def test_interleaved_document_order_merging():
    """5. Primary and recovered secondary blocks return merged in exact global source document order."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
    )
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "Senior RF Engineer\n"
        "Alpha Corp\n"
        "May 2018 to Current\n"
        "• Lead antenna development.\n"
        "PROJECTS\n"
        "Systems Analyst\n"
        "Beta Corp\n"
        "June 2015 to April 2018\n"
        "• Infrastructure analysis.\n"
        "EXPERIENCE\n"
        "Junior Developer\n"
        "Gamma Corp\n"
        "June 2012 to May 2015\n"
        "• Code development.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 3
    # Check that block IDs and global line indexes follow top-to-bottom document order
    assert blocks[0].block_id == "emp_block_0"
    assert "Alpha Corp" in blocks[0].headers[1]
    assert blocks[1].block_id == "emp_block_1"
    assert "Beta Corp" in blocks[1].headers[1]
    assert blocks[2].block_id == "emp_block_2"
    assert "Gamma Corp" in blocks[2].headers[1]
    assert blocks[0].start_line_idx < blocks[1].start_line_idx < blocks[2].start_line_idx


def test_ambiguous_candidate_with_empty_responsibilities_preserved_for_verification():
    """Ambiguous candidates with empty responsibilities are preserved by candidate discovery for verification."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
    )
    text = (
        "EXPERIENCE\n"
        "Lead Architect\n"
        "Acme Corp\n"
        "January 2020 to Present\n"
        "• Directed cloud architecture.\n"
        "PROJECTS\n"
        "Lead Architect\n"
        "Acme Corp\n"
        "January 2020 to Present\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    # The second candidate lacks responsibilities and is in a distinct section without line overlap:
    # it is not silently discarded by duplicate discovery, preserving both for canonical verification
    assert len(blocks) == 2
    assert blocks[0].responsibilities != []
    assert blocks[1].responsibilities == []


def test_summary_tenure_phrase_not_treated_as_employment_date_anchor():
    """Tenure expressions like '13 years of experience' are not treated as date anchors or employment blocks."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
        _find_date_anchors,
    )
    text = (
        "PROFESSIONAL SUMMARY\n"
        "Dynamic Information Technology Manager with 13 years of IT leadership experience including oversight of infrastructure, application support and operations.\n\n"
        "EXPERIENCE\n"
        "Senior Infrastructure Manager\n"
        "Acme Corp\n"
        "January 2018 to Present\n"
        "• Directed enterprise cloud migrations.\n"
    )
    sections = parse_resume_sections(text)
    summary_anchors = _find_date_anchors(sections.get("summary", []))
    assert len(summary_anchors) == 0

    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 1
    assert "Acme Corp" in blocks[0].headers[1]
    assert blocks[0].date_str == "January 2018 to Present"


def test_long_compound_job_title_with_hyphen_and_multiline_date_extracted():
    """Compound titles with hyphens are not dropped by word count, and split dates do not become titles."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
        _build_local_candidate_record,
        _verify_candidate_block_record,
    )
    text = (
        "EXPERIENCE\n"
        "Manager - Information Technology and Building Automation Systems\n"
        "Global Facility Solutions\n"
        "October 2014\n"
        "to Current\n"
        "• Directed facility automation, SCADA controls, and IT infrastructure operations.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 1
    b = blocks[0]
    rec = _build_local_candidate_record(b)
    canon = _verify_candidate_block_record(rec, b, sections=sections)
    assert canon is not None
    assert "Manager - Information Technology and Building Automation Systems" in canon
    assert "Global Facility Solutions" in canon
    assert "October 2014 to Current" in canon
    assert not canon.startswith("October 2014,")


def test_compound_skills_heading_is_parsed_without_unvalidated_groq_output():
    """Compound skill headings remain available to the earlier Groq/direct pipeline."""
    from services.resume_extractor import parse_resume_sections, extract_direct_skills
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction
    text = (
        "CORE COMPETENCIES & TECHNICAL SKILLS\n"
        "• Tridium Niagara, Johnson Controls, Siemens Desigo, BACnet, Modbus\n"
        "• LAN/WAN Architecture, VLAN Segmentation, Cisco, TCP/IP, VPN\n"
    )
    sections = parse_resume_sections(text)
    assert "skills" in sections
    direct = extract_direct_skills(sections)
    assert len(direct) >= 8
    assert "BACnet" in direct
    assert "Tridium Niagara" in direct

    groq_empty = GroqResumeExtraction(direct_skills=[])
    analysis = _build_analysis_from_groq(groq_empty, text=text, sections=sections)
    assert "BACnet" in analysis["direct_skills"]
    assert "Tridium Niagara" in analysis["direct_skills"]


def test_multiline_backward_headers_three_lines_title_employer_location():
    """Three-line headers (Title -> Employer -> Location -> Date) discover and verify all titles and employers."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
        _build_local_candidate_record,
        _verify_candidate_block_record,
    )
    from services.groq_resume_extractor import ExtractedEmploymentRecord
    text = (
        "PROFESSIONAL EXPERIENCE\n\n"
        "Director of Information Technology\n"
        "Company Name\n"
        "City, State\n"
        "05/2018 to Present\n"
        "• Directed global IT operations, cloud migration, and network security programs.\n\n"
        "Senior Consulting IT Program Manager\n"
        "Company Name\n"
        "City, State\n"
        "06/2010 to 04/2018\n"
        "• Led enterprise-scale transformation initiatives and agile program roadmaps.\n\n"
        "Business Products Specialist\n"
        "Company Name\n"
        "City, State\n"
        "07/2004 to 05/2010\n"
        "• Managed customer-facing business systems and CRM integration workflows.\n\n"
        "Product Design Project Team Lead\n"
        "Company Name\n"
        "City, State\n"
        "11/2000 to 06/2004\n"
        "• Coordinated cross-functional hardware and software product delivery teams.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 4

    expected_titles = [
        "Director of Information Technology",
        "Senior Consulting IT Program Manager",
        "Business Products Specialist",
        "Product Design Project Team Lead",
    ]

    for b, exp_title in zip(blocks, expected_titles):
        # 1. Local fallback record verification
        local_rec = _build_local_candidate_record(b)
        local_canon = _verify_candidate_block_record(local_rec, b, sections=sections)
        assert local_canon is not None
        assert exp_title in local_canon
        assert local_rec["employer"] == ""
        assert "Company Name" not in local_canon

        # 2. Model record verification
        model_rec = ExtractedEmploymentRecord(
            job_title=exp_title,
            employer="Company Name",
            date_evidence=b.date_str,
            responsibility_evidence=b.responsibilities,
        )
        model_canon = _verify_candidate_block_record(model_rec, b, sections=sections)
        assert model_canon is not None
        assert exp_title in model_canon
        assert model_rec.employer == ""
        assert "Company Name" not in model_canon


def test_backward_headers_unlisted_employer_without_corp_suffix():
    """Unlisted employers lacking corporate suffixes preserve title and employer across backward search."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
        _verify_candidate_block_record,
    )
    from services.groq_resume_extractor import ExtractedEmploymentRecord
    text = (
        "WORK EXPERIENCE\n\n"
        "Director of Information Technology\n"
        "Sprint\n"
        "Overland Park, KS\n"
        "05/2018 to Present\n"
        "• Directed enterprise network infrastructure and telecommunications delivery.\n\n"
        "Product Design Project Team Lead\n"
        "Kaiser Permanente\n"
        "Oakland, CA\n"
        "11/2000 to 06/2004\n"
        "• Led digital clinical workflow tooling development.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 2

    # Check Sprint record
    b0 = blocks[0]
    rec0 = ExtractedEmploymentRecord(
        job_title="Director of Information Technology",
        employer="Sprint",
        date_evidence=b0.date_str,
        responsibility_evidence=b0.responsibilities,
    )
    canon0 = _verify_candidate_block_record(rec0, b0, sections=sections)
    assert canon0 is not None
    assert "Director of Information Technology" in canon0
    assert "Sprint" in canon0

    # Check Kaiser Permanente record
    b1 = blocks[1]
    rec1 = ExtractedEmploymentRecord(
        job_title="Product Design Project Team Lead",
        employer="Kaiser Permanente",
        date_evidence=b1.date_str,
        responsibility_evidence=b1.responsibilities,
    )
    canon1 = _verify_candidate_block_record(rec1, b1, sections=sections)
    assert canon1 is not None
    assert "Product Design Project Team Lead" in canon1
    assert "Kaiser Permanente" in canon1


def test_backward_headers_preserves_previous_role_boundary():
    """Backward header search stops when encountering a distinct previous role line."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
    )
    text = (
        "EXPERIENCE\n\n"
        "Senior Systems Analyst\n"
        "Company Alpha\n"
        "01/2010 to 12/2014\n"
        "• Performed root-cause data analysis.\n"
        "Lead Solutions Architect\n"
        "Company Beta\n"
        "01/2015 to Present\n"
        "• Designed cloud architecture.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 2
    # Second block must not have swallowed 'Senior Systems Analyst' from the first block
    b1_headers = " ".join(blocks[1].headers)
    assert "Lead Solutions Architect" in b1_headers
    assert "Senior Systems Analyst" not in b1_headers


def test_10265057_working_rf_systems_engineer_title_cleaned():
    """Verify that 'Working Experience' heading does not prepend 'Working' to 'RF Systems Engineer'."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
        _build_local_candidate_record,
        _verify_candidate_block_record,
    )
    text = (
        "Working Experience\n"
        "RF Systems Engineer May 2014 to Current\n"
        "Telecom Global Corp - Richardson, TX\n"
        "• Developed RF communication systems.\n"
        "System Data Analyst August 2011 to December 2013\n"
        "Telecom Global Corp - Richardson, TX\n"
        "• Analyzed cellular telemetry.\n"
        "Electrical/Validation Engineer May 2011 to August 2011\n"
        "Telecom Global Corp - Richardson, TX\n"
        "• Tested PCBA boards.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 3

    b0 = blocks[0]
    rec0 = _build_local_candidate_record(b0)
    canon0 = _verify_candidate_block_record(rec0, b0, sections=sections)
    assert canon0 is not None
    assert "RF Systems Engineer" in canon0
    assert "Working RF Systems Engineer" not in canon0


def test_12045067_federal_resume_it_specialist_and_supervisor_metadata():
    """Verify IT prefix is not rejected as prose and supervisor contact metadata is not extracted as a job title."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
        _build_local_candidate_record,
        _verify_candidate_block_record,
    )
    text = (
        "EXPERIENCE\n\n"
        "Information Technology (IT) Specialist\n"
        "IT Specialist Project Engineer\n"
        "Company Name\n"
        "Sierra Vista, AZ\n"
        "December 2009 to Current\n"
        "• Directed IT systems engineering and modernization projects.\n\n"
        "Systems Integration Analyst\n"
        "Company Name\n"
        "July 2009 to December 2009\n"
        "• Integrated tactical communication networks.\n\n"
        "Functional Area Expert (Command and Control)\n"
        "Communications Engineer\n"
        "Company Name\n"
        "Sierra Vista, Arizona Supervisor: Robert Kessler (520) 538-1234\n"
        "April 2001 to September 2009\n"
        "• Provided communications engineering and EFIT services.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 3

    # Block 0: IT Specialist Project Engineer
    b0 = blocks[0]
    assert any("IT Specialist Project Engineer" in h for h in b0.headers) or any("Information Technology" in h for h in b0.headers)
    canon0 = _verify_candidate_block_record(_build_local_candidate_record(b0), b0, sections=sections)
    assert canon0 is not None
    assert "IT Specialist Project Engineer" in canon0 or "Information Technology (IT) Specialist" in canon0

    # Block 1: Systems Integration Analyst
    b1 = blocks[1]
    canon1 = _verify_candidate_block_record(_build_local_candidate_record(b1), b1, sections=sections)
    assert canon1 is not None
    assert "Systems Integration Analyst" in canon1

    # Block 2: April 2001 - must not extract supervisor metadata
    b2 = blocks[2]
    assert not any("Robert Kessler" in h for h in b2.headers)
    assert any("Communications Engineer" in h or "Functional Area Expert" in h for h in b2.headers)
    canon2 = _verify_candidate_block_record(_build_local_candidate_record(b2), b2, sections=sections)
    assert canon2 is not None
    assert "Robert Kessler" not in canon2
    assert "Communications Engineer" in canon2 or "Functional Area Expert" in canon2


def test_standalone_duration_4_years_not_date_anchor():
    """Relative durations like '4 years' or '6 months' do not create employment candidate blocks."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
    )
    text = (
        "EXPERIENCE\n\n"
        "Software Engineer\n"
        "Acme Corp\n"
        "01/2020 - 05/2022\n"
        "• Built backend APIs and data pipelines.\n\n"
        "Company Name\n"
        "4 years\n"
        "• General consulting across multiple clients.\n\n"
        "Product Manager\n"
        "Beta LLC\n"
        "June 2017 to December 2019\n"
        "• Led product roadmap and feature delivery.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    # Only 2 blocks should be created for calendar dates; '4 years' must not create a block
    assert len(blocks) == 2
    assert blocks[0].date_str == "01/2020 - 05/2022"
    assert blocks[1].date_str == "June 2017 to December 2019"


def test_generic_employer_placeholder_preserves_title_and_dates_with_null_employer():
    """Generic employer placeholders are treated as unknown employers while title and date are preserved."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
        _build_local_candidate_record,
        _verify_candidate_block_record,
    )
    from services.groq_resume_extractor import ExtractedEmploymentRecord

    text = (
        "EXPERIENCE\n\n"
        "Senior Infrastructure Engineer\n"
        "Company Name\n"
        "Austin, TX\n"
        "03/2018 - Present\n"
        "• Maintained cloud infrastructure and Kubernetes clusters.\n\n"
        "Lead Database Administrator\n"
        "[Client Name]\n"
        "05/2015 to 02/2018\n"
        "• Managed Postgres databases and performance tuning.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 2

    # Block 0: "Company Name"
    b0 = blocks[0]
    local_rec0 = _build_local_candidate_record(b0)
    canon0 = _verify_candidate_block_record(local_rec0, b0, sections=sections)
    assert canon0 is not None
    assert "Senior Infrastructure Engineer" in canon0
    assert "Company Name" not in canon0
    assert local_rec0["employer"] == ""
    assert local_rec0["job_title"] == "Senior Infrastructure Engineer"

    # Model extraction with "Company Name"
    model_rec0 = ExtractedEmploymentRecord(
        job_title="Senior Infrastructure Engineer",
        employer="Company Name",
        date_evidence="03/2018 - Present",
        responsibility_evidence=b0.responsibilities,
    )
    model_canon0 = _verify_candidate_block_record(model_rec0, b0, sections=sections)
    assert model_canon0 is not None
    assert "Senior Infrastructure Engineer" in model_canon0
    assert "Company Name" not in model_canon0
    assert model_rec0.employer == ""

    # Block 1: "[Client Name]"
    b1 = blocks[1]
    local_rec1 = _build_local_candidate_record(b1)
    canon1 = _verify_candidate_block_record(local_rec1, b1, sections=sections)
    assert canon1 is not None
    assert "Lead Database Administrator" in canon1
    assert "Client Name" not in canon1
    assert local_rec1["employer"] == ""
    assert local_rec1["job_title"] == "Lead Database Administrator"


def test_location_lines_not_used_as_fallback_titles():
    """Location lines like 'Austin, TX' or 'City, State' are never assigned as fallback job titles."""
    from services.resume_extractor import (
        _extract_local_header_entities,
    )

    # Pure location lines should not yield a title or employer
    t1, e1, _ = _extract_local_header_entities(["Austin, TX"])
    assert t1 == ""
    assert e1 == ""

    t2, e2, _ = _extract_local_header_entities(["City, State"])
    assert t2 == ""
    assert e2 == ""

    t3, e3, _ = _extract_local_header_entities(["San Francisco, CA 94105"])
    assert t3 == ""
    assert e3 == ""

    # Legitimate title containing a comma must be preserved
    t4, e4, _ = _extract_local_header_entities(["Manager, Information Technology"])
    assert t4 == "Manager" or "Information Technology" in t4


def test_abbreviated_and_institutional_titles_asst_and_liaison():
    """Abbreviated titles like 'Asst' and institutional titles like 'Liaison' are recognized and verified."""
    from services.resume_extractor import (
        parse_resume_sections,
        extract_employment_candidate_blocks,
        _build_local_candidate_record,
        _verify_candidate_block_record,
    )

    text = (
        "WORK HISTORY\n\n"
        "Instructional Support Asst I, State University\n"
        "02/2002 to 05/2002\n"
        "• Provided instructional lab support for undergraduate courses.\n\n"
        "Information Services Liaison, County Healthcare System\n"
        "06/2003 - 09/2006\n"
        "• Coordinated electronic health record rollouts and user training.\n"
    )
    sections = parse_resume_sections(text)
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 2

    # Block 0: Asst
    b0 = blocks[0]
    assert any("Instructional Support Asst I" in h for h in b0.headers)
    rec0 = _build_local_candidate_record(b0)
    canon0 = _verify_candidate_block_record(rec0, b0, sections=sections)
    assert canon0 is not None
    assert "Instructional Support Asst I" in canon0
    assert rec0["job_title"] == "Instructional Support Asst I"
    assert rec0["employer"] == "State University"

    # Block 1: Liaison
    b1 = blocks[1]
    assert any("Information Services Liaison" in h for h in b1.headers)
    rec1 = _build_local_candidate_record(b1)
    canon1 = _verify_candidate_block_record(rec1, b1, sections=sections)
    assert canon1 is not None
    assert "Information Services Liaison" in canon1
    assert rec1["job_title"] == "Information Services Liaison"
    assert rec1["employer"] == "County Healthcare System"


def test_skills_education_marks_and_soft_skills_excluded():
    """Education details, marks/CGPA, and soft skills are excluded from technical skills."""
    from services.resume_extractor import parse_resume_sections, extract_direct_skills, analyze_resume

    text = (
        "EDUCATION\n"
        "Bachelor of Technology in Electrical Engineering\n"
        "State Technical University\n"
        "CGPA: 8.8/10, Percentage: 88%\n"
        "2019 - 2023\n\n"
        "SKILLS\n"
        "Technical Skills: Python, Docker, Kubernetes, PostgreSQL\n"
        "Soft Skills: Communication, Leadership, Teamwork, Problem Solving, Time Management\n"
        "Academic Details: First Class with Distinction, Rank 2, 88% marks\n"
        "Spoken Languages: English, Hindi, Spanish\n"
        "Personal Attributes: Hard working, Quick learner, Highly motivated\n\n"
        "PROJECTS\n"
        "Data Pipeline\n"
        "Built automated ETL data pipeline using Python and Docker.\n"
    )
    sections = parse_resume_sections(text)
    direct = extract_direct_skills(sections)
    analysis = analyze_resume(text)

    # Valid technical skills preserved
    for tech in ["Python", "Docker", "Kubernetes", "PostgreSQL"]:
        assert tech in direct
        assert tech in analysis["all_skills"]

    # Non-technical items rejected
    rejected_terms = [
        "Communication", "Leadership", "Teamwork", "Problem Solving", "Time Management",
        "First Class with Distinction", "Rank 2", "88%", "88% marks", "CGPA", "8.8/10",
        "Bachelor of Technology", "Electrical Engineering", "State Technical University",
        "English", "Hindi", "Spanish", "Hard working", "Quick learner", "Highly motivated",
    ]
    for term in rejected_terms:
        assert term not in direct
        assert term not in analysis["direct_skills"]
        assert term not in analysis["all_skills"]


def test_skills_general_normalization_and_deduplication():
    """Equivalent skills normalize and deduplicate while distinct technologies remain distinct."""
    from services.resume_extractor import _dedupe_skills, _skill_canonical_key

    # 1. Equivalent skills deduplicate into canonical representation
    raw_equiv = [
        "React.js", "React",
        "OOPs", "OOP",
        "NLP", "Natural Language Processing (NLP)",
        "Tailwind CSS", "TailwindCSS",
        "Power BI", "PowerBI",
        "Scikit-learn", "Scikit Learn",
    ]
    deduped = _dedupe_skills(raw_equiv)
    assert "React" in deduped
    assert "React.js" not in deduped
    assert "OOP" in deduped
    assert "OOPs" not in deduped
    assert "Natural Language Processing (NLP)" in deduped
    assert "NLP" not in deduped
    assert len([s for s in deduped if "tailwind" in s.lower()]) == 1
    assert len([s for s in deduped if "power" in s.lower()]) == 1
    assert len([s for s in deduped if "scikit" in s.lower()]) == 1

    # 2. Distinct technologies must remain distinct
    distinct_techs = ["Java", "JavaScript", "HTML", "HTML5", "CSS", "CSS3", "C", "C++", "C#"]
    deduped_distinct = _dedupe_skills(distinct_techs)
    assert len(deduped_distinct) == len(distinct_techs)
    for tech in distinct_techs:
        assert tech in deduped_distinct

    # Explicit pair distinctness checks
    assert _skill_canonical_key("Java") != _skill_canonical_key("JavaScript")
    assert _skill_canonical_key("HTML") != _skill_canonical_key("HTML5")
    assert _skill_canonical_key("CSS") != _skill_canonical_key("CSS3")
    assert _skill_canonical_key("C") != _skill_canonical_key("C++")
    assert _skill_canonical_key("C++") != _skill_canonical_key("C#")


def test_project_technologies_grounded_and_not_inferred_or_copied():
    """Project technologies must be grounded in each specific project without guessing or cross-copying."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedProject
    from services.resume_extractor import parse_resume_sections

    text = (
        "EDUCATION\n"
        "B.S. in Software Engineering, 2022\n\n"
        "SKILLS\n"
        "Python, React, Node.js, MongoDB, Docker, Kafka, Spark\n\n"
        "PROJECTS\n"
        "Cloud Data Pipeline\n"
        "Built distributed data streaming pipeline using Kafka, Spark, and Python.\n"
        "• Processed 10M records daily with high throughput.\n\n"
        "Customer Portal\n"
        "Redesigned user onboarding flow and dashboard navigation to improve retention.\n"
        "• Enhanced user engagement across web platforms.\n"
    )
    sections = parse_resume_sections(text)

    # Groq returns two projects:
    # Project 1: correctly identifies Kafka, Spark, Python, but hallucinates React
    # Project 2: guesses React, Node.js, MongoDB (not in Project 2 text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Python", "React", "Node.js", "MongoDB", "Docker", "Kafka", "Spark"],
        projects=[
            ExtractedProject(
                project_name="Cloud Data Pipeline",
                description="Built distributed data streaming pipeline using Kafka, Spark, and Python.",
                technologies=["Kafka", "Spark", "Python", "React"],
                features_or_contributions=["Processed 10M records daily with high throughput."],
            ),
            ExtractedProject(
                project_name="Customer Portal",
                description="Redesigned user onboarding flow and dashboard navigation to improve retention.",
                technologies=["React", "Node.js", "MongoDB"],
                features_or_contributions=["Enhanced user engagement across web platforms."],
            ),
        ],
    )

    analysis = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    p_map = {p["project_name"]: p for p in analysis["projects"]}

    # Project 1: Grounded technologies kept, hallucinated React dropped
    p1 = p_map["Cloud Data Pipeline"]
    assert "Kafka" in p1["technologies"]
    assert "Spark" in p1["technologies"]
    assert "Python" in p1["technologies"]
    assert "React" not in p1["technologies"]

    # Project 2: No technologies in text, all guessed technologies dropped
    p2 = p_map["Customer Portal"]
    assert p2["technologies"] == []

    # Technologies from Project 1 must not be copied into Project 2
    assert "Kafka" not in p2["technologies"]
    assert "Spark" not in p2["technologies"]

    # Project names and descriptions remain intact
    assert p1["project_name"] == "Cloud Data Pipeline"
    assert "distributed data streaming pipeline" in p1["description"]
    assert p2["project_name"] == "Customer Portal"
    assert "user onboarding flow" in p2["description"]


def test_skills_generalization_unseen_wording_and_combined_layout():
    """Generalization to unseen section headings, wording, and combined bullets."""
    from services.resume_extractor import parse_resume_sections, extract_direct_skills

    text = (
        "PROFILE & QUALIFICATIONS\n"
        "B.Sc. graduate from National Institute of Technology with 9.1 CGPA\n\n"
        "CORE COMPETENCIES & TECHNICAL EXPERTISE\n"
        "Programming & Frameworks: Golang, Redis, FastAPI, PostgreSQL\n"
        "Interpersonal & Organizational: Effective collaboration, Strategic planning, Decision making\n"
        "Tools & Infrastructure: Terraform, AWS, Docker\n"
        "Languages: English (Fluent), French (Basic)\n"
        "Academic Honors: Dean's Honor Roll, Rank 1, 95% in Mathematics\n"
    )
    sections = parse_resume_sections(text)
    direct = extract_direct_skills(sections)

    # Valid technical skills
    for tech in ["Golang", "Redis", "FastAPI", "PostgreSQL", "Terraform", "AWS", "Docker"]:
        assert tech in direct

    # Non-technical excluded
    for non_tech in [
        "Effective collaboration", "Strategic planning", "Decision making",
        "English", "French", "Dean's Honor Roll", "Rank 1", "95%", "9.1 CGPA",
        "National Institute of Technology", "B.Sc.",
    ]:
        assert non_tech not in direct


def test_live_failure_1_poojitha_education_and_soft_skills_excluded():
    """Verify education institution, branch abbreviations (CSE), and soft-skill traits (adapt)
    are excluded from direct_skills and all_skills, even when layout has vertical or leaked text."""
    from services.resume_extractor import analyze_resume

    text = (
        "Poojitha Resume\n\n"
        "Education\n"
        "Keshav Memorial Institute of Technology\n"
        "Bachelor of Technology in CSE, 2024\n"
        "CGPA: 8.5\n\n"
        "Skills\n"
        "Python\n"
        "HTML\n"
        "CSS\n"
        "JavaScript\n"
        "React\n"
        "Java\n"
        "adapt\n"
        "Keshav Memorial Engineering\n"
        "CSE\n"
        "SQL\n\n"
        "Projects\n"
        "Image Super resolution using srcnn\n"
        "Built a deep learning model using PyTorch and OpenCV.\n"
    )
    result = analyze_resume(text)
    direct = result["direct_skills"]
    all_s = result["all_skills"]

    # Valid technical skills present
    for tech in ["Python", "HTML", "CSS", "JavaScript", "React", "Java", "SQL"]:
        assert tech in direct
        assert tech in all_s

    # Contaminants strictly excluded
    for contaminant in ["Keshav Memorial Engineering", "CSE", "adapt"]:
        assert contaminant not in direct, f"{contaminant} should not be in direct_skills"
        assert contaminant not in all_s, f"{contaminant} should not be in all_skills"


def test_live_failure_2_poojitha_project_technology_isolation():
    """Verify technology from one project (SRCNN) is never cross-assigned to another project
    (Pedro's pizzeria) that has no mention of it."""
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedProject

    text = (
        "Projects\n"
        "https://github.com/example/portfolio\n"
        "Image Super resolution using srcnn\n"
        "This Project utilizes the Super-resolution convolution neural network (SRCNN) to upscale low-resolution images.\n\n"
        "Pedro's pizzeria\n"
        "I have developed Pizzeria, a modern and user-friendly pizza delivery application using React and JavaScript.\n"
    )
    sections = parse_resume_sections(text)

    groq_output = GroqResumeExtraction(
        direct_skills=["Python", "React", "JavaScript", "SRCNN"],
        projects=[
            ExtractedProject(
                project_name="Image Super resolution using srcnn",
                description="This Project utilizes the Super-resolution convolution neural network to upscale low-resolution images.",
                technologies=["Python"],
                models_or_algorithms=["SRCNN"],
            ),
            ExtractedProject(
                project_name="Pedro's pizzeria",
                description="I have developed Pizzeria, a modern and user-friendly pizza delivery application using React and JavaScript.",
                technologies=["React", "JavaScript", "SRCNN"],
                models_or_algorithms=[],
            ),
        ],
    )
    analysis = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    p_map = {p["project_name"]: p for p in analysis["projects"]}

    p1 = p_map["Image Super resolution using srcnn"]
    assert "SRCNN" in p1["models_or_algorithms"]

    p2 = p_map["Pedro's pizzeria"]
    assert "React" in p2["technologies"]
    assert "JavaScript" in p2["technologies"]
    assert "SRCNN" not in p2["technologies"], "SRCNN must not be in Pedro's pizzeria technologies"
    assert "SRCNN" not in p2["models_or_algorithms"], "SRCNN must not be in Pedro's pizzeria models"


def test_live_failure_3_mounika_nlp_deduplication_and_nodejs_preservation():
    """Verify deduplication of acronym variants to the canonical full (acronym) form,
    and preservation of distinct canonical names like Node.js and Express.js."""
    from services.resume_extractor import _dedupe_skills

    raw_skills = [
        "Natural Language Processing",
        "Natural Language Processing (NLP)",
        "NLP",
        "Node.js",
        "NodeJS",
        "Express.js",
        "ExpressJS",
        "React.js",
        "ReactJS",
        "Python",
    ]
    deduped = _dedupe_skills(raw_skills)

    # NLP deduplication: exactly one NLP representation, preferring full + parenthetical acronym
    nlp_items = [s for s in deduped if "nlp" in s.lower() or "natural language" in s.lower()]
    assert nlp_items == ["Natural Language Processing (NLP)"]

    # Node.js and Express.js preserve .js
    assert "Node.js" in deduped
    assert "Express.js" in deduped
    assert "Node" not in deduped
    assert "Express" not in deduped

    # React.js normalizes to React
    assert "React" in deduped
    assert "React.js" not in deduped
    assert "ReactJS" not in deduped


def test_live_failure_multiple_projects_technology_isolation_no_leakage():
    """Verify that when multiple projects exist, a technology mentioned in only one project (SRCNN)
    is never assigned to another project (Pizzeria), even if Groq's response assigns it there."""
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedProject

    text = (
        "Education\n"
        "CSE Higher Secondary, MPC\n\n"
        "Skills\n"
        "HTML, CSS, JavaScript, React, Java\n\n"
        "Projects\n"
        "https://github.com/example/portfolio\n"
        "Image Super resolution using srcnn\n"
        "Pedro\u2019s pizzeria\n"
        "This Project utilizes the Super-resolution convolution neural network to upscale low-resolution images while preserving details.\n"
        "I have developed Pizzeria, a modern and user-friendly pizza delivery application using React and JavaScript.\n"
    )
    sections = parse_resume_sections(text)

    # Groq extracts projects with shortened/variant names and erroneously assigns SRCNN to Pizzeria
    groq_output = GroqResumeExtraction(
        direct_skills=["HTML", "CSS", "JavaScript", "React", "Java"],
        projects=[
            ExtractedProject(
                project_name="Image Super-Resolution using SRCNN",
                description="This Project utilizes the Super-resolution convolution neural network to upscale low-resolution images.",
                technologies=[],
                models_or_algorithms=["SRCNN"],
            ),
            ExtractedProject(
                project_name="Pedro\u2019s Pizzeria",
                description="I have developed Pizzeria, a modern and user-friendly pizza delivery application using React and JavaScript.",
                technologies=["SRCNN", "React", "JavaScript"],
                models_or_algorithms=["SRCNN"],
            ),
        ],
    )

    analysis = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    p_map = {p["project_name"]: p for p in analysis["projects"]}

    p1 = p_map["Image Super-Resolution using SRCNN"]
    assert p1["technologies"] == []
    assert p1["models_or_algorithms"] == ["SRCNN"]

    p2 = p_map["Pedro\u2019s Pizzeria"]
    assert "React" in p2["technologies"]
    assert "JavaScript" in p2["technologies"]
    assert "SRCNN" not in p2["technologies"], "SRCNN must not leak into Pizzeria technologies"
    assert "SRCNN" not in p2["models_or_algorithms"], "SRCNN must not leak into Pizzeria models"


def test_generic_words_and_job_titles_excluded_from_direct_skills():
    """Verify that standalone job titles, company/client nouns, action verbs, and broad generic words
    are excluded from fallback and Groq extraction."""
    from services.resume_extractor import analyze_resume, parse_resume_sections
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction

    text = (
        "SUMMARY\n"
        "Experienced professional with a track record in system operations.\n\n"
        "SKILLS\n"
        "Technical Skills: Python, Docker, PostgreSQL, Backup Exec\n"
        "Responsibilities & Tasks: Client support, Concept design, Video editing, Policies and processes\n"
        "Operations: Inspects features, pick, shipping, Mechanical repairs, Network Administrator\n\n"
        "EXPERIENCE\n"
        "Senior Solutions Architect, Acme Corp, 2020 - Present\n"
        "• Provided client support and architected scalable cloud infrastructure.\n"
        "• Maintained documentation and backup servers across regions.\n"
    )

    # 1. Fallback extraction path
    fallback_res = analyze_resume(text)
    fb_direct = fallback_res["direct_skills"]

    # Genuine technical skills preserved
    assert "Python" in fb_direct
    assert "Docker" in fb_direct
    assert "PostgreSQL" in fb_direct
    assert "Backup Exec" in fb_direct

    # Non-skills excluded from fallback
    excluded_terms = [
        "Architect", "Administrator", "Network Administrator",
        "Client", "clients", "support", "Concept", "Video",
        "Policies", "processes", "features", "Inspects",
        "pick", "shipping", "Mechanical", "documentation", "servers",
    ]
    for term in excluded_terms:
        assert term not in fb_direct, f"'{term}' should not be in direct_skills (fallback)"

    # 2. Groq extraction path with noisy extracted direct_skills
    sections = parse_resume_sections(text)
    noisy_groq_direct = [
        "Python", "Docker", "PostgreSQL", "Backup Exec",
        "Architect", "Administrator", "Client", "clients",
        "support", "Concept", "Video", "Policies", "processes",
        "features", "Inspects", "pick", "shipping", "Mechanical",
        "documentation", "servers", "backup",
    ]
    groq_output = GroqResumeExtraction(
        direct_skills=noisy_groq_direct,
        projects=[],
    )
    groq_res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    gr_direct = groq_res["direct_skills"]

    # Genuine technical skills in the Skills section are retained.
    for skill in ["Python", "Docker", "PostgreSQL", "Backup Exec"]:
        assert skill in gr_direct

    # Noisy non-skills filtered out
    for term in excluded_terms:
        assert term not in gr_direct, f"'{term}' should not be in direct_skills (groq)"


def test_valid_uncommon_and_unseen_technical_skills_preserved():
    """Valid uncommon or previously unseen technical skills are preserved across both paths."""
    from services.resume_extractor import analyze_resume, parse_resume_sections
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction

    text = (
        "SKILLS\n"
        "BACnet, Tridium Niagara, Zig, Mojo, Solidity, Elixir, Pulumi, ChromaDB, FAISS, Playwright\n\n"
        "EXPERIENCE\n"
        "Automation Specialist, IoT Systems, 2021 - 2023\n"
        "• Programmed building automation controllers.\n"
    )

    # 1. Fallback extraction path
    fb_res = analyze_resume(text)
    fb_direct = fb_res["direct_skills"]
    for tech in ["BACnet", "Tridium Niagara", "Solidity", "Elixir", "Pulumi", "ChromaDB", "FAISS", "Playwright"]:
        assert tech in fb_direct, f"Uncommon tech '{tech}' should be preserved in fallback"

    # 2. Groq extraction path
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["BACnet", "Tridium Niagara", "Zig", "Mojo", "Solidity", "Elixir", "Pulumi", "ChromaDB", "FAISS", "Playwright"],
        projects=[],
    )
    groq_res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    gr_direct = groq_res["direct_skills"]
    for tech in ["BACnet", "Tridium Niagara", "Zig", "Mojo", "Solidity", "Elixir", "Pulumi", "ChromaDB", "FAISS", "Playwright"]:
        assert tech in gr_direct


def test_duplicate_plural_acronym_and_subsumption_normalization():
    """Verify singular/plural normalization, acronym deduplication, and generic word subsumption."""
    from services.resume_extractor import _dedupe_skills, _skill_canonical_key

    # 1. Singular/Plural deduplication: switch vs switches, client vs clients, policy vs policies
    raw_pairs = ["switch", "switches", "client", "clients", "policy", "policies"]
    deduped_pairs = _dedupe_skills(raw_pairs)
    assert len([s for s in deduped_pairs if s.lower() in ("switch", "switches")]) == 1
    assert len([s for s in deduped_pairs if s.lower() in ("client", "clients")]) == 1
    assert len([s for s in deduped_pairs if s.lower() in ("policy", "policies")]) == 1

    # 2. Acronym deduplication: Visual Basic Script alongside VBS
    vbs_items = ["Visual Basic Script", "VBS", "Python"]
    deduped_vbs = _dedupe_skills(vbs_items)
    assert len([s for s in deduped_vbs if "visual basic" in s.lower() or s.lower() == "vbs"]) == 1
    assert "Python" in deduped_vbs

    # 3. Subsumption of standalone generic component words when qualified tool is present
    backup_items = ["Backup Exec", "backup", "Docker"]
    deduped_backup = _dedupe_skills(backup_items)
    assert "Backup Exec" in deduped_backup
    assert "backup" not in deduped_backup
    assert "Docker" in deduped_backup

    # 4. Distinct technologies must remain distinct
    assert _skill_canonical_key("Java") != _skill_canonical_key("JavaScript")
    assert _skill_canonical_key("HTML") != _skill_canonical_key("HTML5")
    assert _skill_canonical_key("CSS") != _skill_canonical_key("CSS3")
    assert _skill_canonical_key("C") != _skill_canonical_key("C++")
    assert _skill_canonical_key("C++") != _skill_canonical_key("C#")
    assert _skill_canonical_key("Node.js") != _skill_canonical_key("Express.js")


def test_skills_section_and_experience_noise_are_separated():
    """Earlier pipeline keeps declared skills while rejecting noisy experience phrases."""
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction

    text = (
        "SKILLS\n"
        "Python, SQL, Redis\n\n"
        "EXPERIENCE\n"
        "Systems Engineer, Cloud Networks, 2021 - Present\n"
        "• Architected distributed services and managed client escalation support.\n"
        "• Configured network switches, wrote documentation, and implemented backup policies.\n"
    )
    sections = parse_resume_sections(text)

    # Groq hallucinates/scavenges words from experience into direct_skills
    groq_output = GroqResumeExtraction(
        direct_skills=["Python", "SQL", "Redis", "Architect", "client support", "switches", "documentation", "backup policies"],
        projects=[],
    )
    analysis = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    direct = analysis["direct_skills"]

    assert {"Python", "SQL", "Redis"} <= set(direct)

    # Experience-only words and duties excluded from direct_skills
    for non_direct in ["Architect", "client support", "switches", "documentation", "backup policies"]:
        assert non_direct not in direct


def test_fallback_prose_responsibilities_not_split_into_skills():
    """Fallback extractor does not split narrative responsibility prose into individual word skills."""
    from services.resume_extractor import analyze_resume

    text = (
        "CORE COMPETENCIES\n"
        "Responsible for client support, creating technical documentation, and maintaining backup policies using Python and Docker.\n"
        "Inspects features, pick, shipping, and mechanical parts.\n\n"
        "EXPERIENCE\n"
        "Operations Specialist, Apex Logistics, 2021 - Present\n"
        "• Coordinated daily facility operations.\n"
    )
    analysis = analyze_resume(text)
    direct = analysis["direct_skills"]

    # Valid technologies embedded in prose are extracted
    assert "Python" in direct
    assert "Docker" in direct

    # Prose verbs and sentence fragments are not extracted as skills
    for fragment in ["Responsible for client support", "client support", "creating technical documentation",
                     "maintaining backup policies", "Inspects features", "pick", "shipping", "mechanical parts"]:
        assert fragment not in direct


def test_experience_only_technologies_extracted_when_skills_section_present():
    """Concrete technologies mentioned only in experience are extracted into direct_skills even when Skills section exists."""
    from services.resume_extractor import analyze_resume

    text = (
        "EDUCATION\n"
        "B.Tech in Computer Science, State University, 2020\n\n"
        "SKILLS\n"
        "Java, Python, SQL\n\n"
        "EXPERIENCE\n"
        "DevOps Engineer, Cloud Systems, 2021 - Present\n"
        "• Configured Docker containers and deployed microservices.\n"
        "• Administered Active Directory and network access.\n"
        "• Developed REST APIs using Java.\n"
    )
    res = analyze_resume(text)
    direct = res["direct_skills"]
    assert "Java" in direct
    assert "Python" in direct
    assert "SQL" in direct
    assert "Docker" in direct
    assert "Active Directory" in direct
    assert any("REST" in s for s in direct)
    # Ensure job titles, employer names, and action phrases are not extracted as skills
    for non_skill in ["DevOps Engineer", "Cloud Systems", "Configured Docker", "Administered Active Directory", "network access"]:
        assert non_skill not in direct


def test_experience_only_technologies_extracted_when_no_skills_section():
    """Concrete technologies in experience descriptions are extracted into direct_skills when no Skills section exists."""
    from services.resume_extractor import analyze_resume

    text = (
        "EDUCATION\n"
        "B.Tech in Computer Science, State University, 2020\n\n"
        "EXPERIENCE\n"
        "Software Engineer, Tech Corp, 2020 - 2023\n"
        "• Built data ingestion pipelines using Apache Kafka and PostgreSQL.\n"
        "• Automated deployments with Terraform on AWS.\n"
    )
    res = analyze_resume(text)
    direct = res["direct_skills"]
    assert "PostgreSQL" in direct
    assert "Terraform" in direct
    assert "AWS" in direct
    assert any("Kafka" in s for s in direct)
    # Ensure company name and job title are not extracted as skills
    assert "Tech Corp" not in direct
    assert "Software Engineer" not in direct


def test_mixed_technical_and_non_technical_duties_isolated():
    """In mixed operations and tech responsibilities, non-technical duties and generic workplace objects are excluded."""
    from services.resume_extractor import analyze_resume

    text = (
        "EDUCATION\n"
        "B.Tech in Computer Science, State University, 2020\n\n"
        "CORE COMPETENCIES\n"
        "Responsible for client support, creating technical documentation, and maintaining backup policies using Python and Docker.\n"
        "Inspects features, pick, shipping, and mechanical parts.\n"
    )
    res = analyze_resume(text)
    direct = res["direct_skills"]
    assert "Python" in direct
    assert "Docker" in direct
    for noise in ["client support", "shipping", "mechanical parts", "Inspects features", "pick"]:
        assert noise not in direct


def test_unseen_technologies_preserved_in_validated_groq_upload(monkeypatch):
    """Unfamiliar concise skills still reach the API through Groq validation."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    text = (
        "Synthetic Candidate\n\n"
        "EDUCATION\n"
        "B.Tech in Computer Science, State University, 2020\n\n"
        "SKILLS\n"
        "BACnet, Tridium Niagara, Pulumi, Mojo\n\n"
        "EXPERIENCE\n"
        "Systems Integrator, 2022 - Present\n"
        "• Configured automation protocols.\n"
    ).encode("utf-8")
    skills = ["BACnet", "Tridium Niagara", "Pulumi", "Mojo"]
    groq_payload = {"direct_skills": skills, "projects": []}

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "unfamiliar_skills.txt", "text/plain")},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["success"] is True
    assert result["extraction_source"] == "groq"
    assert result["direct_skills"] == skills


def test_project_skill_isolation_preserved():
    """Technologies demonstrated in one project do not leak into another project."""
    from services.resume_extractor import analyze_resume

    text = (
        "EDUCATION\n"
        "B.Tech in Computer Science, State University, 2020\n\n"
        "PROJECTS\n"
        "Project Alpha\n"
        "Technologies: React, Node.js\n"
        "Built front-end portal.\n\n"
        "Project Beta\n"
        "Technologies: Python, PyTorch\n"
        "Trained neural network.\n"
    )
    res = analyze_resume(text)
    proj_a_techs = res["projects"][0]["technologies"]
    proj_b_techs = res["projects"][1]["technologies"]
    assert "React" in proj_a_techs and "PyTorch" not in proj_a_techs
    assert "PyTorch" in proj_b_techs and "React" not in proj_b_techs


def test_groq_chunking_merge_preserves_skills_and_projects():
    """Section-aware chunk extractions are merged without losing direct skills or projects."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedProject,
        ExtractedSkillRecord,
        _merge_groq_extractions,
    )

    e1 = GroqResumeExtraction(
        candidate_category="Experienced",
        graduation_year=2021,
        direct_skills=["Python", "Docker"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Python", source_section="experience", evidence="Developed services in Python"),
            ExtractedSkillRecord(skill_name="Docker", source_section="experience", evidence="Configured Docker containers"),
        ],
        projects=[
            ExtractedProject(
                project_name="Service Mesh",
                description="Built service mesh with Envoy and Go.",
                technologies=["Envoy", "Go"],
            )
        ],
    )
    e2 = GroqResumeExtraction(
        candidate_category="Needs Review",
        graduation_year=None,
        direct_skills=["Kubernetes", "PostgreSQL"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Kubernetes", source_section="skills", evidence="Kubernetes cluster management"),
            ExtractedSkillRecord(skill_name="PostgreSQL", source_section="skills", evidence="PostgreSQL"),
        ],
        projects=[
            ExtractedProject(
                project_name="Data Store",
                description="Managed PostgreSQL instances.",
                technologies=["PostgreSQL"],
            )
        ],
    )

    merged = _merge_groq_extractions(e1, e2)
    assert merged.candidate_category == "Experienced"
    assert merged.graduation_year == 2021
    assert set(merged.direct_skills) == {"Python", "Docker", "Kubernetes", "PostgreSQL"}
    p_names = [p.project_name for p in merged.projects]
    assert "Service Mesh" in p_names
    assert "Data Store" in p_names


def test_missing_skills_section_extracts_from_experience_and_summary():
    """Resumes lacking a Skills section still extract concrete competencies from summary and experience."""
    from services.resume_extractor import analyze_resume

    text = (
        "PROFESSIONAL SUMMARY\n"
        "Full-stack engineer with expertise in React, TypeScript, and GraphQL.\n\n"
        "PROFESSIONAL EXPERIENCE\n"
        "Lead Infrastructure Engineer | CloudCorp | 2021 - Present\n"
        "- Configured Docker containers and automated Kubernetes deployments.\n"
        "- Administered Active Directory across enterprise domains.\n"
        "- Developed REST APIs using Java and Spring Boot.\n"
    )
    result = analyze_resume(text)
    direct = result["direct_skills"]
    assert "Docker" in direct
    assert "Active Directory" in direct
    assert "REST" in direct or "REST APIs" in direct
    assert "Java" in direct
    assert "React" in direct
    assert "TypeScript" in direct


def test_multiword_skills_and_prepositional_isolation():
    """Multi-word technologies with connectors are extracted while prepositional deployment phrases are isolated."""
    from services.resume_extractor import analyze_resume

    text = (
        "SKILLS\n"
        "Ruby on Rails, PostgreSQL, Docker\n\n"
        "EXPERIENCE\n"
        "DevOps Engineer | InfraTech | 2022 - Present\n"
        "- Automated deployments with Terraform on AWS.\n"
        "- Maintained legacy applications built on Ruby on Rails.\n"
    )
    result = analyze_resume(text)
    direct = result["direct_skills"]
    assert "Ruby on Rails" in direct
    assert "Terraform" in direct
    assert "AWS" in direct
    # Ensure prepositional phrase 'Terraform on AWS' did not become a single spurious skill
    assert "Terraform on AWS" not in direct


def test_groq_partial_projects_reconciles_with_local_projects():
    """When Groq returns partial projects, local projects are retained without technology leakage."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedProject
    from services.resume_extractor import parse_resume_sections

    text = (
        "PROJECTS\n"
        "Distributed Cache Engine\n"
        "Technologies: Redis, Go\n"
        "Built distributed in-memory cache system.\n\n"
        "Auth Gateway\n"
        "Technologies: Python, OAuth\n"
        "Implemented token-based authentication service.\n"
    )
    sections = parse_resume_sections(text)
    # Groq only extracted the first project
    groq_output = GroqResumeExtraction(
        direct_skills=["Redis", "Go", "Python", "OAuth"],
        projects=[
            ExtractedProject(
                project_name="Distributed Cache Engine",
                description="Built distributed in-memory cache system.",
                technologies=["Redis", "Go"],
            )
        ],
    )
    analysis = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    p_names = [p["project_name"] for p in analysis["projects"]]
    assert "Distributed Cache Engine" in p_names
    assert "Auth Gateway" in p_names

    p_map = {p["project_name"]: p for p in analysis["projects"]}
    assert "Redis" in p_map["Distributed Cache Engine"]["technologies"]
    assert "OAuth" not in p_map["Distributed Cache Engine"]["technologies"]
    assert "OAuth" in p_map["Auth Gateway"]["technologies"]
    assert "Redis" not in p_map["Auth Gateway"]["technologies"]


def test_skills_section_membership_accepts_concise_skill_evidence():
    """A concise skill explicitly listed in the Skills section is accepted."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "SKILLS\n"
        "Python\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Python"],
        direct_skill_records=[
            ExtractedSkillRecord(
                skill_name="Python",
                evidence="Python",
                source_section="skills",
            ),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert res["direct_skills"] == ["Python"]


def test_experience_unfamiliar_technology_with_semantic_evidence_accepted():
    """Unfamiliar technologies in experience prose are accepted when grounded semantic evidence is provided."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Systems Engineer | CloudCorp | 2021 - Present\n"
        "• Automated cloud infrastructure using Pulumi across hybrid environments.\n"
        "• Configured BACnet controllers for building automation systems.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Pulumi", "BACnet"],
        direct_skill_records=[
            ExtractedSkillRecord(
                skill_name="Pulumi",
                evidence="Automated cloud infrastructure using Pulumi across hybrid environments.",
                source_section="experience",
            ),
            ExtractedSkillRecord(
                skill_name="BACnet",
                evidence="Configured BACnet controllers for building automation systems.",
                source_section="experience",
            ),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "Pulumi" in res["direct_skills"]
    assert "BACnet" in res["direct_skills"]


def test_generic_heading_and_job_title_rejected_despite_appearing_in_resume():
    """Generic section headings and job titles are rejected as skills even when appearing verbatim."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "PROFESSIONAL SUMMARY\n"
        "Experienced software developer.\n\n"
        "EXPERIENCE\n"
        "Senior Software Engineer | TechCorp | 2020 - Present\n"
        "Led engineering team.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Professional Summary", "Senior Software Engineer"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Professional Summary", evidence="PROFESSIONAL SUMMARY", source_section="header"),
            ExtractedSkillRecord(skill_name="Senior Software Engineer", evidence="Senior Software Engineer | TechCorp", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "Professional Summary" not in res["direct_skills"]
    assert "Senior Software Engineer" not in res["direct_skills"]


def test_multiword_duty_phrase_rejected_even_though_verbatim():
    """Multi-word responsibility/duty phrases are rejected even when appearing verbatim in text."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Operations Specialist | LogisticsCorp | 2021 - Present\n"
        "• Managed daily shipments of mechanical parts across state lines.\n"
        "• Responsible for client support and incident resolution.\n"
        "• Inspected systems for manufacturing compliance.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["managed daily shipments", "responsible for client support", "inspected systems"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="managed daily shipments", evidence="Managed daily shipments of mechanical parts", source_section="experience"),
            ExtractedSkillRecord(skill_name="responsible for client support", evidence="Responsible for client support", source_section="experience"),
            ExtractedSkillRecord(skill_name="inspected systems", evidence="Inspected systems for manufacturing compliance", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "managed daily shipments" not in res["direct_skills"]
    assert "responsible for client support" not in res["direct_skills"]
    assert "inspected systems" not in res["direct_skills"]


def test_skill_with_missing_evidence_rejected_without_grounding_bypass():
    """Skills outside skills section with missing evidence are rejected and cannot bypass validation via simple text grounding."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Community Coordinator | OpenTech | 2021 - Present\n"
        "Attended local meetup discussing Mojo and Pulumi in 2021.\n"
    )
    sections = parse_resume_sections(text)
    # Groq extracts Mojo without providing evidence snippet
    groq_output = GroqResumeExtraction(
        direct_skills=["Mojo"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Mojo", evidence="", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "Mojo" not in res["direct_skills"]


def test_duplicate_skill_records_weak_and_valid_evidence_preserved_and_accepted():
    """Duplicate skill records preserve all evidence snippets; valid evidence is not overwritten by weak evidence."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "DevOps Engineer | CloudOps | 2022 - Present\n"
        "Configured Docker containers for microservices architecture.\n"
    )
    sections = parse_resume_sections(text)
    # Record 1 has empty evidence, Record 2 has valid semantic evidence
    groq_output = GroqResumeExtraction(
        direct_skills=["Docker"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Docker", evidence="", source_section="experience"),
            ExtractedSkillRecord(
                skill_name="Docker",
                evidence="Configured Docker containers for microservices architecture.",
                source_section="experience",
            ),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "Docker" in res["direct_skills"]


def test_skills_section_and_experience_skills_are_deduplicated():
    """Skills-section entries and grounded experience skills are returned once each."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "SKILLS\n"
        "Java, Python, SQL\n\n"
        "EXPERIENCE\n"
        "Backend Developer | 2021 - Present\n"
        "Developed REST APIs using Java and Spring Boot.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Java", "Python", "SQL", "Java"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Java", evidence="Java", source_section="skills"),
            ExtractedSkillRecord(skill_name="Java", evidence="Developed REST APIs using Java and Spring Boot.", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert res["direct_skills"].count("Java") == 1
    assert {"Java", "Python", "SQL", "REST", "Spring Boot"} <= set(res["direct_skills"])


def test_verbatim_duty_phrase_with_unseen_action_verbs_rejected():
    """Multi-word duty phrases starting with unseen action verbs are rejected even when matching verbatim."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Technician | FacilityOps | 2021 - Present\n"
        "• Installed security cameras across three campuses.\n"
        "• Calibrated optical sensors for high-speed assembly line.\n"
        "• Assembled electronic components according to schematics.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["installed security cameras", "calibrated optical sensors", "assembled electronic components"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="installed security cameras", evidence="Installed security cameras across three campuses", source_section="experience"),
            ExtractedSkillRecord(skill_name="calibrated optical sensors", evidence="Calibrated optical sensors for high-speed assembly line", source_section="experience"),
            ExtractedSkillRecord(skill_name="assembled electronic components", evidence="Assembled electronic components according to schematics", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "installed security cameras" not in res["direct_skills"]
    assert "calibrated optical sensors" not in res["direct_skills"]
    assert "assembled electronic components" not in res["direct_skills"]


def test_valid_technical_skill_with_plural_wording_accepted():
    """Valid technical skills with plural/singular variations are accepted via boundary-aware matching."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Backend Engineer | CloudCorp | 2022 - Present\n"
        "Developed REST API endpoints and architected microservice communication.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["REST APIs", "Microservices"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="REST APIs", evidence="Developed REST API endpoints and architected microservice communication", source_section="experience"),
            ExtractedSkillRecord(skill_name="Microservices", evidence="architected microservice communication", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "REST" in res["direct_skills"] or "REST APIs" in res["direct_skills"]
    assert "Microservices" in res["direct_skills"]


def test_skill_substring_of_different_listed_skill_rejected():
    """A skill candidate that is only a substring of a different listed skill is rejected by boundary checking."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "SKILLS\n"
        "JavaScript, PostgreSQL, React\n\n"
        "EXPERIENCE\n"
        "Web Developer | 2021 - Present\n"
        "Built responsive interfaces using modern frameworks.\n"
    )
    sections = parse_resume_sections(text)
    # Groq attempts to claim Java and Post because they are substrings of JavaScript and PostgreSQL
    groq_output = GroqResumeExtraction(
        direct_skills=["Java", "Post"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Java", evidence="JavaScript", source_section="skills"),
            ExtractedSkillRecord(skill_name="Post", evidence="PostgreSQL", source_section="skills"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    # Java and Post are not standalone tokens in the resume text
    assert "Java" not in res["direct_skills"]
    assert "Post" not in res["direct_skills"]


def test_unfamiliar_skills_with_grounded_semantic_evidence_remain_accepted():
    """Unfamiliar technologies demonstrated in experience prose with semantic evidence remain accepted."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Infrastructure Engineer | AutomateCorp | 2021 - Present\n"
        "Provisioned infrastructure using Pulumi and configured BACnet building controllers.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Pulumi", "BACnet"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Pulumi", evidence="Provisioned infrastructure using Pulumi", source_section="experience"),
            ExtractedSkillRecord(skill_name="BACnet", evidence="configured BACnet building controllers", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "Pulumi" in res["direct_skills"]
    assert "BACnet" in res["direct_skills"]


def test_valid_competencies_beginning_with_ed_or_ing_words_accepted():
    """Valid open-vocabulary competencies beginning with participial adjectives are accepted without suffix rejection."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Systems Software Engineer | EmbeddedCorp | 2021 - Present\n"
        "• Developed kernel drivers using Embedded Linux on ARM architecture.\n"
        "• Architected microservice telemetry using Distributed Tracing with Jaeger.\n"
        "• Implemented real-time aggregation using Structured Streaming with Apache Spark.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Embedded Linux", "Distributed Tracing", "Structured Streaming"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Embedded Linux", evidence="Developed kernel drivers using Embedded Linux on ARM architecture", source_section="experience"),
            ExtractedSkillRecord(skill_name="Distributed Tracing", evidence="Architected microservice telemetry using Distributed Tracing with Jaeger", source_section="experience"),
            ExtractedSkillRecord(skill_name="Structured Streaming", evidence="Implemented real-time aggregation using Structured Streaming with Apache Spark", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "Embedded Linux" in res["direct_skills"]
    assert "Distributed Tracing" in res["direct_skills"]
    assert "Structured Streaming" in res["direct_skills"]


def test_duty_action_clauses_rejected_contextually_without_fixed_verb_list():
    """Duty and action clauses opening an experience bullet are rejected contextually without a fixed verb list."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Field Specialist | InfraCorp | 2020 - Present\n"
        "• Inspected manufacturing hardware across campuses for safety compliance.\n"
        "• Calibrated laboratory instruments according to protocol.\n"
        "• Assembled physical components under strict deadlines.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=[
            "inspected manufacturing hardware",
            "calibrated laboratory instruments",
            "assembled physical components",
        ],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="inspected manufacturing hardware", evidence="Inspected manufacturing hardware across campuses for safety compliance", source_section="experience"),
            ExtractedSkillRecord(skill_name="calibrated laboratory instruments", evidence="Calibrated laboratory instruments according to protocol", source_section="experience"),
            ExtractedSkillRecord(skill_name="assembled physical components", evidence="Assembled physical components under strict deadlines", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "inspected manufacturing hardware" not in res["direct_skills"]
    assert "calibrated laboratory instruments" not in res["direct_skills"]
    assert "assembled physical components" not in res["direct_skills"]


def test_candidate_with_out_of_order_tokens_in_evidence_rejected():
    """Candidate phrases whose constituent tokens appear separately and out of order in evidence are rejected."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Security Coordinator | FacilitiesCorp | 2021 - Present\n"
        "• Maintained physical security of the internal network cameras.\n"
        "• Observed that the Apache web server experienced a short spark during electrical surge.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Network Security", "Apache Spark"],
        direct_skill_records=[
            # 'network' and 'security' appear in evidence, but separated and in reverse order ('security of the internal network')
            ExtractedSkillRecord(skill_name="Network Security", evidence="Maintained physical security of the internal network cameras", source_section="experience"),
            # 'apache' and 'spark' appear in evidence, but separated by unrelated narrative ('Apache web server experienced a short spark')
            ExtractedSkillRecord(skill_name="Apache Spark", evidence="Apache web server experienced a short spark during electrical surge", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "Network Security" not in res["direct_skills"]
    assert "Apache Spark" not in res["direct_skills"]


def test_acronym_evidence_conservative_validation():
    """Valid uppercase acronyms are accepted while false matches on lowercase pronouns/stop words are rejected."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Data Engineer | AnalyticsCorp | 2022 - Present\n"
        "• Trained NLP models on customer support conversations.\n"
        "• Built backend service and deployed it to production servers.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Natural Language Processing", "Information Technology"],
        direct_skill_records=[
            # Valid acronym NLP appears in evidence
            ExtractedSkillRecord(skill_name="Natural Language Processing", evidence="Trained NLP models on customer support conversations", source_section="experience"),
            # Information Technology (acronym 'it') should NOT match lowercase pronoun 'it' in evidence
            ExtractedSkillRecord(skill_name="Information Technology", evidence="Built backend service and deployed it to production servers", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    assert "Natural Language Processing (NLP)" in res["direct_skills"] or "Natural Language Processing" in res["direct_skills"]
    assert "Information Technology" not in res["direct_skills"]


def test_punctuation_heavy_technical_names_grounding_and_isolation():
    """Punctuation-heavy names (C++, C#, .NET, Node.js) are accepted when present and substrings (C, NET, Node) are isolated."""
    from services.groq_resume_extractor import _build_analysis_from_groq, GroqResumeExtraction, ExtractedSkillRecord
    from services.resume_extractor import parse_resume_sections

    text = (
        "SKILLS\n"
        "C++, C#, .NET, Node.js, Python\n\n"
        "EXPERIENCE\n"
        "Senior Software Engineer | PolyglotCorp | 2021 - Present\n"
        "• Developed high-performance services in C++ and C#.\n"
        "• Built microservices using .NET runtime.\n"
        "• Deployed real-time backends with Node.js.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["C++", "C#", ".NET", "Node.js", "C", "NET", "Node"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="C++", evidence="Developed high-performance services in C++ and C#", source_section="experience"),
            ExtractedSkillRecord(skill_name="C#", evidence="Developed high-performance services in C++ and C#", source_section="experience"),
            ExtractedSkillRecord(skill_name=".NET", evidence="Built microservices using .NET runtime", source_section="experience"),
            ExtractedSkillRecord(skill_name="Node.js", evidence="Deployed real-time backends with Node.js", source_section="experience"),
            ExtractedSkillRecord(skill_name="C", evidence="C++", source_section="skills"),
            ExtractedSkillRecord(skill_name="NET", evidence=".NET", source_section="skills"),
            ExtractedSkillRecord(skill_name="Node", evidence="Node.js", source_section="skills"),
        ],
    )
    res = _build_analysis_from_groq(groq_output, text=text, sections=sections)
    # Full punctuation-heavy skills must be extracted
    assert "C++" in res["direct_skills"]
    assert "C#" in res["direct_skills"]
    assert ".NET" in res["direct_skills"]
    assert "Node.js" in res["direct_skills"]
    # Substring fragments (C, NET, Node) must NOT be extracted when only C++, .NET, and Node.js exist in the resume
    assert "C" not in res["direct_skills"]
    assert "NET" not in res["direct_skills"]
    assert "Node" not in res["direct_skills"]
def test_multi_word_punctuation_heavy_skills_semantic_validation():
    """Multi-word punctuation-heavy skills (.NET Framework, C++ Programming, Embedded C++, Node.js Development) match evidence."""
    from services.groq_resume_extractor import _is_skill_semantically_supported

    cases = [
        ("C++ Programming", "Experience with C++ Programming language.", True),
        ("C# Development", "Hands-on C# Development experience.", True),
        (".NET Framework", "Built enterprise backend using .NET Framework 4.8.", True),
        ("Embedded C++", "Worked with Embedded C++ daily on microcontrollers.", True),
        ("Embedded C#", "Worked with Embedded C# daily in embedded systems.", True),
        ("Node.js Development", "Led Node.js Development for backend services.", True),
        # Boundary protection: substring tokens must not match
        ("C", "Experience with C++ Programming language.", False),
        ("NET", "Built enterprise backend using .NET Framework 4.8.", False),
        ("Node", "Led Node.js Development for backend services.", False),
    ]
    for skill, evidence, expected in cases:
        assert _is_skill_semantically_supported(skill, evidence) is expected, f"Failed for {skill} in {evidence}"


def test_contextual_action_clause_and_competency_distinction():
    """Contextual check distinguishes genuine competencies from action-duty phrases in bullet openings."""
    from services.resume_extractor import _is_valid_technical_skill

    # 1. Genuine competency beginning an experience bullet without a colon
    sec1 = {"experience": ["• Distributed Systems architecture was modernized across cloud regions."]}
    txt1 = "• Distributed Systems architecture was modernized across cloud regions."
    assert _is_valid_technical_skill("Distributed Systems", resume_text=txt1, sections=sec1) is True

    # 2. Competency in Skills section AND beginning an experience bullet
    sec2 = {
        "skills": ["Machine Learning", "Python"],
        "experience": ["• Machine Learning algorithms were deployed to predict customer churn."],
    }
    txt2 = "Skills: Machine Learning, Python\n• Machine Learning algorithms were deployed to predict customer churn."
    assert _is_valid_technical_skill("Machine Learning", resume_text=txt2, sections=sec2) is True

    # 3. Unfamiliar action-duty phrase beginning an experience bullet that should still be rejected
    sec3 = {"experience": ["• Calibrated precision sensors across automated production lines."]}
    txt3 = "• Calibrated precision sensors across automated production lines."
    assert _is_valid_technical_skill("Calibrated precision sensors", resume_text=txt3, sections=sec3) is False

    # 4. Another unfamiliar action-duty phrase beginning an experience bullet
    sec4 = {"experience": ["• Assembled circuit boards for avionics testing."]}
    txt4 = "• Assembled circuit boards for avionics testing."
    assert _is_valid_technical_skill("Assembled circuit boards", resume_text=txt4, sections=sec4) is False


def test_groq_upload_uses_direct_skills_from_the_skills_section(monkeypatch):
    """The API returns primary-extraction skills listed in the Skills section."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    groq_payload = {
        "candidate_category": "Fresher",
        "direct_skills": ["Python"],
        "projects": [],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    text = (
        "SKILLS\n"
        "Python\n\n"
        "EDUCATION\n"
        "B.Sc. Computer Science, State University, 2020\n\n"
        "EXPERIENCE\n"
        "Operations Coordinator | 2021 - Present\n"
        "Handled routine office workflows.\n"
    ).encode("utf-8")
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "groq_location_skill.txt", "text/plain")},
    )
    assert response.status_code == 200
    result = response.json()

    assert result["extraction_source"] == "groq"
    assert result["direct_skills"] == ["Python"]


def test_groq_diagnostics_are_structured_and_privacy_safe(monkeypatch, caplog):
    monkeypatch.setenv("GROQ_API_KEY", "s4-test-secret-never-log")
    evidence = "Instrumented telemetry with OpenTelemetry Collector."
    resume_marker = "PRIVATE_RESUME_MARKER_S4"
    groq_payload = {
        "candidate_category": "Experienced",
        "direct_skills": ["OpenTelemetry Collector"],
        "projects": [],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    text = (
        f"{resume_marker}\n"
        "SKILLS\n"
        "OpenTelemetry Collector\n\n"
        "EXPERIENCE\n"
        "Platform Engineer | Confidential Example | 2022 - Present\n"
        f"• {evidence}\n"
    ).encode("utf-8")

    with caplog.at_level("INFO", logger="services.groq_resume_extractor"):
        response = client.post(
            "/interview/upload-resume",
            files={"file": make_file(text, "diagnostic_privacy.txt", "text/plain")},
        )

    assert response.status_code == 200
    result = response.json()
    assert result["extraction_source"] == "groq"
    assert result["direct_skills"] == ["OpenTelemetry Collector"]
    diagnostic_logs = "\n".join(
        record.getMessage()
        for record in caplog.records
        if "groq_diagnostic" in record.getMessage()
    )
    assert "stage=primary_extraction outcome=success" in diagnostic_logs
    assert "http_status=200" in diagnostic_logs
    assert "response_parsed=true" in diagnostic_logs
    assert "stage=skills_validation" not in diagnostic_logs
    for private_value in (
        "s4-test-secret-never-log",
        resume_marker,
        "OpenTelemetry Collector",
        evidence,
        "Confidential Example",
    ):
        assert private_value not in diagnostic_logs


def test_groq_upload_without_skills_uses_only_primary_extraction(monkeypatch, caplog):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    groq_payload = {"candidate_category": "Fresher", "direct_skills": [], "projects": []}
    request_count = 0

    async def fake_post(self, url, headers=None, **kwargs):
        nonlocal request_count
        request_count += 1
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    text = (
        "EDUCATION\n"
        "B.Sc. History, Example University, 2021\n\n"
        "EXPERIENCE\n"
        "Operations Coordinator | Example Systems | 2022 - Present\n"
        "Handled routine office workflows.\n"
    ).encode("utf-8")

    with caplog.at_level("INFO", logger="services.groq_resume_extractor"):
        response = client.post(
            "/interview/upload-resume",
            files={"file": make_file(text, "no_skill_candidates.txt", "text/plain")},
        )

    assert response.status_code == 200
    result = response.json()
    assert result["extraction_source"] == "groq"
    assert result["direct_skills"] == []
    assert request_count == 1
    assert "stage=primary_extraction outcome=success" in caplog.text
    assert "stage=skills_validation" not in caplog.text


def test_groq_fallback_diagnostic_keeps_http_status_after_analysis_failure(monkeypatch, caplog):
    monkeypatch.setenv("GROQ_API_KEY", "s4-test-secret-never-log")
    groq_payload = {"candidate_category": "Fresher", "direct_skills": [], "projects": []}

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    def fail_analysis(*args, **kwargs):
        raise ValueError("private analysis detail")

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    monkeypatch.setattr(
        "services.groq_resume_extractor._build_analysis_from_groq",
        fail_analysis,
    )
    text = (
        "EDUCATION\n"
        "B.Sc. History, Example University, 2021\n\n"
        "EXPERIENCE\n"
        "Operations Coordinator | Example Systems | 2022 - Present\n"
        "Handled routine office workflows.\n"
    ).encode("utf-8")

    with caplog.at_level("WARNING", logger="services.groq_resume_extractor"):
        response = client.post(
            "/interview/upload-resume",
            files={"file": make_file(text, "analysis_failure.txt", "text/plain")},
        )

    assert response.status_code == 200
    result = response.json()
    assert result["extraction_source"] == "fallback"
    assert (
        "stage=analysis_assembly outcome=fallback request_success=true "
        "http_status=200 exception_class=ValueError failure_category=invalid_response "
        "finish_reason=stop response_parsed=true"
    ) in caplog.text
    assert "s4-test-secret-never-log" not in caplog.text
    assert "private analysis detail" not in caplog.text
    assert "Operations Coordinator" not in caplog.text


def test_groq_rejects_responsibility_fragment_as_a_skill():
    """A resume responsibility is not a skill even when Groq returns the whole phrase as a candidate."""
    from services.groq_resume_extractor import (
        _build_analysis_from_groq,
        ExtractedSkillRecord,
        GroqResumeExtraction,
    )
    from services.resume_extractor import parse_resume_sections

    text = (
        "EXPERIENCE\n"
        "Operations Specialist | 2021 - Present\n"
        "• Negotiated vendor contracts across regional offices.\n"
    )
    evidence = "Negotiated vendor contracts across regional offices."
    sections = parse_resume_sections(text)
    result = _build_analysis_from_groq(
        GroqResumeExtraction(
            direct_skills=["Negotiated vendor contracts"],
            direct_skill_records=[
                ExtractedSkillRecord(
                    skill_name="Negotiated vendor contracts",
                    evidence=evidence,
                    source_section="experience",
                )
            ],
        ),
        text=text,
        sections=sections,
    )

    assert "Negotiated vendor contracts" not in result["direct_skills"]


def test_local_fallback_preserves_wrapped_multiword_skills():
    """The deterministic upload fallback should reconstruct skill phrases split across extracted lines."""
    text = (
        "SKILLS\n"
        "Distributed\n"
        "Tracing, Event\n"
        "Sourcing, Edge\n"
        "Computing\n\n"
        "EDUCATION\n"
        "B.Sc. Computer Science, State University, 2020\n\n"
        "EXPERIENCE\n"
        "Systems Engineer | 2021 - Present\n"
        "Maintained distributed systems.\n"
    ).encode("utf-8")
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "wrapped_skills.txt", "text/plain")},
    )
    assert response.status_code == 200
    result = response.json()

    assert result["extraction_source"] == "fallback"
    assert result["direct_skills"] == [
        "Distributed Tracing",
        "Event Sourcing",
        "Edge Computing",
    ]


def test_join_skill_lines_reconstructs_wrapped_comma_list():
    from services.resume_extractor import _join_skill_lines

    assert _join_skill_lines(
        ["Distributed", "Tracing, Event", "Sourcing, Edge", "Computing"]
    ) == ["Distributed Tracing, Event Sourcing, Edge Computing"]


def test_local_fallback_preserves_comma_separated_skills():
    text = (
        "EDUCATION\n"
        "B.Sc. Computer Science, State University, 2020\n\n"
        "SKILLS\n"
        "Python, PostgreSQL, Redis\n\n"
        "EXPERIENCE\n"
        "Systems Engineer | 2021 - Present\n"
        "Maintained distributed systems.\n"
    ).encode("utf-8")
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "comma_skills.txt", "text/plain")},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["extraction_source"] == "fallback"
    assert result["direct_skills"] == ["Python", "PostgreSQL", "Redis"]


def test_wrapped_skill_joining_stops_at_headings_and_responsibilities():
    from services.resume_extractor import _join_skill_lines

    assert _join_skill_lines(
        [
            "Distributed",
            "Tracing, Event",
            "EXPERIENCE",
            "Managed client projects and maintained service records.",
        ]
    ) == [
        "Distributed Tracing, Event",
        "EXPERIENCE",
        "Managed client projects and maintained service records.",
    ]


def test_unfamiliar_skill_is_accepted_when_original_resume_evidence_supports_it():
    """Open-vocabulary skills remain eligible when the original resume contains direct supporting evidence."""
    from services.groq_resume_extractor import (
        _build_analysis_from_groq,
        ExtractedSkillRecord,
        GroqResumeExtraction,
    )
    from services.resume_extractor import parse_resume_sections

    evidence = "Instrumented distributed services with OpenTelemetry Collector."
    text = (
        "EXPERIENCE\n"
        "Platform Engineer | 2022 - Present\n"
        f"• {evidence}\n"
    )
    sections = parse_resume_sections(text)
    result = _build_analysis_from_groq(
        GroqResumeExtraction(
            direct_skills=["OpenTelemetry Collector"],
            direct_skill_records=[
                ExtractedSkillRecord(
                    skill_name="OpenTelemetry Collector",
                    evidence=evidence,
                    source_section="experience",
                )
            ],
        ),
        text=text,
        sections=sections,
    )

    assert "OpenTelemetry Collector" in result["direct_skills"]


def test_skill_deduplication_keeps_distinct_multiword_concepts_separate():
    """Exact duplicates collapse without merging distinct concepts that share a word."""
    from services.resume_extractor import _dedupe_skills

    result = _dedupe_skills([
        "Event Sourcing",
        "Event Sourcing",
        "Event Streaming",
        "Data Analysis",
        "Data Analytics",
    ])

    assert result == [
        "Event Sourcing",
        "Event Streaming",
        "Data Analysis",
        "Data Analytics",
    ]


def test_unmatched_groq_project_skills_follow_earlier_assembly():
    """Earlier project assembly preserves Groq technologies when no local project matches."""
    from services.groq_resume_extractor import (
        _build_analysis_from_groq,
        ExtractedProject,
        GroqResumeExtraction,
    )
    from services.resume_extractor import parse_resume_sections

    text = (
        "PROJECTS\n"
        "Community Logistics Initiative\n"
        "Created a volunteer scheduling workflow for a local nonprofit.\n\n"
        "EDUCATION\n"
        "B.Sc. Computer Science, State University, 2020\n\n"
        "EXPERIENCE\n"
        "Operations Coordinator | 2021 - Present\n"
        "Handled routine office workflows.\n"
    )
    sections = parse_resume_sections(text)
    result = _build_analysis_from_groq(
        GroqResumeExtraction(
            projects=[
                ExtractedProject(
                    project_name="Recommendation Engine",
                    description="A recommendation service implemented with Python and PyTorch.",
                    technologies=["Python", "PyTorch"],
                )
            ]
        ),
        text=text,
        sections=sections,
    )

    assert result["project_skills"] == ["Python", "PyTorch"]


def test_project_skill_in_original_project_text_is_accepted():
    from services.groq_resume_extractor import (
        _build_analysis_from_groq,
        ExtractedProject,
        GroqResumeExtraction,
    )
    from services.resume_extractor import parse_resume_sections

    text = (
        "PROJECTS\n"
        "Observability Pipeline\n"
        "Technologies: OpenTelemetry Collector\n"
        "Instrumented distributed services to collect traces.\n"
    )
    sections = parse_resume_sections(text)
    result = _build_analysis_from_groq(
        GroqResumeExtraction(
            projects=[
                ExtractedProject(
                    project_name="Observability Pipeline",
                    description="Built an observability pipeline.",
                    technologies=["OpenTelemetry Collector"],
                )
            ]
        ),
        text=text,
        sections=sections,
    )

    assert result["project_skills"] == ["OpenTelemetry Collector"]


def test_matched_project_uses_earlier_generated_project_skill_grounding():
    from services.groq_resume_extractor import (
        _build_analysis_from_groq,
        ExtractedProject,
        GroqResumeExtraction,
    )
    from services.resume_extractor import parse_resume_sections

    text = (
        "PROJECTS\n"
        "Cache Pipeline\n"
        "Technologies: Redis\n"
        "Built an in-memory cache for service metadata.\n"
    )
    sections = parse_resume_sections(text)
    result = _build_analysis_from_groq(
        GroqResumeExtraction(
            projects=[
                ExtractedProject(
                    project_name="Cache Pipeline",
                    description="A cache pipeline implemented with Redis, Python, and PyTorch.",
                    technologies=["Redis", "Python", "PyTorch"],
                )
            ]
        ),
        text=text,
        sections=sections,
    )

    assert result["project_skills"] == ["Redis", "Python", "PyTorch"]


def test_successful_groq_path_uses_earlier_skills_and_local_merge(monkeypatch):
    """Successful Groq extraction retains Skills-section entries under the earlier pipeline."""
    import httpx
    import json

    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    groq_payload = {
        "candidate_category": "Experienced",
        "direct_skills": [],
        "projects": [],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    text = (
        "SKILLS\n"
        "Python\n\n"
        "EDUCATION\n"
        "B.Sc. Computer Science, State University, 2020\n\n"
        "EXPERIENCE\n"
        "Operations Coordinator | 2021 - Present\n"
        "Handled routine office workflows.\n"
    ).encode("utf-8")
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "groq_skill_merge.txt", "text/plain")},
    )
    assert response.status_code == 200
    result = response.json()

    assert result["extraction_source"] == "groq"
    assert result["direct_skills"] == ["Python"]


def test_upload_resume_api_exposes_employment_records(monkeypatch):
    """POST /interview/upload-resume includes structured employment_records with role data and responsibilities."""
    import httpx, json
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    groq_payload = {
        "candidate_category": "Experienced",
        "graduation_year": None,
        "experience_evidence": ["Senior Software Engineer, TechCorp, 2021 to Present"],
        "employment_records": [
            {
                "block_id": "emp_block_0",
                "job_title": "Senior Software Engineer",
                "employer": "TechCorp",
                "start_date": "2021",
                "end_date": "Present",
                "is_current": True,
                "title_evidence": "Senior Software Engineer",
                "employer_evidence": "TechCorp",
                "date_evidence": "2021 - Present",
                "responsibility_evidence": [
                    "Architected high-throughput distributed pipelines.",
                    "Led a cross-functional engineering team of 6.",
                ],
            }
        ],
        "education_records": [],
        "certifications": [],
        "direct_skills": ["Python", "Docker"],
        "direct_skill_records": [],
        "projects": [],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    text = (
        "Experience\n"
        "TechCorp\n"
        "Senior Software Engineer\n"
        "2021 - Present\n"
        "• Architected high-throughput distributed pipelines.\n"
        "• Led a cross-functional engineering team of 6.\n\n"
        "Skills\n"
        "Python, Docker\n"
    ).encode("utf-8")

    response = client.post("/interview/upload-resume", files={"file": make_file(text, "emp_api_test.txt", "text/plain")})
    assert response.status_code == 200
    data = response.json()

    assert "employment_records" in data
    assert isinstance(data["employment_records"], list)
    assert len(data["employment_records"]) == 1

    rec = data["employment_records"][0]
    assert rec["job_title"] == "Senior Software Engineer"
    assert rec["employer"] == "TechCorp"
    assert rec["dates"] == "2021 - Present"
    assert rec["is_current"] is True
    assert rec["responsibility_evidence"] == [
        "Architected high-throughput distributed pipelines.",
        "Led a cross-functional engineering team of 6.",
    ]


def test_upload_resume_api_defaults_employment_records_to_empty_list_when_missing():
    """POST /interview/upload-resume defaults employment_records to an empty list when no experience exists."""
    text = (
        "John Doe\n"
        "Education\n"
        "B.Tech in Computer Science, 2024\n\n"
        "Skills\n"
        "Python, SQL\n"
    ).encode("utf-8")

    response = client.post("/interview/upload-resume", files={"file": make_file(text, "no_emp_test.txt", "text/plain")})
    assert response.status_code == 200
    data = response.json()
    assert "employment_records" in data
    assert data["employment_records"] == []


# ============================================================================
# Stage 1: Employment Record Verification and Grounding Semantics Tests
# ============================================================================

def test_employment_verification_sr_vs_senior_title_normalization():
    """Title verification handles harmless formatting differences like Sr./Senior and Jr./Junior."""
    block1 = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Sr. Software Engineer", "TechCorp"],
        date_str="2021 - Present",
        responsibilities=["Built scalable distributed pipelines."],
    )
    rec1 = {
        "job_title": "Senior Software Engineer",
        "employer": "TechCorp",
        "dates": "2021 - Present",
        "responsibility_evidence": ["Built scalable distributed pipelines."],
    }
    canon1 = _verify_candidate_block_record(rec1, block1)
    assert canon1 is not None
    assert rec1["is_title_verified"] is True
    assert rec1["is_employer_verified"] is True
    assert rec1["is_date_verified"] is True
    assert rec1["is_verified"] is True
    assert rec1["job_title"] == "Senior Software Engineer"

    # Reverse direction: candidate provided Jr., header has Junior
    block2 = EmploymentCandidateBlock(
        block_id="emp_block_1",
        headers=["Junior Developer", "Startup Inc"],
        date_str="2020 - 2021",
        responsibilities=["Assisted with frontend components."],
    )
    rec2 = {
        "job_title": "Jr. Developer",
        "employer": "Startup Inc",
        "dates": "2020 - 2021",
        "responsibility_evidence": ["Assisted with frontend components."],
    }
    canon2 = _verify_candidate_block_record(rec2, block2)
    assert canon2 is not None
    assert rec2["is_title_verified"] is True
    assert rec2["is_employer_verified"] is True
    assert rec2["is_date_verified"] is True
    assert rec2["is_verified"] is True


def test_verified_ended_date_overrides_groq_current_flag():
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Software Engineer", "Acme Corp"],
        date_str="Jan 2018 - Dec 2020",
        responsibilities=[],
    )
    rec = ExtractedEmploymentRecord(
        job_title="Software Engineer",
        employer="Acme Corp",
        start_date="Jan 2018",
        end_date="Dec 2020",
        dates="Jan 2018 - Dec 2020",
        date_evidence="Jan 2018 - Dec 2020",
        is_current=True,
    )

    canon = _verify_candidate_block_record(rec, block)

    assert canon is not None
    assert rec.is_current is False
    assert rec.start_date == "Jan 2018"
    assert rec.end_date == "Dec 2020"
    assert rec.dates == "Jan 2018 - Dec 2020"


@pytest.mark.parametrize("current_marker", ["Present", "Ongoing"])
def test_verified_current_date_overrides_groq_ended_flag(current_marker):
    date_range = f"Jan 2020 - {current_marker}"
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Software Engineer", "Acme Corp"],
        date_str=date_range,
        responsibilities=[],
    )
    rec = ExtractedEmploymentRecord(
        job_title="Software Engineer",
        employer="Acme Corp",
        start_date="Jan 2020",
        end_date=current_marker,
        dates=date_range,
        date_evidence=date_range,
        is_current=False,
    )

    canon = _verify_candidate_block_record(rec, block)

    assert canon is not None
    assert rec.is_current is True
    assert rec.end_date == current_marker
    assert rec.dates == date_range


def test_verified_undated_record_sets_is_current_unknown():
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Software Engineer", "Acme Corp"],
        date_str="",
        responsibilities=[],
    )
    rec = ExtractedEmploymentRecord(
        job_title="Software Engineer",
        employer="Acme Corp",
        is_current=True,
    )

    canon = _verify_candidate_block_record(rec, block)

    assert canon is not None
    assert rec.dates == ""
    assert rec.is_current is None


def test_employment_verification_rejects_unsupported_title_seniority():
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Software Engineer", "Acme Systems Corporation"],
        date_str="2021 - 2023",
        responsibilities=["Built scalable distributed pipelines."],
    )
    rec = {
        "job_title": "Senior Software Engineer",
        "employer": "Acme Systems",
        "dates": "2021 - 2023",
        "responsibility_evidence": ["Built scalable distributed pipelines."],
    }

    canon = _verify_candidate_block_record(rec, block)

    assert canon is not None
    assert rec["is_title_verified"] is False
    assert rec["job_title"] == ""
    assert rec["title_evidence"] == ""
    assert rec["is_employer_verified"] is True
    assert rec["employer"] == "Acme Systems Corporation"


def test_employment_verification_rejects_substituted_employer_core_token():
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Software Engineer", "Acme Health Operations Corporation"],
        date_str="2021 - 2023",
        responsibilities=["Built scalable distributed pipelines."],
    )
    rec = {
        "job_title": "Software Engineer",
        "employer": "Acme Cloud Operations Corp",
        "dates": "2021 - 2023",
        "responsibility_evidence": ["Built scalable distributed pipelines."],
    }

    canon = _verify_candidate_block_record(rec, block)

    assert canon is not None
    assert rec["is_employer_verified"] is False
    assert rec["employer"] == ""
    assert rec["employer_evidence"] == ""

    # Corporate suffix normalization remains valid and returns the header form.
    alias_rec = {
        "job_title": "Software Engineer",
        "employer": "Acme Health Operations Corp",
        "dates": "2021 - 2023",
        "responsibility_evidence": ["Built scalable distributed pipelines."],
    }
    alias_canon = _verify_candidate_block_record(alias_rec, block)
    assert alias_canon is not None
    assert alias_rec["is_employer_verified"] is True
    assert alias_rec["employer"] == "Acme Health Operations Corporation"


def test_employment_verification_rejects_title_only_header_as_employer():
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Software Engineer"],
        date_str="2021 - 2023",
        responsibilities=["Built scalable distributed pipelines."],
    )
    rec = {
        "job_title": "Software Engineer",
        "employer": "Software Engineer",
        "dates": "2021 - 2023",
        "responsibility_evidence": ["Built scalable distributed pipelines."],
    }

    canon = _verify_candidate_block_record(rec, block)

    assert canon is not None
    assert rec["is_title_verified"] is True
    assert rec["is_employer_verified"] is False
    assert rec["job_title"] == "Software Engineer"
    assert rec["employer"] == ""


def test_employment_verification_missing_employer_with_grounded_title_and_responsibilities():
    """Valid incomplete role with grounded title and responsibilities is preserved even when employer is missing."""
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Software Engineer"],
        date_str="2022 - 2024",
        responsibilities=["Developed backend services in Python."],
    )
    rec = {
        "job_title": "Software Engineer",
        "employer": "",
        "dates": "2022 - 2024",
        "responsibility_evidence": ["Developed backend services in Python."],
    }
    canon = _verify_candidate_block_record(rec, block)
    assert canon is not None
    assert rec["is_title_verified"] is True
    assert rec["is_employer_verified"] is False
    assert rec["is_date_verified"] is True
    assert rec["is_verified"] is True
    assert rec["job_title"] == "Software Engineer"
    assert rec["employer"] == ""


def test_employment_verification_missing_dates_with_grounded_employment_identity():
    """Valid incomplete role with grounded title and employer is verified even when dates are missing."""
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Backend Developer", "Acme Solutions"],
        date_str="",
        responsibilities=["Maintained high-throughput REST APIs."],
    )
    rec = {
        "job_title": "Backend Developer",
        "employer": "Acme Solutions",
        "dates": "",
        "responsibility_evidence": ["Maintained high-throughput REST APIs."],
    }
    canon = _verify_candidate_block_record(rec, block)
    assert canon is not None
    assert rec["is_title_verified"] is True
    assert rec["is_employer_verified"] is True
    assert rec["is_date_verified"] is False
    assert rec["is_verified"] is True
    assert rec["dates"] == ""
    assert "Backend Developer" in canon
    assert "Acme Solutions" in canon


def test_employment_verification_missing_title_and_employer_rejected():
    """A record with neither title nor employer verified is strictly rejected from verified status."""
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Operations Division"],
        date_str="2021 - 2023",
        responsibilities=["Organized office documents and logistics."],
    )
    rec = {
        "job_title": "Astronaut",
        "employer": "NASA",
        "dates": "2021 - 2023",
        "responsibility_evidence": ["Organized office documents and logistics."],
    }
    canon = _verify_candidate_block_record(rec, block)
    assert canon is None
    # Record is not verified
    assert rec.get("is_verified") is not True


def test_employment_verification_correct_field_level_flags():
    """Verification flags accurately reflect field-level grounding under local control."""
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Systems Architect", "CloudCorp Inc"],
        date_str="2019 - 2022",
        responsibilities=["Architected Kubernetes migration."],
    )
    rec = _build_local_candidate_record(block)
    assert rec["is_title_verified"] is False
    assert rec["is_employer_verified"] is False
    assert rec["is_date_verified"] is False
    assert rec["is_verified"] is False

    canon = _verify_candidate_block_record(rec, block)
    assert canon is not None
    assert rec["is_title_verified"] is True
    assert rec["is_employer_verified"] is True
    assert rec["is_date_verified"] is True
    assert rec["is_verified"] is True


def test_employment_verification_fresher_with_no_employment_records():
    """Fresher resumes produce empty employment_records and do not invent experience."""
    sections = {
        "education": ["B.S. in Computer Science", "Graduation: 2025"],
        "skills": ["Python", "C++", "Git"],
    }
    records = _extract_employment_records_locally(sections)
    assert records == []

    category, grad_year, exp_ev = classify_candidate(sections, current_year=2024)
    assert category == "Fresher"
    assert exp_ev == []


def test_employment_verification_candidate_classification_for_genuine_incomplete_experience():
    """Candidate with genuine incomplete experience (missing employer or missing dates) is classified Experienced."""
    # Incomplete experience: missing employer, but grounded title, date, and responsibilities
    sections = {
        "experience": [
            "Senior Backend Engineer",
            "2021 - 2023",
            "• Architected event-driven data streaming pipelines.",
            "• Maintained distributed Redis cache cluster.",
        ],
        "education": [
            "B.Tech Computer Science, 2021",
        ],
    }
    category, grad_year, exp_ev = classify_candidate(sections, current_year=2024)
    assert category == "Experienced"
    assert len(exp_ev) > 0
    assert any("Senior Backend Engineer" in ev for ev in exp_ev)


# ============================================================================
# Stage 2: Experience vs. Projects Section Boundary Tests
# ============================================================================

def test_stage2_projects_subsection_inside_employment_role():
    """Projects: heading inside an employment role does not divert content to top-level projects."""
    text = (
        "EXPERIENCE\n"
        "Senior Software Engineer\n"
        "TechCorp Inc\n"
        "2021 - Present\n"
        "• Architected core microservices platform.\n"
        "Projects:\n"
        "• Distributed Tracing: Implemented OpenTelemetry collector.\n"
        "• API Gateway: Built rate-limiting and authentication middleware.\n\n"
        "EDUCATION\n"
        "B.S. in Computer Science, 2020\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert not sections.get("projects")
    assert "education" in sections

    exp_lines = sections["experience"]
    assert any("Distributed Tracing" in l for l in exp_lines)
    assert any("API Gateway" in l for l in exp_lines)

    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 1
    assert blocks[0].headers == ["Senior Software Engineer", "TechCorp Inc"]
    assert any("Distributed Tracing" in r for r in blocks[0].responsibilities)


def test_stage2_key_projects_listed_under_employer():
    """Key Projects listed under an employer are preserved as employment responsibilities."""
    text = (
        "PROFESSIONAL EXPERIENCE\n"
        "Lead Infrastructure Engineer\n"
        "DataWorks Corp\n"
        "03/2019 to Current\n"
        "• Managed multi-region AWS cloud deployments.\n"
        "Key Projects:\n"
        "• Real-time Ingestion Engine: Handled 100k events/sec with Kafka.\n"
        "• Database Migration: Zero-downtime PostgreSQL upgrade.\n\n"
        "SKILLS\n"
        "Python, AWS, Kafka, PostgreSQL\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert not sections.get("projects")

    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 1
    rec = _build_local_candidate_record(blocks[0])
    canon = _verify_candidate_block_record(rec, blocks[0], sections=sections)
    assert canon is not None
    assert rec["is_verified"] is True
    assert any("Real-time Ingestion Engine" in r for r in rec["responsibility_evidence"])


def test_stage2_genuine_standalone_projects_section_after_experience():
    """A genuine top-level Projects section following Experience is correctly detected and extracted."""
    text = (
        "EXPERIENCE\n"
        "Software Engineer\n"
        "CloudScale LLC\n"
        "2021 - 2023\n"
        "• Developed backend REST services in Go.\n\n"
        "PROJECTS\n"
        "Smart Health App\n"
        "• Built cross-platform mobile tracker using Flutter and Firebase.\n\n"
        "Campus Marketplace\n"
        "• Developed fullstack student exchange portal with React and FastAPI.\n\n"
        "EDUCATION\n"
        "B.Tech in Computer Science, 2021\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert "projects" in sections
    assert "education" in sections

    from services.resume_extractor import extract_projects
    extracted = extract_projects(sections)
    assert len(extracted) == 2
    project_names = [p["project_name"] for p in extracted]
    assert "Smart Health App" in project_names
    assert "Campus Marketplace" in project_names

    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 1
    assert blocks[0].headers == ["Software Engineer", "CloudScale LLC"]


def test_stage2_employment_responsibilities_following_subsection_heading():
    """Responsibilities and subsequent employment entries following a Projects: sub-heading are not diverted."""
    text = (
        "EXPERIENCE\n"
        "Senior Architect\n"
        "Apex Systems Inc\n"
        "2022 - Present\n"
        "• Led cloud modernization program.\n"
        "Projects:\n"
        "• Cloud Migration Hub: Consolidated 5 data centers.\n"
        "Responsibilities:\n"
        "• Mentored 8 principal engineers.\n"
        "• Managed quarterly departmental roadmap.\n\n"
        "Systems Engineer\n"
        "BaseCorp\n"
        "2018 - 2022\n"
        "• Maintained Unix server infrastructure.\n\n"
        "EDUCATION\n"
        "M.S. in Computer Engineering, 2018\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert not sections.get("projects")

    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 2
    # Verify Apex Systems block contains mentoring responsibilities
    apex_block = blocks[0]
    assert any("Mentored 8 principal engineers" in r for r in apex_block.responsibilities)
    # Verify BaseCorp block was not lost or diverted into projects
    base_block = blocks[1]
    assert "BaseCorp" in base_block.headers
    assert "2018 - 2022" in base_block.date_str


def test_stage2_fresher_resume_with_independent_projects():
    """Fresher resumes with no experience section extract standalone projects seamlessly."""
    text = (
        "John Doe\n"
        "EDUCATION\n"
        "B.Tech in Information Technology, 2025\n\n"
        "PROJECTS\n"
        "Campus Navigation Tool\n"
        "• Developed graph-based shortest path routing with Python and NetworkX.\n\n"
        "SKILLS\n"
        "Python, NetworkX, Git\n"
    )
    sections = parse_resume_sections(text)
    assert "projects" in sections
    assert not sections.get("experience")

    from services.resume_extractor import extract_projects
    proj = extract_projects(sections)
    assert len(proj) == 1
    assert proj[0]["project_name"] == "Campus Navigation Tool"

    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert blocks == []

    category, grad_year, exp_ev = classify_candidate(sections, current_year=2024, text=text)
    assert category == "Fresher"
    assert exp_ev == []


def test_stage2_existing_employment_and_project_extraction_behavior():
    """Resume with both role-based project highlights and standalone projects preserves both structures."""
    text = (
        "EXPERIENCE\n"
        "Senior Backend Developer\n"
        "FinTech Global\n"
        "2021 - Present\n"
        "• Led payment gateway development.\n"
        "Key Projects:\n"
        "• Fraud Detection Service: Reduced latency by 40%.\n\n"
        "Software Engineer\n"
        "PreviousCorp\n"
        "2019 - 2021\n"
        "• Built distributed message broker.\n\n"
        "PROJECTS\n"
        "OpenSource Observability Tool\n"
        "• Created eBPF kernel monitoring agent in Rust.\n\n"
        "EDUCATION\n"
        "B.S. in Computer Science, 2019\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert "projects" in sections
    assert "education" in sections

    # Verify employment extraction retains both jobs and Key Projects
    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 2
    rec0 = _build_local_candidate_record(blocks[0])
    canon0 = _verify_candidate_block_record(rec0, blocks[0], sections=sections)
    assert canon0 is not None
    assert rec0["is_verified"] is True
    assert any("Fraud Detection Service" in r for r in rec0["responsibility_evidence"])

    # Verify standalone project is isolated in projects section
    from services.resume_extractor import extract_projects
    projects = extract_projects(sections)
    assert len(projects) == 1
    assert projects[0]["project_name"] == "OpenSource Observability Tool"
    assert any("Rust" in t for t in projects[0].get("technologies", []))


# ============================================================================
# Stage 2.1: False-Positive Boundary Regression Tests
# ============================================================================

def test_stage2_1_mixed_casing_standalone_projects():
    """Uppercase EXPERIENCE followed by Title-case standalone Projects is correctly recognized as top-level."""
    text = (
        "EXPERIENCE\n"
        "Senior Software Engineer\n"
        "Acme Corp\n"
        "2020 - 2023\n"
        "• Built distributed payment ledger in Go.\n\n"
        "Projects\n"
        "Personal Portfolio\n"
        "• Deployed static web app on Vercel with Next.js.\n\n"
        "EDUCATION\n"
        "B.S. in Computer Science, 2020\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert "projects" in sections
    assert "education" in sections

    from services.resume_extractor import extract_projects
    projs = extract_projects(sections)
    assert len(projs) == 1
    assert projs[0]["project_name"] == "Personal Portfolio"

    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 1
    assert blocks[0].headers == ["Senior Software Engineer", "Acme Corp"]


def test_stage2_1_uniform_colon_syntax_standalone_projects():
    """All major section headings ending in colons, including PROJECTS:, are preserved as standalone sections."""
    text = (
        "EXPERIENCE:\n"
        "Backend Developer\n"
        "DataWorks LLC\n"
        "2021 - 2024\n"
        "• Implemented asynchronous event stream pipelines.\n\n"
        "PROJECTS:\n"
        "Distributed Task Queue\n"
        "• Built Redis-backed worker pool in Rust.\n\n"
        "EDUCATION:\n"
        "B.Tech in Computer Science, 2021\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert "projects" in sections
    assert "education" in sections

    from services.resume_extractor import extract_projects
    projs = extract_projects(sections)
    assert len(projs) == 1
    assert projs[0]["project_name"] == "Distributed Task Queue"


def test_stage2_1_lookahead_stops_at_skills_section():
    """Lookahead stops at SKILLS section and does not bleed into standalone Projects."""
    text = (
        "EXPERIENCE\n"
        "Fullstack Engineer\n"
        "CloudCore Inc\n"
        "2022 - Present\n"
        "• Engineered customer-facing React and FastAPI applications.\n\n"
        "Projects\n"
        "Home Automation Hub\n"
        "• Created IoT telemetry receiver using MQTT.\n\n"
        "SKILLS\n"
        "Python, React, MQTT, Docker\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert "projects" in sections
    assert "skills" in sections

    from services.resume_extractor import extract_projects
    projs = extract_projects(sections)
    assert len(projs) == 1
    assert projs[0]["project_name"] == "Home Automation Hub"


def test_stage2_1_corporate_suffix_and_role_words_in_project_title():
    """Corporate suffix and role wording within project title with dates do not cause misclassification."""
    text = (
        "EXPERIENCE\n"
        "Software Engineer\n"
        "Innovate Corp\n"
        "2019 - 2022\n"
        "• Developed microservice REST APIs.\n\n"
        "PROJECTS\n"
        "Enterprise Cloud Architect Tool for Healthcare Corp (2023 - 2024)\n"
        "• Built infrastructure cost estimation model in Python.\n\n"
        "EDUCATION\n"
        "B.S. in Computer Science, 2019\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert "projects" in sections
    assert "education" in sections

    from services.resume_extractor import extract_projects
    projs = extract_projects(sections)
    assert len(projs) == 1
    assert "Healthcare Corp" in projs[0]["project_name"] or "Enterprise Cloud Architect" in projs[0]["project_name"]

    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 1
    assert blocks[0].headers == ["Software Engineer", "Innovate Corp"]


def test_stage2_1_internal_projects_followed_by_employment_responsibilities():
    """Internal Projects: subsection followed by employment responsibilities remains within experience."""
    text = (
        "EXPERIENCE\n"
        "Principal Architect\n"
        "FinTech Systems\n"
        "2021 - Present\n"
        "• Architected core transactional backbone.\n"
        "Projects:\n"
        "• Real-time Settlement: Handled 250k transactions/sec.\n"
        "Responsibilities:\n"
        "• Managed 12 senior engineering staff.\n"
        "• Governed multi-region latency SLA.\n\n"
        "EDUCATION\n"
        "M.S. in Software Engineering, 2020\n"
    )
    sections = parse_resume_sections(text)
    assert "experience" in sections
    assert not sections.get("projects")
    assert "education" in sections

    blocks = extract_employment_candidate_blocks(sections, text=text)
    assert len(blocks) == 1
    assert any("Managed 12 senior engineering staff" in r for r in blocks[0].responsibilities)
    assert any("Real-time Settlement" in r for r in blocks[0].responsibilities)


def test_stage2_1_fresher_and_mixed_experience_projects_behavior():
    """Fresher and mixed Experience/Projects resumes maintain proper segmentation without cross-contamination."""
    # Fresher with only projects
    fresher_text = (
        "Jane Doe\n"
        "EDUCATION\n"
        "B.S. Computer Engineering, 2024\n\n"
        "PROJECTS\n"
        "Robotics Path Planner\n"
        "• Implemented A* search algorithm in C++.\n\n"
        "SKILLS\n"
        "C++, ROS, Git\n"
    )
    f_sections = parse_resume_sections(fresher_text)
    assert "projects" in f_sections
    assert not f_sections.get("experience")
    f_blocks = extract_employment_candidate_blocks(f_sections, text=fresher_text)
    assert f_blocks == []

    # Experienced with internal project highlights and external personal projects
    exp_text = (
        "EXPERIENCE\n"
        "Staff Engineer\n"
        "GlobalTech Inc\n"
        "2020 - Present\n"
        "• Led database clustering.\n"
        "Selected Projects:\n"
        "• Distributed Sharding: Zero-downtime database partitioning.\n\n"
        "PROJECTS\n"
        "Personal Blog Engine\n"
        "• Static site generator built in Go.\n\n"
        "EDUCATION\n"
        "B.Tech in CS, 2020\n"
    )
    exp_sections = parse_resume_sections(exp_text)
    assert "experience" in exp_sections
    assert "projects" in exp_sections
    assert "education" in exp_sections

    exp_blocks = extract_employment_candidate_blocks(exp_sections, text=exp_text)
    assert len(exp_blocks) == 1
    assert any("Distributed Sharding" in r for r in exp_blocks[0].responsibilities)


# ============================================================================
# Stage 3: Unmatched Groq Employment Record Recovery Tests
# ============================================================================

def test_stage3_valid_groq_role_without_local_date_block_recovered():
    """A valid Groq role supported by Experience text without a date-anchored block is recovered."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    # Undated role in experience section (no calendar dates in the text)
    text = (
        "EXPERIENCE\n"
        "Lead DevOps Engineer\n"
        "CloudMatrix Systems\n"
        "• Spearheaded Kubernetes cluster deployment.\n"
        "• Automated zero-downtime Canary release pipelines.\n\n"
        "EDUCATION\n"
        "B.S. in Computer Science, 2020\n"
    )
    sections = parse_resume_sections(text)
    groq_rec = ExtractedEmploymentRecord(
        job_title="Lead DevOps Engineer",
        employer="CloudMatrix Systems",
        dates="",
        responsibility_evidence=["Spearheaded Kubernetes cluster deployment."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[groq_rec],
        education_records=[],
        direct_skills=[],
    )
    # When local blocks are empty because there are no date anchors:
    analysis = _build_analysis_from_groq(parsed, text=text, candidate_blocks=[], sections=sections)
    emp_recs = analysis.get("employment_records", [])
    assert len(emp_recs) == 1
    rec = emp_recs[0]
    assert rec["job_title"] == "Lead DevOps Engineer"
    assert rec["employer"] == "CloudMatrix Systems"
    assert rec["is_verified"] is True
    assert rec["is_title_verified"] is True
    assert rec["is_employer_verified"] is True


def test_stage3_unmatched_groq_record_with_ungrounded_title_rejected():
    """An unmatched Groq record with an ungrounded title is strictly rejected."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    text = (
        "EXPERIENCE\n"
        "Junior Developer\n"
        "Acme Corp\n"
        "2021 - 2023\n"
        "• Built web forms.\n\n"
        "EDUCATION\n"
        "B.S. in Computer Science, 2021\n"
    )
    sections = parse_resume_sections(text)
    # Hallucinated Senior Architect role that does not exist in the resume
    groq_rec = ExtractedEmploymentRecord(
        job_title="Chief Technology Officer",
        employer="Global Enterprise",
        dates="2020 - 2024",
        responsibility_evidence=["Directed all enterprise architecture."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[groq_rec],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, candidate_blocks=[], sections=sections)
    emp_recs = analysis.get("employment_records", [])
    assert not any(r["job_title"] == "Chief Technology Officer" for r in emp_recs)


def test_stage3_company_name_found_only_in_projects_not_accepted():
    """A company name appearing only in Projects is not accepted as an employment record."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    text = (
        "PROJECTS\n"
        "E-Commerce Microservices for RetailGiant Corp\n"
        "• Developed payment gateway in Node.js.\n\n"
        "SKILLS\n"
        "Node.js, PostgreSQL\n\n"
        "EDUCATION\n"
        "B.Tech in Computer Science, 2023\n"
    )
    sections = parse_resume_sections(text)
    groq_rec = ExtractedEmploymentRecord(
        job_title="Backend Developer",
        employer="RetailGiant Corp",
        dates="2022 - 2023",
        responsibility_evidence=["Developed payment gateway in Node.js."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[groq_rec],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, candidate_blocks=[], sections=sections)
    assert analysis.get("employment_records", []) == []


def test_stage3_date_range_without_role_or_employer_rejected():
    """A date range without grounded role or employer evidence does not create an employment record."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    text = (
        "EXPERIENCE\n"
        "2020 - 2022\n"
        "• General software tasks and bug fixing.\n\n"
        "EDUCATION\n"
        "B.S., 2020\n"
    )
    sections = parse_resume_sections(text)
    groq_rec = ExtractedEmploymentRecord(
        job_title="",
        employer="",
        dates="2020 - 2022",
        responsibility_evidence=["General software tasks and bug fixing."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[groq_rec],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, candidate_blocks=[], sections=sections)
    assert analysis.get("employment_records", []) == []


def test_stage3_multiple_roles_under_same_employer_remain_distinct():
    """Multiple distinct roles under the same employer remain distinct and are both preserved."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    text = (
        "EXPERIENCE\n"
        "TechCorp Systems\n"
        "Senior Software Engineer\n"
        "2022 - Present\n"
        "• Spearheaded streaming architecture.\n\n"
        "Software Engineer\n"
        "2020 - 2022\n"
        "• Developed backend REST APIs.\n\n"
        "EDUCATION\n"
        "B.S. in Computer Science, 2020\n"
    )
    sections = parse_resume_sections(text)
    rec1 = ExtractedEmploymentRecord(
        job_title="Senior Software Engineer",
        employer="TechCorp Systems",
        dates="2022 - Present",
        responsibility_evidence=["Spearheaded streaming architecture."],
    )
    rec2 = ExtractedEmploymentRecord(
        job_title="Software Engineer",
        employer="TechCorp Systems",
        dates="2020 - 2022",
        responsibility_evidence=["Developed backend REST APIs."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[rec1, rec2],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, sections=sections)
    emp_recs = analysis.get("employment_records", [])
    assert len(emp_recs) == 2
    titles = {r["job_title"] for r in emp_recs}
    assert "Senior Software Engineer" in titles
    assert "Software Engineer" in titles


def test_stage3_no_duplicate_records_when_groq_matches_local_block():
    """A Groq record matching a local candidate block does not produce a duplicate via recovery."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    text = (
        "EXPERIENCE\n"
        "Senior Developer\n"
        "FinTech Corp\n"
        "2021 - Present\n"
        "• Led payment integration team.\n\n"
        "EDUCATION\n"
        "B.Tech in CS, 2021\n"
    )
    sections = parse_resume_sections(text)
    rec = ExtractedEmploymentRecord(
        job_title="Senior Developer",
        employer="FinTech Corp",
        dates="2021 - Present",
        responsibility_evidence=["Led payment integration team."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[rec],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, sections=sections)
    emp_recs = analysis.get("employment_records", [])
    assert len(emp_recs) == 1
    assert emp_recs[0]["job_title"] == "Senior Developer"


def test_stage3_fresher_resume_returns_empty_employment_list():
    """A fresher resume with no experience returns an empty employment list."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    text = (
        "John Fresher\n"
        "EDUCATION\n"
        "B.Tech Computer Science, Expected 2026\n\n"
        "PROJECTS\n"
        "Student Portal\n"
        "• Built web app in Django.\n\n"
        "SKILLS\n"
        "Python, Django, Git\n"
    )
    sections = parse_resume_sections(text)
    # Even if Groq hypothetically output an employment record for the project:
    groq_rec = ExtractedEmploymentRecord(
        job_title="Student Portal",
        employer="Django",
        dates="",
        responsibility_evidence=["Built web app in Django."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[groq_rec],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, sections=sections)
    assert analysis.get("employment_records", []) == []
    assert analysis.get("candidate_category") == "Fresher"









# ============================================================================
# Stage 3.1: Date-Aware Employment Deduplication Tests
# ============================================================================

def test_stage3_1_same_title_employer_identical_dates_deduplicated():
    """Same normalized title and employer with identical dates is deduplicated to a single record."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    text = (
        "EXPERIENCE\n"
        "Senior Software Engineer\n"
        "Apex Systems Inc\n"
        "2021 - Present\n"
        "• Built distributed message broker.\n\n"
        "EDUCATION\n"
        "B.S., 2020\n"
    )
    sections = parse_resume_sections(text)
    rec1 = ExtractedEmploymentRecord(
        job_title="Senior Software Engineer",
        employer="Apex Systems Inc",
        dates="2021 - Present",
        responsibility_evidence=["Built distributed message broker."],
    )
    # Duplicate representation with same title, employer, and dates
    rec2 = ExtractedEmploymentRecord(
        job_title="Senior Software Engineer",
        employer="Apex Systems Inc",
        dates="2021 - Present",
        responsibility_evidence=["Built distributed message broker."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[rec1, rec2],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, sections=sections)
    emp_recs = analysis.get("employment_records", [])
    assert len(emp_recs) == 1
    assert emp_recs[0]["job_title"] == "Senior Software Engineer"
    assert emp_recs[0]["employer"] == "Apex Systems Inc"
    assert emp_recs[0]["is_verified"] is True


def test_stage3_1_same_title_employer_different_dates_preserved():
    """Same title and employer with non-overlapping distinct date periods is preserved as two records."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    # A candidate who worked as Contractor at TechCorp, left, and returned as Senior Software Engineer later
    text = (
        "EXPERIENCE\n"
        "Senior Software Engineer\n"
        "TechCorp\n"
        "2022 - Present\n"
        "• Spearheaded backend cloud services.\n\n"
        "Senior Software Engineer\n"
        "TechCorp\n"
        "2018 - 2020\n"
        "• Developed high-throughput microservices.\n\n"
        "EDUCATION\n"
        "B.Tech, 2018\n"
    )
    sections = parse_resume_sections(text)
    rec1 = ExtractedEmploymentRecord(
        job_title="Senior Software Engineer",
        employer="TechCorp",
        dates="2022 - Present",
        responsibility_evidence=["Spearheaded backend cloud services."],
    )
    rec2 = ExtractedEmploymentRecord(
        job_title="Senior Software Engineer",
        employer="TechCorp",
        dates="2018 - 2020",
        responsibility_evidence=["Developed high-throughput microservices."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[rec1, rec2],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, sections=sections)
    emp_recs = analysis.get("employment_records", [])
    assert len(emp_recs) == 2
    dates = {r["dates"] for r in emp_recs}
    assert "2022 - Present" in dates
    assert "2018 - 2020" in dates
    assert all(r["is_verified"] is True for r in emp_recs)


def test_stage3_1_different_titles_same_employer_remain_separate():
    """Different titles at the same employer remain distinct and are both verified."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    text = (
        "EXPERIENCE\n"
        "Engineering Manager\n"
        "FinTech Corp\n"
        "2022 - Present\n"
        "• Led team of 10 engineers.\n\n"
        "Staff Software Engineer\n"
        "FinTech Corp\n"
        "2020 - 2022\n"
        "• Architected core payments engine.\n\n"
        "EDUCATION\n"
        "B.S., 2019\n"
    )
    sections = parse_resume_sections(text)
    rec1 = ExtractedEmploymentRecord(
        job_title="Engineering Manager",
        employer="FinTech Corp",
        dates="2022 - Present",
        responsibility_evidence=["Led team of 10 engineers."],
    )
    rec2 = ExtractedEmploymentRecord(
        job_title="Staff Software Engineer",
        employer="FinTech Corp",
        dates="2020 - 2022",
        responsibility_evidence=["Architected core payments engine."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[rec1, rec2],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, sections=sections)
    emp_recs = analysis.get("employment_records", [])
    assert len(emp_recs) == 2
    titles = {r["job_title"] for r in emp_recs}
    assert "Engineering Manager" in titles
    assert "Staff Software Engineer" in titles
    assert all(r["is_verified"] is True for r in emp_recs)


def test_stage3_1_matched_and_unmatched_duplicate_representation_produces_one_record():
    """A matched block record and an unmatched Groq duplicate produce exactly one verified record."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    text = (
        "EXPERIENCE\n"
        "Lead Architect\n"
        "CloudCore Inc\n"
        "2021 - 2023\n"
        "• Managed infrastructure modernization.\n\n"
        "EDUCATION\n"
        "M.S., 2020\n"
    )
    sections = parse_resume_sections(text)
    # rec1 matches local block
    rec1 = ExtractedEmploymentRecord(
        block_id="emp_block_0",
        job_title="Lead Architect",
        employer="CloudCore Inc",
        dates="2021 - 2023",
        responsibility_evidence=["Managed infrastructure modernization."],
    )
    # rec2 is an unmatched duplicate
    rec2 = ExtractedEmploymentRecord(
        block_id="",
        job_title="Lead Architect",
        employer="CloudCore Inc",
        dates="2021 - 2023",
        responsibility_evidence=["Managed infrastructure modernization."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[rec1, rec2],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, sections=sections)
    emp_recs = analysis.get("employment_records", [])
    assert len(emp_recs) == 1
    assert emp_recs[0]["job_title"] == "Lead Architect"
    assert emp_recs[0]["dates"] == "2021 - 2023"


def test_stage3_1_missing_dates_distinct_roles_not_discarded():
    """Distinct roles lacking explicit dates are not discarded merely because of matching employer."""
    from services.groq_resume_extractor import (
        GroqResumeExtraction,
        ExtractedEmploymentRecord,
        _build_analysis_from_groq,
    )
    text = (
        "EXPERIENCE\n"
        "Principal Systems Engineer\n"
        "Enterprise Systems\n"
        "• Directed kernel performance tuning.\n\n"
        "Security Architect\n"
        "Enterprise Systems\n"
        "• Conducted zero-trust network audit.\n\n"
        "EDUCATION\n"
        "B.Tech, 2018\n"
    )
    sections = parse_resume_sections(text)
    rec1 = ExtractedEmploymentRecord(
        job_title="Principal Systems Engineer",
        employer="Enterprise Systems",
        dates="",
        responsibility_evidence=["Directed kernel performance tuning."],
    )
    rec2 = ExtractedEmploymentRecord(
        job_title="Security Architect",
        employer="Enterprise Systems",
        dates="",
        responsibility_evidence=["Conducted zero-trust network audit."],
    )
    parsed = GroqResumeExtraction(
        employment_records=[rec1, rec2],
        education_records=[],
        direct_skills=[],
    )
    analysis = _build_analysis_from_groq(parsed, text=text, candidate_blocks=[], sections=sections)
    emp_recs = analysis.get("employment_records", [])
    assert len(emp_recs) == 2
    titles = {r["job_title"] for r in emp_recs}
    assert "Principal Systems Engineer" in titles
    assert "Security Architect" in titles
    assert all(r["is_verified"] is True for r in emp_recs)


# Stage 3.2 regression test to ensure records with same title/employer but missing dates/responsibilities are not collapsed.

def test_stage3_2_same_title_employer_missing_dates_and_resps_not_collapsed_solely_on_entity():
    """Two Groq‑generated employment records with identical title/employer and
    no dates or responsibilities should both appear in the final analysis.

    The deduplication logic must not collapse based solely on title/employer
    when date evidence is absent.

    This test provides legitimate resume text with TWO distinct employment
    occurrences (different date ranges, different responsibilities) for the same
    title/employer, ensuring the Groq records can be grounded and verified
    without collapsing them.
    """
    # Resume text with TWO distinct experience entries for same role/employer
    # Different dates and different responsibilities = distinct occurrences
    text = """
    EXPERIENCE
    Software Engineer, Acme Corp
    Jan 2020 - Dec 2021
    - Developed backend APIs using Python and FastAPI
    - Optimized database queries reducing latency by 40%

    Software Engineer, Acme Corp
    Jan 2022 - Present
    - Led frontend migration to React and TypeScript
    - Mentored 3 junior developers
    """
    sections = parse_resume_sections(normalize_text(text))

    # Two Groq records with ONLY title and employer (simulating missing dates/responsibilities)
    # The resume text above provides the grounding for two separate occurrences
    rec1 = ExtractedEmploymentRecord(job_title="Software Engineer", employer="Acme Corp")
    rec2 = ExtractedEmploymentRecord(job_title="Software Engineer", employer="Acme Corp")

    parsed = GroqResumeExtraction(
        candidate_category="Experienced",
        graduation_year=None,
        experience_evidence=[],
        employment_records=[rec1, rec2],
        education_records=[],
        certifications=[],
        direct_skills=[],
        direct_skill_records=[],
        projects=[],
    )

    # Provide the resume text and sections for grounding
    analysis = _build_analysis_from_groq(parsed, text=text, sections=sections)
    # Both records should be recovered and verified as distinct (non-overlapping dates + different responsibilities)
    assert len(analysis["employment_records"]) == 2, f"Expected 2 records, got {len(analysis['employment_records'])}: {analysis['employment_records']}"


def test_stage3_2_same_canonical_evidence_distinct_undated_occurrences_preserved():
    """Same canonical entities must not collapse distinct undated experience occurrences."""
    text = """
    EXPERIENCE
    Software Engineer, Acme Corp
    - Built transaction reconciliation services for enterprise clients.

    Software Engineer, Acme Corp
    - Designed observability dashboards for distributed services.
    """
    sections = parse_resume_sections(normalize_text(text))
    rec1 = ExtractedEmploymentRecord(job_title="Software Engineer", employer="Acme Corp")
    rec2 = ExtractedEmploymentRecord(job_title="Software Engineer", employer="Acme Corp")
    parsed = GroqResumeExtraction(
        candidate_category="Experienced",
        graduation_year=None,
        experience_evidence=[],
        employment_records=[rec1, rec2],
        education_records=[],
        certifications=[],
        direct_skills=[],
        direct_skill_records=[],
        projects=[],
    )

    analysis = _build_analysis_from_groq(parsed, text=text, sections=sections)
    emp_recs = analysis["employment_records"]
    assert len(emp_recs) == 2
    assert len({record["canonical_evidence"] for record in emp_recs}) == 1
    assert {
        responsibility
        for record in emp_recs
        for responsibility in record["responsibility_evidence"]
    } == {
        "Built transaction reconciliation services for enterprise clients.",
        "Designed observability dashboards for distributed services.",
    }


def test_stage5_2_responsibility_sentence_cannot_be_recovered_as_job_title():
    text = (
        "EXPERIENCE\n"
        "Software Engineer\n"
        "Acme Corp\n"
        "2021 - 2023\n"
        "Managed enterprise migration across teams.\n"
    )
    sections = parse_resume_sections(text)
    parsed = GroqResumeExtraction(
        employment_records=[
            ExtractedEmploymentRecord(
                job_title="Managed enterprise migration across teams",
                employer="Acme Corp",
                dates="2021 - 2023",
                responsibility_evidence=["Managed enterprise migration across teams."],
            )
        ],
        education_records=[],
        direct_skills=[],
    )

    analysis = _build_analysis_from_groq(parsed, text=text, candidate_blocks=[], sections=sections)

    assert analysis["employment_records"] == []


def test_stage5_2_responsibility_fragment_cannot_be_recovered_as_employer():
    from services.groq_resume_extractor import _recover_unmatched_groq_record

    text = (
        "EXPERIENCE\n"
        "Software Engineer\n"
        "2021 - 2023\n"
        "Led enterprise migration across teams\n"
    )
    sections = parse_resume_sections(text)
    record = ExtractedEmploymentRecord(
        job_title="Software Engineer",
        employer="Led enterprise migration across teams",
        dates="2021 - 2023",
    )

    recovered, canonical = _recover_unmatched_groq_record(record, sections, set())

    assert _split_employment_blocks(
        ["Software Engineer", "Led enterprise migration across teams"],
        include_undated=True,
    ) == []
    assert recovered is None
    assert canonical is None


def test_stage5_2_mismatched_recovered_dates_do_not_verify_malformed_record():
    from services.groq_resume_extractor import _recover_unmatched_groq_record

    text = (
        "EXPERIENCE\n"
        "Software Engineer\n"
        "Acme Corp\n"
        "2021 - 2023\n"
        "Built backend services.\n"
    )
    sections = parse_resume_sections(text)
    record = ExtractedEmploymentRecord(
        job_title="Software Engineer",
        employer="Acme Corp",
        start_date="2018",
        end_date="2020",
        date_evidence="2018 - 2020",
    )

    recovered, canonical = _recover_unmatched_groq_record(record, sections, set())

    assert recovered is None
    assert canonical is None
    assert record.is_verified is not True


def test_stage5_2_verified_employer_preserves_comma_suffixed_source_name():
    block = EmploymentCandidateBlock(
        block_id="emp_block_0",
        headers=["Software Engineer, Acme Holdings, Inc."],
        date_str="2021 - 2023",
        responsibilities=["Built backend services."],
    )

    verified, employer, _ = _verify_employer_in_block("Acme Holdings", block)

    assert verified is True
    assert employer == "Acme Holdings, Inc."


# ============================================================================
# Skills Regression Tests (audit findings S1, S2, S3, S4, S6, S7)
# Test-first: these encode the expected behavior and currently expose bugs.
# ============================================================================

def test_groq_rejected_skill_is_not_reintroduced_by_local_extraction():
    """S1: a skill Groq omitted must not be silently re-added by the deterministic local extractor."""
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "SKILLS\n"
        "Python\n\n"
        "EXPERIENCE\n"
        "Platform Engineer | Northwind Systems | 2022 - Present\n"
        "Responsible for Kubernetes cluster maintenance.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Python"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Python", evidence="Python", source_section="skills")
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert result["direct_skills"] == ["Python"]


def test_local_skill_candidate_must_be_supported_by_original_resume_text():
    """S2: local candidates in the Groq path must be validated against the original resume text."""
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "SKILLS\n"
        "Python\n\n"
        "EXPERIENCE\n"
        "Data Engineer | Northwind Systems | 2022 - Present\n"
        "Coordinated with Goldman Sachs on data pipelines.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Python"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Python", evidence="Python", source_section="skills")
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert "Goldman Sachs" not in result["direct_skills"]
    assert result["direct_skills"] == ["Python"]


def test_subsumption_does_not_remove_standalone_java():
    """S3: 'Java Spring Boot' must not subsume and delete the distinct skill 'Java'."""
    from services.resume_extractor import _dedupe_skills

    result = _dedupe_skills(["Java", "Spring Boot", "Java Spring Boot"])

    assert "Java" in result
    assert "Java Spring Boot" in result
    assert "Spring Boot" in result


def test_subsumption_does_not_remove_standalone_aws():
    """S3: 'AWS Lambda' must not subsume and delete the distinct skill 'AWS'."""
    from services.resume_extractor import _dedupe_skills

    result = _dedupe_skills(["AWS", "AWS Lambda"])

    assert "AWS" in result
    assert "AWS Lambda" in result


@pytest.mark.parametrize(
    ("skill", "evidence"),
    [
        ("Express.js", "Used Express to build the internal REST API."),
        ("Node.js", "Built the service with Node and Express."),
        ("REST APIs", "Designed REST endpoints for the mobile client."),
    ],
)
def test_dotted_and_expanded_technology_evidence_is_accepted(skill, evidence):
    """S4: dotted/expanded technology names must not be rejected when evidence uses a common short form."""
    from services.groq_resume_extractor import _is_skill_semantically_supported

    assert _is_skill_semantically_supported(skill, evidence) is True


def test_dotted_skill_outside_skills_section_survives_with_expanded_evidence():
    """S4: an out-of-section skill with expanded-form evidence must reach the final skills list."""
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    evidence = "Designed REST endpoints for the mobile client."
    text = (
        "EXPERIENCE\n"
        "Backend Developer | Northwind Systems | 2022 - Present\n"
        f"• {evidence}\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["REST APIs"],
        direct_skill_records=[
            ExtractedSkillRecord(
                skill_name="REST APIs",
                evidence=evidence,
                source_section="experience",
            )
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert "REST APIs" in result["direct_skills"]


def test_location_is_not_accepted_as_technical_skill():
    """S6: a location is not a technical competency and must not be accepted or extracted as a skill."""
    from services.resume_extractor import _is_valid_technical_skill
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    assert _is_valid_technical_skill("New York") is False

    text = (
        "SKILLS\n"
        "Python\n\n"
        "EXPERIENCE\n"
        "Operations Coordinator | Northwind Systems | 2022 - Present\n"
        "Worked with the New York office and Azure.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Python", "Azure"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Python", evidence="Python", source_section="skills"),
            ExtractedSkillRecord(
                skill_name="Azure",
                evidence="Worked with the New York office and Azure.",
                source_section="experience",
            ),
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert "New York" not in result["direct_skills"]


def test_truncated_groq_response_is_not_treated_as_complete(monkeypatch):
    """S7: finish_reason='length' must not be accepted as a complete extraction when the JSON parses."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    truncated_payload = {"candidate_category": "Fresher", "direct_skills": ["Python"]}

    async def fake_post(self, url, headers=None, **kwargs):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": json.dumps(truncated_payload)},
                    }
                ]
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    text = (
        "SKILLS\n"
        "Python, SQL\n\n"
        "EDUCATION\n"
        "B.Tech in Computer Science, Northwind University, 2024\n\n"
        "EXPERIENCE\n"
        "Operations Coordinator | Northwind Systems | 2022 - Present\n"
        "Handled routine office workflows.\n"
    ).encode("utf-8")

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text, "truncated_groq.txt", "text/plain")},
    )

    assert response.status_code == 200
    assert response.json()["extraction_source"] == "fallback"


# ============================================================================
# PII masking (synthetic data only)
# ============================================================================

_PIPII_EMAIL = "jane.roe@example.com"
_PIPII_PHONE = "+1 (415) 555-0199"
_PIPII_URL = "https://example.com/jane"


def _pii_resume_text() -> str:
    return (
        "Jane Roe\n"
        f"{_PIPII_EMAIL} | {_PIPII_PHONE}\n"
        f"Portfolio: {_PIPII_URL}\n\n"
        "SKILLS\n"
        "Python, FastAPI, PostgreSQL, Node.js, C++, .NET\n\n"
        "EDUCATION\n"
        "B.Tech in Computer Science, State University, 2024\n\n"
        "EXPERIENCE\n"
        "Backend Engineer | Acme Systems | 2022 - Present\n"
        "Built REST APIs with FastAPI and Docker.\n"
    )


def _capture_groq_payloads(monkeypatch, payloads, response_factory=None):
    async def fake_post(self, url, headers=None, **kwargs):
        request = self.build_request("POST", url, headers=headers, json=kwargs.get("json"))
        payloads.append(request.content)
        if response_factory is not None:
            return response_factory(len(payloads))
        return _mock_groq_response(url, {"candidate_category": "Fresher", "direct_skills": []}, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)


def _assert_groq_request_bodies_are_pii_free(request_bodies):
    private_values = (
        "Jane Roe",
        "jane.roe@example.com",
        "+91 98765 43210",
        "123 Main Street, Springfield, CA 94105",
        "123 Main Street",
        "Springfield",
        "94105",
        "https://www.linkedin.com/in/jane-roe",
        "@jane.roe",
        "jane-roe",
        "https://github.com/jane-roe",
        "@janeroe",
        "janeroe",
        "https://github.com/acme/private-project",
        "private-project",
    )
    assert request_bodies
    for request_body in request_bodies:
        serialized_body = request_body.decode("utf-8")
        json.loads(serialized_body)
        for private_value in private_values:
            assert private_value not in serialized_body


def test_mask_pii_masks_email_phone_url_and_repeats():
    from services.groq_resume_extractor import mask_pii

    text = (
        "Jane Roe\n"
        f"{_PIPII_EMAIL} | {_PIPII_PHONE}\n"
        f"Portfolio: {_PIPII_URL}\n"
        f"Contact {_PIPII_EMAIL} or 415-555-0199.\n"
    )
    masked, values = mask_pii(text)

    assert _PIPII_EMAIL not in masked
    assert "555-0199" not in masked
    assert _PIPII_URL not in masked
    assert "Jane Roe" not in masked
    assert masked.count("PII_EMAIL_1") == 2
    assert "PII_PHONE_1" in masked
    assert "PII_PHONE_2" in masked
    assert "PII_URL_1" in masked
    assert "PII_PERSON_1" in masked
    assert _PIPII_EMAIL in values

    repeated, _ = mask_pii(f"{_PIPII_PHONE}\n{_PIPII_PHONE}\n")
    assert repeated.count("PII_PHONE_1") == 2


def test_mask_pii_preserves_technical_content():
    from services.groq_resume_extractor import mask_pii

    masked, _ = mask_pii(_pii_resume_text())

    for term in ["Python", "FastAPI", "PostgreSQL", "Node.js", "C++", ".NET", "REST APIs", "Docker", "Acme Systems"]:
        assert term in masked
    assert "Jane Roe" not in masked


def test_mask_pii_masks_address_with_consistent_placeholder():
    from services.groq_resume_extractor import mask_pii

    text = "Jane Roe\n123 Main Street, Springfield\n123 Main Street\n"
    masked, _ = mask_pii(text)

    assert "123 Main Street" not in masked
    assert masked.count("PII_ADDRESS_1") == 2


def test_groq_single_request_payload_has_no_synthetic_pii(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    payloads = []
    _capture_groq_payloads(monkeypatch, payloads)

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(_pii_resume_text().encode("utf-8"), "pii_single.txt", "text/plain")},
    )

    assert response.status_code == 200
    assert len(payloads) == 1
    _assert_groq_request_bodies_are_pii_free(payloads)
    blob = payloads[0].decode("utf-8")
    assert "PII_EMAIL_1" in blob


def test_groq_candidate_blocks_have_no_synthetic_pii(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    payloads = []
    _capture_groq_payloads(monkeypatch, payloads)

    text = _privacy_resume_text().replace(
        "PROJECTS\n",
        "EXPERIENCE\nBackend Engineer | Acme Systems | 2022 - Present\nBuilt APIs.\n\nPROJECTS\n",
    )
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text.encode("utf-8"), "pii_blocks.txt", "text/plain")},
    )

    assert response.status_code == 200
    assert len(payloads) == 1
    _assert_groq_request_bodies_are_pii_free(payloads)
    blob = payloads[0].decode("utf-8")
    assert "Candidate Employment Blocks" in blob
    assert "Acme Systems" in blob


def test_groq_chunked_requests_have_no_synthetic_pii(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    payloads = []
    _capture_groq_payloads(monkeypatch, payloads)

    long_skills = ", ".join(f"Tech{i}" for i in range(3000))
    text = _privacy_resume_text().replace(
        "Python, FastAPI, Git, GitHub Copilot, LinkedIn API, networking",
        long_skills,
    )
    assert len(text) > 24000

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(text.encode("utf-8"), "pii_chunked.txt", "text/plain")},
    )

    assert response.status_code == 200
    assert len(payloads) == 2
    _assert_groq_request_bodies_are_pii_free(payloads)


def test_groq_retry_reuses_masked_payload(monkeypatch):
    from services.groq_resume_extractor import GROQ_CHAT_URL

    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    payloads = []

    def factory(_n):
        if _n == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "0"},
                request=httpx.Request("POST", GROQ_CHAT_URL),
            )
        return _mock_groq_response(GROQ_CHAT_URL, {"candidate_category": "Fresher", "direct_skills": []}, {})

    _capture_groq_payloads(monkeypatch, payloads, factory)

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(_privacy_resume_text().encode("utf-8"), "pii_retry.txt", "text/plain")},
    )

    assert response.status_code == 200
    assert len(payloads) == 2
    assert payloads[0] == payloads[1]
    _assert_groq_request_bodies_are_pii_free(payloads)
    serialized_payload = payloads[0].decode("utf-8")


def test_groq_evidence_verification_uses_masked_text(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    groq_payload = {
        "candidate_category": "Fresher",
        "direct_skills": [
            {
                "skill_name": "Zig",
                "evidence": f"Built with Zig, contact {_PIPII_EMAIL}",
                "source_section": "experience",
            }
        ],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(_pii_resume_text().encode("utf-8"), "pii_evidence.txt", "text/plain")},
    )

    assert response.status_code == 200
    assert "Zig" not in response.json()["direct_skills"]


def test_groq_payload_never_contains_original_text(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    payloads = []
    _capture_groq_payloads(monkeypatch, payloads)

    original = _pii_resume_text()
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(original.encode("utf-8"), "pii_original.txt", "text/plain")},
    )

    assert response.status_code == 200
    blob = payloads[0].decode("utf-8")
    assert "Jane Roe" not in blob
    assert _PIPII_EMAIL not in blob

    assert_upload_response_omits_internal_fields(response.json())


def test_mask_pii_preserves_line_breaks_and_technical_values():
    from services.groq_resume_extractor import mask_pii

    text = (
        "Jane Roe\n"
        "SKILLS\n"
        "Python 3.12, Node.js 20.11.1, C++17, .NET 8\n"
        "EXPERIENCE\n"
        "Engineer | Acme | 2021 - 2024\n"
        "Improved latency by 35% across 12 services.\n"
    )
    masked, _ = mask_pii(text)

    assert len(masked.split("\n")) == len(text.split("\n"))
    for term in ["Python 3.12", "Node.js 20.11.1", "C++17", ".NET 8", "2021 - 2024", "35%", "12 services", "Acme"]:
        assert term in masked
    assert "Jane Roe" not in masked


def _privacy_resume_text():
    return (
        "Jane Roe\n"
        "jane.roe@example.com | +91 98765 43210\n"
        "Residential Address: 123 Main Street, Springfield, CA 94105\n"
        "LinkedIn: https://www.linkedin.com/in/jane-roe | @jane.roe\n"
        "GitHub: https://github.com/jane-roe | @janeroe\n\n"
        "SUMMARY\n"
        "Backend engineer interested in networking and distributed systems.\n\n"
        "SKILLS\n"
        "Python, FastAPI, Git, GitHub Copilot, LinkedIn API, networking\n\n"
        "EDUCATION\n"
        "B.Tech in Computer Science, State University, 2024\n\n"
        "PROJECTS\n"
        "Internship Tracker\n"
        "Built a recruiting workflow with Git and FastAPI.\n"
        "Technologies: GitHub Copilot, LinkedIn API, networking\n"
        "Repository: https://github.com/acme/private-project\n"
    )


def test_mask_pii_redacts_contact_address_and_project_repository_preserving_content():
    from services.groq_resume_extractor import mask_pii

    text = _privacy_resume_text()
    masked, values = mask_pii(text)

    for private_value in (
        "Jane Roe",
        "jane.roe@example.com",
        "+91 98765 43210",
        "123 Main Street, Springfield, CA 94105",
        "https://www.linkedin.com/in/jane-roe",
        "@jane.roe",
        "https://github.com/jane-roe",
        "@janeroe",
        "https://github.com/acme/private-project",
    ):
        assert private_value not in masked
        assert private_value in values

    assert "Internship Tracker" in masked
    assert "Built a recruiting workflow with Git and FastAPI." in masked
    assert "Git, GitHub Copilot, LinkedIn API, networking" in masked
    assert "2024" in masked
    assert "PII_ADDRESS_" in masked
    assert "private-project" not in masked


def test_candidate_github_repo_is_not_reported_as_profile():
    from services.resume_extractor import _extract_candidate_contact_details

    details = _extract_candidate_contact_details(
        "Taylor Example\n"
        "PROJECTS\n"
        "Internship Tracker\n"
        "GitHub: https://github.com/acme/private-project\n"
    )

    assert details["github"] == ""


def test_local_social_usernames_are_available_but_redacted_before_llm():
    from services.groq_resume_extractor import mask_pii
    from services.resume_extractor import _extract_candidate_contact_details

    text = (
        "Taylor Example\n"
        "LinkedIn: @taylor.example\n"
        "GitHub: @taylor-dev\n"
        "LinkedIn: taylor.alt\n"
        "GitHub: taylor-alt\n"
    )
    details = _extract_candidate_contact_details(text)
    masked, values = mask_pii(text)

    assert details["linkedin"] == "@taylor.example"
    assert details["github"] == "@taylor-dev"
    assert "@taylor.example" not in masked
    assert "@taylor-dev" not in masked
    assert "@taylor.example" in values
    assert "@taylor-dev" in values
    assert "taylor.alt" not in masked
    assert "taylor-alt" not in masked
    assert "taylor.alt" in values
    assert "taylor-alt" in values


def test_unicode_candidate_name_is_extracted_and_redacted_locally():
    from services.groq_resume_extractor import mask_pii
    from services.resume_extractor import _extract_candidate_contact_details

    text = "José Álvarez\njose.alvarez@example.com\n"
    details = _extract_candidate_contact_details(text)
    masked, _ = mask_pii(text)

    assert details["name"] == "José Álvarez"
    assert "José Álvarez" not in masked


def test_unlabeled_candidate_location_is_redacted_locally():
    from services.groq_resume_extractor import mask_pii
    from services.resume_extractor import _extract_candidate_contact_details

    text = "Taylor Example\nNew York, NY\nSKILLS\nPython\n"
    details = _extract_candidate_contact_details(text)
    masked, _ = mask_pii(text)

    assert details["location"] == "New York, NY"
    assert "New York, NY" not in masked
    assert "Python" in masked


def test_groq_request_is_serialized_redacted_and_response_keeps_local_profile(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    payloads = []
    _capture_groq_payloads(monkeypatch, payloads)

    original = _privacy_resume_text().replace(
        "Python, FastAPI, Git, GitHub Copilot",
        "Python, JavaScript, FastAPI, Git, GitHub Copilot",
    )
    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(original.encode("utf-8"), "private_profile.txt", "text/plain")},
    )

    assert response.status_code == 200
    assert len(payloads) == 1
    serialized_payload = payloads[0].decode("utf-8")
    _assert_groq_request_bodies_are_pii_free(payloads)

    for retained_value in (
        "Internship Tracker",
        "Built a recruiting workflow with Git and FastAPI.",
        "Technologies: GitHub Copilot, LinkedIn API, networking",
        "Python",
        "JavaScript",
        "FastAPI",
        "Git",
        "GitHub Copilot",
        "LinkedIn API",
        "networking",
        "2024",
    ):
        assert retained_value in serialized_payload

    data = response.json()
    assert_upload_response_omits_internal_fields(data)
    assert data["name"] == "Jane Roe"
    assert data["email"] == "jane.roe@example.com"
    assert data["phone"] == "+91 98765 43210"
    assert data["location"] == "123 Main Street, Springfield, CA 94105"
    assert data["linkedin"] == "https://www.linkedin.com/in/jane-roe"
    assert data["github"] == "https://github.com/jane-roe"
    assert set(("direct_skills", "project_skills", "all_skills", "top_skills")).issubset(data)


def test_local_fallback_keeps_candidate_profile_without_external_request(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    async def forbidden_post(self, url, headers=None, **kwargs):
        raise AssertionError("external LLM must not be called without an API key")

    monkeypatch.setattr(httpx.AsyncClient, "post", forbidden_post)

    response = client.post(
        "/interview/upload-resume",
        files={
            "file": make_file(
                _privacy_resume_text().encode("utf-8"),
                "private_profile_fallback.txt",
                "text/plain",
            )
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["extraction_source"] == "fallback"
    assert data["name"] == "Jane Roe"
    assert data["email"] == "jane.roe@example.com"
    assert data["phone"] == "+91 98765 43210"
    assert data["location"] == "123 Main Street, Springfield, CA 94105"
    assert data["linkedin"] == "https://www.linkedin.com/in/jane-roe"
    assert data["github"] == "https://github.com/jane-roe"


def test_groq_failure_fallback_keeps_profile_and_only_sends_redacted_payload(monkeypatch):
    from services.groq_resume_extractor import GROQ_CHAT_URL

    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    payloads = []

    def factory(_n):
        return httpx.Response(
            503,
            json={"error": {"message": "unavailable"}},
            request=httpx.Request("POST", GROQ_CHAT_URL),
        )

    _capture_groq_payloads(monkeypatch, payloads, factory)
    response = client.post(
        "/interview/upload-resume",
        files={
            "file": make_file(
                _privacy_resume_text().encode("utf-8"),
                "private_profile_error_fallback.txt",
                "text/plain",
            )
        },
    )

    assert response.status_code == 200
    assert len(payloads) == 1
    _assert_groq_request_bodies_are_pii_free(payloads)
    payload = payloads[0].decode("utf-8")
    data = response.json()
    assert data["extraction_source"] == "fallback"
    assert data["name"] == "Jane Roe"
    assert data["email"] == "jane.roe@example.com"
    assert data["phone"] == "+91 98765 43210"
    assert data["location"] == "123 Main Street, Springfield, CA 94105"
    assert data["linkedin"] == "https://www.linkedin.com/in/jane-roe"
    assert data["github"] == "https://github.com/jane-roe"


def test_request_boundary_blocks_unmasked_payload(monkeypatch):
    import asyncio

    from services.groq_resume_extractor import _post_groq_with_429_retry

    calls = []

    async def fake_post(self, url, headers=None, **kwargs):
        calls.append(kwargs.get("json"))
        return _mock_groq_response(url, {"candidate_category": "Fresher", "direct_skills": []}, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    payload = {"messages": [{"role": "user", "content": "Contact jane.roe@example.com"}]}

    async def run():
        async with httpx.AsyncClient() as client:
            await _post_groq_with_429_retry(
                client,
                stage="primary_extraction",
                headers={},
                payload=payload,
                pii_values=["jane.roe@example.com"],
            )

    try:
        asyncio.run(run())
    except ValueError:
        pass
    else:
        raise AssertionError("expected the request boundary to block unmasked PII")

    assert calls == []


def test_payload_contains_non_ascii_pii():
    from services.groq_resume_extractor import _payload_contains_pii, mask_pii

    value = "josé@exämple.com"
    masked, values = mask_pii(f"Contact {value}\n")
    assert value not in masked
    assert value in values

    payload = {"messages": [{"role": "user", "content": masked}]}
    assert _payload_contains_pii(payload, [value]) is False

    unmasked = {"messages": [{"role": "user", "content": f"Contact {value}"}]}
    assert _payload_contains_pii(unmasked, [value]) is True


def test_request_boundary_blocks_non_ascii_pii(monkeypatch):
    import asyncio

    from services.groq_resume_extractor import _post_groq_with_429_retry

    calls = []

    async def fake_post(self, url, headers=None, **kwargs):
        calls.append(kwargs.get("json"))
        return _mock_groq_response(url, {"candidate_category": "Fresher", "direct_skills": []}, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    value = "josé@exämple.com"
    payload = {"messages": [{"role": "user", "content": f"Contact {value}"}]}

    async def run():
        async with httpx.AsyncClient() as client:
            await _post_groq_with_429_retry(
                client,
                stage="primary_extraction",
                headers={},
                payload=payload,
                pii_values=[value],
            )

    try:
        asyncio.run(run())
    except ValueError:
        pass
    else:
        raise AssertionError("expected the request boundary to block non-ASCII PII")

    assert calls == []


def test_groq_placeholder_evidence_is_rejected(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    groq_payload = {
        "candidate_category": "Fresher",
        "direct_skills": [
            {
                "skill_name": "Zig",
                "evidence": "Built with Zig PII_EMAIL_1",
                "source_section": "experience",
            }
        ],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(_pii_resume_text().encode("utf-8"), "pii_placeholder.txt", "text/plain")},
    )

    assert response.status_code == 200
    assert "Zig" not in response.json()["direct_skills"]


# ============================================================================
# Stage 2.1 — skill accuracy regression tests (desired behavior)
# ============================================================================

def test_generic_terms_rejected_as_standalone_technical_skills():
    from services.resume_extractor import _is_valid_technical_skill

    for term in ["development", "management", "team"]:
        assert _is_valid_technical_skill(term) is False, term

    assert _is_valid_technical_skill("Software Development") is True
    assert _is_valid_technical_skill("Project Management") is True


def test_generic_terms_in_resume_text_not_returned_as_direct_skills():
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "SKILLS\n"
        "Python\n\n"
        "EXPERIENCE\n"
        "Engineer | Acme Systems | 2022 - Present\n"
        "Responsible for development, management, and team activities.\n"
    )
    sections = parse_resume_sections(text)
    evidence = "Responsible for development, management, and team activities."
    groq_output = GroqResumeExtraction(
        direct_skills=["development", "management", "team"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name=term, evidence=evidence, source_section="experience")
            for term in ["development", "management", "team"]
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    for term in ["development", "management", "team"]:
        assert term not in result["direct_skills"], term


def test_skill_not_grounded_by_unrelated_company_description():
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "SKILLS\n"
        "Python\n\n"
        "EXPERIENCE\n"
        "Engineer | Acme Systems | 2022 - Present\n"
        "Acme builds logistics products with Kubernetes.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Kubernetes"],
        direct_skill_records=[
            ExtractedSkillRecord(
                skill_name="Kubernetes",
                evidence="Acme builds logistics products with Kubernetes.",
                source_section="experience",
            )
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert "Kubernetes" not in result["direct_skills"]


def test_skill_not_grounded_by_job_description_or_unrelated_section():
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "SKILLS\n"
        "Python\n\n"
        "SUMMARY\n"
        "Looking for a role using Rust.\n\n"
        "EXPERIENCE\n"
        "Engineer | Acme Systems | 2022 - Present\n"
        "Built services.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Rust"],
        direct_skill_records=[
            ExtractedSkillRecord(
                skill_name="Rust",
                evidence="Looking for a role using Rust.",
                source_section="summary",
            )
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert "Rust" not in result["direct_skills"]


def test_skill_listed_in_skills_section_still_accepted():
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "SKILLS\n"
        "Python, Rust\n\n"
        "EXPERIENCE\n"
        "Engineer | Acme Systems | 2022 - Present\n"
        "Built services.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Rust"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Rust", evidence="Rust", source_section="skills")
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert "Rust" in result["direct_skills"]


def test_generic_responsibility_evidence_does_not_support_unrelated_skill():
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "SKILLS\n"
        "Python\n\n"
        "EXPERIENCE\n"
        "Engineer | Acme Systems | 2022 - Present\n"
        "Managed daily shipments.\n"
        "Handled team activities.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["daily shipments", "team activities"],
        direct_skill_records=[
            ExtractedSkillRecord(
                skill_name="daily shipments",
                evidence="Managed daily shipments.",
                source_section="experience",
            ),
            ExtractedSkillRecord(
                skill_name="team activities",
                evidence="Handled team activities.",
                source_section="experience",
            ),
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert "daily shipments" not in result["direct_skills"]
    assert "team activities" not in result["direct_skills"]


def test_action_and_technology_evidence_still_supported():
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "SKILLS\n"
        "Python\n\n"
        "PROJECTS\n"
        "Payments API: Built REST endpoints with Java and Spring Boot.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Java"],
        direct_skill_records=[
            ExtractedSkillRecord(
                skill_name="Java",
                evidence="Built REST endpoints with Java and Spring Boot.",
                source_section="projects",
            )
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert "Java" in result["direct_skills"]


def test_distinct_technologies_not_merged_by_subsumption():
    from services.resume_extractor import _dedupe_skills

    cases = [
        (["C", "C++"], ["C", "C++"]),
        (["C", "C#"], ["C", "C#"]),
        (["Spring", "Spring Boot"], ["Spring", "Spring Boot"]),
        (["SQL", "MySQL"], ["SQL", "MySQL"]),
        (["Java", "JavaScript"], ["Java", "JavaScript"]),
        # Node/Node.js: an explicit existing alias policy maps both to 'Node.js'.
        (["Node", "Node.js"], ["Node.js"]),
    ]

    for items, expected in cases:
        assert _dedupe_skills(items) == expected, items


def test_unfamiliar_skill_with_clear_evidence_accepted():
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "SKILLS\n"
        "Python\n\n"
        "PROJECTS\n"
        "Ledger: Built with Zig and WASM.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Zig"],
        direct_skill_records=[
            ExtractedSkillRecord(
                skill_name="Zig",
                evidence="Built with Zig and WASM.",
                source_section="projects",
            )
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert "Zig" in result["direct_skills"]


def test_dotted_and_punctuation_heavy_skills_not_rejected():
    from services.resume_extractor import _is_valid_technical_skill, parse_resume_sections
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    for skill in ["Node.js", "Express.js", ".NET", "C++", "C#"]:
        assert _is_valid_technical_skill(skill) is True, skill

    text = (
        "SKILLS\n"
        "Python\n\n"
        "PROJECTS\n"
        "APIs: Built with Node.js and Express.js.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Express.js"],
        direct_skill_records=[
            ExtractedSkillRecord(
                skill_name="Express.js",
                evidence="Built with Node.js and Express.js.",
                source_section="projects",
            )
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert "Express.js" in result["direct_skills"]


def test_stage1_groq_result_not_polluted_by_local_skills():
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "SKILLS\n"
        "Python\n\n"
        "EXPERIENCE\n"
        "Platform Engineer | Northwind Systems | 2022 - Present\n"
        "Responsible for Kubernetes cluster maintenance.\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(
        direct_skills=["Python"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Python", evidence="Python", source_section="skills")
        ],
    )

    result = _build_analysis_from_groq(groq_output, text=text, sections=sections)

    assert result["direct_skills"] == ["Python"]


# ============================================================================
# E1 — responsibility evidence hygiene (desired behavior)
# ============================================================================

def _employment_record():
    from services.groq_resume_extractor import ExtractedEmploymentRecord

    return ExtractedEmploymentRecord(
        job_title="Engineer",
        employer="Acme Systems",
        start_date="2022",
        end_date="Present",
        title_evidence="Engineer",
        employer_evidence="Acme Systems",
        date_evidence="2022 - Present",
        responsibility_evidence=[],
    )


def _employment_analysis(resume_lines):
    from services.resume_extractor import parse_resume_sections
    from services.groq_resume_extractor import GroqResumeExtraction, _build_analysis_from_groq

    text = (
        "SKILLS\nPython\n\nEXPERIENCE\n"
        "Engineer | Acme Systems | 2022 - Present\n"
        + "\n".join(resume_lines)
        + "\n"
    )
    sections = parse_resume_sections(text)
    groq_output = GroqResumeExtraction(employment_records=[_employment_record()])
    return _build_analysis_from_groq(groq_output, text=text, sections=sections)


def _responsibilities(result):
    assert result["employment_records"], "expected a verified employment record"
    return result["employment_records"][0]["responsibility_evidence"]


def test_company_description_not_responsibility_evidence():
    result = _employment_analysis(
        [
            "Acme builds logistics products for retailers.",
            "Developed REST endpoints using Java.",
        ]
    )
    resps = _responsibilities(result)

    assert "Acme builds logistics products for retailers." not in resps
    assert "Developed REST endpoints using Java." in resps


def test_genuine_action_technology_responsibility_preserved():
    result = _employment_analysis(["Developed REST endpoints using Java."])
    resps = _responsibilities(result)

    assert "Developed REST endpoints using Java." in resps


def test_first_person_responsibility_preserved():
    result = _employment_analysis(
        [
            "I built the service using Go.",
            "We implemented authentication for the application.",
        ]
    )
    resps = _responsibilities(result)

    assert "I built the service using Go." in resps
    assert "We implemented authentication for the application." in resps


def test_duty_responsibility_statement_preserved():
    result = _employment_analysis(["Responsible for maintaining shipment records."])
    resps = _responsibilities(result)

    assert "Responsible for maintaining shipment records." in resps


def test_generic_company_product_description_not_responsibility():
    result = _employment_analysis(["The company provides cloud consulting services."])
    resps = _responsibilities(result)

    assert "The company provides cloud consulting services." not in resps


def test_job_seeking_text_not_responsibility():
    result = _employment_analysis(["Seeking an opportunity to work with Java."])
    resps = _responsibilities(result)

    assert "Seeking an opportunity to work with Java." not in resps


def test_mixed_responsibility_lines_only_valid_kept():
    result = _employment_analysis(
        [
            "Acme builds logistics products for retailers.",
            "Developed REST endpoints using Java.",
            "The company provides cloud consulting services.",
            "We implemented authentication for the application.",
        ]
    )
    resps = _responsibilities(result)

    assert "Acme builds logistics products for retailers." not in resps
    assert "The company provides cloud consulting services." not in resps
    assert "Developed REST endpoints using Java." in resps
    assert "We implemented authentication for the application." in resps


def test_rejected_lines_absent_from_canonical_responsibility_evidence():
    result = _employment_analysis(
        [
            "Acme builds logistics products for retailers.",
            "Seeking an opportunity to work with Java.",
        ]
    )
    resps = _responsibilities(result)

    assert "Acme builds logistics products for retailers." not in resps
    assert "Seeking an opportunity to work with Java." not in resps


# --- E2: safe unmatched employment-record recovery (tests only) ---


def _e2_experience_text(blocks):
    parts = ["SKILLS", "Python", "", "EXPERIENCE"]
    for header, lines in blocks:
        parts.append(header)
        parts.extend(lines)
    return "\n".join(parts) + "\n"


def _e2_record(title, employer, date_evidence=""):
    return ExtractedEmploymentRecord(
        job_title=title,
        employer=employer,
        title_evidence=title,
        employer_evidence=employer,
        date_evidence=date_evidence,
    )


def _e2_recover(rec, text, recovered_idx=0):
    from services.groq_resume_extractor import _recover_unmatched_groq_record

    sections = parse_resume_sections(text)
    return _recover_unmatched_groq_record(rec, sections, set(), recovered_idx=recovered_idx)


def _recover_group(records, sections, used_block_ids=None):
    from services.groq_resume_extractor import _recover_homogeneous_group

    return _recover_homogeneous_group(records, sections, set(), used_block_ids)


def test_e2_unique_block_recovery_uses_matching_block():
    text = _e2_experience_text(
        [("Engineer | Acme Systems | 2022 - Present", ["Built the billing service."])]
    )
    rec = _e2_record("Engineer", "Acme Systems", "2022 - Present")

    recovered, evidence = _e2_recover(rec, text)

    assert recovered is not None
    assert recovered["block_id"] == "emp_block_0"
    assert recovered["responsibility_evidence"] == ["Built the billing service."]
    assert evidence is not None


def test_e2_ambiguous_undated_record_not_recovered():
    text = _e2_experience_text(
        [
            ("Engineer | Acme Systems | 2020 - 2021", ["Built the first service."]),
            ("Engineer | Acme Systems | 2022 - Present", ["Built the second service."]),
        ]
    )
    rec = _e2_record("Engineer", "Acme Systems")

    recovered, evidence = _e2_recover(rec, text)

    assert recovered is None
    assert evidence is None


def test_e2_no_matching_block_not_recovered_by_index():
    text = _e2_experience_text(
        [("Manager | Beta Corp | 2020 - Present", ["Managed the team."])]
    )
    rec = _e2_record("Engineer", "Acme Systems", "2022 - Present")

    assert _e2_recover(rec, text, recovered_idx=0)[0] is None
    assert _e2_recover(rec, text, recovered_idx=5)[0] is None


def test_e2_date_supported_recovery_uses_matching_block():
    text = _e2_experience_text(
        [
            ("Engineer | Acme Systems | 2020 - 2021", ["Built the first service."]),
            ("Engineer | Acme Systems | 2022 - Present", ["Built the second service."]),
        ]
    )
    rec = _e2_record("Engineer", "Acme Systems", "2022 - Present")

    recovered, evidence = _e2_recover(rec, text)

    assert recovered is not None
    assert recovered["block_id"] == "emp_block_1"
    assert recovered["responsibility_evidence"] == ["Built the second service."]
    assert evidence is not None


def test_e2_conflicting_dates_not_recovered():
    text = _e2_experience_text(
        [("Engineer | Acme Systems | 2022 - Present", ["Built the billing service."])]
    )
    rec = _e2_record("Engineer", "Acme Systems", "2019 - 2020")

    recovered, evidence = _e2_recover(rec, text)

    assert recovered is None
    assert evidence is None


def test_e2_distinct_periods_not_cross_attached():
    text = _e2_experience_text(
        [
            ("Engineer | Acme Systems | 2020 - 2021", ["Built the first service."]),
            ("Engineer | Acme Systems | 2022 - Present", ["Built the second service."]),
        ]
    )
    first = _e2_record("Engineer", "Acme Systems", "2020 - 2021")
    second = _e2_record("Engineer", "Acme Systems", "2022 - Present")

    first_rec, _ = _e2_recover(first, text)
    second_rec, _ = _e2_recover(second, text)

    assert first_rec is not None and second_rec is not None
    assert first_rec["block_id"] != second_rec["block_id"]
    assert first_rec["responsibility_evidence"] == ["Built the first service."]
    assert second_rec["responsibility_evidence"] == ["Built the second service."]


def test_e2_rejected_recovery_leaks_no_block_evidence():
    text = _e2_experience_text(
        [
            ("Engineer | Acme Systems | 2020 - 2021", ["Built the first service."]),
            ("Engineer | Acme Systems | 2022 - Present", ["Built the second service."]),
        ]
    )
    rec = _e2_record("Engineer", "Acme Systems")

    recovered, evidence = _e2_recover(rec, text)

    assert recovered is None
    assert evidence is None
    assert rec.date_evidence == ""
    assert rec.responsibility_evidence == []


# --- E2.1: employment responsibility attribution (tests only) ---


def test_e21_date_selected_block_uses_only_its_responsibilities():
    text = (
        "EXPERIENCE\n"
        "Engineer, Acme Systems, 2020 - 2021\n"
        "- Working on the billing service.\n"
        "\n"
        "Engineer, Acme Systems, 2022 - Present\n"
        "- Working on the search service.\n"
    )
    rec = _e2_record("Engineer", "Acme Systems", "2022 - Present")

    recovered, evidence = _e2_recover(rec, text)

    assert recovered is not None
    assert recovered["block_id"] == "emp_block_1"
    assert recovered["responsibility_evidence"] == ["- Working on the search service."]
    assert evidence is not None


def test_e21_header_like_body_line_not_attributed():
    text = (
        "EXPERIENCE\n"
        "Software Engineer, Acme Corp\n"
        "- Built transaction reconciliation services for enterprise clients.\n"
        "- Software Engineer, Acme Corp\n"
    )
    rec = _e2_record("Software Engineer", "Acme Corp")

    recovered, _ = _e2_recover(rec, text)

    assert recovered is not None
    assert recovered["responsibility_evidence"] == [
        "Built transaction reconciliation services for enterprise clients."
    ]


def test_e21_repeated_header_occurrences_do_not_shift_attribution():
    text = (
        "EXPERIENCE\n"
        "Engineer, Acme Systems, 2020 - 2021\n"
        "- Working on the billing service.\n"
        "- Engineer, Acme Systems, 2020 - 2021\n"
        "- Engineer, Acme Systems, 2020 - 2021\n"
        "\n"
        "Engineer, Acme Systems, 2022 - Present\n"
        "- Working on the search service.\n"
    )
    rec = _e2_record("Engineer", "Acme Systems", "2022 - Present")

    recovered, _ = _e2_recover(rec, text)

    assert recovered is not None
    assert recovered["block_id"] == "emp_block_3"
    assert recovered["responsibility_evidence"] == ["- Working on the search service."]


def test_e21_no_safe_attribution_attaches_nothing():
    text = (
        "EXPERIENCE\n"
        "Engineer, Acme Systems, 2020 - 2021\n"
        "\n"
        "Engineer, Acme Systems, 2022 - Present\n"
    )
    rec = _e2_record("Engineer", "Acme Systems", "2022 - Present")

    recovered, _ = _e2_recover(rec, text)

    assert recovered is not None
    assert recovered["responsibility_evidence"] == []


# --- E2.2: homogeneous-group recovery (tests only) ---


def test_e22_unequal_group_counts_not_recovered():
    text = (
        "EXPERIENCE\n"
        "Software Engineer, Acme Corp\n"
        "- Built transaction reconciliation services for enterprise clients.\n"
        "\n"
        "Software Engineer, Acme Corp\n"
        "- Designed observability dashboards for distributed services.\n"
    )
    sections = parse_resume_sections(text)
    records = [
        _e2_record("Software Engineer", "Acme Corp"),
        _e2_record("Software Engineer", "Acme Corp"),
        _e2_record("Software Engineer", "Acme Corp"),
    ]

    recovered = _recover_group(records, sections)

    assert recovered is None


# --- E2.2.1: group attribution and multiplicity (tests only) ---


def _e2_analysis(records, text):
    from services.groq_resume_extractor import GroqResumeExtraction, _build_analysis_from_groq

    sections = parse_resume_sections(text)
    parsed = GroqResumeExtraction(
        candidate_category="Experienced",
        graduation_year=None,
        experience_evidence=[],
        employment_records=records,
        education_records=[],
        certifications=[],
        direct_skills=[],
        direct_skill_records=[],
        projects=[],
    )
    return _build_analysis_from_groq(parsed, text=text, sections=sections)


def test_e221_dated_same_header_block_does_not_supply_group_evidence():
    text = (
        "EXPERIENCE\n"
        "Engineer, Acme Systems\n"
        "2020 - 2021\n"
        "- Worked on the legacy system.\n"
        "\n"
        "Engineer, Acme Systems\n"
        "- Built A.\n"
        "\n"
        "Engineer, Acme Systems\n"
        "- Built B.\n"
    )
    sections = parse_resume_sections(text)
    records = [
        _e2_record("Engineer", "Acme Systems"),
        _e2_record("Engineer", "Acme Systems"),
    ]

    recovered = _recover_group(records, sections)

    assert recovered is not None
    union = {
        responsibility
        for rec_dict, _ in recovered
        for responsibility in rec_dict["responsibility_evidence"]
    }
    assert union == {"Built A.", "Built B."}
    assert "Worked on the legacy system." not in union


def test_e221_identical_group_evidence_keeps_multiplicity():
    text = (
        "EXPERIENCE\n"
        "Engineer, Acme Systems\n"
        "- Built the same service.\n"
        "\n"
        "Engineer, Acme Systems\n"
        "- Built the same service.\n"
    )
    records = [
        _e2_record("Engineer", "Acme Systems"),
        _e2_record("Engineer", "Acme Systems"),
    ]

    analysis = _e2_analysis(records, text)

    assert len(analysis["employment_records"]) == 2


# --- E2.2.2: header indexing and already-used blocks (tests only) ---


def test_e222_header_like_bullet_in_dated_block_does_not_shift_group():
    text = (
        "EXPERIENCE\n"
        "Engineer, Acme Systems\n"
        "2020 - 2021\n"
        "- Engineer, Acme Systems\n"
        "- Worked on the legacy system.\n"
        "\n"
        "Engineer, Acme Systems\n"
        "- Built A.\n"
        "\n"
        "Engineer, Acme Systems\n"
        "- Built B.\n"
    )
    sections = parse_resume_sections(text)
    records = [
        _e2_record("Engineer", "Acme Systems"),
        _e2_record("Engineer", "Acme Systems"),
    ]

    recovered = _recover_group(records, sections)

    assert recovered is not None
    union = {
        responsibility
        for rec_dict, _ in recovered
        for responsibility in rec_dict["responsibility_evidence"]
    }
    assert union == {"Built A.", "Built B."}
    assert "Worked on the legacy system." not in union


def test_e222_used_block_excluded_from_group():
    text = (
        "EXPERIENCE\n"
        "Engineer, Acme Systems\n"
        "- Built A.\n"
        "\n"
        "Engineer, Acme Systems\n"
        "- Built B.\n"
        "\n"
        "Engineer, Acme Systems\n"
        "- Built C.\n"
    )
    sections = parse_resume_sections(text)
    records = [
        _e2_record("Engineer", "Acme Systems"),
        _e2_record("Engineer", "Acme Systems"),
    ]

    recovered = _recover_group(records, sections, used_block_ids={"emp_block_0"})

    assert recovered is not None
    assert len(recovered) == 2
    union = {
        responsibility
        for rec_dict, _ in recovered
        for responsibility in rec_dict["responsibility_evidence"]
    }
    assert union == {"Built B.", "Built C."}


def test_e222_used_block_count_mismatch_rejected():
    text = (
        "EXPERIENCE\n"
        "Engineer, Acme Systems\n"
        "- Built A.\n"
        "\n"
        "Engineer, Acme Systems\n"
        "- Built B.\n"
        "\n"
        "Engineer, Acme Systems\n"
        "- Built C.\n"
    )
    sections = parse_resume_sections(text)
    records = [
        _e2_record("Engineer", "Acme Systems"),
        _e2_record("Engineer", "Acme Systems"),
        _e2_record("Engineer", "Acme Systems"),
    ]

    recovered = _recover_group(records, sections, used_block_ids={"emp_block_0"})

    assert recovered is None


# --- E3.1: API boundary regression tests (tests only) ---


def _e31_analysis(**overrides):
    analysis = {
        "validation_status": "valid",
        "extraction_source": "groq",
        "candidate_category": "Fresher",
        "graduation_year": None,
        "experience_evidence": [],
        "direct_skills": [],
        "project_skills": [],
        "all_skills": [],
        "projects": [],
        "employment_records": [],
    }
    analysis.update(overrides)
    return analysis


def test_e31_rejected_uploads_skip_extraction(monkeypatch):
    import services.groq_resume_extractor as groq_module
    import services.resume_extractor as resume_module

    calls = {"analyze": 0, "extract": 0}
    real_extract = resume_module.extract_text_from_file

    async def fake_analyze(text):
        calls["analyze"] += 1
        return _e31_analysis()

    def counting_extract(filename, content):
        calls["extract"] += 1
        return real_extract(filename, content)

    monkeypatch.setattr(groq_module, "analyze_resume_with_groq", fake_analyze)
    monkeypatch.setattr(resume_module, "extract_text_from_file", counting_extract)

    cases = [
        (make_file(b"", "empty.txt", "text/plain"), 400),
        (make_file(b"a" * (5 * 1024 * 1024 + 1), "big.txt", "text/plain"), 413),
        (make_file(b"data", "image.jpg", "image/jpeg"), 400),
        (make_file(b"not a pdf", "bad.pdf", "application/pdf"), 400),
        (make_file(b"%PDF-1.4\nfake", "fake.txt", "text/plain"), 400),
    ]

    for upload, expected_status in cases:
        response = client.post("/interview/upload-resume", files={"file": upload})
        assert response.status_code == expected_status

    assert calls["analyze"] == 0
    assert calls["extract"] == 2


def test_e31_filename_edge_cases(monkeypatch):
    async def fake_analyze(text):
        return _e31_analysis()

    import services.groq_resume_extractor as groq_module

    monkeypatch.setattr(groq_module, "analyze_resume_with_groq", fake_analyze)

    missing = client.post(
        "/interview/upload-resume",
        files={"file": (None, io.BytesIO(b"Summary\n"), "text/plain")},
    )
    assert missing.status_code == 422

    upper = client.post(
        "/interview/upload-resume",
        files={"file": make_file(b"Summary\n", "RESUME.TXT", "text/plain")},
    )
    assert upper.status_code == 200
    assert_upload_response_omits_internal_fields(upper.json())

    for name in ("legacy.doc", "legacy.docm"):
        response = client.post(
            "/interview/upload-resume",
            files={"file": make_file(b"data", name, "application/octet-stream")},
        )
        assert response.status_code == 400
        assert "Unsupported file type" in response.json()["detail"]

    double = client.post(
        "/interview/upload-resume",
        files={"file": make_file(b"Summary\n", "a.b.txt", "text/plain")},
    )
    assert double.status_code == 200
    assert_upload_response_omits_internal_fields(double.json())


def test_e31_no_api_key_uses_fallback(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    async def forbidden_post(self, url, headers=None, **kwargs):
        raise AssertionError("Groq must not be called without an API key")

    monkeypatch.setattr(httpx.AsyncClient, "post", forbidden_post)

    response = client.post(
        "/interview/upload-resume",
        files={
            "file": make_file(
                sample_resume_text(grad_year=CURRENT_YEAR + 1).encode("utf-8"),
                "fallback.txt",
                "text/plain",
            )
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["extraction_source"] == "fallback"


def test_e31_response_contract_and_defaults(monkeypatch):
    async def fake_analyze(text):
        return _e31_analysis()

    import services.groq_resume_extractor as groq_module

    monkeypatch.setattr(groq_module, "analyze_resume_with_groq", fake_analyze)

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(b"Summary\n", "minimal.txt", "text/plain")},
    )

    assert response.status_code == 200
    data = response.json()
    assert_upload_response_omits_internal_fields(data)
    assert set(data) == {
        "success",
        "validation_status",
        "extraction_source",
        "candidate_category",
        "graduation_year",
        "experience_evidence",
        "direct_skills",
        "project_skills",
        "all_skills",
        "projects",
        "employment_records",
    }
    assert data["graduation_year"] is None
    assert data["experience_evidence"] == []
    assert data["direct_skills"] == []
    assert data["project_skills"] == []
    assert data["all_skills"] == []
    assert data["projects"] == []
    assert data["employment_records"] == []


def test_e31_group_employment_records_pass_through(monkeypatch):
    group_records = [
        {
            "block_id": "",
            "job_title": "Engineer",
            "employer": "Acme Systems",
            "dates": "",
            "responsibility_evidence": ["Built A."],
            "is_verified": True,
            "canonical_evidence": "Engineer, Acme Systems",
        },
        {
            "block_id": "",
            "job_title": "Engineer",
            "employer": "Acme Systems",
            "dates": "",
            "responsibility_evidence": ["Built B."],
            "is_verified": True,
            "canonical_evidence": "Engineer, Acme Systems",
        },
    ]

    async def fake_analyze(text):
        return _e31_analysis(employment_records=group_records)

    import services.groq_resume_extractor as groq_module

    monkeypatch.setattr(groq_module, "analyze_resume_with_groq", fake_analyze)

    response = client.post(
        "/interview/upload-resume",
        files={"file": make_file(b"Summary\n", "group.txt", "text/plain")},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data["employment_records"]) == 2
    assert all(record["block_id"] == "" for record in data["employment_records"])
    assert data["employment_records"] == group_records


def test_e31_pii_masked_in_payload_not_in_response_text(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")
    payloads = []
    _capture_groq_payloads(monkeypatch, payloads)

    response = client.post(
        "/interview/upload-resume",
        files={
            "file": make_file(_pii_resume_text().encode("utf-8"), "pii_boundary.txt", "text/plain")
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert_upload_response_omits_internal_fields(data)
    assert len(payloads) == 1
    _assert_groq_request_bodies_are_pii_free(payloads)
    blob = payloads[0].decode("utf-8")
    assert "PII_EMAIL_1" in blob


# --- E3.2: safe upload error handling (tests only) ---


def _e32_client():
    from fastapi.testclient import TestClient

    return TestClient(app, raise_server_exceptions=False)


def _assert_safe_error(response, expected_status):
    assert response.status_code == expected_status
    body = response.text
    assert "Traceback" not in body
    assert "sk-live-123" not in body
    assert "/etc/passwd" not in body
    assert response.json()["detail"] == "An unexpected error occurred while processing the upload."


def test_e32_unexpected_extractor_error_is_safe(monkeypatch):
    import services.resume_extractor as resume_module

    def boom(filename, content):
        raise RuntimeError("secret /etc/passwd sk-live-123")

    monkeypatch.setattr(resume_module, "extract_text_from_file", boom)

    response = _e32_client().post(
        "/interview/upload-resume",
        files={"file": make_file(b"Summary\n", "boom.txt", "text/plain")},
    )

    _assert_safe_error(response, 500)


def test_e32_unexpected_analysis_error_is_safe(monkeypatch):
    import services.groq_resume_extractor as groq_module

    async def boom(text):
        raise RuntimeError("secret /etc/passwd sk-live-123")

    monkeypatch.setattr(groq_module, "analyze_resume_with_groq", boom)

    response = _e32_client().post(
        "/interview/upload-resume",
        files={"file": make_file(b"Summary\n", "boom.txt", "text/plain")},
    )

    _assert_safe_error(response, 500)


def test_e32_unexpected_fallback_error_is_safe(monkeypatch):
    import services.groq_resume_extractor as groq_module

    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    def boom(text):
        raise RuntimeError("secret /etc/passwd sk-live-123")

    monkeypatch.setattr(groq_module, "analyze_resume", boom)

    response = _e32_client().post(
        "/interview/upload-resume",
        files={
            "file": make_file(
                sample_resume_text(grad_year=CURRENT_YEAR + 1).encode("utf-8"),
                "fallback_boom.txt",
                "text/plain",
            )
        },
    )

    _assert_safe_error(response, 500)


def test_e32_library_value_error_is_sanitized(monkeypatch):
    import services.resume_extractor as resume_module

    def boom(filename, content):
        raise ValueError("Failed to read DOCX: /etc/passwd sk-live-123")

    monkeypatch.setattr(resume_module, "extract_text_from_file", boom)

    response = _e32_client().post(
        "/interview/upload-resume",
        files={"file": make_file(b"data", "boom.docx", "application/octet-stream")},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "The uploaded file could not be read."
    assert "sk-live-123" not in response.text
    assert "/etc/passwd" not in response.text


def test_e32_expected_validation_errors_unchanged():
    cases = [
        (make_file(b"", "empty.txt", "text/plain"), 400, "Empty file"),
        (make_file(b"data", "image.jpg", "image/jpeg"), 400, "Unsupported file type"),
        (make_file(b"not a pdf", "bad.pdf", "application/pdf"), 400, "valid PDF"),
        (make_file(b"not a docx", "bad.docx", "application/octet-stream"), 400, "valid DOCX"),
        (make_file(b"a" * (5 * 1024 * 1024 + 1), "big.txt", "text/plain"), 413, "File too large"),
    ]

    for upload, expected_status, expected_detail in cases:
        response = client.post("/interview/upload-resume", files={"file": upload})
        assert response.status_code == expected_status
        assert expected_detail in response.json()["detail"]


def test_e32_no_key_fallback_still_succeeds(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    async def forbidden_post(self, url, headers=None, **kwargs):
        raise AssertionError("Groq must not be called without an API key")

    monkeypatch.setattr(httpx.AsyncClient, "post", forbidden_post)

    response = client.post(
        "/interview/upload-resume",
        files={
            "file": make_file(
                sample_resume_text(grad_year=CURRENT_YEAR + 1).encode("utf-8"),
                "fallback_ok.txt",
                "text/plain",
            )
        },
    )

    assert response.status_code == 200
    assert response.json()["extraction_source"] == "fallback"


_SPACE_WIDTH_TEX_FILES = [
    r"C:\Users\MOUNIKA\OneDrive\Desktop\Manaswini_Pallerla (3).pdf",
    r"C:\Users\MOUNIKA\OneDrive\Desktop\Mounika_Resume.pdf",
    r"C:\Users\MOUNIKA\OneDrive\Desktop\MOUNIKA_RESUME1.pdf",
    r"C:\Users\MOUNIKA\OneDrive\Desktop\P_MOUNIKA_RESUME.pdf",
    r"C:\Users\MOUNIKA\OneDrive\Desktop\P_MOUNIKA_resume2.pdf",
]
_SPACE_WIDTH_NON_TEX_FILES = [
    r"C:\Users\MOUNIKA\OneDrive\Desktop\S.NETHRA RESUME.pdf",
    r"C:\Users\MOUNIKA\OneDrive\ドキュメント\S.Nethra Resume.pdf",
    r"C:\Users\MOUNIKA\OneDrive\ドキュメント\Poojitha resume.pdf",
]


def _space_width_font(writer, space_width=None, cmap_data=None):
    widths = ArrayObject()
    if space_width is not None:
        widths.append(NumberObject(32))
        widths.append(ArrayObject([NumberObject(space_width)]))
    widths.append(NumberObject(65))
    widths.append(ArrayObject([NumberObject(500)]))
    desc = DictionaryObject({
        NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/CIDFontType2'),
        NameObject('/BaseFont'): NameObject('/Test'),
        NameObject('/CIDSystemInfo'): DictionaryObject({
            NameObject('/Registry'): TextStringObject('Adobe'),
            NameObject('/Ordering'): TextStringObject('Identity'),
            NameObject('/Supplement'): NumberObject(0),
        }),
        NameObject('/W'): widths,
    })
    cmap = DecodedStreamObject()
    cmap.set_data(cmap_data or (
        b"begincmap\n"
        b"1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
        b"2 beginbfchar <0061> <0061> <0062> <0062> <0063> <0063> "
        b"<0064> <0064> <0065> <0065> endbfchar\n"
        b"endcmap"
    ))
    return DictionaryObject({
        NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/Type0'),
        NameObject('/BaseFont'): NameObject('/Test'),
        NameObject('/Encoding'): NameObject('/Identity-H'),
        NameObject('/DescendantFonts'): ArrayObject([desc]),
        NameObject('/ToUnicode'): writer._add_object(cmap),
    })


def _make_space_width_pdf(
    producer=None,
    content=None,
    font_mode="default",
    cmap_data=None,
    page_contents=None,
    form_xobject=False,
):
    writer = PdfWriter()
    contents = page_contents or [content or (
        b"BT /F1 12 Tf 1 0 0 1 72 700 Tm "
        b"[<0061>96<0062>96<0063>] TJ [<0064>96<0065>] TJ ET"
    )]
    for page_index, page_content in enumerate(contents):
        page = writer.add_blank_page(612, 792)
        if font_mode == "same_name":
            font = _space_width_font(writer, 250 if page_index == 0 else None, cmap_data)
            fonts = {NameObject('/F1'): font}
        elif font_mode == "legit":
            fonts = {NameObject('/F1'): _space_width_font(writer, 250, cmap_data)}
        elif font_mode == "two_fonts":
            fonts = {
                NameObject('/F1'): _space_width_font(writer, None, cmap_data),
                NameObject('/F2'): _space_width_font(writer, 250, cmap_data),
            }
        else:
            fonts = {NameObject('/F1'): _space_width_font(writer, None, cmap_data)}
        resources = DictionaryObject({NameObject('/Font'): DictionaryObject(fonts)})
        if form_xobject:
            form = DecodedStreamObject()
            form.set_data(b"")
            form[NameObject('/Subtype')] = NameObject('/Form')
            resources[NameObject('/XObject')] = DictionaryObject({
                NameObject('/X1'): writer._add_object(form),
            })
        page[NameObject('/Resources')] = resources
        stream = DecodedStreamObject()
        stream.set_data(page_content)
        page[NameObject('/Contents')] = stream
    if producer:
        writer.add_metadata({NameObject('/Producer'): TextStringObject(producer)})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize("path", _SPACE_WIDTH_TEX_FILES)
def test_pdf_space_width_selects_250_for_tex(path):
    if not os.path.exists(path):
        pytest.skip("sample PDF not present")
    assert _choose_pdf_space_width(PdfReader(path)) == 250


@pytest.mark.parametrize("path", _SPACE_WIDTH_NON_TEX_FILES)
def test_pdf_space_width_keeps_200_for_non_tex(path):
    if not os.path.exists(path):
        pytest.skip("sample PDF not present")
    reader = PdfReader(path)
    assert _choose_pdf_space_width(reader) == 200
    default = "\n".join(page.extract_text() or "" for page in reader.pages)
    selected = "\n".join(
        page.extract_text(space_width=_choose_pdf_space_width(reader)) or ""
        for page in reader.pages
    )
    assert selected == default


def test_pdf_space_width_synthetic_tex_false_spaces():
    data = _make_space_width_pdf(
        producer="LaTeX",
        content=(
            b"BT /F1 12 Tf 1 0 0 1 72 700 Tm "
            b"[<0061>96<0062>96<0063>] TJ [<0064>96<0065>] TJ ET"
        ),
    )
    assert _choose_pdf_space_width(PdfReader(io.BytesIO(data))) == 250


def test_pdf_space_width_synthetic_legitimate_word_spacing():
    data = _make_space_width_pdf(
        producer="LaTeX",
        font_mode="legit",
        content=b"BT /F1 12 Tf 1 0 0 1 72 700 Tm [<0061>100<0062>] TJ ET",
    )
    assert _choose_pdf_space_width(PdfReader(io.BytesIO(data))) == 200


def test_pdf_space_width_synthetic_missing_metadata():
    data = _make_space_width_pdf()
    assert _choose_pdf_space_width(PdfReader(io.BytesIO(data))) == 200


def test_pdf_space_width_synthetic_ambiguous_adjustment():
    data = _make_space_width_pdf(
        producer="LaTeX",
        content=(
            b"BT /F1 12 Tf 1 0 0 1 72 700 Tm "
            b"[<0061>96<0062>96<0063>] TJ [<0064>96<0065>] TJ "
            b"0 -14 Td [<0061>96<0020>] TJ ET"
        ),
    )
    assert _choose_pdf_space_width(PdfReader(io.BytesIO(data))) == 200


def test_pdf_space_width_synthetic_mixed_fonts_tex_metadata():
    data = _make_space_width_pdf(
        producer="LaTeX",
        font_mode="two_fonts",
        content=(
            b"BT /F1 12 Tf 1 0 0 1 72 700 Tm "
            b"[<0061>96<0062>96<0063>] TJ [<0064>96<0065>] TJ "
            b"/F2 12 Tf [<0061>100<0062>] TJ ET"
        ),
    )
    assert _choose_pdf_space_width(PdfReader(io.BytesIO(data))) == 250


def test_pdf_space_width_synthetic_malformed_bfrange_does_not_abort():
    data = _make_space_width_pdf(
        producer="LaTeX",
        cmap_data=(
            b"begincmap\n"
            b"1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
            b"2 beginbfrange <0061> <0063> [<0061> <0062> <0063>] endbfrange\n"
            b"endcmap"
        ),
    )
    reader = PdfReader(io.BytesIO(data))
    assert _choose_pdf_space_width(reader) == 200
    assert isinstance(_extract_pdf(data), str)


def test_pdf_space_width_synthetic_invalid_unicode_destination():
    data = _make_space_width_pdf(
        producer="LaTeX",
        cmap_data=(
            b"begincmap\n"
            b"1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
            b"2 beginbfrange <0061> <110000> <0061> endbfrange\n"
            b"endcmap"
        ),
    )
    reader = PdfReader(io.BytesIO(data))
    assert _choose_pdf_space_width(reader) == 200


def test_pdf_space_width_synthetic_same_name_different_fonts():
    data = _make_space_width_pdf(
        producer="LaTeX",
        font_mode="same_name",
        page_contents=[
            b"BT /F1 12 Tf 1 0 0 1 72 700 Tm "
            b"[<0061>96<0062>96<0063>] TJ [<0064>96<0065>] TJ ET",
            b"BT /F1 12 Tf 1 0 0 1 72 700 Tm [<0061>] TJ ET",
        ],
    )
    assert _choose_pdf_space_width(PdfReader(io.BytesIO(data))) == 200


def test_pdf_space_width_synthetic_line_operators_do_not_cross_boundary():
    data = _make_space_width_pdf(
        producer="LaTeX",
        content=(
            b"BT /F1 12 Tf 1 0 0 1 72 700 Tm "
            b"[<0061>] TJ T* [96<0062>] TJ T* [96<0063>] TJ "
            b"(x) ' [96<0064>] TJ (y) ' [96<0065>] TJ ET"
        ),
    )
    assert _choose_pdf_space_width(PdfReader(io.BytesIO(data))) == 200


def test_pdf_space_width_synthetic_form_xobject_falls_back():
    data = _make_space_width_pdf(
        producer="LaTeX",
        form_xobject=True,
        content=b"BT /F1 12 Tf 1 0 0 1 72 700 Tm [<0061>] TJ ET",
    )
    assert _choose_pdf_space_width(PdfReader(io.BytesIO(data))) == 200


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Users\MOUNIKA\OneDrive\Desktop\Manaswini_Pallerla (3).pdf",
        r"C:\Users\MOUNIKA\OneDrive\Desktop\Mounika_Resume.pdf",
        r"C:\Users\MOUNIKA\OneDrive\Desktop\MOUNIKA_RESUME1.pdf",
        r"C:\Users\MOUNIKA\OneDrive\Desktop\P_MOUNIKA_RESUME.pdf",
        r"C:\Users\MOUNIKA\OneDrive\Desktop\P_MOUNIKA_resume2.pdf",
    ],
)
def test_pdf_space_width_extraction_only_removes_false_spaces(path):
    if not os.path.exists(path):
        pytest.skip("sample PDF not present")
    data = Path(path).read_bytes()
    reader = PdfReader(io.BytesIO(data))
    default = "\n".join(page.extract_text() or "" for page in reader.pages)
    selected = _extract_pdf(data)
    default_lines = default.splitlines()
    selected_lines = selected.splitlines()
    assert len(default_lines) == len(selected_lines)
    for old, new in zip(default_lines, selected_lines):
        if old != new:
            assert old.replace(" ", "") == new.replace(" ", "")
    for expected in ("Frameworks", "Tools", "SUMMARY", "EDUCATION", "Web", "TALQS"):
        if any(expected in line for line in default_lines):
            assert any(expected in line for line in selected_lines)


# --- Phase 3 regression tests: API fields, multi-degree graduation year, skill grounding ---

def test_api_returns_education_records_and_certifications_when_available(monkeypatch):
    """POST /interview/upload-resume includes education_records and certifications from Groq."""
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-groq-key")

    groq_payload = {
        "candidate_category": "Graduated but not Experienced",
        "graduation_year": 2023,
        "experience_evidence": [],
        "education_records": [
            {
                "degree": "B.Tech in Computer Science",
                "institution": "National Institute of Technology",
                "graduation_year": 2023,
                "degree_evidence": "B.Tech in Computer Science, National Institute of Technology",
                "year_evidence": "2019 - 2023",
            }
        ],
        "certifications": [
            {
                "certification_name": "AWS Certified Developer",
                "issuer": "Amazon Web Services",
                "year": 2024,
                "evidence": "AWS Certified Developer (2024)",
            }
        ],
        "direct_skills": [{"skill_name": "Python", "evidence": "Python", "source_section": "skills"}],
        "projects": [],
    }

    async def fake_post(self, url, headers=None, **kwargs):
        return _mock_groq_response(url, groq_payload, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    txt = (
        "Education\n"
        "B.Tech in Computer Science, National Institute of Technology (2019 - 2023)\n\n"
        "Certifications\n"
        "AWS Certified Developer (2024)\n\n"
        "Skills\n"
        "Python\n"
    ).encode("utf-8")

    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "edu_cert.txt", "text/plain")})
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["extraction_source"] == "groq"
    assert len(data["education_records"]) == 1
    assert data["education_records"][0]["degree"] == "B.Tech in Computer Science"
    assert data["education_records"][0]["graduation_year"] == 2023
    assert len(data["certifications"]) == 1
    assert data["certifications"][0]["certification_name"] == "AWS Certified Developer"
    assert data["certifications"][0]["year"] == 2024
    assert_upload_response_omits_internal_fields(data)
    # Existing fields remain intact
    for key in (
        "validation_status",
        "candidate_category", "graduation_year", "experience_evidence",
        "direct_skills", "project_skills", "all_skills", "projects", "employment_records",
    ):
        assert key in data


def test_api_returns_empty_education_and_certifications_on_fallback():
    """Fallback extraction returns empty arrays for education_records and certifications."""
    txt = (
        "Education\n"
        "B.Tech in Computer Science (2023)\n\n"
        "Skills\n"
        "Python, SQL\n"
    ).encode("utf-8")
    response = client.post("/interview/upload-resume", files={"file": make_file(txt, "fallback_edu.txt", "text/plain")})
    assert response.status_code == 200
    data = response.json()
    assert data["extraction_source"] == "fallback"
    assert len(data["education_records"]) == 1
    assert data["education_records"][0]["graduation_year"] == 2023
    assert data["certifications"] == []
    assert data["graduation_year"] == 2023


def test_multi_degree_bachelor_only_and_master_only():
    """Single bachelor's or single master's degree preserves its record and graduation_year."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    bachelor_only = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(
                degree="B.Tech",
                institution="State University",
                graduation_year=2022,
                degree_evidence="B.Tech, State University",
                year_evidence="2018 - 2022",
            )
        ],
    )
    res_b = _build_analysis_from_groq(bachelor_only, text="Education\nB.Tech, State University (2018 - 2022)\nSkills\nPython")
    assert res_b["graduation_year"] == 2022
    assert len(res_b["education_records"]) == 1

    master_only = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(
                degree="M.Sc. Computer Science",
                institution="Tech Institute",
                graduation_year=2024,
                degree_evidence="M.Sc. Computer Science, Tech Institute",
                year_evidence="2022 - 2024",
            )
        ],
    )
    res_m = _build_analysis_from_groq(master_only, text="Education\nM.Sc. Computer Science, Tech Institute (2022 - 2024)\nSkills\nPython")
    assert res_m["graduation_year"] == 2024
    assert len(res_m["education_records"]) == 1


def test_multi_degree_bachelor_and_master_missing_top_level_prefers_master():
    """With Bachelor's + Master's and missing top-level graduation_year, prefers Master's while keeping all records."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(
                degree="Bachelor of Technology",
                institution="City College",
                graduation_year=2020,
                degree_evidence="Bachelor of Technology, City College",
                year_evidence="2016 - 2020",
            ),
            ExtractedEducationRecord(
                degree="Master of Science",
                institution="Metro University",
                graduation_year=2023,
                degree_evidence="Master of Science, Metro University",
                year_evidence="2021 - 2023",
            ),
        ],
    )
    text = (
        "Education\n"
        "Master of Science, Metro University (2021 - 2023)\n"
        "Bachelor of Technology, City College (2016 - 2020)\n\n"
        "Skills\n"
        "Python\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert res["graduation_year"] == 2023
    assert len(res["education_records"]) == 2
    assert {r["graduation_year"] for r in res["education_records"]} == {2020, 2023}


def test_multi_degree_completed_bachelor_and_pursuing_master():
    """Completed Bachelor's is preferred over a currently pursuing Master's when top-level year is missing."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    future_year = CURRENT_YEAR + 2
    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(
                degree="B.Tech",
                institution="City College",
                graduation_year=2022,
                degree_evidence="B.Tech, City College",
                year_evidence="2018 - 2022",
            ),
            ExtractedEducationRecord(
                degree="M.Tech",
                institution="Metro University",
                graduation_year=future_year,
                degree_evidence="M.Tech, Metro University (Pursuing)",
                year_evidence=f"Expected {future_year}",
            ),
        ],
    )
    text = (
        "Education\n"
        f"M.Tech, Metro University (Pursuing, Expected {future_year})\n"
        "B.Tech, City College (2018 - 2022)\n\n"
        "Skills\n"
        "Python\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert res["graduation_year"] == 2022
    assert len(res["education_records"]) == 2


def test_multi_degree_invalid_or_missing_years_returns_none():
    """Unsupported/invalid or missing education years never invent a graduation_year."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    parsed = GroqResumeExtraction(
        graduation_year=1890,
        education_records=[
            ExtractedEducationRecord(degree="B.Tech", institution="College A", graduation_year=None),
            ExtractedEducationRecord(degree="M.Tech", institution="College B", graduation_year=None),
        ],
    )
    res = _build_analysis_from_groq(parsed, text="Education\nM.Tech, College B\nB.Tech, College A\nSkills\nPython")
    assert res["graduation_year"] is None
    assert len(res["education_records"]) == 2


def test_skill_canonical_aliases_and_case_variations_preserved():
    """Canonicalized skills (PostgreSQL/Postgres, Kubernetes/K8s, JS/JavaScript, AWS) are grounded across sections."""
    from services.groq_resume_extractor import (
        ExtractedProject,
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "Summary\n"
        "Backend engineer experienced with postgres and javascript services.\n\n"
        "Experience\n"
        "Software Engineer | Acme Corp | 2022 - Present\n"
        "• Deployed microservices on k8s clusters in Amazon Web Services using NodeJS.\n\n"
        "Projects\n"
        "Order Service\n"
        "• Built API backed by postgres and docker.\n\n"
        "Skills\n"
        "python, PYTHON, FastAPI\n"
    )
    parsed = GroqResumeExtraction(
        direct_skills=["PostgreSQL", "JavaScript", "Kubernetes", "AWS", "Node.js", "Python", "python", "FastAPI"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="PostgreSQL", evidence="Backend engineer experienced with postgres and javascript services.", source_section="summary"),
            ExtractedSkillRecord(skill_name="JavaScript", evidence="Backend engineer experienced with postgres and javascript services.", source_section="summary"),
            ExtractedSkillRecord(skill_name="Kubernetes", evidence="Deployed microservices on k8s clusters in Amazon Web Services using NodeJS.", source_section="experience"),
            ExtractedSkillRecord(skill_name="AWS", evidence="Deployed microservices on k8s clusters in Amazon Web Services using NodeJS.", source_section="experience"),
            ExtractedSkillRecord(skill_name="Node.js", evidence="Deployed microservices on k8s clusters in Amazon Web Services using NodeJS.", source_section="experience"),
            ExtractedSkillRecord(skill_name="Python", evidence="python, PYTHON, FastAPI", source_section="skills"),
            ExtractedSkillRecord(skill_name="python", evidence="python, PYTHON, FastAPI", source_section="skills"),
            ExtractedSkillRecord(skill_name="FastAPI", evidence="python, PYTHON, FastAPI", source_section="skills"),
        ],
        projects=[
            ExtractedProject(
                project_name="Order Service",
                description="Built API backed by postgres and docker.",
                technologies=["PostgreSQL", "Docker"],
            )
        ],
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert "PostgreSQL" in res["direct_skills"]
    assert "JavaScript" in res["direct_skills"]
    assert "Kubernetes" in res["direct_skills"]
    assert "AWS" in res["direct_skills"]
    assert "Node.js" in res["direct_skills"]
    assert "FastAPI" in res["direct_skills"]
    # Case-insensitive deduplication keeps single Python entry
    assert sum(1 for s in res["direct_skills"] if s.lower() == "python") == 1
    assert "PostgreSQL" in res["projects"][0]["technologies"]
    assert "Docker" in res["projects"][0]["technologies"]


def test_skill_appearing_in_education_coursework_not_rejected():
    """Technical skills listed in Education coursework and Skills/Projects are not discarded."""
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "Education\n"
        "B.Tech in Computer Science (2023)\n"
        "Relevant Coursework: Machine Learning, Distributed Systems\n\n"
        "Skills\n"
        "Machine Learning, Distributed Systems, Python\n"
    )
    parsed = GroqResumeExtraction(
        direct_skills=["Machine Learning", "Distributed Systems", "Python"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Machine Learning", evidence="Machine Learning, Distributed Systems, Python", source_section="skills"),
            ExtractedSkillRecord(skill_name="Distributed Systems", evidence="Machine Learning, Distributed Systems, Python", source_section="skills"),
            ExtractedSkillRecord(skill_name="Python", evidence="Machine Learning, Distributed Systems, Python", source_section="skills"),
        ],
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert "Machine Learning" in res["direct_skills"]
    assert "Distributed Systems" in res["direct_skills"]


def test_unsupported_and_soft_skills_remain_rejected():
    """Unsupported skills without evidence and soft skills remain excluded."""
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "Summary\n"
        "Strong communication and teamwork.\n\n"
        "Skills\n"
        "Python, Communication, Teamwork\n"
    )
    parsed = GroqResumeExtraction(
        direct_skills=["Python", "Communication", "Teamwork", "Rust"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Python", evidence="Python, Communication, Teamwork", source_section="skills"),
            ExtractedSkillRecord(skill_name="Communication", evidence="Python, Communication, Teamwork", source_section="skills"),
            ExtractedSkillRecord(skill_name="Teamwork", evidence="Python, Communication, Teamwork", source_section="skills"),
            ExtractedSkillRecord(skill_name="Rust", evidence="", source_section="experience"),
        ],
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert res["direct_skills"] == ["Python"]


def test_multi_degree_conflicting_top_level_year_does_not_override_highest_completed():
    """A lower-priority parsed.graduation_year must not override the highest completed degree's year."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    parsed = GroqResumeExtraction(
        graduation_year=2020,
        education_records=[
            ExtractedEducationRecord(
                degree="B.Tech",
                institution="City College",
                graduation_year=2020,
                degree_evidence="Graduated B.Tech, City College",
                year_evidence="2016 - 2020",
            ),
            ExtractedEducationRecord(
                degree="M.Tech",
                institution="Metro University",
                graduation_year=2023,
                degree_evidence="Graduated M.Tech, Metro University",
                year_evidence="2021 - 2023",
            ),
        ],
    )
    text = (
        "Education\n"
        "Graduated M.Tech, Metro University (2021 - 2023)\n"
        "Graduated B.Tech, City College (2016 - 2020)\n\n"
        "Skills\n"
        "Python\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert res["graduation_year"] == 2023
    assert len(res["education_records"]) == 2


def test_multi_degree_unknown_completion_status_handled_conservatively():
    """Unknown completion status (current year without completion wording) is not treated as confirmed completion when a future pursuing degree exists."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    future_year = CURRENT_YEAR + 2
    parsed = GroqResumeExtraction(
        graduation_year=CURRENT_YEAR,
        education_records=[
            ExtractedEducationRecord(
                degree="B.Tech",
                institution="City College",
                graduation_year=CURRENT_YEAR,
                degree_evidence="B.Tech, City College",
                year_evidence=f"{CURRENT_YEAR - 4} - {CURRENT_YEAR}",
            ),
            ExtractedEducationRecord(
                degree="M.Tech",
                institution="Metro University",
                graduation_year=future_year,
                degree_evidence="M.Tech, Metro University (Pursuing)",
                year_evidence=f"Expected {future_year}",
            ),
        ],
    )
    text = (
        "Education\n"
        f"M.Tech, Metro University (Pursuing, Expected {future_year})\n"
        f"B.Tech, City College ({CURRENT_YEAR - 4} - {CURRENT_YEAR})\n\n"
        "Skills\n"
        "Python\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert res["graduation_year"] == future_year
    assert res["candidate_category"] == "Fresher"
    assert len(res["education_records"]) == 2


def test_skill_supported_only_by_education_coursework():
    """A technical skill supported only by Relevant Coursework in Education is preserved."""
    from services.groq_resume_extractor import (
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    coursework_line = "Relevant Coursework: Machine Learning, Distributed Systems"
    text = (
        "Education\n"
        "B.Tech in Computer Science (2023)\n"
        f"{coursework_line}\n\n"
        "Skills\n"
        "Python\n"
    )
    parsed = GroqResumeExtraction(
        direct_skills=["Python", "Machine Learning"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Python", evidence="Python", source_section="skills"),
            ExtractedSkillRecord(skill_name="Machine Learning", evidence=coursework_line, source_section="education"),
        ],
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert "Python" in res["direct_skills"]
    assert "Machine Learning" in res["direct_skills"]


def test_ambiguous_aliases_and_unrelated_reverse_acronyms_rejected():
    """Ambiguous aliases (node, js, ts) and unrelated word initials must not validate skills."""
    from services.groq_resume_extractor import _is_skill_semantically_supported

    assert _is_skill_semantically_supported("Node.js", "Configured a cluster node for failover.") is False
    assert _is_skill_semantically_supported("JavaScript", "Reviewed js notes in ticket.") is False
    assert _is_skill_semantically_supported("TypeScript", "Checked ts timestamp logs.") is False
    assert _is_skill_semantically_supported("AWS", "Analyzed weekly sales across regions.") is False
    assert _is_skill_semantically_supported("ML", "Managed logs for production servers.") is False
    # Explicit aliases still pass
    assert _is_skill_semantically_supported("PostgreSQL", "Backed by Postgres.") is True
    assert _is_skill_semantically_supported("Kubernetes", "Deployed on K8s.") is True
    assert _is_skill_semantically_supported("AWS", "Hosted on Amazon Web Services.") is True


def test_multi_degree_overlapping_year_evidence_does_not_contaminate_completed_degree():
    """Pursuing evidence referencing a start year must not mark a separate completed degree with that year as pursuing."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    completed_year = CURRENT_YEAR - 2
    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(
                degree="B.Tech",
                institution="City College",
                graduation_year=completed_year,
                degree_evidence="B.Tech, City College",
                year_evidence=f"{completed_year - 4} - {completed_year}",
            ),
            ExtractedEducationRecord(
                degree="M.Tech",
                institution="Metro University",
                graduation_year=CURRENT_YEAR,
                degree_evidence="M.Tech, Metro University (Pursuing)",
                year_evidence=f"{completed_year} - Present",
            ),
        ],
    )
    text = (
        "Education\n"
        f"M.Tech, Metro University (Pursuing, {completed_year} - Present)\n"
        f"B.Tech, City College ({completed_year - 4} - {completed_year})\n\n"
        "Skills\n"
        "Python\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert res["graduation_year"] == completed_year
    assert len(res["education_records"]) == 2


def test_incomplete_capitalized_project_phrase_not_extracted_as_skill():
    """Mixed-case project phrases like 'Image Super resolution using srcnn' must not emit 'Image Super'."""
    from services.resume_extractor import _extract_skills_from_lines, analyze_resume, parse_resume_sections

    lines = [
        "Image Super resolution using srcnn",
        "Built super-resolution pipeline with CNN, PyTorch, NumPy, and Pandas.",
    ]
    extracted = _extract_skills_from_lines(lines)
    assert "Image Super" not in extracted
    for expected in ("SRCNN", "CNN", "PyTorch", "NumPy", "Pandas"):
        assert expected in extracted

    resume_text = (
        "Education\n"
        f"B.E. in Computer Science (2023 - {CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python, PyTorch\n\n"
        "Projects\n"
        "Image Super resolution using srcnn\n"
        "• Built CNN model with PyTorch, NumPy, and Pandas.\n"
    )
    analysis = analyze_resume(resume_text)
    assert "Image Super" not in analysis["project_skills"]
    assert "Image Super" not in analysis["all_skills"]
    assert "SRCNN" in analysis["project_skills"]
    assert "CNN" in analysis["project_skills"]
    for expected in ("PyTorch", "NumPy", "Pandas"):
        assert expected in analysis["project_skills"]


def test_groq_matched_project_does_not_leak_incomplete_capitalized_phrase():
    """_build_analysis_from_groq must not introduce 'Image Super' from matched project block lines."""
    from services.groq_resume_extractor import ExtractedProject, GroqResumeExtraction, _build_analysis_from_groq

    text = (
        "Education\n"
        f"B.E. in Computer Science ({CURRENT_YEAR + 1})\n\n"
        "Skills\n"
        "Python\n\n"
        "Projects\n"
        "Image Super resolution using srcnn\n"
        "• Image Super resolution using srcnn with PyTorch, NumPy, Pandas, T5, and BERT.\n"
    )
    parsed = GroqResumeExtraction(
        projects=[
            ExtractedProject(
                project_name="Image Super resolution using srcnn",
                description="Image Super resolution using srcnn with PyTorch, NumPy, Pandas, T5, and BERT.",
                technologies=["PyTorch", "NumPy", "Pandas"],
                models_or_algorithms=["SRCNN", "T5", "BERT"],
            )
        ],
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert "Image Super" not in res["project_skills"]
    assert "Image Super" not in res["all_skills"]
    assert "SRCNN" in res["project_skills"]
    for expected in ("PyTorch", "NumPy", "Pandas", "T5", "BERT"):
        assert expected in res["project_skills"]


def test_valid_capitalized_tech_phrases_followed_by_lowercase_words_preserved():
    """Valid capitalized technology phrases followed by lowercase descriptive words must not be skipped."""
    from services.resume_extractor import _extract_skills_from_lines

    lines = [
        "• Managed Active Directory services and Google Cloud Platform services.",
        "• Applied Natural Language Processing techniques for document indexing.",
    ]
    extracted = _extract_skills_from_lines(lines)
    assert "Active Directory" in extracted
    assert "Google Cloud Platform" in extracted
    assert any("Natural Language Processing" in s for s in extracted)


# --- Phase 5B regression tests: undergraduate and higher education extraction ---

def test_phase5b_only_10th_and_12th_records():
    """1. Resume with only 10th and Intermediate returns empty education_records and graduation_year=None."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq
    from services.resume_extractor import analyze_resume

    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="10th (SSC)", institution="Public High School", graduation_year=2019, degree_evidence="10th (SSC), Public High School", year_evidence="2019"),
            ExtractedEducationRecord(degree="Intermediate (MPC)", institution="Junior College", graduation_year=2021, degree_evidence="Intermediate (MPC), Junior College", year_evidence="2021"),
        ],
    )
    text = "Education\nIntermediate (MPC), Junior College (2021)\n10th (SSC), Public High School (2019)\nSkills\nPython\n"
    res = _build_analysis_from_groq(parsed, text=text)
    assert res["education_records"] == []
    assert res["graduation_year"] is None

    res_fb = analyze_resume(text)
    assert res_fb["education_records"] == []
    assert res_fb["graduation_year"] is None


def test_phase5b_intermediate_mpc_marks_no_year():
    """2. Intermediate MPC with marks and no undergrad+ qualification returns empty education_records."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq
    from services.resume_extractor import analyze_resume

    text = "Education\nHigher Secondary Education (MPC)\nMarks: 964/1000\n\nSkills\nPython\n"
    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="Higher Secondary Education (MPC)", institution="", graduation_year=None, degree_evidence="Higher Secondary Education (MPC)", year_evidence=""),
        ],
    )
    res_groq = _build_analysis_from_groq(parsed, text=text)
    assert res_groq["education_records"] == []
    assert res_groq["graduation_year"] is None

    res_fb = analyze_resume(text)
    assert res_fb["education_records"] == []
    assert res_fb["graduation_year"] is None


def test_phase5b_btech_missing_year_remains_null():
    """3. Valid B.Tech without graduation year is preserved with graduation_year=None."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq
    from services.resume_extractor import analyze_resume

    text = "Education\nB.Tech in Computer Science, Engineering College\n\nSkills\nPython\n"
    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="B.Tech in Computer Science", institution="Engineering College", graduation_year=None, degree_evidence="B.Tech in Computer Science, Engineering College", year_evidence=""),
        ],
    )
    res_groq = _build_analysis_from_groq(parsed, text=text)
    assert len(res_groq["education_records"]) == 1
    assert res_groq["education_records"][0]["graduation_year"] is None
    assert res_groq["graduation_year"] is None

    res_fb = analyze_resume(text)
    assert len(res_fb["education_records"]) == 1
    assert res_fb["education_records"][0]["graduation_year"] is None
    assert res_fb["graduation_year"] is None


def test_phase5b_10th_intermediate_and_btech():
    """4. 10th + Intermediate + completed B.Tech retains ONLY B.Tech and selects B.Tech year."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    btech_year = CURRENT_YEAR - 1
    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="10th (SSC)", institution="High School", graduation_year=2019, degree_evidence="10th (SSC)", year_evidence="2019"),
            ExtractedEducationRecord(degree="Intermediate (MPC)", institution="Junior College", graduation_year=2021, degree_evidence="Intermediate (MPC)", year_evidence="2019 - 2021"),
            ExtractedEducationRecord(degree="B.Tech in Computer Science", institution="Engineering College", graduation_year=btech_year, degree_evidence="B.Tech in Computer Science", year_evidence=f"2021 - {btech_year}"),
        ],
    )
    text = (
        "Education\n"
        f"B.Tech in Computer Science, Engineering College (2021 - {btech_year})\n"
        "Intermediate (MPC), Junior College (2019 - 2021)\n"
        "10th (SSC), High School (2019)\n\n"
        "Skills\nPython\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert len(res["education_records"]) == 1
    assert res["education_records"][0]["degree"] == "B.Tech in Computer Science"
    assert res["graduation_year"] == btech_year
    assert res["candidate_category"] == "Graduated but not Experienced"


def test_phase5b_btech_and_completed_mtech():
    """5. B.Tech + completed M.Tech retains both and selects M.Tech year."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="B.Tech", institution="College A", graduation_year=2020, degree_evidence="B.Tech", year_evidence="2016 - 2020"),
            ExtractedEducationRecord(degree="M.Tech", institution="Institute B", graduation_year=2023, degree_evidence="M.Tech", year_evidence="2021 - 2023"),
        ],
    )
    text = "Education\nM.Tech, Institute B (2021 - 2023)\nB.Tech, College A (2016 - 2020)\nSkills\nPython\n"
    res = _build_analysis_from_groq(parsed, text=text)
    assert len(res["education_records"]) == 2
    assert res["graduation_year"] == 2023


def test_phase5b_10th_12th_and_pursuing_btech():
    """6. 10th + 12th + pursuing B.Tech retains ONLY B.Tech and preserves Fresher status."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    btech_expected = CURRENT_YEAR + 1
    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="10th (SSC)", institution="High School", graduation_year=2019, degree_evidence="10th (SSC)", year_evidence="2019"),
            ExtractedEducationRecord(degree="Intermediate (MPC)", institution="Junior College", graduation_year=2021, degree_evidence="Intermediate (MPC)", year_evidence="2021"),
            ExtractedEducationRecord(degree="B.Tech in CSE", institution="Engineering College", graduation_year=btech_expected, degree_evidence="B.Tech in CSE (Pursuing)", year_evidence=f"2023 - {btech_expected} (Expected)"),
        ],
    )
    text = (
        "Education\n"
        f"B.Tech in CSE, Engineering College (Pursuing, 2023 - {btech_expected} Expected)\n"
        "Intermediate (MPC), Junior College (2021)\n"
        "10th (SSC), High School (2019)\n\n"
        "Skills\nPython\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert len(res["education_records"]) == 1
    assert res["education_records"][0]["degree"] == "B.Tech in CSE"
    assert res["graduation_year"] == btech_expected
    assert res["candidate_category"] == "Fresher"


def test_phase5b_completed_btech_and_pursuing_mtech():
    """7. Completed B.Tech + pursuing M.Tech retains both and selects completed B.Tech year."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    mtech_expected = CURRENT_YEAR + 2
    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="B.Tech", institution="College A", graduation_year=2022, degree_evidence="B.Tech", year_evidence="2018 - 2022"),
            ExtractedEducationRecord(degree="M.Tech", institution="University B", graduation_year=mtech_expected, degree_evidence="M.Tech (Pursuing)", year_evidence=f"Expected {mtech_expected}"),
        ],
    )
    text = (
        "Education\n"
        f"M.Tech, University B (Pursuing, Expected {mtech_expected})\n"
        "B.Tech, College A (2018 - 2022)\n\n"
        "Skills\nPython\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert len(res["education_records"]) == 2
    assert res["graduation_year"] == 2022


def test_phase5b_btech_mtech_and_phd():
    """8. B.Tech + M.Tech + Ph.D. retains all 3 records and selects Ph.D. year."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="B.Tech", institution="College A", graduation_year=2018, degree_evidence="B.Tech", year_evidence="2014 - 2018"),
            ExtractedEducationRecord(degree="M.Tech", institution="Institute B", graduation_year=2020, degree_evidence="M.Tech", year_evidence="2018 - 2020"),
            ExtractedEducationRecord(degree="Ph.D. in AI", institution="University C", graduation_year=2024, degree_evidence="Ph.D. in AI", year_evidence="2020 - 2024"),
        ],
    )
    text = "Education\nPh.D. in AI, University C (2020 - 2024)\nM.Tech, Institute B (2018 - 2020)\nB.Tech, College A (2014 - 2018)\nSkills\nPython\n"
    res = _build_analysis_from_groq(parsed, text=text)
    assert len(res["education_records"]) == 3
    assert res["graduation_year"] == 2024


def test_phase5b_diploma_excluded_alongside_btech():
    """9. Diploma + B.Tech retains ONLY B.Tech in both Groq and fallback paths."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq
    from services.resume_extractor import analyze_resume

    btech_year = CURRENT_YEAR - 1
    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="Diploma in Computer Engineering", institution="State Polytechnic", graduation_year=2020, degree_evidence="Diploma in Computer Engineering", year_evidence="2017 - 2020"),
            ExtractedEducationRecord(degree="B.Tech in CSE", institution="Engineering College", graduation_year=btech_year, degree_evidence="B.Tech in CSE", year_evidence=f"2020 - {btech_year}"),
        ],
    )
    text = (
        "Education\n"
        f"B.Tech in CSE, Engineering College (2020 - {btech_year})\n"
        "Diploma in Computer Engineering, State Polytechnic (2017 - 2020)\n\n"
        "Skills\nPython\n"
    )
    res_groq = _build_analysis_from_groq(parsed, text=text)
    assert len(res_groq["education_records"]) == 1
    assert res_groq["education_records"][0]["degree"] == "B.Tech in CSE"
    assert res_groq["graduation_year"] == btech_year

    res_fb = analyze_resume(text)
    assert len(res_fb["education_records"]) == 1
    assert "B.Tech" in res_fb["education_records"][0]["degree"]
    assert res_fb["graduation_year"] == btech_year


def test_phase5b_fallback_extraction_12th_and_btech():
    """10. Local fallback extraction excludes 12th and retains ONLY B.Tech."""
    from services.resume_extractor import analyze_resume

    btech_year = CURRENT_YEAR - 1
    text = (
        "Education\n"
        f"B.Tech in Computer Science, State Engineering College (2021 - {btech_year})\n"
        "Higher Secondary Education (MPC), City Junior College (2019 - 2021)\n"
        "Marks: 964/1000\n\n"
        "Skills\n"
        "Python, SQL\n"
    )
    res = analyze_resume(text)
    assert len(res["education_records"]) == 1
    assert "B.Tech" in res["education_records"][0]["degree"]
    assert res["education_records"][0]["graduation_year"] == btech_year
    assert res["graduation_year"] == btech_year


def test_phase5b_certifications_separate_from_education():
    """11. Certifications stay separate and school-level records are excluded."""
    from services.groq_resume_extractor import (
        ExtractedCertificationRecord,
        ExtractedEducationRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    parsed = GroqResumeExtraction(
        graduation_year=2025,
        education_records=[
            ExtractedEducationRecord(degree="12th (HSC)", institution="Junior College", graduation_year=2020, degree_evidence="12th (HSC)", year_evidence="2020"),
            ExtractedEducationRecord(degree="B.Tech", institution="Engineering College", graduation_year=2024, degree_evidence="B.Tech", year_evidence="2020 - 2024"),
        ],
        certifications=[
            ExtractedCertificationRecord(certification_name="AWS Certified Developer", issuer="Amazon Web Services", year=2025, evidence="AWS Certified Developer (2025)"),
        ],
    )
    text = (
        "Education\nB.Tech, Engineering College (2020 - 2024)\n12th (HSC), Junior College (2020)\n\n"
        "Certifications\nAWS Certified Developer (2025)\n\n"
        "Skills\nPython\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert len(res["education_records"]) == 1
    assert res["education_records"][0]["degree"] == "B.Tech"
    assert len(res["certifications"]) == 1
    assert res["graduation_year"] == 2024


def test_phase5b_missing_or_ambiguous_completion_status():
    """12. Missing/ambiguous completion status (current year without completion wording) routes conservatively."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    mtech_expected = CURRENT_YEAR + 2
    parsed = GroqResumeExtraction(
        graduation_year=CURRENT_YEAR,
        education_records=[
            ExtractedEducationRecord(degree="B.Tech", institution="College A", graduation_year=CURRENT_YEAR, degree_evidence="B.Tech, College A", year_evidence=f"{CURRENT_YEAR - 4} - {CURRENT_YEAR}"),
            ExtractedEducationRecord(degree="M.Tech", institution="University B", graduation_year=mtech_expected, degree_evidence="M.Tech, University B (Pursuing)", year_evidence=f"Expected {mtech_expected}"),
        ],
    )
    text = (
        "Education\n"
        f"M.Tech, University B (Pursuing, Expected {mtech_expected})\n"
        f"B.Tech, College A ({CURRENT_YEAR - 4} - {CURRENT_YEAR})\n\n"
        "Skills\nPython\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert len(res["education_records"]) == 2
    assert res["graduation_year"] == mtech_expected
    assert res["candidate_category"] == "Fresher"


def test_phase5b_10th_12th_and_current_year_pursuing_btech():
    """Completed 10th + 12th are excluded and current-year pursuing B.Tech returns graduation_year=None and Fresher."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="10th (SSC)", institution="High School", graduation_year=2019, degree_evidence="10th (SSC)", year_evidence="2019"),
            ExtractedEducationRecord(degree="12th (HSC)", institution="Junior College", graduation_year=2021, degree_evidence="12th (HSC)", year_evidence="2021"),
            ExtractedEducationRecord(degree="B.Tech in CSE", institution="Engineering College", graduation_year=CURRENT_YEAR, degree_evidence="B.Tech in CSE (Pursuing)", year_evidence=f"{CURRENT_YEAR - 4} - {CURRENT_YEAR} (Pursuing)"),
        ],
    )
    text = (
        "Education\n"
        f"B.Tech in CSE, Engineering College ({CURRENT_YEAR - 4} - {CURRENT_YEAR}, Pursuing)\n"
        "12th (HSC), Junior College (2021)\n"
        "10th (SSC), High School (2019)\n\n"
        "Skills\nPython\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert len(res["education_records"]) == 1
    assert res["education_records"][0]["degree"] == "B.Tech in CSE"
    assert res["graduation_year"] is None
    assert res["candidate_category"] == "Fresher"


def test_phase5b_10th_12th_and_unknown_qualification_excluded():
    """School-level and unrecognized qualifications are excluded when no undergraduate+ degree exists."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    parsed = GroqResumeExtraction(
        graduation_year=2022,
        education_records=[
            ExtractedEducationRecord(degree="10th (SSC)", institution="High School", graduation_year=2019, degree_evidence="10th (SSC)", year_evidence="2019"),
            ExtractedEducationRecord(degree="12th (HSC)", institution="Junior College", graduation_year=2021, degree_evidence="12th (HSC)", year_evidence="2021"),
            ExtractedEducationRecord(degree="Foundation Program", institution="Open Academy", graduation_year=2022, degree_evidence="Foundation Program", year_evidence="2022"),
        ],
    )
    text = (
        "Education\n"
        "Foundation Program, Open Academy (2022)\n"
        "12th (HSC), Junior College (2021)\n"
        "10th (SSC), High School (2019)\n\n"
        "Skills\nPython\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert res["education_records"] == []
    assert res["graduation_year"] is None


def test_phase5b_10th_12th_current_year_pursuing_btech_and_future_pursuing_mtech():
    """Only B.Tech and M.Tech are retained; future pursuing M.Tech retains priority over current-year pursuing B.Tech."""
    from services.groq_resume_extractor import ExtractedEducationRecord, GroqResumeExtraction, _build_analysis_from_groq

    mtech_future = CURRENT_YEAR + 2
    parsed = GroqResumeExtraction(
        graduation_year=None,
        education_records=[
            ExtractedEducationRecord(degree="10th (SSC)", institution="High School", graduation_year=2018, degree_evidence="10th (SSC)", year_evidence="2018"),
            ExtractedEducationRecord(degree="12th (HSC)", institution="Junior College", graduation_year=2020, degree_evidence="12th (HSC)", year_evidence="2020"),
            ExtractedEducationRecord(degree="B.Tech", institution="College A", graduation_year=CURRENT_YEAR, degree_evidence="B.Tech (Pursuing)", year_evidence=f"Expected {CURRENT_YEAR}"),
            ExtractedEducationRecord(degree="M.Tech", institution="University B", graduation_year=mtech_future, degree_evidence="M.Tech (Pursuing)", year_evidence=f"Expected {mtech_future}"),
        ],
    )
    text = (
        "Education\n"
        f"M.Tech, University B (Pursuing, Expected {mtech_future})\n"
        f"B.Tech, College A (Pursuing, Expected {CURRENT_YEAR})\n"
        "12th (HSC), Junior College (2020)\n"
        "10th (SSC), High School (2018)\n\n"
        "Skills\nPython\n"
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert len(res["education_records"]) == 2
    assert {r["degree"] for r in res["education_records"]} == {"B.Tech", "M.Tech"}
    assert res["graduation_year"] == mtech_future
    assert res["candidate_category"] == "Fresher"


# --- Phase 5C regression tests: skill deduplication & canonicalization ---

@pytest.mark.parametrize(
    "inputs",
    [
        ["Transformer", "Transformer models"],
        ["Transformer models", "Transformer"],
        ["Transformers", "Transformer models"],
        ["Transformer model", "Transformer models"],
        ["Transformer", "Transformer model"],
        ["Transformer model", "Transformer"],
        ["Transformers", "Transformer model"],
        ["Transformer model", "Transformers"],
    ],
)
def test_phase5c_transformer_variants_deduplicate_to_transformer_models(inputs):
    """Equivalent Transformer forms deduplicate to a single 'Transformer models' entry regardless of order."""
    from services.resume_extractor import _dedupe_skills

    assert _dedupe_skills(inputs) == ["Transformer models"]


def test_phase5c_explicit_postgres_and_k8s_aliases():
    """Postgres -> PostgreSQL and K8s -> Kubernetes deduplicate cleanly without merging Mongo."""
    from services.resume_extractor import _dedupe_skills

    assert _dedupe_skills(["Postgres", "PostgreSQL"]) == ["PostgreSQL"]
    assert _dedupe_skills(["PostgreSQL", "Postgres"]) == ["PostgreSQL"]
    assert _dedupe_skills(["K8s", "Kubernetes"]) == ["Kubernetes"]
    assert _dedupe_skills(["Kubernetes", "K8s"]) == ["Kubernetes"]
    assert _dedupe_skills(["Mongo", "MongoDB"]) == ["Mongo", "MongoDB"]


def test_phase5c_distinct_versions_remain_separate():
    """Distinct technology versions (HTML/HTML5, CSS/CSS3, Python 2/Python 3) must remain separate."""
    from services.resume_extractor import _dedupe_skills

    assert _dedupe_skills(["HTML", "HTML5", "CSS", "CSS3"]) == ["HTML", "HTML5", "CSS", "CSS3"]
    assert _dedupe_skills(["Python 2", "Python 3"]) == ["Python 2", "Python 3"]


def test_phase5c_cross_section_merge_deduplicates_transformers():
    """Direct skills with 'Transformers' and project skills with 'Transformer models' produce one entry in all_skills."""
    from services.groq_resume_extractor import (
        ExtractedProject,
        ExtractedSkillRecord,
        GroqResumeExtraction,
        _build_analysis_from_groq,
    )

    text = (
        "Skills\n"
        "Python, Transformers\n\n"
        "Projects\n"
        "Legal QA\n"
        "• Built pipeline using Transformer models and PyTorch.\n"
    )
    parsed = GroqResumeExtraction(
        direct_skills=["Python", "Transformers"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Python", evidence="Python, Transformers", source_section="skills"),
            ExtractedSkillRecord(skill_name="Transformers", evidence="Python, Transformers", source_section="skills"),
        ],
        projects=[
            ExtractedProject(
                project_name="Legal QA",
                description="Built pipeline using Transformer models and PyTorch.",
                technologies=["PyTorch"],
                models_or_algorithms=["Transformer models"],
            )
        ],
    )
    res = _build_analysis_from_groq(parsed, text=text)
    transformer_entries = [s for s in res["all_skills"] if "transformer" in s.lower()]
    assert transformer_entries == ["Transformer models"]


# --- Top 5 Skills regression tests ---

def test_top5_more_than_five_programming_languages():
    """1. When >5 programming languages exist, Top 5 contains only languages ranked by evidence."""
    from services.resume_extractor import _select_top_five_skills, parse_resume_sections

    text = (
        "Experience\n"
        "Software Engineer | Acme Corp | 2022 - Present\n"
        "• Built services in Python, Java, and Go.\n\n"
        "Projects\n"
        "Compiler Tool\n"
        "• Implemented parser in C++ and Rust.\n\n"
        "Skills\n"
        "Python, Java, Go, C++, Rust, Ruby, PHP\n"
    )
    sections = parse_resume_sections(text)
    skills = ["Python", "Java", "Go", "C++", "Rust", "Ruby", "PHP"]
    top = _select_top_five_skills(skills, sections=sections)
    assert len(top) == 5
    assert set(top[:3]) == {"Python", "Java", "Go"}
    assert set(top[3:5]) == {"C++", "Rust"}


def test_top5_multiple_languages_and_frameworks():
    """2. Languages outrank frameworks even if frameworks have higher section weight."""
    from services.resume_extractor import _select_top_five_skills, parse_resume_sections

    text = (
        "Experience\n"
        "Backend Engineer | Acme Corp | 2022 - Present\n"
        "• Built APIs with Django and React.\n\n"
        "Skills\n"
        "Python, Java, TypeScript, Django, React, Flask\n"
    )
    sections = parse_resume_sections(text)
    skills = ["Django", "React", "Flask", "Python", "Java", "TypeScript"]
    top = _select_top_five_skills(skills, sections=sections)
    assert len(top) == 5
    assert set(top[:3]) == {"Python", "Java", "TypeScript"}
    assert set(top[3:5]) == {"Django", "React"}


def test_top5_two_languages_two_frameworks_and_other_skills():
    """3. 2 languages + 2 frameworks + multiple other skills selects 2 languages, 2 frameworks, and highest-scored other skill."""
    from services.resume_extractor import _select_top_five_skills, parse_resume_sections

    text = (
        "Experience\n"
        "Cloud Engineer | Acme Corp | 2022 - Present\n"
        "• Deployed containers with Docker and Kubernetes.\n\n"
        "Skills\n"
        "Python, JavaScript, React, Node.js, Docker, AWS, Git, MySQL\n"
    )
    sections = parse_resume_sections(text)
    skills = ["Python", "JavaScript", "React", "Node.js", "Docker", "AWS", "Git", "MySQL"]
    top = _select_top_five_skills(skills, sections=sections)
    assert top[:2] == ["JavaScript", "Python"]
    assert set(top[2:4]) == {"React", "Node.js"}
    assert top[4] == "Docker"


def test_top5_fewer_than_five_skills():
    """4. Fewer than 5 valid skills returns only the available skills."""
    from services.resume_extractor import _select_top_five_skills

    assert _select_top_five_skills(["Docker", "Python", "React"]) == ["Python", "React", "Docker"]
    assert _select_top_five_skills([]) == []


def test_top5_duplicate_skill_normalization():
    """5. Duplicate/variant skills are normalized and deduplicated before Top 5 selection."""
    from services.resume_extractor import _select_top_five_skills

    top = _select_top_five_skills(["python", "Python", "Postgres", "PostgreSQL", "K8s", "Kubernetes", "ReactJS", "React"])
    assert len(top) == 4
    assert top == ["Python", "React", "Kubernetes", "PostgreSQL"]


def test_top5_unknown_valid_technical_skills():
    """6. Unknown valid technical skills fall into Priority 3 (Other Technical Skills)."""
    from services.resume_extractor import _select_top_five_skills, parse_resume_sections

    text = (
        "Experience\n"
        "Automation Engineer | Acme Corp | 2022 - Present\n"
        "• Programmed BACnet controllers and Pulumi stacks.\n\n"
        "Skills\n"
        "Python, React, BACnet, Pulumi, Git\n"
    )
    sections = parse_resume_sections(text)
    top = _select_top_five_skills(["Python", "React", "BACnet", "Pulumi", "Git"], sections=sections)
    assert top[:2] == ["Python", "React"]
    assert set(top[2:]) == {"BACnet", "Pulumi", "Git"}


def test_top5_unsupported_skills_excluded():
    """7. Unsupported/ungrounded skills rejected by Groq grounding never enter all_skills or top_skills."""
    from services.groq_resume_extractor import ExtractedSkillRecord, GroqResumeExtraction, _build_analysis_from_groq

    text = "Skills\nPython, FastAPI\n"
    parsed = GroqResumeExtraction(
        direct_skills=["Python", "FastAPI", "Rust", "Communication"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name="Python", evidence="Python, FastAPI", source_section="skills"),
            ExtractedSkillRecord(skill_name="FastAPI", evidence="Python, FastAPI", source_section="skills"),
            ExtractedSkillRecord(skill_name="Rust", evidence="", source_section="experience"),
            ExtractedSkillRecord(skill_name="Communication", evidence="Python, FastAPI", source_section="skills"),
        ],
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert res["all_skills"] == ["Python", "FastAPI"]
    assert res["top_skills"] == ["Python", "FastAPI"]


def test_top5_groq_extraction_preserves_all_skills():
    """8 & 10. Groq extraction preserves all_skills while selecting top_skills of length 5."""
    from services.groq_resume_extractor import ExtractedProject, ExtractedSkillRecord, GroqResumeExtraction, _build_analysis_from_groq

    text = (
        "Experience\n"
        "Software Engineer | Acme Corp | 2022 - Present\n"
        "• Built backend APIs with Python, Django, and Docker.\n\n"
        "Projects\n"
        "Web Portal\n"
        "• Developed UI using JavaScript, React, HTML5, and CSS3.\n\n"
        "Skills\n"
        "Python, JavaScript, Django, React, Docker, HTML5, CSS3, Git\n"
    )
    parsed = GroqResumeExtraction(
        direct_skills=["Python", "JavaScript", "Django", "React", "Docker", "HTML5", "CSS3", "Git"],
        direct_skill_records=[
            ExtractedSkillRecord(skill_name=s, evidence="Python, JavaScript, Django, React, Docker, HTML5, CSS3, Git", source_section="skills")
            for s in ("Python", "JavaScript", "Django", "React", "Docker", "HTML5", "CSS3", "Git")
        ],
        projects=[
            ExtractedProject(
                project_name="Web Portal",
                description="Developed UI using JavaScript, React, HTML5, and CSS3.",
                technologies=["JavaScript", "React", "HTML5", "CSS3"],
            )
        ],
    )
    res = _build_analysis_from_groq(parsed, text=text)
    assert set(res["all_skills"]) >= {"Python", "JavaScript", "Django", "React", "Docker", "HTML5", "CSS3", "Git"}
    assert len(res["all_skills"]) > 5
    assert len(res["top_skills"]) == 5
    assert set(res["top_skills"][:2]) == {"Python", "JavaScript"}
    assert set(res["top_skills"][2:4]) == {"Django", "React"}
    assert res["top_skills"][4] == "Docker"


def test_top5_local_fallback_preserves_all_skills():
    """9 & 10. Local fallback preserves all_skills while selecting top_skills of length 5."""
    from services.resume_extractor import analyze_resume

    text = (
        "Education\n"
        f"B.Tech in Computer Science ({CURRENT_YEAR - 1})\n\n"
        "Skills\n"
        "Python, Java, JavaScript, React, Django, Docker, Git, MySQL\n"
    )
    res = analyze_resume(text)
    assert len(res["all_skills"]) == 8
    assert len(res["top_skills"]) == 5
    assert set(res["top_skills"][:3]) == {"Python", "Java", "JavaScript"}
    assert set(res["top_skills"][3:5]) == {"React", "Django"}


def test_top5_frontend_binds_only_top_skills():
    """11. Frontend HTML and JS bind only top_skills in the primary skills display."""
    root = Path(__file__).resolve().parent.parent
    html_text = (root / "templates" / "index.html").read_text(encoding="utf-8")
    js_text = (root / "static" / "app.js").read_text(encoding="utf-8")

    assert 'id="resume_top_skills"' in html_text
    assert 'id="resume_direct_skills"' not in html_text
    assert 'id="resume_project_skills"' not in html_text
    assert "data.top_skills" in js_text
    assert "renderSkillChips('resume_top_skills'" in js_text
    assert "renderSkillChips('resume_direct_skills'" not in js_text


def test_top5_selection_is_deterministic():
    """12. Top 5 selection is deterministic regardless of input skill ordering."""
    from services.resume_extractor import _select_top_five_skills, parse_resume_sections

    text = (
        "Experience\n"
        "Developer | Acme Corp | 2022 - Present\n"
        "• Built services with Python, React, and Docker.\n\n"
        "Skills\n"
        "Python, Java, React, Django, Docker, Git\n"
    )
    sections = parse_resume_sections(text)
    order_a = ["Python", "Java", "React", "Django", "Docker", "Git"]
    order_b = list(reversed(order_a))
    assert _select_top_five_skills(order_a, sections=sections) == _select_top_five_skills(order_b, sections=sections)
