from __future__ import annotations

import math
import os
import re
import shutil
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache, partial
from io import BytesIO
from pathlib import Path

import cv2
import numpy as np
import pymupdf as fitz
import pytesseract
from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

from pdf_editor_backend.errors import DependencyUnavailable, DocumentError
from pdf_editor_backend.schemas import OCRSpan, Rect

DEFAULT_DPI = 300
MAX_RENDER_PIXELS = 15_000_000
MAX_SCAN_TOTAL_PIXELS = 200_000_000
DEFAULT_FONT_PATH = (
    Path(__file__).resolve().parents[1] / "assets" / "fonts" / "NotoSansBengali.ttf"
)


@dataclass(frozen=True)
class TextOverlay:
    text: str
    x: int
    y: int
    font_size: int = 24
    color: tuple[int, int, int] = (0, 0, 0)
    font_family: str = "match"
    font_name: str | None = None
    font_data: bytes | None = None
    font_weight: int = 400
    italic: bool = False
    rotation: float = 0
    baseline_offset: float = 0
    baseline_position: float | None = None
    max_width: int | None = None
    nudge_x: float = 0
    nudge_y: float = 0
    align: str = "left"
    line_height: float = 1.3


def _source(path: str | Path) -> Path:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise DocumentError(
            f"Input file does not exist: {resolved.name}", code="input_not_found"
        )
    with resolved.open("rb") as stream:
        if b"%PDF-" not in stream.read(1024):
            raise DocumentError("Input is not a valid PDF file.", code="invalid_pdf")
    with _open_pdf(resolved):
        pass
    return resolved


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


def page_count(pdf_path: str | Path) -> int:
    source = _source(pdf_path)
    with _open_pdf(source) as document:
        return document.page_count


