import asyncio
from datetime import datetime
import json
import logging
import math
import os
import re
from typing import Any, Literal

import httpx
from pydantic import (
    BaseModel,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from services.resume_extractor import (
    EmploymentCandidateBlock,
    _BROAD_ROLE_KEYWORD_RE,
    _BULLET_PREFIX_RE,
    _DEGREE_COMPLETED_RE,
    _DEGREE_HINT_RE,
    _DUTY_ACTION_CLAUSE_RE,
    _EMPLOYMENT_DURATION_RE,
    _ONGOING_RANGE_RE,
    _PURSUING_HINT_RE,
    _RESPONSIBILITY_ACTION_START_RE,
    _TITLE_LEVEL_PREFIX_RE,
    _YEAR_RE,
    _SECTION_ALIASES,
    _build_local_candidate_record,
    _dedupe_primary_employment_blocks,
    _dates_match,
    _dedupe_preserve_order,
    _dedupe_skills,
    _select_top_five_skills,
    _determine_candidate_category,
    _extract_candidate_contact_details,
    _extract_experience_evidence,
    _extract_graduation_year,
    _extract_local_header_entities,
    _is_from_projects_or_skills,
    _is_likely_candidate_name,
    _is_genuine_experience_evidence,
    _is_grounded_in_text,
    _is_valid_technical_skill,
    _NEGATIVE_OR_SEEKING_EXPERIENCE_RE,
    _normalize_text_for_matching,
    _split_employment_blocks,
    _split_project_blocks,
    _strip_bullet_prefix,
    _verify_candidate_block_record,
    _verify_employer_in_block,
    _verify_title_in_block,
    _CALENDAR_DATE_RANGE_RE,
    _CORP_SUFFIX_RE,
    _is_employer_candidate_line,
    analyze_resume,
    parse_resume_sections,
    validate_no_emojis,
    validate_resume_content,
)

logger = logging.getLogger(__name__)

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_TIMEOUT_SECONDS = 20.0
GROQ_MAX_RETRY_WAIT_SECONDS = 5.0
_MAX_RESUME_CHARS = 24000

# A company/employer description line ("Acme builds products with X") is context,
# not candidate evidence for a skill.
_COMPANY_DESCRIPTION_RE = re.compile(
    r'^[A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*)*\s+'
    r'(?:builds?|develops?|provides?|offers?|specializes?|focuses?|operates?|delivers?|creates?|designs?)\b'
)

_SYSTEM_PROMPT = (
    "Extract structured resume data as JSON matching these exact keys:\n"
    "{\n"
    '  "candidate_category": "Fresher|Experienced|Graduated but not Experienced|Needs Review",\n'
    '  "graduation_year": int|null,\n'
    '  "experience_evidence": [str],\n'
    '  "employment_records": [\n'
    "    {\n"
    '      "block_id": str,\n'
    '      "job_title": str,\n'
    '      "employer": str,\n'
    '      "start_date": str,\n'
    '      "end_date": str,\n'
    '      "is_current": bool|null,\n'
    '      "title_evidence": str,\n'
    '      "employer_evidence": str,\n'
    '      "date_evidence": str,\n'
    '      "responsibility_evidence": [str]\n'
    "    }\n"
    "  ],\n"
    '  "education_records": [\n'
    "    {\n"
    '      "degree": str,\n'
    '      "institution": str,\n'
    '      "graduation_year": int|null,\n'
    '      "degree_evidence": str,\n'
    '      "year_evidence": str\n'
    "    }\n"
    "  ],\n"
    '  "certifications": [\n'
    "    {\n"
    '      "certification_name": str,\n'
    '      "issuer": str,\n'
    '      "year": int|null,\n'
    '      "evidence": str\n'
    "    }\n"
    "  ],\n"
    '  "direct_skills": [\n'
    "    {\n"
    '      "skill_name": str,\n'
    '      "evidence": str,\n'
    '      "source_section": str\n'
    "    }\n"
    "  ],\n"
    '  "projects": [\n'
    "    {\n"
    '      "project_name": str,\n'
    '      "description": str,\n'
    '       "domain": str,\n'
    '      "technologies": [str],\n'
    '      "models_or_algorithms": [str],\n'
    '      "features_or_contributions": [str],\n'
    '      "reported_results": [str],\n'
    '      "quantitative_details": [str]\n'
    "    }\n"
    "  ]\n"
    '  "achievements": [str],\n'
    "}\n"
    "Rules:\n"
    "- Use only facts explicitly stated in the resume; never invent graduation years, experience, skills, features, or metrics.\n"
    "- In employment_records: extract each verifiable professional employment or internship entry. When Candidate Employment Blocks are provided with block_id values in the input, set block_id to the exact matching block_id; otherwise leave block_id empty. Never invent block IDs. If an entry lists only a title and dates, or only an employer and dates with responsibilities, extract the available fields and leave missing fields empty without inventing or inferring them. Copy exact snippets from the resume into title_evidence, employer_evidence, date_evidence, and responsibility_evidence without paraphrasing. Do not require all fields to appear on one continuous line; title, employer, and dates may appear on separate lines. When multiple roles appear under one employer, extract each distinct role separately. Set is_current to true only when the end date explicitly indicates current employment; otherwise leave it null for application-side verification.\n"
    "- In experience_evidence: include canonical evidence strings for verifiable professional employment or internship entries (e.g. 'Title, Employer, Dates', or 'Title, Dates' / 'Employer, Dates' when one entity is unstated). Never include general summary statements, skill claims, coursework, or academic/personal projects. If no professional employment is present, set experience_evidence to [] and employment_records to [].\n"
    "- In education_records: extract ONLY undergraduate and higher formal academic qualifications—specifically Undergraduate (e.g. B.Tech, B.E., B.Sc., B.Com., B.A., BCA, BBA, Bachelor's), Postgraduate (e.g. M.Tech, M.E., M.S., M.Sc., MCA, MBA, M.A., Master's), and Doctorate (e.g. Ph.D.). Do NOT include 10th, 12th, SSC, SSLC, HSC, Intermediate, MPC/BiPC, High School, Higher Secondary, or sub-undergraduate Diploma records. Extract each undergraduate or higher qualification even when academic years are missing; set graduation_year to the completed or expected graduation year (int|null), or null if no year is stated. Never infer dates from marks, percentages, unrelated dates, or other education records, and never invent institution names, streams, or completion statuses. Copy exact snippets from the resume into degree_evidence and year_evidence without paraphrasing.\n"
    "- In certifications: extract independent certifications, training, or licenses (e.g. AWS Certified, Coursera, PMP). Keep certifications strictly separate from education_records. NEVER use a certification date as graduation_year.\n"
    "- Set top-level graduation_year strictly based on degree completion/expected graduation from education_records, never from certifications or training courses. If no degree graduation year is present, set graduation_year to null.\n"
    "- For candidate_category: classify as 'Experienced' only when verifiable professional employment or internship entries are present in experience_evidence. If no professional experience is present, classify as 'Fresher', unless the resume explicitly confirms the degree was completed/graduated (in which case 'Graduated but not Experienced'). Never infer or assume that a degree is completed merely because it is listed under Education without graduation year or explicit degree-completion wording.\n"
    "- In direct_skills: extract genuine technical, professional, and domain competencies demonstrated across the resume—including Skills sections, Areas of Expertise, Highlights, Professional Summary, Experience/Internship responsibilities, Projects, and Certifications. For each skill, set skill_name to the canonical or extracted skill phrase, copy the verbatim supporting text snippet into evidence, and indicate the source_section (e.g. 'skills', 'experience', 'summary', 'projects', 'certifications'). Never extract standalone job titles (e.g. Senior Software Engineer, Architect, Manager), company/client names, or narrative duties/action verbs from employment experience (e.g. inspects, pick, shipping, support). Never include soft qualities (communication, teamwork), spoken natural languages, degree details, or grades.\n"
    "- For each project, include in technologies and models_or_algorithms ONLY technical skills explicitly mentioned in that project's text. Never infer or invent technologies not mentioned in the project. If a project does not state its technology stack, leave technologies empty.\n"
    "- For each project, extract its domain from an explicitly stated project category or description. Do not invent a domain when the resume does not provide sufficient evidence. If the domain is unclear or unsupported, return an empty string.\n"
    "- Use standard capitalization for technology names (e.g., Python not python, SQL not sql, JavaScript not javascript).\n"
    "- Use consistent canonical technology names across direct_skills and projects.\n"
    "- Keep distinct technologies and versions separate; never merge similar names like Java and JavaScript or HTML and HTML5.\n"
    "- Strip domain/category labels and URLs from project_name.\n"
    "- Keep implementation contributions in features_or_contributions and explicit performance/metric claims in reported_results without duplicating sentences.\n"
    "- Extract achievements only when the resume explicitly mentions awards, honors, competition results, academic distinctions, or other independently stated accomplishments. Do not convert ordinary project descriptions or responsibilities into achievements. If none are stated, return an empty list.\n"
    "- Return valid JSON only."

)

class ExtractedEmploymentRecord(BaseModel):
    block_id: str = ""
    job_title: str = ""
    employer: str = ""
    start_date: str = ""
    end_date: str = ""
    dates: str = ""
    is_current: bool | None = None
    title_evidence: str = ""
    employer_evidence: str = ""
    date_evidence: str = ""
    responsibility_evidence: list[str] = Field(default_factory=list)
    is_verified: bool = False
    canonical_evidence: str = ""

    @field_validator(
        "block_id",
        "job_title",
        "employer",
        "start_date",
        "end_date",
        "dates",
        "title_evidence",
        "employer_evidence",
        "date_evidence",
        mode="before",
    )
    @classmethod
    def _clean_str(cls, v: object) -> str:
        return v.strip() if isinstance(v, str) else ""

    @field_validator("responsibility_evidence", mode="before")
    @classmethod
    def _clean_resps(cls, v: object) -> list[str]:
        if not isinstance(v, list):
            return []
        return [item.strip() for item in v if isinstance(item, str) and item.strip()]

    @field_validator("is_current", mode="before")
    @classmethod
    def _validate_current(cls, v: object) -> bool | None:
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            value = v.strip().lower()
            if value in {"true", "1", "current", "present", "ongoing"}:
                return True
            if value in {"false", "0"}:
                return False
        return None


class ExtractedEducationRecord(BaseModel):
    degree: str = ""
    institution: str = ""
    graduation_year: int | None = None
    degree_evidence: str = ""
    year_evidence: str = ""

    @field_validator("degree", "institution", "degree_evidence", "year_evidence", mode="before")
    @classmethod
    def _clean_str(cls, v: object) -> str:
        return v.strip() if isinstance(v, str) else ""

    @field_validator("graduation_year", mode="before")
    @classmethod
    def _validate_year(cls, v: object) -> int | None:
        if v is None or v == "":
            return None
        if isinstance(v, bool):
            return None
        try:
            year = int(v)
        except (TypeError, ValueError):
            return None
        return year if 1950 <= year <= 2040 else None


class ExtractedCertificationRecord(BaseModel):
    certification_name: str = ""
    issuer: str = ""
    year: int | None = None
    evidence: str = ""

    @field_validator("certification_name", "issuer", "evidence", mode="before")
    @classmethod
    def _clean_str(cls, v: object) -> str:
        return v.strip() if isinstance(v, str) else ""

    @field_validator("year", mode="before")
    @classmethod
    def _validate_year(cls, v: object) -> int | None:
        if v is None or v == "":
            return None
        if isinstance(v, bool):
            return None
        try:
            year = int(v)
        except (TypeError, ValueError):
            return None
        return year if 1950 <= year <= 2040 else None


class ExtractedProject(BaseModel):
    project_name: str = ""
    description: str = ""
    domain: str = ""
    technologies: list[str] = Field(default_factory=list)
    models_or_algorithms: list[str] = Field(default_factory=list)
    features_or_contributions: list[str] = Field(default_factory=list)
    reported_results: list[str] = Field(default_factory=list)
    quantitative_details: list[str] = Field(default_factory=list)

    @field_validator("project_name", "description", mode="before")
    @classmethod
    def _clean_str(cls, v: object) -> str:
        return v.strip() if isinstance(v, str) else ""

    @field_validator(
        "technologies",
        "models_or_algorithms",
        "features_or_contributions",
        "reported_results",
        "quantitative_details",
        mode="before",
    )
    @classmethod
    def _clean_str_list(cls, v: object) -> list[str]:
        if not isinstance(v, list):
            return []
        return _dedupe_preserve_order([item.strip() for item in v if isinstance(item, str) and item.strip()])


class ExtractedSkillRecord(BaseModel):
    skill_name: str = ""
    evidence: str = ""
    source_section: str = ""

    @field_validator("skill_name", "evidence", "source_section", mode="before")
    @classmethod
    def _clean_str(cls, v: object) -> str:
        return v.strip() if isinstance(v, str) else ""


class GroqResumeExtraction(BaseModel):
    candidate_category: Literal[
        "Fresher",
        "Experienced",
        "Graduated but not Experienced",
        "Needs Review",
    ] = "Needs Review"
    graduation_year: int | None = None
    experience_evidence: list[str] = Field(default_factory=list)
    employment_records: list[ExtractedEmploymentRecord] = Field(default_factory=list)
    education_records: list[ExtractedEducationRecord] = Field(default_factory=list)
    certifications: list[ExtractedCertificationRecord] = Field(default_factory=list)
    direct_skills: list[str] = Field(default_factory=list)
    direct_skill_records: list[ExtractedSkillRecord] = Field(default_factory=list)
    projects: list[ExtractedProject] = Field(default_factory=list)
    achievements: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _populate_skill_records(cls, data: Any) -> Any:
        if isinstance(data, dict):
            raw_skills = data.get("direct_skills")
            if isinstance(raw_skills, list) and not data.get("direct_skill_records"):
                records = [item for item in raw_skills if isinstance(item, dict) and item.get("skill_name")]
                if records:
                    data["direct_skill_records"] = records
        return data

    @field_validator("graduation_year", mode="before")
    @classmethod
    def _validate_year(cls, v: object) -> int | None:
        if v is None or v == "":
            return None
        if isinstance(v, bool):
            return None
        try:
            year = int(v)
        except (TypeError, ValueError):
            return None
        return year if 1950 <= year <= 2040 else None

    @field_validator("experience_evidence", mode="before")
    @classmethod
    def _clean_list(cls, v: object) -> list[str]:
        if not isinstance(v, list):
            return []
        return [item.strip() for item in v if isinstance(item, str) and item.strip()]

    @field_validator("direct_skills", mode="before")
    @classmethod
    def _clean_direct_skills(cls, v: object) -> list[str]:
        if not isinstance(v, list):
            return []
        res = []
        for item in v:
            if isinstance(item, str) and item.strip():
                res.append(item.strip())
            elif isinstance(item, dict) and item.get("skill_name"):
                res.append(str(item["skill_name"]).strip())
        return res

    @field_validator("direct_skill_records", mode="before")
    @classmethod
    def _clean_skill_records(cls, v: object) -> list:
        if not isinstance(v, list):
            return []
        return v

    @field_validator("employment_records", "education_records", "certifications", mode="before")
    @classmethod
    def _clean_record_lists(cls, v: object) -> list:
        if not isinstance(v, list):
            return []
        return v






def _match_groq_record_to_block(
    rec: ExtractedEmploymentRecord,
    block: EmploymentCandidateBlock,
    all_blocks: list[EmploymentCandidateBlock],
) -> bool:
    """Safely associate a Groq record with an application candidate block.

    Rules:
    1. If rec has a block_id matching an application-generated ID:
       - Associate with block only if rec.block_id == block.block_id.
       - If rec.block_id matches another valid application block, reject (belongs to other block).
       - If rec.block_id is unknown/invented by Groq, reject association.
    2. Fallback to candidate date:
       - Require non-empty, complete parseable date range matching block.date_str.
       - A record with empty dates must never match any block.
       - If multiple blocks share identical dates, dates alone must not determine ownership;
         require unique entity (title or employer) header match for this block among colliding blocks.
    """
    valid_block_ids = {b.block_id for b in all_blocks}
    if rec.block_id:
        if rec.block_id not in valid_block_ids:
            return False
        return rec.block_id == block.block_id

    cand_date = rec.date_evidence or rec.dates or f"{rec.start_date} to {rec.end_date}".strip(" to")
    if not cand_date:
        return False

    date_matches, _ = _dates_match(cand_date, block.date_str, allow_missing_candidate=False)
    if not date_matches:
        return False

    cand_title = rec.title_evidence or rec.job_title
    cand_emp = rec.employer_evidence or rec.employer

    # If the candidate block has header lines and rec provides title/employer, verify they do not conflict
    if cand_title and block.headers:
        t_ok, _ = _verify_title_in_block(cand_title, block)
        if not t_ok:
            # Also check if title is in block header text directly
            norm_cand_t = _normalize_text_for_matching(cand_title)
            norm_b_h = _normalize_text_for_matching(block.header_text)
            if not (norm_cand_t and norm_cand_t in norm_b_h):
                return False
    if cand_emp and block.headers:
        e_ok, _, _ = _verify_employer_in_block(cand_emp, block)
        if not e_ok and (block.parent_employer or _extract_local_header_entities(block.headers)[1]):
            norm_cand_e = _normalize_text_for_matching(cand_emp)
            norm_b_h = _normalize_text_for_matching(block.header_text)
            norm_p_e = _normalize_text_for_matching(block.parent_employer)
            if not (norm_cand_e in norm_b_h or norm_cand_e in norm_p_e):
                return False

    # Check for date collisions across candidate blocks
    colliding_blocks = [
        b for b in all_blocks
        if _dates_match(cand_date, b.date_str, allow_missing_candidate=False)[0]
    ]

    if len(colliding_blocks) > 1:
        # Multiple blocks have identical dates: dates alone must not determine ownership.
        def _entity_matches(b: EmploymentCandidateBlock) -> bool:
            t_ok, _ = _verify_title_in_block(cand_title, b) if cand_title else (False, "")
            e_ok, _, _ = _verify_employer_in_block(cand_emp, b) if cand_emp else (False, "", "")
            # If cand_title is provided, it must verify against b (cannot match a different role under same employer)
            if cand_title and not t_ok:
                return False
            # If cand_emp is provided, check for explicit employer conflict
            if cand_emp and not e_ok:
                # If b has an explicit local employer that conflicts with cand_emp, reject
                _, local_emp, _ = _extract_local_header_entities(b.headers)
                if local_emp and _normalize_text_for_matching(local_emp) != _normalize_text_for_matching(cand_emp):
                    return False
                # If b has parent employer that conflicts with cand_emp, reject
                if b.parent_employer and b.parent_employer_normalized != _normalize_text_for_matching(cand_emp):
                    return False
                # If b simply lacks employer context, unique title match is sufficient
                if not t_ok:
                    return False
            return bool(t_ok or e_ok)

        entity_matching_blocks = [b for b in colliding_blocks if _entity_matches(b)]
        if len(entity_matching_blocks) != 1 or entity_matching_blocks[0].block_id != block.block_id:
            return False

    return True


def _derive_block_responsibilities(
    block: EmploymentCandidateBlock,
    candidate_blocks: list[EmploymentCandidateBlock],
    exp_lines: list[str],
) -> list[str]:
    responsibilities = list(block.responsibilities)
    if responsibilities:
        return responsibilities

    normalized_headers = [_normalize_text_for_matching(line) for line in block.headers]
    header_occurrences: list[int] = []
    for start in range(len(exp_lines) - len(block.headers) + 1):
        if _BULLET_PREFIX_RE.match(exp_lines[start]):
            continue
        if all(
            _normalize_text_for_matching(_strip_bullet_prefix(exp_lines[start + offset]).strip())
            == normalized_headers[offset]
            for offset in range(len(block.headers))
        ):
            header_occurrences.append(start)

    matching_header_blocks_before = sum(
        1
        for prior in candidate_blocks[:candidate_blocks.index(block)]
        if [_normalize_text_for_matching(line) for line in prior.headers] == normalized_headers
    )
    if not header_occurrences:
        return responsibilities

    header_start = header_occurrences[min(matching_header_blocks_before, len(header_occurrences) - 1)]
    for line in exp_lines[header_start + len(block.headers):header_start + len(block.headers) + 8]:
        line = line.strip()
        if not line:
            break
        if _BULLET_PREFIX_RE.match(line):
            candidate = _strip_bullet_prefix(line).strip()
            if _normalize_text_for_matching(candidate) in normalized_headers:
                continue
            responsibilities.append(candidate)
        elif _RESPONSIBILITY_ACTION_START_RE.match(line):
            responsibilities.append(line)
        else:
            break
    return responsibilities


def _recover_unmatched_groq_record(
    rec: ExtractedEmploymentRecord,
    sections: dict[str, list[str]],
    project_names: set[str],
    recovered_idx: int = 0,
) -> tuple[dict | None, str | None]:
    """Recover an unmatched record only from a structured Experience header.

    shortcut: recovered_idx is accepted for call-site compatibility and ignored; remove it once
    callers stop passing it.
    """
    exp_lines = (sections.get('experience', []) or []) + (sections.get('internships', []) or [])
    if not exp_lines:
        return None, None

    cand_title = (rec.title_evidence or rec.job_title or "").strip()
    cand_emp = (rec.employer_evidence or rec.employer or "").strip()
    cand_date = (rec.date_evidence or f"{rec.start_date} to {rec.end_date}".strip(" to")).strip()

    if not cand_title or not cand_emp:
        return None, None

    if cand_title and _is_from_projects_or_skills(cand_title, sections, project_names):
        return None, None
    if cand_emp and _is_from_projects_or_skills(cand_emp, sections, project_names):
        return None, None

    candidate_blocks = [
        block
        for section in ("experience", "internships")
        for block in _split_employment_blocks(
            sections.get(section, []) or [],
            include_undated=True,
        )
    ]
    matching_blocks: list[EmploymentCandidateBlock] = []
    for block in candidate_blocks:
        header_title, header_employer, _ = _extract_local_header_entities(block.headers)
        if not header_title or not header_employer:
            continue

        title_header = EmploymentCandidateBlock(
            block_id=block.block_id,
            headers=[header_title],
            date_str="",
            responsibilities=[],
        )
        employer_header = EmploymentCandidateBlock(
            block_id=block.block_id,
            headers=[header_employer],
            date_str="",
            responsibilities=[],
        )
        title_ok, _ = _verify_title_in_block(cand_title, title_header)
        employer_ok, _, _ = _verify_employer_in_block(cand_emp, employer_header)
        if not title_ok or not employer_ok:
            continue
        if cand_date and (
            not block.date_str
            or not _dates_match(cand_date, block.date_str, allow_missing_candidate=False)[0]
        ):
            continue
        matching_blocks.append(block)

    if len(matching_blocks) != 1:
        # Zero matches: no reliable block. Multiple matches: ambiguous, and list position is not evidence.
        return None, None

    block = matching_blocks[0]
    responsibilities = _derive_block_responsibilities(block, candidate_blocks, exp_lines)

    recovery_block = EmploymentCandidateBlock(
        block_id=block.block_id,
        headers=block.headers,
        date_str=block.date_str,
        responsibilities=responsibilities,
        raw_lines=block.raw_lines,
        parent_employer=block.parent_employer,
        parent_employer_evidence=block.parent_employer_evidence,
        start_line_idx=block.start_line_idx,
        end_line_idx=block.end_line_idx,
    )

    rec_dict = rec.model_dump()
    canon = _verify_candidate_block_record(
        rec_dict, recovery_block, sections=sections, project_names=project_names
    )
    if not canon or not rec_dict.get("is_verified"):
        return None, None
    if not rec_dict.get("is_title_verified") or not rec_dict.get("is_employer_verified"):
        return None, None

    rec_dict["block_id"] = recovery_block.block_id
    return rec_dict, canon


def _recover_homogeneous_group(
    records: list[ExtractedEmploymentRecord],
    sections: dict[str, list[str]],
    project_names: set[str],
    used_block_ids: set[str] | None = None,
) -> list[tuple[dict, str]] | None:
    """Recover a group of identical undated records only when blocks are indistinguishable.

    Attribution inside the group is not asserted: each record receives the responsibilities derived
    from its own block occurrence, and the group union is preserved.
    """
    if len(records) < 2:
        return None
    if any((r.date_evidence or r.start_date or r.end_date) for r in records):
        return None

    cand_title = (records[0].title_evidence or records[0].job_title or "").strip()
    cand_emp = (records[0].employer_evidence or records[0].employer or "").strip()
    if not cand_title or not cand_emp:
        return None
    norm_title = _normalize_text_for_matching(cand_title)
    norm_emp = _normalize_text_for_matching(cand_emp)
    for r in records[1:]:
        other_title = _normalize_text_for_matching((r.title_evidence or r.job_title or "").strip())
        other_emp = _normalize_text_for_matching((r.employer_evidence or r.employer or "").strip())
        if other_title != norm_title or other_emp != norm_emp:
            return None

    if _is_from_projects_or_skills(cand_title, sections, project_names):
        return None
    if _is_from_projects_or_skills(cand_emp, sections, project_names):
        return None

    exp_lines = (sections.get('experience', []) or []) + (sections.get('internships', []) or [])
    if not exp_lines:
        return None

    candidate_blocks = [
        block
        for section in ("experience", "internships")
        for block in _split_employment_blocks(
            sections.get(section, []) or [],
            include_undated=True,
        )
    ]
    eligible: list[EmploymentCandidateBlock] = []
    for block in candidate_blocks:
        if used_block_ids and block.block_id in used_block_ids:
            continue
        header_title, header_employer, _ = _extract_local_header_entities(block.headers)
        if not header_title or not header_employer:
            continue
        title_header = EmploymentCandidateBlock(
            block_id=block.block_id, headers=[header_title], date_str="", responsibilities=[]
        )
        employer_header = EmploymentCandidateBlock(
            block_id=block.block_id, headers=[header_employer], date_str="", responsibilities=[]
        )
        title_ok, _ = _verify_title_in_block(cand_title, title_header)
        employer_ok, _, _ = _verify_employer_in_block(cand_emp, employer_header)
        if not title_ok or not employer_ok:
            continue
        if block.date_str:
            continue
        eligible.append(block)

    if len(eligible) != len(records):
        return None
    if len({tuple(_normalize_text_for_matching(line) for line in b.headers) for b in eligible}) != 1:
        return None

    derived = [_derive_block_responsibilities(b, candidate_blocks, exp_lines) for b in eligible]
    recovery_block = EmploymentCandidateBlock(
        block_id=eligible[0].block_id,
        headers=eligible[0].headers,
        date_str="",
        responsibilities=derived[0],
    )

    recovered: list[tuple[dict, str]] = []
    for rec, responsibilities in zip(records, derived):
        rec_dict = rec.model_dump()
        canon = _verify_candidate_block_record(
            rec_dict, recovery_block, sections=sections, project_names=project_names
        )
        if not canon or not rec_dict.get("is_verified"):
            return None
        if not rec_dict.get("is_title_verified") or not rec_dict.get("is_employer_verified"):
            return None
        rec_dict["responsibility_evidence"] = list(responsibilities)
        rec_dict["block_id"] = ""
        recovered.append((rec_dict, canon))
    return recovered


def _token_matches_with_plural(token: str, text: str) -> bool:
    """Conservatively match a token respecting technical word boundaries and standard English plurals."""
    if not token or not text:
        return False

    def _tech_match(tok: str) -> bool:
        pat = r'(?<![A-Za-z0-9_+#.-])' + re.escape(tok) + r'(?![A-Za-z0-9_+#]|\.(?=[A-Za-z0-9]))'
        return bool(re.search(pat, text, re.IGNORECASE))

    if _tech_match(token):
        return True
    # If candidate token is plural, check singular stem in text: e.g. APIs -> API, microservices -> microservice
    if token.endswith('s') and len(token) > 2 and not token.endswith('ss'):
        stems = [token[:-1]]
        if token.endswith(('ches', 'shes', 'xes', 'sses')):
            stems.append(token[:-2])
        for stem in stems:
            if _tech_match(stem):
                return True
    # If candidate token is singular, match plural in text: API -> APIs, container -> containers
    if not token.endswith('s'):
        pat_pl = r'(?<![A-Za-z0-9_+#.-])' + re.escape(token) + r'(?:s|es)(?![A-Za-z0-9_+#]|\.(?=[A-Za-z0-9]))'
        if re.search(pat_pl, text, re.IGNORECASE):
            return True
    return False


_COMMON_STOP_WORDS = {
    'a', 'an', 'the', 'in', 'on', 'at', 'to', 'for', 'of', 'with', 'by', 'as', 'is', 'it', 'or',
    'if', 'be', 'so', 'do', 'no', 'up', 'my', 'we', 'he', 'me', 'us', 'am', 'go'
}

_SKILL_EVIDENCE_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("postgresql", "postgres"),
    ("kubernetes", "k8s"),
    ("mongodb", "mongo"),
    ("scikit-learn", "sklearn"),
    ("react", "react.js", "reactjs"),
    ("node.js", "nodejs"),
    ("next.js", "nextjs"),
    ("vue.js", "vuejs"),
    ("express.js", "expressjs", "express"),
    ("rest apis", "rest api", "rest endpoints", "rest endpoint"),
    ("c++", "cpp"),
    ("c#", "csharp"),
    ("aws", "amazon web services"),
    ("gcp", "google cloud platform"),
    ("ci/cd", "cicd", "continuous integration", "continuous deployment"),
)

