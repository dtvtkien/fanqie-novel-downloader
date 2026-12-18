"""
Vietnamese read-aloud for the reader page, using a local VieNeu-TTS install.

The app starts ``core/vieneu_server.py`` with VieNeu's own Python the first time
speech is needed, then forwards text to it and caches the WAV replies in memory.
The server exits when the app does.

Where VieNeu is looked for, in order:
  FANQIE_VIENEU_HOME / VIENEU_HOME,
  ~/Library/Application Support/akit-tts/vieneu,
  ~/Library/Application Support/novel-reader/tts.
A home needs ``.venv/bin/python`` and ``models/{v3turbo,codec}``.

FANQIE_TTS_PORT sets the server's port on 127.0.0.1 (default 8827).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import List, Optional

SERVER_SCRIPT = Path(__file__).resolve().parent / "vieneu_server.py"
CACHE_ITEMS = 160          # about 15-25 minutes of speech
MAX_CHARS = 1500


class TtsError(Exception):
    """A user-facing read-aloud error."""


def _candidates() -> List[Path]:
    home = Path.home() / "Library" / "Application Support"
    found = [os.environ.get("FANQIE_VIENEU_HOME"), os.environ.get("VIENEU_HOME"),
             str(home / "akit-tts" / "vieneu"), str(home / "novel-reader" / "tts")]
    return [Path(p) for p in found if p]


def _installed(home: Path) -> bool:
    return ((home / ".venv" / "bin" / "python").exists()
            and (home / "models" / "v3turbo").is_dir()
            and (home / "models" / "codec").is_dir())


class VieneuTts:
    def __init__(self, log_dir: Path):
        self.port = int(os.environ.get("FANQIE_TTS_PORT", "8827"))
        self.log_path = Path(log_dir) / "tts-server.log"
        self.home: Optional[Path] = next((p for p in _candidates() if _installed(p)), None)
        self._proc: Optional[subprocess.Popen] = None
        self._start_lock = threading.Lock()
        self._cache: "OrderedDict[str, bytes]" = OrderedDict()
        self._cache_lock = threading.Lock()
        self._voices: Optional[dict] = None
        self._last_error = ""

    # ------------------------------------------------------------------ server
    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def _healthy(self) -> bool:
        try:
            with urllib.request.urlopen(self._url("/health"), timeout=1.5) as r:
                return json.load(r).get("engine") == "vieneu"
        except (OSError, ValueError):
            return False

    def status(self) -> dict:
        running = self._healthy()
        return {
            "engine": "vieneu",
            "installed": self.home is not None,
            "running": running,
            "starting": bool(self._proc and self._proc.poll() is None and not running),
            "home": str(self.home) if self.home else None,
            "error": self._last_error or (None if self.home else
                                          "VieNeu-TTS is not installed (see README: Read aloud)."),
        }

    def ensure_started(self, wait: float = 60.0) -> None:
        if self._healthy():
            return
        if self.home is None:
            raise TtsError("VieNeu-TTS is not installed on this machine (see README: Read aloud).")
        with self._start_lock:
            if self._healthy():
                return
            if not (self._proc and self._proc.poll() is None):
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                env = {k: v for k, v in os.environ.items()
                       if k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")}
                env.update({"VIENEU_HOME": str(self.home), "TTS_PORT": str(self.port),
                            "TTS_PARENT": str(os.getpid()), "HF_HUB_OFFLINE": "1"})
                log = open(self.log_path, "ab")
                self._proc = subprocess.Popen(
                    [str(self.home / ".venv" / "bin" / "python"), str(SERVER_SCRIPT)],
                    env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                    cwd=str(self.log_path.parent), start_new_session=True)
                log.close()
            deadline = time.time() + wait
            while time.time() < deadline:
                if self._healthy():
                    self._last_error = ""
                    return
                if self._proc.poll() is not None:
                    self._last_error = (f"The VieNeu server exited (code {self._proc.returncode}); "
                                        f"see {self.log_path}")
                    raise TtsError(self._last_error)
                time.sleep(0.4)
            raise TtsError("The VieNeu server is still loading; try again in a moment.")

    def start_in_background(self) -> None:
        threading.Thread(target=self._quiet_start, daemon=True).start()

    def _quiet_start(self) -> None:
        try:
            self.ensure_started()
        except TtsError:
            pass

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    # ------------------------------------------------------------------ speech
    def voices(self) -> dict:
        if self._voices is None:
            self.ensure_started()
            with urllib.request.urlopen(self._url("/voices"), timeout=10) as r:
                self._voices = json.load(r)
        return self._voices

    def synth(self, text: str, voice: str = "") -> bytes:
        text = " ".join(str(text or "").split())
        if not text:
            raise TtsError("Nothing to read.")
        if len(text) > MAX_CHARS:
            raise TtsError(f"Text is longer than {MAX_CHARS} characters.")
        key = hashlib.sha1(f"{voice}\n{text}".encode("utf-8")).hexdigest()
        with self._cache_lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        self.ensure_started()
        body = json.dumps({"text": text, "voice": voice or None}).encode("utf-8")
        request = urllib.request.Request(self._url("/synth"), data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=120) as r:
                audio = r.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise TtsError(f"VieNeu could not read this text: {detail}") from exc
        except OSError as exc:
            raise TtsError(f"VieNeu server unreachable: {exc}") from exc
        with self._cache_lock:
            self._cache[key] = audio
            while len(self._cache) > CACHE_ITEMS:
                self._cache.popitem(last=False)
        return audio


if __name__ == "__main__":  # python -m core.tts "Xin chào" > out.wav
    tts = VieneuTts(Path(__file__).resolve().parent.parent / "downloads" / ".tts")
    sys.stdout.buffer.write(tts.synth(" ".join(sys.argv[1:]) or "Xin chào."))