def _destination(path: str | Path, source: Path | None = None) -> Path:
    resolved = Path(path).resolve()
    if source is not None and resolved == source:
        raise DocumentError(
            "Output must not overwrite the original file.", code="immutable_input"
        )
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def render_page(
    pdf_path: str | Path, page_index: int, dpi: int = DEFAULT_DPI
) -> Image.Image:
    source = _source(pdf_path)
    if dpi < 72 or dpi > 600:
        raise DocumentError("DPI must be between 72 and 600.", code="invalid_dpi")
    with _open_pdf(source) as document:
        if page_index < 0 or page_index >= document.page_count:
            raise DocumentError(
                "Page index is outside the document.", code="invalid_pages"
            )
        pixmap = document[page_index].get_pixmap(
            matrix=_render_matrix(
                document[page_index].rect.width, document[page_index].rect.height, dpi
            ),
            colorspace=fitz.csRGB,
            alpha=False,
        )
        return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def deskew_image(image: Image.Image | np.ndarray) -> Image.Image:
    rgb = _to_rgb_array(image)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    _, foreground = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    coordinates = cv2.findNonZero(foreground)
    if coordinates is None or len(coordinates) < 10:
        return Image.fromarray(rgb)
    angle = cv2.minAreaRect(coordinates)[-1]
    if angle < -45:
        angle = -(90 + angle)
    else:
        angle = -angle
    if abs(angle) < 0.1:
        return Image.fromarray(rgb)
    height, width = rgb.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
    corrected = cv2.warpAffine(
        rgb,
        matrix,
        (width, height),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return Image.fromarray(corrected)


def denoise_image(image: Image.Image | np.ndarray, strength: int = 10) -> Image.Image:
    if strength < 1 or strength > 30:
        raise DocumentError(
            "Denoise strength must be between 1 and 30.", code="invalid_denoise"
        )
    rgb = _to_rgb_array(image)
    denoised = cv2.fastNlMeansDenoisingColored(rgb, None, strength, strength, 7, 21)
    return Image.fromarray(denoised)


def _to_rgb_array(image: Image.Image | np.ndarray) -> np.ndarray:
    if isinstance(image, Image.Image):
        return np.asarray(image.convert("RGB"))
    array = np.asarray(image)
    if array.ndim == 2:
        return cv2.cvtColor(array, cv2.COLOR_GRAY2RGB)
    if array.ndim == 3 and array.shape[2] == 4:
        return cv2.cvtColor(array, cv2.COLOR_RGBA2RGB)
    if array.ndim == 3 and array.shape[2] == 3:
        return array.copy()
    raise DocumentError(
        "Image must have one, three, or four channels.", code="invalid_image"
    )


def _render_matrix(width_points: float, height_points: float, dpi: int) -> fitz.Matrix:
    width_pixels = width_points * dpi / 72
    height_pixels = height_points * dpi / 72
    if width_pixels * height_pixels > MAX_RENDER_PIXELS:
        raise DocumentError(
            f"Page render exceeds the {MAX_RENDER_PIXELS:,}-pixel safety limit; lower the DPI.",
            code="page_too_large",
        )
    return fitz.Matrix(dpi / 72, dpi / 72)


def validate_render_budget(pdf_path: str | Path, pages: Iterable[int], dpi: int) -> int:
    if dpi < 72 or dpi > 600:
        raise DocumentError("DPI must be between 72 and 600.", code="invalid_dpi")
    source = _source(pdf_path)
    selected = list(pages)
    if not selected:
        raise DocumentError("At least one page must be selected.", code="invalid_pages")
    total_pixels = 0
    with _open_pdf(source) as document:
        for page_index in selected:
            if page_index < 0 or page_index >= document.page_count:
                raise DocumentError(
                    "Page index is outside the document.", code="invalid_pages"
                )
            bounds = document[page_index].rect
            width = int(np.ceil(bounds.width * dpi / 72))
            height = int(np.ceil(bounds.height * dpi / 72))
            _render_matrix(bounds.width, bounds.height, dpi)
            total_pixels += width * height
            if total_pixels > MAX_SCAN_TOTAL_PIXELS:
                raise DocumentError(
                    "Selected scan pages exceed the 200-million-pixel processing limit.",
                    code="scan_pixel_budget_exceeded",
                )
    return total_pixels


def preprocess_image(
    image: Image.Image | np.ndarray, *, deskew: bool = True, denoise: bool = True
) -> Image.Image:
    result = Image.fromarray(_to_rgb_array(image))
    if deskew:
        result = deskew_image(result)
    if denoise:
        result = denoise_image(result)
    return result


def _tesseract_ocr(image: Image.Image, languages: str) -> list[OCRSpan]:
    if languages not in {"ben+eng", "eng+ben", "ben", "eng"}:
        raise DocumentError(
            "OCR languages must be ben, eng, or ben+eng.",
            code="invalid_ocr_languages",
        )
    executable = _find_tesseract_executable()
    if executable is None:
        raise DependencyUnavailable(
            "Tesseract executable",
            "Install Tesseract OCR or set PDF_EDITOR_TESSERACT_CMD to its executable path.",
        )
    pytesseract.pytesseract.tesseract_cmd = str(executable)
    config = _tesseract_config(executable, languages)
    try:
        data = pytesseract.image_to_data(
            image,
            lang=languages,
            output_type=pytesseract.Output.DICT,
            timeout=120,
            config=config,
        )
    except pytesseract.TesseractNotFoundError as exc:
        raise DependencyUnavailable(
            "Tesseract executable",
            "Install Tesseract OCR or set PDF_EDITOR_TESSERACT_CMD to its executable path.",
        ) from exc
    except pytesseract.TesseractError as exc:
        raise DocumentError(f"Tesseract OCR failed: {exc}", code="ocr_failed") from exc
    except RuntimeError as exc:
        raise DocumentError(
            "Tesseract OCR exceeded the 120-second per-page limit.",
            code="ocr_timeout",
        ) from exc
    spans: list[OCRSpan] = []
    for index, value in enumerate(data.get("text", [])):
        text = str(value).strip()
        if not text:
            continue
        try:
            confidence = float(data["conf"][index])
        except (ValueError, TypeError, KeyError):
            confidence = -1
        if confidence < 0:
            continue
        left = int(data["left"][index])
        top = int(data["top"][index])
        width = int(data["width"][index])
        height = int(data["height"][index])
        if width <= 0 or height <= 0:
            continue
        spans.append(
            _span_with_style(
                image,
                text,
                Rect(x0=left, y0=top, x1=left + width, y1=top + height),
                confidence / 100,
            )
        )
    return spans


def _span_with_style(
    image: Image.Image,
    text: str,
    rect: Rect,
    confidence: float | None,
) -> OCRSpan:
    rgb = np.asarray(image.convert("RGB"))
    height, width = rgb.shape[:2]
    left = max(0, int(rect.x0))
    top = max(0, int(rect.y0))
    right = min(width, int(np.ceil(rect.x1)))
    bottom = min(height, int(np.ceil(rect.y1)))
    crop = rgb[top:bottom, left:right]
    if crop.size == 0:
        return OCRSpan(text=text, rect=rect, confidence=confidence)
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    ink_mask = ink > 0
    ink_pixels = crop[ink_mask]
    if len(ink_pixels) == 0:
        return OCRSpan(text=text, rect=rect, confidence=confidence)
    darkest_threshold = float(np.percentile(gray[ink_mask], 5))
    solid_ink = crop[ink_mask & (gray <= darkest_threshold)]
    color = tuple(int(value) for value in np.median(solid_ink, axis=0))
    density = float(np.count_nonzero(ink)) / ink.size
    kernel_width = max(2, min(crop.shape[1], crop.shape[0] // 4))
    horizontal = cv2.morphologyEx(
        ink,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_width, 1)),
    )
    serif_ratio = float(np.count_nonzero(horizontal)) / max(
        1, int(np.count_nonzero(ink))
    )
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    component_widths = [
        int(row[cv2.CC_STAT_WIDTH])
        for row in stats[1:]
        if row[cv2.CC_STAT_HEIGHT] >= max(2, crop.shape[0] * 0.25)
    ]
    width_variation = (
        float(np.std(component_widths)) / max(1, float(np.mean(component_widths)))
        if len(component_widths) >= 3
        else 1.0
    )
    family = (
        "monospace"
        if len(component_widths) >= 3 and width_variation < 0.22
        else "serif"
        if serif_ratio >= 0.08
        else "sans-serif"
    )
    return OCRSpan(
        text=text,
        rect=rect,
        confidence=confidence,
        font_family=family,
        font_weight=700 if density >= 0.18 else 400,
        italic=False,
        color=color,
        baseline=rect.y1,
    )


@lru_cache(maxsize=1)
def _find_tesseract_executable() -> Path | None:
    configured = os.environ.get("PDF_EDITOR_TESSERACT_CMD")
    if configured:
        candidate = Path(configured).expanduser()
        resolved = shutil.which(configured) if not candidate.is_file() else str(candidate)
        if resolved:
            return Path(resolved)
        raise DependencyUnavailable(
            "Tesseract executable",
            f"PDF_EDITOR_TESSERACT_CMD does not point to an executable: {configured}",
        )

    command = shutil.which(pytesseract.pytesseract.tesseract_cmd)
    if command:
        return Path(command)

    if os.name == "nt":
        roots = {
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramFiles(x86)"),
            str(Path(os.environ["LOCALAPPDATA"]) / "Programs")
            if os.environ.get("LOCALAPPDATA")
            else None,
        }
        for root in filter(None, roots):
            candidate = Path(root) / "Tesseract-OCR" / "tesseract.exe"
            if candidate.is_file():
                return candidate
    return None


def _tesseract_config(executable: Path, languages: str) -> str:
    required = languages.split("+")
    default_data_dir = executable.parent / "tessdata"
    configured = os.environ.get("PDF_EDITOR_TESSDATA_DIR")
    if configured:
        candidates = [Path(configured).expanduser()]
    else:
        candidates = [default_data_dir]
        if os.environ.get("LOCALAPPDATA"):
            candidates.append(Path(os.environ["LOCALAPPDATA"]) / "PDFEditor" / "tessdata")
    for data_dir in candidates:
        if all((data_dir / f"{language}.traineddata").is_file() for language in required):
            if data_dir.resolve() == default_data_dir.resolve():
                return ""
            return f"--tessdata-dir {data_dir.resolve()}"

    missing = ", ".join(
        f"{language}.traineddata"
        for language in required
        if not any((data_dir / f"{language}.traineddata").is_file() for data_dir in candidates)
    )
    if not missing:
        missing = f"one folder containing {', '.join(required)}.traineddata"
    raise DependencyUnavailable(
        "Tesseract language data",
        f"Missing {missing}. Set PDF_EDITOR_TESSDATA_DIR to a folder containing the required .traineddata files.",
    )


def _paddle_engine():
    try:
        from paddleocr import PaddleOCR
    except ImportError as exc:
        raise DependencyUnavailable("optional PaddleOCR package") from exc
    try:
        return PaddleOCR(use_angle_cls=True, lang="en", show_log=False)
    except Exception as exc:
        raise DocumentError(
            f"PaddleOCR initialization failed: {exc}", code="ocr_failed"
        ) from exc


def _paddle_ocr(image: Image.Image, languages: str) -> list[OCRSpan]:
    if languages not in {"en", "eng"}:
        raise DocumentError(
            "PaddleOCR mode is configured for English only; use Tesseract for Bengali OCR.",
            code="unsupported_ocr_languages",
        )
    try:
        detected = _paddle_engine().ocr(np.asarray(image.convert("RGB")), cls=True)
    except Exception as exc:
        raise DocumentError(f"PaddleOCR failed: {exc}", code="ocr_failed") from exc
    spans: list[OCRSpan] = []
    for group in detected or []:
        for item in group or []:
            try:
                corners, result = item
                text, confidence = result
                xs = [float(point[0]) for point in corners]
                ys = [float(point[1]) for point in corners]
                if text.strip() and min(xs) < max(xs) and min(ys) < max(ys):
                    spans.append(
                        _span_with_style(
                            Image.fromarray(_to_rgb_array(image)),
                            text.strip(),
                            Rect(x0=min(xs), y0=min(ys), x1=max(xs), y1=max(ys)),
                            float(confidence),
                        )
                    )
            except (TypeError, ValueError, IndexError):
                continue
    return spans


def run_ocr(
    image: Image.Image | np.ndarray,
    *,
    engine: str = "tesseract",
    languages: str = "ben+eng",
) -> list[OCRSpan]:
    normalized = Image.fromarray(_to_rgb_array(image))
    if engine == "tesseract":
        return _tesseract_ocr(normalized, languages)
    if engine == "paddle":
        return _paddle_ocr(normalized, languages)
    raise DocumentError(
        "OCR engine must be 'tesseract' or 'paddle'.", code="invalid_ocr_engine"
    )


def inpaint_regions(
    image: Image.Image | np.ndarray,
    regions: Iterable[Rect | tuple[float, float, float, float]],
    *,
    radius: float = 3,
) -> Image.Image:
    if radius <= 0 or radius > 50:
        raise DocumentError(
            "Inpaint radius must be greater than 0 and at most 50.",
            code="invalid_radius",
        )
    rgb = _to_rgb_array(image)
    height, width = rgb.shape[:2]
    mask = np.zeros((height, width), dtype=np.uint8)
    found = False
    for region in regions:
        x0, y0, x1, y1 = (
            (region.x0, region.y0, region.x1, region.y1)
            if isinstance(region, Rect)
            else region
        )
        left, top = max(0, int(x0)), max(0, int(y0))
        right, bottom = min(width, int(np.ceil(x1))), min(height, int(np.ceil(y1)))
        if right <= left or bottom <= top:
            raise DocumentError(
                "Patch region does not intersect the image.", code="invalid_patch"
            )
        mask[top:bottom, left:right] = 255
        found = True
    if not found:
        raise DocumentError(
            "At least one patch region is required.", code="invalid_patch"
        )
    patched = cv2.inpaint(rgb, mask, radius, cv2.INPAINT_TELEA)
    return Image.fromarray(patched)


def _font(
    font_path: str | Path | None, size: int, overlay: TextOverlay
) -> ImageFont.FreeTypeFont:
    if overlay.font_data:
        try:
            return ImageFont.truetype(BytesIO(overlay.font_data), size=size)
        except OSError as exc:
            raise DocumentError(
                f"Unable to load embedded PDF font {overlay.font_name or ''}: {exc}",
                code="invalid_font",
            ) from exc
    family = _overlay_font_family(overlay)
    path = _font_path(
        font_path, family, overlay.font_weight, overlay.italic, overlay.font_name
    )
    try:
        return ImageFont.truetype(str(path), size=size)
    except OSError as exc:
        raise DocumentError(
            f"Unable to load font {path.name}: {exc}", code="invalid_font"
        ) from exc


def _overlay_font_family(overlay: TextOverlay) -> str:
    if re.search(r"[\u0980-\u09ff]", overlay.text):
        return (
            "noto-serif-bengali"
            if overlay.font_family in {"serif", "noto-serif-bengali"}
            else "noto-sans-bengali"
        )
    return overlay.font_family


def render_text_overlays(
    image: Image.Image | np.ndarray,
    overlays: Sequence[TextOverlay],
    *,
    font_path: str | Path | None = None,
) -> Image.Image:
    result = Image.fromarray(_to_rgb_array(image))
    validated = _validated_overlays(result, overlays)
    if not features.check_feature("raqm"):
        return _render_overlays_with_pdf_font(result, validated, font_path)
    output = result.convert("RGBA")
    for overlay, lines in validated:
        font = _font(font_path, overlay.font_size, overlay)
        measure = ImageDraw.Draw(output)
        stroke_width = (
            max(0, round(overlay.font_size / 36))
            if overlay.font_weight == 700
            else 0
        )
        if overlay.baseline_position is None:
            text = "\n".join(lines)
            spacing = max(0, round(overlay.font_size * (overlay.line_height - 1)))
            bounds = measure.multiline_textbbox(
                (0, 0),
                text,
                font=font,
                spacing=spacing,
                align=overlay.align,
                language="bn",
            )
            patch = Image.new(
                "RGBA",
                (max(1, bounds[2] - bounds[0]), max(1, bounds[3] - bounds[1])),
            )
            ImageDraw.Draw(patch).multiline_text(
                (-bounds[0], -bounds[1]),
                text,
                font=font,
                fill=overlay.color,
                language="bn",
                spacing=spacing,
                align=overlay.align,
                stroke_width=stroke_width,
                stroke_fill=overlay.color,
            )
            anchor_x = overlay.x + overlay.nudge_x
            anchor_y = overlay.y + overlay.baseline_offset + overlay.nudge_y
            left, top = bounds[:2]
        else:
            line_height = overlay.font_size * overlay.line_height
            line_widths = [
                measure.textlength(line, font=font, language="bn") for line in lines
            ]
            block_width = max(line_widths, default=0)
            line_offsets = [
                0
                if overlay.align == "left"
                else (block_width - line_width)
                * (0.5 if overlay.align == "center" else 1)
                for line_width in line_widths
            ]
            line_bounds = [
                measure.textbbox(
                    (line_offsets[index], index * line_height),
                    line,
                    font=font,
                    anchor="ls",
                    stroke_width=stroke_width,
                    language="bn",
                )
                for index, line in enumerate(lines)
            ]
            left = math.floor(min(bounds[0] for bounds in line_bounds))
            top = math.floor(min(bounds[1] for bounds in line_bounds))
            right = math.ceil(max(bounds[2] for bounds in line_bounds))
            bottom = math.ceil(max(bounds[3] for bounds in line_bounds))
            patch = Image.new(
                "RGBA", (max(1, right - left), max(1, bottom - top))
            )
            patch_draw = ImageDraw.Draw(patch)
            for index, line in enumerate(lines):
                patch_draw.text(
                    (
                        line_offsets[index] - left,
                        index * line_height - top,
                    ),
                    line,
                    font=font,
                    fill=overlay.color,
                    anchor="ls",
                    stroke_width=stroke_width,
                    stroke_fill=overlay.color,
                    language="bn",
                )
            anchor_x = overlay.x + overlay.nudge_x
            anchor_y = (
                overlay.baseline_position
                + overlay.baseline_offset
                + overlay.nudge_y
            )
        if overlay.italic:
            shear = math.tan(math.radians(12))
            slant_width = max(1, patch.width + math.ceil(patch.height * shear))
            patch = patch.transform(
                (slant_width, patch.height),
                Image.Transform.AFFINE,
                (1, shear, -patch.height * shear, 0, 1, 0),
                resample=Image.Resampling.BICUBIC,
            )
        if overlay.rotation:
            patch = patch.rotate(
                -overlay.rotation, resample=Image.Resampling.BICUBIC, expand=True
            )
        angle = math.radians(overlay.rotation)
        corners = [
            (left, top),
            (left + patch.width, top),
            (left, top + patch.height),
            (left + patch.width, top + patch.height),
        ]
        min_x = min(x * math.cos(angle) - y * math.sin(angle) for x, y in corners)
        min_y = min(x * math.sin(angle) + y * math.cos(angle) for x, y in corners)
        output.alpha_composite(
            patch,
            dest=(
                round(anchor_x + min_x),
                round(anchor_y + min_y),
            ),
        )
    return output.convert("RGB")


def _wrap_lines(
    text: str, max_width: float, measure: Callable[[str], float]
) -> list[str]:
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        words = paragraph.split()
        line = ""
        for word in words:
            candidate = f"{line} {word}".strip()
            if measure(candidate) <= max_width:
                line = candidate
            elif line:
                lines.append(line)
                if measure(word) > max_width:
                    raise DocumentError(
                        "A word in the text overlay is wider than the remaining page width.",
                        code="overlay_word_too_wide",
                    )
                line = word
            else:
                raise DocumentError(
                    "A word in the text overlay is wider than the page width.",
                    code="overlay_word_too_wide",
                )
        lines.append(line)
    return lines


def _validated_overlays(
    image: Image.Image, overlays: Sequence[TextOverlay]
) -> list[tuple[TextOverlay, list[str]]]:
    validated: list[tuple[TextOverlay, list[str]]] = []
    width, height = image.size
    draw = ImageDraw.Draw(image)
    for overlay in overlays:
        if not overlay.text or overlay.font_size < 1:
            raise DocumentError(
                "Overlay text and font size must be valid.", code="invalid_overlay"
            )
        x = overlay.x + overlay.nudge_x
        y = overlay.y + overlay.baseline_offset + overlay.nudge_y
        if x < 0 or y < 0 or x >= width or y >= height:
            raise DocumentError(
                "Overlay position must be within the image.", code="invalid_overlay"
            )
        if any(channel < 0 or channel > 255 for channel in overlay.color):
            raise DocumentError(
                "Overlay color channels must be between 0 and 255.",
                code="invalid_overlay",
            )
        if overlay.max_width is not None and (
            not math.isfinite(overlay.max_width) or overlay.max_width < 1
        ):
            raise DocumentError(
                "Replacement text width must be positive.", code="invalid_overlay"
            )

        def measure_for(current: TextOverlay) -> Callable[[str], float]:
            if features.check_feature("raqm"):
                font = _font(None, current.font_size, current)
                return partial(draw.textlength, font=font, language="bn")
            font = (
                fitz.Font(fontbuffer=current.font_data)
                if current.font_data
                else fitz.Font(
                    fontfile=str(
                        _font_path(
                            None,
                            _overlay_font_family(current),
                            current.font_weight,
                            current.italic,
                            current.font_name,
                        )
                    )
                )
            )
            return partial(font.text_length, fontsize=current.font_size)

        available_width = width - max(0, round(x))
        if overlay.max_width is not None:
            available_width = min(available_width, overlay.max_width)
            safe_width = available_width * 0.96
            text_lines = overlay.text.splitlines() or [overlay.text]
            while True:
                measure = measure_for(overlay)
                measured_width = max(measure(line) for line in text_lines)
                if measured_width <= safe_width:
                    break
                if overlay.font_size <= 1:
                    raise DocumentError(
                        "Replacement text cannot fit before the following text.",
                        code="overlay_text_too_wide",
                    )
                fitted_size = max(
                    1,
                    math.floor(overlay.font_size * safe_width / measured_width),
                )
                if fitted_size >= overlay.font_size:
                    fitted_size = overlay.font_size - 1
                overlay = replace(overlay, font_size=fitted_size)

        measure = measure_for(overlay)
        max_width = available_width
        lines = _wrap_lines(overlay.text, max_width, measure)
        line_height = overlay.font_size * overlay.line_height
        if y + len(lines) * line_height > height:
            raise DocumentError(
                "Text overlay exceeds the remaining page height.",
                code="overlay_too_tall",
            )
        validated.append((overlay, lines))
    return validated


def _render_overlays_with_pdf_font(
    image: Image.Image,
    overlays: Sequence[tuple[TextOverlay, list[str]]],
    font_path: str | Path | None,
) -> Image.Image:
    composite = image.convert("RGBA")
    for overlay, lines in overlays:
        x = overlay.x + overlay.nudge_x
        y = overlay.y + overlay.baseline_offset + overlay.nudge_y
        baseline_y = (
            overlay.baseline_position + overlay.baseline_offset + overlay.nudge_y
            if overlay.baseline_position is not None
            else y + overlay.font_size
        )
        path = (
            None
            if overlay.font_data
            else _font_path(
                font_path,
                _overlay_font_family(overlay),
                overlay.font_weight,
                overlay.italic,
                overlay.font_name,
            )
        )
        font = (
            fitz.Font(fontbuffer=overlay.font_data)
            if overlay.font_data
            else fitz.Font(fontfile=str(path))
        )
        widths = [font.text_length(line, fontsize=overlay.font_size) for line in lines]
        block_width = max(widths, default=1)
        line_height = overlay.font_size * overlay.line_height
        block_height = overlay.font_size + max(0, len(lines) - 1) * line_height
        document = fitz.open()
        try:
            page = document.new_page(width=image.width, height=image.height)
            if overlay.font_data:
                page.insert_font(fontname="OverlayFont", fontbuffer=overlay.font_data)
            else:
                page.insert_font(fontname="OverlayFont", fontfile=str(path))
            for index, line in enumerate(lines):
                line_width = widths[index]
                offset = (
                    0
                    if overlay.align == "left"
                    else (block_width - line_width)
                    * (0.5 if overlay.align == "center" else 1)
                )
                page.insert_text(
                    fitz.Point(x + offset, baseline_y + index * line_height),
                    line,
                    fontname="OverlayFont",
                    fontsize=overlay.font_size,
                    color=tuple(channel / 255 for channel in overlay.color),
                )
            pixmap = page.get_pixmap(alpha=True)
            text_layer = Image.frombytes(
                "RGBA", (pixmap.width, pixmap.height), pixmap.samples
            )
        finally:
            document.close()
        frame_left = max(0, math.floor(x))
        frame_top = max(
            0,
            math.floor(
                min(
                    y,
                    baseline_y - overlay.font_size * max(font.ascender, 0) - 3,
                )
            ),
        )
        frame_right = min(image.width, math.ceil(x + block_width + 3))
        last_baseline = baseline_y + max(0, len(lines) - 1) * line_height
        frame_bottom = min(
            image.height,
            math.ceil(
                max(
                    y + block_height + overlay.font_size * 0.3,
                    last_baseline + overlay.font_size * max(-font.descender, 0) + 3,
                )
            ),
        )
        patch = text_layer.crop((frame_left, frame_top, frame_right, frame_bottom))
        if overlay.font_weight == 700:
            patch.putalpha(patch.getchannel("A").filter(ImageFilter.MaxFilter(3)))
        if overlay.italic:
            shear = math.tan(math.radians(12))
            slant_width = max(1, patch.width + math.ceil(patch.height * shear))
            patch = patch.transform(
                (slant_width, patch.height),
                Image.Transform.AFFINE,
                (1, shear, -patch.height * shear, 0, 1, 0),
                resample=Image.Resampling.BICUBIC,
            )
        anchor_offset_x = x - frame_left
        anchor_offset_y = y - frame_top
        angle = math.radians(overlay.rotation)
        corners = [
            (-anchor_offset_x, -anchor_offset_y),
            (patch.width - anchor_offset_x, -anchor_offset_y),
            (-anchor_offset_x, patch.height - anchor_offset_y),
            (patch.width - anchor_offset_x, patch.height - anchor_offset_y),
        ]
        min_x = min(px * math.cos(angle) - py * math.sin(angle) for px, py in corners)
        min_y = min(px * math.sin(angle) + py * math.cos(angle) for px, py in corners)
        if overlay.rotation:
            patch = patch.rotate(
                -overlay.rotation, resample=Image.Resampling.BICUBIC, expand=True
            )
        composite.alpha_composite(patch, dest=(round(x + min_x), round(y + min_y)))
    return composite.convert("RGB")


def export_scan_pdf(
    images: Sequence[Image.Image | np.ndarray],
    output: str | Path,
    *,
    dpi: int = DEFAULT_DPI,
    searchable_spans: Sequence[Sequence[OCRSpan]] | None = None,
    font_path: str | Path | None = None,
) -> Path:
    if not images:
        raise DocumentError(
            "At least one scanned page is required.", code="invalid_input"
        )
    if dpi < 72 or dpi > 600:
        raise DocumentError("DPI must be between 72 and 600.", code="invalid_dpi")
    if searchable_spans is not None and len(searchable_spans) != len(images):
        raise DocumentError(
            "OCR results must match the number of pages.", code="invalid_ocr_data"
        )
    span_pages = iter(searchable_spans) if searchable_spans is not None else None
    page_data = (
        (image, next(span_pages) if span_pages is not None else None)
        for image in images
    )
    return export_scan_pdf_pages(
        page_data,
        output,
        dpi=dpi,
        font_path=font_path,
    )


def export_scan_pdf_pages(
    pages: Iterable[tuple[Image.Image | np.ndarray, Sequence[OCRSpan] | None]],
    output: str | Path,
    *,
    dpi: int = DEFAULT_DPI,
    font_path: str | Path | None = None,
) -> Path:
    if dpi < 72 or dpi > 600:
        raise DocumentError("DPI must be between 72 and 600.", code="invalid_dpi")
    destination = _destination(output)
    document = fitz.open()
    page_count = 0
    total_pixels = 0
    try:
        for image, spans in pages:
            rgb_image = Image.fromarray(_to_rgb_array(image))
            width_px, height_px = rgb_image.size
            _render_matrix(width_px * 72 / dpi, height_px * 72 / dpi, dpi)
            total_pixels += width_px * height_px
            if total_pixels > MAX_SCAN_TOTAL_PIXELS:
                raise DocumentError(
                    "Scan export exceeds the 200-million-pixel processing limit.",
                    code="scan_pixel_budget_exceeded",
                )
            width_pt, height_pt = width_px * 72 / dpi, height_px * 72 / dpi
            page = document.new_page(width=width_pt, height=height_pt)
            image_bytes = _pil_png_bytes(rgb_image)
            page.insert_image(page.rect, stream=image_bytes)
            if spans is not None:
                font_file = _font_path(font_path)
                font = fitz.Font(fontfile=str(font_file))
                for span in spans:
                    rect = span.rect
                    x0 = rect.x0 * 72 / dpi
                    y0 = rect.y0 * 72 / dpi
                    x1 = rect.x1 * 72 / dpi
                    y1 = rect.y1 * 72 / dpi
                    box = fitz.Rect(x0, y0, x1, y1) & page.rect
                    if box.is_empty or not span.text.strip():
                        continue
                    max_size = min(box.height * 0.85, 36)
                    measured_width = font.text_length(span.text, fontsize=max_size)
                    fitted_size = (
                        max_size
                        if measured_width <= box.width
                        else max(1.0, max_size * box.width / measured_width)
                    )
                    page.insert_text(
                        fitz.Point(box.x0, box.y1),
                        span.text,
                        fontname="NotoSansBengali",
                        fontfile=str(font_file),
                        fontsize=fitted_size,
                        render_mode=3,
                        overlay=True,
                    )
            page_count += 1
        if page_count == 0:
            raise DocumentError(
                "At least one scanned page is required.", code="invalid_input"
            )
        document.save(destination, garbage=4, deflate=True)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        document.close()
    return destination


def _font_path(
    font_path: str | Path | None,
    family: str = "noto-sans-bengali",
    weight: int = 400,
    italic: bool = False,
    font_name: str | None = None,
) -> Path:
    if font_path:
        path = Path(font_path)
        if path.is_file():
            return path
    family_key = family.lower().replace("_", "-")
    configured = os.environ.get("PDF_EDITOR_BENGALI_FONT")
    if configured and family_key in {
        "match",
        "noto-sans-bengali",
        "noto-serif-bengali",
        "hind-siliguri",
    }:
        path = Path(configured)
        if path.is_file():
            return path
    bundled = DEFAULT_FONT_PATH
    if family_key in {"match", "noto-sans-bengali"} and bundled.is_file():
        return bundled
    windows_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    normalized_name = (
        re.sub(r"^[A-Z]{6}\+", "", font_name or "").casefold()
        .replace(" ", "")
        .replace("-", "")
        .replace("_", "")
    )
    named_candidates = {
        "timesroman": "times",
        "timesnewroman": "times",
        "timesnewromanpsmt": "times",
        "timesnewromanps": "times",
        "arial": "arial",
        "arialmt": "arial",
        "helvetica": "arial",
        "helveticabold": "arial",
        "courier": "cour",
        "couriernew": "cour",
        "couriernewpsmt": "cour",
        "couriernewps": "cour",
        "georgia": "georgia",
        "calibri": "calibri",
        "cambria": "cambria",
        "segoeui": "segoeui",
    }
    named_base = named_candidates.get(normalized_name)
    if named_base:
        suffixes = {
            "times": {
                (400, False): "",
                (700, False): "bd",
                (400, True): "i",
                (700, True): "bi",
            },
            "arial": {
                (400, False): "",
                (700, False): "bd",
                (400, True): "i",
                (700, True): "bi",
            },
            "cour": {
                (400, False): "",
                (700, False): "bd",
                (400, True): "i",
                (700, True): "bi",
            },
            "georgia": {
                (400, False): "",
                (700, False): "b",
                (400, True): "i",
                (700, True): "z",
            },
            "calibri": {
                (400, False): "",
                (700, False): "b",
                (400, True): "i",
                (700, True): "z",
            },
            "cambria": {
                (400, False): "",
                (700, False): "b",
                (400, True): "i",
                (700, True): "z",
            },
            "segoeui": {
                (400, False): "",
                (700, False): "b",
                (400, True): "i",
                (700, True): "z",
            },
        }
        name = f"{named_base}{suffixes[named_base][(weight, italic)]}.ttf"
        named_path = windows_fonts / name
        if named_path.is_file():
            return named_path
    unicode_candidates = {
        "noto-sans-bengali": (
            "NotoSansBengali-Regular.ttf",
            "NotoSansBengali.ttf",
        ),
        "noto-serif-bengali": (
            "NotoSerifBengali-Regular.ttf",
            "NotoSerifBengali.ttf",
        ),
        "hind-siliguri": (
            "HindSiliguri-Regular.ttf",
            "HindSiliguri.ttf",
        ),
    }
    for name in unicode_candidates.get(family_key, ()):
        for root in (
            windows_fonts,
            Path("/usr/share/fonts/truetype/noto"),
            Path("/usr/share/fonts/truetype"),
        ):
            path = root / name
            if path.is_file():
                return path
    base_names = {
        "serif": "georgia",
        "georgia": "georgia",
        "noto-serif": "georgia",
        "sans-serif": "arial",
        "arial": "arial",
        "segoe-ui": "segoeui",
        "monospace": "consola",
        "consolas": "consola",
    }
    base = base_names.get(family_key)
    if base:
        suffix = (
            ("z" if weight == 700 else "i")
            if italic
            else ("b" if weight == 700 else "")
        )
        candidates = [windows_fonts / f"{base}{suffix}.ttf"]
        if family_key in {"sans-serif", "arial"} and suffix == "z":
            candidates.append(windows_fonts / "arialbi.ttf")
        for path in candidates:
            if path.is_file():
                return path
    unix_candidates = {
        "serif": "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "sans-serif": "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "monospace": "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    }
    path = Path(unix_candidates.get(family_key, str(bundled)))
    if path.is_file():
        return path
    if bundled.is_file():
        return bundled
    raise DependencyUnavailable("Noto Sans Bengali", str(bundled))


def font_data_for_overlay(
    font_name: str | None,
    family: str,
    weight: int,
    italic: bool,
) -> bytes:
    return _font_path(None, family, weight, italic, font_name).read_bytes()


def font_options() -> list[dict[str, object]]:
    windows_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    roots = (
        windows_fonts,
        Path("/usr/share/fonts/truetype"),
        Path("/usr/share/fonts/truetype/dejavu"),
        Path("/usr/share/fonts/truetype/noto"),
    )
    families = [
        ("match", "Match surrounding", "serif", ()),
        ("serif", "Serif", "serif", ("georgia.ttf", "DejaVuSerif.ttf")),
        ("sans-serif", "Sans serif", "sans-serif", ("arial.ttf", "DejaVuSans.ttf")),
        ("monospace", "Monospace", "monospace", ("consola.ttf", "DejaVuSansMono.ttf")),
        (
            "noto-sans-bengali",
            "Noto Sans Bengali",
            "sans-serif",
            ("NotoSansBengali-Regular.ttf",),
        ),
        (
            "noto-serif-bengali",
            "Noto Serif Bengali",
            "serif",
            ("NotoSerifBengali-Regular.ttf", "NotoSerifBengali.ttf"),
        ),
        (
            "hind-siliguri",
            "Hind Siliguri",
            "sans-serif",
            ("HindSiliguri-Regular.ttf", "HindSiliguri.ttf"),
        ),
    ]
    return [
        {
            "id": family,
            "label": label,
            "family": css_family,
            "available": family == "match"
            or (family == "noto-sans-bengali" and DEFAULT_FONT_PATH.is_file())
            or any(
                (root / filename).is_file() for root in roots for filename in filenames
            ),
        }
        for family, label, css_family, filenames in families
    ]


def _pil_png_bytes(image: Image.Image) -> bytes:
    from io import BytesIO

    stream = BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()
