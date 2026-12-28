import os
from pathlib import Path

import pymupdf as fitz
import pytest
from PIL import Image, ImageChops, ImageDraw

from pdf_editor_backend.errors import DependencyUnavailable, DocumentError
from pdf_editor_backend.schemas import Rect
from pdf_editor_backend.schemas import TextOverlay as OverlaySchema
from pdf_editor_backend.services import scan_editor


def test_render_and_preprocess_scan_page(tmp_path):
    source = tmp_path / "scan.pdf"
    document = fitz.open()
    page = document.new_page(width=144, height=72)
    page.insert_text((20, 35), "Scan", fontsize=15)
    document.save(source)
    document.close()

    rendered = scan_editor.render_page(source, 0, 300)
    assert rendered.size == (600, 300)
    processed = scan_editor.preprocess_image(rendered, deskew=True, denoise=True)
    assert processed.size == rendered.size
    assert processed.mode == "RGB"


def test_inpaint_selected_region_and_validate_bounds():
    image = Image.new("RGB", (40, 30), "white")
    patched = scan_editor.inpaint_regions(image, [Rect(x0=8, y0=6, x1=20, y1=18)])
    assert patched.size == image.size
    with pytest.raises(DocumentError, match="does not intersect"):
        scan_editor.inpaint_regions(image, [(50, 50, 60, 60)])


def test_bengali_overlay_renders_with_bundled_font():
    image = Image.new("RGB", (240, 90), "white")
    rendered = scan_editor.render_text_overlays(
        image,
        [scan_editor.TextOverlay(text="বাংলা", x=8, y=8, font_size=36)],
    )
    assert ImageChops.difference(image, rendered).getbbox() is not None


def test_overlay_uses_embedded_source_font_data():
    image = Image.new("RGB", (240, 90), "white")
    font_data = scan_editor.DEFAULT_FONT_PATH.read_bytes()
    rendered = scan_editor.render_text_overlays(
        image,
        [
            scan_editor.TextOverlay(
                text="font match",
                x=8,
                y=8,
                font_size=24,
                font_name="SourceFont",
                font_data=font_data,
            )
        ],
    )
    assert ImageChops.difference(image, rendered).getbbox() is not None


def test_replacement_overlay_fits_export_font_and_preserves_baseline():
    image = Image.new("RGB", (240, 100), "white")
    font_data = scan_editor.DEFAULT_FONT_PATH.read_bytes()
    overlay = scan_editor.TextOverlay(
        text="recommended",
        x=12,
        y=10,
        font_size=48,
        font_family="noto-sans-bengali",
        font_data=font_data,
        baseline_position=50,
        max_width=100,
    )

    fitted, _ = scan_editor._validated_overlays(image, [overlay])[0]
    rendered = scan_editor.render_text_overlays(image, [overlay])
    rendered_bounds = ImageChops.difference(rendered, image).getbbox()

    assert fitted.font_size < overlay.font_size
    assert rendered_bounds is not None
    assert rendered_bounds[2] <= overlay.x + overlay.max_width
    if scan_editor.features.check_feature("raqm"):
        expected = Image.new("RGB", image.size, "white")
        font = scan_editor._font(None, fitted.font_size, fitted)
        ImageDraw.Draw(expected).text(
            (overlay.x, overlay.baseline_position),
            overlay.text,
            font=font,
            fill=overlay.color,
            anchor="ls",
            language="bn",
        )
        assert ImageChops.difference(rendered, expected).getbbox() is None
    else:
        assert rendered_bounds[3] <= overlay.baseline_position + fitted.font_size * 0.25


def test_raqm_replacement_renderer_handles_fractional_font_bounds(monkeypatch):
    for method_name in ("text", "textbbox", "textlength"):
        original_method = getattr(ImageDraw.ImageDraw, method_name)

        def without_language(self, *args, _method=original_method, **kwargs):
            kwargs.pop("language", None)
            return _method(self, *args, **kwargs)

        monkeypatch.setattr(ImageDraw.ImageDraw, method_name, without_language)
    monkeypatch.setattr(
        scan_editor.features,
        "check_feature",
        lambda feature: feature == "raqm",
    )
    image = Image.new("RGB", (240, 100), "white")
    overlay = scan_editor.TextOverlay(
        text="recommended",
        x=12,
        y=10,
        font_size=48,
        font_family="noto-sans-bengali",
        font_data=scan_editor.DEFAULT_FONT_PATH.read_bytes(),
        baseline_position=50,
        max_width=100,
    )

    rendered = scan_editor.render_text_overlays(image, [overlay])
    bounds = ImageChops.difference(rendered, image).getbbox()

    assert bounds is not None
    assert bounds[2] <= overlay.x + overlay.max_width