_SKILL_EVIDENCE_ALIASES: dict[str, tuple[str, ...]] = {
    alias: tuple(other for other in group if other != alias)
    for group in _SKILL_EVIDENCE_ALIAS_GROUPS
    for alias in group
}


def _skill_phrase_matches_evidence(candidate: str, norm_ev: str, raw_evidence: str) -> bool:
    """Check whether a single skill form (exact or alias) matches the evidence text."""
    norm_skill = _normalize_text_for_matching(candidate)
    words = norm_skill.split()
    if not words:
        return False

    # 1. Single-word candidates: boundary-aware token match with plural/singular support
    if len(words) == 1:
        if _token_matches_with_plural(words[0], norm_ev):
            return True

    # 2. Multi-word candidates: MUST match as an ordered contiguous phrase in sequence
    if len(words) > 1:
        token_patterns = []
        for w in words:
            if w.endswith('s') and len(w) > 2 and not w.endswith('ss'):
                stem = re.escape(w[:-1])
                token_patterns.append(rf'(?:{stem}|{re.escape(w)})')
            else:
                token_patterns.append(rf'{re.escape(w)}(?:s|es)?')
        ordered_phrase_pattern = (
            r'(?<![A-Za-z0-9_+#])'
            + r'[\s/_-]+'.join(token_patterns)
            + r'(?![A-Za-z0-9_+#]|\.(?=[A-Za-z0-9]))'
        )
        if re.search(ordered_phrase_pattern, norm_ev, re.IGNORECASE):
            return True

    # 3. Conservative acronym check:
    # Requires acronym to be >= 2 characters, NOT an English stop word,
    # and MUST appear as an explicit uppercase token in the original evidence text (e.g. 'NLP', 'REST', 'CI/CD')
    content_words = [w for w in re.split(r'[\s-]+', candidate) if w and w[0].isalpha()]
    if len(content_words) >= 2:
        acronym = ''.join(w[0] for w in content_words).upper()
        if len(acronym) >= 2 and acronym.lower() not in _COMMON_STOP_WORDS:
            if re.search(r'\b' + re.escape(acronym) + r'\b', raw_evidence):
                return True

    return False


