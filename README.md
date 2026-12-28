# PDF Editor

Desktop shell: Electron + React/TypeScript. Document service: FastAPI, PyMuPDF,
OpenCV, Pillow, and Tesseract. The Bengali font and its SIL Open Font License are
bundled at `backend/pdf_editor_backend/assets/fonts`.

## Requirements

- Node.js 22.12+ and npm 10+.
- Python 3.11+.
- Tesseract OCR with the `eng` and `ben` language data installed and on `PATH`.
- Git (optional).

## Install

Run from the repository root.

**Windows (PowerShell):**

```powershell
npm install
py -3.11 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -e ".\backend[test]" -e ".\apps\api[test]"
```

**Linux / macOS (bash or zsh):**

```bash
npm install
python3.11 -m venv backend/.venv
backend/.venv/bin/python -m pip install -e "./backend[test]" -e "./apps/api[test]"
```

Install Tesseract and its English/Bengali trained data using your OS package manager
or the official Tesseract installer. For Debian/Ubuntu:
`sudo apt-get install tesseract-ocr tesseract-ocr-eng tesseract-ocr-ben`.
For macOS, use `brew install tesseract`, then install the `eng` and `ben` trained data
files into Tesseract's configured tessdata directory. On Windows, install Tesseract
with `winget install --id UB-Mannheim.TesseractOCR -e` and ensure both language data
files are included in its tessdata directory.

Optional PaddleOCR support:
`python -m pip install -e ".\backend[paddle]"` on Windows or
`python -m pip install -e "./backend[paddle]"` on Linux/macOS (use the venv's Python).

## Run

Start the backend in one terminal:

```bash
# Windows PowerShell
backend\.venv\Scripts\python.exe -m uvicorn pdf_editor_api.main:app --app-dir apps/api --host 127.0.0.1 --port 8000

# Linux / macOS
backend/.venv/bin/python -m uvicorn pdf_editor_api.main:app --app-dir apps/api --host 127.0.0.1 --port 8000
```

Start the desktop shell in another terminal with `npm run dev`. The desktop backend
binds to loopback; it accepts PDFs up to 100 MiB per file and limits a request to
252 MiB.

## Web deployment

The browser build reuses the editor UI and needs a separately hosted FastAPI service.
It processes documents in temporary directories; source uploads are removed when
background jobs finish, and job outputs expire after 30 minutes. Do not use the local
development API URL for a public deployment.

For local browser development, run the backend as above, then in another terminal:

```powershell
npm run web:dev
```

Open `http://127.0.0.1:5174`. The web renderer is separate from the Electron build.

To publish the frontend with Netlify, deploy this repository using `netlify.toml` and
set the build environment variable `VITE_API_BASE_URL` to the public HTTPS URL of the
backend. Deploy `backend/Dockerfile` as a container service, then set
`PDF_EDITOR_CORS_ORIGINS` on that service to the exact public frontend origin, such as
`https://your-site.netlify.app`. The backend image includes Tesseract English and
Bengali language data. Confirm the hosting plan's memory, request-size, execution-time,
and temporary-disk limits before accepting real user documents.
The API is unauthenticated, so CORS is not an access-control boundary: enable
host-level rate/concurrency limits before sharing it widely. Background jobs and
temporary files are process-local, so keep the backend to one instance without
horizontal autoscaling.

## Test

```bash
# Windows PowerShell
backend\.venv\Scripts\python.exe -m pytest backend

# Linux / macOS
backend/.venv/bin/python -m pytest backend
```

Scan OCR/export work is available through background-job endpoints:
`POST /v1/scan/ocr/jobs` and `POST /v1/scan/export/jobs`; poll the returned `status_url`
and download from `download_url`. Jobs are process-local, limited to 100 pages and
15 minutes, and their outputs expire after 30 minutes. See `backend/README.md` for the
API and coordinate conventions.
