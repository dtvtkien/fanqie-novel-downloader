# -*- coding: utf-8 -*-
"""Chapter crawler/scheduler.

Data channels
-------------
1. **APP text channel** (primary, can download whole books)
   ``reading.snssdk.com/reading/reader/batch_full/v``
   Register an anonymous device + sign requests + AES-decrypt to get the
   **plaintext XHTML body** directly. App-exclusive books and member/SVIP
   chapters return full text, no login needed. See :mod:`core.appapi`.

2. **Landing-page fast channel** (no login)
   ``GET https://api.fqnovel.com/novel_ug/share/landing_page``
   Returns title / author / score / cover / intro / chapter count, plus the
   **plaintext body of the first 10 chapters**. This has no font obfuscation
   at all and is the fallback when the APP channel is unavailable.

3. **PC directory channel**
   ``GET https://fanqienovel.com/api/reader/directory/detail?bookId=...``
   Returns every itemId and chapter title (works for App-exclusive books too).

4. **PC reader channel** (fallback)
   ``GET https://fanqienovel.com/reader/{item_id}``
   The server renders the body HTML directly, with paragraphs under
   ``.muye-reader-content p``, but the text is obfuscated with
   ``awesome-font`` private-use-area encoding and must go through
   :mod:`core.decryptor`.

When the APP channel is unavailable (device registration failed / network
restricted) it falls back to the web channels. The web channel only serves
the first 10 chapters to logged-out users, in which case ``download_book``
explicitly returns the failed chapters and reasons instead of silently
dropping chapters.
"""

from __future__ import annotations

import html as html_lib
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

import requests

try:  # imported as a package (app.py / python -m core.crawler)
    from .appapi import AppApiError, FanqieAppApi, parse_chapter_xhtml
    from .decryptor import decrypt_text, remaining_pua
    from .parser import ParseError, resolve_book_id
except ImportError:  # supports running the self-test directly via `python core/crawler.py`
    import pathlib as _pathlib

    _sys_path = str(_pathlib.Path(__file__).resolve().parent.parent)
    if _sys_path not in sys.path:
        sys.path.insert(0, _sys_path)
    from core.appapi import AppApiError, FanqieAppApi, parse_chapter_xhtml
    from core.decryptor import decrypt_text, remaining_pua
    from core.parser import ParseError, resolve_book_id

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

LANDING_API = "https://api.fqnovel.com/novel_ug/share/landing_page"
DIRECTORY_API = "https://fanqienovel.com/api/reader/directory/detail"
READER_PAGE = "https://fanqienovel.com/reader/{item_id}"
PC_PAGE = "https://fanqienovel.com/page/{book_id}"

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 "
    "Mobile/15E148 Safari/604.1"
)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DOWNLOAD_DIR = PROJECT_ROOT / "downloads"

# Characters illegal in Windows filenames
_ILLEGAL_FILENAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_TAG_RE = re.compile(r"<[^>]+>")
_P_RE = re.compile(r"<p(?:\s[^>]*)?>(.*?)</p>", re.IGNORECASE | re.DOTALL)
_WS_RE = re.compile(r"[ \t\r\f\v\u00a0]+")

ProgressCallback = Callable[[int, int, str], None]


class CrawlerError(Exception):
    """Displayable error raised during crawling."""


class ChapterUnavailable(CrawlerError):
    """A single chapter cannot be fetched (App-exclusive, paid lock, removed, etc.)."""


class CaptchaError(CrawlerError):
    """Fanqie's anti-bot captcha interstitial was triggered; cool down and retry later."""


# Captcha interstitial markers (several must appear in the response body to
# count, to avoid false positives on normal pages).
# NOTE: the Chinese marker below must stay Chinese because it matches Fanqie's
# real page content.
_CAPTCHA_BYTES = (
    "验证码中间页".encode("utf-8"),
    b"middle_page_loading",
    b"sec_sdk_build",
)