def _is_skill_semantically_supported(skill: str, evidence: str) -> bool:
    """Verify that skill name is genuinely anchored in or semantically supported by the evidence snippet."""
    if not skill or not evidence:
        return False
    norm_ev = _normalize_text_for_matching(evidence)
    if _skill_phrase_matches_evidence(skill, norm_ev, evidence):
        return True

    # Check canonical technology aliases (e.g. PostgreSQL <-> Postgres, Kubernetes <-> K8s)
    alias_key = skill.strip().lower()
    for alias in _SKILL_EVIDENCE_ALIASES.get(alias_key, ()):
        if _skill_phrase_matches_evidence(alias, norm_ev, evidence):
            return True
    if (
        alias_key in {"node.js", "nodejs"}
        and re.search(r'(?<![A-Za-z0-9_])Node(?![A-Za-z0-9_+#]|\.(?=[A-Za-z0-9]))', evidence)
        and re.search(r'\b(?:express|npm|javascript|backend|service|server|runtime)\b', evidence, re.IGNORECASE)
    ):
        return True

    return False


def _is_local_skill_candidate_supported(candidate: str, text: str) -> bool:
    """Verify a locally extracted skill candidate against the original resume text.

    A candidate is supported only when it is grounded in the resume itself and is
    not sourced exclusively from a narrative duty clause (e.g. "Responsible for
    Kubernetes cluster maintenance"), which describes work performed rather than a
    declared competency. Groq is never used as evidence here.
    """
    if not text or not candidate:
        return True
    if not _is_grounded_in_text(candidate, text):
        return False
    for line in text.splitlines():
        if not _is_grounded_in_text(candidate, line):
            continue
        cleaned = _strip_bullet_prefix(line).strip()
        if cleaned and not _DUTY_ACTION_CLAUSE_RE.match(cleaned):
            if _COMPANY_DESCRIPTION_RE.match(cleaned) or _NEGATIVE_OR_SEEKING_EXPERIENCE_RE.search(cleaned):
                continue
            return True
    return False


