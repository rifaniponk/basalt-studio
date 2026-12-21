# Basalt Studio

A native Windows desktop workspace for [Basalt](https://github.com/jesdga95/basalt) (local NVIDIA Blackwell LLM inference engine), inspired by Claude Desktop, ChatGPT, and Antigravity.

Built with **Python**, **FastAPI**, and **Microsoft Edge WebView2** (`pywebview`), with offline-bundled Markdown, syntax highlighting, and Mermaid rendering.

---

## Features

- **Native Desktop Workspace**: Runs in a lightweight Edge WebView2 window with a dark UI, custom app/taskbar icon, and zero Electron bloat.
- **One-Click Basalt Engine Installer & Auto-Updater**:
  - Automatically checks GitHub Releases (`jesdga95/basalt`) on startup and notifies you if Basalt isn't installed yet or if a newer release is available.
  - Brand-new users can install the official prebuilt Windows release (`basalt-vX.Y.Z-windows-x64.zip` / `arm64`) and its `.venv` with one click right inside Basalt Studio — no manual GitHub setup needed.
  - Existing source-build users also get a **Pull & Rebuild from Source** option alongside prebuilt updates.
- **Basalt Engine Lifecycle & Model Switcher**:
  - Auto-discovers `.basalt` packs across your configured model directories.
  - One-click **Start**, **Stop**, **Load / Switch Model**, **Sleep / Wake GPU**, live **Engine Console** logs, and `basalt doctor` diagnostics — or attaches automatically if Basalt is already running.
  - Smart `--kv` handling (`auto`, `int8`, `fp8`, `nvfp4`, `fp16`, etc.) tailored per model architecture.
- **Basalt Model Hub & Resumable Downloader**:
  - Browse official Basalt models (read directly from Basalt's `docs/models/models.json`) or fetch `.basalt` packs from any custom Hugging Face repository.
  - Live pack sizes in GiB, automatic multi-part pack grouping, installed detection, and resumable background downloads (`.part` HTTP Range resume) with real-time percentage, speed (`MB/s`), ETA, and per-model progress badges on the model list.
- **Live Decode & Prefill Telemetry + In-App Basalt Dashboard**:
  - Topbar telemetry pill shows real-time **Decode (`DEC`)** and **Prefill (`PRE`)** speeds (`tok/s`).
  - Clicking the telemetry pill opens Basalt's full built-in dashboard (live charts, expert map, slots, request monitor) right inside the desktop app via a same-origin proxy (`/basalt-ui/`) with automatic authentication.
- **Rich Chat + Built-in Live Preview Window / Browser**:
  - Streaming replies with collapsible **Thinking / Reasoning** drawer, reasoning effort control (`Auto`, `xHigh`, `High`, `Medium`, `Low`, `Off`), prompt prefill progress, image attachments (vision), edit & resend, regenerate, pin/search, and Markdown export.
  - Auto-detects generated **HTML/CSS/JS**, **React/JSX**, **SVG**, and **Mermaid** blocks, displaying inline **Artifact Cards** and opening them live side-by-side.
  - Includes a **Code** tab (`Save & Run` live editing), captured **Console** tab (`console.log` / errors), **Desktop / Tablet / Mobile** viewport toggles, full-width expand mode, and a built-in **URL address bar**.
- **100% Local Conversation & Artifact Storage**:
  - All chats, generated previews, and settings stay locally inside the project's `data/` folder (excluded from git).

---

## Requirements

- **Windows 10 / 11** with Microsoft Edge WebView2 Runtime (pre-installed on Windows 11)
- **Python 3.12+** and **[uv](https://docs.astral.sh/uv/)**
- An **NVIDIA Blackwell GPU** (with NVIDIA R580+ driver & CUDA 13 runtime/cuBLAS) — Basalt itself can be installed automatically from inside Basalt Studio!

---

## Download (Windows x64)

Download the standalone executable from **[GitHub Releases](https://github.com/rifaniponk/basalt-studio/releases/latest)** (`BasaltStudio-vX.Y.Z-windows-x64.exe`) and double-click it — **no Python, `uv`, or manual Basalt setup required**.

1. Run `BasaltStudio.exe`
2. Click **Install Basalt** in the top banner to automatically download & configure the latest Basalt engine
3. Click **Models** to download a `.basalt` model from Hugging Face
4. Start chatting and previewing generated apps live!

---

## Setup from Source

```powershell
git clone https://github.com/rifaniponk/basalt-studio.git
cd basalt-studio
uv sync
```

To build the standalone `.exe` yourself:

```powershell
uv sync --group build
.\.venv\Scripts\pyinstaller.exe --clean --noconfirm BasaltStudio.spec
```

---

## Launching

- **Windowless desktop app (recommended):** double-click `Start Basalt Studio.vbs`
- **With console launcher:** double-click `Start Basalt Studio.bat`
- **From PowerShell:**
  ```powershell
  .\.venv\Scripts\python.exe app.py
  ```
- **Web browser mode (optional):**
  ```powershell
  .\.venv\Scripts\python.exe app.py --browser
  ```

On first launch, open **Settings** (gear icon in the bottom-left sidebar) to confirm your `basalt.exe` path, model directories, launch flags (`--kv`, `--max-context`, `--vision`, `--api-key-file`), and optional Hugging Face token for gated repos.

---

## Local Data Layout (`data/`, gitignored)

All user data is stored locally under `data/` and is ignored by `.gitignore`:

| Path | Purpose |
| --- | --- |
| `data/conversations.db` | SQLite (WAL) database of conversations, messages, and artifacts |
| `data/conversations/*.json` | Human-readable JSON mirror of each conversation |
| `data/previews/<artifact_id>/` | Saved HTML and raw source files for every previewed artifact |
| `data/settings.json` | Local app, Basalt binary/server settings, and optional tokens |
| `data/app.log` | Startup/runtime log when launched windowlessly via `pythonw.exe` |

---

## Project Structure

```text
basalt-wrapper/
├── app.py                     # Native Edge WebView2 desktop launcher + FastAPI host
├── backend/
│   ├── api.py                 # FastAPI routes, SSE chat proxy, Model Hub API, /basalt-ui/ proxy
│   ├── artifacts.py           # Auto-detection of HTML, SVG, Mermaid, and React artifacts
│   ├── basalt_manager.py      # Basalt process lifecycle, model discovery, live telemetry
│   ├── config.py              # Settings persistence & defaults
│   ├── engine_updater.py      # Startup version checker, one-click prebuilt installer & source updater
│   ├── model_hub.py           # Official catalog, HF repo tree listing, resumable downloader
│   └── storage.py             # SQLite + JSON conversation storage & preview HTML builder
├── frontend/
│   ├── index.html             # Desktop workspace layout & modals
│   ├── styles.css             # Dark studio styling
│   ├── app.js                 # Streaming chat, preview browser, Model Hub, telemetry UI
│   ├── favicon.png            # App favicon
│   └── vendor/                # Offline marked.js, highlight.js, mermaid.js
├── assets/
│   ├── basalt-studio.ico      # Multi-resolution Windows app icon
│   └── basalt-studio.png      # High-res emblem PNG
├── Start Basalt Studio.bat    # Batch launcher
├── Start Basalt Studio.vbs    # Windowless VBScript launcher
└── pyproject.toml             # Python dependencies (uv)
```
