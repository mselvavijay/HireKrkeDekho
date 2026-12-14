from datetime import datetime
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
- target_role should be extracted when a target role is explicitly stated (including in a summary or objective, e.g., "seeking for AI/ML role" -> "AI/ML"), and must be null when none is explicitly stated; never infer a target role from skills or projects.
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

SPELLING ERRORS AND TYPO HANDLING:
- Do not reject an otherwise valid resume merely because it contains spelling mistakes, grammatical errors, inconsistent capitalization, or formatting issues.
- Tolerate minor spelling mistakes when extracting resume information.
- Correct an obvious spelling mistake in a skill, technology, project domain, job title, or other field only when the intended term is strongly supported by surrounding context.
- Normalize clearly identifiable technology names to their standard spelling. For example, "Pyhton" to "Python" and "Machin Learning" to "Machine Learning".
- Never use spelling correction as a reason to invent or add information that is not supported by the resume.
- If a term is ambiguous, unfamiliar, or could refer to multiple technologies, do not guess its intended meaning.
- Preserve the original meaning, project details, employment information, dates, and achievements.
- Do not silently convert an uncertain keyword into a confirmed skill.
- Distinguish between a spelling correction and an actual skill inference.
- Minor spelling mistakes must not reduce the candidate's extraction completeness.
- If the document is readable and contains sufficient resume information, extract the supported information even when spelling errors are present.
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


_START_YEAR_RE = re.compile(r"(?<!\d)((?:19|20|21)\d{2})(?!\d)")


def _extract_start_year(duration: Any) -> int | None:
    if not isinstance(duration, str):
        return None
    match = _START_YEAR_RE.search(duration)
    return int(match.group(1)) if match else None


def flag_future_employment_records(data: dict[str, Any]) -> None:
    """Flag employment records whose start year is after the current calendar year."""
    current_year = datetime.now().year
    for record in data.get("experience", []):
        if not isinstance(record, dict):
            continue
        start_year = _extract_start_year(record.get("duration"))
        if start_year is not None and start_year > current_year:
            record["needs_review"] = True
            record["review_reason"] = "Employment start year is in the future."


_TARGET_ROLE_PATTERNS = (
    re.compile(
        r"(?i)\b(?:seeking|looking)\s+(?:for\s+)?(?:an?\s+)?"
        r"([A-Za-z0-9][A-Za-z0-9/+#.& -]{1,50}?)\s+(?:role|position|opportunity|opening)\b"
    ),
    re.compile(
        r"(?i)\b(?:target\s+role|role\s+sought)\s*[:\-]\s*"
        r"([A-Za-z0-9][A-Za-z0-9/+#.& -]{1,50}?)(?:\s*(?:[.,\n]|$))"
    ),
)


def extract_explicit_target_role(text: str) -> str | None:
    """Extract an explicitly stated target role from cleaned resume text."""
    if not isinstance(text, str) or not text.strip():
        return None
    for pattern in _TARGET_ROLE_PATTERNS:
        match = pattern.search(text)
        if match:
            role = " ".join(match.group(1).split()).strip(" -:,.")
            if role:
                return role
    return None


def _has_verified_experience(experience: Any) -> bool:
    if not isinstance(experience, list):
        return False
    for record in experience:
        if not isinstance(record, dict):
            continue
        if record.get("needs_review") is True:
            continue
        company = record.get("company")
        role = record.get("role")
        if isinstance(company, str) and company.strip() and isinstance(role, str) and role.strip():
            return True
    return False


def normalize_candidate_category(data: dict[str, Any]) -> None:
    """Enforce deterministic candidate_category rules using verified experience and graduation_year."""
    if _has_verified_experience(data.get("experience")):
        data["candidate_category"] = "Experienced"
        return

    grad_year = data.get("graduation_year")
    if isinstance(grad_year, int) and not isinstance(grad_year, bool):
        current_year = datetime.now().year
        data["candidate_category"] = "Student" if grad_year > current_year else "Fresher"
