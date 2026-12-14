
import asyncio
from pathlib import Path

from fastapi import APIRouter, UploadFile, File, HTTPException, status
from fastapi.responses import JSONResponse

from standalone_resume_pipeline.extraction import (
    MAX_TEXT_CHARS,
    clean_extracted_text,
    extract_pdf_text,
    extract_docx_text,
    extract_explicit_target_role,
    flag_future_employment_records,
    mask_pii_before_groq,
    normalize_candidate_category,
    validate_extraction_shape,
)
from standalone_resume_pipeline.groq_extractor import call_groq

router = APIRouter()

MAX_SIZE = 5 * 1024 * 1024


@router.post("/interview/upload-resume", response_class=JSONResponse)
async def upload_resume(file: UploadFile = File(...)):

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
        )

    if len(content) > MAX_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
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
        )

    except Exception:
        raise HTTPException(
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
        flag_future_employment_records(extraction)
        if not isinstance(extraction.get("target_role"), str) or not extraction["target_role"].strip():
            extraction["target_role"] = extract_explicit_target_role(cleaned_text)
        normalize_candidate_category(extraction)

    except RuntimeError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Resume extraction service is unavailable. Check Groq configuration.",
        )

    except Exception:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Resume extraction failed. Please try again.",
        )

    return extraction
