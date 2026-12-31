![FixDL UI](assets/Screenshot%202026-12-31%20061518.png)
# FixDL — Resilient Liquid Glass Download Manager

FixDL is a cross-platform Python desktop download manager built with **PySide6**, **urllib3**, and **SQLite**, featuring a Dark Liquid / Frosted Glassmorphic interface and an adaptive HTTP Range download engine designed to handle rate-limiting, stalls, expired links, and edge-case servers reliably.

## Key Features

- **Dark Liquid / Frosted Glass UI**: Translucent midnight backdrop, refractive glass panels, crisp vector icons, custom themed cursor (`default`, `hover`, `active` states with OS fallback), lerped cursor-reactive radial glass sheen (~60 FPS when moving), glass context menus/modals with Windows solid-backed fallback, and a **Reduced Motion / Glass Sheen** toggle in Settings.
- **Native Segmented HTTP Range Engine**: Splits Range-capable downloads across configurable threads (`1`–`16`) with descriptive User-Agent headers, redirect tracking, token-bucket speed limiting, and `certifi` TLS verification.
- **Auto-Fallback & Anti-Stall**: Automatically steps down concurrency (`8 -> 4 -> 2 -> 1`) on `HTTP 429`, `HTTP 503`, `HTTP 416`, socket resets/aborts, or 0-byte stall timeouts without losing already-downloaded segments. Persists both `requested_threads`, `adjusted_threads`, and `fallback_reason` in SQLite and displays them clearly in the UI.
- **Expired / 401 / 403 URL Re-linking**: Preserves `.fixdl.part` data and segment offsets when a signed URL expires, allowing seamless re-linking and resumption.
- **Edge-Case & Integrity Safety**: Handles chunked / unknown-length streams cleanly without Range assumptions, detects and aborts redirect loops, verifies final byte sizes before completion, and avoids accidental overwrites via safe auto-renaming or prompting.

## Running Locally

```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows:
.venv\Scripts\activate

pip install -r requirements.txt
python main.py
```
## NOTE
Its for windows only (just now)

## Running Automated Tests

```bash
pip install pytest
QT_QPA_PLATFORM=offscreen pytest -v
```

## Building Windows Standalone Executable (`dist\FixDL.exe`)

Run the bundled batch script from the project root:

```bat
build.bat
```

Or manually:

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt pyinstaller
pyinstaller --clean --noconfirm FixDL.spec
```

## License
Copyright (c) 2026 JYYN. All rights reserved. See `LICENSE` for terms.
