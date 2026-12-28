from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pymupdf as fitz
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import TypeAdapter, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.cors import CORSMiddleware

from pdf_editor_backend.errors import DocumentError
from pdf_editor_backend.jobs import JobOutput, jobs
from pdf_editor_backend.schemas import (
    OCRPageResult,
    PageRange,
    RedactionRegion,
    ScanPageEdit,
)
from pdf_editor_backend.schemas import TextOverlay as ScanTextOverlay
from pdf_editor_backend.services import pdf_ops, scan_editor

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1")
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_TOTAL_UPLOAD_BYTES = 250 * 1024 * 1024
MAX_MERGE_FILES = 20
MAX_IMAGE_FILES = 20
MAX_INLINE_OCR_PAGES = 2
MAX_INLINE_EXPORT_PAGES = 2
MAX_BACKGROUND_SCAN_PAGES = 100
MAX_BACKGROUND_JOB_SECONDS = 15 * 60
MAX_REQUEST_BYTES = MAX_TOTAL_UPLOAD_BYTES + 2 * 1024 * 1024
JOB_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
DEFAULT_CORS_ORIGINS = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:5174",
    "app://renderer",
)


def _cors_origins() -> list[str]:
    configured = os.environ.get("PDF_EDITOR_CORS_ORIGINS", "")
    origins = [
        origin.strip().rstrip("/")
        for origin in configured.split(",")
        if origin.strip()
    ]
    for origin in origins:
        parsed = urlsplit(origin)
        if (
            origin == "*"
            or parsed.scheme not in {"http", "https", "app"}
            or not parsed.netloc
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "PDF_EDITOR_CORS_ORIGINS must contain comma-separated origins, "
                "without paths or wildcards."
            )
    return [*DEFAULT_CORS_ORIGINS, *origins]


def _workspace() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="pdf-editor-") as directory:
        yield Path(directory)


async def _store_upload(
    upload: UploadFile,
    workspace: Path,
    index: int = 0,
    *,
    allow_encrypted: bool = False,
) -> Path:
    destination = workspace / f"upload-{index}.pdf"
    total = 0
    try:
        content_type = (upload.content_type or "").split(";", 1)[0].strip().lower()
        if content_type not in {
            "application/pdf",
            "application/octet-stream",
            "application/x-pdf",
            "",
        }:
            raise HTTPException(
                status_code=415, detail="Upload must have a PDF content type."
            )
        if upload.size is not None and upload.size > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413, detail="Upload exceeds the 100 MiB limit."
            )
        with destination.open("xb") as stream:
            while chunk := await upload.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413, detail="Upload exceeds the 100 MiB limit."
                    )
                stream.write(chunk)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()
    if total == 0:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    with destination.open("rb") as stream:
        has_pdf_header = b"%PDF-" in stream.read(1024)
    if not has_pdf_header:
        destination.unlink(missing_ok=True)
        raise DocumentError(
            "Upload does not contain a valid PDF header.", code="invalid_pdf"
        )
    try:
        if allow_encrypted:
            with fitz.open(destination):
                pass
        else:
            await run_in_threadpool(scan_editor.page_count, destination)
    except Exception as exc:
        destination.unlink(missing_ok=True)
        if isinstance(exc, DocumentError):
            raise
        raise DocumentError(
            "Unable to read the PDF document.", code="invalid_pdf"
        ) from exc
    return destination


async def _store_image_upload(upload: UploadFile, workspace: Path, index: int) -> Path:
    content_type = (upload.content_type or "").split(";", 1)[0].strip().lower()
    extension = Path(upload.filename or "").suffix.lower()
    allowed = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
    if extension not in allowed or content_type not in {
        allowed[extension],
        "application/octet-stream",
        "",
    }:
        raise HTTPException(
            status_code=415, detail="Only PNG and JPEG images are supported."
        )
    destination = workspace / f"image-{index}{extension}"
    total = 0
    try:
        with destination.open("xb") as stream:
            while chunk := await upload.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413, detail="Upload exceeds the 100 MiB limit."
                    )
                stream.write(chunk)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()
    if total == 0:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Uploaded image is empty.")
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(destination) as image:
            if image.width * image.height > scan_editor.MAX_RENDER_PIXELS:
                raise DocumentError(
                    "Image exceeds the 15-million-pixel safety limit.",
                    code="page_too_large",
                )
            image.verify()
    except DocumentError:
        destination.unlink(missing_ok=True)
        raise
    except (OSError, UnidentifiedImageError) as exc:
        destination.unlink(missing_ok=True)
        raise DocumentError(
            "Upload is not a valid PNG or JPEG image.", code="invalid_image"
        ) from exc
    return destination