def _build_analysis_from_groq(
    parsed: GroqResumeExtraction,
    text: str = "",
    candidate_blocks: list[EmploymentCandidateBlock] | None = None,
    sections: dict[str, list[str]] | None = None,
) -> dict:
    if sections is None:
        sections = parse_resume_sections(text) if text else {}

    from services.resume_extractor import (
        _normalize_skill,
        _skill_canonical_key,
        extract_direct_skills,
        extract_projects as extract_local_projects,
    )
    local_direct_skills = extract_direct_skills(sections) if sections else []

    skills_lines = sections.get("skills", []) if sections else []
    skills_section_text = " ".join(skills_lines).lower() if skills_lines else ""

    # Group all extracted skill records by normalized name to preserve multiple evidence snippets
    records_by_skill: dict[str, list[ExtractedSkillRecord]] = {}
    for rec in parsed.direct_skill_records:
        if rec.skill_name:
            k = _normalize_text_for_matching(rec.skill_name)
            records_by_skill.setdefault(k, []).append(rec)

    all_groq_candidates = _dedupe_preserve_order(
        parsed.direct_skills + [r.skill_name for r in parsed.direct_skill_records if r.skill_name]
    )

    groq_direct: list[str] = []
    for s in all_groq_candidates:
        if not _is_valid_technical_skill(s, sections=sections):
            continue

        norm_s = _normalize_text_for_matching(s)
        recs = records_by_skill.get(norm_s, [])

        is_in_skills_section = bool(
            skills_section_text and _is_grounded_in_text(s, skills_section_text)
        )

        if is_in_skills_section:
            groq_direct.append(s)
            continue

        # Skills outside a dedicated skills section need grounded semantic evidence.
        # Validate each evidence record independently; accept if at least one record provides valid semantic support.
        has_valid_evidence = False
        for rec in recs:
            ev = rec.evidence.strip() if rec.evidence else ""
            if not ev:
                continue
            if _PII_PLACEHOLDER_RE.search(ev):
                continue
            if _COMPANY_DESCRIPTION_RE.match(ev):
                continue
            if _NEGATIVE_OR_SEEKING_EXPERIENCE_RE.search(ev):
                continue
            if text and not _is_grounded_in_text(ev, text):
                continue
            if _is_skill_semantically_supported(s, ev):
                has_valid_evidence = True
                break

        if has_valid_evidence:
            groq_direct.append(s)

    possible_skills = groq_direct + local_direct_skills
    known_acronyms = {
        cleaned.lower()
        for raw in possible_skills
        if (cleaned := raw.strip(" •◦▪\t").rstrip("."))
        and 2 <= len(cleaned) <= 6
        and cleaned.isupper()
        and cleaned.isalpha()
    }
    groq_skill_keys = {
        _skill_canonical_key(_normalize_skill(skill), known_acronyms=known_acronyms)
        for skill in groq_direct
        if skill.strip()
    }
    local_direct = [
        s for s in local_direct_skills
        if _is_valid_technical_skill(s, sections=sections)
        and _is_local_skill_candidate_supported(s, text)
        and _skill_canonical_key(_normalize_skill(s), known_acronyms=known_acronyms) not in groq_skill_keys
    ]
    direct_skills = _dedupe_skills(groq_direct + local_direct)
    if any(skill.strip().lower() == "rest apis" for skill in groq_direct) and "REST" in direct_skills:
        direct_skills[direct_skills.index("REST")] = "REST APIs"

    # Project processing and technology grounding
    raw_project_lines = sections.get("projects", []) if sections else []
    local_project_blocks = _split_project_blocks(raw_project_lines) if raw_project_lines else []
    local_projects = extract_local_projects(sections) if raw_project_lines else []

    projects = [p.model_dump() for p in parsed.projects]
    if not projects and local_projects:
        projects = local_projects

    raw_project_skills: list[str] = []

    _MATCH_STOP_WORDS = {
        "the", "and", "this", "that", "with", "from", "for", "using", "built", "developed",
        "project", "system", "application", "which", "were", "been", "have", "has", "had",
    }

    def _content_words(s: str) -> set[str]:
        return {
            w.lower() for w in re.findall(r'\b[a-zA-Z]{3,}\b', s)
            if w.lower() not in _MATCH_STOP_WORDS
        }

    # 1-to-1 matching: map each Groq project to its best corresponding local block
    used_block_indices: set[int] = set()
    matched_blocks_for_project: dict[int, list[str]] = {}
    matched_idx_for_project: dict[int, int] = {}

    for i, proj in enumerate(projects):
        p_name = proj.get("project_name", "").strip().lower()
        p_name_clean = p_name.replace("’", "'").replace("‘", "'")
        proj_text_for_matching = proj.get("description", "") + " " + proj.get("project_name", "")
        proj_tokens = _content_words(proj_text_for_matching)

        best_score = 0
        best_idx = None

        for b_idx, (blk_name, blk_lines) in enumerate(local_project_blocks):
            if b_idx in used_block_indices:
                continue
            blk_name_clean = blk_name.strip().lower().replace("’", "'").replace("‘", "'")
            blk_text = " ".join(blk_lines) + " " + blk_name
            blk_tokens = _content_words(blk_text)
            token_overlap = len(proj_tokens & blk_tokens)

            title_score = 0
            if p_name_clean and blk_name_clean:
                if p_name_clean == blk_name_clean:
                    title_score = 10
                elif p_name_clean in blk_name_clean or blk_name_clean in p_name_clean:
                    title_score = 5
                elif set(p_name_clean.split()) & set(blk_name_clean.split()):
                    title_score = 3

            score = token_overlap + title_score
            if score > best_score:
                best_score = score
                best_idx = b_idx

        if best_idx is not None and best_score >= 2:
            used_block_indices.add(best_idx)
            matched_blocks_for_project[i] = local_project_blocks[best_idx][1]
            matched_idx_for_project[i] = best_idx
        else:
            matched_blocks_for_project[i] = []

    for i, proj in enumerate(projects):
        matched_block_lines = matched_blocks_for_project.get(i, [])
        m_idx = matched_idx_for_project.get(i)
        proj_core_text = " ".join(
            [proj.get("project_name", ""), proj.get("description", "")]
            + proj.get("features_or_contributions", [])
            + proj.get("reported_results", [])
        )
        project_self_text = proj_core_text + " " + " ".join(matched_block_lines)

        other_core_text = " ".join([
            other_p.get("project_name", "") + " " + other_p.get("description", "")
            + " " + " ".join(other_p.get("features_or_contributions", []))
            for j, other_p in enumerate(projects) if j != i
        ])
        other_projects_text = other_core_text + " " + " ".join([
            " ".join(matched_blocks_for_project.get(j, []))
            + " " + " ".join(other_p.get("technologies", []))
            + " " + " ".join(other_p.get("models_or_algorithms", []))
            for j, other_p in enumerate(projects) if j != i
        ])

        def _belongs_to_this_project(tech: str) -> bool:
            if not _is_valid_technical_skill(tech):
                return False
            if other_core_text and _is_grounded_in_text(tech, other_projects_text):
                if not _is_grounded_in_text(tech, proj_core_text):
                    return False
            if _is_grounded_in_text(tech, project_self_text) or _is_skill_semantically_supported(tech, project_self_text):
                return True
            if matched_block_lines:
                return False
            return True

        grounded_techs = [
            t for t in proj.get("technologies", [])
            if _belongs_to_this_project(t)
        ]

        if matched_block_lines:
            from services.resume_extractor import _extract_skills_from_lines
            local_extracted_techs = _extract_skills_from_lines(matched_block_lines)
            grounded_techs.extend([
                t for t in local_extracted_techs
                if _belongs_to_this_project(t)
            ])

        proj["technologies"] = _dedupe_skills(grounded_techs)

        grounded_models = [
            m for m in proj.get("models_or_algorithms", [])
            if _belongs_to_this_project(m)
        ]
        if matched_block_lines:
            from services.resume_extractor import _MODEL_OR_ALGORITHM_SKILLS, _extract_skills_from_lines
            local_extracted_all = _extract_skills_from_lines(matched_block_lines)
            local_models = [s for s in local_extracted_all if s in _MODEL_OR_ALGORITHM_SKILLS]
            grounded_models.extend([m for m in local_models if _belongs_to_this_project(m)])

        proj["models_or_algorithms"] = _dedupe_skills(grounded_models)

        raw_project_skills.extend(proj["technologies"])
        raw_project_skills.extend(proj["models_or_algorithms"])

    # Preserve any valid local projects that Groq omitted, maintaining project isolation
    for b_idx, loc_p in enumerate(local_projects):
        if b_idx not in used_block_indices:
            clean_loc_techs = [t for t in loc_p.get("technologies", []) if _is_valid_technical_skill(t)]
            clean_loc_models = [m for m in loc_p.get("models_or_algorithms", []) if _is_valid_technical_skill(m)]
            loc_p["technologies"] = clean_loc_techs
            loc_p["models_or_algorithms"] = clean_loc_models
            projects.append(loc_p)
            raw_project_skills.extend(clean_loc_techs)
            raw_project_skills.extend(clean_loc_models)

    project_skills = _dedupe_skills(raw_project_skills)
    all_skills = _dedupe_skills(direct_skills + project_skills)

    project_names = {p["project_name"].strip().lower() for p in projects if p.get("project_name")}

    # Segment candidate blocks across experience and internships sections if not provided
    if candidate_blocks is None:
        primary_blocks: dict[str, list[EmploymentCandidateBlock]] = {
            "experience": [],
            "internships": [],
        }
        if sections:
            for sec in ('experience', 'internships'):
                raw_lines = sections.get(sec, [])
                if raw_lines:
                    primary_blocks[sec].extend(_split_employment_blocks(raw_lines))
        candidate_blocks = _dedupe_primary_employment_blocks(
            primary_blocks["experience"],
            primary_blocks["internships"],
        )

    grounded_employment_records: list[dict] = []
    genuine_experience: list[str] = []
    used_groq_indices: set[int] = set()

    # Per-block reconciliation: evaluate each candidate block against Groq extractions and local fallback
    for block in candidate_blocks:
        local_rec = _build_local_candidate_record(block)
        local_canonical = _verify_candidate_block_record(local_rec, block, sections=sections, project_names=project_names)

        # Match candidate Groq records for this specific candidate block
        verified_groq_rec: ExtractedEmploymentRecord | None = None
        matched_idx: int | None = None
        for idx, r in enumerate(parsed.employment_records):
            if idx in used_groq_indices:
                continue
            if not _match_groq_record_to_block(r, block, candidate_blocks):
                continue

            # Independently verify against candidate block (never trust model claims or IDs)
            g_canonical = _verify_candidate_block_record(r, block, sections=sections, project_names=project_names)
            if g_canonical:
                verified_groq_rec = r
                matched_idx = idx
                break

        if verified_groq_rec is not None and matched_idx is not None:
            used_groq_indices.add(matched_idx)

        # Reconcile verified Groq record with local record for this block
        if verified_groq_rec and local_canonical:
            # Reconcile unverified or missing fields with verified local fields for the same block.
            # Never overwrite verified values with unverified values. Never merge across different block IDs.
            if not verified_groq_rec.employer and local_rec.get("employer"):
                verified_groq_rec.employer = local_rec["employer"]
                verified_groq_rec.employer_evidence = local_rec.get("employer_evidence", local_rec["employer"])
            if not verified_groq_rec.job_title and local_rec.get("job_title"):
                verified_groq_rec.job_title = local_rec["job_title"]
                verified_groq_rec.title_evidence = local_rec.get("title_evidence", local_rec["job_title"])
            if not verified_groq_rec.responsibility_evidence and local_rec.get("responsibility_evidence"):
                verified_groq_rec.responsibility_evidence = local_rec["responsibility_evidence"]

            # Post-merge verification: confirm merged record is valid and update canonical evidence
            merged_canonical = _verify_candidate_block_record(
                verified_groq_rec, block, sections=sections, project_names=project_names
            )
            if merged_canonical:
                chosen_rec = verified_groq_rec.model_dump()
                canonical = merged_canonical
            else:
                # Merge invalidated record; reject merge and fall back to verified local record
                chosen_rec = local_rec
                canonical = local_canonical
        elif verified_groq_rec:
            chosen_rec = verified_groq_rec.model_dump()
            canonical = verified_groq_rec.canonical_evidence
        elif local_canonical:
            chosen_rec = local_rec
            canonical = local_canonical
        else:
            chosen_rec = None
            canonical = None

        if chosen_rec and canonical:
            chosen_rec["block_id"] = block.block_id
            if "is_title_verified" not in chosen_rec:
                chosen_rec["is_title_verified"] = bool(getattr(verified_groq_rec, "is_title_verified", local_rec.get("is_title_verified", False)))
            if "is_employer_verified" not in chosen_rec:
                chosen_rec["is_employer_verified"] = bool(getattr(verified_groq_rec, "is_employer_verified", local_rec.get("is_employer_verified", False)))
            if "is_date_verified" not in chosen_rec:
                chosen_rec["is_date_verified"] = bool(getattr(verified_groq_rec, "is_date_verified", local_rec.get("is_date_verified", False)))
            grounded_employment_records.append(chosen_rec)
            if canonical not in genuine_experience:
                genuine_experience.append(canonical)

    # Recover valid unmatched Groq employment records that were not matched to local date-anchored blocks
    unmatched_groq_records = [
        (idx, r) for idx, r in enumerate(parsed.employment_records)
        if idx not in used_groq_indices
    ]

    # Group-level recovery for identical undated occurrences; per-record selection stays strict.
    group_recoveries: dict[int, tuple[dict, str]] = {}
    identity_groups: dict[tuple[str, str], list[int]] = {}
    for idx, unrec in unmatched_groq_records:
        key = (
            _normalize_text_for_matching((unrec.title_evidence or unrec.job_title or "").strip()),
            _normalize_text_for_matching((unrec.employer_evidence or unrec.employer or "").strip()),
        )
        identity_groups.setdefault(key, []).append(idx)
    unmatched_by_idx = dict(unmatched_groq_records)
    used_block_ids = {
        r.get("block_id") for r in grounded_employment_records if r.get("block_id")
    }
    for idxs in identity_groups.values():
        if len(idxs) < 2:
            continue
        recovered = _recover_homogeneous_group(
            [unmatched_by_idx[i] for i in idxs], sections, project_names, used_block_ids
        )
        if recovered:
            for i, rec_pair in zip(idxs, recovered):
                group_recoveries[i] = rec_pair

    for idx, unrec in unmatched_groq_records:
        if idx in group_recoveries:
            rec_data, canon = group_recoveries[idx]
        else:
            rec_data, canon = _recover_unmatched_groq_record(unrec, sections, project_names)
        if rec_data and canon:
            # Matching title/employer records are duplicates only when dates overlap; if either date is
            # missing, responsibility evidence must overlap.
            is_duplicate = False
            new_title = _normalize_text_for_matching(rec_data.get("job_title", ""))
            new_emp = _normalize_text_for_matching(rec_data.get("employer", ""))
            new_dates = (rec_data.get("dates") or "").strip()

            for existing in grounded_employment_records:
                existing_title = _normalize_text_for_matching(existing.get("job_title", ""))
                existing_emp = _normalize_text_for_matching(existing.get("employer", ""))
                existing_dates = (existing.get("dates") or "").strip()

                if existing_title == new_title and existing_emp == new_emp:
                    if existing_dates and new_dates:
                        # Both have dates: check if they represent the same or overlapping period
                        dates_match, _ = _dates_match(new_dates, existing_dates, allow_missing_candidate=False)
                        rev_dates_match, _ = _dates_match(existing_dates, new_dates, allow_missing_candidate=False)
                        if dates_match or rev_dates_match:
                            is_duplicate = True
                            break
                    elif not existing_dates or not new_dates:
                        # If either date is missing, title/employer or canonical evidence alone is insufficient.
                        ex_resps = {
                            _normalize_text_for_matching(r)
                            for r in existing.get("responsibility_evidence", [])
                            if len(r.split()) >= 4
                        }
                        new_resps = {
                            _normalize_text_for_matching(r)
                            for r in rec_data.get("responsibility_evidence", [])
                            if len(r.split()) >= 4
                        }
                        if ex_resps and new_resps and (ex_resps & new_resps):
                            is_duplicate = True
                            break

            if not is_duplicate or idx in group_recoveries:
                used_groq_indices.add(idx)
                grounded_employment_records.append(rec_data)
                if canon not in genuine_experience:
                    genuine_experience.append(canon)

    # Preserve the verified-experience gate: ensure every record in grounded_employment_records
    # has passed Stage 4 verification and possesses valid canonical evidence.
    verified_records = [
        r for r in grounded_employment_records
        if r.get("canonical_evidence") and (r.get("is_verified") is True)
    ]
    genuine_experience = _dedupe_preserve_order(
        [r["canonical_evidence"] for r in verified_records]
    )[:10]
    has_experience = len(verified_records) > 0

    def _degree_rank(degree_text: str) -> int:
        """Rank academic qualification level deterministically.

        Doctorate (5) > Postgraduate (4) > Undergraduate (3) > Diploma (2)
        > Higher Secondary (1) > Secondary (0) > Unknown (-1).
        Only rank >= 3 (Undergraduate and higher) is retained in education_records.
        """
        d = (degree_text or "").lower()
        if re.search(r'\b(?:ph\.?\s*d|d\.?\s*phil|doctorate|doctoral)\b', d):
            return 5
        if re.search(
            r'\b(?:m\.?\s*tech|m\.?\s*e\.?|m\.?\s*s\.?|m\.?\s*sc|m\.?\s*com|m\.?\s*a\.?|'
            r'm\.?\s*des|m\.?\s*arch|m\.?\s*pharm|m\.?\s*phil|ll\.?\s*m|mca|mba|master|post[\s-]?graduate)\b',
            d,
        ):
            return 4
        if re.search(
            r'\b(?:b\.?\s*tech|b\.?\s*e\.?|b\.?\s*sc|b\.?\s*com|b\.?\s*a\.?|'
            r'b\.?\s*des|b\.?\s*arch|b\.?\s*pharm|b\.?\s*ed|b\.?\s*s\.?|ll\.?\s*b|mbbs|'
            r'bca|bba|bachelor|under[\s-]?graduate)\b',
            d,
        ):
            return 3
        if re.search(r'\b(?:diploma|polytechnic|associate)\b', d):
            return 2
        if re.search(
            r'\b(?:higher\s+secondary|senior\s+secondary|12th|class\s*(?:xii|12)|'
            r'hsc|intermediate|junior\s+college|mpc|bipc|puc|plus\s+two)\b',
            d,
        ):
            return 1
        if re.search(r'\b(?:10th|class\s*(?:x|10)|ssc|sslc|matriculation|secondary\s+school|high\s+school)\b', d):
            return 0
        return -1

    # Retain only undergraduate (rank >= 3) and higher qualifications
    filtered_education_records = [
        r for r in parsed.education_records
        if _degree_rank(f"{r.degree} {r.degree_evidence}") >= 3
    ]

    # Ground degree-completion and pursuing evidence strictly from education section and retained degree records
    edu_lines = sections.get('education', []) if sections else []
    edu_text = "\n".join(edu_lines)
    degree_snippets = [edu_text] + [
        r.degree_evidence for r in filtered_education_records if r.degree_evidence
    ] + [
        r.year_evidence for r in filtered_education_records if r.year_evidence
    ]
    edu_combined = "\n".join(s for s in degree_snippets if s)

    local_grad_year, local_pursuing = _extract_graduation_year(sections) if sections else (None, False)
    is_pursuing = local_pursuing or bool(_PURSUING_HINT_RE.search(edu_combined))
    has_completion = bool(_DEGREE_COMPLETED_RE.search(edu_combined)) and not is_pursuing
    has_degree_hint = bool(_DEGREE_HINT_RE.search(edu_combined))
    now_year = datetime.now().year

    # Isolate graduation year to verified undergraduate+ degree records and prevent certification/employment contamination
    degree_years = [
        r.graduation_year for r in filtered_education_records
        if r.graduation_year is not None
    ]
    cert_years = {
        c.year for c in parsed.certifications
        if c.year is not None
    }
    employment_years = {
        int(m.group(0))
        for r in parsed.employment_records
        for val in [r.start_date, r.end_date, r.date_evidence]
        if val
        for m in _YEAR_RE.finditer(val)
    }

    has_excluded_only_groq_edu = bool(parsed.education_records) and not filtered_education_records
    valid_edu_years = set(degree_years)
    if local_grad_year and not has_excluded_only_groq_edu:
        valid_edu_years.add(local_grad_year)

    # Discard graduation_year if contaminated by certifications or employment dates without degree backing
    grad_cand = parsed.graduation_year
    if grad_cand in cert_years and grad_cand not in valid_edu_years:
        grad_cand = None
    elif grad_cand in employment_years and grad_cand not in valid_edu_years:
        grad_cand = None

    def _is_degree_year_pursuing(
        year: int,
        rec: ExtractedEducationRecord | None = None,
    ) -> bool:
        """Check whether a specific degree record (or year, when no record is given) is ongoing/pursuing."""
        if rec is not None:
            snippet = f"{rec.degree_evidence} {rec.year_evidence}".strip()
            if snippet:
                return bool(_PURSUING_HINT_RE.search(snippet) or _ONGOING_RANGE_RE.search(snippet))

            year_str = str(year)
            identity_tokens = [
                tok.lower()
                for tok in (rec.degree, rec.institution)
                if tok and tok.strip()
            ]
            for line in edu_lines:
                if year_str not in line:
                    continue
                if identity_tokens and not any(tok in line.lower() for tok in identity_tokens):
                    continue
                if _PURSUING_HINT_RE.search(line) or _ONGOING_RANGE_RE.search(line):
                    return True
            return False

        matching_deg = [
            r for r in filtered_education_records
            if r.graduation_year == year or (r.year_evidence and str(year) in r.year_evidence)
        ]
        for r in matching_deg:
            snippet = f"{r.degree_evidence} {r.year_evidence}"
            if _PURSUING_HINT_RE.search(snippet) or _ONGOING_RANGE_RE.search(snippet):
                return True

        year_str = str(year)
        for line in edu_lines:
            if year_str in line:
                if _PURSUING_HINT_RE.search(line) or _ONGOING_RANGE_RE.search(line):
                    return True

        if not matching_deg and year == local_grad_year and local_pursuing:
            return True

        return False

    def _assign_degree_year(
        cand_year: int,
        rec: ExtractedEducationRecord | None = None,
    ) -> int | None:
        """Validate candidate degree year, resolving past/current pursuing years to None."""
        nonlocal is_pursuing
        if _is_degree_year_pursuing(cand_year, rec=rec):
            is_pursuing = True
            if cand_year <= now_year:
                # Past/current year on an incomplete/pursuing degree is ambiguous; do not treat as completed
                return None
            # Future graduation year on a pursuing degree is preserved (routes to Fresher)
            return cand_year
        return cand_year

    def _select_multi_degree_year() -> int | None:
        """Select a single top-level graduation_year from multiple valid undergraduate+ education records.

        Tiering rules:
        - Completed undergraduate+ (rank >= 3) takes highest priority (e.g. completed B.Tech beats pursuing M.Tech).
        - Future pursuing undergraduate+ (rank >= 3, year > now_year) follows.
        - Current-year pursuing undergraduate+ (rank >= 3, year == now_year) routes through _assign_degree_year()
          to preserve pursuing status and return None.
        - Remaining unknown-status records follow conservatively.
        """
        explicit_completed: list[tuple[int, int, ExtractedEducationRecord]] = []
        unknown_status: list[tuple[int, int, ExtractedEducationRecord]] = []
        future_pursuing: list[tuple[int, int, ExtractedEducationRecord]] = []
        current_pursuing: list[tuple[int, int, ExtractedEducationRecord]] = []

        for rec in filtered_education_records:
            if rec.graduation_year is None or rec.graduation_year not in valid_edu_years:
                continue
            pursuing_rec = _is_degree_year_pursuing(rec.graduation_year, rec=rec)
            rank = _degree_rank(f"{rec.degree} {rec.degree_evidence}")
            snippet = f"{rec.degree_evidence} {rec.year_evidence}"
            year_str = str(rec.graduation_year)
            explicitly_completed = (not pursuing_rec) and (
                rec.graduation_year < now_year
                or bool(_DEGREE_COMPLETED_RE.search(snippet))
                or any(year_str in ln and _DEGREE_COMPLETED_RE.search(ln) for ln in edu_lines)
            )

            if explicitly_completed:
                explicit_completed.append((rank, rec.graduation_year, rec))
            elif pursuing_rec:
                if rec.graduation_year > now_year:
                    future_pursuing.append((rank, rec.graduation_year, rec))
                elif rec.graduation_year == now_year:
                    current_pursuing.append((rank, rec.graduation_year, rec))
            else:
                unknown_status.append((rank, rec.graduation_year, rec))

        postsec_completed = [c for c in explicit_completed if c[0] >= 2]
        school_completed = [c for c in explicit_completed if 0 <= c[0] < 2]
        unknown_completed = [c for c in explicit_completed if c[0] < 0]
        postsec_future_pursuing = [c for c in future_pursuing if c[0] >= 2]
        postsec_current_pursuing = [c for c in current_pursuing if c[0] >= 2]

        if postsec_completed:
            best = max(postsec_completed, key=lambda item: (item[0], item[1]))
            return _assign_degree_year(best[1], rec=best[2])
        if postsec_future_pursuing:
            best = max(postsec_future_pursuing, key=lambda item: (item[0], item[1]))
            return _assign_degree_year(best[1], rec=best[2])
        if postsec_current_pursuing:
            best = max(postsec_current_pursuing, key=lambda item: (item[0], item[1]))
            return _assign_degree_year(best[1], rec=best[2])
        if school_completed:
            best = max(school_completed, key=lambda item: (item[0], item[1]))
            return _assign_degree_year(best[1], rec=best[2])
        if future_pursuing:
            best = max(future_pursuing, key=lambda item: (item[0], item[1]))
            return _assign_degree_year(best[1], rec=best[2])
        if current_pursuing:
            best = max(current_pursuing, key=lambda item: (item[0], item[1]))
            return _assign_degree_year(best[1], rec=best[2])
        if unknown_completed:
            best = max(unknown_completed, key=lambda item: (item[0], item[1]))
            return _assign_degree_year(best[1], rec=best[2])
        if unknown_status:
            best = max(unknown_status, key=lambda item: (item[0], item[1]))
            return _assign_degree_year(best[1], rec=best[2])
        return None

    # Handle multiple degrees conservatively:
    # When multiple valid degree years exist, resolve deterministically across education_records
    # so a lower-priority parsed.graduation_year cannot override a higher-priority completed degree.
    graduation_year: int | None = None
    if len(valid_edu_years) > 1 and degree_years:
        graduation_year = _select_multi_degree_year()
    elif grad_cand is not None and grad_cand in valid_edu_years:
        graduation_year = _assign_degree_year(grad_cand)
    elif len(valid_edu_years) == 1:
        sole_year = next(iter(valid_edu_years))
        graduation_year = _assign_degree_year(sole_year)
    elif degree_years:
        graduation_year = _select_multi_degree_year()
    elif local_grad_year is not None and not has_excluded_only_groq_edu:
        graduation_year = _assign_degree_year(local_grad_year)
    else:
        graduation_year = None

    candidate_category = _determine_candidate_category(
        has_experience=has_experience,
        graduation_year=graduation_year,
        now_year=now_year,
        has_completion=has_completion,
        is_pursuing=is_pursuing,
        has_degree_hint=has_degree_hint,
        fallback_category=parsed.candidate_category,
    )

    top_skills = _select_top_five_skills(
        all_skills,
        sections=sections,
        projects=projects,
        employment_records=grounded_employment_records,
    )

    return {
        "validation_status": "valid",
        "extraction_source": "groq",
        "candidate_category": candidate_category,
        "graduation_year": graduation_year,
        "experience_evidence": genuine_experience,
        "direct_skills": direct_skills,
        "project_skills": project_skills,
        "all_skills": all_skills,
        "top_skills": top_skills,
        "projects": projects,
        "employment_records": grounded_employment_records,
        "education_records": [rec.model_dump() for rec in filtered_education_records],
        "certifications": [rec.model_dump() for rec in parsed.certifications],
    }


