# -*- coding: utf-8 -*-
"""Vietnamese translation worker, run inside one tmux session.

Usage (started by core/translator.py, one process per tmux session):

    python core/translate_worker.py <job_dir> <worker_number>

Every worker of a job shares the same job directory:

    job.json           job settings (model, effort, Claude binary, ...)
    units.json         list of units: [{"i": 0, "kind": "header"|"chapter", "title": ...}]
    src/00001.txt      Chinese source text of each unit
    claim/00001        created atomically by the worker that takes the unit
    out/00001.txt      Vietnamese translation (written atomically when done)
    err/00001.txt      last error, when the unit failed every attempt
    log/worker-1.log   this worker's log (also printed to the tmux pane)
    STOP               when present, workers finish the current unit and exit

Workers pull the next unclaimed unit, so they share the load evenly and a
job can be resumed with any number of workers. Only the standard library is
used, so the worker does not depend on the app's virtual environment.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

MAX_ATTEMPTS = 3
CALL_TIMEOUT_SECONDS = 900
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n```\s*$", re.DOTALL)
TRAILING_BLOCK_RE = re.compile(r"\n```[a-zA-Z0-9_-]*\n.*?\n```\s*$", re.DOTALL)

CHAPTER_PROMPT = (
    "You are a professional Chinese-to-Vietnamese literary translator for web novels. "
    "Translate the text the user sends into natural, fluent Vietnamese, the way readers of "
    "Vietnamese translations of Chinese web novels expect. Render Chinese personal names, "
    "place names, sect names and titles in Sino-Vietnamese (Han-Viet). Translate everything "
    "completely: do not summarize, skip, censor or add content. Keep the structure: the first "
    "line is the chapter title, then one output paragraph per input paragraph, separated by a "
    "blank line. Output ONLY the Vietnamese text: no notes, no explanations, no preamble, no "
    "code fences, no markdown."
)

HEADER_PROMPT = (
    "You are a professional Chinese-to-Vietnamese translator for web novels. The user sends "
    "the information header of a novel file (title, author, rating, word count, status, "
    "chapter count, and maybe a synopsis). Translate all of it into Vietnamese, including the "
    "field labels. Render the book title and names in Sino-Vietnamese (Han-Viet) where that "
    "is the convention. Keep separator lines made of '=' or '-' exactly as they are, keep the "
    "line layout, and keep any line wrapped in 【 】 wrapped in 【 】. Output ONLY the translated "
    "text: no notes, no preamble, no code fences, no markdown."
)


def _now() -> str:
    return time.strftime("%H:%M:%S")


class Worker:
    def __init__(self, job_dir: Path, number: int) -> None:
        self.job_dir = job_dir
        self.number = number
        self.job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
        self.units = json.loads((job_dir / "units.json").read_text(encoding="utf-8"))
        for name in ("claim", "out", "err", "log"):
            (job_dir / name).mkdir(exist_ok=True)
        self.log_path = job_dir / "log" / f"worker-{number}.log"

    # ------------------------------------------------------------------ utils
    def log(self, message: str) -> None:
        line = f"[{_now()}] worker {self.number}: {message}"
        print(line, flush=True)
        try:
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass

    def _path(self, folder: str, index: int, suffix: str = ".txt") -> Path:
        return self.job_dir / folder / f"{index:05d}{suffix}"

    def _write_atomic(self, path: Path, text: str) -> None:
        tmp = path.with_name(path.name + f".tmp{os.getpid()}")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def stop_requested(self) -> bool:
        return (self.job_dir / "STOP").exists()

    def claim_next(self):
        """Atomically claim the next unit that nobody has finished or taken."""
        for unit in self.units:
            index = int(unit["i"])
            if self._path("out", index).exists():
                continue
            claim = self._path("claim", index, "")
            try:
                fd = os.open(str(claim), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                continue
            with os.fdopen(fd, "w") as fh:
                fh.write(f"worker {self.number} pid {os.getpid()} at {int(time.time())}\n")
            return unit
        return None

    # ------------------------------------------------------------ translation
    def _command(self, system_prompt: str) -> list:
        return [
            self.job.get("claude_bin") or "claude",
            "-p",
            "--model", self.job.get("model") or "sonnet",
            "--effort", self.job.get("effort") or "low",
            "--tools", "",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--no-session-persistence",
            "--system-prompt", system_prompt,
        ]

    @staticmethod
    def clean_output(text: str) -> str:
        text = (text or "").strip()
        match = FENCE_RE.match(text)
        if match:  # the whole answer wrapped in a code fence
            text = match.group(1).strip()
        # A trailing fenced block (e.g. a status block a global CLAUDE.md asks for)
        # is never part of the translation.
        text = TRAILING_BLOCK_RE.sub("", text).strip()
        return text

    @staticmethod
    def looks_untranslated(source: str, output: str) -> bool:
        if not output:
            return True
        source_cjk = len(CJK_RE.findall(source))
        output_cjk = len(CJK_RE.findall(output))
        # A real translation keeps at most a few Chinese characters (e.g. in 【 】 titles).
        return source_cjk > 50 and output_cjk > source_cjk * 0.2

    @staticmethod
    def claude_env() -> dict:
        """The environment for `claude -p`, without variables of a parent Claude Code session.

        If the app was started from inside Claude Code (or tmux inherited such a
        session's environment), variables like CLAUDE_EFFORT or CLAUDECODE would
        change how the translation calls run.
        """
        env = dict(os.environ)
        for key in list(env):
            if key in ("CLAUDECODE", "CLAUDE_EFFORT", "CLAUDE_PID") or key.startswith("CLAUDE_CODE_"):
                env.pop(key, None)
        return env

    def translate(self, unit: dict) -> str:
        index = int(unit["i"])
        source = self._path("src", index).read_text(encoding="utf-8")
        prompt = HEADER_PROMPT if unit.get("kind") == "header" else CHAPTER_PROMPT
        result = subprocess.run(
            self._command(prompt),
            input=source,
            capture_output=True,
            text=True,
            timeout=CALL_TIMEOUT_SECONDS,
            cwd=str(self.job_dir),
            env=self.claude_env(),
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[-500:]
            raise RuntimeError(f"claude exited with code {result.returncode}: {detail}")
        output = self.clean_output(result.stdout)
        if self.looks_untranslated(source, output):
            raise RuntimeError("the answer was empty or still mostly Chinese")
        return output

    # -------------------------------------------------------------------- run
    def run(self) -> int:
        total = len(self.units)
        self.log(f"started (model={self.job.get('model')}, effort={self.job.get('effort')}, "
                 f"{total} units in job)")
        translated = failed = 0
        while not self.stop_requested():
            unit = self.claim_next()
            if unit is None:
                break
            index = int(unit["i"])
            label = unit.get("title") or ("book header" if unit.get("kind") == "header"
                                          else f"unit {index}")
            for attempt in range(1, MAX_ATTEMPTS + 1):
                started = time.time()
                try:
                    text = self.translate(unit)
                except subprocess.TimeoutExpired:
                    error = f"timed out after {CALL_TIMEOUT_SECONDS}s"
                except Exception as exc:  # noqa: BLE001 - logged and retried
                    error = str(exc) or exc.__class__.__name__
                else:
                    self._write_atomic(self._path("out", index), text)
                    err_path = self._path("err", index)
                    if err_path.exists():
                        err_path.unlink()
                    translated += 1
                    done = sum(1 for _ in (self.job_dir / "out").glob("*.txt"))
                    self.log(f"done #{index} {label} in {time.time() - started:.0f}s "
                             f"({done}/{total} in job)")
                    break
                self.log(f"attempt {attempt}/{MAX_ATTEMPTS} failed for #{index} {label}: {error}")
                if attempt < MAX_ATTEMPTS:
                    time.sleep(5 * attempt)
            else:
                failed += 1
                self._write_atomic(self._path("err", index), error)
                # The claim stays, so other workers skip this unit until the job restarts.
        reason = "stop requested" if self.stop_requested() else "no units left"
        self.log(f"finished ({reason}): {translated} translated, {failed} failed")
        return 0


def main(argv: list) -> int:
    if len(argv) != 3:
        print("usage: translate_worker.py <job_dir> <worker_number>", file=sys.stderr)
        return 2
    return Worker(Path(argv[1]).resolve(), int(argv[2])).run()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
