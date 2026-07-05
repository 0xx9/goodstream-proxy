#!/usr/bin/env python3
"""GoodStream proxy API — view-only player, no embed."""

import base64
import re
import urllib.parse
from functools import lru_cache
from typing import Any

import requests
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, redirect, request, send_file

import goodstream_api as gs
import import_service

load_dotenv()

app = Flask(__name__)

GOODSTREAM_BASE = "https://goodstream.one"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": USER_AGENT, "Referer": GOODSTREAM_BASE + "/"})

FILE_ID_RE = re.compile(r"^[a-zA-Z0-9]+$")
M3U8_RE = re.compile(r'file:\s*"(https://[^"]+\.m3u8[^"]*)"')
TITLE_RE = re.compile(r"<h1[^>]*>([^<]+)</h1>")
POSTER_RE = re.compile(r'image:\s*"(https://[^"]+)"')
DURATION_RE = re.compile(r'duration:\s*"([\d.]+)"')


def parse_file_id(value: str) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    if value.startswith("http"):
        path = urllib.parse.urlparse(value).path.strip("/")
        return path.split("/")[0] if path else None
    return value if FILE_ID_RE.match(value) else None


@lru_cache(maxsize=256)
def fetch_video_meta(file_id: str) -> dict[str, Any]:
    page_url = f"{GOODSTREAM_BASE}/{file_id}"
    resp = SESSION.get(page_url, timeout=30)
    resp.raise_for_status()
    html = resp.text

    m3u8_match = M3U8_RE.search(html)
    if not m3u8_match:
        raise ValueError("Could not find stream URL on GoodStream page")

    title_match = TITLE_RE.search(html)
    poster_match = POSTER_RE.search(html)
    duration_match = DURATION_RE.search(html)

    return {
        "file_id": file_id,
        "source_url": page_url,
        "title": title_match.group(1).strip() if title_match else file_id,
        "poster": poster_match.group(1) if poster_match else None,
        "duration": float(duration_match.group(1)) if duration_match else None,
        "stream_url": m3u8_match.group(1),
    }


def proxy_token(url: str) -> str:
    encoded = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    return encoded


def decode_proxy_token(token: str) -> str:
    padding = "=" * (-len(token) % 4)
    return base64.urlsafe_b64decode(token + padding).decode()


def rewrite_m3u8(content: str, base_url: str) -> str:
    base = urllib.parse.urlparse(base_url)
    base_dir = base_url.rsplit("/", 1)[0] + "/"

    lines: list[str] = []
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            if stripped.startswith("#EXT-X-I-FRAME-STREAM-INF"):
                lines.append(
                    re.sub(
                        r'URI="([^"]+)"',
                        lambda m: f'URI="{to_proxy_url(resolve_url(m.group(1), base_dir))}"',
                        line,
                    )
                )
            else:
                lines.append(line)
            continue

        resolved = resolve_url(stripped, base_dir)
        lines.append(to_proxy_url(resolved))

    return "\n".join(lines) + "\n"


def resolve_url(url: str, base_dir: str) -> str:
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return urllib.parse.urljoin(base_dir, url)


def to_proxy_url(upstream_url: str) -> str:
    return f"/proxy/{proxy_token(upstream_url)}"


def public_base() -> str:
    return gs.public_base_url(request.host_url.rstrip("/"))


@app.route("/")
def index():
    return jsonify(
        {
            "service": "goodstream-proxy",
            "endpoints": {
                "resolve": "/api/resolve?id=<file_id> or ?url=<goodstream_url>",
                "watch": "/watch/<file_id>",
                "proxy": "/proxy/<token>",
                "upload_file": "POST /api/upload (multipart: file, file_title, ...)",
                "upload_url": "POST /api/upload/url (json: url, file_title, ...)",
                "upload_server": "GET /api/upload/server",
                "account_info": "GET /api/account/info",
                "file_info": "GET /api/file/info?file_code=<code>",
                "import_page": "GET /import",
                "import_start": "POST /api/import (json: url)",
                "import_status": "GET /api/import/status/<job_id>",
            },
            "example": {
                "resolve": "/api/resolve?id=nkj6lgm3v7y0",
                "watch": "/watch/nkj6lgm3v7y0",
                "upload": "curl -F 'file=@video.mp4' -F 'file_title=My Video' http://HOST:8765/api/upload",
                "import": "Open http://HOST:8765/import — paste Pornhub URL",
            },
        }
    )


