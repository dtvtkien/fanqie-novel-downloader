# 🍅 Fanqie Novel Downloader

A lightweight, locally run Fanqie novel downloader: paste a share link → parse the book info → export a cleanly formatted TXT in one click.
No ads, **no login needed to download the full book** (including App-exclusive books and member/SVIP chapters), no Node.js build chain — just double-click and go.

> Repository: <https://github.com/dtvtkien/fanqie-novel-downloader>
> · Issues: <https://github.com/dtvtkien/fanqie-novel-downloader/issues>
>
> This is an English-language fork of [Jees996/fanqie-novel-downloader](https://github.com/Jees996/fanqie-novel-downloader)
> that adds **one-click Vietnamese translation** with Claude (see below).

## Features

- **Link parsing**: accepts App share text, `changdunovel.com` short links, PC web links, and plain book IDs
- **Book info**: cover, title, author, rating, word count, chapter count, serialization status, synopsis
- **Full-book download**: goes through the Fanqie APP gateway (anonymous device + request signing + AES decryption), so App-exclusive books and member chapters are fully retrievable
- **Live progress**: per-chapter download progress pushed over SSE, shown as a progress bar plus the current chapter title
- **Font decryption**: the `awesome-font` private-use-area mapping (362 characters) for the web channel is built in, as a fallback channel
- **TXT export**: UTF-8 with BOM, so Windows Notepad opens it without garbled text; chapter titles + indented paragraphs
- **Vietnamese translation**: one button translates the downloaded book into Vietnamese with several Claude Sonnet sessions in tmux (see [Translate to Vietnamese](#translate-to-vietnamese))
- **Fully local**: a single FastAPI process + a single-file frontend, Tailwind/Vue3 via CDN, no npm dependency

## Quick start

### Windows

Double-click `run.bat`. The script automatically: checks Python → creates a `.venv` virtual environment → installs dependencies → starts the server → opens the browser.

### macOS / Linux

```bash
chmod +x run.sh
./run.sh
```

### Manual start

```bash
pip install -r requirements.txt
python app.py
```

Open <http://127.0.0.1:8000> in your browser (if it did not open automatically).

## Usage

1. Copy a book's share text or link from the Fanqie Novel App / website. For example (the share text reads roughly "Recommending a great book, 《无人清白》" followed by the link):
   `推荐一部好书《无人清白》https://changdunovel.com/t/ZPJkJpLOb-M/`
2. Paste it into the input box and click **Parse book**
3. After checking the book info, click **Download full book**. To get only part of a long book, set
   **Chapters _from_ to _to_** first (for example 1794 to 1867); the button then reads
   **Download chapters 1794–1867** and the file is named `<title> (ch1794-1867).txt`
4. When the download finishes, click **Save TXT**; the file is saved in the `downloads/` directory
5. Optional: click **Translate to Vietnamese** (see below)

The first download automatically registers an anonymous device (cached in `.fanqie_device.json`) and reuses it afterwards, so it does not register every time.

## Translate to Vietnamese

After a download finishes, the **Translate to Vietnamese** panel appears under it.

1. Choose how many **Sessions** to run (default 3, at most 8) and click **Translate to Vietnamese**.
2. The app splits the book into the header (title, author, synopsis) and one part per chapter, and opens that many
   tmux sessions named `fanqie-vi-<id>-1`, `-2`, ... Each session runs `core/translate_worker.py`, which takes the next
   untranslated chapter and sends it to `claude -p --model sonnet --effort low`, until no chapter is left.
3. The panel shows the progress, the latest worker log lines, and a `tmux attach -t ...` command for each session, so
   you can watch one in a terminal (detach with `Ctrl-b d`).
4. When it finishes, click **Save Vietnamese TXT**. The file is `downloads/<book>.vi.txt`.

Details:

- **Requirements**: `tmux` (macOS: `brew install tmux`) and [Claude Code](https://claude.com/claude-code) installed and
  signed in, so that `claude -p` works in a terminal. Each chapter is one Claude call and counts against your Claude
  plan or API usage. In testing, a chapter of about 2,000 Chinese characters took 15–25 seconds per session.
- **Stop / resume**: **Stop translation** ends the sessions; the file then contains the chapters translated so far, and
  untranslated ones stay in Chinese, marked `[chưa dịch]`. Starting again only translates what is missing, with any
  number of sessions.
- **Re-downloads**: if you download the book again (for example after *Retry failed chapters*), chapters whose Chinese
  text did not change reuse their translation; only new or changed chapters are sent to Claude.
- **Isolation**: the translation calls run with no tools, no MCP servers and no settings files
  (`--tools "" --strict-mcp-config --setting-sources ""`), with a fixed translator system prompt. Names are rendered
  in Sino-Vietnamese (Hán-Việt). Each chapter is translated independently, so a rare name may occasionally be
  rendered differently in different chapters.
- Work files live in `downloads/.vi-jobs/<id>/` (source parts, translations, logs). Deleting that folder restarts the
  translation from scratch.

## Reader and read aloud

Open **http://127.0.0.1:8000/reader** (or **📖 Open the reader** on the main page). It lists every book in
`downloads/` and opens it in Vietnamese when a translation exists, or in Chinese.

- **Chapters** drawer with search, the book info, and a 中 mark on chapters not translated yet. While a
  translation runs, finished chapters appear on their own (the page checks every 15 s).
- **Settings**: five themes, font, size, line spacing, paragraph gap, page width, justify, indent. They are kept
  in the browser, along with the last chapter and paragraph read in each book.
- **Listen** reads the chapter aloud and highlights the paragraph being read: pick the voice, speed (0.8–2×),
  and a sleep timer; it goes on to the next chapter by itself. Click a paragraph to read from there.
  Keys: ← → chapters, Space play/pause, C chapters, S settings.

Read aloud uses **VieNeu-TTS v3 Turbo** running locally (25 Vietnamese voices, about 4× faster than real time on an
Apple-silicon Mac). The app starts `core/vieneu_server.py` with VieNeu's own Python the first time it is needed,
on 127.0.0.1:8827, and stops it when the app exits. It looks for an install in `FANQIE_VIENEU_HOME`, `VIENEU_HOME`,
`~/Library/Application Support/akit-tts/vieneu`, then `~/Library/Application Support/novel-reader/tts`; an install
is a folder with `.venv/` (Python 3.10–3.12 with `pip install vieneu "tokenizers<1"`) and
`models/v3turbo` + `models/codec`:

```bash
python - <<'PY'
from huggingface_hub import snapshot_download
base = "<home>/models"
snapshot_download("pnnbao-ump/VieNeu-TTS-v3-Turbo", local_dir=base + "/v3turbo",
                  ignore_patterns=["gguf/*", "model.safetensors", "update/*", "onnx/*", "onnx_update/*", "*.md"])
snapshot_download("OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano-ONNX", local_dir=base + "/codec")
PY
```

`tokenizers` 1.0 removed `Tokenizer.encode`, which VieNeu 3.8 calls, so keep it below 1.0. Without VieNeu, and
for the Chinese edition, the page uses the system voice (on macOS, “Linh” for Vietnamese).

## Cleanup / uninstall

The one-click cleanup script restores the project to its initial state (it only deletes runtime-generated content and leaves the source untouched):

- **Windows**: double-click `clean.bat` and type `Y` to confirm
- **macOS / Linux**: `./clean.sh`, then type `Y` to confirm

What gets cleaned:

| Item | Description |
| --- | --- |
| `.venv` / `venv` | Virtual environment |
| `__pycache__` / `*.pyc` | Python bytecode cache |
| `downloads/*.txt` | Exported TXT files |
| `.DS_Store` / `Thumbs.db` | System temp files |
| `.fanqie_device.json` | Anonymous device / content key cache |

**Full cleanup**: after cleaning, close the window and simply delete the whole project folder. This tool does not write to the registry, install system services, or modify the global Python, so deleting the folder leaves nothing behind on your system.

## Project structure

```
fanqie-novel-downloader/
├── app.py                 # FastAPI service: parsing / SSE progress / file download / static page
├── core/
│   ├── __init__.py
│   ├── translator.py      # Vietnamese translation: splits the TXT, starts/stops tmux sessions, builds <book>.vi.txt
│   ├── translate_worker.py # runs inside each tmux session: translates chapters with `claude -p`
│   ├── library.py         # books and chapters for the reader (Chinese TXT, live Vietnamese edition)
│   ├── tts.py             # starts the local VieNeu server and forwards read-aloud requests
│   ├── vieneu_server.py   # VieNeu-TTS HTTP server, run with VieNeu's own Python
│   ├── parser.py          # share text, short link, PC link → book_id
│   ├── appapi.py          # APP gateway client: anonymous device + signing + content decryption (primary channel)
│   ├── decryptor.py       # awesome-font private-use-area font decryption (used by the web fallback channel)
│   └── crawler.py         # metadata, table of contents, content fetching, and TXT export
├── static/
│   ├── index.html         # single-file frontend (Tailwind CDN + Vue3 CDN)
│   └── reader.html        # reader page (no external scripts)
├── downloads/             # exported TXT files
├── requirements.txt
├── run.bat                # Windows one-click launcher
├── run.sh                 # Linux / macOS one-click launcher
├── clean.bat              # Windows one-click cleanup
├── clean.sh               # Linux / macOS one-click cleanup
└── README.md
```

## API

| Method | Path | Description |
| --- | --- | --- |
| POST | `/api/parse` | `{"url": "share text or link"}` → book metadata |
| GET | `/api/download/progress?book_id=&start=&end=` | SSE download progress (`start` → `downloading`* → `done` / `error`); optional `start`/`end` = 1-based inclusive chapter range |
| GET | `/api/download/file/{filename}` | Download the exported TXT |
| GET | `/api/health` | Health check |
| GET | `/api/translate/config` | Default and maximum number of translation sessions |
| POST | `/api/translate/start` | `{"filename": "<book>.txt", "workers": 3}` → start or resume the Vietnamese translation |
| GET | `/api/translate/status?filename=` | Translation progress, live tmux sessions, output file when ready |
| POST | `/api/translate/stop` | `{"filename": "<book>.txt"}` → stop the translation sessions |
| GET | `/reader` | Reader page |
| GET | `/api/library` | Books in `downloads/` with their editions and translation progress |
| GET | `/api/reader/book?file=&lang=vi\|zh` | Book info and chapter list |
| GET | `/api/reader/chapter?file=&lang=&i=` | One chapter (0-based `i`): title, paragraphs, `translated` |
| GET | `/api/tts/status?warm=1` | Read-aloud engine state; `warm=1` starts loading VieNeu |
| GET | `/api/tts/voices` | VieNeu voices |
| POST | `/api/tts` | `{"text": "...", "voice": "Hải Đăng"}` → `audio/wav` |

The `/api/translate/*` and `/api/tts*` endpoints require the header `X-Fanqie-UI: 1` (sent by the page). The server answers only to
`Host: 127.0.0.1` / `localhost` and sends no CORS headers, so other websites open in your browser cannot use the API.

## Environment variables (optional)

| Variable | Default | Description |
| --- | --- | --- |
| `PORT` | `8000` | Server port |
| `FANQIE_NO_BROWSER` | unset | Set to `1` to not open the browser automatically |
| `FANQIE_COOKIE` | unset | Fanqie web login cookie (only used by the web fallback channel; the APP channel does not need it) |
| `FANQIE_APP_INTERVAL` | `6.0` | Seconds between two consecutive chapter batches on the APP channel; lower is faster but more likely to be rate-limited |
| `FANQIE_VI_WORKERS` | `3` | Default number of tmux sessions for Vietnamese translation (1–8) |
| `FANQIE_VI_MODEL` | `sonnet` | Claude model used for translation |
| `FANQIE_VI_EFFORT` | `low` | Claude effort level used for translation (`low`, `medium`, `high`, ...) |
| `FANQIE_VIENEU_HOME` | (auto) | Folder of the VieNeu-TTS install used for read aloud |
| `FANQIE_TTS_PORT` | `8827` | Port of the local VieNeu server |
| `FANQIE_BASE_PATH` | (none) | Serve the app under a path, e.g. `/novel`, behind a reverse proxy that keeps the path (a MeOS hub mount) |
| `FANQIE_ALLOWED_HOSTS` | (none) | Extra host names to accept (comma-separated), e.g. the Tailscale name when Tailscale Serve forwards to the app |
| `FANQIE_CLAUDE_BIN` | found on `PATH` | Path of the `claude` CLI |
| `FANQIE_NO_APP_API` | unset | Set to `1` to disable the APP channel and use only the web API (only the first 10 chapters are available; for troubleshooting) |

## How it works

**Primary channel: Fanqie APP gateway (full-book download without login)**

1. `POST i.snssdk.com/service/2/device_register` registers an anonymous device: the request body is encrypted with TTEncrypt
   (gzip + SHA512 + AES-CBC), yielding `device_id` / `install_id`
2. `POST /reading/crypt/registerkey` exchanges a static key for the content decryption key (AES-CBC)
3. `GET /reading/reader/batch_full/v` fetches chapters in batches (up to 30 chapters per batch), with the request headers carrying
   `x-argus` / `x-ladon` / `x-khronos` signatures:
   - `x-argus`: protobuf → encrypted with a Simon-4-72 key derived via SM3 → XOR / byte reversal → AES-CBC
   - `x-ladon`: SPECK-64 encryption of `{ts}-{license_id}-{aid}`
4. The content is AES-CBC-encrypted XHTML; once decrypted it is **plain-text paragraphs** (no font obfuscation)

**Fallback channel: web API**

1. The landing-page API returns book metadata + the plain-text content of the first 10 chapters
2. The table-of-contents API returns all chapter titles and `itemId`s
3. On the PC reading page, `awesome-font` remaps high-frequency characters to the Unicode private use area (PUA);
   `core/decryptor.py` restores the plain text with a precomputed, character-by-character verified 362-entry mapping table
4. TXT layout: title / author / rating / word count / status / synopsis + `【chapter title】` + paragraphs with full-width indentation

**Rate limiting**: the APP gateway limits request frequency per device (back-to-back requests return only 1 chapter or even an empty response),
so requests are sent serially in batches of 30 chapters with a 6-second gap between batches; if a device is invalidated, a new device is registered and the request retried.

## Known limitations

- **APP gateway rate limit**: a full-book download runs at about 30 chapters / 6 seconds (about 1 minute for 350 chapters); going faster gets rate-limited.
  If a device is invalidated, a new one is used automatically; if it keeps failing, try again later
- **Anonymous device registration**: in rare network environments registration may fail; the tool then falls back to the web channel (only the first 10 chapters),
  and the UI states the reason clearly
- **Anti-abuse captcha**: many requests in a short time on the web fallback channel trigger a captcha interstitial; the tool aborts and keeps the chapters already exported.
  Wait a few minutes, then click "Retry failed chapters" in the completion panel to continue
- **Font updates**: if Fanqie changes its web font and new PUA characters are not recognized, the decryptor reports the uncovered characters;
  you can add mappings incrementally via `register_font_map()` (the APP channel is unaffected)
- **APP updates**: the `x-argus` / `x-ladon` signatures and device-registration fields depend on parameters of the current Fanqie APP version,
  and may stop working after Fanqie ships an update; see the next section for symptoms and what to do

## If the signature stops working (important)

The APP API's signing algorithms (`x-argus` / `x-ladon` / TTEncrypt device registration) depend on fixed parameters of the current Fanqie APP version,
and **may stop working after Fanqie ships an update**. Typical symptoms:

- The UI says "APP API unavailable (…)" and falls back to the web channel (only the first 10 chapters)
- Errors such as "chapter API returned an empty response", "content key invalid", or "device registration failed"
- Full books used to download, but suddenly only 10 chapters do

What to do:

1. First check whether it is just temporary rate control: wait a few minutes and retry, or raise `FANQIE_APP_INTERVAL` (for example to `10`) and try again
2. If it still fails, the signature parameters have expired; please open an issue on the GitHub repository:
   <https://github.com/dtvtkien/fanqie-novel-downloader/issues/new/choose>
3. Please include the following (to help locate the problem quickly):
   - Book ID / share link
   - The full error message (the UI message or the output of `python core/appapi.py <book_id>`)
   - Environment: OS, Python version, whether you reinstalled the dependencies
4. If you can capture the auth parameters of the new APP version, you are welcome to open a PR updating the constants at the top of `core/appapi.py`

## Acknowledgements

The APP gateway signing and encryption/decryption algorithms are based on the public implementation of the open-source project
[fanqie-assistant](https://github.com/naiyQAQ/fanqie-assistant) by naiyQAQ. Many thanks.

## Disclaimer

This project is for personal study and technical research only. Do not use it for commercial purposes or large-scale scraping. Copyright of downloaded content belongs to the original authors and the platform; please support the official editions.