def _merge_groq_extractions(e1: GroqResumeExtraction, e2: GroqResumeExtraction) -> GroqResumeExtraction:
    """Merge two Groq extractions from section-aware chunks into a single unified extraction."""
    merged_category = e1.candidate_category if e1.candidate_category != "Needs Review" else e2.candidate_category
    merged_grad_year = e1.graduation_year or e2.graduation_year
    merged_exp_ev = _dedupe_preserve_order(e1.experience_evidence + e2.experience_evidence)
    merged_emp = list(e1.employment_records) + [
        r for r in e2.employment_records
        if not r.block_id or r.block_id not in {x.block_id for x in e1.employment_records}
    ]
    merged_edu = list(e1.education_records) + list(e2.education_records)
    merged_cert = list(e1.certifications) + list(e2.certifications)
    merged_skills = _dedupe_preserve_order(e1.direct_skills + e2.direct_skills)
    merged_skill_records = list(e1.direct_skill_records) + list(e2.direct_skill_records)
    existing_p_names = {x.project_name.lower().strip() for x in e1.projects if x.project_name}
    merged_projects = list(e1.projects) + [
        p for p in e2.projects
        if p.project_name.lower().strip() not in existing_p_names
    ]

    return GroqResumeExtraction(
        candidate_category=merged_category,
        graduation_year=merged_grad_year,
        experience_evidence=merged_exp_ev,
        employment_records=merged_emp,
        education_records=merged_edu,
        certifications=merged_cert,
        direct_skills=merged_skills,
        direct_skill_records=merged_skill_records,
        projects=merged_projects,
    )


