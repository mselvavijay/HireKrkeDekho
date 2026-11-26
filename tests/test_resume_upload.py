import io
import pytest
from fastapi.testclient import TestClient
from pathlib import Path

from app import app

client = TestClient(app)

# Helper to create an upload file tuple
def make_file(content: bytes, filename: str, content_type: str = "application/octet-stream"):
    return (filename, io.BytesIO(content), content_type)

# Mock extractor for successful extraction
@pytest.fixture(autouse=True)
def mock_extractor(monkeypatch):
    def fake_extract(filename, content):
        # Return a simple string based on filename extension for verification
        ext = Path(filename).suffix.lower()
        if ext == ".txt":
            return content.decode("utf-8")
        return "extracted text"
    monkeypatch.setattr("services.resume_extractor.extract_text_from_file", fake_extract)
    # Use the real normalize_text (no change needed)
    yield

def test_valid_txt_upload():
    txt = b"Hello world!\nThis is a test."
    files = {"file": make_file(txt, "test.txt", "text/plain")}
    response = client.post("/interview/upload-resume", files=files)
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["filename"] == "test.txt"
    assert data["extracted_text"] == "Hello world!\nThis is a test."
    assert data["character_count"] == len(data["extracted_text"])

def test_valid_pdf_upload():
    pdf_bytes = b"%PDF-1.4\n%EOF"
    files = {"file": make_file(pdf_bytes, "doc.pdf", "application/pdf")}
    response = client.post("/interview/upload-resume", files=files)
    assert response.status_code == 200
    data = response.json()
    assert data["file_type"] == "pdf"
    assert data["extracted_text"] == "extracted text"

def test_valid_docx_upload():
    docx_bytes = b"PK\x03\x04"  # minimal zip header to pass magic check
    files = {"file": make_file(docx_bytes, "resume.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
    response = client.post("/interview/upload-resume", files=files)
    assert response.status_code == 200
    data = response.json()
    assert data["file_type"] == "docx"
    assert data["extracted_text"] == "extracted text"

def test_unsupported_extension():
    files = {"file": make_file(b"data", "image.jpg", "image/jpeg")}
    response = client.post("/interview/upload-resume", files=files)
    assert response.status_code == 400
    assert "Unsupported file type" in response.json()["detail"]

def test_empty_file():
    files = {"file": make_file(b"", "empty.txt", "text/plain")}
    response = client.post("/interview/upload-resume", files=files)
    assert response.status_code == 400
    assert "Empty file" in response.json()["detail"]

def test_corrupted_pdf():
    # Monkeypatch to raise ValueError for this specific call
    def raise_error(filename, content):
        raise ValueError("Failed to read PDF")
    from services import resume_extractor
    original = resume_extractor.extract_text_from_file
    resume_extractor.extract_text_from_file = raise_error
    try:
        files = {"file": make_file(b"%PDF-invalid", "bad.pdf", "application/pdf")}
        response = client.post("/interview/upload-resume", files=files)
        assert response.status_code == 400
        assert "Failed to read PDF" in response.json()["detail"]
    finally:
        resume_extractor.extract_text_from_file = original

def test_corrupted_docx():
    def raise_error(filename, content):
        raise ValueError("Failed to read DOCX")
    from services import resume_extractor
    original = resume_extractor.extract_text_from_file
    resume_extractor.extract_text_from_file = raise_error
    try:
        files = {"file": make_file(b"PK\x03\x04", "bad.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
        response = client.post("/interview/upload-resume", files=files)
        assert response.status_code == 400
        assert "Failed to read DOCX" in response.json()["detail"]
    finally:
        resume_extractor.extract_text_from_file = original

def test_exact_5mb_file():
    size = 5 * 1024 * 1024
    content = b"a" * size
    files = {"file": make_file(content, "max.txt", "text/plain")}
    response = client.post("/interview/upload-resume", files=files)
    assert response.status_code == 200
    data = response.json()
    assert data["filename"] == "max.txt"
    assert data["character_count"] == len(data["extracted_text"])

def test_oversized_file():
    size = 5 * 1024 * 1024 + 1
    content = b"a" * size
    files = {"file": make_file(content, "too_big.txt", "text/plain")}
    response = client.post("/interview/upload-resume", files=files)
    assert response.status_code == 413
    assert "File too large" in response.json()["detail"]


def test_real_docx_extraction(monkeypatch):
    monkeypatch.undo()
    from docx import Document
    doc = Document()
    doc.add_heading("Experience", level=1)
    doc.add_paragraph("- Built FastAPI services")
    buf = io.BytesIO()
    doc.save(buf)
    files = {"file": make_file(buf.getvalue(), "real.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
    response = client.post("/interview/upload-resume", files=files)
    assert response.status_code == 200
    data = response.json()
    assert data["file_type"] == "docx"
    assert "Experience" in data["extracted_text"]
    assert "- Built FastAPI services" in data["extracted_text"]
    assert data["character_count"] == len(data["extracted_text"])


def test_real_corrupted_pdf_and_docx(monkeypatch):
    monkeypatch.undo()
    bad_pdf = client.post("/interview/upload-resume", files={"file": make_file(b"not a pdf", "bad.pdf", "application/pdf")})
    assert bad_pdf.status_code == 400
    assert "valid PDF" in bad_pdf.json()["detail"]

    bad_docx = client.post("/interview/upload-resume", files={"file": make_file(b"not a docx", "bad.docx", "application/octet-stream")})
    assert bad_docx.status_code == 400
    assert "Failed to read DOCX" in bad_docx.json()["detail"]

    mismatched_txt = client.post("/interview/upload-resume", files={"file": make_file(b"%PDF-1.4\nfake", "fake.txt", "text/plain")})
    assert mismatched_txt.status_code == 400


def test_scanned_pdf_and_whitespace_only_rejected(monkeypatch):
    monkeypatch.undo()
    from pypdf import PdfWriter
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


def test_normalize_text_and_unicode(monkeypatch):
    monkeypatch.undo()
    from services.resume_extractor import normalize_text
    assert normalize_text("  SUMMARY  \r\n\r\n\x00- Python\t\t& FastAPI\r\n") == "SUMMARY\n\n- Python & FastAPI"

    raw = b"\xef\xbb\xbf  SUMMARY  \r\n\r\n\r\n- Python\t\t& FastAPI\r\n- Bengaluru \xe2\x82\xb915LPA  \r\n\r\n"
    response = client.post("/interview/upload-resume", files={"file": make_file(raw, "unicode.txt", "text/plain")})
    assert response.status_code == 200
    data = response.json()
    expected = "SUMMARY\n\n- Python & FastAPI\n- Bengaluru \u20b915LPA"
    assert data["extracted_text"] == expected
    assert data["character_count"] == len(expected)
