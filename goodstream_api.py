"""GoodStream API client."""

import os
from typing import Any

import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

load_dotenv()

GOODSTREAM_BASE = "https://goodstream.one"
API_KEY = os.environ.get("GOODSTREAM_API_KEY", "")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")

SESSION = requests.Session()
SESSION.headers.update(
    {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
    }
)
retry = Retry(total=3, backoff_factor=2, status_forcelist=[502, 503, 504])
SESSION.mount("https://", HTTPAdapter(max_retries=retry))
SESSION.mount("http://", HTTPAdapter(max_retries=retry))


def public_base_url(fallback: str) -> str:
    return PUBLIC_BASE_URL or fallback


def require_key() -> str:
    if not API_KEY:
        raise ValueError("GOODSTREAM_API_KEY is not set")
    return API_KEY


def gs_get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    key = require_key()
    query = {"key": key, **(params or {})}
    resp = SESSION.get(f"{GOODSTREAM_BASE}{path}", params=query, timeout=60)
    resp.raise_for_status()
    return resp.json()


def get_upload_server() -> str:
    data = gs_get("/api/upload/server")
    return data["result"]


def upload_file(
    files: list[tuple[str, tuple[str, Any, str | None]]],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    key = require_key()
    upload_url = get_upload_server()
    form: dict[str, Any] = {"key": key}
    if extra:
        form.update({k: v for k, v in extra.items() if v is not None and v != ""})
    resp = SESSION.post(upload_url, data=form, files=files, timeout=(30, 7200))
    resp.raise_for_status()
    return resp.json()


def upload_url(url: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {"url": url}
    if extra:
        params.update({k: v for k, v in extra.items() if v is not None and v != ""})
    return gs_get("/api/upload/url", params)


def account_info() -> dict[str, Any]:
    return gs_get("/api/account/info")


def file_info(file_code: str) -> dict[str, Any]:
    return gs_get("/api/file/info", {"file_code": file_code})


def url_uploads(file_code: str | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if file_code:
        params["file_code"] = file_code
    return gs_get("/api/file/url_uploads", params)


def wait_url_upload(file_code: str, timeout: int = 3600, poll: int = 10) -> None:
    """Wait until GoodStream finishes fetching a URL upload."""
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        data = url_uploads(file_code)
        for item in data.get("result") or []:
            if item.get("file_code") != file_code:
                continue
            status = (item.get("status") or "").upper()
            progress = item.get("progress", 0)
            if status in ("FINISHED", "OK", "DONE", "COMPLETED"):
                return
            if status in ("ERROR", "FAILED"):
                raise RuntimeError(f"GoodStream URL upload failed: {item}")
        # file may already be ready
        try:
            info = file_info(file_code)
            for item in info.get("result") or []:
                if item.get("file_code") == file_code and item.get("canplay"):
                    return
        except Exception:
            pass
        time.sleep(poll)
    raise RuntimeError("Timed out waiting for GoodStream to fetch the file")


def enrich_upload_response(data: dict[str, Any], base_url: str) -> dict[str, Any]:
    """Add local watch URLs to upload response."""
    if "files" in data:
        for item in data["files"]:
            code = item.get("filecode")
            if code:
                item["source_url"] = f"{GOODSTREAM_BASE}/{code}"
                item["watch_url"] = f"{base_url}/watch/{code}"
    result = data.get("result")
    if isinstance(result, dict) and result.get("filecode"):
        code = result["filecode"]
        result["source_url"] = f"{GOODSTREAM_BASE}/{code}"
        result["watch_url"] = f"{base_url}/watch/{code}"
    return data
