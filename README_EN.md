<div align="center">

<img src="docs/images/logo.png" width="128" height="128" alt="Auto Comfy Logo" />

# Auto Comfy

[简体中文](README.md) | **English**

**Zero-Dependency Desktop Batch Generation Studio for Local ComfyUI (ANIMA + SDXL · Bilingual ZH/EN)**

*Win11 Hardware Frosted Acrylic · 120Hz iOS Spring Motion · Instant ZH/EN UI Toggle · Cursor-Anchored Wheel Zoom · Zero-Flash Gallery · First-Run Dependency Doctor*

![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078D4?style=flat-square&logo=windows)
![Python](https://img.shields.io/badge/Python-3.10%2B%20Stdlib%20Only-3776AB?style=flat-square&logo=python)
![Dependencies](https://img.shields.io/badge/pip%20install-Zero%20Dependencies-2EA043?style=flat-square)
![Workflows](https://img.shields.io/badge/Workflows-ANIMA%20%2B%20SDXL-8957E5?style=flat-square)
![Language](https://img.shields.io/badge/UI%20Language-%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87%20%7C%20English-E34F26?style=flat-square)

</div>

---

## ✨ Interface Showcase

> All showcase screenshots feature **100% SFW sample artworks** generated locally with ComfyUI + a character LoRA (`nanakuni_kotone.safetensors`). Auto Comfy works with any local ComfyUI checkpoints, LoRAs, and custom HTML/JSON tag dictionaries.

### 🌐 Bilingual English Mode · ANIMA Dark Frosted Acrylic
Click **`EN` / `中文`** in the top-right bar to switch the entire interface live between English and Simplified Chinese without restarting — automatically synced across both ANIMA and SDXL editions:
<p align="center">
  <img src="docs/images/gui_en_dark.png" alt="Auto Comfy English Dark Mode UI" width="96%" />
</p>

### 🌌 ANIMA Edition · Dark Win11 Hardware Acrylic (Simplified Chinese)
Three-column ergonomic layout: full batch controls on the left (no vertical scrolling needed on standard displays), floating high-res preview & real-time log in the center, and a dedicated zero-flash gallery on the right:
<p align="center">
  <img src="docs/images/gui_anima_dark.png" alt="Auto Comfy ANIMA Dark Acrylic UI (Chinese)" width="96%" />
</p>

### 🔍 SDXL Edition · 100%–800% Mouse-Wheel Zoom & Quick Dictionary Switch
Hover over **Latest Preview** and scroll the mouse wheel to zoom smoothly around your cursor (measured ~106 FPS), drag to pan with iOS rubber-band edge physics, and double-click (or click `165% ↺`) to spring back to fit:
<p align="center">
  <img src="docs/images/gui_sdxl_dark.png" alt="Auto Comfy SDXL Edition with 165% Zoomed Preview" width="96%" />
</p>

### ☀️ Light Mode · Apple Frosted Pearl Theme
Toggle seamlessly between Dark Frosted Acrylic and Light Pearl themes from the top bar, plus optional toggles for hardware acrylic and animated mascot:
<p align="center">
  <img src="docs/images/gui_light_mode.png" alt="Auto Comfy Light Frosted Pearl Theme" width="96%" />
</p>

### 🧩 Workflow & Model Studio · ComfyUI Visual Graph & Live Sync
Eliminates the classic *"nodes passed check, but running throws a model-not-found error"* headache when local Checkpoint / UNET / Upscaler filenames or subfolders differ from the template. Click **`Workflow`** in the top bar (or **`Models`** on the batch card) to inspect every model loader & node parameter live against ComfyUI, fix mismatched filenames in 1 click with **`✦ Auto-Match Models`**, OR click **`↗ Open in ComfyUI Web`** to push the graph into ComfyUI, edit visually, press `Ctrl+S`, and click **`↻ Sync from ComfyUI`** to pull all changes back into the GUI:
<p align="center">
  <img src="docs/images/gui_workflow_studio.png" alt="Workflow and Model Studio with ComfyUI Bidirectional Sync" width="84%" />
</p>

### 🩺 First-Run Setup Wizard & ComfyUI Dependency Doctor
Automatically guides you through connecting your local ComfyUI server and scans every custom node, checkpoint, UNET, CLIP, VAE, upscaler, detector, and LoRA required by the bundled workflows — reporting missing packages with direct GitHub links for ComfyUI Manager:
<p align="center">
  <img src="docs/images/gui_setup_wizard.png" alt="First-Run Setup Wizard and Dependency Diagnostics" width="70%" />
</p>

---

## 🚀 Key Features

| Area | Highlights |
|---|---|
| **Zero Dependencies · Windowless Launch** | Built 100% on the Python standard library (`tkinter` / `ttk` / `ctypes`) — **no `pip install` needed**. Launch via `启动_Auto_Comfy.bat` or `Auto_Comfy.pyw` with zero console window. |
| **Workflow & Model Studio · ComfyUI Sync** | Strictly validates every Checkpoint, UNET, CLIP, VAE, V3 `COMBO` Upscaler, Detector, and enum parameter against ComfyUI with **1-click fuzzy Auto-Match**; also pushes the active workflow straight to ComfyUI Web so you can edit visually, press `Ctrl+S`, and sync changes right back to the GUI. |
| **Live Bilingual UI (`EN ↔ 中文`)** | One-click topbar toggle switches every card, button, prompt header, gallery control, and setup wizard between English and Simplified Chinese on the fly, persisted and synced across both editions. |
| **Unified ANIMA + SDXL Suite** | Switch seamlessly between **ANIMA** (Turbo / Standard + 5 independent enhancement module toggles) and **SDXL** (4K Standard / Fast / Ultra Fast) via the top-left `[ ANIMA \| SDXL ]` pill. |
| **Win11 Hardware Acrylic & 120Hz iOS Motion** | Native Windows 11 DWM acrylic backdrop, DPI-aware auto-centered geometry (1080p / 2K / 4K at 100%–200% scaling), 1ms high-res timer (`winmm`), and analytic `CASpringAnimation` physics across image transitions, zoom, toggles, segmented pills, and inertial scrolling. |
| **GDI+ Zoom Viewport & Zero-Flash Gallery** | Native Win32 GDI+ HighQualityBicubic preview supporting **100%–800% cursor-anchored wheel zoom + pan**; right-column gallery reuses card widgets incrementally so new generations fade in with zero flicker (configurable cap 5–500 images, default 50). |
| **Sequential Range & One-Click Run All** | Toggle between **`Random`** and **`Sequential`** sampling: specify exact `#start ~ #end` TAG ranges with live start/end group name preview, or click **`All Action`**, **`All Outfit`**, or **`All Mixed`** to queue the entire filtered pool in order. |
| **Character Presets with LoRA** | Presets save and restore Prompts ①②③⑤⑥ **together with the active Character LoRA, strength, and single-slot toggle** — accessible from both the **Character LoRA** card and the **Prompts** tab (fully backward-compatible with legacy prompt-only presets). |
| **Configurable `_Share_` Format (PNG / JPG / WebP)** | Choose **`PNG`**, **`JPG`**, or **`WebP`** with adjustable quality (`50%–100%`) for metadata-free `_Share_` copies to save disk space, while `output/` originals always remain lossless PNG. |
| **Safe One-Click Delete (Protects Originals)** | Send dud outputs straight to the Windows Recycle Bin. By default, **only deletes metadata-less `_Share_` copies while preserving full-prompt originals in `output/`** (configurable in Preferences). |
| **Mid-Run Hot Dictionary Switch & Append** | Swap HTML or JSON prompt dictionaries *while a batch is running* and click **`+ Append`** to seamlessly switch the active sampling pool starting from the next group without interrupting the current image. |
| **Real-Time Hardware Telemetry** | Live topbar gauges for **RAM**, **GPU%**, **VRAM**, **Power (W / TDP)**, and **Temperature (°C)**, with one-click **`Free VRAM`** (`/free` API). |
| **JS-Safe 15-Digit Random Seeds** | Keeps random seeds strictly within `1 ~ 1125899906842624` (`2^50`) so ComfyUI web UI never truncates seed precision. |

---

## 📦 Installation & Deployment

### 1. Prerequisites

- **OS**: Windows 10 / Windows 11 (Win11 22H2+ gets live hardware frosted acrylic; Win10 falls back gracefully to solid dark/light themes)
- **Python**: Python **3.10+** (standard Windows installer includes `tkinter`; **zero `pip install` required**)
- **ComfyUI**: A working local ComfyUI instance (installing [ComfyUI-Manager](https://github.com/ltdrdata/ComfyUI-Manager) is recommended for one-click custom node installation)

### 2. Clone or Download

```bash
git clone https://github.com/misuzucore/Auto_Comfy.git
cd Auto_Comfy
```

Or click **Code → Download ZIP** on GitHub and extract anywhere.

### 3. Launch (No Console Window)

1. **Unified Launcher (Recommended)**: Double-click **`启动_Auto_Comfy.bat`** or **`Auto_Comfy.pyw`** in the root folder.
2. **Launch a Specific Edition**: Double-click `ANIMA_自动跑图脚本\run_gui.bat` or `SDXL_自动跑图脚本\run_gui.bat`.
3. **Optional Standalone `.exe` Build**:
   ```bat
   pip install pyinstaller
   build_exe.bat
   ```
   Generates a console-free `Auto_Comfy.exe` with custom icon in the project root (keep it alongside `ANIMA_自动跑图脚本/`, `SDXL_自动跑图脚本/`, and `assets/`).

### 4. First-Run Setup & Dependency Check

1. Start your local **ComfyUI** server and note its URL (typically `http://127.0.0.1:8188`, or custom ports like `http://127.0.0.1:10721`).
2. Launch **`启动_Auto_Comfy.bat`**. On first launch, the **Setup Wizard & Workflow Diagnostics** dialog opens automatically (re-open anytime via the topbar **`Setup` / `环境体检`** button).
3. Enter your ComfyUI URL and click **`Connect & Scan`**:
   - Automatically checks required **custom nodes** (`rgthree-comfy`, `ComfyUI-Impact-Pack`, `ComfyUI-Crystools`, `was-node-suite-comfyui`, etc.) and **models** (UNET / Checkpoint / CLIP / VAE / Upscaler / Detector / LoRA).
   - If anything is missing, click **`Open ComfyUI Web`**, install missing node packs via **ComfyUI Manager** (or drop models into `ComfyUI/models/`), then click **`Re-scan`**.
   - Optionally pick a default Character LoRA in Step ③ and click **`Save & Continue`**.

---

## 📖 User Guide

### Daily Batch Workflow

1. **Choose Engine & Language**: Switch between **`ANIMA`** and **`SDXL`** in the top-left; click **`EN` / `中文`** in the top-right to switch language live.
2. **Configure Batch Settings**:
   - **Workflow / Speed Mode**: ANIMA supports `Turbo` (12-step fast) and `Standard ANIMA` plus 5 individual enhancement toggles (`Hires Fix`, `Face Detail`, `Eye Detail`, `Hand Fix`, `Final Upscale`); SDXL offers `Standard (4K)`, `Fast (No Upscale)`, and `Ultra Fast (Base)`.
   - **Dictionaries**: ANIMA bundles 4 built-in dictionaries (`v3 JSON Natural Language`, `v2`, `v1`, `Standard TAG`); SDXL supports quick switching or browsing any `.html` / `.json` dictionary.
   - **Sampling, Sequential Range & Run All**: Set total groups, images per group, source (`Action` / `Outfit` / `Mixed`), aspect ratio (`Port` / `Land` / `Random`), and optional R18G filter; switch to **`Sequential`** to generate an exact `#start ~ #end` range in order, or click **`All Action` / `All Outfit` / `All Mixed`** to queue every group in the pool.
3. **Character LoRA & All-in-One Presets**:
   - Click **`Refresh`** in **Character LoRA** to fetch all local LoRAs, set strength, and toggle **`Enable only this slot`**. Use the **`Preset`** bar right inside the LoRA card (or on the **`✎ Prompts ①-⑥`** tab) to save and restore **Prompts + LoRA** together in one click.
   - Optionally set **`_Share_ Format`** (`PNG` / `JPG` / `WebP` + quality) in **UI & Runtime Preferences** to save disk space on metadata-free share copies while keeping full PNG originals.
4. **Run, Append & Hot-Swap Dictionaries**:
   - Click **`▶ Start Batch`** (runs automatic preflight verification for server, template, models, LoRA, and VRAM).
   - While running, you can **`Pause`**, **`Skip`**, **`Stop`**, or **`+ Append`** extra groups.
   - **Mid-run hot dictionary swap**: Change the dictionary dropdown while running (this auto-enables **`Use live settings`**) and click **`+ Append`** — the engine swaps the active pool cleanly starting from the next group!

### Preview & Gallery Controls

| Action | Behavior |
|---|---|
| Scroll wheel over **Latest Preview** | Smooth cursor-anchored zoom (`100% ~ 800%`) |
| Left-drag when zoomed in | Smooth panning with iOS rubber-band edge spring-back |
| Double-click **Latest Preview** | **Spring reset to 100%** when zoomed; opens original file in OS viewer when at 100% |
| Click `100%` / `xxx% ↺` pill | Quick toggle between 200% zoom and 100% fit |
| Click / Double-click / Right-click preview or gallery card | Click: animated preview · Double-click: open original · **Right-click context menu** (Open Image / Show in Explorer / Copy File via Windows `CF_HDROP` / Copy Path / Copy Seed / Delete) |
| Click **`Delete`** or card **`Del`** | Sends to Recycle Bin (by default deletes `_Share_` copy only, keeping `output/` original) |
| Topbar **`Hide Gallery` / `Show Gallery`** | Collapses or expands the dedicated right-hand gallery column |

### Keyboard Shortcuts

- `Ctrl + Enter` — Start batch
- `Ctrl + P` — Pause / Resume
- `Ctrl + .` — Stop immediately & clear queue
- `Ctrl + S` — Atomic save settings to `config.json`

### Command-Line Interface (CLI)

Great for headless automation or scheduled runs:

```bat
:: ANIMA CLI: 20 groups with Turbo + Hires/Face/Hands enabled
cd ANIMA_自动跑图脚本
python tag_batch.py 20 --yes --turbo --modules hires,face,hands

:: SDXL CLI: 10 groups in Ultra Fast mode
cd SDXL_自动跑图脚本
python tag_batch.py 10 --yes --super-fast
```

---

## 📁 Directory Structure

```text
Auto_Comfy/
├── README.md                    # Simplified Chinese Documentation
├── README_EN.md                 # English Documentation
├── 启动_Auto_Comfy.bat          # Unified windowless launcher (recommended)
├── Auto_Comfy.pyw               # Unified pythonw launcher
├── build_exe.bat                # Optional PyInstaller standalone EXE builder
├── .gitignore                   # Ignores personal config.json / logs / temp previews
├── assets/                      # App icons & topbar logo (.ico / .png)
├── docs/images/                 # 100% SFW showcase screenshots & logo
├── ANIMA_自动跑图脚本/           # ANIMA edition app, workflows, 4 dictionaries & mascot frames
│   ├── tag_gui.py / tag_batch.py / i18n.py
│   ├── tag_engine.py / tag_workflow.py / tag_catalog.py / tag_ws.py / tag_config.py
│   ├── ios_anim.py / ui_theme.py / ui_widgets.py / gallery_panel.py
│   ├── setup_wizard.py / workflow_doctor.py / workflow_sync.py / workflow_studio.py / gpu_monitor.py
│   ├── workflow_api.json / workflow_turbo_api.json
│   └── dictionary_anima_v3.json / dictionary_anima_v2.html / dictionary_anima.html / dictionary.html
└── SDXL_自动跑图脚本/            # SDXL edition app, workflow, dictionary & mascot frames
    ├── tag_gui.py / tag_batch.py / i18n.py
    ├── tag_engine.py / tag_workflow.py / tag_catalog.py / tag_ws.py / tag_config.py
    ├── ios_anim.py / ui_theme.py / ui_widgets.py / gallery_panel.py
    ├── setup_wizard.py / workflow_doctor.py / workflow_sync.py / workflow_studio.py / gpu_monitor.py
    ├── workflow_api.json
    └── dictionary.html
```

---

## ❓ FAQ

1. **`启动_Auto_Comfy.bat` reports `pythonw.exe` not found?**
   - Install official Python 3.10+ (checking `tcl/tk and IDLE` and `Add Python to PATH`), or set the `COMFY_PYTHONW` environment variable to point to your ComfyUI embedded `pythonw.exe`.
2. **Node check passed, but generation errors on a missing model / How do I switch SDXL Checkpoint or ANIMA UNET?**
   - This happens when your local model filename or subfolder differs slightly from the bundled template.
   - **Fastest fix**: Click **`Workflow`** in the top bar (or **`Models`** on the main card), click **`✦ Auto-Match Models`** or select your installed model from the live dropdown, then click **`✓ Save & Sync GUI`**.
   - **Visual edit in ComfyUI Web**: Inside **Workflow & Model Studio**, click **`↗ Open in ComfyUI Web`**, open the pushed workflow from ComfyUI's **Workflows** sidebar, edit any model/sampler node and press `Ctrl+S`, then return and click **`↻ Sync from ComfyUI`**.
3. **One-click Delete says local file not found?**
   - Auto Comfy auto-detects ComfyUI's `output` directory via the server API. For custom launches, expand **`Advanced · Paths & Server`** on the left and set **`Output Dir`** once.
4. **How do I reduce memory usage for large galleries?**
   - Lower **`Gallery Cap`** (e.g., to `20` or `30`) under **`UI & Runtime Preferences`**, or click **`Hide Gallery`** in the top bar.