def _is_captcha_page(content: bytes) -> bool:
    """Return whether the response is an anti-bot captcha interstitial."""
    if not content or len(content) > 80_000:
        return False
    if _CAPTCHA_BYTES[0] in content:
        return True
    lowered = content.lower()
    hits = sum(1 for marker in _CAPTCHA_BYTES[1:] if marker in lowered)
    return hits >= 2 and b"muye-reader-content" not in content


# --------------------------------------------------------------------------- #
# HTML helpers
# --------------------------------------------------------------------------- #

def _strip_tags(fragment: str) -> str:
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.IGNORECASE)
    fragment = _TAG_RE.sub("", fragment)
    return html_lib.unescape(fragment)


def clean_paragraphs(html_fragment: str) -> list[str]:
    """Split a body HTML fragment into clean paragraphs (strip tags / empty paragraphs / zero-width chars)."""
    if not html_fragment:
        return []
    paragraphs: list[str] = []
    for raw in _P_RE.findall(html_fragment):
        text = _strip_tags(raw)
        text = text.replace("\u200b", "").replace("\ufeff", "")
        text = text.replace("\u3000", " ").strip()
        text = _WS_RE.sub(" ", text).strip()
        if text:
            paragraphs.append(text)
    if paragraphs:
        return paragraphs

    # Fallback when there are no <p> tags: split on newlines
    plain = _strip_tags(html_fragment)
    for line in plain.splitlines():
        line = line.replace("\u3000", " ").strip()
        if line:
            paragraphs.append(line)
    return paragraphs


def extract_reader_paragraphs(page_html: str) -> list[str]:
    """Extract body paragraphs from the PC reader page HTML."""
    if not page_html:
        return []
    marker = "muye-reader-content noselect"
    index = page_html.find(marker)
    if index < 0:
        index = page_html.find("muye-reader-content")
    if index < 0:
        return []

    segment = page_html[index:index + 600_000]
    # Body container structure: <div class="muye-reader-content noselect"><div><p>..</p>..</div></div>
    end = segment.find("</div></div>")
    if end > 0:
        segment = segment[:end + len("</div>")]
    return clean_paragraphs(segment)


# --------------------------------------------------------------------------- #
# Crawler
# --------------------------------------------------------------------------- #