class _GroqResponseParseError(Exception):
    def __init__(
        self,
        original_exc: Exception,
        finish_reason: str | None = None,
        http_status: int | None = None,
    ):
        super().__init__(str(original_exc))
        self.original_exc = original_exc
        self.finish_reason = finish_reason
        self.http_status = http_status


def _groq_failure_category(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.HTTPStatusError):
        return "http_status"
    if isinstance(exc, httpx.RequestError):
        return "request_error"
    if isinstance(exc, _GroqResponseParseError):
        if isinstance(exc.original_exc, ValidationError):
            return "schema_validation"
        if isinstance(exc.original_exc, json.JSONDecodeError):
            return "invalid_json"
        return "invalid_response"
    if isinstance(exc, ValidationError):
        return "schema_validation"
    if isinstance(exc, json.JSONDecodeError):
        return "invalid_json"
    if isinstance(exc, (KeyError, IndexError, TypeError, ValueError)):
        return "invalid_response"
    return "unexpected_error"


def _groq_exception_class(exc: Exception) -> str:
    if isinstance(exc, _GroqResponseParseError):
        return type(exc.original_exc).__name__
    return type(exc).__name__


def _safe_finish_reason(reason: str | None) -> str:
    if reason is None:
        return "unavailable"
    if isinstance(reason, str) and reason in {
        "stop",
        "length",
        "content_filter",
        "tool_calls",
        "function_call",
    }:
        return reason
    return "other"