async def _store_conversion_upload(
    upload: UploadFile, workspace: Path, index: int, extensions: set[str]
) -> Path:
    extension = Path(upload.filename or "").suffix.lower()
    if extension not in extensions:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported input type. Choose one of: {', '.join(sorted(extensions))}.",
        )
    destination = workspace / f"convert-{index}{extension}"
    total = 0
    try:
        with destination.open("xb") as stream:
            while chunk := await upload.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413, detail="Upload exceeds the 100 MiB limit."
                    )
                stream.write(chunk)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()
    if total == 0:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    return destination


def _parse_json(value: str, adapter: TypeAdapter, field: str):
    try:
        return adapter.validate_json(value)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid {field}: {exc}") from exc


def _download(
    path: Path, filename: str, media_type: str = "application/pdf"
) -> FileResponse:
    safe_filename = Path(filename).name
    return FileResponse(
        path,
        filename=safe_filename,
        media_type=media_type,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


async def _store_job_upload(upload: UploadFile, kind: str) -> tuple[str, Path]:
    job_id, directory = jobs.create(kind)
    try:
        source = await _store_upload(upload, directory)
    except Exception:
        jobs.discard(job_id)
        raise
    return job_id, source


def _job_accepted(job_id: str) -> dict[str, object]:
    return {
        "job_id": job_id,
        "status": "queued",
        "status_url": f"/v1/jobs/{job_id}",
        "download_url": f"/v1/jobs/{job_id}/download",
    }


def _validate_job_id(job_id: str) -> None:
    if not JOB_ID_PATTERN.fullmatch(job_id):
        raise DocumentError(
            "Background job was not found or has expired.", code="job_not_found"
        )


def _scan_pages(
    source: Path,
    count: int,
    edits: list[ScanPageEdit],
    *,
    dpi: int,
    searchable: bool,
    languages: str,
    engine: str,
    deskew: bool,
    denoise: bool,
    progress: Callable[[int], None] | None = None,
):
    started_at = time.monotonic()
    edit_by_page = {edit.page: edit for edit in edits}
    font_data_cache: dict[tuple[int, str, str, int, bool], bytes] = {}
    for page_index in range(count):
        if time.monotonic() - started_at > MAX_BACKGROUND_JOB_SECONDS:
            raise DocumentError(
                "Scan export exceeded the 15-minute processing limit.",
                code="job_timeout",
            )
        image = scan_editor.render_page(source, page_index, dpi)
        image = scan_editor.preprocess_image(image, deskew=deskew, denoise=denoise)
        edit = edit_by_page.get(page_index)
        if edit is not None and edit.inpaint_regions:
            image = scan_editor.inpaint_regions(image, edit.inpaint_regions)
        if edit is not None and edit.overlays:
            styled_overlays = []
            for overlay in edit.overlays:
                font_data = None
                if overlay.font_name:
                    font_key = (
                        page_index,
                        overlay.font_name,
                        overlay.font_family,
                        overlay.font_weight,
                        overlay.italic,
                    )
                    if font_key not in font_data_cache:
                        font_data_cache[font_key] = (
                            pdf_ops.extract_embedded_font(
                                source, page_index, overlay.font_name
                            )
                            or scan_editor.font_data_for_overlay(
                                overlay.font_name,
                                overlay.font_family,
                                overlay.font_weight,
                                overlay.italic,
                            )
                        )
                    font_data = font_data_cache[font_key]
                styled_overlays.append(
                    _scan_text_overlay(overlay, edit, font_data=font_data)
                )
            image = scan_editor.render_text_overlays(
                image,
                styled_overlays,
            )
        spans = None
        if searchable:
            spans = (
                edit.ocr_spans
                if edit is not None and edit.ocr_spans is not None
                else scan_editor.run_ocr(image, engine=engine, languages=languages)
            )
        if progress is not None:
            progress(round((page_index + 1) * 100 / count))
        yield image, spans


def _scan_text_overlay(
    overlay: ScanTextOverlay,
    edit: ScanPageEdit,
    *,
    font_data: bytes | None = None,
) -> scan_editor.TextOverlay:
    # "match" takes its style from the nearest recognized line on this page.
    candidate = None
    if edit.ocr_spans:
        candidate = min(
            edit.ocr_spans,
            key=lambda span: (
                ((span.rect.x0 + span.rect.x1) / 2 - overlay.x) ** 2
                + ((span.rect.y0 + span.rect.y1) / 2 - overlay.y) ** 2
            ),
        )
    matching = overlay.font_family == "match"
    return scan_editor.TextOverlay(
        text=overlay.text,
        x=overlay.x,
        y=overlay.y,
        font_size=overlay.font_size,
        color=candidate.color
        if matching and candidate and candidate.color
        else overlay.color,
        font_family=(
            candidate.font_family
            if matching and candidate and candidate.font_family
            else "serif"
            if matching
            else overlay.font_family
        ),
        font_name=overlay.font_name,
        font_data=font_data,
        font_weight=(
            candidate.font_weight
            if matching and candidate and candidate.font_weight is not None
            else overlay.font_weight
        ),
        italic=(
            candidate.italic
            if matching and candidate and candidate.italic is not None
            else overlay.italic
        ),
        rotation=overlay.rotation,
        baseline_offset=overlay.baseline_offset,
        baseline_position=overlay.baseline_position,
        max_width=overlay.max_width,
        nudge_x=overlay.nudge_x,
        nudge_y=overlay.nudge_y,
        align=overlay.align,
        line_height=overlay.line_height,
    )


@router.post("/pdf/merge")
async def merge_pdfs(
    files: list[UploadFile] = File(...),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    if not files or len(files) > MAX_MERGE_FILES:
        raise HTTPException(
            status_code=422,
            detail=f"Provide between 1 and {MAX_MERGE_FILES} PDF files.",
        )
    sources: list[Path] = []
    total_size = 0
    for index, file in enumerate(files):
        if file.size is not None and total_size + file.size > MAX_TOTAL_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413, detail="Combined uploads exceed the 250 MiB limit."
            )
        source = await _store_upload(file, workspace, index)
        total_size += source.stat().st_size
        if total_size > MAX_TOTAL_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413, detail="Combined uploads exceed the 250 MiB limit."
            )
        sources.append(source)
    output = await run_in_threadpool(
        pdf_ops.merge_pdfs, sources, workspace / "merged.pdf"
    )
    return _download(output, "merged.pdf")


