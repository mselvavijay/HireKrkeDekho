import io
import re
from typing import Any

import fitz
from docx import Document

from .schema import RESUME_SCHEMA

MODEL = "openai/gpt-oss-120b"
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 30000

SECTION_HEADING_RE = re.compile(
    r"(?im)^\s*(SUMMARY|PROFILE|CAREER OBJECTIVE|OBJECTIVE|"
    r"EDUCATION|ACADEMIC DETAILS|SKILLS|TECHNICAL SKILLS|"
    r"PROJECTS|ACADEMIC PROJECTS|EXPERIENCE|WORK EXPERIENCE|"
    r"INTERNSHIPS|CERTIFICATIONS|ACHIEVEMENTS|PUBLICATIONS|"
    r"POSITIONS OF RESPONSIBILITY)\s*:?\s*$"
)
EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{7,}\d)(?!\w)")
URL_RE = re.compile(r"(?i)\b(?:https?://|www\.)\S+|\b(?:github\.com|linkedin\.com)/\S+")

SYSTEM_PROMPT = """
You are a careful resume information extraction engine.
Extract information only when supported by the supplied resume text.
Do not invent employers, job titles, dates, graduation years, technologies,
project results, metrics, or achievements.

Rules:
- Return only the fields in the supplied JSON schema.
- Use empty arrays when information is absent.
- Use null for unknown scalar values.
- candidate_category:
  * Fresher: no meaningful full-time professional experience is stated.
  * Experienced: professional work experience is stated.
  * Student: currently studying and category cannot confidently be called Fresher.
  * Unknown: insufficient evidence.
- graduation_year is the expected or stated graduation year only when explicit.
- target_role should be null unless a target role is explicitly stated.
- Separate programming languages, frameworks, tools/libraries, and concepts.
- Do not classify every keyword as a framework. For example, Python and Java
  are programming languages; React and Express are frameworks/libraries;
  Git and VS Code are tools; NLP and REST APIs are concepts.
- In projects, preserve the actual project name, domain, technologies,
  contributions and measurable results. Do not invent metrics.
- Put internships and employment under experience when the resume explicitly
  describes them as work/internship experience. Do not put academic projects there.
- achievements should contain explicit awards, accomplishments or notable
  competitive results. Do not duplicate ordinary skills.
- interview_context must be evidence-based. strongest_skills should contain
  up to five well-supported skills, not guesses.
- interview_focus should list 3 to 6 concise, evidence-based interview focus
  areas derived from the candidate's actual skills, work/internship
  experience, project technologies, project contributions, and primary domains
  (return an empty array only when the document is invalid or lacks
  supporting evidence).
- The input has had its header/contact information removed for privacy.
"""

def extract_pdf_text(file_bytes: bytes) -> str:
    pages: list[str] = []
    with fitz.open(stream=file_bytes, filetype="pdf") as pdf:
        for page_number, page in enumerate(pdf, start=1):
            page_text = page.get_text("text")
            if page_text.strip():
                pages.append(f"--- Page {page_number} ---\n{page_text}")
    return "\n\n".join(pages).strip()

def extract_docx_text(file_bytes: bytes) -> str:
    doc = Document(io.BytesIO(file_bytes))
    parts: list[str] = []
    for section in doc.sections:
        for paragraph in section.header.paragraphs:
            if paragraph.text.strip():
                parts.append(paragraph.text.strip())
    for paragraph in doc.paragraphs:
        if paragraph.text.strip():
            parts.append(paragraph.text.strip())
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    for section in doc.sections:
        for paragraph in section.footer.paragraphs:
            if paragraph.text.strip():
                parts.append(paragraph.text.strip())
    return "\n".join(parts).strip()

def clean_extracted_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(?<=[A-Za-z])-\s*\n\s*(?=[a-z])", "", text)
    lines = [line.strip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()

def mask_pii_before_groq(text: str) -> tuple[str, list[str]]:
    removed_items: list[str] = []
    heading = SECTION_HEADING_RE.search(text)
    if heading:
        body = text[heading.start():]
        removed_items.append("header/contact block")
    else:
        lines = text.splitlines()
        body = "\n".join(lines[6:]) if len(lines) > 6 else ""
        removed_items.append("first six header lines (no section heading found)")

    for label, pattern in (
        ("email address", EMAIL_RE),
        ("phone number", PHONE_RE),
        ("profile/website URL", URL_RE),
    ):
        body, count = pattern.subn("[REDACTED]", body)
        if count:
            removed_items.append(f"{label} ({count})")

    filtered_lines = []
    for line in body.splitlines():
        stripped = line.strip()
        if re.match(r"(?i)^(linkedin|github|email|phone|mobile|address|location)\s*:?\s*$", stripped):
            continue
        filtered_lines.append(line)

    return clean_extracted_text("\n".join(filtered_lines)), removed_items

def validate_extraction_shape(data: dict[str, Any]) -> None:
    expected = {
        "status", "candidate_category", "graduation_year", "target_role", "skills",
        "experience", "projects", "achievements", "interview_context"
    }
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError("Groq response does not match the expected top-level schema.")
    if not isinstance(data["skills"], dict):
        raise ValueError("Invalid skills object in Groq response.")
    for key in ("programming_languages", "frameworks", "tools_and_libraries", "concepts"):
        if not isinstance(data["skills"].get(key), list):
            raise ValueError(f"Invalid skills.{key} field in Groq response.")
    for key in ("experience", "projects", "achievements"):
        if not isinstance(data[key], list):
            raise ValueError(f"Invalid {key} field in Groq response.")
    if not isinstance(data["interview_context"], dict):
        raise ValueError("Invalid interview_context object in Groq response.")