def _groq_retry_wait_budget() -> float:
    configured = os.getenv("GROQ_MAX_RETRY_WAIT_SECONDS")
    if configured is None:
        return GROQ_MAX_RETRY_WAIT_SECONDS
    try:
        value = float(configured)
    except ValueError:
        return GROQ_MAX_RETRY_WAIT_SECONDS
    if not math.isfinite(value) or value < 0:
        return GROQ_MAX_RETRY_WAIT_SECONDS
    return min(value, GROQ_MAX_RETRY_WAIT_SECONDS)


def _retry_after_delay(
    response: httpx.Response, budget: float
) -> tuple[float | None, str]:
    retry_after_header = response.headers.get("Retry-After")
    if retry_after_header is None:
        return None, "retry_after_missing"
    retry_after = retry_after_header.strip()
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", retry_after):
        return None, "retry_after_invalid"
    try:
        delay = float(retry_after)
    except ValueError:
        return None, "retry_after_invalid"
    if not math.isfinite(delay) or delay < 0:
        return None, "retry_after_invalid"
    if delay > budget:
        return None, "retry_after_exceeds_budget"
    return delay, "retry_after_within_budget"


async def _post_groq_with_429_retry(
    client: httpx.AsyncClient,
    *,
    stage: Literal["primary_extraction", "skills_validation"],
    headers: dict[str, str],
    payload: dict[str, Any],
    pii_values: list[str] | None = None,
) -> httpx.Response:
    if _payload_contains_pii(payload, pii_values):
        raise ValueError("groq request blocked: unmasked PII detected in outgoing payload")

    response = await client.post(GROQ_CHAT_URL, headers=headers, json=payload)
    if response.status_code != 429:
        return response

    delay, reason = _retry_after_delay(response, _groq_retry_wait_budget())
    logger.info(
        "groq_diagnostic stage=%s retry_attempted=%s retry_reason=%s http_status=429",
        stage,
        str(delay is not None).lower(),
        reason,
    )
    if delay is None:
        return response

    await asyncio.sleep(delay)
    if _payload_contains_pii(payload, pii_values):
        raise ValueError("groq request blocked: unmasked PII detected in outgoing payload")
    response = await client.post(GROQ_CHAT_URL, headers=headers, json=payload)
    if response.status_code == 429:
        logger.info(
            "groq_diagnostic stage=%s retry_attempted=false "
            "retry_reason=retry_limit_reached http_status=429",
            stage,
        )
    return response


async def _call_groq_single(
    client: httpx.AsyncClient,
    api_key: str,
    model: str,
    content_text: str,
    candidate_blocks: list[EmploymentCandidateBlock] | None = None,
    pii_values: list[str] | None = None,
) -> tuple[GroqResumeExtraction, str | None, int]:
    user_content = content_text
    if candidate_blocks:
        blocks_text = "\n".join(
            f'- block_id: "{b.block_id}" | Date: {b.date_str or "None"} | Headers: {" / ".join(b.headers)}'
            for b in candidate_blocks
        )
        user_content += f"\n\nCandidate Employment Blocks (assign block_id if matching):\n{blocks_text}"

    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 3500,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
    }
    try:
        response = await _post_groq_with_429_retry(
            client,
            stage="primary_extraction",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            payload=payload,
            pii_values=pii_values,
        )
        response.raise_for_status()
    except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.RequestError) as exc:
        http_status = (
            exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else "unavailable"
        )
        logger.warning(
            "groq_diagnostic stage=primary_extraction outcome=failure "
            "request_success=false http_status=%s exception_class=%s failure_category=%s "
            "finish_reason=unavailable response_parsed=false",
            http_status,
            type(exc).__name__,
            _groq_failure_category(exc),
        )
        raise

    try:
        body = response.json()
        choice = body["choices"][0]
        finish_reason = choice.get("finish_reason")
        raw_content = choice["message"]["content"]
        try:
            parsed_payload = json.loads(raw_content)
            if finish_reason == "length":
                raise _GroqResponseParseError(
                    ValueError("Groq response was truncated."),
                    finish_reason=finish_reason,
                    http_status=response.status_code,
                )
            parsed = GroqResumeExtraction.model_validate(parsed_payload)
        except (json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError, ValidationError) as exc:
            raise _GroqResponseParseError(
                exc,
                finish_reason=finish_reason,
                http_status=response.status_code,
            ) from exc
    except _GroqResponseParseError as exc:
        logger.warning(
            "groq_diagnostic stage=primary_extraction outcome=failure "
            "request_success=true http_status=%d exception_class=%s failure_category=%s "
            "finish_reason=%s response_parsed=false",
            response.status_code,
            type(exc.original_exc).__name__,
            _groq_failure_category(exc),
            _safe_finish_reason(exc.finish_reason),
        )
        raise
    except (json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError, ValidationError) as exc:
        logger.warning(
            "groq_diagnostic stage=primary_extraction outcome=failure "
            "request_success=true http_status=%d exception_class=%s failure_category=%s "
            "finish_reason=unavailable response_parsed=false",
            response.status_code,
            type(exc).__name__,
            _groq_failure_category(exc),
        )
        raise _GroqResponseParseError(
            exc,
            http_status=response.status_code,
        ) from exc

    logger.info(
        "groq_diagnostic stage=primary_extraction outcome=success request_success=true "
        "http_status=%d exception_class=none failure_category=none finish_reason=%s "
        "response_parsed=true",
        response.status_code,
        _safe_finish_reason(finish_reason),
    )
    return parsed, finish_reason, response.status_code


_PII_PLACEHOLDER_RE = re.compile(r'PII_[A-Z]+_\d+')
_EMAIL_MASK_RE = re.compile(r'(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+(?![\w-])')
_SOCIAL_URL_MASK_RE = re.compile(
    r'\b(?:https?://|www\.)?(?:[\w-]+\.)?(?:linkedin\.com|github\.com)/[^\s<>()]+',
    re.IGNORECASE,
)
_PROJECT_GITHUB_REPO_URL_RE = re.compile(
    r'\b(?:https?://|www\.)?github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+[^\s<>()]*',
    re.IGNORECASE,
)
_SOCIAL_HANDLE_MASK_RE = re.compile(
    r'(\b(?:LinkedIn|GitHub)\s*:\s*)(@?[A-Za-z0-9_.-]+)(?=\s*(?:$|[|,;]))',
    re.IGNORECASE | re.MULTILINE,
)
_SOCIAL_LABEL_LINE_RE = re.compile(r'(?im)^(\s*(?:LinkedIn|GitHub)\s*:\s*)([^\r\n]*)$')
_SOCIAL_AT_HANDLE_RE = re.compile(r'(?<![\w])@[A-Za-z0-9_.-]+')
_URL_MASK_RE = re.compile(r'\b(?:https?://|www\.)[^\s<>()]+', re.IGNORECASE)
_IPV4_MASK_RE = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
_ADDRESS_MASK_RE = re.compile(
    r'\b\d{1,5}\s+[A-Za-z0-9.\- ]+'
    r'(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|Boulevard|Blvd|Way|Court|Ct|Place|Pl)\b\.?',
    re.IGNORECASE,
)
_ADDRESS_LABEL_MASK_RE = re.compile(
    r'(?im)^(\s*(?:(?:Current|Permanent|Residential|Home|Mailing)\s+)?'
    r'(?:Address|Location|City)\s*:\s*)([^\r\n]+)$'
)
_PHONE_MASK_RE = re.compile(
    r'(?<![\w])(?:'
    r'(?:\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}'
    r'|(?:\+?91[\s.-]?|0)?[6-9]\d{4}[\s.-]?\d{5}'
    r'|\+\d{1,3}[\s.-]\(?\d{1,4}\)?(?:[\s.-]\d{2,5}){2,4}'
    r')(?![\w])'
)
_LONG_ID_MASK_RE = re.compile(r'\b\d{9,}\b')
_PERSON_LABEL_RE = re.compile(
    r"\b(?:Name|Candidate)\s*:\s*([^\W\d_][^\W\d_’'-]*(?:\s+[^\W\d_][^\W\d_’'-]*){1,3})"
)
_NON_PERSON_HEADER_WORDS = {
    'resume', 'curriculum vitae', 'cv', 'summary', 'profile', 'objective',
    'education', 'skills', 'experience', 'projects', 'certifications', 'contact',
}


