from typing import Any

RESUME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["valid", "invalid", "needs_review"]},
        "candidate_category": {"type": "string", "enum": ["Fresher", "Experienced", "Student", "Unknown"]},
        "graduation_year": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "target_role": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "skills": {
            "type": "object",
            "properties": {
                "programming_languages": {"type": "array", "items": {"type": "string"}},
                "frameworks": {"type": "array", "items": {"type": "string"}},
                "tools_and_libraries": {"type": "array", "items": {"type": "string"}},
                "concepts": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["programming_languages", "frameworks", "tools_and_libraries", "concepts"],
            "additionalProperties": False,
        },
        "experience": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "company": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "role": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "duration": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "responsibilities": {"type": "array", "items": {"type": "string"}},
                    "technologies": {"type": "array", "items": {"type": "string"}},
                    "metrics": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["company", "role", "duration", "responsibilities", "technologies", "metrics"],
                "additionalProperties": False,
            },
        },
        "projects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "domain": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "technologies": {"type": "array", "items": {"type": "string"}},
                    "contributions": {"type": "array", "items": {"type": "string"}},
                    "metrics": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "domain", "technologies", "contributions", "metrics"],
                "additionalProperties": False,
            },
        },
        "achievements": {"type": "array", "items": {"type": "string"}},
        "interview_context": {
            "type": "object",
            "properties": {
                "experience_level": {"type": "string", "enum": ["Entry Level", "Mid Level", "Senior Level", "Unknown"]},
                "primary_domains": {"type": "array", "items": {"type": "string"}},
                "strongest_skills": {"type": "array", "items": {"type": "string"}},
                "interview_focus": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["experience_level", "primary_domains", "strongest_skills", "interview_focus"],
            "additionalProperties": False,
        },
    },
    "required": [
        "status", "candidate_category", "graduation_year", "target_role", "skills",
        "experience", "projects", "achievements", "interview_context"
    ],
    "additionalProperties": False,
}