def _upload_extra() -> dict[str, Any]:
    return {
        "file_title": request.form.get("file_title") or request.args.get("file_title"),
        "file_descr": request.form.get("file_descr") or request.args.get("file_descr"),
        "fld_id": request.form.get("fld_id") or request.args.get("fld_id"),
        "cat_id": request.form.get("cat_id") or request.args.get("cat_id"),
        "tags": request.form.get("tags") or request.args.get("tags"),
        "file_public": request.form.get("file_public") or request.args.get("file_public"),
        "file_adult": request.form.get("file_adult") or request.args.get("file_adult"),
    }


def _api_error(exc: Exception, status: int = 400):
    return jsonify({"error": str(exc)}), status


@app.route("/api/account/info")
def api_account_info():
    try:
        return jsonify(gs.account_info())
    except ValueError as exc:
        return _api_error(exc)
    except requests.HTTPError as exc:
        return _api_error(exc, exc.response.status_code)


@app.route("/api/upload/server")
def api_upload_server():
    try:
        server = gs.get_upload_server()
        return jsonify({"status": 200, "result": server})
    except ValueError as exc:
        return _api_error(exc)
    except requests.HTTPError as exc:
        return _api_error(exc, exc.response.status_code)


@app.route("/api/upload", methods=["POST"])
def api_upload():
    uploads = request.files.getlist("file")
    if not uploads:
        return jsonify({"error": "No file provided. Use multipart field 'file'"}), 400

    files = []
    for f in uploads:
        if not f.filename:
            continue
        files.append(("file", (f.filename, f.stream, f.content_type or "application/octet-stream")))
    if not files:
        return jsonify({"error": "No valid files in request"}), 400

    snapshot = request.files.get("snapshot")
    if snapshot and snapshot.filename:
        files.append(
            ("snapshot", (snapshot.filename, snapshot.stream, snapshot.content_type or "image/jpeg"))
        )

    try:
        data = gs.upload_file(files, _upload_extra())
        return jsonify(gs.enrich_upload_response(data, public_base()))
    except ValueError as exc:
        return _api_error(exc)
    except requests.HTTPError as exc:
        body = exc.response.text if exc.response is not None else str(exc)
        return jsonify({"error": body}), exc.response.status_code if exc.response else 502


@app.route("/api/upload/url", methods=["POST"])
def api_upload_url():
    payload = request.get_json(silent=True) or {}
    url = payload.get("url") or request.form.get("url")
    if not url:
        return jsonify({"error": "Provide url in JSON body or form field"}), 400

    extra = {
        "file_title": payload.get("file_title") or request.form.get("file_title"),
        "fld_id": payload.get("fld_id") or request.form.get("fld_id"),
        "cat_id": payload.get("cat_id") or request.form.get("cat_id"),
        "tags": payload.get("tags") or request.form.get("tags"),
        "file_public": payload.get("file_public") or request.form.get("file_public"),
        "file_adult": payload.get("file_adult") or request.form.get("file_adult"),
    }

    try:
        data = gs.upload_url(url, extra)
        return jsonify(gs.enrich_upload_response(data, public_base()))
    except ValueError as exc:
        return _api_error(exc)
    except requests.HTTPError as exc:
        return _api_error(exc, exc.response.status_code)