def mask_pii(text: str) -> tuple[str, list[str]]:
    """Return (masked_text, detected_pii_values).

    Detection is pattern-based and conservative: values that cannot be identified
    reliably are left unchanged, and the same value always maps to the same
    placeholder within a single resume. Detected values are returned so the
    request boundary can reject any payload that still contains them.
    """
    if not text:
        return text, []

    mapping: dict[tuple[str, str], str] = {}
    counters: dict[str, int] = {}

    def placeholder(kind: str, value: str) -> str:
        key = (kind, value)
        if key not in mapping:
            counters[kind] = counters.get(kind, 0) + 1
            mapping[key] = f"PII_{kind}_{counters[kind]}"
        return mapping[key]

    def sub(pattern: re.Pattern[str], kind: str, value: str) -> str:
        return pattern.sub(lambda m: placeholder(kind, m.group(0)), value)

    detected_person_names: list[str] = []
    lines = text.split("\n")
    non_empty_checked = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        non_empty_checked += 1
        if non_empty_checked > 5:
            break
        segments = line.split("|")
        first_seg = segments[0].strip()
        name_match = _is_likely_candidate_name(first_seg)
        if (
            name_match
            and non_empty_checked == 1
            and first_seg.lower() not in _NON_PERSON_HEADER_WORDS
            and not _BROAD_ROLE_KEYWORD_RE.search(first_seg)
        ):
            person_val = first_seg
            detected_person_names.append(person_val)
            segments[0] = placeholder("PERSON", person_val)
            lines[idx] = "|".join(segments)
            break
        label_match = _PERSON_LABEL_RE.search(line)
        if label_match:
            person_val = label_match.group(1)
            detected_person_names.append(person_val)
            lines[idx] = (
                line[: label_match.start(1)]
                + placeholder("PERSON", person_val)
                + line[label_match.end(1):]
            )
            break

    masked = "\n".join(lines)
    section_aliases = {
        alias.lower(): section
        for section, aliases in _SECTION_ALIASES.items()
        for alias in aliases
    }
    active_section: str | None = None

    def remove_project_repository(match: re.Match[str]) -> str:
        placeholder("URL", match.group(0))
        return ""

    for idx, line in enumerate(lines):
        heading = re.sub(r'^[#>*\s]+|[\s:*_]+$', '', line).lower()
        if heading in section_aliases:
            active_section = section_aliases[heading]
        if active_section == "projects":
            lines[idx] = _PROJECT_GITHUB_REPO_URL_RE.sub(remove_project_repository, line)
    masked = "\n".join(lines)
    local_location = _extract_candidate_contact_details(text)["location"]
    if local_location:
        masked_lines = masked.split("\n")
        for idx, line in enumerate(masked_lines[:8]):
            if local_location in line and not _ADDRESS_LABEL_MASK_RE.match(line):
                masked_lines[idx] = line.replace(
                    local_location,
                    placeholder("ADDRESS", local_location),
                    1,
                )
                break
        masked = "\n".join(masked_lines)
    for person_val in detected_person_names:
        masked = re.sub(
            r'\b' + re.escape(person_val) + r'\b',
            placeholder("PERSON", person_val),
            masked,
        )
    masked = sub(_EMAIL_MASK_RE, "EMAIL", masked)
    masked = _SOCIAL_LABEL_LINE_RE.sub(
        lambda m: m.group(1)
        + _SOCIAL_AT_HANDLE_RE.sub(
            lambda handle: placeholder("URL", handle.group(0)),
            m.group(2),
        ),
        masked,
    )
    masked = sub(_SOCIAL_URL_MASK_RE, "URL", masked)
    masked = sub(_URL_MASK_RE, "URL", masked)
    masked = _SOCIAL_HANDLE_MASK_RE.sub(lambda m: m.group(1) + placeholder("URL", m.group(2)), masked)
    masked = sub(_IPV4_MASK_RE, "ID", masked)
    masked = _ADDRESS_LABEL_MASK_RE.sub(
        lambda m: m.group(1) + placeholder("ADDRESS", m.group(2).strip()),
        masked,
    )
    address_lines = masked.split("\n")
    for idx, line in enumerate(address_lines):
        address_match = _ADDRESS_MASK_RE.search(line)
        if line.lstrip()[:1].isdigit() and address_match:
            address_lines[idx] = placeholder("ADDRESS", address_match.group(0))
    masked = "\n".join(address_lines)
    masked = sub(_ADDRESS_MASK_RE, "ADDRESS", masked)
    masked = sub(_PHONE_MASK_RE, "PHONE", masked)
    masked = sub(_LONG_ID_MASK_RE, "ID", masked)
    return masked, sorted({value for (_kind, value) in mapping})


def _payload_contains_pii(payload: dict[str, Any], pii_values: list[str] | None) -> bool:
    """Return True if the serialized outgoing payload still contains detected PII."""
    if not pii_values:
        return False
    blob = json.dumps(payload, ensure_ascii=False)
    return any(value in blob for value in pii_values)


async def analyze_resume_with_groq(text: str) -> dict:
    """Validate resume locally, then extract structured semantics via Groq with deterministic fallback."""
    # Pre-validate locally before spending API tokens; ValueError propagates as HTTP 400.
    validate_no_emojis(text)
    validate_resume_content(text)

    # Extract candidate contact details locally before redacting text for external LLM calls.
    contact_details = _extract_candidate_contact_details(text)

    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        logger.warning(
            "groq_diagnostic stage=configuration outcome=fallback request_success=not_attempted "
            "http_status=unavailable exception_class=none "
            "failure_category=api_key_not_configured response_parsed=false"
        )
        result = analyze_resume(text)
        result["extraction_source"] = "fallback"
        return result

    model = os.getenv("GROQ_RESUME_MODEL") or os.getenv("GROQ_MODEL") or DEFAULT_GROQ_MODEL
    try:
        timeout = float(os.getenv("GROQ_RESUME_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)))
    except ValueError:
        timeout = DEFAULT_TIMEOUT_SECONDS

    # Mask resume-derived content before any external request input is built.
    masked_text, pii_values = mask_pii(text)
    sections = parse_resume_sections(masked_text) if masked_text else {}
    candidate_blocks: list[EmploymentCandidateBlock] = []
    if sections:
        from services.resume_extractor import extract_employment_candidate_blocks
        candidate_blocks = extract_employment_candidate_blocks(sections, text=masked_text)

    _MAX_SINGLE_CALL_CHARS = 24000
    finish_reason: str | None = None
    failure_stage = "primary_extraction"
    request_succeeded = False
    http_status: int | None = None
    response_parsed = False
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            if len(masked_text) <= _MAX_SINGLE_CALL_CHARS:
                parsed, finish_reason, http_status = await _call_groq_single(
                    client, api_key, model, masked_text, candidate_blocks=candidate_blocks, pii_values=pii_values
                )
                request_succeeded = True
            else:
                import asyncio
                chunk1_lines = []
                for sec in ('header', 'education', 'experience', 'internships'):
                    if sections.get(sec):
                        chunk1_lines.append(f"[{sec.upper()}]\n" + "\n".join(sections[sec]))
                chunk1_text = "\n\n".join(chunk1_lines) if chunk1_lines else masked_text[:_MAX_SINGLE_CALL_CHARS]

                chunk2_lines = []
                for sec in ('skills', 'projects', 'certifications', 'summary'):
                    if sections.get(sec):
                        chunk2_lines.append(f"[{sec.upper()}]\n" + "\n".join(sections[sec]))
                chunk2_text = "\n\n".join(chunk2_lines) if chunk2_lines else masked_text[_MAX_SINGLE_CALL_CHARS:]

                res_1, res_2 = await asyncio.gather(
                    _call_groq_single(client, api_key, model, chunk1_text, candidate_blocks=candidate_blocks, pii_values=pii_values),
                    _call_groq_single(client, api_key, model, chunk2_text, candidate_blocks=None, pii_values=pii_values),
                    return_exceptions=True,
                )
                if isinstance(res_1, tuple) and isinstance(res_2, tuple):
                    http_status = res_1[2] or res_2[2]
                    request_succeeded = True
                    parsed = _merge_groq_extractions(res_1[0], res_2[0])
                    finish_reason = res_1[1] or res_2[1]
                elif isinstance(res_1, tuple):
                    parsed, finish_reason, http_status = res_1
                    request_succeeded = True
                elif isinstance(res_2, tuple):
                    parsed, finish_reason, http_status = res_2
                    request_succeeded = True
                else:
                    raise res_1 if isinstance(res_1, Exception) else Exception("Both Groq chunks failed")

            response_parsed = True

        logger.info("Resume semantic extraction succeeded via Groq (model=%s).", model)
        failure_stage = "analysis_assembly"
        result = _build_analysis_from_groq(
            parsed, masked_text, candidate_blocks=candidate_blocks, sections=sections
        )
        for field_name in ("name", "email", "phone", "location", "linkedin", "github"):
            result[field_name] = contact_details[field_name]
        return result
    except (
        httpx.TimeoutException,
        httpx.HTTPStatusError,
        httpx.RequestError,
        _GroqResponseParseError,
        ValidationError,
        json.JSONDecodeError,
        KeyError,
        IndexError,
        TypeError,
        ValueError,
    ) as exc:
        if isinstance(exc, httpx.HTTPStatusError):
            failure_http_status: int | str = exc.response.status_code
            request_success = False
        elif isinstance(exc, _GroqResponseParseError) and exc.http_status is not None:
            failure_http_status = exc.http_status
            request_success = 200 <= exc.http_status < 300
        else:
            failure_http_status = http_status if http_status is not None else "unavailable"
            request_success = request_succeeded
        failure_finish_reason = (
            exc.finish_reason
            if isinstance(exc, _GroqResponseParseError)
            else finish_reason
        )
        logger.warning(
            "groq_diagnostic stage=%s outcome=fallback request_success=%s "
            "http_status=%s exception_class=%s failure_category=%s finish_reason=%s "
            "response_parsed=%s",
            failure_stage,
            str(request_success).lower(),
            failure_http_status,
            _groq_exception_class(exc),
            _groq_failure_category(exc),
            _safe_finish_reason(failure_finish_reason),
            str(response_parsed).lower(),
        )

    result = analyze_resume(text)
    result["extraction_source"] = "fallback"
    return result
