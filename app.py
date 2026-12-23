#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fanqie Novel one-click downloader: FastAPI backend service.

Endpoints:
    POST /api/parse                    Parse a share link/text -> book metadata
    GET  /api/download/progress        SSE download progress (the first subscriber starts the background download thread)
    GET  /api/download/file/{name}     Download the exported TXT file
    GET  /api/health                   Health check
    GET  /                             Serve static/index.html
    GET  /static/*                     Static assets

Run:
    python app.py
    Listens on 127.0.0.1:8000 by default; override with the PORT environment variable. Set FANQIE_NO_BROWSER=1 to stop it from opening the browser automatically.
"""

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Dict

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# Base paths (all relative to the directory containing app.py, so it starts correctly from any working directory)
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

STATIC_DIR = BASE_DIR / "static"
DOWNLOAD_DIR = BASE_DIR / "downloads"
INDEX_FILE = STATIC_DIR / "index.html"
READER_FILE = STATIC_DIR / "reader.html"

VERSION = "1.1.0"
REPO_URL = "https://github.com/dtvtkien/fanqie-novel-downloader"
REPO_ISSUES_URL = REPO_URL + "/issues"
HOST = "127.0.0.1"
DEFAULT_PORT = 8000
# Serve everything under a path prefix (e.g. /novel) when a reverse proxy such as a
# MeOS hub mount forwards that path unchanged. The pages use relative URLs.
_base = os.environ.get("FANQIE_BASE_PATH", "").strip().strip("/")
BASE_PATH = "/" + _base if _base else ""

SSE_POLL_SECONDS = 0.4      # Interval for SSE polling of the shared job state
SSE_HEARTBEAT_SECONDS = 15.0  # Interval for heartbeat comments when there are no updates
TERMINAL_STATUSES = {"done", "error"}
BOOK_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
CRAWLER_TIMEOUT = 20
CRAWLER_RETRIES = 3


def _env_float(name: str, default: float) -> float:
    """Read a float environment variable; fall back to the default on invalid values."""
    try:
        raw = os.environ.get(name, "")
        return float(raw) if str(raw).strip() else default
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    """Read an int environment variable; fall back to the default on invalid values."""
    try:
        raw = os.environ.get(name, "")
        return int(str(raw).strip()) if str(raw).strip() else default
    except (TypeError, ValueError):
        return default


# APP content channel (can download the full book): set FANQIE_NO_APP_API=1 to force the web channel
APP_API_ENABLED = (os.environ.get("FANQIE_NO_APP_API", "").strip().lower()
                   not in {"1", "true", "yes", "on"})
# Minimum interval (seconds) between two consecutive chapter batches; too low and the Fanqie gateway rate-limits
APP_API_INTERVAL = _env_float("FANQIE_APP_INTERVAL", 6.0)


# Overall timeout guard for /api/parse (the crawler itself uses 20s x 3 retries; this leaves some margin)
# Default 40s, slightly below the frontend fetch timeout of 45s, so the frontend receives the backend's timeout message.
PARSE_TIMEOUT_SECONDS = max(10.0, _env_float("FANQIE_PARSE_TIMEOUT", 40.0))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("fanqie.app")

# ---------------------------------------------------------------------------
# Core module import (parser + crawler)
# core/ is provided by the core module; import errors are caught here so users never see a raw traceback.
# ---------------------------------------------------------------------------
CORE_READY = False
CORE_LOAD_ERROR = ""

try:
    from core.parser import ParseError, resolve_book_id
    from core.crawler import CrawlerError, FanqieCrawler
    from core.translator import TranslateError, Translator, default_workers

    CORE_READY = True
except Exception as _core_exc:  # Only triggers when core is missing or dependencies are not installed
    CORE_LOAD_ERROR = f"Failed to load core module: {_core_exc}"
    print("=" * 62, file=sys.stderr)
    print("  [ERROR] Failed to load core modules (core/parser.py, core/crawler.py).", file=sys.stderr)
    print(f"  Reason: {_core_exc}", file=sys.stderr)
    print("  Make sure the core/ directory is complete and you have run pip install -r requirements.txt.", file=sys.stderr)
    print("=" * 62, file=sys.stderr)

    class _CoreUnavailableError(Exception):
        """Placeholder exception used when the core module is unavailable."""

    ParseError = _CoreUnavailableError  # type: ignore[assignment,misc]
    CrawlerError = _CoreUnavailableError  # type: ignore[assignment,misc]

    def resolve_book_id(text: str) -> str:  # type: ignore[misc]
        raise _CoreUnavailableError(CORE_LOAD_ERROR)

    class FanqieCrawler:  # type: ignore[no-redef]
        """Placeholder class used when the core module is unavailable; raises on construction."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise _CoreUnavailableError(CORE_LOAD_ERROR)

    TranslateError = _CoreUnavailableError  # type: ignore[assignment,misc]

    def default_workers() -> int:  # type: ignore[misc]
        return 3

    class Translator:  # type: ignore[no-redef]
        """Placeholder class used when the core module is unavailable."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __getattr__(self, name: str) -> Any:
            def _fail(*args: Any, **kwargs: Any) -> Any:
                raise _CoreUnavailableError(CORE_LOAD_ERROR)
            return _fail


# ---------------------------------------------------------------------------
# Download job state (one job per book_id globally, shared by multiple SSE subscribers)
# ---------------------------------------------------------------------------
JOBS: Dict[str, Dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()


def _now() -> float:
    return time.time()


def _new_job(book_id: str) -> Dict[str, Any]:
    """Create an initial job state."""
    return {
        "book_id": book_id,
        "status": "start",
        "current": 0,
        "total": 0,
        "title": "",
        "chapter_title": "",
        "percent": 0,
        "filename": None,
        "failed": 0,
        "message": "Starting download",
        "seq": 0,
        "events": [],  # History of progress snapshots, so every chapter update can be pushed to subscribers
        "created_at": _now(),
        "updated_at": _now(),
    }


def _safe_int(value: Any, default: int = 0) -> int:
    """Safely convert any value to int."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _update_job(book_id: str, **fields: Any) -> None:
    """Update job state in a thread-safe way; late non-terminal updates after a terminal state are ignored."""
    with JOBS_LOCK:
        job = JOBS.get(book_id)
        if job is None:
            return

        incoming_status = fields.get("status")
        if job["status"] in TERMINAL_STATUSES and incoming_status not in TERMINAL_STATUSES:
            return

        job.update(fields)
        job["current"] = max(0, _safe_int(job.get("current"), 0))
        job["total"] = max(0, _safe_int(job.get("total"), 0))
        job["failed"] = max(0, _safe_int(job.get("failed"), 0))

        if job["status"] == "done":
            job["percent"] = 100
        elif job["total"] > 0:
            job["percent"] = max(
                0, min(100, int(round(job["current"] * 100.0 / job["total"])))
            )
        else:
            job["percent"] = 0

        job["seq"] = _safe_int(job.get("seq"), 0) + 1
        job["updated_at"] = _now()
        # Record this state snapshot: SSE subscribers push events one by one by index, so the 0.4s polling cannot swallow fast chapters
        events = job.get("events")
        if not isinstance(events, list):
            events = job["events"] = []
        events.append(_public_job_payload(job))


def _public_job_payload(job: Dict[str, Any]) -> Dict[str, Any]:
    """Build the JSON pushed to the frontend (fields match the frontend contract)."""
    return {
        "book_id": job.get("book_id", ""),
        "status": job.get("status", "error"),
        "current": _safe_int(job.get("current"), 0),
        "total": _safe_int(job.get("total"), 0),
        "title": job.get("title") or "",
        "chapter_title": job.get("chapter_title") or "",
        "percent": _safe_int(job.get("percent"), 0),
        "filename": job.get("filename"),
        "failed": _safe_int(job.get("failed"), 0),
        "message": job.get("message") or "",
    }


def _sse_pack(payload: Dict[str, Any]) -> str:
    """Serialize as an SSE data frame."""
    return "data: " + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n\n"


def _error_payload(book_id: str, message: str) -> Dict[str, Any]:
    payload = _public_job_payload(_new_job(book_id))
    payload["status"] = "error"
    payload["message"] = message
    return payload


def _friendly_error(exc: BaseException, fallback: str) -> str:
    """Turn an exception into a user-facing message; crawler exceptions usually already carry a readable message."""
    text = str(exc).strip()
    if isinstance(exc, CrawlerError) and text:
        return text
    if text:
        return f"{fallback}: {text}"
    return fallback


# ---------------------------------------------------------------------------
# Download thread
# ---------------------------------------------------------------------------
def _build_crawler() -> Any:
    return FanqieCrawler(timeout=CRAWLER_TIMEOUT, retries=CRAWLER_RETRIES,
                         use_app_api=APP_API_ENABLED,
                         app_api_interval=APP_API_INTERVAL)


def _download_worker(job_key: str, book_id: str, start: int = 0, end: int = 0) -> None:
    """Background download thread: calls crawler.download_book and updates the shared job state in real time."""
    try:
        _update_job(job_key, status="downloading", message="Fetching chapter list...")

        try:
            crawler = _build_crawler()
        except Exception as exc:
            _update_job(job_key, status="error", message=_friendly_error(exc, "Failed to initialize downloader"))
            return

        def on_progress(current: int, total: int, title: str) -> None:
            cur = max(0, _safe_int(current, 0))
            tot = max(0, _safe_int(total, 0))
            chapter_title = str(title or "").strip()
            if cur <= 0:
                message = chapter_title or "Preparing download..."
            else:
                message = f"Downloading: chapter {cur}/{tot}"
                if chapter_title:
                    message = f"Downloading: chapter {cur}/{tot} - {chapter_title}"
            _update_job(
                book_id,
                status="downloading",
                current=cur,
                total=tot,
                title=chapter_title,
                chapter_title=chapter_title,
                message=message,
            )

        try:
            result = crawler.download_book(
                book_id,
                progress_callback=on_progress,
                output_dir=str(DOWNLOAD_DIR),
                start_chapter=start or None,
                end_chapter=end or None,
            )
        except CrawlerError as exc:
            logger.warning("Download failed (book_id=%s): %s", book_id, exc)
            _update_job(job_key, status="error", message=_friendly_error(exc, "Download failed, please try again later"))
            return
        except Exception as exc:
            logger.exception("Download error (book_id=%s)", book_id)
            _update_job(job_key, status="error", message=_friendly_error(exc, "Download hit an error, please try again later"))
            return

        if not isinstance(result, dict):
            _update_job(job_key, status="error", message="Downloader returned an invalid result, please retry")
            return

        failed = max(0, _safe_int(result.get("failed"), 0))
        if not result.get("success"):
            message = str(result.get("message") or "").strip() or "Download failed, please try again later"
            _update_job(job_key, status="error", failed=failed, message=message)
            return

        filename = Path(str(result.get("filename") or "").strip()).name
        path_value = result.get("path")
        source_path = Path(str(path_value)) if path_value else None
        # Defensive handling: if the core module writes the file to another directory (or returns a filename with a path),
        # copy/normalize it into downloads/ so /api/download/file can always serve it.
        try:
            if source_path is not None and source_path.is_file():
                if source_path.parent.resolve() != DOWNLOAD_DIR.resolve():
                    target_path = DOWNLOAD_DIR / (filename or source_path.name)
                    if not target_path.exists():
                        shutil.copyfile(str(source_path), str(target_path))
                    filename = target_path.name
                elif not filename:
                    filename = source_path.name
        except OSError as copy_exc:
            logger.warning("Failed to copy downloaded file into the download directory: %s", copy_exc)

        if not filename:
            _update_job(job_key, status="error", message="Download finished but no filename was returned, please retry")
            return
        if not (DOWNLOAD_DIR / filename).is_file():
            _update_job(job_key, status="error", message="Download finished but the file was not found in the download directory, please retry")
            return

        total = _safe_int(result.get("total"), 0)
        downloaded = _safe_int(result.get("downloaded"), total)
        book_title = str(result.get("title") or "").strip()
        message = str(result.get("message") or "").strip() or f"Download complete: {downloaded} chapters"

        fields: Dict[str, Any] = {
            "status": "done",
            "current": downloaded,
            "total": total,
            "filename": filename,
            "failed": failed,
            "message": message,
        }
        if book_title:
            fields["title"] = book_title
        _update_job(job_key, **fields)
    except Exception as exc:  # Last resort: the thread must never die silently
        logger.exception("Download thread exited with an error (book_id=%s)", book_id)
        _update_job(job_key, status="error", message=_friendly_error(exc, "Download thread exited with an error"))


def _ensure_job(job_key: str, book_id: str, start: int = 0, end: int = 0) -> None:
    """Ensure there is exactly one job per book_id; the first call starts the background download thread.

    Semantics:
    * Job running   -> subscribe only, no duplicate download;
    * Job finished  -> replay the result directly, do not rerun;
    * Job failed    -> reset the job and rerun (the frontend "Retry download" just
      re-subscribes to the same book_id, so retry after failure must work).
    """
    with JOBS_LOCK:
        existing = JOBS.get(job_key)
        if existing is not None and existing.get("status") not in TERMINAL_STATUSES:
            return  # Already running: subscribe only
        if existing is not None and existing.get("status") == "done":
            # A fully successful job is replayed directly; if some chapters failed (App-only /
            # risk-control interruption / member chapters), re-subscribing triggers a retry so the user need not restart the service.
            if _safe_int(existing.get("failed"), 0) == 0:
                return
        job = _new_job(job_key)
        if not CORE_READY:
            job["status"] = "error"
            job["message"] = CORE_LOAD_ERROR or "Core module unavailable, cannot download"
            job["seq"] = 1
            job["updated_at"] = _now()
            JOBS[job_key] = job
            return
        JOBS[job_key] = job

    thread = threading.Thread(
        target=_download_worker,
        args=(job_key, book_id, start, end),
        name=f"fanqie-download-{book_id}",
        daemon=True,
    )
    try:
        thread.start()
    except Exception as exc:
        logger.exception("Failed to start download thread (book_id=%s)", book_id)
        _update_job(job_key, status="error", message=_friendly_error(exc, "Failed to start download thread"))


# ---------------------------------------------------------------------------
# Timeout guard: run a blocking call in a daemon thread and stop waiting on timeout
# ---------------------------------------------------------------------------
class UpstreamTimeout(Exception):
    """Upstream request timed out."""


def _run_with_timeout(func: Any, timeout_seconds: float) -> Any:
    box: Dict[str, Any] = {}
    done = threading.Event()

    def _runner() -> None:
        try:
            box["value"] = func()
        except BaseException as exc:  # noqa: BLE001 - re-raised to the caller as is
            box["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=_runner, name="fanqie-parse", daemon=True)
    thread.start()
    if not done.wait(timeout_seconds):
        raise UpstreamTimeout("Upstream request timed out")
    if "error" in box:
        raise box["error"]
    return box.get("value")


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
class ParseRequest(BaseModel):
    url: str


app = FastAPI(
    title="Fanqie Novel One-Click Downloader",
    description="Fanqie novel parsing / full-book download / TXT export",
    version=VERSION,
)

# The UI is served from this same server, so no CORS is needed. Without CORS
# headers, other websites open in the browser cannot read this API, and the
# Host check blocks DNS-rebinding tricks against 127.0.0.1.
# Extra host names to accept, e.g. the machine's Tailscale name when Tailscale Serve
# forwards to this port: FANQIE_ALLOWED_HOSTS=board.example.ts.net (comma-separated).
_extra_hosts = [h.strip() for h in os.environ.get("FANQIE_ALLOWED_HOSTS", "").split(",") if h.strip()]
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", *_extra_hosts])


UI_HEADER = "x-fanqie-ui"


def _from_our_ui(request: Request) -> bool:
    """True when the request carries the header our page sends.

    A custom header forces a CORS preflight, which this server never approves,
    so other websites cannot trigger actions that cost Claude usage.
    """
    return request.headers.get(UI_HEADER) == "1"

# Download directory (created at import time so the endpoints are always usable)
try:
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
except OSError as _mkdir_exc:
    print(f"[WARNING] Cannot create download directory {DOWNLOAD_DIR}: {_mkdir_exc}", file=sys.stderr)

# Static assets directory (mounted only if it exists)
if STATIC_DIR.is_dir():
    try:
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    except Exception as _mount_exc:  # pragma: no cover
        logger.warning("Failed to mount static directory: %s", _mount_exc)

_MISSING_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Fanqie Novel One-Click Downloader</title></head>
<body style="margin:0;padding:48px;background:#0a0a0f;color:#e5e7eb;font-family:system-ui,-apple-system,'Segoe UI',sans-serif;">
  <h2 style="margin:0 0 12px;">🍅 Fanqie Novel One-Click Downloader</h2>
  <p style="color:#9ca3af;">The frontend page <code style="color:#f97316;">static/index.html</code> is not ready yet.</p>
  <p style="color:#9ca3af;">The backend API is available: <a style="color:#f97316;" href="/api/health">/api/health</a></p>
</body>
</html>"""

_METADATA_DEFAULT_KEYS = (
    "title",
    "author",
    "score",
    "cover_url",
    "intro",
    "word_count",
    "chapter_count",
    "serial_status",
    "available_chapters",
    "pc_available",
)


def _fill_metadata_defaults(metadata: Dict[str, Any]) -> None:
    """Fill in fields that may be missing, so the frontend does not hit errors when rendering."""
    for key in _METADATA_DEFAULT_KEYS:
        if key not in metadata:
            metadata[key] = 0 if key in ("word_count", "chapter_count", "available_chapters") else ""
    if "pc_available" not in metadata:
        metadata["pc_available"] = False
    if "chapter_titles" not in metadata:
        metadata["chapter_titles"] = []


# ------------------------------- Health check -------------------------------
@app.get("/api/health")
def api_health() -> Dict[str, Any]:
    return {"ok": True, "version": VERSION, "core_ready": CORE_READY}


# ------------------------------- Parse book -------------------------------
@app.post("/api/parse")
def api_parse(payload: ParseRequest) -> Any:
    """Parse share text/link and return book metadata. Expected errors always return HTTP 200 + an error message."""
    if not CORE_READY:
        return JSONResponse(
            status_code=200,
            content={"success": False, "error": CORE_LOAD_ERROR or "Core module not ready, cannot parse book"},
        )

    raw = str(payload.url or "").strip()
    if not raw:
        return {"success": False, "error": "Please enter a Fanqie novel link or book ID"}
    if len(raw) > 4000:
        return {"success": False, "error": "Input is too long, please check and retry"}

    try:
        book_id = str(resolve_book_id(raw) or "").strip()
    except ParseError as exc:
        message = str(exc).strip() or "Unrecognized Fanqie novel link, please check and retry"
        return {"success": False, "error": message}
    except Exception as exc:
        logger.exception("Error parsing link")
        return {"success": False, "error": _friendly_error(exc, "Failed to parse link, please check that it is valid")}

    if not book_id:
        return {"success": False, "error": "Could not identify the book ID, please check the link"}
    if not BOOK_ID_RE.match(book_id):
        return {"success": False, "error": "The identified book ID has an invalid format, please check the link"}

    try:
        metadata = _run_with_timeout(
            lambda: _build_crawler().fetch_metadata(book_id),
            PARSE_TIMEOUT_SECONDS,
        )
    except UpstreamTimeout:
        return {"success": False, "error": "Fetching book info timed out, please try again later"}
    except CrawlerError as exc:
        return {"success": False, "error": str(exc).strip() or "Failed to fetch book info, please try again later"}
    except Exception as exc:
        logger.exception("Error fetching book info (book_id=%s)", book_id)
        return {"success": False, "error": _friendly_error(exc, "Failed to fetch book info, please try again later")}

    if not isinstance(metadata, dict):
        return {"success": False, "error": "Book info has an unexpected format, please try again later"}

    metadata = dict(metadata)
    metadata["book_id"] = metadata.get("book_id") or book_id
    _fill_metadata_defaults(metadata)
    return {"success": True, "data": metadata}


# ------------------------------- Download progress SSE -------------------------------
@app.get("/api/download/progress")
async def api_download_progress(
    request: Request,
    book_id: str = Query(default="", description="Book ID"),
    start: int = Query(default=0, ge=0, description="First chapter (1-based); 0 = from the start"),
    end: int = Query(default=0, ge=0, description="Last chapter (inclusive); 0 = to the end"),
) -> Any:
    """SSE progress stream. The first subscriber for a given book_id starts the single background download thread."""
    book_id = str(book_id or "").strip()
    if not book_id:
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": "Missing book_id parameter"},
        )
    if not BOOK_ID_RE.match(book_id):
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": "book_id has an invalid format"},
        )

    if start and end and start > end:
        return JSONResponse(status_code=400,
                            content={"success": False, "error": "The first chapter must not be after the last one"})
    # One job per book and chapter range.
    job_key = book_id if not (start or end) else f"{book_id}@{start or 1}-{end or 'end'}"

    try:
        _ensure_job(job_key, book_id, start, end)
    except Exception as exc:  # pragma: no cover - last-resort fallback
        logger.exception("Failed to create download job (book_id=%s)", book_id)
        return JSONResponse(
            status_code=200,
            content={"success": False, "error": _friendly_error(exc, "Failed to create download job")},
        )

    headers = {
        "Cache-Control": "no-cache, no-transform",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return StreamingResponse(
        _sse_stream(request, job_key),
        media_type="text/event-stream",
        headers=headers,
    )


async def _sse_stream(request: Request, book_id: str):
    """Event sequence: start -> downloading* -> done/error; the connection closes when it ends.

    Each subscriber pushes events one by one by event-log index, so every progress_callback is delivered
    and fast chapters are never merged away by the 0.4s polling interval.
    """
    try:
        with JOBS_LOCK:
            job = JOBS.get(book_id)
            snapshot = _public_job_payload(job) if job is not None else None

        if snapshot is None:
            yield _sse_pack(_error_payload(book_id, "Download job does not exist"))
            return

        # Job already finished: replay the final state immediately, then close
        if snapshot["status"] in TERMINAL_STATUSES:
            yield _sse_pack(snapshot)
            return

        # Make sure the frontend always receives the start event first
        start_payload = _public_job_payload(_new_job(book_id))
        start_payload["status"] = "start"
        start_payload["message"] = "Starting download"
        yield _sse_pack(start_payload)

        next_index = 0
        last_emit = time.monotonic()

        while True:
            if await request.is_disconnected():
                return

            with JOBS_LOCK:
                job = JOBS.get(book_id)
                if job is None:
                    yield _sse_pack(_error_payload(book_id, "Download job was lost, please retry"))
                    return
                events = job.get("events")
                if not isinstance(events, list):
                    events = []
                pending = [dict(item) for item in events[next_index:]]
                next_index = len(events)
                latest = _public_job_payload(job)

            if pending:
                for item in pending:
                    yield _sse_pack(item)
                last_emit = time.monotonic()
                if latest["status"] in TERMINAL_STATUSES:
                    return
            else:
                now = time.monotonic()
                if now - last_emit >= SSE_HEARTBEAT_SECONDS:
                    last_emit = now
                    yield ": ping\n\n"

            await asyncio.sleep(SSE_POLL_SECONDS)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # An error inside the stream must not crash the whole service
        logger.exception("SSE push error (book_id=%s)", book_id)
        try:
            yield _sse_pack(_error_payload(book_id, _friendly_error(exc, "Progress push error, please retry")))
        except Exception:
            pass


# ------------------------------- Vietnamese translation -------------------------------
TRANSLATOR = Translator(DOWNLOAD_DIR)


class TranslateRequest(BaseModel):
    filename: str
    workers: int = 0


def _translate_call(request: Request, action: Any) -> JSONResponse:
    if not _from_our_ui(request):
        return JSONResponse(status_code=403,
                            content={"success": False, "error": "Requests must come from the app page."})
    try:
        return JSONResponse(content={"success": True, "data": action()})
    except TranslateError as exc:
        return JSONResponse(content={"success": False, "error": str(exc)})
    except Exception as exc:
        logger.exception("Translation request failed")
        return JSONResponse(content={"success": False,
                                     "error": _friendly_error(exc, "Translation request failed")})


@app.get("/api/translate/config")
def api_translate_config() -> Dict[str, Any]:
    return {"success": True, "data": {"default_workers": default_workers(), "max_workers": 8}}


@app.post("/api/translate/start")
def api_translate_start(payload: TranslateRequest, request: Request) -> Any:
    """Start (or resume) translating a downloaded TXT to Vietnamese in tmux sessions."""
    return _translate_call(request, lambda: TRANSLATOR.start(payload.filename,
                                                             payload.workers or None))


@app.get("/api/translate/status")
def api_translate_status(request: Request, filename: str = Query(default="")) -> Any:
    return _translate_call(request, lambda: TRANSLATOR.status(filename))


@app.post("/api/translate/stop")
def api_translate_stop(payload: TranslateRequest, request: Request) -> Any:
    return _translate_call(request, lambda: TRANSLATOR.stop(payload.filename))


# ------------------------------- Reader -------------------------------
from core.library import Library, LibraryError  # noqa: E402
from core.tts import TtsError, VieneuTts  # noqa: E402

LIBRARY = Library(DOWNLOAD_DIR, TRANSLATOR)
TTS = VieneuTts(DOWNLOAD_DIR / ".tts")


def _reader_call(action: Any) -> JSONResponse:
    try:
        return JSONResponse(content={"success": True, "data": action()})
    except LibraryError as exc:
        return JSONResponse(status_code=404, content={"success": False, "error": str(exc)})
    except Exception as exc:
        logger.exception("Reader request failed")
        return JSONResponse(status_code=500, content={"success": False,
                                                      "error": _friendly_error(exc, "Could not open the book")})


@app.get("/api/library")
def api_library() -> Any:
    """Downloaded books with their editions (zh, and vi when a translation exists)."""
    return _reader_call(LIBRARY.books)


@app.get("/api/reader/book")
def api_reader_book(file: str = Query(default=""), lang: str = Query(default="vi")) -> Any:
    return _reader_call(lambda: LIBRARY.book(file, lang))


@app.get("/api/reader/chapter")
def api_reader_chapter(file: str = Query(default=""), lang: str = Query(default="vi"),
                       i: int = Query(default=0, ge=0)) -> Any:
    return _reader_call(lambda: LIBRARY.chapter(file, lang, i))


class TtsRequest(BaseModel):
    text: str
    voice: str = ""


@app.get("/api/tts/status")
def api_tts_status(request: Request, warm: int = Query(default=0)) -> Any:
    """Read-aloud engine state; warm=1 starts loading the VieNeu server in the background."""
    if warm and _from_our_ui(request) and TTS.home is not None:
        TTS.start_in_background()
    return {"success": True, "data": TTS.status()}


@app.get("/api/tts/voices")
def api_tts_voices(request: Request) -> Any:
    if not _from_our_ui(request):
        return JSONResponse(status_code=403, content={"success": False, "error": "Requests must come from the app page."})
    try:
        return {"success": True, "data": TTS.voices()}
    except TtsError as exc:
        return JSONResponse(status_code=503, content={"success": False, "error": str(exc)})


@app.post("/api/tts")
def api_tts(payload: TtsRequest, request: Request) -> Any:
    """Speak one passage with VieNeu; returns audio/wav."""
    if not _from_our_ui(request):
        return JSONResponse(status_code=403, content={"success": False, "error": "Requests must come from the app page."})
    try:
        audio = TTS.synth(payload.text, payload.voice)
    except TtsError as exc:
        return JSONResponse(status_code=503, content={"success": False, "error": str(exc)})
    return Response(content=audio, media_type="audio/wav",
                    headers={"Cache-Control": "private, max-age=3600"})


@app.on_event("shutdown")
def _stop_tts() -> None:
    TTS.stop()


@app.get("/reader")
def reader_page() -> Any:
    if READER_FILE.is_file():
        return FileResponse(str(READER_FILE), media_type="text/html; charset=utf-8")
    return HTMLResponse(status_code=404, content="static/reader.html is missing")


# ------------------------------- File download -------------------------------
def _file_not_found() -> JSONResponse:
    return JSONResponse(status_code=404, content={"success": False, "error": "File not found"})


@app.get("/api/download/file/{filename}")
def api_download_file(filename: str) -> Any:
    """Safely download a .txt file under downloads/ (plain filenames only; path traversal is rejected)."""
    raw = str(filename or "").strip()
    safe_name = Path(raw).name.strip()
    if not safe_name or safe_name != raw or not safe_name.lower().endswith(".txt"):
        return _file_not_found()

    try:
        download_root = DOWNLOAD_DIR.resolve()
        file_path = (download_root / safe_name).resolve()
        if file_path.parent != download_root or not file_path.is_file():
            return _file_not_found()
    except OSError:
        return _file_not_found()

    return FileResponse(
        str(file_path),
        media_type="text/plain; charset=utf-8",
        filename=safe_name,
    )


# ------------------------------- Page -------------------------------
@app.get("/")
def index_page() -> Any:
    if INDEX_FILE.is_file():
        return FileResponse(str(INDEX_FILE), media_type="text/html; charset=utf-8")
    return HTMLResponse(status_code=200, content=_MISSING_INDEX_HTML)


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


# ------------------------------- Global exception handlers -------------------------------
@app.exception_handler(RequestValidationError)
async def _on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Return 400 only when the request body/parameters are malformed; business errors use 200 + success=false
    return JSONResponse(
        status_code=400,
        content={"success": False, "error": "Invalid request parameters, please check the submitted data"},
    )


@app.exception_handler(Exception)
async def _on_unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled exception: %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"success": False, "error": "Internal server error, please try again later"},
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def _print_banner(url: str) -> None:
    lines = [
        "=" * 62,
        f"  Fanqie Novel One-Click Downloader  v{VERSION}",
        "-" * 62,
        f"  Server URL      : {url}",
        f"  Download folder : {DOWNLOAD_DIR}",
        f"  Core module     : {'loaded' if CORE_READY else 'failed to load (check core/ and dependencies)'}",
        "  Stop server     : press Ctrl + C",
        "-" * 62,
        "  The browser will open automatically; if not, open the URL above manually.",
        "=" * 62,
    ]
    print("\n".join(lines), flush=True)
    print(
        "  Signature note  : API signing depends on the APP version and may break when Fanqie updates;"
        f" if it stops working, please file an issue at {REPO_ISSUES_URL}",
        flush=True,
    )


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url, new=2)
    except Exception:  # Failing to open the browser does not affect the service
        pass


def _served_app() -> Any:
    """The app itself, or, with FANQIE_BASE_PATH, an outer app that mounts it under that path."""
    if not BASE_PATH:
        return app
    outer = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @outer.get(BASE_PATH, include_in_schema=False)
    @outer.get("/", include_in_schema=False)
    def _to_base() -> RedirectResponse:
        return RedirectResponse(BASE_PATH + "/")

    outer.mount(BASE_PATH, app)
    return outer


def main() -> None:
    # Force UTF-8 output to avoid UnicodeEncodeError for non-ASCII text/symbols when redirected or on a GBK console
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:
        pass

    port = _env_int("PORT", DEFAULT_PORT)
    if not (1 <= port <= 65535):
        port = DEFAULT_PORT
    url = f"http://{HOST}:{port}{BASE_PATH}/"

    _print_banner(url)
    if not CORE_READY:
        print("[WARNING] Core module not loaded; the parse/download endpoints will return error messages.\n", file=sys.stderr, flush=True)

    if os.environ.get("FANQIE_NO_BROWSER", "").strip() != "1":
        timer = threading.Timer(1.2, _open_browser, args=(url,))
        timer.daemon = True
        timer.start()

    exit_code = 0
    try:
        uvicorn.run(
            _served_app(),
            host=HOST,
            port=port,
            log_level="info",
            access_log=False,
        )
    except KeyboardInterrupt:
        pass
    except SystemExit as exc:
        exit_code = exc.code if isinstance(exc.code, int) else 1
        if exit_code != 0:
            print(
                f"\n[ERROR] Failed to start the server; port {port} may already be in use.\n"
                f"        Set the PORT environment variable to use another port and retry, "
                f"e.g. PORT=8080 ./run.sh (macOS/Linux) or set PORT=8080 (Windows)",
                file=sys.stderr,
                flush=True,
            )
    except OSError as exc:
        # uvicorn raises OSError when the port is in use; turn it into a friendly message
        exit_code = 1
        print(
            f"\n[ERROR] Cannot listen on port {port}: {exc}\n"
            f"        The port may already be in use. Set the PORT environment variable to use another port and retry, "
            f"e.g. PORT=8080 ./run.sh (macOS/Linux) or set PORT=8080 (Windows)",
            file=sys.stderr,
            flush=True,
        )
    finally:
        print("\nServer stopped. Thanks for using it.", flush=True)

    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