@app.route("/api/file/info")
def api_file_info():
    file_code = request.args.get("file_code")
    if not file_code:
        return jsonify({"error": "Provide file_code query parameter"}), 400
    try:
        data = gs.file_info(file_code)
        base = public_base()
        for item in data.get("result", []):
            code = item.get("file_code")
            if code:
                item["watch_url"] = f"{base}/watch/{code}"
        return jsonify(data)
    except ValueError as exc:
        return _api_error(exc)
    except requests.HTTPError as exc:
        return _api_error(exc, exc.response.status_code)


@app.route("/import")
def import_page():
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>PH → GoodStream</title>
  <link rel="icon" href="data:,">
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: system-ui, -apple-system, sans-serif;
      background: #0b0b0f;
      color: #e8e8ec;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 1.5rem;
    }
    .card {
      width: 100%;
      max-width: 560px;
      background: #14141c;
      border: 1px solid #2a2a38;
      border-radius: 14px;
      padding: 1.75rem;
      box-shadow: 0 20px 60px rgba(0,0,0,.45);
    }
    h1 { font-size: 1.35rem; margin-bottom: .35rem; }
    p.sub { color: #9a9aad; font-size: .92rem; margin-bottom: 1.25rem; }
    label { display: block; font-size: .85rem; color: #b8b8c8; margin-bottom: .45rem; }
    input[type=url] {
      width: 100%;
      padding: .75rem .9rem;
      border-radius: 8px;
      border: 1px solid #333348;
      background: #0f0f16;
      color: #fff;
      font-size: .95rem;
      margin-bottom: 1rem;
    }
    input[type=url]:focus { outline: 2px solid #5b5bf0; border-color: transparent; }
    button {
      width: 100%;
      padding: .8rem 1rem;
      border: 0;
      border-radius: 8px;
      background: linear-gradient(90deg, #4949e7, #51e3c0);
      color: #fff;
      font-weight: 600;
      font-size: .95rem;
      cursor: pointer;
    }
    button:disabled { opacity: .55; cursor: not-allowed; }
    .status {
      margin-top: 1.25rem;
      padding: 1rem;
      border-radius: 8px;
      background: #0f0f16;
      border: 1px solid #2a2a38;
      font-size: .9rem;
      display: none;
    }
    .status.show { display: block; }
    .step { color: #b8b8c8; margin-bottom: .5rem; }
    .bar {
      height: 6px;
      background: #222230;
      border-radius: 99px;
      overflow: hidden;
      margin: .75rem 0;
    }
    .bar > span {
      display: block;
      height: 100%;
      width: 0;
      background: linear-gradient(90deg, #4949e7, #51e3c0);
      transition: width .3s ease;
    }
    .result a {
      color: #7ee8c7;
      word-break: break-all;
    }
    .error { color: #f87171; }
    .hidden { display: none; }
  </style>
</head>
<body>
  <div class="card">
    <h1>Pornhub → GoodStream</h1>
    <p class="sub">Paste a Pornhub link. We download it, upload to GoodStream, and give you a watch link.</p>
    <form id="form">
      <label for="url">Pornhub URL</label>
      <input id="url" type="url" placeholder="https://www.pornhub.com/view_video.php?viewkey=..." required>
      <button type="submit" id="btn">Download &amp; Upload</button>
    </form>
    <div id="status" class="status">
      <div class="step" id="step">Starting...</div>
      <div class="bar"><span id="bar"></span></div>
      <div id="result" class="result hidden"></div>
      <div id="err" class="error hidden"></div>
    </div>
  </div>
  <script>
    const form = document.getElementById("form");
    const btn = document.getElementById("btn");
    const statusEl = document.getElementById("status");
    const stepEl = document.getElementById("step");
    const barEl = document.getElementById("bar");
    const resultEl = document.getElementById("result");
    const errEl = document.getElementById("err");
    let pollTimer = null;

    function showStatus() {
      statusEl.classList.add("show");
      resultEl.classList.add("hidden");
      errEl.classList.add("hidden");
    }

    async function poll(jobId) {
      const r = await fetch("/api/import/status/" + jobId);
      const data = await r.json();
      stepEl.textContent = data.step || data.status || "...";
      barEl.style.width = (data.progress || 0) + "%";
      if (data.status === "done") {
        clearInterval(pollTimer);
        btn.disabled = false;
        resultEl.classList.remove("hidden");
        resultEl.innerHTML =
          "<strong>Ready</strong><br>" +
          (data.title ? data.title + "<br><br>" : "") +
          '<a href="' + data.watch_url + '" target="_blank" rel="noopener">' + data.watch_url + "</a>";
        return;
      }
      if (data.status === "error") {
        clearInterval(pollTimer);
        btn.disabled = false;
        errEl.classList.remove("hidden");
        errEl.textContent = data.error || "Import failed";
      }
    }

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const url = document.getElementById("url").value.trim();
      if (!url) return;
      btn.disabled = true;
      showStatus();
      stepEl.textContent = "Starting...";
      barEl.style.width = "2%";
      try {
        const r = await fetch("/api/import", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url }),
        });
        const data = await r.json();
        if (!r.ok) throw new Error(data.error || "Request failed");
        pollTimer = setInterval(() => poll(data.job_id), 1500);
        poll(data.job_id);
      } catch (err) {
        btn.disabled = false;
        errEl.classList.remove("hidden");
        errEl.textContent = err.message;
      }
    });
  </script>
</body>
</html>"""
    return Response(html, mimetype="text/html")


@app.route("/api/import", methods=["POST"])
def api_import_start():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or request.form.get("url") or "").strip()
    if not url:
        return jsonify({"error": "Provide url"}), 400
    try:
        job_id = import_service.start_import(url, public_base())
        return jsonify({"job_id": job_id, "status_url": f"/api/import/status/{job_id}"})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/import/status/<job_id>")
def api_import_status(job_id: str):
    job = import_service.get_job(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    return jsonify(job)


@app.route("/api/import/file/<job_id>/<token>")
def api_import_serve_file(job_id: str, token: str):
    """Temporary file host for GoodStream URL-upload (large files)."""
    if import_service.get_serve_token(job_id) != token:
        return jsonify({"error": "Invalid or expired token"}), 403
    path = import_service.TMP_DIR / f"{job_id}.mp4"
    if not path.is_file():
        return jsonify({"error": "File not found"}), 404
    return send_file(path, mimetype="video/mp4", conditional=True)


@app.route("/api/resolve")
def api_resolve():
    file_id = parse_file_id(request.args.get("id") or request.args.get("url", ""))
    if not file_id:
        return jsonify({"error": "Provide id or url query parameter"}), 400

    try:
        meta = fetch_video_meta(file_id)
    except requests.HTTPError as exc:
        return jsonify({"error": f"GoodStream returned {exc.response.status_code}"}), 502
    except Exception as exc:
        return jsonify({"error": str(exc)}), 404

    base = public_base()
    proxied_stream = f"{base}{to_proxy_url(meta['stream_url'])}"

    return jsonify(
        {
            "file_id": meta["file_id"],
            "title": meta["title"],
            "poster": meta["poster"],
            "duration": meta["duration"],
            "source_url": meta["source_url"],
            "stream_url": proxied_stream,
            "watch_url": f"{base}/watch/{meta['file_id']}",
        }
    )


@app.route("/watch/<file_id>")
def watch(file_id: str):
    parsed = parse_file_id(file_id)
    if not parsed:
        return "Invalid file id", 400

    try:
        meta = fetch_video_meta(parsed)
    except Exception as exc:
        return f"Failed to load video: {exc}", 404

    stream_proxy = to_proxy_url(meta["stream_url"])
    poster = meta.get("poster") or ""
    poster_proxy = to_proxy_url(poster) if poster else ""
    poster_attr = f'poster="{poster_proxy}"' if poster_proxy else ""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
  <title>Watch</title>
  <meta name="robots" content="noindex">
  <link rel="icon" href="data:,">
  <script src="https://cdn.jsdelivr.net/npm/hls.js@1.5.7"></script>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body {{
      width: 100%;
      height: 100%;
      overflow: hidden;
      background: #000;
    }}
    video {{
      width: 100vw;
      height: 100vh;
      object-fit: contain;
      background: #000;
    }}
    .error {{
      color: #f87171;
      text-align: center;
      padding: 2rem;
      font-family: system-ui, sans-serif;
    }}
  </style>
</head>
<body>
  <video
    id="video"
    controls
    playsinline
    preload="metadata"
    disablepictureinpicture
    controlslist="nodownload noremoteplayback"
    {poster_attr}
  ></video>
  <script>
    const src = "{stream_proxy}";
    const video = document.getElementById("video");

    function play() {{
      if (typeof Hls !== "undefined" && Hls.isSupported()) {{
        const hls = new Hls({{ enableWorker: true, lowLatencyMode: false }});
        hls.loadSource(src);
        hls.attachMedia(video);
        hls.on(Hls.Events.MANIFEST_PARSED, () => video.play().catch(() => {{}}));
        hls.on(Hls.Events.ERROR, (_, data) => {{
          if (data.fatal) {{
            document.body.innerHTML =
              '<p class="error">Playback error: ' + data.type + "</p>";
          }}
        }});
        return;
      }}
      if (video.canPlayType("application/vnd.apple.mpegurl")) {{
        video.src = src;
        video.addEventListener("loadedmetadata", () => video.play().catch(() => {{}}));
        return;
      }}
      document.body.innerHTML = '<p class="error">HLS not supported.</p>';
    }}

    play();
  </script>
</body>
</html>"""

    resp = Response(html, mimetype="text/html")
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'none'; "
        "script-src 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'unsafe-inline'; "
        "connect-src 'self'; "
        "media-src 'self' blob:; "
        "img-src 'self'; "
        "worker-src blob:; "
        "frame-ancestors 'none'"
    )
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@app.route("/proxy/<token>")
def proxy_stream(token: str):
    try:
        upstream = decode_proxy_token(token)
    except Exception:
        return "Invalid proxy token", 400

    if not upstream.startswith("https://"):
        return "Invalid upstream URL", 400

    headers = {"Referer": GOODSTREAM_BASE + "/", "User-Agent": USER_AGENT}
    range_header = request.headers.get("Range")
    if range_header:
        headers["Range"] = range_header

    try:
        upstream_resp = SESSION.get(
            upstream,
            headers=headers,
            timeout=(15, 120),
            stream=False,
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        return jsonify({"error": str(exc)}), 502

    content_type = upstream_resp.headers.get("Content-Type", "application/octet-stream")
    is_playlist = "mpegurl" in content_type or upstream.endswith(".m3u8")

    if is_playlist:
        body = upstream_resp.text
        body = rewrite_m3u8(body, upstream)
        resp = Response(body, status=upstream_resp.status_code, mimetype=content_type)
    else:
        resp = Response(
            upstream_resp.content,
            status=upstream_resp.status_code,
            mimetype=content_type,
        )

    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Cache-Control"] = upstream_resp.headers.get("Cache-Control", "no-cache")

    for header in ("Content-Length", "Content-Range", "Accept-Ranges"):
        if header in upstream_resp.headers:
            resp.headers[header] = upstream_resp.headers[header]

    return resp


@app.route("/favicon.ico")
def favicon():
    return Response(status=204)


@app.route("/go")
def go():
    """Shortcut: /go?url=https://goodstream.one/xxx -> watch page."""
    file_id = parse_file_id(request.args.get("url", ""))
    if not file_id:
        return jsonify({"error": "Provide url query parameter"}), 400
    return redirect(f"/watch/{file_id}", code=302)


def _esc(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8765, debug=True, use_reloader=False)
