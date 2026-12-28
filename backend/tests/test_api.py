from io import BytesIO
from pathlib import Path

import pymupdf as fitz
from fastapi.testclient import TestClient
from PIL import Image

from pdf_editor_backend.api import MAX_REQUEST_BYTES, create_app
from pdf_editor_backend.main import app


def _pdf_bytes() -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((40, 60), "API test", fontsize=18)
    result = document.tobytes()
    document.close()
    return result


def _pdf_with_embedded_font_bytes() -> bytes:
    font_path = (
        Path(__file__).resolve().parents[1]
        / "pdf_editor_backend"
        / "assets"
        / "fonts"
        / "NotoSansBengali.ttf"
    )
    document = fitz.open()
    document.new_page().insert_text(
        (40, 60),
        "font match",
        fontname="SourceFont",
        fontfile=str(font_path),
        fontsize=14,
    )
    result = document.tobytes()
    document.close()
    return result


def test_health_and_text_box_endpoint():
    client = TestClient(app)
    assert client.get("/v1/health").json() == {"status": "ok"}
    response = client.post(
        "/v1/pdf/text-boxes",
        files={"file": ("sample.pdf", _pdf_bytes(), "application/pdf")},
    )
    assert response.status_code == 200
    assert [item["text"] for item in response.json()] == ["API", "test"]


