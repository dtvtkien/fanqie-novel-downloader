"""
Books for the reader page: the downloaded TXT files and their Vietnamese editions.

A book is a downloaded Chinese TXT under ``downloads/``. It has up to two editions:

* ``zh``: the TXT itself.
* ``vi``: read live from the translation job (``downloads/.vi-jobs/<id>``) while
  its source is unchanged, so chapters appear as soon as a Claude session finishes
  them; otherwise from ``<book>.vi.txt``. Chapters not translated yet show the
  Chinese text with ``translated: false``.

A ``.vi.txt`` whose Chinese source was deleted is listed as a book with only ``vi``.
Parsed files are cached by (size, mtime).
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .translator import Translator, split_book

UNTRANSLATED_MARK = " [chưa dịch]"
_TITLE_RE = re.compile(r"^\s*(?:Title|Tên truyện|Tên sách)\s*[:：]\s*(.+?)\s*$", re.M)


class LibraryError(Exception):
    """A user-facing error (unknown file, missing edition, bad chapter)."""


class Chapter:
    __slots__ = ("title", "paragraphs", "translated")

    def __init__(self, title: str, paragraphs: List[str], translated: bool = True):
        self.title = title
        self.paragraphs = paragraphs
        self.translated = translated


class Library:
    def __init__(self, download_dir: Path, translator: Translator):
        self.download_dir = Path(download_dir)
        self.translator = translator
        self._cache: Dict[Tuple[str, str], Tuple[tuple, str, List[Chapter]]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ listing
    def books(self) -> List[dict]:
        files = sorted((p for p in self.download_dir.glob("*.txt") if not p.name.startswith(".")),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        names = {p.name for p in files}
        out = []
        for path in files:
            name = path.name
            if name.lower().endswith(".vi.txt"):
                if name[:-7] + ".txt" in names:
                    continue  # listed with its source
                editions = ["vi"]
            else:
                editions = ["zh"] + (["vi"] if self._has_vi(name) else [])
            entry = {"file": name, "editions": editions, "size": path.stat().st_size,
                     "mtime": int(path.stat().st_mtime)}
            try:
                header, chapters = self._load(name, editions[-1])
                entry["title"] = self._title(header, name)
                entry["chapters"] = len(chapters)
                if "vi" in editions:
                    entry["translated"] = sum(1 for c in chapters if c.translated)
                    entry["vi_state"] = self._vi_state(name)
            except Exception as exc:  # a broken file must not hide the others
                entry["title"] = self._title("", name)
                entry["chapters"] = 0
                entry["error"] = str(exc)
            out.append(entry)
        return out

    def book(self, file: str, lang: str) -> dict:
        header, chapters = self._load(self._check_file(file), lang)
        return {
            "file": file,
            "lang": lang,
            "title": self._title(header, file),
            "header": header,
            "editions": self._editions(file),
            "vi_state": self._vi_state(file) if lang == "vi" else None,
            "chapters": [{"i": i, "title": c.title, "translated": c.translated,
                          "chars": sum(len(p) for p in c.paragraphs)}
                         for i, c in enumerate(chapters)],
        }

    def chapter(self, file: str, lang: str, index: int) -> dict:
        _, chapters = self._load(self._check_file(file), lang)
        if not 0 <= index < len(chapters):
            raise LibraryError(f"Chapter {index + 1} does not exist (the book has {len(chapters)}).")
        c = chapters[index]
        return {"i": index, "title": c.title, "paragraphs": c.paragraphs,
                "translated": c.translated, "total": len(chapters)}

    # ------------------------------------------------------------------ loading
    def _check_file(self, file: str) -> str:
        name = Path(str(file or "")).name
        if not name or name != file or not name.lower().endswith(".txt") or name.startswith("."):
            raise LibraryError("Unknown book.")
        if not (self.download_dir / name).is_file():
            raise LibraryError("This book is no longer in downloads/.")
        return name

    def _editions(self, file: str) -> List[str]:
        if file.lower().endswith(".vi.txt"):
            return ["vi"]
        return ["zh"] + (["vi"] if self._has_vi(file) else [])

    def _has_vi(self, file: str) -> bool:
        return (self._live_job(file) is not None
                or (self.download_dir / Translator.output_name(file)).is_file())

    def _vi_state(self, file: str) -> Optional[str]:
        if file.lower().endswith(".vi.txt"):
            return "done"
        return "running" if self.translator._live_sessions(file) else None

    def _live_job(self, file: str) -> Optional[Path]:
        """The translation job folder for ``file`` when it matches the current source."""
        if file.lower().endswith(".vi.txt"):
            return None
        job_dir = self.translator._job_dir(file)
        try:
            job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
            source = (self.download_dir / file).read_bytes()
        except (OSError, ValueError):
            return None
        if job.get("source_hash") != hashlib.sha1(source).hexdigest():
            return None
        return job_dir if (job_dir / "units.json").is_file() else None

    def _signature(self, file: str, lang: str) -> tuple:
        def stat(p: Path) -> tuple:
            try:
                s = p.stat()
                return (s.st_size, s.st_mtime_ns)
            except OSError:
                return (None,)
        if lang == "zh":
            return ("zh",) + stat(self.download_dir / file)
        job = self._live_job(file)
        if job is not None:
            outs = sorted((job / "out").glob("*.txt"))
            return ("job", len(outs), max((o.stat().st_mtime_ns for o in outs), default=0),
                    stat(self.download_dir / file))
        vi = file if file.lower().endswith(".vi.txt") else Translator.output_name(file)
        return ("vi",) + stat(self.download_dir / vi)

    def _load(self, file: str, lang: str) -> Tuple[str, List[Chapter]]:
        if lang not in ("zh", "vi"):
            raise LibraryError("Edition must be zh or vi.")
        if lang == "zh" and file.lower().endswith(".vi.txt"):
            raise LibraryError("This book only has the Vietnamese edition.")
        signature = self._signature(file, lang)
        key = (file, lang)
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] == signature:
                return hit[1], hit[2]
        header, chapters = self._parse(file, lang)
        with self._lock:
            self._cache[key] = (signature, header, chapters)
        return header, chapters

    def _parse(self, file: str, lang: str) -> Tuple[str, List[Chapter]]:
        if lang == "zh":
            return self._parse_txt(self.download_dir / file)
        job = self._live_job(file)
        if job is not None:
            return self._parse_job(job)
        vi = file if file.lower().endswith(".vi.txt") else Translator.output_name(file)
        path = self.download_dir / vi
        if not path.is_file():
            raise LibraryError("There is no Vietnamese translation of this book yet.")
        return self._parse_txt(path)

    @staticmethod
    def _parse_txt(path: Path) -> Tuple[str, List[Chapter]]:
        header, chapters = split_book(path.read_text(encoding="utf-8-sig"))
        result = []
        for title, paragraphs in chapters:
            translated = not title.endswith(UNTRANSLATED_MARK)
            if not translated:
                title = title[: -len(UNTRANSLATED_MARK)]
            result.append(Chapter(title, list(paragraphs), translated))
        # The Vietnamese file ends with its own footer line, which split_book keeps.
        if result and result[-1].paragraphs and result[-1].paragraphs[-1].startswith("Bản dịch tiếng Việt bằng Claude"):
            result[-1].paragraphs = [p for p in result[-1].paragraphs[:-1] if not set(p) <= {"="}]
        return header, result

    @staticmethod
    def _parse_job(job: Path) -> Tuple[str, List[Chapter]]:
        units = json.loads((job / "units.json").read_text(encoding="utf-8"))
        header = ""
        chapters: List[Chapter] = []
        for unit in units:
            name = f"{int(unit['i']):05d}.txt"
            out = job / "out" / name
            translated = out.is_file()
            text = (out if translated else job / "src" / name).read_text(encoding="utf-8")
            if unit.get("kind") == "header":
                header = text.strip()
                continue
            lines = [ln.strip().strip("\u3000").strip() for ln in text.split("\n")]
            lines = [ln for ln in lines if ln]
            title = lines[0].strip("【】 ") if lines else unit.get("title", "")
            chapters.append(Chapter(title, lines[1:], translated))
        return header, chapters

    @staticmethod
    def _title(header: str, file: str) -> str:
        match = _TITLE_RE.search(header or "")
        if match:
            return match.group(1)
        stem = file[:-7] if file.lower().endswith(".vi.txt") else file[:-4]
        return stem
