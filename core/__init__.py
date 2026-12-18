# -*- coding: utf-8 -*-
"""Core package of fanqie-novel-downloader.

Module layout:

* :mod:`core.parser`    -- link / share-text parsing, extracts the book_id
* :mod:`core.decryptor` -- awesome-font private-use-area font decryption (for the web channel)
* :mod:`core.appapi`    -- APP content API (anonymous device + signature + AES decryption, can download whole books)
* :mod:`core.crawler`   -- metadata, chapter list, content fetching and TXT export
"""

from .appapi import AppApiError, FanqieAppApi, parse_chapter_xhtml  # noqa: F401
from .crawler import (  # noqa: F401
    ChapterUnavailable,
    CrawlerError,
    FanqieCrawler,
    download_book,
    download_by_input,
)
from .decryptor import decrypt_text, has_obfuscation  # noqa: F401
from .parser import ParseError, extract_first_url, parse, resolve_book_id  # noqa: F401

__all__ = [
    "ParseError",
    "CrawlerError",
    "ChapterUnavailable",
    "AppApiError",
    "FanqieAppApi",
    "parse_chapter_xhtml",
    "FanqieCrawler",
    "download_book",
    "download_by_input",
    "decrypt_text",
    "has_obfuscation",
    "parse",
    "resolve_book_id",
    "extract_first_url",
]

__version__ = "1.1.0"
