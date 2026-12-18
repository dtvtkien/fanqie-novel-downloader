# -*- coding: utf-8 -*-
"""Fanqie Novel link parser.

Supports three input forms:

1. Noisy text shared from the App, e.g.
   ``推荐一部好书《无人清白》https://changdunovel.com/t/ZPJkJpLOb-M/``
2. ``changdunovel.com`` short links (a 302 must be followed to get the book_id)
3. PC web links ``https://fanqienovel.com/page/7231424472606051384``
   or reader links ``https://fanqienovel.com/reader/{item_id}``

Core public functions:

* :func:`extract_first_url` -- pull the first http(s) link out of any text
* :func:`resolve_book_id` -- get the final 15-20 digit book_id
* :func:`parse` -- thin alias-style wrapper around resolve_book_id, returns ``{"book_id": ...}``
"""

from __future__ import annotations

import json
import re
import sys

import requests

# Link matching: exclude Chinese punctuation and quotes, so the "，" and "】" in share text are not swallowed
URL_RE = re.compile(r"https?://[^\s<>\"'）)】\]，,。；;、]+", re.IGNORECASE)

# book_id / bookId in URL parameters
URL_BOOK_ID_RE = re.compile(r"(?:book_id|bookId|bookid|series_id)=(\d{10,25})",
                            re.IGNORECASE)
# book_id in web links (page / reader paths)
PATH_BOOK_ID_RE = re.compile(r"fanqienovel\.com/(?:page|reader)/(\d{10,25})",
                             re.IGNORECASE)
# Bare digits pasted by the user
BARE_ID_RE = re.compile(r"^\s*(\d{15,25})\s*$")

# Fallback clues in page HTML (share page / __INITIAL_STATE__ / inline JSON, etc.)
HTML_BOOK_ID_RES = [
    re.compile(r'"book_id"\s*:\s*"?(\d{10,25})'),
    re.compile(r'"bookId"\s*:\s*"?(\d{10,25})'),
    re.compile(r'book_id=(\d{10,25})'),
    re.compile(r'/page/(\d{15,25})'),
]

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 "
    "Mobile/15E148 Safari/604.1"
)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class ParseError(Exception):
    """Raised when a link cannot be parsed into a book_id; the message is a user-facing hint."""


def extract_first_url(text: str) -> str | None:
    """Extract the first http(s) link from any share text."""
    if not text:
        return None
    match = URL_RE.search(text)
    return match.group(0).strip() if match else None


def extract_book_id_from_text(text: str) -> str | None:
    """Extract a book_id from text / URL literals without any network request."""
    if not text:
        return None
    bare = BARE_ID_RE.match(text)
    if bare:
        return bare.group(1)
    for regex in (PATH_BOOK_ID_RE, URL_BOOK_ID_RE):
        match = regex.search(text)
        if match:
            return match.group(1)
    return None


def _book_id_from_html(content: str) -> str | None:
    """Fallback: look for a book_id in the page HTML source."""
    if not content:
        return None
    for regex in HTML_BOOK_ID_RES:
        match = regex.search(content)
        if match:
            return match.group(1)
    return None


def resolve_book_id(text: str, timeout: int = 15, max_redirects: int = 8) -> str:
    """Parse user input (share text / short link / PC link / bare digits) into a book_id.

    Raises:
        ParseError: the input is empty, has no link, the network failed, or no book_id was found after redirects.
    """
    if text is None or not str(text).strip():
        raise ParseError("Please enter a Fanqie Novel link or share text")

    text = str(text).strip()

    # 1) bare-digit book_id
    bare = BARE_ID_RE.match(text)
    if bare:
        return bare.group(1)

    # 2) the link literal already carries a book_id: return directly, no network request
    direct = extract_book_id_from_text(text)
    if direct:
        return direct

    url = extract_first_url(text)
    if not url:
        raise ParseError("No valid link found; please paste share text that contains an http(s) link")

    # 3) follow the 302 redirect (short link -> changdunovel share page)
    session = requests.Session()
    session.headers.update({
        "User-Agent": MOBILE_UA,
        "Referer": "https://changdunovel.com/",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    try:
        response = session.get(url, timeout=timeout, allow_redirects=True,
                               headers={"User-Agent": MOBILE_UA})
    except requests.exceptions.Timeout:
        raise ParseError("Link request timed out; please check your network and try again") from None
    except requests.exceptions.RequestException as exc:
        raise ParseError(f"Link request failed: {exc.__class__.__name__}") from None

    # 4) check in order: final URL, redirect chain, response HTML
    candidates: list[str] = [response.url]
    candidates.extend(item.headers.get("location", "") for item in response.history)
    for candidate in candidates:
        if not candidate:
            continue
        found = extract_book_id_from_text(candidate)
        if found:
            return found

    found = _book_id_from_html(response.text)
    if found:
        return found

    # 5) if the landing page is a reader link, fetch the page once more to find the book_id
    if response.url and "/reader/" in response.url:
        try:
            page = session.get(response.url, timeout=timeout,
                               headers={"User-Agent": DESKTOP_UA})
            found = _book_id_from_html(page.text)
            if found:
                return found
        except requests.exceptions.RequestException:
            pass

    raise ParseError("Could not extract a book_id from the link; try another link or paste the PC web page address directly")


def parse(text: str) -> dict:
    """Entry point: returns ``{"book_id": "..."}``."""
    return {"book_id": resolve_book_id(text)}


if __name__ == "__main__":
    sample = sys.argv[1] if len(sys.argv) > 1 else (
        "推荐一部好书《无人清白》https://changdunovel.com/t/ZPJkJpLOb-M/"
    )
    try:
        result = parse(sample)
    except ParseError as exc:
        print(json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False))
        raise SystemExit(1)
    print(json.dumps({"success": True, "book_id": result["book_id"]},
                     ensure_ascii=False))
