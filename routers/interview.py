
from fastapi import APIRouter, UploadFile, File, HTTPException, status
from fastapi.responses import JSONResponse

router = APIRouter()

MAX_SIZE = 5 * 1024 * 1024


def unique_list(*lists):
    """Merge lists while preserving order and removing duplicates."""
    result = []
    seen = set()

    for items in lists:
        for item in items or []:
            if isinstance(item, str) and item.strip():
                value = item.strip()
                key = value.lower()

                if key not in seen:
                    seen.add(key)
                    result.append(value)

    return result


@router.post("/interview/upload-resume", response_class=JSONResponse)
async def upload_resume(file: UploadFile = File(...)):

    content = await file.read(MAX_SIZE + 1)

    if len(content) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty file"
        )

    if len(content) > MAX_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File too large (max 5 MiB)"
        )

    allowed_ext = {"pdf", "docx", "txt"}
    fname = file.filename or ""
    ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""

    if ext not in allowed_ext:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported file type"
        )

    from services.groq_resume_extractor import analyze_resume_with_groq
    from services.resume_extractor import (
        extract_text_from_file,
        normalize_text
    )

    try:
        raw_text = extract_text_from_file(file.filename, content)

    except ValueError as e:
        message = str(e)

        if message.startswith(("Failed to read ", "Failed to decode ")):
            message = "The uploaded file could not be read."

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=message
        )

    except Exception:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while processing the upload."
        )

    cleaned = normalize_text(raw_text)

    if not cleaned:
        detail = (
            "This PDF contains no readable text (it may be a scanned or image-only document). "
            "Please upload a text-based PDF, DOCX, or TXT file."
            if ext == "pdf"
            else "No readable text found in the uploaded file."
        )

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail
        )

    try:
        analysis = await analyze_resume_with_groq(cleaned)

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )

    except Exception:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while processing the upload."
        )

    # Transform extracted projects into the required structure
    formatted_projects = []

    for project in analysis.get("projects", []):

        technologies = unique_list(
            project.get("technologies", []),
            project.get("models_or_algorithms", [])
        )

        formatted_projects.append({
            "project_name": project.get("project_name", ""),
            "domain": project.get("domain", ""),
            "technologies": technologies,
            "key_contributions": unique_list(
                project.get("features_or_contributions", [])
            ),
            "reported_metrics": unique_list(
                project.get("reported_results", [])
            )
        })

    # Select exactly five core skills when available
    core_skills = unique_list(
        analysis.get("core_skills", []),
        analysis.get("top_skills", [])
    )[:5]

    # Final response
    result = {
        "status": analysis.get("validation_status", "valid"),
        "use_fallback": analysis.get("extraction_source") == "fallback",
        "candidate_category": analysis.get("candidate_category"),
        "graduation_year": analysis.get("graduation_year"),
        "core_skills": core_skills,
        "experience": analysis.get("experience_evidence", []),
        "projects": formatted_projects,
        "achievements": analysis.get("achievements", [])
    }

    return result






































# from fastapi import APIRouter, UploadFile, File, HTTPException, status
# from fastapi.responses import JSONResponse

# router = APIRouter()

# MAX_SIZE = 5 * 1024 * 1024  # 5 MiB strict upper bound

# @router.post("/interview/upload-resume", response_class=JSONResponse)
# async def upload_resume(file: UploadFile = File(...)):
#     # Read up to MAX_SIZE+1 bytes to enforce strict limit without loading the entire file.
#     content = await file.read(MAX_SIZE + 1)
#     if len(content) == 0:
#         raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty file")
#     if len(content) > MAX_SIZE:
#         raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
#                             detail="File too large (max 5 MiB)")
#     # Validate file extension before extraction.
#     allowed_ext = {"pdf", "docx", "txt"}
#     fname = file.filename or ""
#     ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
#     if ext not in allowed_ext:
#         raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported file type")
#     # Extract text using the service layer.
#     from services.groq_resume_extractor import analyze_resume_with_groq
#     from services.resume_extractor import extract_text_from_file, normalize_text
#     try:
#         raw_text = extract_text_from_file(file.filename, content)
#     except ValueError as e:
#         message = str(e)
#         if message.startswith(("Failed to read ", "Failed to decode ")):
#             message = "The uploaded file could not be read."
#         raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)
#     except Exception:
#         raise HTTPException(
#             status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
#             detail="An unexpected error occurred while processing the upload.",
#         )
#     cleaned = normalize_text(raw_text)
#     if not cleaned:
#         detail = (
#             "This PDF contains no readable text (it may be a scanned or image-only document). "
#             "Please upload a text-based PDF, DOCX, or TXT file."
#             if ext == "pdf"
#             else "No readable text found in the uploaded file."
#         )
#         raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)
#     try:
#         analysis = await analyze_resume_with_groq(cleaned)
#     except ValueError as e:
#         raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
#     except Exception:
#         raise HTTPException(
#             status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
#             detail="An unexpected error occurred while processing the upload.",
#         )
#     result = {
#         "success": True,
#         "validation_status": analysis["validation_status"],
#         "extraction_source": analysis["extraction_source"],
#         "candidate_category": analysis["candidate_category"],
#         "graduation_year": analysis["graduation_year"],
#         "experience_evidence": analysis["experience_evidence"],
#         # "direct_skills": analysis["direct_skills"],
#         # "project_skills": analysis["project_skills"],
#         # "all_skills": analysis["all_skills"],
#         "projects": analysis["projects"],
#         "employment_records": analysis.get("employment_records", []),
#     }
#     # for field in (
#     #     "name",
#     #     "email",
#     #     "phone",
#     #     "location",
#     #     "linkedin",
#     #     "github",
#     #     "top_skills",
#     #     "education_records",
#     #     "certifications",
#     # ):
#     #     if field in analysis:
#     #         result[field] = analysis[field]
#     #     elif field == "certifications" and analysis["extraction_source"] == "fallback":
#     #         result[field] = []
#     for field in ("top_skills", "certifications"):
#         if field in analysis:
#             result[field] = analysis[field]
#         elif field == "certifications" and analysis["extraction_source"] == "fallback":
#             result[field] = []
#     return result
