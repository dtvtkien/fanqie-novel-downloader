#!/usr/bin/env python3
"""
Local Vietnamese text-to-speech server built on VieNeu-TTS v3 Turbo (CPU, ONNX int8).

It runs with the VieNeu virtualenv's Python, not the app's, and the app starts it
on demand (see core/tts.py):

    <VIENEU_HOME>/.venv/bin/python core/vieneu_server.py

    VIENEU_HOME   folder holding .venv/ and models/{v3turbo,codec}
    TTS_PORT      port on 127.0.0.1 (default 8827)
    TTS_PARENT    pid to follow: the server exits when that process is gone

Routes (127.0.0.1 only):
    GET  /health  -> {"ok": true, "engine": "vieneu", "pid": ...}
    GET  /voices  -> {"voices": [{"name", "description", "gender", "accent"}]}
    POST /synth   -> body {"text", "voice"?}; returns audio/wav (16-bit mono)
"""
from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path(os.environ["VIENEU_HOME"])
MODELS = HOME / "models"
PORT = int(os.environ.get("TTS_PORT", "8827"))
DEFAULT_VOICE = "Hải Đăng"
MAX_CHARS = 1500

# The SDK looks for the codec in the Hugging Face cache, whose symlinked files
# ONNX Runtime refuses to open; point it at the plain copy in models/codec.
import vieneu._v3_turbo_engine.onnx_runtime_lite as _rt  # noqa: E402

_original_fetch = _rt.OnnxV3LiteEngine._fetch
_rt.OnnxV3LiteEngine._fetch = staticmethod(
    lambda repo, files, sub: (MODELS / "codec") if repo == _rt._CODEC_REPO
    else _original_fetch(repo, files, sub))

import numpy as np  # noqa: E402
import vieneu  # noqa: E402
from vieneu import Vieneu  # noqa: E402


def load_voices() -> list[dict]:
    try:
        path = Path(vieneu.__file__).parent / "assets" / "voices_v3_turbo.json"
        presets = json.loads(path.read_text("utf-8")).get("presets", {})
    except (OSError, ValueError):
        presets = {DEFAULT_VOICE: {}}
    voices = []
    for name, meta in presets.items():
        description = str((meta or {}).get("description", ""))
        parts = [p.strip() for p in description.split("·")]
        voices.append({
            "name": name,
            "description": description,
            "gender": {"Nam": "male", "Nữ": "female"}.get(parts[0] if parts else ""),
            "accent": {"Bắc": "north", "Trung": "central", "Nam": "south"}.get(
                parts[1] if len(parts) > 1 else ""),
        })
    voices.sort(key=lambda v: (v["name"] != DEFAULT_VOICE, v["name"]))
    return voices


def to_wav(samples, rate: int) -> bytes:
    pcm = (np.clip(np.asarray(samples, dtype=np.float32).reshape(-1), -1.0, 1.0)
           * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def main() -> None:
    started = time.time()
    backbone = MODELS / "v3turbo"
    tts = Vieneu(mode="v3turbo", precision="int8", backbone_repo=str(backbone),
                 onnx_dir=str(backbone / "onnx_int8"))
    voices = load_voices()
    names = {v["name"] for v in voices}
    lock = threading.Lock()  # the ONNX sessions are not safe across threads

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body=b"", ctype="application/json"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, {"ok": True, "engine": "vieneu", "pid": os.getpid()})
            if self.path == "/voices":
                return self._send(200, {"voices": voices, "default": DEFAULT_VOICE})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/synth":
                return self._send(404, {"error": "not found"})
            try:
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad json"})
            text = str(data.get("text", "")).strip()
            if not text or len(text) > MAX_CHARS:
                return self._send(400, {"error": f"text must be 1-{MAX_CHARS} characters"})
            voice = data.get("voice") if data.get("voice") in names else DEFAULT_VOICE
            try:
                t = time.time()
                with lock:
                    audio = tts.infer(text, voice=voice)
                rate = getattr(tts, "sample_rate", None) or 48000
                body = to_wav(audio, rate)
                sys.stderr.write(f"synth {len(text)} chars in {time.time() - t:.2f}s\n")
            except Exception as exc:  # keep serving
                sys.stderr.write(f"synth failed: {exc!r}\n")
                return self._send(500, {"error": str(exc)})
            self._send(200, body, "audio/wav")

    parent = int(os.environ.get("TTS_PARENT") or 0)
    if parent:
        def follow_parent():
            while True:
                time.sleep(2)
                try:
                    os.kill(parent, 0)
                except OSError:
                    os._exit(0)
        threading.Thread(target=follow_parent, daemon=True).start()

    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"vieneu ready on 127.0.0.1:{PORT} (loaded in {time.time() - started:.1f}s)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