def test_bengali_overlay_wraps_at_word_boundaries():
    image = Image.new("RGB", (110, 150), "white")
    rendered = scan_editor.render_text_overlays(
        image,
        [scan_editor.TextOverlay(text="বাংলা ভাষা", x=8, y=8, font_size=36)],
    )
    assert ImageChops.difference(image, rendered).getbbox() is not None


def test_tesseract_box_mapping_without_executable(monkeypatch):
    def fake_ocr(*args, **kwargs):
        return {
            "text": ["বাংলা", "", "word"],
            "conf": ["92", "-1", "bad"],
            "left": [10, 0, 0],
            "top": [20, 0, 0],
            "width": [40, 0, 0],
            "height": [12, 0, 0],
        }

    monkeypatch.setattr(
        scan_editor, "_find_tesseract_executable", lambda: Path("tesseract.exe")
    )
    monkeypatch.setattr(scan_editor, "_tesseract_config", lambda *_: "")
    monkeypatch.setattr(scan_editor.pytesseract, "image_to_data", fake_ocr)
    spans = scan_editor.run_ocr(Image.new("RGB", (100, 60), "white"))
    assert len(spans) == 1
    assert spans[0].text == "বাংলা"
    assert spans[0].rect.x1 == 50
    assert spans[0].confidence == pytest.approx(0.92)


@pytest.mark.skipif(os.name != "nt", reason="Windows install-path discovery is platform-specific.")
def test_tesseract_executable_is_found_in_standard_windows_install(monkeypatch, tmp_path):
    executable = tmp_path / "Tesseract-OCR" / "tesseract.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("PDF_EDITOR_TESSERACT_CMD", raising=False)
    monkeypatch.setattr(scan_editor.shutil, "which", lambda _: None)

    assert scan_editor._find_tesseract_executable() == executable


def test_tesseract_uses_user_local_bengali_language_data(monkeypatch, tmp_path):
    tessdata = tmp_path / "tessdata"
    tessdata.mkdir()
    (tessdata / "ben.traineddata").write_bytes(b"ben")
    (tessdata / "eng.traineddata").write_bytes(b"eng")
    monkeypatch.setenv("PDF_EDITOR_TESSDATA_DIR", str(tessdata))

    config = scan_editor._tesseract_config(
        tmp_path / "Tesseract-OCR" / "tesseract.exe",
        "ben+eng",
    )

    assert config == f"--tessdata-dir {tessdata.resolve()}"


