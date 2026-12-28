from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from pathlib import Path

import pymupdf as fitz
from pypdf import PdfReader, PdfWriter

from pdf_editor_backend.errors import DocumentError
from pdf_editor_backend.schemas import PageRange, Rect


def _input(path: str | Path) -> Path:
    source = Path(path).resolve()
    if not source.is_file():
        raise DocumentError(
            f"Input file does not exist: {source.name}", code="input_not_found"
        )
    with source.open("rb") as stream:
        if b"%PDF-" not in stream.read(1024):
            raise DocumentError("Input is not a valid PDF file.", code="invalid_pdf")
    with _open_pdf(source):
        pass
    return source


def _open_pdf(path: Path) -> fitz.Document:
    try:
        document = fitz.open(path)
    except (fitz.FileDataError, fitz.EmptyFileError) as exc:
        raise DocumentError(
            "Unable to read the PDF document.", code="invalid_pdf"
        ) from exc
    if document.needs_pass:
        document.close()
        raise DocumentError(
            "Password-protected PDFs are not supported.", code="encrypted_pdf"
        )
    return document


def _output(source: Path | None, path: str | Path) -> Path:
    destination = Path(path).resolve()
    if source is not None and destination == source:
        raise DocumentError(
            "Output must not overwrite the original file.", code="immutable_input"
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    return destination


def _save_document(
    document: fitz.Document, destination: Path, **options: object
) -> None:
    try:
        document.save(destination, **options)
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def _page_indices(indices: Iterable[int], page_count: int) -> list[int]:
    result = list(indices)
    if not result:
        raise DocumentError("At least one page must be selected.", code="invalid_pages")
    if any(index < 0 or index >= page_count for index in result):
        raise DocumentError(
            f"Page indices must be between 0 and {page_count - 1}.",
            code="invalid_pages",
        )
    return result


def merge_pdfs(inputs: Sequence[str | Path], output: str | Path) -> Path:
    if not inputs:
        raise DocumentError("At least one input PDF is required.", code="invalid_input")
    sources = [_input(path) for path in inputs]
    destination = _output(None, output)
    if destination in sources:
        raise DocumentError(
            "Output must not overwrite an original file.", code="immutable_input"
        )
    writer = PdfWriter()
    try:
        for source in sources:
            writer.append(str(source))
        with destination.open("wb") as stream:
            writer.write(stream)
    except Exception as exc:
        destination.unlink(missing_ok=True)
        raise DocumentError(
            f"Unable to merge PDFs: {exc}", code="pdf_processing_failed"
        ) from exc
    finally:
        writer.close()
    return destination


def split_pdf(
    input_path: str | Path,
    ranges: Sequence[PageRange | tuple[int, int]],
    output_dir: str | Path,
) -> list[Path]:
    source = _input(input_path)
    destination_dir = Path(output_dir).resolve()
    destination_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    try:
        with _open_pdf(source) as document:
            if not ranges:
                raise DocumentError(
                    "At least one page range is required.", code="invalid_pages"
                )
            for range_index, page_range in enumerate(ranges):
                start, end = (
                    (page_range.start, page_range.end)
                    if isinstance(page_range, PageRange)
                    else page_range
                )
                if start < 0 or end < start or end >= document.page_count:
                    raise DocumentError(
                        "Page range is outside the document.", code="invalid_pages"
                    )
                part = fitz.open()
                path = destination_dir / f"split-{range_index + 1}.pdf"
                if path == source:
                    part.close()
                    raise DocumentError(
                        "Output must not overwrite the original file.",
                        code="immutable_input",
                    )
                try:
                    part.insert_pdf(document, from_page=start, to_page=end)
                    part.save(path)
                except Exception:
                    path.unlink(missing_ok=True)
                    raise
                finally:
                    part.close()
                outputs.append(path)
    except Exception:
        for path in outputs:
            path.unlink(missing_ok=True)
        raise
    return outputs


def rotate_pdf(
    input_path: str | Path, pages: Iterable[int], degrees: int, output: str | Path
) -> Path:
    source = _input(input_path)
    if degrees % 90:
        raise DocumentError(
            "Rotation must be a multiple of 90 degrees.", code="invalid_rotation"
        )
    destination = _output(source, output)
    with _open_pdf(source) as document:
        selected = _page_indices(pages, document.page_count)
        for index in selected:
            page = document[index]
            page.set_rotation((page.rotation + degrees) % 360)
        _save_document(document, destination, garbage=4, deflate=True)
    return destination


def reorder_pdf(
    input_path: str | Path, pages: Sequence[int], output: str | Path
) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    reader = PdfReader(str(source), strict=False)
    order = list(pages)
    if len(order) != len(reader.pages) or sorted(order) != list(
        range(len(reader.pages))
    ):
        raise DocumentError(
            "Page order must contain each document page exactly once.",
            code="invalid_pages",
        )
    writer = PdfWriter()
    for index in order:
        writer.add_page(reader.pages[index])
    try:
        with destination.open("wb") as stream:
            writer.write(stream)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        writer.close()
    return destination


def delete_pages(
    input_path: str | Path, pages: Iterable[int], output: str | Path
) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    reader = PdfReader(str(source), strict=False)
    removed = set(_page_indices(pages, len(reader.pages)))
    if len(removed) == len(reader.pages):
        raise DocumentError(
            "Deleting every page would produce an invalid empty PDF.",
            code="invalid_pages",
        )
    writer = PdfWriter()
    for index, page in enumerate(reader.pages):
        if index not in removed:
            writer.add_page(page)
    try:
        with destination.open("wb") as stream:
            writer.write(stream)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        writer.close()
    return destination


def extract_pages(
    input_path: str | Path, pages: Sequence[int], output: str | Path
) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    with _open_pdf(source) as document:
        selected = _page_indices(pages, document.page_count)
        extracted = fitz.open()
        try:
            for index in selected:
                extracted.insert_pdf(document, from_page=index, to_page=index)
            _save_document(extracted, destination, garbage=4, deflate=True)
        finally:
            extracted.close()
    return destination


def compress_pdf(input_path: str | Path, output: str | Path) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    with _open_pdf(source) as document:
        _save_document(
            document,
            destination,
            garbage=4,
            deflate=True,
            deflate_images=True,
            deflate_fonts=True,
            use_objstms=1,
            clean=True,
        )
    return destination


def crop_pdf(
    input_path: str | Path,
    output: str | Path,
    regions: Sequence[tuple[int, Rect | tuple[float, float, float, float]]],
) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    if not regions:
        raise DocumentError(
            "At least one crop region is required.", code="invalid_crop"
        )
    with _open_pdf(source) as document:
        seen: set[int] = set()
        for page_index, region in regions:
            if page_index < 0 or page_index >= document.page_count:
                raise DocumentError(
                    "Crop page is outside the document.", code="invalid_pages"
                )
            bounds = (
                (region.x0, region.y0, region.x1, region.y1)
                if isinstance(region, Rect)
                else region
            )
            rect = fitz.Rect(*bounds)
            page = document[page_index]
            if rect.is_empty or not page.rect.contains(rect):
                raise DocumentError(
                    "Crop rectangle must be inside its page.", code="invalid_crop"
                )
            if page_index in seen:
                raise DocumentError(
                    "Only one crop rectangle per page is supported.",
                    code="invalid_crop",
                )
            page.set_cropbox(rect)
            seen.add(page_index)
        _save_document(document, destination, garbage=4, deflate=True)
    return destination


def add_page_numbers(
    input_path: str | Path,
    output: str | Path,
    *,
    start: int = 1,
    pages: Iterable[int] | None = None,
) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    if start < 1:
        raise DocumentError(
            "Page numbering must start at 1 or higher.", code="invalid_page_number"
        )
    with _open_pdf(source) as document:
        selected = (
            list(range(document.page_count))
            if pages is None
            else _page_indices(pages, document.page_count)
        )
        for position, page_index in enumerate(selected):
            page = document[page_index]
            label = str(start + position)
            page.insert_text(
                fitz.Point(
                    page.rect.width / 2 - fitz.get_text_length(label, fontsize=10) / 2,
                    page.rect.height - 18,
                ),
                label,
                fontsize=10,
                fontname="helv",
                color=(0.2, 0.2, 0.2),
                overlay=True,
            )
        _save_document(document, destination, garbage=4, deflate=True)
    return destination


def images_to_pdf(inputs: Sequence[str | Path], output: str | Path) -> Path:
    if not inputs:
        raise DocumentError("At least one image is required.", code="invalid_input")
    from PIL import Image, UnidentifiedImageError

    frames: list[Image.Image] = []
    try:
        for input_path in inputs:
            try:
                with Image.open(input_path) as source_image:
                    frames.append(source_image.convert("RGB"))
            except (OSError, UnidentifiedImageError) as exc:
                raise DocumentError(
                    f"Unable to read image {Path(input_path).name}.",
                    code="invalid_image",
                ) from exc
        destination = Path(output).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        frames[0].save(
            destination,
            format="PDF",
            save_all=True,
            append_images=frames[1:],
            resolution=150,
        )
        return destination
    finally:
        for frame in frames:
            frame.close()


def pdf_to_text(
    input_path: str | Path, output: str | Path, pages: Iterable[int] | None = None
) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    with (
        _open_pdf(source) as document,
        destination.open("w", encoding="utf-8") as stream,
    ):
        selected = (
            list(range(document.page_count))
            if pages is None
            else _page_indices(pages, document.page_count)
        )
        for page_index in selected:
            stream.write(f"--- Page {page_index + 1} ---\n")
            stream.write(document[page_index].get_text("text"))
            stream.write("\n")
    return destination


def protect_pdf(
    input_path: str | Path,
    output: str | Path,
    *,
    user_password: str,
    owner_password: str | None = None,
) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    if not user_password:
        raise DocumentError(
            "A non-empty password is required.", code="invalid_password"
        )
    with _open_pdf(source) as document:
        _save_document(
            document,
            destination,
            encryption=fitz.PDF_ENCRYPT_AES_256,
            user_pw=user_password,
            owner_pw=owner_password or user_password,
            garbage=4,
            deflate=True,
        )
    return destination


def unlock_pdf(input_path: str | Path, output: str | Path, password: str) -> Path:
    source = Path(input_path).resolve()
    destination = _output(source, output)
    if not source.is_file():
        raise DocumentError(
            f"Input file does not exist: {source.name}", code="input_not_found"
        )
    try:
        document = fitz.open(source)
        if document.needs_pass and document.authenticate(password) == 0:
            document.close()
            raise DocumentError(
                "The PDF password is incorrect.", code="invalid_password"
            )
        try:
            _save_document(
                document,
                destination,
                encryption=fitz.PDF_ENCRYPT_NONE,
                garbage=4,
                deflate=True,
            )
        finally:
            document.close()
    except DocumentError:
        destination.unlink(missing_ok=True)
        raise
    except Exception as exc:
        destination.unlink(missing_ok=True)
        raise DocumentError("Unable to unlock this PDF.", code="invalid_pdf") from exc
    return destination


def add_watermark(
    input_path: str | Path,
    output: str | Path,
    text: str,
    *,
    pages: Iterable[int] | None = None,
    opacity: float = 0.25,
    font_size: float = 36,
    color: tuple[float, float, float] = (0.5, 0.5, 0.5),
) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    if (
        not text.strip()
        or not 0 <= opacity <= 1
        or font_size <= 0
        or any(channel < 0 or channel > 1 for channel in color)
    ):
        raise DocumentError(
            "Watermark text, opacity, or font size is invalid.",
            code="invalid_watermark",
        )
    with _open_pdf(source) as document:
        selected = (
            list(range(document.page_count))
            if pages is None
            else _page_indices(pages, document.page_count)
        )
        font_path = (
            Path(__file__).resolve().parents[1]
            / "assets"
            / "fonts"
            / "NotoSansBengali.ttf"
        )
        font = fitz.Font(fontfile=str(font_path))
        for index in selected:
            page = document[index]
            bounds = page.rect
            text_width = font.text_length(text, fontsize=font_size)
            page.insert_text(
                fitz.Point(max(0, (bounds.width - text_width) / 2), bounds.height / 2),
                text,
                fontsize=font_size,
                color=color,
                fill_opacity=opacity,
                fontname="NotoSansBengali",
                fontfile=str(font_path),
                overlay=True,
            )
        _save_document(document, destination, garbage=4, deflate=True)
    return destination


def fill_acroform(
    input_path: str | Path,
    output: str | Path,
    fields: dict[str, str],
    *,
    flatten: bool = False,
) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    reader = PdfReader(str(source), strict=False)
    writer = PdfWriter(clone_from=reader)
    known_fields = reader.get_fields() or {}
    unknown = set(fields) - set(known_fields)
    if unknown:
        writer.close()
        raise DocumentError(
            f"Unknown AcroForm field(s): {', '.join(sorted(unknown))}",
            code="unknown_form_field",
        )
    try:
        for page in writer.pages:
            writer.update_page_form_field_values(
                page,
                fields,
                auto_regenerate=False,
                flatten=flatten,
            )
        with destination.open("wb") as stream:
            writer.write(stream)
    except Exception as exc:
        destination.unlink(missing_ok=True)
        raise DocumentError(
            f"Unable to fill AcroForm: {exc}", code="pdf_processing_failed"
        ) from exc
    finally:
        writer.close()
    return destination


def redact_pdf(
    input_path: str | Path,
    output: str | Path,
    regions: Sequence[tuple[int, Rect | tuple[float, float, float, float]]],
) -> Path:
    source = _input(input_path)
    destination = _output(source, output)
    if not regions:
        raise DocumentError(
            "At least one redaction region is required.", code="invalid_redaction"
        )
    with _open_pdf(source) as document:
        for page_index, region in regions:
            if page_index < 0 or page_index >= document.page_count:
                raise DocumentError(
                    "Redaction page is outside the document.", code="invalid_pages"
                )
            coords = (
                (region.x0, region.y0, region.x1, region.y1)
                if isinstance(region, Rect)
                else region
            )
            rect = fitz.Rect(*coords)
            page = document[page_index]
            if rect.is_empty or not page.rect.contains(rect):
                raise DocumentError(
                    "Redaction rectangle must be inside its page.",
                    code="invalid_redaction",
                )
            page.add_redact_annot(rect, fill=(0, 0, 0), cross_out=False)
        for page_index in {page_index for page_index, _ in regions}:
            document[page_index].apply_redactions()
        _save_document(document, destination, garbage=4, deflate=True, clean=True)
    return destination


def extract_embedded_font(
    input_path: str | Path, page_index: int, font_name: str
) -> bytes | None:
    source = _input(input_path)

    def normalized(name: str) -> str:
        without_subset = re.sub(r"^[A-Z]{6}\+", "", name).casefold()
        return re.sub(r"[^a-z0-9]", "", without_subset)

    requested = normalized(font_name)
    with _open_pdf(source) as document:
        if page_index < 0 or page_index >= document.page_count:
            raise DocumentError(
                "Font page is outside the document.", code="invalid_pages"
            )
        page = document[page_index]
        for font in page.get_fonts(full=True):
            xref = int(font[0])
            names = (str(font[3]), str(font[4]))
            if not any(normalized(name) == requested for name in names):
                continue
            _, extension, _, content = document.extract_font(xref)
            if content and extension.lower() in {"ttf", "otf"}:
                return bytes(content)
    return None


def inspect_text_boxes(
    input_path: str | Path, pages: Iterable[int] | None = None
) -> list[dict[str, object]]:
    source = _input(input_path)
    results: list[dict[str, object]] = []
    with _open_pdf(source) as document:
        selected = (
            list(range(document.page_count))
            if pages is None
            else _page_indices(pages, document.page_count)
        )
        for page_index in selected:
            page = document[page_index]
            content = page.get_text("dict")
            words_by_line: dict[tuple[int, int], list[tuple[object, ...]]] = {}
            for word in page.get_text("words"):
                words_by_line.setdefault((int(word[5]), int(word[6])), []).append(word)
            for block_index, block in enumerate(content["blocks"]):
                if block.get("type") != 0:
                    continue
                for line_index, line in enumerate(block.get("lines", [])):
                    styled_spans = [
                        span
                        for span in line.get("spans", [])
                        if span.get("text", "").strip()
                    ]
                    if not styled_spans:
                        continue
                    line_words = words_by_line.get((block_index, line_index), [])
                    if not line_words:
                        line_words = [
                            (
                                *span["bbox"],
                                span["text"],
                                block_index,
                                line_index,
                                span_index,
                            )
                            for span_index, span in enumerate(styled_spans)
                        ]
                    for word in line_words:
                        text = str(word[4]).strip()
                        if not text:
                            continue
                        word_rect = tuple(float(value) for value in word[:4])

                        def overlap_area(
                            span: dict[str, object],
                            target_rect: tuple[float, float, float, float] = word_rect,
                        ) -> float:
                            rect = span["bbox"]
                            return max(
                                0.0,
                                min(target_rect[2], rect[2])
                                - max(target_rect[0], rect[0]),
                            ) * max(
                                0.0,
                                min(target_rect[3], rect[3])
                                - max(target_rect[1], rect[1]),
                            )

                        span = max(styled_spans, key=overlap_area)
                        flags = int(span.get("flags", 0))
                        name = str(span.get("font", ""))
                        lowered = name.lower()
                        family = (
                            "monospace"
                            if flags & 8 or "mono" in lowered or "courier" in lowered
                            else "serif"
                            if flags & 4 or "serif" in lowered or "times" in lowered
                            else "sans-serif"
                        )
                        packed_color = int(span.get("color", 0))
                        bbox = word_rect
                        origin = span.get("origin", (bbox[0], bbox[3]))
                        results.append(
                            {
                                "page": page_index,
                                "text": text,
                                "rect": bbox,
                                "font": name,
                                "font_size": float(span.get("size", 0)),
                                "font_family": family,
                                "font_weight": 700 if flags & 16 else 400,
                                "italic": bool(flags & 2),
                                "color": (
                                    (packed_color >> 16) & 255,
                                    (packed_color >> 8) & 255,
                                    packed_color & 255,
                                ),
                                "baseline": float(origin[1]),
                            }
                        )
    return results