@router.post("/pdf/split")
async def split_pdf(
    file: UploadFile = File(...),
    ranges: str = Form(
        ..., description="JSON array of inclusive zero-based {start,end} ranges."
    ),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    selected_ranges = _parse_json(ranges, TypeAdapter(list[PageRange]), "ranges")
    outputs = await run_in_threadpool(
        pdf_ops.split_pdf, source, selected_ranges, workspace / "split"
    )
    archive = workspace / "split-pages.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in outputs:
            bundle.write(path, arcname=path.name)
    return _download(archive, "split-pages.zip", "application/zip")


@router.post("/pdf/rotate")
async def rotate_pdf(
    file: UploadFile = File(...),
    pages: str = Form(..., description="JSON array of zero-based page indices."),
    degrees: int = Form(...),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    indices = _parse_json(pages, TypeAdapter(list[int]), "pages")
    output = await run_in_threadpool(
        pdf_ops.rotate_pdf, source, indices, degrees, workspace / "rotated.pdf"
    )
    return _download(output, "rotated.pdf")


@router.post("/pdf/reorder")
async def reorder_pdf(
    file: UploadFile = File(...),
    pages: str = Form(
        ..., description="Complete output page order; zero-based indices."
    ),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    indices = _parse_json(pages, TypeAdapter(list[int]), "pages")
    output = await run_in_threadpool(
        pdf_ops.reorder_pdf, source, indices, workspace / "reordered.pdf"
    )
    return _download(output, "reordered.pdf")


@router.post("/pdf/delete-pages")
async def delete_pages(
    file: UploadFile = File(...),
    pages: str = Form(
        ..., description="JSON array of zero-based page indices to remove."
    ),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    indices = _parse_json(pages, TypeAdapter(list[int]), "pages")
    output = await run_in_threadpool(
        pdf_ops.delete_pages, source, indices, workspace / "pages-deleted.pdf"
    )
    return _download(output, "pages-deleted.pdf")


@router.post("/pdf/extract-pages")
async def extract_pages(
    file: UploadFile = File(...),
    pages: str = Form(
        ..., description="JSON array of zero-based page indices to extract."
    ),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    indices = _parse_json(pages, TypeAdapter(list[int]), "pages")
    output = await run_in_threadpool(
        pdf_ops.extract_pages, source, indices, workspace / "extracted.pdf"
    )
    return _download(output, "extracted.pdf")


@router.post("/pdf/compress")
async def compress_pdf(
    file: UploadFile = File(...),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    output = await run_in_threadpool(
        pdf_ops.compress_pdf, source, workspace / "compressed.pdf"
    )
    return _download(output, "compressed.pdf")


@router.post("/pdf/crop")
async def crop_pdf(
    file: UploadFile = File(...),
    regions: str = Form(..., description="JSON array of page + PDF-point rectangles."),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    selected = _parse_json(regions, TypeAdapter(list[RedactionRegion]), "regions")
    output = await run_in_threadpool(
        pdf_ops.crop_pdf,
        source,
        workspace / "cropped.pdf",
        [(region.page, region.rect) for region in selected],
    )
    return _download(output, "cropped.pdf")


@router.post("/pdf/page-numbers")
async def number_pages(
    file: UploadFile = File(...),
    start: int = Form(1, ge=1),
    pages: str | None = Form(
        None, description="Optional JSON array of zero-based page indices."
    ),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    indices = (
        None if pages is None else _parse_json(pages, TypeAdapter(list[int]), "pages")
    )
    output = await run_in_threadpool(
        lambda: pdf_ops.add_page_numbers(
            source, workspace / "numbered.pdf", start=start, pages=indices
        )
    )
    return _download(output, "numbered.pdf")


@router.post("/pdf/protect")
async def protect_pdf(
    file: UploadFile = File(...),
    password: str = Form(..., min_length=1, max_length=256),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    output = await run_in_threadpool(
        lambda: pdf_ops.protect_pdf(
            source, workspace / "protected.pdf", user_password=password
        )
    )
    return _download(output, "protected.pdf")


@router.post("/pdf/unlock")
async def unlock_pdf(
    file: UploadFile = File(...),
    password: str = Form(..., max_length=256),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace, allow_encrypted=True)
    output = await run_in_threadpool(
        pdf_ops.unlock_pdf, source, workspace / "unlocked.pdf", password
    )
    return _download(output, "unlocked.pdf")


@router.post("/convert/images-to-pdf")
async def images_to_pdf(
    files: list[UploadFile] = File(...),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    if not files or len(files) > MAX_IMAGE_FILES:
        raise HTTPException(
            status_code=422,
            detail=f"Provide between 1 and {MAX_IMAGE_FILES} PNG or JPEG images.",
        )
    sources: list[Path] = []
    total_size = 0
    for index, file in enumerate(files):
        source = await _store_image_upload(file, workspace, index)
        total_size += source.stat().st_size
        if total_size > MAX_TOTAL_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413, detail="Combined uploads exceed the 250 MiB limit."
            )
        sources.append(source)
    output = await run_in_threadpool(
        pdf_ops.images_to_pdf, sources, workspace / "images.pdf"
    )
    return _download(output, "images.pdf")


@router.post("/convert/office-to-pdf")
async def office_to_pdf(
    file: UploadFile = File(...),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    converter = shutil.which("soffice") or shutil.which("libreoffice")
    if not converter:
        raise DocumentError(
            "Office conversion requires a local LibreOffice installation.",
            code="dependency_unavailable",
        )
    source = await _store_conversion_upload(
        file,
        workspace,
        0,
        {".doc", ".docx", ".odt", ".ppt", ".pptx", ".odp", ".xls", ".xlsx", ".ods"},
    )

    def convert() -> Path:
        profile = (workspace / "libreoffice-profile").as_uri()
        try:
            result = subprocess.run(
                [
                    converter,
                    f"-env:UserInstallation={profile}",
                    "--headless",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(workspace),
                    str(source),
                ],
                capture_output=True,
                check=False,
                timeout=120,
            )
        except subprocess.TimeoutExpired as exc:
            raise DocumentError(
                "Office conversion exceeded 120 seconds.", code="conversion_timeout"
            ) from exc
        output = source.with_suffix(".pdf")
        if result.returncode != 0 or not output.is_file():
            raise DocumentError(
                "LibreOffice could not convert this document.", code="conversion_failed"
            )
        return output

    output = await run_in_threadpool(convert)
    return _download(output, "converted.pdf")


@router.post("/convert/html-to-pdf")
async def html_to_pdf(
    file: UploadFile = File(...),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    if importlib.util.find_spec("weasyprint") is None:
        raise DocumentError(
            "HTML conversion requires the optional WeasyPrint package.",
            code="dependency_unavailable",
        )
    source = await _store_conversion_upload(file, workspace, 0, {".html", ".htm"})
    output = workspace / "html.pdf"

    def convert() -> None:
        from weasyprint import HTML
        from weasyprint.urls import default_url_fetcher

        def local_only_fetcher(url: str) -> dict[str, object]:
            if url.startswith("data:"):
                return default_url_fetcher(url)
            raise ValueError("External and local-file resources are blocked.")

        try:
            HTML(filename=str(source), url_fetcher=local_only_fetcher).write_pdf(output)
        except Exception as exc:
            raise DocumentError(
                "WeasyPrint could not convert this HTML document.",
                code="conversion_failed",
            ) from exc

    await run_in_threadpool(convert)
    return _download(output, "converted.pdf")


@router.post("/convert/pdf-to-images")
async def pdf_to_images(
    file: UploadFile = File(...),
    pages: str | None = Form(
        None, description="Optional JSON array of zero-based page indices."
    ),
    dpi: int = Form(150, ge=72, le=300),
    format: str = Form("png", pattern="^(png|jpeg)$"),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    count = await run_in_threadpool(scan_editor.page_count, source)
    indices = (
        list(range(count))
        if pages is None
        else _parse_json(pages, TypeAdapter(list[int]), "pages")
    )
    await run_in_threadpool(scan_editor.validate_render_budget, source, indices, dpi)
    archive = workspace / "converted-images.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for index in indices:
            image = await run_in_threadpool(scan_editor.render_page, source, index, dpi)
            image_path = workspace / f"page-{index + 1}.{format}"
            if format == "png":
                image.save(image_path, format="PNG")
            else:
                image.save(image_path, format="JPEG", quality=92)
            bundle.write(image_path, arcname=image_path.name)
    return _download(archive, "pdf-images.zip", "application/zip")


@router.post("/convert/pdf-to-text")
async def pdf_to_text(
    file: UploadFile = File(...),
    pages: str | None = Form(
        None, description="Optional JSON array of zero-based page indices."
    ),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    indices = (
        None if pages is None else _parse_json(pages, TypeAdapter(list[int]), "pages")
    )
    output = await run_in_threadpool(
        pdf_ops.pdf_to_text, source, workspace / "document.txt", indices
    )
    return _download(output, "document.txt", "text/plain; charset=utf-8")


@router.get("/capabilities")
def capabilities() -> dict[str, object]:
    office_available = bool(shutil.which("soffice") or shutil.which("libreoffice"))
    html_available = importlib.util.find_spec("weasyprint") is not None
    return {
        "organize": {
            "merge": True,
            "split": True,
            "rotate": True,
            "reorder": True,
            "delete": True,
            "extract": True,
            "compress": True,
        },
        "convert": {
            "images_to_pdf": True,
            "pdf_to_images": True,
            "pdf_to_text": True,
            "ocr_searchable_pdf": True,
            "office_to_pdf": {
                "available": office_available,
                "reason": ""
                if office_available
                else "Install LibreOffice to enable Office conversion.",
            },
            "html_to_pdf": {
                "available": html_available,
                "reason": ""
                if html_available
                else "Install WeasyPrint to enable HTML conversion.",
            },
        },
        "edit_security": {
            "watermark": True,
            "page_numbers": True,
            "crop": True,
            "redact": True,
            "protect": True,
            "unlock": True,
        },
    }


@router.post("/pdf/watermark")
async def watermark_pdf(
    file: UploadFile = File(...),
    text: str = Form(...),
    pages: str | None = Form(
        None, description="Optional JSON array of zero-based page indices."
    ),
    opacity: float = Form(0.25, ge=0, le=1),
    font_size: float = Form(36, gt=0, le=200),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    indices = (
        None if pages is None else _parse_json(pages, TypeAdapter(list[int]), "pages")
    )
    output = await run_in_threadpool(
        lambda: pdf_ops.add_watermark(
            source,
            workspace / "watermarked.pdf",
            text,
            pages=indices,
            opacity=opacity,
            font_size=font_size,
        )
    )
    return _download(output, "watermarked.pdf")


@router.post("/pdf/forms/fill")
async def fill_form(
    file: UploadFile = File(...),
    fields: str = Form(
        ..., description="JSON object mapping AcroForm field names to values."
    ),
    flatten: bool = Form(False),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    field_values = _parse_json(fields, TypeAdapter(dict[str, str]), "fields")
    output = await run_in_threadpool(
        lambda: pdf_ops.fill_acroform(
            source, workspace / "form-filled.pdf", field_values, flatten=flatten
        )
    )
    return _download(output, "form-filled.pdf")


@router.post("/pdf/redactions")
async def redact_pdf(
    file: UploadFile = File(...),
    regions: str = Form(
        ..., description="JSON array of page + point-coordinate rectangles."
    ),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    selected_regions = _parse_json(
        regions, TypeAdapter(list[RedactionRegion]), "regions"
    )
    output = await run_in_threadpool(
        pdf_ops.redact_pdf,
        source,
        workspace / "redacted.pdf",
        [(region.page, region.rect) for region in selected_regions],
    )
    return _download(output, "redacted.pdf")


@router.post("/pdf/text-boxes")
async def inspect_text(
    file: UploadFile = File(...),
    pages: str | None = Form(
        None, description="Optional JSON array of zero-based page indices."
    ),
    workspace: Path = Depends(_workspace),
) -> list[dict[str, object]]:
    source = await _store_upload(file, workspace)
    indices = (
        None if pages is None else _parse_json(pages, TypeAdapter(list[int]), "pages")
    )
    return await run_in_threadpool(pdf_ops.inspect_text_boxes, source, indices)


@router.post("/pdf/font")
async def extract_pdf_font(
    file: UploadFile = File(...),
    page: int = Form(..., ge=0),
    font_name: str = Form(..., min_length=1, max_length=200),
    font_family: str = Form("serif"),
    font_weight: int = Form(400, ge=400, le=700),
    italic: bool = Form(False),
    workspace: Path = Depends(_workspace),
) -> Response:
    source = await _store_upload(file, workspace)
    if font_weight not in (400, 700):
        raise DocumentError("Font weight must be 400 or 700.", code="invalid_font")
    font_data = await run_in_threadpool(
        pdf_ops.extract_embedded_font, source, page, font_name
    )
    if font_data is None:
        font_data = await run_in_threadpool(
            scan_editor.font_data_for_overlay,
            font_name,
            font_family,
            font_weight,
            italic,
        )
    return Response(
        content=font_data,
        media_type="font/ttf",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/scan/render")
async def render_scan_page(
    file: UploadFile = File(...),
    page: int = Form(..., ge=0),
    dpi: int = Form(300, ge=72, le=600),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    image = await run_in_threadpool(scan_editor.render_page, source, page, dpi)
    output = workspace / f"page-{page}.png"
    image.save(output, format="PNG")
    return _download(output, output.name, "image/png")


@router.post("/scan/ocr", response_model=list[OCRPageResult])
async def ocr_document(
    file: UploadFile = File(...),
    pages: list[int] | None = Query(
        None, description="Zero-based page indices; defaults to all pages."
    ),
    languages: str = Query("ben+eng"),
    engine: str = Query("tesseract", pattern="^(tesseract|paddle)$"),
    dpi: int = Query(300, ge=72, le=600),
    deskew: bool = Query(True),
    denoise: bool = Query(True),
    workspace: Path = Depends(_workspace),
) -> list[OCRPageResult]:
    source = await _store_upload(file, workspace)
    results: list[OCRPageResult] = []
    count = scan_editor.page_count(source)
    selected_pages = list(range(count)) if pages is None else pages
    if not selected_pages or any(
        index < 0 or index >= count for index in selected_pages
    ):
        raise DocumentError(
            "OCR page selection is outside the document.", code="invalid_pages"
        )
    if len(selected_pages) > MAX_INLINE_OCR_PAGES:
        raise DocumentError(
            f"Synchronous OCR is limited to {MAX_INLINE_OCR_PAGES} pages; use /v1/scan/ocr/jobs.",
            code="ocr_requires_background_job",
        )
    await run_in_threadpool(
        scan_editor.validate_render_budget, source, selected_pages, dpi
    )
    for index in selected_pages:
        image = await run_in_threadpool(scan_editor.render_page, source, index, dpi)
        prepared = await run_in_threadpool(
            scan_editor.preprocess_image, image, deskew=deskew, denoise=denoise
        )
        spans = await run_in_threadpool(
            scan_editor.run_ocr, prepared, engine=engine, languages=languages
        )
        results.append(
            OCRPageResult(
                page=index,
                width=prepared.width,
                height=prepared.height,
                spans=spans,
            )
        )
    return results


@router.post("/scan/ocr/jobs", status_code=202)
async def start_ocr_job(
    file: UploadFile = File(...),
    pages: list[int] | None = Query(
        None, description="Zero-based page indices; defaults to all pages."
    ),
    languages: str = Query("ben+eng"),
    engine: str = Query("tesseract", pattern="^(tesseract|paddle)$"),
    dpi: int = Query(300, ge=72, le=600),
    deskew: bool = Query(True),
    denoise: bool = Query(True),
) -> dict[str, object]:
    job_id, source = await _store_job_upload(file, "scan-ocr")
    try:
        count = await run_in_threadpool(scan_editor.page_count, source)
        selected_pages = list(range(count)) if pages is None else pages
        if not selected_pages or any(
            index < 0 or index >= count for index in selected_pages
        ):
            raise DocumentError(
                "OCR page selection is outside the document.", code="invalid_pages"
            )
        if len(selected_pages) > MAX_BACKGROUND_SCAN_PAGES:
            raise DocumentError(
                f"OCR jobs are limited to {MAX_BACKGROUND_SCAN_PAGES} pages.",
                code="too_many_pages",
            )
        await run_in_threadpool(
            scan_editor.validate_render_budget, source, selected_pages, dpi
        )

        def worker(
            job_directory: Path, update_progress: Callable[[int], None]
        ) -> JobOutput:
            output_path = job_directory / "ocr-results.json"
            with output_path.open("w", encoding="utf-8") as output_stream:
                output_stream.write("[")
                started_at = time.monotonic()
                for position, page_index in enumerate(selected_pages):
                    if time.monotonic() - started_at > MAX_BACKGROUND_JOB_SECONDS:
                        raise DocumentError(
                            "OCR job exceeded the 15-minute processing limit.",
                            code="job_timeout",
                        )
                    image = scan_editor.render_page(source, page_index, dpi)
                    prepared = scan_editor.preprocess_image(
                        image, deskew=deskew, denoise=denoise
                    )
                    spans = scan_editor.run_ocr(
                        prepared, engine=engine, languages=languages
                    )
                    if position:
                        output_stream.write(",")
                    json.dump(
                        OCRPageResult(
                            page=page_index,
                            width=prepared.width,
                            height=prepared.height,
                            spans=spans,
                        ).model_dump(),
                        output_stream,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    update_progress(round((position + 1) * 100 / len(selected_pages)))
                output_stream.write("]")
            return JobOutput(
                output_path,
                "ocr-results.json",
                "application/json",
                {"pages": len(selected_pages)},
            )

        jobs.submit(job_id, worker)
        return _job_accepted(job_id)
    except Exception:
        jobs.discard(job_id)
        raise


@router.post("/scan/export")
async def export_scans(
    file: UploadFile = File(...),
    edits: str | None = Form(
        None,
        description="JSON array of pixel-coordinate inpaint regions and text overlays by page.",
    ),
    dpi: int = Form(300, ge=72, le=600),
    searchable: bool = Form(False),
    languages: str = Form("ben+eng"),
    engine: str = Form("tesseract", pattern="^(tesseract|paddle)$"),
    deskew: bool = Form(True),
    denoise: bool = Form(True),
    workspace: Path = Depends(_workspace),
) -> FileResponse:
    source = await _store_upload(file, workspace)
    page_edits = (
        []
        if edits is None
        else _parse_json(edits, TypeAdapter(list[ScanPageEdit]), "edits")
    )
    count = scan_editor.page_count(source)
    if any(edit.page >= count for edit in page_edits):
        raise DocumentError(
            "An edited page is outside the document.", code="invalid_pages"
        )
    if count > MAX_BACKGROUND_SCAN_PAGES:
        raise DocumentError(
            f"Scan export is limited to {MAX_BACKGROUND_SCAN_PAGES} pages.",
            code="too_many_pages",
        )
    if count > MAX_INLINE_EXPORT_PAGES:
        raise DocumentError(
            f"Synchronous scan export is limited to {MAX_INLINE_EXPORT_PAGES} pages; "
            "use /v1/scan/export/jobs.",
            code="scan_requires_background_job",
        )
    await run_in_threadpool(
        scan_editor.validate_render_budget, source, range(count), dpi
    )
    output = await run_in_threadpool(
        scan_editor.export_scan_pdf_pages,
        _scan_pages(
            source,
            count,
            page_edits,
            dpi=dpi,
            searchable=searchable,
            languages=languages,
            engine=engine,
            deskew=deskew,
            denoise=denoise,
        ),
        workspace / "scan-export.pdf",
        dpi=dpi,
    )
    return _download(output, "scan-export.pdf")


@router.post("/scan/export/jobs", status_code=202)
async def start_scan_export_job(
    file: UploadFile = File(...),
    edits: str | None = Form(
        None,
        description="JSON array of pixel-coordinate inpaint regions, text overlays, and corrected OCR spans.",
    ),
    dpi: int = Form(300, ge=72, le=600),
    searchable: bool = Form(False),
    languages: str = Form("ben+eng"),
    engine: str = Form("tesseract", pattern="^(tesseract|paddle)$"),
    deskew: bool = Form(True),
    denoise: bool = Form(True),
) -> dict[str, object]:
    job_id, source = await _store_job_upload(file, "scan-export")
    try:
        page_edits = (
            []
            if edits is None
            else _parse_json(edits, TypeAdapter(list[ScanPageEdit]), "edits")
        )
        count = await run_in_threadpool(scan_editor.page_count, source)
        if any(edit.page >= count for edit in page_edits):
            raise DocumentError(
                "An edited page is outside the document.", code="invalid_pages"
            )
        if count > MAX_BACKGROUND_SCAN_PAGES:
            raise DocumentError(
                f"Scan export jobs are limited to {MAX_BACKGROUND_SCAN_PAGES} pages.",
                code="too_many_pages",
            )
        await run_in_threadpool(
            scan_editor.validate_render_budget, source, range(count), dpi
        )

        def worker(
            job_directory: Path, update_progress: Callable[[int], None]
        ) -> JobOutput:
            output_path = job_directory / "scan-export.pdf"
            scan_editor.export_scan_pdf_pages(
                _scan_pages(
                    source,
                    count,
                    page_edits,
                    dpi=dpi,
                    searchable=searchable,
                    languages=languages,
                    engine=engine,
                    deskew=deskew,
                    denoise=denoise,
                    progress=update_progress,
                ),
                output_path,
                dpi=dpi,
            )
            filename = "searchable.pdf" if searchable else "visual.pdf"
            return JobOutput(
                output_path,
                filename,
                "application/pdf",
                {"pages": count, "searchable": searchable},
            )

        jobs.submit(job_id, worker)
        return _job_accepted(job_id)
    except Exception:
        jobs.discard(job_id)
        raise


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, object]:
    _validate_job_id(job_id)
    return jobs.get(job_id)


@router.get("/jobs/{job_id}/download")
def download_job(job_id: str) -> FileResponse:
    _validate_job_id(job_id)
    output = jobs.download(job_id)
    return _download(output.path, output.filename, output.media_type)


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/fonts")
def fonts() -> list[dict[str, object]]:
    return scan_editor.font_options()


@router.get("/fonts/bengali")
def bengali_font() -> FileResponse:
    font = scan_editor.DEFAULT_FONT_PATH
    if not font.is_file():
        raise DocumentError(
            "The bundled Bengali preview font is unavailable.",
            code="dependency_unavailable",
        )
    return FileResponse(
        font,
        media_type="font/ttf",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


def create_app() -> FastAPI:
    application = FastAPI(
        title="PDF Editor API",
        version="0.1.0",
        max_body_size=MAX_REQUEST_BYTES,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
        expose_headers=["Content-Disposition", "Content-Length"],
        allow_credentials=False,
    )

    @application.middleware("http")
    async def request_security_headers(request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
                if declared_length < 0:
                    return JSONResponse(
                        status_code=400,
                        content={"detail": "Invalid Content-Length header."},
                    )
                if declared_length > MAX_REQUEST_BYTES:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "Request exceeds the 252 MiB limit."},
                    )
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid Content-Length header."},
                )
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @application.exception_handler(DocumentError)
    async def document_error_handler(_, exc: DocumentError) -> JSONResponse:
        status_code = {
            "dependency_unavailable": 503,
            "job_queue_full": 503,
            "job_unavailable": 503,
            "job_not_found": 404,
            "job_not_ready": 409,
            "job_output_unavailable": 404,
            "ocr_requires_background_job": 413,
            "scan_requires_background_job": 413,
            "too_many_pages": 413,
            "page_too_large": 413,
            "scan_pixel_budget_exceeded": 413,
        }.get(exc.code, 400)
        return JSONResponse(
            status_code=status_code,
            content={"error": {"code": exc.code, "message": str(exc)}},
        )

    @application.exception_handler(Exception)
    async def unexpected_error_handler(_, exc: Exception) -> JSONResponse:
        logger.error(
            "Unhandled document API failure",
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "The document operation failed unexpectedly.",
                }
            },
        )

    application.include_router(router)
    return application


app = create_app()