class FanqieCrawler:
    """Fanqie novel crawler/scheduler (not thread-safe; use one instance per download task)."""

    def __init__(self, timeout: int = 20, retries: int = 3, delay: float = 0.3,
                 use_app_api: bool = True, app_api_interval: float = 6.0,
                 app_api: Optional[FanqieAppApi] = None):
        self.timeout = timeout
        self.retries = max(1, retries)
        self.delay = max(0.0, delay)
        # APP text API: can download whole books (including App-exclusive / member chapters); falls back to the web channels on failure
        self.use_app_api = bool(use_app_api)
        self.app_api_interval = max(0.0, float(app_api_interval))
        self._app_api: Optional[FanqieAppApi] = app_api
        self._app_api_error: Optional[str] = None
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": DESKTOP_UA,
            "Referer": "https://fanqienovel.com/",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
            "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                       "image/avif,image/webp,*/*;q=0.8"),
        })
        # Optional: the user's own Fanqie login cookie (env var FANQIE_COOKIE).
        # Logging in unlocks the full-text preview range of member chapters;
        # when logged out, only VIP chapters are affected.
        cookie = (os.environ.get("FANQIE_COOKIE") or "").strip()
        if cookie:
            self.session.headers["Cookie"] = cookie
        self._book_cache: dict[str, dict] = {}
        self._pc_available_cache: dict[str, bool] = {}

    # ---------------------------------------------------------------- basic requests
    def _request(self, method: str, url: str, *, mobile: bool = False,
                 **kwargs) -> requests.Response:
        headers = dict(kwargs.pop("headers", {}) or {})
        headers.setdefault("User-Agent", MOBILE_UA if mobile else DESKTOP_UA)
        if mobile:
            headers.setdefault("Referer", "https://changdunovel.com/")
        last_error: Optional[Exception] = None
        for attempt in range(self.retries):
            try:
                response = self.session.request(
                    method, url, timeout=self.timeout, headers=headers, **kwargs)
                if _is_captcha_page(response.content):
                    raise CaptchaError("Fanqie anti-bot captcha triggered, please retry later")
                if response.status_code in (429, 500, 502, 503, 504):
                    last_error = CrawlerError(
                        f"Server returned {response.status_code}")
                    time.sleep(0.6 * (attempt + 1))
                    continue
                return response
            except CaptchaError:
                raise
            except requests.exceptions.RequestException as exc:
                last_error = exc
                time.sleep(0.5 * (attempt + 1))
        raise CrawlerError(f"Network request failed: {last_error}") from None

    def _get_json(self, url: str, *, mobile: bool = False, **kwargs) -> dict:
        response = self._request("GET", url, mobile=mobile, **kwargs)
        try:
            return response.json()
        except ValueError:
            raise CrawlerError("API returned non-JSON data; anti-bot protection may have been triggered") from None

    def _get_app_api(self) -> FanqieAppApi:
        """Lazily create the APP text client (the first call registers an anonymous device)."""
        if self._app_api is None:
            self._app_api = FanqieAppApi(timeout=max(20, self.timeout),
                                         interval=self.app_api_interval)
        return self._app_api

    # ---------------------------------------------------------------- metadata
    def _fetch_landing_data(self, book_id: str) -> dict:
        """Request the landing-page API and return book_data (including the plaintext of the first 10 chapters)."""
        if book_id in self._book_cache:
            return self._book_cache[book_id]
        params = {
            "aid": 1967,
            "series_id": 0,
            "performance_optimization": 1,
            "share_type": 11,
            "book_id": book_id,
        }
        payload = self._get_json(LANDING_API, mobile=True, params=params)
        err_no = payload.get("err_no")
        if err_no not in (None, 0):
            raise CrawlerError(
                f"Failed to get book info (err_no={err_no}): {payload.get('err_tips') or ''}")
        book_data = (payload.get("data") or {}).get("book_data")
        if not book_data or not book_data.get("title"):
            raise CrawlerError("Book not found; it may have been removed or the book_id is incorrect")
        self._book_cache[book_id] = book_data
        return book_data

    def check_pc_available(self, book_id: str) -> bool:
        """Whether the PC site has a reader page (False for App-exclusive books)."""
        if book_id in self._pc_available_cache:
            return self._pc_available_cache[book_id]
        available = False
        try:
            response = self._request("GET", PC_PAGE.format(book_id=book_id))
            available = (response.status_code == 200
                         and "chapter-item" in response.text)
        except CrawlerError:
            available = False
        self._pc_available_cache[book_id] = available
        return available

    def fetch_metadata(self, book_id: str) -> dict:
        """Get book metadata (used by the parse endpoint)."""
        book_data = self._fetch_landing_data(book_id)
        author = book_data.get("author") or {}
        try:
            chapter_count = int(book_data.get("serial_count") or 0)
        except (TypeError, ValueError):
            chapter_count = 0
        try:
            word_count = int(book_data.get("word_count") or 0)
        except (TypeError, ValueError):
            word_count = 0
        creation_status = book_data.get("creation_status")
        serial_status = {0: "Completed", 1: "Ongoing"}.get(creation_status, "Unknown")
        first_chapters = book_data.get("first_chapters_content") or []
        # With the APP API enabled the whole book is downloadable; otherwise only the first 10 landing-page chapters
        available_chapters = chapter_count if (self.use_app_api and chapter_count) \
            else len(first_chapters)
        return {
            "book_id": book_id,
            "title": book_data.get("title") or "Unknown title",
            "author": author.get("name") or "Unknown author",
            "score": str(book_data.get("score") or "N/A"),
            "cover_url": book_data.get("cover_url") or "",
            "intro": (book_data.get("intro") or "").strip(),
            "word_count": word_count,
            "chapter_count": chapter_count,
            "serial_status": serial_status,
            "available_chapters": available_chapters,
            "pc_available": self.check_pc_available(book_id),
            "chapter_titles": list(book_data.get("item_names") or []),
            "category_tags": list(book_data.get("category_tags") or []),
            "reading_count_text": book_data.get("reading_count_text") or "",
        }

    # ---------------------------------------------------------------- directory
    def fetch_chapter_list(self, book_id: str) -> list[dict]:
        """Get the full chapter list; each element: ``{index, item_id, title, locked}``。"""
        try:
            payload = self._get_json(DIRECTORY_API,
                                     params={"bookId": book_id})
        except CrawlerError:
            payload = {}

        data = payload.get("data") or {}
        chapters: list[dict] = []
        for volume in data.get("chapterListWithVolume") or []:
            for item in volume or []:
                item_id = str(item.get("itemId") or "")
                if not item_id:
                    continue
                chapters.append({
                    "index": len(chapters) + 1,
                    "item_id": item_id,
                    "title": (item.get("title") or "").strip(),
                    "locked": bool(item.get("isChapterLock")
                                   or item.get("needPay")
                                   or item.get("isPaidPublication")),
                })

        # Fallback for when the directory API occasionally returns only allItemIds
        if not chapters:
            all_ids = data.get("allItemIds") or []
            landing = self._book_cache.get(book_id) or {}
            titles = landing.get("item_names") or []
            for i, item_id in enumerate(all_ids):
                chapters.append({
                    "index": i + 1,
                    "item_id": str(item_id),
                    "title": titles[i] if i < len(titles) else f"Chapter {i + 1}",
                    "locked": False,
                })

        if not chapters:
            # Directory failed completely: at least keep the first 10 landing-page chapters downloadable
            landing = self._fetch_landing_data(book_id)
            for i, title in enumerate(landing.get("item_names") or []):
                chapters.append({"index": i + 1, "item_id": None,
                                 "title": title, "locked": False})
        return chapters

    # ---------------------------------------------------------------- body text
    def fetch_chapter_text(self, item_id: str) -> str:
        """Fetch and decrypt a single chapter; return the paragraphs joined by ``\\n``."""
        if not item_id:
            raise ChapterUnavailable("Missing chapter item_id")
        url = READER_PAGE.format(item_id=item_id)
        response = self._request("GET", url)
        if response.status_code == 404:
            raise ChapterUnavailable("Not available on PC (may be an App-exclusive chapter)")
        if response.status_code != 200:
            raise CrawlerError(f"Chapter page returned {response.status_code}")

        # Member / SVIP chapters: the page only gives a few preview paragraphs and prompts to download the App / log in, so full text is unavailable without login.
        # NOTE: the Chinese markers below must stay Chinese because they match Fanqie's page content.
        if ("muye-to-vip" in response.text
                or "扫码下载APP免费读" in response.text
                or "会员登录后" in response.text):
            raise ChapterUnavailable("Member/paid chapter: full text is not available without login")

        paragraphs = extract_reader_paragraphs(response.text)
        if not paragraphs:
            if "no-content" in response.text:
                raise ChapterUnavailable("No body text on PC (App-exclusive)")
            raise CrawlerError("Chapter body is empty")

        plain = decrypt_text("\n".join(paragraphs))
        leftover = remaining_pua(plain)
        if leftover:
            raise CrawlerError(
                f"Font map does not cover {len(leftover)} characters; the font may have been updated")
        return plain

    # ---------------------------------------------------------------- download
    def download_book(self, book_id: str,
                      progress_callback: Optional[ProgressCallback] = None,
                      output_dir: Optional[str | os.PathLike] = None,
                      start_chapter: Optional[int] = None,
                      end_chapter: Optional[int] = None) -> dict:
        """Download the whole book (or a chapter range) and export it as TXT.

        Args:
            book_id: Fanqie book_id.
            start_chapter / end_chapter: optional 1-based, inclusive chapter range;
                ``None`` means from the first / to the last chapter. With a range,
                progress counts within the range and the file is named
                ``<title> (ch<start>-<end>).txt``.
            progress_callback: ``callback(current, total, chapter_title)``,
                called once per finished chapter (failed chapters also
                trigger it so the front end can show progress).
            output_dir: Export directory; defaults to the project root's ``downloads/``.

        Returns:
            dict: ``{success, filename, path, title, total, downloaded, failed,
            failed_chapters, pc_available, app_api_used, app_api_error, message}``
        """
        metadata = self.fetch_metadata(book_id)
        title = metadata["title"]
        book_data = self._fetch_landing_data(book_id)
        landing_html = book_data.get("first_chapters_content") or []
        landing_chapters = [clean_paragraphs(fragment) for fragment in landing_html]
        landing_available = len(landing_chapters)

        chapters = self.fetch_chapter_list(book_id)
        total = max(len(chapters), landing_available, metadata["chapter_count"], 1)
        if len(chapters) < total:
            # When the directory is incomplete, fill in with landing-page chapter titles (body still comes from the landing page)
            titles = book_data.get("item_names") or []
            for i in range(len(chapters), total):
                chapters.append({
                    "index": i + 1,
                    "item_id": None,
                    "title": titles[i] if i < len(titles) else f"Chapter {i + 1}",
                    "locked": False,
                })

        pc_available = metadata["pc_available"]
        landing_available = len(landing_chapters)

        # Optional chapter range: only the chosen chapters are fetched.
        book_total = total
        first = max(1, int(start_chapter or 1))
        last = min(book_total, int(end_chapter or book_total))
        if first > last:
            raise CrawlerError(f"Invalid chapter range {first}-{last}: "
                               f"the book has {book_total} chapters")
        ranged = first > 1 or last < book_total
        if ranged:
            chapters = [c for c in chapters if first <= c["index"] <= last]
            total = len(chapters)
            if progress_callback:
                outer_callback = progress_callback

                def progress_callback(current: int, _total: int, text: str) -> None:
                    # Report the position inside the range, not the book's chapter number.
                    outer_callback(max(0, current - first + 1) if current else 0, total, text)

        if progress_callback:
            try:
                progress_callback(0, total, "Preparing download...")
            except Exception:
                pass

        # ------------------------------------------------------------------
        # Channel 1: APP API (whole book, including App-exclusive / member chapters)
        # ------------------------------------------------------------------
        app_paragraphs: dict[str, list[str]] = {}
        app_titles: dict[str, str] = {}
        app_emitted: set[str] = set()
        app_used = False
        app_error: Optional[str] = None

        if self.use_app_api:
            item_ids = [c["item_id"] for c in chapters if c.get("item_id")]
            chapter_by_id = {c["item_id"]: c for c in chapters if c.get("item_id")}
            if item_ids:
                try:
                    api = self._get_app_api()

                    def on_batch(batch: list[str], got: dict[str, str]) -> None:
                        for item_id in batch:
                            chapter = chapter_by_id.get(item_id)
                            if not chapter or item_id not in got:
                                continue
                            title_text, paragraphs = parse_chapter_xhtml(got[item_id])
                            if not paragraphs:
                                continue
                            app_paragraphs[item_id] = paragraphs
                            if title_text:
                                app_titles[item_id] = title_text
                            if progress_callback and item_id not in app_emitted:
                                app_emitted.add(item_id)
                                try:
                                    progress_callback(chapter["index"], total,
                                                      chapter["title"] or title_text)
                                except Exception:
                                    pass

                    raw = api.fetch_chapters(item_ids, book_id, on_batch=on_batch)
                    for item_id, xhtml in raw.items():
                        if item_id in app_paragraphs:
                            continue
                        title_text, paragraphs = parse_chapter_xhtml(xhtml)
                        if paragraphs:
                            app_paragraphs[item_id] = paragraphs
                            if title_text:
                                app_titles[item_id] = title_text
                    app_used = bool(app_paragraphs)
                except AppApiError as exc:
                    app_error = str(exc)
                    self._app_api_error = app_error
                except Exception as exc:  # Catch-all: no exception may block the web channels
                    app_error = f"{type(exc).__name__}: {exc}"
                    self._app_api_error = app_error

        # ------------------------------------------------------------------
        # Channel 2: web channels (plaintext of the first 10 landing-page chapters + PC reader)
        # ------------------------------------------------------------------
        app_only_skipped = False
        pc_404_streak = 0
        vip_gate_streak = 0
        vip_gate_detected = False
        captcha_hits = 0
        captcha_stopped = False

        output: list[str] = []
        failed: list[dict] = []
        downloaded = 0
        locked_failed = 0

        for chapter in chapters:
            index = chapter["index"]
            chapter_title = chapter["title"] or f"Chapter {index}"
            item_id = chapter.get("item_id")
            paragraphs: list[str] = []
            error: Optional[str] = None

            if item_id and item_id in app_paragraphs:
                # The APP API returned the body (plaintext, no font decryption needed)
                paragraphs = app_paragraphs[item_id]
                if app_titles.get(item_id):
                    chapter_title = app_titles[item_id]
            elif index <= landing_available and landing_chapters[index - 1]:
                # Landing-page plaintext channel (first 10 chapters)
                paragraphs = landing_chapters[index - 1]
            elif captcha_stopped:
                error = "Fanqie anti-bot captcha triggered, skipped (retry later)"
            elif app_only_skipped:
                error = "This book is App-exclusive; no body text on PC"
            elif vip_gate_detected and chapter.get("locked"):
                # Confirmed the book's VIP chapters are blocked: mark the remaining locked chapters directly instead of trying them
                error = "Member/paid chapter: full text is not available without login"
                locked_failed += 1
            elif item_id:
                if not pc_available:
                    pc_404_streak += 1
                    if pc_404_streak >= 2:
                        app_only_skipped = True
                try:
                    text = self.fetch_chapter_text(item_id)
                    paragraphs = [line for line in text.split("\n") if line.strip()]
                    pc_404_streak = 0
                    vip_gate_streak = 0
                except ChapterUnavailable as exc:
                    error = str(exc)
                    if "Member/paid" in error:
                        locked_failed += 1
                        vip_gate_streak += 1
                        if vip_gate_streak >= 3:
                            vip_gate_detected = True
                    if not pc_available:
                        pc_404_streak += 1
                        if pc_404_streak >= 2:
                            app_only_skipped = True
                except CaptchaError as exc:
                    captcha_hits += 1
                    if captcha_hits >= 2:
                        captcha_stopped = True
                        error = "Fanqie anti-bot captcha triggered, download stopped, please retry later"
                    else:
                        error = str(exc)
                        time.sleep(8.0)  # cool down, then try the next chapter
                except CrawlerError as exc:
                    error = str(exc)
                time.sleep(self.delay + random.uniform(0, 0.06))
            else:
                error = "No body text source available for this chapter"

            if paragraphs:
                downloaded += 1
                output.append(self._format_chapter(chapter_title, paragraphs))
            else:
                failed.append({"index": index, "title": chapter_title,
                               "reason": error or "Empty content"})

            if progress_callback and item_id not in app_emitted:
                try:
                    progress_callback(index, total, chapter_title)
                except Exception:
                    pass

        filename = self._safe_filename(title)
        if ranged:
            filename += f" (ch{first}-{last})"
        filename += ".txt"
        target_dir = Path(output_dir) if output_dir else DEFAULT_DOWNLOAD_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / filename

        content = self._format_book(metadata, output, downloaded, total,
                                    landing_available, failed,
                                    chapter_range=(first, last, book_total) if ranged else None)
        path.write_text(content, encoding="utf-8-sig", newline="\n")

        if captcha_stopped:
            message = (f"Download interrupted: Fanqie anti-bot captcha triggered; exported {downloaded}/{total} chapters. "
                       f"Please wait a few minutes and retry.")
            success = downloaded > 0
        elif downloaded == 0:
            if app_error:
                message = f"APP API unavailable ({app_error}) and the web API fetched no body text either; please retry later"
            else:
                message = "No chapter body text was fetched; retry later or try another book"
            success = False
        elif downloaded >= total:
            message = f"Download complete: {downloaded} chapters"
            success = True
        elif app_used:
            message = (f"Exported {downloaded}/{total} chapters; "
                       f"{len(failed)} not fetched, you can retry the failed chapters later")
            success = True
        elif not pc_available:
            message = (f"This book is App-exclusive; the PC site only previews the first {landing_available} chapters. "
                       f"Exported the {downloaded} available chapters")
            success = True
        elif locked_failed and locked_failed == len(failed):
            message = (f"Exported {downloaded}/{total} chapters; "
                       f"{locked_failed} are member/paid chapters (unavailable without login)")
            success = True
        elif locked_failed:
            message = (f"Exported {downloaded}/{total} chapters; "
                       f"{len(failed)} unavailable ({locked_failed} of them member/paid chapters)")
            success = True
        else:
            message = f"Download complete: {downloaded}/{total} chapters, {len(failed)} failed"
            success = True

        if app_error and downloaded > 0 and not captcha_stopped:
            message = f"APP API unavailable ({app_error}); fell back to the web API: {message}"

        return {
            "success": success,
            "filename": filename,
            "path": str(path),
            "title": title,
            "total": total,
            "downloaded": downloaded,
            "failed": len(failed),
            "failed_chapters": failed[:50],
            "pc_available": pc_available,
            "app_api_used": app_used,
            "app_api_error": app_error,
            "message": message,
            "range": [first, last] if ranged else None,
            "book_total": book_total,
        }

    # ---------------------------------------------------------------- formatting
    @staticmethod
    def _format_chapter(title: str, paragraphs: Iterable[str]) -> str:
        body = "\n\n".join(f"\u3000\u3000{para.strip()}" for para in paragraphs
                           if para.strip())
        return f"【{title}】\n\n{body}\n\n"

    @staticmethod
    def _format_book(metadata: dict, chapters: list[str], downloaded: int,
                     total: int, landing_available: int,
                     failed: list[dict],
                     chapter_range: Optional[tuple] = None) -> str:
        word_count = metadata.get("word_count") or 0
        if word_count >= 1_000_000:
            word_text = f"{word_count / 1_000_000:.2f}M words"
        elif word_count >= 1_000:
            word_text = f"{word_count / 1_000:.1f}K words"
        else:
            word_text = f"{word_count} words"

        exported = f"{downloaded}/{total} chapters"
        if failed and downloaded < total:
            exported += f" ({len(failed)} unavailable)"

        lines = [
            "=" * 46,
            f"Title: {metadata.get('title', 'Unknown title')}",
            f"Author: {metadata.get('author', 'Unknown author')}",
            f"Score: {metadata.get('score', 'N/A')}",
            f"Word count: {word_text}",
            f"Status: {metadata.get('serial_status', 'Unknown')}",
            (f"Chapters: {chapter_range[2]} in the book; this file has chapters "
             f"{chapter_range[0]}-{chapter_range[1]}, {exported} exported")
            if chapter_range else f"Chapters: {total} in total, {exported} exported",
            "=" * 46,
            "",
        ]
        intro = (metadata.get("intro") or "").strip()
        if intro:
            lines.extend(["【Synopsis】", intro, "", "-" * 46, ""])
        lines.extend(chapters)
        lines.append("=" * 46)
        lines.append("Exported by fanqie-novel-downloader")
        lines.append("=" * 46)
        return "\n".join(lines)

    @staticmethod
    def _safe_filename(name: str) -> str:
        cleaned = _ILLEGAL_FILENAME_RE.sub("_", name or "Untitled").strip(" .")
        cleaned = cleaned[:80] or "Untitled"
        return cleaned


# --------------------------------------------------------------------------- #
# Convenience functions
# --------------------------------------------------------------------------- #

def download_book(book_id: str,
                  progress_callback: Optional[ProgressCallback] = None,
                  output_dir: Optional[str | os.PathLike] = None) -> dict:
    """Module-level shortcut; builds a :class:`FanqieCrawler` internally."""
    return FanqieCrawler().download_book(
        book_id, progress_callback=progress_callback, output_dir=output_dir)


def download_by_input(text: str,
                      progress_callback: Optional[ProgressCallback] = None,
                      output_dir: Optional[str | os.PathLike] = None) -> dict:
    """Download in one step from share text / a link."""
    book_id = resolve_book_id(text)
    return download_book(book_id, progress_callback, output_dir)


# --------------------------------------------------------------------------- #
# Self-test: python core/crawler.py
# --------------------------------------------------------------------------- #

def _self_test() -> int:
    book_id = sys.argv[1] if len(sys.argv) > 1 else "7527891257914297368"
    crawler = FanqieCrawler()
    try:
        metadata = crawler.fetch_metadata(book_id)
    except (CrawlerError, ParseError) as exc:
        print(f"[FAIL] Failed to get metadata: {exc}")
        return 1

    print("Title:", metadata["title"])
    print("Author:", metadata["author"])
    print("Score:", metadata["score"])
    print("Word count:", metadata["word_count"])
    print("Chapter count:", metadata["chapter_count"])
    print("PC readable:", metadata["pc_available"])
    print("Downloadable chapters:", metadata["available_chapters"])
    print("-" * 60)

    book_data = crawler._fetch_landing_data(book_id)
    fragments = book_data.get("first_chapters_content") or []
    if not fragments:
        print("[FAIL] Landing page returned no body text for the first 10 chapters")
        return 1

    total_pua = 0
    for i, fragment in enumerate(fragments[:10]):
        paragraphs = clean_paragraphs(fragment)
        text = decrypt_text("\n".join(paragraphs))
        leftover = remaining_pua(text)
        total_pua += len(leftover)
        head = text.replace("\n", " ")[:60]
        print(f"Chapter {i + 1}: {len(paragraphs)} paragraphs | {head}...")
        if leftover:
            print(f"  [WARN] PUA characters remain: {[hex(ord(c)) for c in leftover[:5]]}")

    if total_pua:
        print(f"[FAIL] {total_pua} PUA characters remain after decryption")
        return 1
    print("-" * 60)
    print("[OK] First 10 chapters: plaintext fetch and font decryption OK, no PUA left")

    # APP text channel: verify with 3 sampled chapters (App-exclusive / member chapters also go through here)
    try:
        api = crawler._get_app_api()
        api.ensure_ready()
        print(f"[OK] APP anonymous device ready: {api.device['device_id']}, "
              f"key version {api.key_version}")
        chapters = crawler.fetch_chapter_list(book_id)
        ids = [c["item_id"] for c in chapters[:3] if c.get("item_id")]
        raw = api.fetch_chapters(ids, book_id) if ids else {}
        if not raw:
            print("[FAIL] APP API returned no body text")
            return 1
        app_pua = 0
        for item_id in ids:
            title_text, paragraphs = parse_chapter_xhtml(raw.get(item_id, ""))
            text = "\n".join(paragraphs)
            app_pua += len(remaining_pua(text))
            print(f"  APP chapter {chapters[ids.index(item_id)]['index']}: "
                  f"{title_text} | {len(paragraphs)} paragraphs")
        if app_pua:
            print(f"[FAIL] APP body still has {app_pua} PUA characters")
            return 1
        print("[OK] APP API body fetch and decryption OK (whole book downloadable)")
    except AppApiError as exc:
        print(f"[WARN] APP API unavailable, falling back to the web channels: {exc}")
    print("-" * 60)
    print("[OK] Self-test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(_self_test())
