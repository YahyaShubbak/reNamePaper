# ReNamePaper

[![CI](https://github.com/YahyaShubbak/reNamePaper/actions/workflows/ci.yml/badge.svg)](https://github.com/YahyaShubbak/reNamePaper/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/YahyaShubbak/reNamePaper?color=ff7f0e)](https://github.com/YahyaShubbak/reNamePaper/releases/latest)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-64748b.svg)](#installation-update--uninstall)
[![Python](https://img.shields.io/badge/Python-3.11%20%E2%80%93%203.14-3776AB.svg)](#installation-update--uninstall)

A lightweight, local desktop tool (**Windows, macOS & Linux**) for automatically renaming scientific PDF papers, preprints, supplemental information files, and books into a clean, customizable filename format:

```text
Paper:    Year-FirstAuthor-Journal (ISO-4)-Volume-Pages-Title.pdf
SI:       Year-FirstAuthor-Journal (ISO-4)-Volume-Pages-Title_SI.pdf
Book:     Year-Author-Title-Edition.pdf
Document: [YYYY_MM|YYYY-]AI-Summary.pdf
```

**Examples:**
- `2015-Ahrend-J. Magn. Magn. Mater.-381-292-296-Stray fields above artificial magnetic in-plane domains.pdf`
- `1981-Gregory-J. Colloid Interface Sci.-83-138-145-Approximate expressions for retarded van der waals interaction.pdf`
- `2013-Li-Lab Chip-13-4400-Flow enhanced nonlinear magnetophoretic separation of beads_SI.pdf`
- `2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4-Auf.2.pdf`
- `1983-Happel-Brenner-Low Reynolds number hydrodynamics-Ed.2.pdf`
- `2026_12-Rechnung-Röstmarket.pdf` / `2024-Steuererklärung.pdf` / `Anleitung-Kaffeemaschine.pdf` *(non-academic bonus mode)*
- `DB_2026-01-24_Kassel-Wilhelmshöhe_Dortmund Hbf.pdf` *(Deutsche Bahn Online-Ticket & seat reservation instant detection)*

---
## Demo

https://github.com/user-attachments/assets/fb4547d1-a391-4321-8f25-cb9a2f931ac9

https://github.com/user-attachments/assets/67492f42-bf24-42e0-b4a3-f3491e86d21d

## Features

- **Hybrid Metadata Extraction (Papers, arXiv, Supplemental Info & Books):**
  - Reads PDFs locally with `PyMuPDF` (including abstracts, keywords, book imprints, arXiv IDs, and automatic conversion of legacy Elsevier PIIs such as `PII: 0021-9797(81)90018-7` → DOI `10.1016/...`).
  - When Online Lookup is enabled, queries detected identifiers via **Crossref (DOI)**, **arXiv API**, and **DNB / Open Library (ISBN, Crossref as a last resort)** with local caching.
  - Three-tier book recognition (imprint/ISBN lookup → offline heuristics → optional local AI fallback) plus clean detection of scanned PDFs without a text layer.
- **Bonus — Non-Academic Document AI Naming:**
  - When a dropped PDF is clearly neither a paper, thesis, nor book (e.g., invoices, tax returns, user manuals, contracts, tickets, or official letters), the local AI automatically generates a concise summary filename — prepending a date (`YYYY_MM` or `YYYY`) only when helpful (`2026_12-Rechnung-Röstmarket.pdf`, `2024-Steuererklärung.pdf`, `Anleitung-Kaffeemaschine.pdf`). **Deutsche Bahn (DB) Online-Tickets & seat reservations** are recognized instantly offline as `DB_YYYY-MM-DD_Departure_Arrival.pdf` (plus `_Sitzplatz` in German / `_Seat` in English for standalone seat reservations). Can be toggled in Settings and switched manually per file.
- **Supplemental Information (`_SI`) Pairing:**
  - Automatically detects *Supporting / Supplemental Information* (ESI) PDFs, pairs them with the matching main paper in the same folder (or lets you link manually via right-click), keeps titles synchronized, and appends a customizable suffix (default: `_SI`).
- **Integrated Local AI Title & Abstract Summarization (No Ollama Required):**
  - Powered by the official `llama.cpp` runtime (automatic hardware detection for SSE4.2 / AVX2 / AVX-512 / ARM64 and **Apple Silicon Metal GPU acceleration**) running **100% locally** on `127.0.0.1` in non-thinking mode, including **PDF abstract & keywords** while preserving the original language (EN / DE).
  - **Soft title length limit:** Short titles stay untouched; long titles are condensed semantically with enough breathing room so the final noun is never cut off mid-phrase. Optional *"Always use summary of abstract as title"* mode.
  - **Two built-in local models** (switchable in Settings and during installation) — or **bring your own GGUF**:
    - **`Gemma 4 E2B`** *(Default)* — much faster and far less RAM; best for everyday use & large batches.
    - **`Qwen3.5-4B`** *(Optional)* — slightly better titles (most noticeable for German ones), but slower and needs much more RAM.
    - See [Local AI Model Comparison](#local-ai-model-comparison) for measurements.
  - Automatically unloads the model from RAM after 60 s of inactivity and falls back gracefully to a fast 0 MB offline rule-based shortener when no model is installed or free RAM is low.
  - Shows a **warning** when a document exceeds the model's token limit: the PDF excerpt is then shortened automatically, and the file is marked for review instead of failing silently.
- **Customizable Formatting (Live Preview) & Dark Theme:**
  - **Drag-and-drop field order tiles:** Drag a tile onto another tile to **swap** positions, or between tiles to **insert** and shift.
  - Toggle individual paper fields (Year, Author, Journal, Volume, Pages, Title), separator (`-`, `_`, space, ` - `), full page ranges (`16525-16528`) vs. start page only (`16525`), underscores instead of spaces, journal dots, SI suffix, and separate DE / EN book edition prefixes (`Auf.2` / `Ed.2`) with automatic language detection.
  - **Light**, **Dark**, and **System (Auto)** themes with bilingual **EN / DE** UI switcher in the header.
- **Auto-Growing Journal List (ISO-4):**
  - Built-in dictionary + LTWA rules. Journals from loaded papers are automatically added to Settings (searchable), and editing any abbreviation immediately updates all loaded previews live.
- **Batch Workflow & Adaptive Resource Scheduler:**
  - Drag & drop single files, dozens of PDFs (including Windows paths `> 260` characters), or nested folder trees (with subfolder confirmation).
  - **Two-stage queue (Fast Lane + AI Lane):** Fast metadata jobs finish immediately without waiting behind AI inference. Built-in CPU/RAM monitoring adapts concurrency dynamically, supports **Pause** (including renaming already-`Ready` files while paused) and **Cancel**.
  - Multi-selection (`Shift+Click`, `Ctrl+Click`, `Ctrl+A`) with batch context-menu actions, **Apply to all** for filename collisions, and confirmed **Delete from disk** (moves to OS Recycle Bin / Trash first).
  - **Open-PDF Lock Queue:** Detects files open in PDF readers (Windows Restart Manager API / Linux `/proc/<pid>/fd` / macOS `lsof`), warns with the app name, and automatically renames them once closed (persisted across restarts, also while a USB or network drive is disconnected).
- **Safety & Data Integrity:**
  - Atomic renames that never overwrite an existing file (`renameat2` on Linux, `renamex_np` on macOS, `os.rename` on Windows; on drives without this support hard links or, as a last resort, a check right before renaming), same-directory & `.pdf`-only guards, macOS AppleDouble (`._*.pdf`) & `__MACOSX` filtering, Unicode Bidi-spoofing (`U+202E`) and Windows reserved device-name (`CON`, `NUL`, …) protection, UTF-8 255-byte filename limits, and **Undo** (for the current session; failed files can be retried).
  - **Single window:** Starting ReNamePaper again hands the files to the window that is already open.

---

## Local AI Model Comparison

All models were run through ReNamePaper's own prompts on a desktop CPU **without a dedicated GPU** (Intel Core i5-12400, 32 GB RAM, `llama.cpp` b13099, Q4_K_M quantization):

| Model | Download | Peak RAM | Time per title (median) | Title quality | Metadata fields correct | License |
| --- | --- | --- | --- | --- | --- | --- |
| **[Gemma 4 E2B](https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF)** *(built-in, default)* | 3.1 GB | 2.9 GB | **1.3 s** | 57 / 76 | 84 / 88 | Apache-2.0 |
| **[Qwen3.5-4B](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF)** *(built-in, optional)* | 2.7 GB | 6.8 GB | 9.7 s | **63 / 76** | **85 / 88** | Apache-2.0 |
| [Qwen3.5-2B](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF) *(former default)* | 1.3 GB | 3.3 GB | 4.2 s | 42 / 76 | **85 / 88** | Apache-2.0 |
| [Ministral 3 3B](https://huggingface.co/mistralai/Ministral-3-3B-Instruct-2512-GGUF) | 2.1 GB | 4.1 GB | 4.3 s | 49 / 76 | 83 / 88 | Apache-2.0 |
| [Granite 4.2 3B](https://huggingface.co/ibm-granite/granite-4.2-3b-GGUF) | 2.2 GB | 4.2 GB | 7.6 s | 55 / 76 | 77 / 88 | Apache-2.0 |
| [LFM3-1.7B](https://huggingface.co/LiquidAI/LFM3-1.7B-GGUF) | 1.1 GB | 2.3 GB | 3.9 s | 46 / 76 | 48 / 88 | custom, see model page |
| [LFM2.5-1.2B](https://huggingface.co/LiquidAI/LFM2.5-1.2B-Instruct-GGUF) | 0.7 GB | 1.3 GB | 0.8 s | not rated (often too vague) | 56 / 88 | custom, see model page |

**How to read this:** This is a small, informal comparison, not a scientific benchmark. *Title quality* covers 38 generated titles (30 shortened titles, 6 of them German, plus 8 written from abstracts), each rated 0–2 by an AI assistant (Claude) without knowing which model wrote it. *Metadata* counts correctly extracted fields in 16 partly synthetic test documents. Treat small differences as noise; timings depend on your CPU.

**RAM today:** The *Peak RAM* column was measured while `llama-server` still kept old prompts in memory. ReNamePaper has since switched that off. It now starts Gemma 4 E2B with about 3 GB and Qwen3.5-4B with about 4 GB of free RAM. For your own GGUF file the required amount is calculated from its size. If RAM is short, waiting PDFs pause for up to a minute and then continue with the built-in rules.

**Bring your own model:** In *Settings → Local AI Model*, click **Choose GGUF…** and select any chat/instruct model in GGUF format that `llama.cpp` supports. The prompt format is taken from the chat template embedded in the file. To return to a built-in model, simply select it again in the model list.

---

## Privacy & Security

- **PDF files never leave your computer:** No PDF content or filenames are ever uploaded.
- **Identifier-only online lookups:** When *Online DOI / ISBN* is enabled, only the extracted DOI (`api.crossref.org`), arXiv ID (`export.arxiv.org`), or ISBN (DNB / Open Library, and `api.crossref.org` if neither knows the book) is queried. Disable the checkbox for 100% offline operation.
- **Hardened local AI downloads & runtime:** Optional downloads of `llama.cpp` (~25 MB, GitHub) and `Gemma 4 E2B` / `Qwen3.5-4B` (Hugging Face) use pinned versions with SHA-256 checksums stored in the source code, enforce HTTPS on allowlisted domains for every redirect, and extract archives with Zip-Slip / Tar-Symlink guards. `llama-server` binds strictly to `127.0.0.1` with a random session API key, `--no-webui`, and system proxies disabled.
- **Local error log:** Problems with the AI, online lookups, or renaming are written to `logs/renamepaper.log` in the data folder (*Settings → Open log*). It stays on your computer and contains no PDF text, but may contain file paths and DOIs.
- **Read-only PDF access:** ReNamePaper never modifies PDF contents — it only renames files within their existing folder.

---

## Installation, Update & Uninstall

Requires **Python 3.11 – 3.14** (both installers automatically detect the newest compatible Python on your system and create an isolated `.venv` without touching system or Conda packages).

### Windows (`install.bat` / `start.bat`)

1. Double-click **`install.bat`**:
   - **Fresh install:** Explains every step upfront and asks for confirmation (`Y` / `Enter` or `n`). Creates `.venv`, installs dependencies, runs a self-test, and optionally downloads `llama.cpp` (~25 MB) + **`Gemma 4 E2B` (~3.1 GB, Default)** or **`Qwen3.5-4B` (~2.7 GB, Optional)**, or both, and creates a Desktop shortcut.
   - **Existing installation (`update` / `remove`):**
     - **Update:** Uses `pip`'s dependency resolver (`--dry-run --report`) to upgrade only conflict-free packages after confirmation, followed by `pip check`. If the folder is a git checkout, it also tells you when a new ReNamePaper version is available (get it with `git pull`). When switching to a newer Python version, the previous environment is kept until the new one works.
     - **Remove:** Cleanly removes `.venv` and the Desktop shortcut, and asks separately before removing settings in `%APPDATA%\RenamePaper` and models in `%LOCALAPPDATA%\models`.
2. Launch via **`start.bat`** (you can also drag PDFs directly onto `start.bat`).

### macOS & Linux (`install.sh` / `start.sh`)

```bash
./install.sh
```

If your shell reports *Permission denied* (e.g. the executable bit was lost while copying), run `bash install.sh` instead.

- **Fresh install:** Automatically detects the newest compatible Python (`3.14` → `3.11`, including Homebrew `/opt/homebrew`, python.org, Conda, and pyenv), checks `venv`/`ensurepip`, installs all packages into `.venv`, offers the optional `llama.cpp` (**Apple Silicon `arm64` with Metal** / Intel `x86_64` / Linux `x86_64` & `aarch64`) + **`Gemma 4 E2B` / `Qwen3.5-4B`** (or both) download, and optionally creates a native launcher:
  - **macOS:** Creates **`~/Applications/ReNamePaper.app`** with Retina icon, Finder *"Open With → ReNamePaper"*, and Dock PDF drag & drop.
  - **Linux:** Creates **`~/.local/share/applications/renamepaper.desktop`** (and optional Desktop shortcut) with right-click *"Open with ReNamePaper"*.
- **Existing installation (`update` / `remove`):** Same conflict-free update resolver and clean removal.
- Launch via **`./start.sh`**, **Spotlight / `~/Applications/ReNamePaper.app`** (macOS), or your desktop application menu (Linux).
- *macOS Python tip:* If macOS has no Python 3.11–3.14 yet, install via `brew install python@3.13` or from [python.org](https://www.python.org/downloads/macos/).
- *Debian/Ubuntu (X11) note:* If Qt6 reports a missing XCB library on launch, install `sudo apt install libxcb-cursor0 libegl1`.

---

## Local Data & Model Paths

Settings, journal abbreviations and the AI engine:

- **Windows:** `%APPDATA%\RenamePaper\`
- **macOS:** `~/Library/Application Support/RenamePaper/`
- **Linux (XDG):** `${XDG_DATA_HOME:-~/.local/share}/renamepaper/`

AI models (`gemma-4-E2B-it-Q4_K_M.gguf` / optional `Qwen3.5-4B-Q4_K_M.gguf`):

- **Windows:** `%LOCALAPPDATA%\models\`
- **macOS:** `~/Library/Application Support/models/`
- **Linux (XDG):** `${XDG_DATA_HOME:-~/.local/share}/models/`

Models that an earlier version downloaded into `models/` next to the settings are still used there. You can move them to the new folder.

**Together with [Healthpy](https://github.com/YahyaShubbak/Healthpy):** both programs use the same model folder, so Qwen3.5-4B is downloaded and stored only once. ReNamePaper tells you before it deletes a model that Healthpy uses too, and uninstalling ReNamePaper leaves that file in place.

---

## Development & Tests

```bash
# Run test suite (offscreen Qt)
QT_QPA_PLATFORM=offscreen pytest -v

# Static lint check
ruff check src scripts tests
```

---

## License & Third-Party Components

Licensed under the **GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)** — see [LICENSE](LICENSE).

Third-party components:
- [PyMuPDF](https://github.com/pymupdf/PyMuPDF) — **AGPL-3.0**
- [PySide6-Essentials](https://doc.qt.io/qtforpython-6/) — **LGPL-3.0**
- [requests](https://github.com/psf/requests) — **Apache-2.0**
- [llama.cpp](https://github.com/ggml-org/llama.cpp) *(optional download)* — **MIT**
- [Gemma 4 E2B](https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF) *(optional download, default)* — **Apache-2.0**
- [Qwen3.5-4B](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF) *(optional download, higher accuracy)* — **Apache-2.0**
