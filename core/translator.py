# -*- coding: utf-8 -*-
"""Translate an exported TXT book to Vietnamese with several Claude sessions in tmux.

How it works
------------
1. The exported TXT (``downloads/<book>.txt``) is split into units: the book
   header (title, author, synopsis...) and one unit per chapter (``【title】``).
2. A job directory ``downloads/.vi-jobs/<job id>/`` holds the source of every
   unit, plus the translations as they arrive (see core/translate_worker.py).
3. ``start()`` opens N tmux sessions (``fanqie-vi-<id>-1`` ... ``-N``). Each runs
   ``core/translate_worker.py``, which pulls the next free unit and translates
   it with ``claude -p --model sonnet --effort low``.
4. ``status()`` counts finished units; when every unit is done (or the workers
   have stopped), it assembles ``downloads/<book>.vi.txt``.

A job is resumable: starting it again only translates the units still missing.

Settings (environment variables)
--------------------------------
FANQIE_VI_WORKERS   default number of tmux sessions (3)
FANQIE_VI_MODEL     Claude model alias (sonnet)
FANQIE_VI_EFFORT    Claude effort level (low)
FANQIE_CLAUDE_BIN   path of the claude CLI (found on PATH by default)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

WORKER_SCRIPT = Path(__file__).resolve().parent / "translate_worker.py"
JOBS_FOLDER = ".vi-jobs"
SESSION_PREFIX = "fanqie-vi-"
MAX_WORKERS = 8

HEADING_RE = re.compile(r"^【(.+)】$")
EQ_LINE = "=" * 46
DASH_LINE = "-" * 46

# Environment variables passed to the tmux sessions, so `claude` runs with the
# same account and PATH as the server (a running tmux server would otherwise
# use its own global environment).
_PASS_ENV_PREFIXES = ("ANTHROPIC_",)
_PASS_ENV_NAMES = ("CLAUDE_CONFIG_DIR", "PATH", "HOME", "LANG", "LC_ALL", "HTTPS_PROXY",
                   "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")


class TranslateError(Exception):
    """The translation could not be started or read; the message is user-facing."""


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def default_workers() -> int:
    return max(1, min(MAX_WORKERS, _env_int("FANQIE_VI_WORKERS", 3)))


def find_claude() -> Optional[str]:
    configured = os.environ.get("FANQIE_CLAUDE_BIN", "").strip()
    if configured:
        return configured if os.access(configured, os.X_OK) else None
    found = shutil.which("claude")
    if found:
        return found
    for candidate in (Path.home() / ".local/bin/claude",
                      Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")):
        if os.access(str(candidate), os.X_OK):
            return str(candidate)
    return None


def find_tmux() -> Optional[str]:
    found = shutil.which("tmux")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/usr/bin/tmux"):
        if os.access(candidate, os.X_OK):
            return candidate
    return None


# --------------------------------------------------------------------------- #
# Splitting the exported TXT
# --------------------------------------------------------------------------- #
# Bump when split_book changes how a TXT is cut into units, so older jobs are
# re-split on their next start (translations of unchanged chapters are kept).
SPLIT_VERSION = 2


def split_book(text: str) -> Tuple[str, List[Tuple[str, List[str]]]]:
    """Split an exported TXT into ``(header_text, [(chapter_title, paragraphs)])``."""
    lines = text.replace("\r\n", "\n").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()

    # Footer: "=====" / "Exported by ..." / "=====".
    if len(lines) >= 3 and lines[-1] == EQ_LINE and lines[-3] == EQ_LINE:
        lines = lines[:-3]

    header_end = 0
    if lines and lines[0] == EQ_LINE:
        try:
            header_end = lines.index(EQ_LINE, 1) + 1
        except ValueError:
            header_end = 0
        # Optional synopsis: "【Synopsis】", text, "", "-----" right after the metadata.
        k = header_end
        while k < len(lines) and not lines[k].strip():
            k += 1
        if k < len(lines) and HEADING_RE.match(lines[k]):
            for d in range(k + 1, len(lines)):
                if HEADING_RE.match(lines[d]):
                    break
                if lines[d] == DASH_LINE:
                    header_end = d + 1
                    break

    header_lines = lines[:header_end]
    chapters: List[Tuple[str, List[str]]] = []
    current: Optional[Tuple[str, List[str]]] = None
    for line in lines[header_end:]:
        # Headings start at column 0; an indented "　　【…】" is a paragraph of the chapter.
        match = None if line[:1].isspace() else HEADING_RE.match(line.rstrip())
        if match:
            current = (match.group(1).strip(), [])
            chapters.append(current)
            continue
        paragraph = line.strip().strip("\u3000").strip()
        if not paragraph:
            continue
        if current is None:
            header_lines.append(line)
        else:
            current[1].append(paragraph)

    header = "\n".join(header_lines).strip()
    return header, chapters


# --------------------------------------------------------------------------- #
# Manager
# --------------------------------------------------------------------------- #
class Translator:
    """Starts, watches and stops the tmux translation jobs of one downloads folder."""

    def __init__(self, download_dir: Path) -> None:
        self.download_dir = Path(download_dir).resolve()
        self.jobs_dir = self.download_dir / JOBS_FOLDER
        self._lock = threading.Lock()

    # ----------------------------------------------------------- names/paths
    def _source_path(self, filename: str) -> Path:
        name = Path(str(filename or "")).name
        if (not name or name != filename or not name.lower().endswith(".txt")
                or name.lower().endswith(".vi.txt")):
            raise TranslateError("Pick a downloaded Chinese TXT file to translate.")
        path = self.download_dir / name
        if not path.is_file():
            raise TranslateError("The downloaded TXT file was not found. Download the book first.")
        return path

    @staticmethod
    def job_id(filename: str) -> str:
        return hashlib.sha1(filename.encode("utf-8")).hexdigest()[:10]

    def _job_dir(self, filename: str) -> Path:
        return self.jobs_dir / self.job_id(filename)

    @staticmethod
    def output_name(filename: str) -> str:
        return filename[:-4] + ".vi.txt"

    def _session_names(self, filename: str, workers: int) -> List[str]:
        return [f"{SESSION_PREFIX}{self.job_id(filename)}-{n}" for n in range(1, workers + 1)]

    # ------------------------------------------------------------------ tmux
    def _tmux(self, *args: str) -> subprocess.CompletedProcess:
        tmux = find_tmux()
        if not tmux:
            raise TranslateError("tmux is not installed. Install it first (macOS: brew install tmux).")
        return subprocess.run([tmux, *args], capture_output=True, text=True, timeout=15)

    def _live_sessions(self, filename: str) -> List[str]:
        if not find_tmux():
            return []
        result = self._tmux("list-sessions", "-F", "#{session_name}")
        if result.returncode != 0:  # no tmux server running
            return []
        prefix = f"{SESSION_PREFIX}{self.job_id(filename)}-"
        return sorted(name for name in result.stdout.split() if name.startswith(prefix))

    @staticmethod
    def _session_env() -> List[str]:
        args: List[str] = []
        for key, value in os.environ.items():
            if key in _PASS_ENV_NAMES or key.startswith(_PASS_ENV_PREFIXES):
                args += ["-e", f"{key}={value}"]
        return args

    # ------------------------------------------------------------------- job
    def _prepare(self, source: Path, job_dir: Path, claude_bin: str) -> dict:
        """Create the job (first start) or reuse it (resume). Returns job.json."""
        job_file = job_dir / "job.json"
        source_hash = _file_hash(source)
        reuse: Dict[str, str] = {}
        if job_file.is_file():
            job = json.loads(job_file.read_text(encoding="utf-8"))
            if job.get("source_hash") != source_hash or job.get("split_version") != SPLIT_VERSION:
                # The book was downloaded again (maybe with more chapters), or the
                # splitter changed: rebuild the units, but keep every translation
                # whose Chinese text is unchanged.
                reuse = _finished_translations(job_dir)
                shutil.rmtree(job_dir, ignore_errors=True)
            else:
                job.update({"claude_bin": claude_bin,
                            "model": os.environ.get("FANQIE_VI_MODEL", "").strip() or "sonnet",
                            "effort": os.environ.get("FANQIE_VI_EFFORT", "").strip() or "low"})
                job_file.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
                return job

        header, chapters = split_book(source.read_text(encoding="utf-8-sig"))
        if not chapters:
            raise TranslateError("No chapters were found in the TXT file, so there is nothing to translate.")
        for name in ("src", "out", "err", "claim", "log"):
            (job_dir / name).mkdir(parents=True, exist_ok=True)

        units = []
        if header:
            units.append({"i": 0, "kind": "header", "title": "Book header"})
            (job_dir / "src" / "00000.txt").write_text(header, encoding="utf-8")
        for number, (title, paragraphs) in enumerate(chapters, start=1):
            units.append({"i": number, "kind": "chapter", "title": title})
            body = "\n\n".join([title] + paragraphs)
            (job_dir / "src" / f"{number:05d}.txt").write_text(body, encoding="utf-8")
        for unit in units:
            name = f"{int(unit['i']):05d}.txt"
            src_text = (job_dir / "src" / name).read_text(encoding="utf-8")
            previous = reuse.get(_text_hash(src_text))
            if previous is not None:
                (job_dir / "out" / name).write_text(previous, encoding="utf-8")
        (job_dir / "units.json").write_text(json.dumps(units, ensure_ascii=False, indent=1),
                                            encoding="utf-8")
        job = {
            "source": source.name,
            "source_hash": source_hash,
            "split_version": SPLIT_VERSION,
            "created_at": int(time.time()),
            "claude_bin": claude_bin,
            "model": os.environ.get("FANQIE_VI_MODEL", "").strip() or "sonnet",
            "effort": os.environ.get("FANQIE_VI_EFFORT", "").strip() or "low",
        }
        job_file.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        return job

    def start(self, filename: str, workers: Optional[int] = None) -> dict:
        source = self._source_path(filename)
        workers = max(1, min(MAX_WORKERS, int(workers or default_workers())))
        if not find_tmux():
            raise TranslateError("tmux is not installed. Install it first (macOS: brew install tmux).")
        claude_bin = find_claude()
        if not claude_bin:
            raise TranslateError("The claude CLI was not found. Install Claude Code and sign in, "
                                 "or set FANQIE_CLAUDE_BIN to its path.")
        with self._lock:
            if self._live_sessions(filename):
                return self.status(filename)
            job_dir = self._job_dir(filename)
            job_dir.mkdir(parents=True, exist_ok=True)
            job = self._prepare(source, job_dir, claude_bin)
            job_dir = self._job_dir(filename)  # _prepare may have recreated it

            # No worker is alive, so every claim and error left over is stale:
            # clear them so unfinished and failed units are tried again.
            for folder in ("claim", "err"):
                for path in (job_dir / folder).glob("*"):
                    if not (job_dir / "out" / f"{path.stem}.txt").exists() or folder == "err":
                        path.unlink(missing_ok=True)
            (job_dir / "STOP").unlink(missing_ok=True)
            job["workers"] = workers
            job["started_at"] = int(time.time())
            (job_dir / "job.json").write_text(json.dumps(job, ensure_ascii=False, indent=2),
                                              encoding="utf-8")

            env_args = self._session_env()
            for number, session in enumerate(self._session_names(filename, workers), start=1):
                command = (f"{_shell_quote(sys.executable)} {_shell_quote(str(WORKER_SCRIPT))} "
                           f"{_shell_quote(str(job_dir))} {number}")
                result = self._tmux("new-session", "-d", "-s", session, "-c", str(job_dir),
                                    *env_args, command)
                if result.returncode != 0:
                    raise TranslateError(f"Could not start tmux session {session}: "
                                         f"{(result.stderr or '').strip()}")
        return self.status(filename)

    def stop(self, filename: str) -> dict:
        self._source_path(filename)
        job_dir = self._job_dir(filename)
        if job_dir.is_dir():
            (job_dir / "STOP").write_text("stop\n", encoding="utf-8")
        for session in self._live_sessions(filename):
            self._tmux("kill-session", "-t", session)
        return self.status(filename)

    # ---------------------------------------------------------------- status
    def status(self, filename: str) -> dict:
        source = self._source_path(filename)
        job_dir = self._job_dir(filename)
        sessions = self._live_sessions(filename)
        result = {
            "filename": filename,
            "state": "idle",
            "done": 0,
            "failed": 0,
            "total": 0,
            "percent": 0,
            "workers": 0,
            "sessions": sessions,
            "attach": [f"tmux attach -t {name}" for name in sessions],
            "output": None,
            "message": "",
            "recent": [],
        }
        if not (job_dir / "units.json").is_file():
            result["message"] = "Not started yet."
            return result

        job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
        if job.get("source_hash") != _file_hash(source):
            result["message"] = ("The book was downloaded again. Start the translation to update it; "
                                 "chapters already translated are reused.")
            return result
        units = json.loads((job_dir / "units.json").read_text(encoding="utf-8"))
        total = len(units)
        done = sum(1 for u in units if (job_dir / "out" / f"{int(u['i']):05d}.txt").exists())
        failed = sum(1 for u in units
                     if (job_dir / "err" / f"{int(u['i']):05d}.txt").exists()
                     and not (job_dir / "out" / f"{int(u['i']):05d}.txt").exists())
        result.update({
            "done": done, "failed": failed, "total": total,
            "percent": int(done * 100 / total) if total else 0,
            "workers": int(job.get("workers") or 0),
            "recent": self._recent_log(job_dir),
        })

        output_name = self.output_name(filename)
        if sessions:
            result["state"] = "running"
            result["message"] = (f"Translating with {len(sessions)} Claude session(s): "
                                 f"{done}/{total} done" + (f", {failed} failed" if failed else ""))
            return result

        if done == 0 and failed == 0:
            result["state"] = "stopped"
            result["message"] = "Stopped before any chapter was translated."
            return result

        self._assemble(job_dir, units, self.download_dir / output_name)
        result["output"] = output_name
        if done == total:
            result["state"] = "done"
            result["message"] = f"Translation finished: {total} parts in Vietnamese."
        else:
            result["state"] = "partial"
            missing = total - done
            result["message"] = (f"Workers stopped with {missing} part(s) not translated"
                                 + (f" ({failed} failed)" if failed else "")
                                 + ". Untranslated chapters are kept in Chinese in the file;"
                                 " start again to retry them.")
        return result

    @staticmethod
    def _recent_log(job_dir: Path, limit: int = 6) -> List[str]:
        lines: List[str] = []
        for log in sorted((job_dir / "log").glob("worker-*.log")):
            try:
                lines.extend(log.read_text(encoding="utf-8").splitlines()[-limit:])
            except OSError:
                continue
        lines.sort()  # every line starts with [HH:MM:SS]
        return lines[-limit:]

    @staticmethod
    def _assemble(job_dir: Path, units: list, target: Path) -> None:
        # Rebuilt on every call (only a few hundred KB), so the file always
        # matches the translated units, even after a resume or a re-download.
        outs = [job_dir / "out" / f"{int(u['i']):05d}.txt" for u in units]
        parts: List[str] = []
        for unit, out in zip(units, outs):
            translated = out.read_text(encoding="utf-8").strip() if out.exists() else ""
            if unit.get("kind") == "header":
                if translated:
                    parts.append(translated)
                else:
                    parts.append((job_dir / "src" / out.name).read_text(encoding="utf-8").strip())
                parts.append("")
                continue
            if translated:
                lines = [line.strip() for line in translated.split("\n") if line.strip()]
                title = lines[0].strip("【】 ") if lines else unit.get("title", "")
                paragraphs = lines[1:]
            else:
                source = (job_dir / "src" / out.name).read_text(encoding="utf-8")
                lines = [line.strip() for line in source.split("\n") if line.strip()]
                title = (lines[0] if lines else unit.get("title", "")) + " [chưa dịch]"
                paragraphs = lines[1:]
            parts.append(f"【{title}】\n")
            # Indented like the Chinese export, so a "【…】" line inside a chapter
            # is never read back as a heading.
            parts.append("\n\n".join("\u3000\u3000" + p for p in paragraphs) + "\n")
        parts += [EQ_LINE, "Bản dịch tiếng Việt bằng Claude (fanqie-novel-downloader)", EQ_LINE]

        tmp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text("\n".join(parts) + "\n", encoding="utf-8-sig", newline="\n")
        os.replace(tmp, target)


def _text_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _file_hash(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def _finished_translations(job_dir: Path) -> Dict[str, str]:
    """Map the hash of each translated unit's Chinese source to its translation."""
    found: Dict[str, str] = {}
    for out in (job_dir / "out").glob("*.txt"):
        src = job_dir / "src" / out.name
        try:
            found[_text_hash(src.read_text(encoding="utf-8"))] = out.read_text(encoding="utf-8")
        except OSError:
            continue
    return found


def _shell_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"
