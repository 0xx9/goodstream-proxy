"""Pornhub video downloader (yt-dlp + flashvars HLS fallback)."""

from __future__ import annotations

import json
import logging
import re
import shutil
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import yt_dlp

logger = logging.getLogger(__name__)

PH_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
PH_HOST_RE = re.compile(r"pornhub(?:premium)?\.com", re.I)


def is_pornhub_url(url: str) -> bool:
    return bool(url and PH_HOST_RE.search(url))


def _ydl_extras() -> dict:
    return {
        "noplaylist": True,
        "nocheckcertificate": True,
        "retries": 5,
        "fragment_retries": 5,
        "skip_unavailable_fragments": True,
        "socket_timeout": 90,
        "user_agent": PH_UA,
        "concurrent_fragment_downloads": 4,
        "http_chunk_size": 10 * 1024 * 1024,
        "http_headers": {
            "Referer": "https://www.pornhub.com/",
            "Origin": "https://www.pornhub.com",
        },
    }


def _viewkey(url: str) -> str:
    try:
        parsed = urllib.parse.urlparse(url)
        qs = dict(urllib.parse.parse_qsl(parsed.query))
        if qs.get("viewkey"):
            return qs["viewkey"]
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("video", "embed"):
            return parts[1]
    except Exception:
        pass
    return ""


def _fetch_page_html(url: str) -> str:
    headers = {
        "User-Agent": PH_UA,
        "Referer": "https://www.pornhub.com/",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    targets = [url]
    vk = _viewkey(url)
    if vk:
        targets.append(f"https://www.pornhub.com/embed/{vk}")
    last_err = ""
    for target in targets:
        try:
            req = urllib.request.Request(target, headers=headers)
            with urllib.request.urlopen(req, timeout=35) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            if html and "flashvars_" in html:
                return html
        except Exception as exc:
            last_err = str(exc)
    raise RuntimeError(last_err or "Empty page response from Pornhub")


def _hls_from_html(html: str) -> list[tuple[int, str, str]]:
    match = re.search(
        r"var\s+flashvars_\d+\s*=\s*(\{.+?\});\s*(?:\n|</script)",
        html,
        re.DOTALL,
    )
    if not match:
        raise RuntimeError("Could not find flashvars on page")
    fv = json.loads(match.group(1))
    thumb = fv.get("image_url") or ""
    streams: list[tuple[int, str]] = []
    for item in fv.get("mediaDefinitions") or []:
        video_url = (item.get("videoUrl") or "").strip()
        if not video_url or item.get("format") != "hls":
            continue
        video_url = re.sub(
            r"https?://[a-z0-9-]+\.phncdn\.com/",
            "https://ev-h.phncdn.com/",
            video_url,
        )
        try:
            height = int(item.get("height") or 0)
        except (TypeError, ValueError):
            height = 0
        if height > 0:
            streams.append((height, video_url))
    if not streams:
        raise RuntimeError("No HLS streams found on page")
    streams.sort(reverse=True)
    return [(q, u, thumb) for q, u in streams]


def _download_hls(stream_url: str, dest: Path) -> None:
    if dest.exists():
        dest.unlink()
    tmp = dest.parent / f"_hls_{uuid.uuid4().hex[:8]}"
    tmp.mkdir(parents=True, exist_ok=True)
    opts = {
        **_ydl_extras(),
        "outtmpl": str(tmp / "video.%(ext)s"),
        "merge_output_format": "mp4",
        "quiet": True,
        "no_warnings": True,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([stream_url])
        files = [p for p in tmp.iterdir() if p.is_file()]
        if not files:
            raise RuntimeError("HLS download produced no file")
        chosen = max(files, key=lambda p: p.stat().st_size)
        if chosen.stat().st_size < 10_000:
            raise RuntimeError("Downloaded file too small")
        shutil.move(str(chosen), str(dest))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _download_flashvars(url: str, dest: Path) -> dict:
    html = _fetch_page_html(url)
    streams = _hls_from_html(html)
    last_err = ""
    for _q, stream_url, thumb in streams:
        try:
            if dest.exists():
                dest.unlink()
            _download_hls(stream_url, dest)
            return {
                "success": True,
                "title": "video",
                "thumbnail": thumb,
                "file_path": str(dest),
                "file_size": dest.stat().st_size,
            }
        except Exception as exc:
            last_err = str(exc)
            logger.warning("HLS attempt failed quality=%s: %s", _q, last_err[:200])
    return {"success": False, "error_message": last_err or "All HLS streams failed"}


def download_pornhub(url: str, dest: str | Path) -> dict:
    """Download a Pornhub video to dest mp4 path."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    job_temp = dest.parent / f"_ph_{uuid.uuid4().hex[:8]}"
    job_temp.mkdir(parents=True, exist_ok=True)
    opts = {
        **_ydl_extras(),
        "outtmpl": str(job_temp / "%(id)s_%(title).80s.%(ext)s"),
        "merge_output_format": "mp4",
        "restrictfilenames": True,
        "quiet": True,
        "no_warnings": True,
    }
    ytdlp_err = ""
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
        if info:
            files = [p for p in job_temp.iterdir() if p.is_file()]
            if files:
                mp4s = [p for p in files if p.suffix.lower() == ".mp4"]
                chosen = max(mp4s or files, key=lambda p: p.stat().st_size)
                if dest.exists():
                    dest.unlink()
                shutil.move(str(chosen), str(dest))
                return {
                    "success": True,
                    "title": info.get("title") or "video",
                    "thumbnail": info.get("thumbnail") or "",
                    "file_path": str(dest),
                    "file_size": dest.stat().st_size,
                }
    except yt_dlp.utils.DownloadError as exc:
        ytdlp_err = str(exc)
    except Exception as exc:
        ytdlp_err = str(exc)
    finally:
        shutil.rmtree(job_temp, ignore_errors=True)

    logger.info("Using flashvars fallback for %s (%s)", url, ytdlp_err[:120])
    return _download_flashvars(url, dest)
