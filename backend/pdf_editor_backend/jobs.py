from __future__ import annotations

import atexit
import logging
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from pdf_editor_backend.errors import DocumentError

logger = logging.getLogger(__name__)
JOB_TTL_SECONDS = 30 * 60
MAX_JOBS = 12


@dataclass(frozen=True)
class JobOutput:
    path: Path
    filename: str
    media_type: str
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass
class Job:
    job_id: str
    kind: str
    directory: Path
    created_at: float
    status: str = "queued"
    progress: int = 0
    error: dict[str, str] | None = None
    output: JobOutput | None = None
    updated_at: float = field(default_factory=time.time)
    future: Future[None] | None = None


Worker = Callable[[Path, Callable[[int], None]], JobOutput]


class JobManager:
    def __init__(
        self,
        *,
        workers: int = 2,
        max_jobs: int = MAX_JOBS,
        ttl_seconds: int = JOB_TTL_SECONDS,
    ) -> None:
        self._root = Path(tempfile.mkdtemp(prefix="pdf-editor-jobs-"))
        self._executor = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="pdf-editor"
        )
        self._jobs: dict[str, Job] = {}
        self._lock = threading.RLock()
        self._max_jobs = max_jobs
        self._ttl_seconds = ttl_seconds
        self._closed = False
        self._stop_cleanup = threading.Event()
        self._cleanup_interval = max(0.05, min(ttl_seconds / 4, 60))
        self._cleanup_thread = threading.Thread(
            target=self._cleanup_loop,
            name="pdf-editor-job-cleanup",
            daemon=True,
        )
        self._cleanup_thread.start()

    def create(self, kind: str) -> tuple[str, Path]:
        with self._lock:
            self._cleanup_expired()
            if self._closed:
                raise DocumentError(
                    "Background processing is shutting down.", code="job_unavailable"
                )
            if len(self._jobs) >= self._max_jobs:
                raise DocumentError(
                    "The document processing queue is full. Retry after a job completes.",
                    code="job_queue_full",
                )
            job_id = uuid4().hex
            directory = self._root / job_id
            directory.mkdir()
            now = time.time()
            self._jobs[job_id] = Job(job_id, kind, directory, now)
            return job_id, directory

    def submit(self, job_id: str, worker: Worker) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or self._closed:
                raise DocumentError(
                    "Background job is no longer available.", code="job_unavailable"
                )
            job.future = self._executor.submit(self._run, job_id, worker)

    def discard(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.pop(job_id, None)
            if job is not None:
                shutil.rmtree(job.directory, ignore_errors=True)

    def get(self, job_id: str) -> dict[str, object]:
        with self._lock:
            self._cleanup_expired()
            job = self._jobs.get(job_id)
            if job is None:
                raise DocumentError(
                    "Background job was not found or has expired.", code="job_not_found"
                )
            result: dict[str, object] = {
                "job_id": job.job_id,
                "kind": job.kind,
                "status": job.status,
                "progress": job.progress,
                "created_at": job.created_at,
                "updated_at": job.updated_at,
            }
            if job.output is not None:
                result["result"] = {
                    "filename": job.output.filename,
                    "media_type": job.output.media_type,
                    **job.output.metadata,
                }
            if job.error is not None:
                result["error"] = job.error
            return result

    def download(self, job_id: str) -> JobOutput:
        with self._lock:
            self._cleanup_expired()
            job = self._jobs.get(job_id)
            if job is None:
                raise DocumentError(
                    "Background job was not found or has expired.", code="job_not_found"
                )
            if job.status != "completed" or job.output is None:
                raise DocumentError(
                    "Background job output is not ready.", code="job_not_ready"
                )
            output_path = job.output.path.resolve()
            if (
                output_path.parent != job.directory.resolve()
                or not output_path.is_file()
            ):
                raise DocumentError(
                    "Background job output is unavailable.",
                    code="job_output_unavailable",
                )
            return job.output

    def _run(self, job_id: str, worker: Worker) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.status = "running"
            job.updated_at = time.time()

        def update_progress(progress: int) -> None:
            with self._lock:
                current = self._jobs.get(job_id)
                if current is None or current.status != "running":
                    return
                current.progress = max(current.progress, min(99, max(0, progress)))
                current.updated_at = time.time()

        try:
            output = worker(job.directory, update_progress)
            if (
                output.path.resolve().parent != job.directory.resolve()
                or not output.path.is_file()
            ):
                raise DocumentError(
                    "Background worker produced an invalid output.",
                    code="job_output_unavailable",
                )
            self._remove_files(job.directory, keep=output.path.resolve())
            with self._lock:
                current = self._jobs.get(job_id)
                if current is None:
                    return
                current.output = output
                current.progress = 100
                current.status = "completed"
                current.updated_at = time.time()
        except DocumentError as exc:
            self._remove_files(job.directory)
            with self._lock:
                current = self._jobs.get(job_id)
                if current is not None:
                    current.status = "failed"
                    current.error = {"code": exc.code, "message": str(exc)}
                    current.updated_at = time.time()
            logger.warning("Background document job %s failed: %s", job_id, exc)
        except Exception:
            logger.exception("Background document job failed")
            self._remove_files(job.directory)
            with self._lock:
                current = self._jobs.get(job_id)
                if current is not None:
                    current.status = "failed"
                    current.error = {
                        "code": "internal_error",
                        "message": "The document operation failed unexpectedly.",
                    }
                    current.updated_at = time.time()

    def _cleanup_expired(self) -> None:
        now = time.time()
        expired = [
            job_id
            for job_id, job in self._jobs.items()
            if job.status in {"completed", "failed"}
            and now - job.updated_at >= self._ttl_seconds
        ]
        for job_id in expired:
            job = self._jobs.pop(job_id)
            shutil.rmtree(job.directory, ignore_errors=True)

    def _cleanup_loop(self) -> None:
        while not self._stop_cleanup.wait(self._cleanup_interval):
            with self._lock:
                self._cleanup_expired()

    @staticmethod
    def _remove_files(directory: Path, keep: Path | None = None) -> None:
        for path in directory.iterdir():
            if keep is not None and path.resolve() == keep:
                continue
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop_cleanup.set()
        self._cleanup_thread.join()
        self._executor.shutdown(wait=True, cancel_futures=True)
        shutil.rmtree(self._root, ignore_errors=True)


jobs = JobManager()
atexit.register(jobs.close)
