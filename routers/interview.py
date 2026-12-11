
<<<<<<< HEAD
=======
import asyncio
from pathlib import Path

>>>>>>> origin/feat/mounika-resume-parsing
from fastapi import APIRouter, UploadFile, File, HTTPException, status
from fastapi.responses import JSONResponse

from standalone_resume_pipeline.extraction import (
    MAX_TEXT_CHARS,
    clean_extracted_text,
    extract_pdf_text,
    extract_docx_text,
    mask_pii_before_groq,
    validate_extraction_shape,
)
from standalone_resume_pipeline.groq_extractor import call_groq

router = APIRouter()

MAX_SIZE = 5 * 1024 * 1024


@router.post("/interview/upload-resume", response_class=JSONResponse)
async def upload_resume(file: UploadFile = File(...)):

<<<<<<< HEAD
    content = await file.read(MAX_SIZE + 1)

    if len(content) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty file"
=======
    filename = file.filename or ""
    ext = Path(filename).suffix.lower().lstrip(".")

    if ext not in {"pdf", "docx", "txt"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported file type. Upload PDF, DOCX, or TXT.",
        )

    content = await file.read(MAX_SIZE + 1)

    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty file.",
>>>>>>> origin/feat/mounika-resume-parsing
        )

    if len(content) > MAX_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
<<<<<<< HEAD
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
=======
            detail="File too large (max 5 MiB).",
        )

    # Extract text using the standalone pipeline.
    try:
        if ext == "pdf":
            raw_text = extract_pdf_text(content)

        elif ext == "docx":
            raw_text = extract_docx_text(content)

        else:
            raw_text = content.decode("utf-8-sig")

    except UnicodeDecodeError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The TXT file must use valid UTF-8 encoding.",
>>>>>>> origin/feat/mounika-resume-parsing
        )

    except Exception:
        raise HTTPException(
<<<<<<< HEAD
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
=======
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The uploaded file could not be read.",
        )

    # Preserve standalone cleaning and privacy-filtering behavior.
    cleaned_text = clean_extracted_text(raw_text)

    if not cleaned_text:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No readable text found in the uploaded file.",
        )

    masked_text, _ = mask_pii_before_groq(cleaned_text)

    if not masked_text.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No usable text remains after privacy filtering.",
        )

    if len(masked_text) > MAX_TEXT_CHARS:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Resume text exceeds the {MAX_TEXT_CHARS}-character limit.",
        )

    # Groq is synchronous, so execute it outside the event loop.
    try:
        extraction, _ = await asyncio.to_thread(
            call_groq,
            masked_text,
        )

        validate_extraction_shape(extraction)

    except RuntimeError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Resume extraction service is unavailable. Check Groq configuration.",
>>>>>>> origin/feat/mounika-resume-parsing
        )

    except Exception:
        raise HTTPException(
<<<<<<< HEAD
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while processing the upload."
        )

    return analysis




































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
=======
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Resume extraction failed. Please try again.",
        )

    return extraction
>>>>>>> origin/feat/mounika-resume-parsing
