# PDF Editor backend

FastAPI document service. All operations write outputs separately from uploaded source
files. Synchronous uploads and outputs live in request-scoped temporary directories.
Background scan jobs use private generated IDs and isolated directories, and their
completed or failed results expire after 30 minutes.

## Run and test

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[test]"
python -m uvicorn pdf_editor_backend.main:app --reload
python -m pytest
```

Install optional PaddleOCR with `python -m pip install -e ".[paddle]"`. Tesseract must
be installed separately. On Windows, the backend also checks the standard
`C:\Program Files\Tesseract-OCR` install location. English and Bengali OCR require both
`eng.traineddata` and `ben.traineddata`; by default the backend also checks
`%LOCALAPPDATA%\PDFEditor\tessdata`. Set `PDF_EDITOR_TESSERACT_CMD` and
`PDF_EDITOR_TESSDATA_DIR` to use non-standard locations.

To add the Bengali model to a standard Windows installation:

```powershell
$data = Join-Path $env:LOCALAPPDATA 'PDFEditor\tessdata'
New-Item -ItemType Directory -Force $data | Out-Null
Copy-Item 'C:\Program Files\Tesseract-OCR\tessdata\eng.traineddata' $data
Invoke-WebRequest 'https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/ben.traineddata' -OutFile (Join-Path $data 'ben.traineddata')
```

For container hosting, build `backend/Dockerfile` with the `backend` directory as its
build context. The image installs Tesseract with both language models. Set
`PDF_EDITOR_CORS_ORIGINS` to a comma-separated list of exact frontend origins (for
example, `https://your-site.netlify.app`); local Electron/renderer origins remain
allowed. Uploaded inputs and generated job files are temporary: job inputs are removed
when processing finishes, and outputs are removed when the job expires or the service
shuts down.

The bundled variable Noto Sans Bengali font is distributed with the upstream SIL Open
Font License in `pdf_editor_backend/assets/fonts`.

## API

Interactive API documentation is available at `/docs`.

- `POST /v1/pdf/merge`: repeated `files` PDF uploads
- `POST /v1/pdf/split`: PDF `file` and JSON `ranges` form field; returns a ZIP
- `POST /v1/pdf/rotate`: PDF `file`, `pages` JSON form field, and `degrees`
- `POST /v1/pdf/reorder`: PDF `file` and complete output `pages` JSON order
- `POST /v1/pdf/delete-pages`: PDF `file` and `pages` JSON list to remove
- `POST /v1/pdf/extract-pages`: PDF `file` and `pages` JSON list to keep
- `POST /v1/pdf/compress`: lossless cleanup and stream compression
- `POST /v1/pdf/crop`: PDF `file` and page + PDF-point rectangles
- `POST /v1/pdf/page-numbers`: optional start number and page selection
- `POST /v1/pdf/protect` and `/v1/pdf/unlock`: AES-256 password protection and removal
- `POST /v1/pdf/watermark`: PDF `file`, `text`, and optional page/opacity fields
- `POST /v1/pdf/forms/fill`: PDF `file`, `fields` JSON object, and optional `flatten`
- `POST /v1/pdf/redactions`: PDF `file` and `regions` JSON array
- `POST /v1/pdf/text-boxes`: PDF `file` and optional `pages` JSON list
- `POST /v1/scan/render`: PDF `file`, zero-based `page`, optional `dpi` (default 300)
- `POST /v1/scan/ocr`: PDF `file`; page indices and OCR/preprocessing options are query parameters
- `POST /v1/scan/export`: PDF `file`, optional JSON `edits` form field, and OCR/export options
- `POST /v1/scan/ocr/jobs`: enqueue OCR; poll `GET /v1/jobs/{job_id}` and download the JSON result
- `POST /v1/scan/export/jobs`: enqueue scan PDF export; poll status and download when completed
- `POST /v1/convert/images-to-pdf`: repeated PNG/JPEG `files`
- `POST /v1/convert/pdf-to-images`: PDF `file`, optional `pages`, `dpi`, and `format`; returns ZIP
- `POST /v1/convert/pdf-to-text`: PDF `file` and optional `pages`
- `POST /v1/convert/office-to-pdf`: local LibreOffice-dependent Office conversion
- `POST /v1/convert/html-to-pdf`: local WeasyPrint-dependent HTML conversion
- `GET /v1/fonts` and `/v1/capabilities`: available font choices and optional converter flags

Page indices are zero-based. PDF text/redaction rectangles use PDF points in PyMuPDF's
top-left page coordinate system. Scan edit regions and overlay positions use pixel
coordinates in the rendered (300-DPI by default) image. Redactions are applied to page
content, then saved with garbage collection; they are not visual cover annotations.
Scan exports are rasterized visual PDFs. When `searchable=true`, OCR text is added as
an invisible text layer using the bundled font.

Overlay coordinates use 300-DPI pixels and the same top-left origin in the renderer
and export. Overlay family/weight/color can match the nearest inspected/OCR span;
rotations, baseline offset, nudges, alignment, and line height are saved with the
overlay. The renderer submits deskew-disabled edits so preprocessing cannot shift
their coordinates. Office/HTML conversions are only enabled when their local
converter dependency is detected; HTML resource fetching is limited to inline `data:`
URLs.

Expected processing failures return `{"error":{"code":"…","message":"…"}}`. Uploads are
limited to 100 MiB per file and 252 MiB per request. Inline OCR and scan export are
limited to two pages. Background OCR/export jobs are limited to 100 pages, 200 million
total pixels, and 15 minutes. A rendered page is limited to 15 million pixels. OCR
executable/model availability errors are reported explicitly rather than silently
skipped. PaddleOCR currently supports English only; use Tesseract for Bengali recognition.
