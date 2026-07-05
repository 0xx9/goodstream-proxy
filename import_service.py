"""Background jobs: download Pornhub → upload GoodStream."""

from __future__ import annotations

import logging
import secrets
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import goodstream_api as gs
from ph_downloader import download_pornhub, is_pornhub_url

logger = logging.getLogger(__name__)

TMP_DIR = Path(__file__).resolve().parent / "tmp"
TMP_DIR.mkdir(exist_ok=True)

URL_UPLOAD_MIN_BYTES = 50 * 1024 * 1024  # 50 MB — use GoodStream URL pull for large files

_jobs: dict[str, dict[str, Any]] = {}
_serve_tokens: dict[str, str] = {}
_lock = threading.Lock()
_upload_lock = threading.Lock()  # one upload at a time


def _set(job_id: str, **fields: Any) -> None:
    with _lock:
        _jobs.setdefault(job_id, {}).update(fields)


def get_job(job_id: str) -> dict[str, Any] | None:
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def get_serve_token(job_id: str) -> str | None:
    with _lock:
        return _serve_tokens.get(job_id)


def pop_serve_token(job_id: str) -> None:
    with _lock:
        _serve_tokens.pop(job_id, None)


def start_import(url: str, base_url: str) -> str:
    url = (url or "").strip()
    if not is_pornhub_url(url):
        raise ValueError("Only Pornhub URLs are supported")

    with _lock:
        for job in _jobs.values():
            if job.get("url") == url and job.get("status") in ("queued", "downloading", "uploading"):
                return job["id"]

    job_id = uuid.uuid4().hex[:12]
    _set(
        job_id,
        id=job_id,
        url=url,
        status="queued",
        step="Queued",
        progress=0,
        created_at=time.time(),
        watch_url=None,
        file_code=None,
        title=None,
        file_size=None,
        error=None,
    )
    thread = threading.Thread(target=_run_job, args=(job_id, url, base_url), daemon=True)
    thread.start()
    return job_id


def _extract_watch(data: dict[str, Any], base_url: str) -> tuple[str | None, str | None]:
    enriched = gs.enrich_upload_response(data, base_url)
    for item in enriched.get("files") or []:
        if item.get("filecode"):
            return item["filecode"], item.get("watch_url")
    result = enriched.get("result")
    if isinstance(result, dict) and result.get("filecode"):
        return result["filecode"], result.get("watch_url")
    return None, None


def _upload_direct(job_id: str, dest: Path, title: str) -> dict[str, Any]:
    size = dest.stat().st_size
    _set(job_id, step=f"Uploading {size // (1024*1024)} MB to GoodStream...", progress=60)
    with dest.open("rb") as handle:
        return gs.upload_file(
            [("file", (f"{job_id}.mp4", handle, "video/mp4"))],
            {"file_title": title, "file_adult": "1"},
        )


def _upload_via_url(job_id: str, dest: Path, title: str, base_url: str) -> dict[str, Any]:
    token = secrets.token_urlsafe(20)
    with _lock:
        _serve_tokens[job_id] = token

    size = dest.stat().st_size
    file_url = f"{base_url}/api/import/file/{job_id}/{token}"
    _set(
        job_id,
        step=f"GoodStream fetching {size // (1024*1024)} MB...",
        progress=65,
    )
    logger.info("URL upload for job %s: %s", job_id, file_url)
    data = gs.upload_url(file_url, {"file_title": title, "file_adult": "1"})
    file_code, _ = _extract_watch(data, base_url)
    if file_code:
        _set(job_id, step="Waiting for GoodStream to finish...", progress=80, file_code=file_code)
        gs.wait_url_upload(file_code)
    pop_serve_token(job_id)
    return data


def _run_job(job_id: str, url: str, base_url: str) -> None:
    dest = TMP_DIR / f"{job_id}.mp4"
    try:
        _set(job_id, status="downloading", step="Downloading video...", progress=10)
        result = download_pornhub(url, dest)
        if not result.get("success"):
            raise RuntimeError(result.get("error_message") or "Download failed")

        title = (result.get("title") or "video")[:200]
        file_size = dest.stat().st_size
        _set(job_id, title=title, file_size=file_size, status="uploading", progress=55)

        with _upload_lock:
            if file_size >= URL_UPLOAD_MIN_BYTES:
                upload_data = _upload_via_url(job_id, dest, title, base_url)
            else:
                upload_data = _upload_direct(job_id, dest, title)

        file_code, watch_url = _extract_watch(upload_data, base_url)
        if not file_code:
            raise RuntimeError(f"Upload response missing file code: {upload_data}")

        _set(
            job_id,
            status="done",
            step="Complete",
            progress=100,
            file_code=file_code,
            watch_url=watch_url,
            source_url=f"{gs.GOODSTREAM_BASE}/{file_code}",
        )
    except Exception as exc:
        logger.exception("Import job %s failed", job_id)
        _set(job_id, status="error", step="Failed", error=str(exc))
    finally:
        pop_serve_token(job_id)
        if dest.exists():
            try:
                dest.unlink()
            except OSError:
                pass