def test_pdf_font_endpoint_returns_the_selected_embedded_font():
    pdf_bytes = _pdf_with_embedded_font_bytes()
    with fitz.open(stream=pdf_bytes, filetype="pdf") as document:
        font_name = document[0].get_text("dict")["blocks"][0]["lines"][0]["spans"][0][
            "font"
        ]
    response = TestClient(app).post(
        "/v1/pdf/font",
        data={
            "page": "0",
            "font_name": font_name,
            "font_family": "serif",
            "font_weight": "400",
            "italic": "false",
        },
        files={"file": ("sample.pdf", pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 200
    assert response.content.startswith(b"\x00\x01\x00\x00")


def test_bengali_font_is_served_to_desktop_renderer():
    client = TestClient(app)
    response = client.get(
        "/v1/fonts/bengali",
        headers={"Origin": "app://renderer"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("font/ttf")
    assert response.headers["access-control-allow-origin"] == "app://renderer"
    assert response.content.startswith(b"\x00\x01\x00\x00")


def test_configured_web_origin_is_allowed_for_browser_api_calls(monkeypatch):
    monkeypatch.setenv("PDF_EDITOR_CORS_ORIGINS", "https://folio.example")
    client = TestClient(create_app())
    response = client.options(
        "/v1/health",
        headers={
            "Origin": "https://folio.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://folio.example"


def test_local_browser_development_origin_is_allowed(monkeypatch):
    monkeypatch.delenv("PDF_EDITOR_CORS_ORIGINS", raising=False)
    client = TestClient(create_app())
    response = client.options(
        "/v1/health",
        headers={
            "Origin": "http://127.0.0.1:5174",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5174"


def test_api_validation_and_immutable_output():
    client = TestClient(app)
    response = client.post(
        "/v1/pdf/rotate",
        data={"pages": "[0]", "degrees": "45"},
        files={"file": ("sample.pdf", _pdf_bytes(), "application/pdf")},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_rotation"


def test_invalid_upload_is_returned_as_a_client_error():
    import tempfile
    from pathlib import Path

    client = TestClient(app)
    workspaces_before = set(Path(tempfile.gettempdir()).glob("pdf-editor-*"))
    response = client.post(
        "/v1/pdf/text-boxes",
        files={"file": ("sample.pdf", b"not a pdf", "application/pdf")},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_pdf"
    assert set(Path(tempfile.gettempdir()).glob("pdf-editor-*")) == workspaces_before


def test_rejects_non_pdf_mime_and_adds_safe_download_headers():
    client = TestClient(app)
    bad_mime = client.post(
        "/v1/pdf/text-boxes",
        files={"file": ("sample.pdf", _pdf_bytes(), "text/plain")},
    )
    assert bad_mime.status_code == 415
    assert bad_mime.json()["detail"] == "Upload must have a PDF content type."

    response = client.post(
        "/v1/pdf/rotate",
        data={"pages": "[0]", "degrees": "90"},
        files={"file": ("../../unsafe.pdf", _pdf_bytes(), "application/pdf")},
    )
    assert response.status_code == 200
    assert (
        response.headers["content-disposition"] == 'attachment; filename="rotated.pdf"'
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


def test_request_size_limit_rejects_oversized_content_length():
    response = TestClient(app).get(
        "/v1/health",
        headers={"content-length": str(MAX_REQUEST_BYTES + 1)},
    )
    assert response.status_code == 413


def test_scan_export_accepts_corrected_ocr_text(monkeypatch):
    import pymupdf as fitz

    from pdf_editor_backend.services import scan_editor

    source = fitz.open()
    source.new_page(width=72, height=72)
    pdf_bytes = source.tobytes()
    source.close()
    monkeypatch.setattr(scan_editor, "preprocess_image", lambda image, **kwargs: image)

    client = TestClient(app)
    response = client.post(
        "/v1/scan/export",
        data={
            "dpi": "72",
            "searchable": "true",
            "denoise": "false",
            "deskew": "false",
            "edits": (
                '[{"page":0,"ocr_spans":[{"text":"Corrected text",'
                '"rect":{"x0":10,"y0":10,"x1":60,"y1":30},"confidence":0.95}]}]'
            ),
        },
        files={"file": ("sample.pdf", pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 200
    with fitz.open(stream=response.content, filetype="pdf") as exported:
        assert "Corrected text" in " ".join(exported[0].get_text().split())


def test_large_inline_ocr_request_is_directed_to_background_jobs():
    document = fitz.open()
    for _ in range(3):
        document.new_page(width=72, height=72)
    pdf_bytes = document.tobytes()
    document.close()
    response = TestClient(app).post(
        "/v1/scan/ocr?pages=0&pages=1&pages=2&dpi=72",
        files={"file": ("sample.pdf", pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "ocr_requires_background_job"


def test_feature_routes_and_capability_flags():
    client = TestClient(app)
    capabilities = client.get("/v1/capabilities")
    assert capabilities.status_code == 200
    flags = capabilities.json()
    assert flags["organize"]["compress"] is True
    assert flags["edit_security"]["protect"] is True
    assert isinstance(flags["convert"]["office_to_pdf"]["available"], bool)
    assert isinstance(flags["convert"]["html_to_pdf"]["available"], bool)
    assert client.get("/v1/fonts").json()[0]["id"] == "match"


def test_images_to_pdf_and_password_protect_unlock_round_trip():
    client = TestClient(app)
    image = Image.new("RGB", (24, 16), "white")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    converted = client.post(
        "/v1/convert/images-to-pdf",
        files={"files": ("page.png", buffer.getvalue(), "image/png")},
    )
    assert converted.status_code == 200
    with fitz.open(stream=converted.content, filetype="pdf") as document:
        assert document.page_count == 1
        assert document[0].get_images()

    protected = client.post(
        "/v1/pdf/protect",
        data={"password": "test-password"},
        files={"file": ("sample.pdf", _pdf_bytes(), "application/pdf")},
    )
    assert protected.status_code == 200
    with fitz.open(stream=protected.content, filetype="pdf") as document:
        assert document.needs_pass

    unlocked = client.post(
        "/v1/pdf/unlock",
        data={"password": "test-password"},
        files={"file": ("protected.pdf", protected.content, "application/pdf")},
    )
    assert unlocked.status_code == 200
    with fitz.open(stream=unlocked.content, filetype="pdf") as document:
        assert "API test" in document[0].get_text()


def test_compress_extract_crop_and_number_pdf_routes():
    client = TestClient(app)
    file = ("sample.pdf", _pdf_bytes(), "application/pdf")
    compressed = client.post("/v1/pdf/compress", files={"file": file})
    assert compressed.status_code == 200
    extracted = client.post(
        "/v1/pdf/extract-pages",
        data={"pages": "[0]"},
        files={"file": file},
    )
    assert extracted.status_code == 200
    cropped = client.post(
        "/v1/pdf/crop",
        data={"regions": '[{"page":0,"rect":{"x0":0,"y0":0,"x1":200,"y1":200}}]'},
        files={"file": file},
    )
    assert cropped.status_code == 200
    numbered = client.post("/v1/pdf/page-numbers", files={"file": file})
    assert numbered.status_code == 200
