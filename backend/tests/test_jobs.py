import time

import pymupdf as fitz
from fastapi.testclient import TestClient

from pdf_editor_backend.jobs import JobManager, JobOutput, jobs
from pdf_editor_backend.main import app
from pdf_editor_backend.services import scan_editor


def _wait_for_job(client: TestClient, job_id: str) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get(f"/v1/jobs/{job_id}")
        if response.json()["status"] in {"completed", "failed"}:
            return response.json()
        time.sleep(0.01)
    raise AssertionError("Background job did not finish in time.")


def test_job_manager_reports_progress_and_confines_download_paths():
    manager = JobManager(workers=1, max_jobs=1, ttl_seconds=60)
    try:
        job_id, directory = manager.create("test")

        def worker(job_directory, progress):
            source = job_directory / "source.pdf"
            source.write_bytes(b"source")
            output = job_directory / "result.pdf"
            output.write_bytes(b"pdf")
            progress(55)
            return JobOutput(output, "result.pdf", "application/pdf")

        manager.submit(job_id, worker)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = manager.get(job_id)
            if state["status"] == "completed":
                break
            time.sleep(0.01)
        assert state["progress"] == 100
        assert manager.download(job_id).path.parent == directory
        assert manager.download(job_id).path.read_bytes() == b"pdf"
        assert not (directory / "source.pdf").exists()
    finally:
        manager.close()


def test_completed_job_files_are_removed_after_expiration():
    manager = JobManager(workers=1, ttl_seconds=1)
    try:
        job_id, directory = manager.create("test")

        def worker(job_directory, _progress):
            output = job_directory / "result.pdf"
            output.write_bytes(b"pdf")
            return JobOutput(output, "result.pdf", "application/pdf")

        manager.submit(job_id, worker)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and directory.exists():
            time.sleep(0.05)
        assert not directory.exists()
    finally:
        manager.close()


def test_scan_export_job_can_be_polled_and_downloaded(monkeypatch):
    source = fitz.open()
    source.new_page(width=72, height=72)
    pdf_bytes = source.tobytes()
    source.close()
    monkeypatch.setattr(scan_editor, "preprocess_image", lambda image, **kwargs: image)

    client = TestClient(app)
    response = client.post(
        "/v1/scan/export/jobs",
        data={
            "dpi": "72",
            "searchable": "false",
            "deskew": "false",
            "denoise": "false",
            "edits": (
                '[{"page":0,"overlays":[{"text":"X","x":8.4,"y":8.4,'
                '"font_size":16.8,"color":[245.5,10.2,10.7],'
                '"font_family":"serif","font_weight":700,"italic":true,'
                '"rotation":12,"baseline_offset":0,"nudge_x":0,"nudge_y":0,'
                '"baseline_position":30,"max_width":20,'
                '"align":"left","line_height":1.3}]}]'
            ),
        },
        files={"file": ("sample.pdf", pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    try:
        state = _wait_for_job(client, job_id)
        assert state["status"] == "completed"
        assert state["progress"] == 100
        download = client.get(f"/v1/jobs/{job_id}/download")
        assert download.status_code == 200
        assert (
            download.headers["content-disposition"]
            == 'attachment; filename="visual.pdf"'
        )
        assert download.headers["x-content-type-options"] == "nosniff"
        with fitz.open(stream=download.content, filetype="pdf") as exported:
            assert exported.page_count == 1
            pixels = exported[0].get_pixmap().samples
            assert any(
                pixels[offset] > 120 and pixels[offset + 1] < 80
                for offset in range(0, len(pixels), 3)
            )
    finally:
        jobs.discard(job_id)


def test_ocr_job_writes_unicode_results_and_rejects_bad_job_ids(monkeypatch):
    source = fitz.open()
    source.new_page(width=72, height=72)
    pdf_bytes = source.tobytes()
    source.close()
    monkeypatch.setattr(scan_editor, "preprocess_image", lambda image, **kwargs: image)
    monkeypatch.setattr(
        scan_editor,
        "run_ocr",
        lambda *args, **kwargs: [
            scan_editor.OCRSpan(
                text="বাংলা",
                rect=scan_editor.Rect(x0=1, y0=1, x1=20, y1=10),
                confidence=0.98,
            )
        ],
    )
    client = TestClient(app)
    response = client.post(
        "/v1/scan/ocr/jobs?pages=0&dpi=72&deskew=false&denoise=false",
        files={"file": ("sample.pdf", pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    try:
        assert _wait_for_job(client, job_id)["status"] == "completed"
        result = client.get(f"/v1/jobs/{job_id}/download")
        assert "বাংলা" in result.content.decode("utf-8")
        assert client.get("/v1/jobs/../../windows/win.ini").status_code == 404
    finally:
        jobs.discard(job_id)
