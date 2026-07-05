# goodstream-proxy

Flask API that sits in front of [GoodStream](https://goodstream.one) — proxy HLS streams, host a clean watch page, upload files, and import from Pornhub.

## What it does

- **Watch** — `/watch/<file_id>` plays GoodStream videos through your server (no embed, no download button)
- **Stream proxy** — rewrites m3u8 playlists so segments go through `/proxy/<token>`
- **Upload** — push files or URLs to GoodStream via their API
- **Import** — paste a Pornhub link at `/import`, it downloads + uploads in the background

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
python main.py
```

Runs on port **8765** by default.

## Config

| Variable | Notes |
|----------|-------|
| `GOODSTREAM_API_KEY` | Your GoodStream API key |
| `PUBLIC_BASE_URL` | Public URL of this server (used in watch/import links) |

## Endpoints

| Route | Description |
|-------|-------------|
| `GET /` | API index |
| `GET /api/resolve?id=<code>` | Resolve file metadata + proxied stream URL |
| `GET /watch/<file_id>` | Full-page HLS player |
| `GET /proxy/<token>` | Stream segment proxy |
| `POST /api/upload` | Upload file to GoodStream |
| `POST /api/upload/url` | Upload by URL |
| `GET /import` | Pornhub import web UI |
| `POST /api/import` | Start import job |
| `GET /api/import/status/<job_id>` | Job progress |

## Examples

```bash
# Resolve a video
curl "http://localhost:8765/api/resolve?id=nkj6lgm3v7y0"

# Upload a file
curl -F "file=@video.mp4" -F "file_title=My Video" http://localhost:8765/api/upload

# Shortcut to watch page
http://localhost:8765/go?url=https://goodstream.one/nkj6lgm3v7y0
```

## Import flow

1. Open `/import`
2. Paste Pornhub URL
3. Server downloads with yt-dlp (flashvars HLS fallback if needed)
4. Uploads to GoodStream — direct for small files, URL-pull for files over 50MB
5. Returns a local `/watch/<code>` link

## PM2

```bash
pm2 start main.py --name goodstream-proxy --interpreter python3
```

Temp downloads go to `tmp/` (gitignored).
