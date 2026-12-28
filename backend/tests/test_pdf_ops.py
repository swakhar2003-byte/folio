from pathlib import Path

import pymupdf as fitz
import pytest
from pypdf import PdfReader

from pdf_editor_backend.errors import DocumentError
from pdf_editor_backend.schemas import PageRange, Rect
from pdf_editor_backend.services.pdf_ops import (
    add_watermark,
    delete_pages,
    extract_embedded_font,
    fill_acroform,
    inspect_text_boxes,
    merge_pdfs,
    redact_pdf,
    reorder_pdf,
    rotate_pdf,
    split_pdf,
)


def test_merge_and_split_preserve_originals(tmp_path, make_pdf):
    first = make_pdf("first.pdf", ["first"])
    second = make_pdf("second.pdf", ["second", "third"])
    original_bytes = first.read_bytes()

    merged = merge_pdfs([first, second], tmp_path / "merged.pdf")
    assert len(PdfReader(merged).pages) == 3
    assert first.read_bytes() == original_bytes

    parts = split_pdf(merged, [PageRange(start=0, end=1), (2, 2)], tmp_path / "parts")
    assert [len(PdfReader(part).pages) for part in parts] == [2, 1]


def test_reorder_rotate_delete_and_watermark(tmp_path, make_pdf):
    source = make_pdf("source.pdf", ["zero", "one", "two"])
    original = source.read_bytes()
    reordered = reorder_pdf(source, [2, 0, 1], tmp_path / "reordered.pdf")
    with fitz.open(reordered) as document:
        assert [document[index].get_text().strip() for index in range(3)] == [
            "two",
            "zero",
            "one",
        ]

    rotated = rotate_pdf(source, [1], 90, tmp_path / "rotated.pdf")
    with fitz.open(rotated) as document:
        assert document[1].rotation == 90
        assert document[0].rotation == 0

    deleted = delete_pages(source, [1], tmp_path / "deleted.pdf")
    assert len(PdfReader(deleted).pages) == 2
    watermarked = add_watermark(
        source, tmp_path / "watermarked.pdf", "DRAFT", pages=[0]
    )
    assert "DRAFT" in fitz.open(watermarked)[0].get_text()
    assert source.read_bytes() == original


def test_redaction_removes_text_and_text_inspection_is_coordinate_aware(
    tmp_path, make_pdf
):
    source = make_pdf("secret.pdf", ["TOP SECRET", "public"])
    original = source.read_bytes()
    with fitz.open(source) as document:
        secret_box = document[0].search_for("SECRET")[0]
    output = redact_pdf(
        source,
        tmp_path / "redacted.pdf",
        [
            (
                0,
                Rect(
                    x0=secret_box.x0,
                    y0=secret_box.y0,
                    x1=secret_box.x1,
                    y1=secret_box.y1,
                ),
            )
        ],
    )
    with fitz.open(output) as document:
        assert "SECRET" not in document[0].get_text()
        assert "TOP" in document[0].get_text()
    boxes = inspect_text_boxes(source, [0])
    secret = next(item for item in boxes if "SECRET" in str(item["text"]))
    assert secret["text"] == "SECRET"
    assert secret["page"] == 0
    assert len(secret["rect"]) == 4
    assert source.read_bytes() == original


def test_extract_embedded_font_from_selected_pdf_page(tmp_path):
    font_path = (
        Path(__file__).resolve().parents[1]
        / "pdf_editor_backend"
        / "assets"
        / "fonts"
        / "NotoSansBengali.ttf"
    )
    source = tmp_path / "embedded-font.pdf"
    document = fitz.open()
    page = document.new_page()
    page.insert_text(
        (40, 60),
        "font match",
        fontname="SourceFont",
        fontfile=str(font_path),
        fontsize=14,
    )
    document.save(source)
    document.close()

    with fitz.open(source) as saved:
        font_name = saved[0].get_text("dict")["blocks"][0]["lines"][0]["spans"][0][
            "font"
        ]
    font_data = extract_embedded_font(source, 0, font_name)
    assert font_data is not None
    assert font_data.startswith(b"\x00\x01\x00\x00")


def test_fill_acroform_and_reject_unknown_fields(tmp_path):
    source = tmp_path / "form.pdf"
    document = fitz.open()
    page = document.new_page()
    widget = fitz.Widget()
    widget.field_name = "customer"
    widget.field_type = fitz.PDF_WIDGET_TYPE_TEXT
    widget.rect = fitz.Rect(40, 40, 220, 70)
    page.add_widget(widget)
    document.save(source)
    document.close()

    output = fill_acroform(source, tmp_path / "filled.pdf", {"customer": "Ada"})
    assert PdfReader(output).get_fields()["customer"]["/V"] == "Ada"
    with pytest.raises(DocumentError, match="Unknown AcroForm"):
        fill_acroform(source, tmp_path / "invalid.pdf", {"missing": "value"})


def test_reject_overwrite_and_invalid_pages(tmp_path, make_pdf):
    source = make_pdf("source.pdf", ["one", "two"])
    with pytest.raises(DocumentError, match="overwrite"):
        rotate_pdf(source, [0], 90, source)
    with pytest.raises(DocumentError, match="Page indices"):
        delete_pages(source, [2], tmp_path / "invalid.pdf")
    with pytest.raises(DocumentError, match="each document page exactly once"):
        reorder_pdf(source, [0, 0], tmp_path / "duplicate-pages.pdf")


def test_merge_refuses_to_overwrite_a_source_and_rejects_non_pdf(tmp_path, make_pdf):
    source = make_pdf("source.pdf", ["keep"])
    original = source.read_bytes()
    with pytest.raises(DocumentError, match="overwrite"):
        merge_pdfs([source], source)
    assert source.read_bytes() == original

    invalid = tmp_path / "not-a-pdf.pdf"
    invalid.write_bytes(b"not a PDF")
    with pytest.raises(DocumentError, match="valid PDF"):
        inspect_text_boxes(invalid)