def test_tesseract_uses_app_local_language_data_when_system_data_is_incomplete(
    monkeypatch, tmp_path
):
    executable = tmp_path / "Tesseract-OCR" / "tesseract.exe"
    system_data = executable.parent / "tessdata"
    system_data.mkdir(parents=True)
    (system_data / "eng.traineddata").write_bytes(b"eng")
    app_data = tmp_path / "Local" / "PDFEditor" / "tessdata"
    app_data.mkdir(parents=True)
    (app_data / "ben.traineddata").write_bytes(b"ben")
    (app_data / "eng.traineddata").write_bytes(b"eng")
    monkeypatch.delenv("PDF_EDITOR_TESSDATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))

    config = scan_editor._tesseract_config(executable, "ben+eng")

    assert config == f"--tessdata-dir {app_data.resolve()}"


def test_tesseract_reports_missing_bengali_language_data(monkeypatch, tmp_path):
    tessdata = tmp_path / "tessdata"
    tessdata.mkdir()
    (tessdata / "eng.traineddata").write_bytes(b"eng")
    monkeypatch.setenv("PDF_EDITOR_TESSDATA_DIR", str(tessdata))

    with pytest.raises(DependencyUnavailable, match="ben.traineddata"):
        scan_editor._tesseract_config(
            tmp_path / "Tesseract-OCR" / "tesseract.exe",
            "ben+eng",
        )


def test_searchable_pdf_export_uses_embedded_font(tmp_path):
    if not scan_editor.DEFAULT_FONT_PATH.is_file():
        pytest.skip("Bundled Bengali font asset is not present.")
    image = Image.new("RGB", (300, 120), "white")
    span = scan_editor.OCRSpan(
        text="বাংলা",
        rect=Rect(x0=20, y0=20, x1=100, y1=60),
        confidence=0.99,
    )
    output = scan_editor.export_scan_pdf(
        [image],
        tmp_path / "searchable.pdf",
        dpi=300,
        searchable_spans=[[span]],
    )
    with fitz.open(output) as document:
        assert "বাংলা" in document[0].get_text()


def test_searchable_pdf_keeps_corrected_text_that_exceeds_ocr_box(tmp_path):
    image = Image.new("RGB", (72, 72), "white")
    span = scan_editor.OCRSpan(
        text="Corrected text",
        rect=Rect(x0=10, y0=10, x1=60, y1=30),
        confidence=0.99,
    )
    output = scan_editor.export_scan_pdf(
        [image],
        tmp_path / "corrected.pdf",
        dpi=72,
        searchable_spans=[[span]],
    )
    with fitz.open(output) as document:
        assert "Corrected text" in " ".join(document[0].get_text().split())


def test_scan_export_processes_images_lazily(tmp_path):
    processed: list[int] = []

    def pages():
        for index in range(3):
            processed.append(index)
            yield Image.new("RGB", (72, 72), "white"), None

    output = scan_editor.export_scan_pdf_pages(pages(), tmp_path / "lazy.pdf", dpi=72)
    assert processed == [0, 1, 2]
    with fitz.open(output) as document:
        assert document.page_count == 3


def test_scan_export_enforces_total_pixel_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(scan_editor, "MAX_SCAN_TOTAL_PIXELS", 100)

    def pages():
        yield Image.new("RGB", (72, 72), "white"), None

    with pytest.raises(DocumentError, match="200-million-pixel"):
        scan_editor.export_scan_pdf_pages(pages(), tmp_path / "over-budget.pdf", dpi=72)
    assert not (tmp_path / "over-budget.pdf").exists()


def test_scan_page_budget_checks_entire_selection(tmp_path, monkeypatch):
    source = tmp_path / "two-pages.pdf"
    document = fitz.open()
    document.new_page(width=72, height=72)
    document.new_page(width=72, height=72)
    document.save(source)
    document.close()
    monkeypatch.setattr(scan_editor, "MAX_SCAN_TOTAL_PIXELS", 10_000)
    with pytest.raises(DocumentError, match="200-million-pixel"):
        scan_editor.validate_render_budget(source, [0, 1], 72)


def test_scan_render_rejects_pathological_page_size(tmp_path):
    source = tmp_path / "huge-page.pdf"
    document = fitz.open()
    document.new_page(width=20_000, height=20_000)
    document.save(source)
    document.close()
    with pytest.raises(DocumentError, match="pixel safety limit"):
        scan_editor.render_page(source, 0, 300)


def test_bundled_font_contains_common_bengali_combining_and_conjunct_glyphs():
    font = fitz.Font(fontfile=str(scan_editor.DEFAULT_FONT_PATH))
    for character in "বাংলাক্‌ষত্র":
        assert font.has_glyph(ord(character)) > 0


def test_overlay_schema_rounds_integer_fields_and_color_before_validation():
    overlay = OverlaySchema.model_validate(
        {
            "text": "January",
            "x": 12.6,
            "y": 17.2,
            "font_size": 22.8,
            "color": [16.4, 33.5, 245.7],
        }
    )
    assert (overlay.x, overlay.y, overlay.font_size) == (13, 17, 23)
    assert overlay.color == (16, 34, 246)


def test_ocr_style_sampler_extracts_color_weight_family_and_baseline():
    image = Image.new("RGB", (90, 32), "white")
    draw = ImageDraw.Draw(image)
    draw.text((8, 4), "sample", fill=(30, 40, 50))
    span = scan_editor._span_with_style(
        image, "sample", Rect(x0=5, y0=2, x1=75, y1=27), 0.9
    )
    assert span.color is not None
    assert all(abs(actual - expected) <= 10 for actual, expected in zip(span.color, (30, 40, 50)))
    assert span.font_family in {"serif", "sans-serif", "monospace"}
    assert span.font_weight in {400, 700}
    assert span.baseline == 27


def test_scan_export_keeps_image_pixels_and_rejects_bad_dpi(tmp_path):
    image = Image.new("RGB", (300, 150), "white")
    output = scan_editor.export_scan_pdf([image], tmp_path / "visual.pdf", dpi=300)
    with fitz.open(output) as document:
        assert document.page_count == 1
        assert document[0].get_images()
    with pytest.raises(DocumentError, match="DPI"):
        scan_editor.export_scan_pdf([image], tmp_path / "bad.pdf", dpi=50)


def test_font_absence_is_a_clear_dependency_error(tmp_path, monkeypatch):
    missing = tmp_path / "missing.ttf"
    monkeypatch.setattr(scan_editor, "DEFAULT_FONT_PATH", missing)
    with pytest.raises(DependencyUnavailable, match="Noto Sans Bengali"):
        scan_editor.render_text_overlays(
            Image.new("RGB", (50, 50), "white"),
            [scan_editor.TextOverlay(text="বাংলা", x=1, y=1)],
        )
