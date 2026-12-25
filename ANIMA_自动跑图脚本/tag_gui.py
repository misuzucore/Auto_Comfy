"""图形界面版（ANIMA）：Apple Acrylic / Liquid Glass 风格 + GPU 显存实时监控。

运行：python tag_gui.py   （或双击 run_gui.bat）
纯 Python 标准库（tkinter / ttk / ctypes）。
"""
from __future__ import annotations

import csv
import json
import math
import os
from pathlib import Path
import queue
import random
import shutil
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from gallery_panel import GalleryPreviewPane, parse_comfy_output_dir
from gpu_monitor import query_gpu_stats
from i18n import tr
from ios_anim import SmoothScrollController, enable_hi_res_timer
from setup_wizard import SetupWizardDialog
from tag_catalog import build_pool, load_dictionary, pool_stats
from tag_config import APP_DIR, DICT_VARIANTS, VARIANTS, load_config, save_config
from tag_engine import (
    BatchRunner,
    ComfyClient,
    ComfyError,
    RunSettings,
    _filter_pool_skips,
    append_jsonl,
    filter_pool,
    resolve_sequential_range,
)
from tag_workflow import (
    MAX_COMFY_SEED,
    MODULE_NAMES,
    apply_texts,
    effective_template,
    load_api_template,
    lora_summary,
    module_states,
    portrait_state,
    template_summary,
    ui_text_defaults,
    validate_template,
)
from workflow_doctor import diagnose_environment
from workflow_studio import WorkflowStudioDialog
from ui_theme import (
    ACRYLIC_IMAGE_KEY,
    MONO_FONT,
    PALETTES,
    UI_FONT,
    apply_window_icon,
    apply_window_material,
    compute_default_geometry,
    configure_ttk_styles,
    enable_smooth_resize,
    make_image_widget_opaque,
    parse_geometry_size,
    resolve_palette,
)
from ui_widgets import (
    AppleCheckbox,
    AppleToggle,
    CollapsibleSection,
    GlassButton,
    GlassCard,
    GlassProgressBar,
    SegmentedControl,
    StatusBadge,
    Tooltip,
)

APP_VERSION = "2026-12-08 (ANIMA · Win11 Acrylic v4)"
APP_MODE = "anima"
PREVIEW_MAX = 300
MASCOT_DIR = APP_DIR / "assets" / "mascot"
TMP_PREVIEW = APP_DIR / "_预览.png"
LOG_FILE = APP_DIR / "运行日志.jsonl"
LOG_MAX_LINES = 8000

TEXT_SPECS = (
    ("quality", "① 质量词"),
    ("character", "② 人物特征"),
    ("clothing", "③ 人物服饰"),
    ("action", "④ 动作/表情"),
    ("scene", "⑤ 场景/构图"),
    ("extra", "⑥ 其他补充"),
)
EDITABLE_TEXT = {"quality", "character", "clothing", "scene", "extra"}


def export_records_csv(records: list[dict], target_path: str | Path) -> int:
    """将批次记录导出为 UTF-8 BOM CSV（Excel 打开中文不乱码），返回写入行数。"""
    fields = ["batch", "index", "shot", "repeat", "group", "section", "theme",
              "seed", "prompt_id", "status", "images", "error", "time"]
    p = Path(target_path)
    with p.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for r in records:
            imgs = r.get("images") or []
            imgs_str = " | ".join(str(x) for x in imgs) if isinstance(imgs, list) else str(imgs)
            writer.writerow({
                "batch": r.get("batch", ""),
                "index": r.get("index", ""),
                "shot": r.get("shot", ""),
                "repeat": r.get("repeat", ""),
                "group": r.get("group", ""),
                "section": r.get("section", ""),
                "theme": r.get("theme", ""),
                "seed": r.get("seed", ""),
                "prompt_id": r.get("prompt_id", ""),
                "status": r.get("status", ""),
                "images": imgs_str,
                "error": r.get("error", ""),
                "time": r.get("time", ""),
            })
    return len(records)


class _TabHostProxy:
    """兼容旧版 Notebook.select(idx) 接口的 Apple 分段标签代理。"""

    def __init__(self, app: "App") -> None:
        self._app = app

    def select(self, tab_id: int | str) -> None:
        key = "prompts" if tab_id in (1, "prompts") else "main"
        self._app._switch_tab(key)

    def winfo_rooty(self) -> int:
        return self._app.tab_container.winfo_rooty()

    def winfo_height(self) -> int:
        return self._app.tab_container.winfo_height()


class App:
    def __init__(self, root: tk.Tk, *, initial_geometry: str | None = None,
                 auto_wizard: bool = True) -> None:
        enable_hi_res_timer()
        self.root = root
        self.root.title("Auto Comfy · ANIMA 自动跑图")
        self.cfg = load_config()
        self._gallery_open = bool(self.cfg.get("gallery_panel_open", True))
        def_w, def_h, def_x, def_y, ideal_w, ideal_h = compute_default_geometry(
            self.root,
            gallery_open=self._gallery_open,
            saved_w=int(self.cfg.get("window_w") or 0),
            saved_h=int(self.cfg.get("window_h") or 0),
        )
        self._default_w, self._default_h = ideal_w, ideal_h
        if initial_geometry:
            self.root.geometry(initial_geometry)
            self._init_w, self._init_h = parse_geometry_size(initial_geometry, (def_w, def_h))
        else:
            self._init_w, self._init_h = def_w, def_h
            self.root.geometry(f"{def_w}x{def_h}+{def_x}+{def_y}")
        self.root.minsize(min(1160, def_w), min(740, def_h))
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._logo_img = apply_window_icon(self.root, APP_DIR)
        self._wizard_dlg: SetupWizardDialog | None = None
        self._studio_dlg: WorkflowStudioDialog | None = None
        self._left_w_job: str | None = None
        self._left_sr_job: str | None = None
        self._left_last_w = 0
        self._stage_resize_job: str | None = None
        self._stage_size = (0, 0)

        self.theme_name = self.cfg.get("theme") if self.cfg.get("theme") in ("dark", "light") else "dark"
        self.lang = "en" if self.cfg.get("language") == "en" else "zh"
        self.p = resolve_palette(self.theme_name, acrylic=bool(self.cfg.get("acrylic_enabled", True)))
        self._i18n_lbls: list[tuple[tk.Widget, str]] = []
        self._i18n_btns: list[tuple[GlassButton, str]] = []
        self._i18n_chks: list[tuple, str] = []
        self._i18n_cards: list[tuple[GlassCard, str, str | None]] = []
        self._i18n_segs: list[tuple[SegmentedControl, list[str]]] = []
        self._last_dict_stats: dict | None = None

        self.events: queue.Queue[dict] = queue.Queue()
        self.runner: BatchRunner | None = None
        self.worker: threading.Thread | None = None
        self.running = False
        self.paused = False
        self._starting = False
        self.groups = []
        self._loaded_dict_path = ""
        self._photo = None
        self._last_preview_bytes: bytes | None = None
        self._recent_thumbs: list[dict] = []
        self._started_at = 0.0
        self._shot_started_at = 0.0
        self._batch_id = ""
        self._done_groups = 0
        self._done_imgs = 0
        self._target_groups = 0
        self._current_group = ""
        self._queue_running = 0
        self._queue_pending = 0
        self._ws_disconnected = False
        self._last_records: list[dict] = []
        self._gpu_busy = False
        self._last_gpu: dict | None = None

        self.texts: dict[str, tk.Text] = {}
        self._text_len_labels: dict[str, ttk.Label] = {}
        self.var_modules: dict[str, tk.BooleanVar] = {}
        self._lora_touched = bool((self.cfg.get("lora_name") or "").strip())
        self._dirty_hint = False
        self._clear_hint_shown = False
        self._job_seq = 0
        self._stage_last: tuple[str, str, int, str] | None = None

        # Mascot & timer tracking
        self._mascot_frames: list[tk.PhotoImage] = []
        self._mascot_idx = 0
        self._mascot_timer: str | None = None
        self._after_ids: list[str] = []
        self._poll_timer: str | None = None
        self._clock_timer: str | None = None
        self._gpu_timer: str | None = None
        self._closing = False

        # Batched log buffer
        self._log_pending: list[tuple[str, str]] = []
        self._log_all_records: list[tuple[str, str]] = []
        self._batch_log_lines: list[str] = []
        self._themed_widgets: list = []
        self._syncing_seq: bool = False

        self._install_crash_hooks()
        self._build_ui()
        self.nb = _TabHostProxy(self)
        self._bind_shortcuts()
        self.apply_theme(runtime=True)
        self._load_dictionary(silent=True)
        self._refresh_seq_ui()
        self._update_module_label()
        self._refresh_variant_label()
        self._refresh_dict_variant_label()
        self._refresh_slots_label()
        self._refresh_presets_combo()
        self._update_adv_subtitle()
        self._load_mascot()
        self._apply_mascot_visibility(initial=True)
        if self.lang != "zh":
            self.apply_language()

        self._after_ids.append(self.root.after(60, self._load_initial_texts))
        self._after_ids.append(self.root.after(200, self._poll_gpu_async))
        self._after_ids.append(self.root.after(450, self._auto_fetch_loras))
        if self._gallery_open:
            self._after_ids.append(self.root.after(650, lambda: self.gallery.load_history_async(silent=True)))
        self._after_ids.append(self.root.after(90, self._apply_window_acrylic))
        self._after_ids.append(self.root.after(550, self._apply_window_acrylic))
        if auto_wizard and not self.cfg.get("setup_completed", False):
            self._after_ids.append(self.root.after(320, lambda: self.open_setup_wizard(first_run=True)))
        self._poll_timer = self.root.after(100, self._poll)
        self._clock_timer = self.root.after(1000, self._tick_clock)
        self._gpu_timer = self.root.after(3000, self._tick_gpu)

    # ================================================================ Crash Hooks
    def _install_crash_hooks(self) -> None:
        def _record_crash(source: str, exc_type, exc_value, exc_tb) -> None:
            tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            try:
                append_jsonl(LOG_FILE, {"status": "crash", "source": source,
                                        "error": str(exc_value), "traceback": tb_text[-2000:]})
            except Exception:
                pass
            try:
                self._log(f"✗ 界面异常（{source}）：{exc_value}", "err")
            except Exception:
                pass
            try:
                messagebox.showerror("发生未捕获异常",
                                     f"{exc_value}\n\n完整堆栈已写入 运行日志.jsonl。")
            except Exception:
                pass

        self.root.report_callback_exception = lambda et, ev, tb: _record_crash("tk_callback", et, ev, tb)
        prev_hook = sys.excepthook

        def _sys_hook(et, ev, tb):
            _record_crash("sys_excepthook", et, ev, tb)
            if prev_hook:
                prev_hook(et, ev, tb)

        sys.excepthook = _sys_hook

    # ================================================================ Build UI
    def _build_ui(self) -> None:
        # ---------- Smooth-Resize Stage Container (decouples child relayout from live drag!) ----------
        self._stage = tk.Frame(self.root, bg=self.p["bg"], bd=0, highlightthickness=0)
        self._stage.place(x=0, y=0, width=self._init_w, height=self._init_h)
        self.root.bind("<Configure>", self._on_root_configure)

        # ---------- Floating Rounded Apple Frosted Glass Header (over live Win11 Acrylic) ----------
        self.topbar_card = GlassCard(self._stage, pad=(14, 9), radius=15, fill_key="glass", palette=self.p)
        self.topbar_card.pack(side="top", fill="x", padx=10, pady=(10, 0))
        self._themed_widgets.append(self.topbar_card)
        self.topbar = self.topbar_card.body

        top_main = ttk.Frame(self.topbar, style="Glass.TFrame")
        top_main.pack(fill="x")

        top_left = ttk.Frame(top_main, style="Glass.TFrame")
        top_left.pack(side="left", fill="both", expand=True)

        row_t1 = ttk.Frame(top_left, style="Glass.TFrame")
        row_t1.pack(fill="x")

        self.lbl_logo: tk.Label | None = None
        if self._logo_img is not None:
            self.lbl_logo = tk.Label(row_t1, image=self._logo_img, bg=self.p["glass"], bd=0, highlightthickness=0)
            self.lbl_logo.pack(side="left", padx=(0, 8))

        self.var_app_mode = tk.StringVar(value=APP_MODE)
        self.seg_app_mode = SegmentedControl(
            row_t1, self.var_app_mode,
            [("ANIMA", "anima"), ("SDXL", "sdxl")],
            command=self._switch_app_mode,
            surface_key="glass", height=26, font_size=8, palette=self.p,
        )
        self.seg_app_mode.configure(width=126)
        self.seg_app_mode.pack(side="left", padx=(0, 10))
        self._themed_widgets.append(self.seg_app_mode)
        Tooltip(self.seg_app_mode, "一键在 ANIMA 与 SDXL 工作流界面间切换")

        self.badge_status = StatusBadge(row_t1, text="就绪", state="idle", surface_key="glass", palette=self.p)
        self.badge_status.pack(side="left")
        self._themed_widgets.append(self.badge_status)

        self.lbl_app_title = ttk.Label(row_t1, text="ANIMA 批量跑图", style="Title.TLabel")
        self.lbl_app_title.pack(side="left", padx=(8, 10))

        self.lbl_status = ttk.Label(row_t1, text="就绪 · 等待开始", style="GlassMuted.TLabel")
        self.lbl_status.pack(side="left", fill="x", expand=True)

        row_t2 = ttk.Frame(top_left, style="Glass.TFrame")
        row_t2.pack(fill="x", pady=(4, 0))
        self.lbl_meta_batch = ttk.Label(row_t2, text="批次 —", style="GlassSmall.TLabel")
        self.lbl_meta_batch.pack(side="left")
        self.lbl_meta_prog = ttk.Label(row_t2, text="｜进度 0/0 组 · 0 张", style="GlassSmall.TLabel")
        self.lbl_meta_prog.pack(side="left", padx=(6, 0))
        self.lbl_meta_cur = ttk.Label(row_t2, text="｜当前 —", style="GlassSmall.TLabel")
        self.lbl_meta_cur.pack(side="left", padx=(6, 0))
        self.lbl_meta_eta = ttk.Label(row_t2, text="｜剩余 —", style="GlassSmall.TLabel")
        self.lbl_meta_eta.pack(side="left", padx=(6, 0))
        self.lbl_meta_queue = ttk.Label(row_t2, text="｜队列 空闲", style="GlassSmall.TLabel")
        self.lbl_meta_queue.pack(side="left", padx=(6, 0))

        top_right = ttk.Frame(top_main, style="Glass.TFrame")
        top_right.pack(side="right", padx=(10, 0))

        prog_col = ttk.Frame(top_right, style="Glass.TFrame")
        prog_col.pack(side="left", padx=(0, 10))
        self.lbl_prog_pct = ttk.Label(prog_col, text="0%", style="GlassMono.TLabel", anchor="e")
        self.lbl_prog_pct.pack(fill="x")
        self.progress = GlassProgressBar(prog_col, width=148, height=10, maximum=100, value=0,
                                         color_key="accent", surface_key="glass", palette=self.p)
        self.progress.pack(pady=(3, 0))
        self._themed_widgets.append(self.progress)

        self.mascot_slot = ttk.Frame(top_right, style="Glass.TFrame")
        self.mascot_slot.pack(side="left", padx=(0, 8))
        self.lbl_mascot = tk.Label(self.mascot_slot, text="", bg=self.p["glass"], bd=0, highlightthickness=0)
        self.lbl_mascot.pack()
        Tooltip(self.lbl_mascot, "DeepSeek 小肥鱼（可在左侧「界面与运行偏好」中关闭动画）")

        self.btn_gallery_toggle = GlassButton(
            top_right,
            text="收起画廊" if self._gallery_open else "展开画廊",
            command=self.toggle_gallery_panel,
            variant="ghost", height=30, min_width=76, radius=15,
            font_size=8, surface_key="glass", palette=self.p,
        )
        self.btn_gallery_toggle.pack(side="left", padx=(0, 6))
        self._themed_widgets.append(self.btn_gallery_toggle)
        Tooltip(self.btn_gallery_toggle, "显示或隐藏右侧独立画廊栏")

        self.btn_studio = GlassButton(top_right, text="工作流/模型",
                                      command=self.open_workflow_studio,
                                      variant="ghost", height=30, min_width=86, radius=15,
                                      font_size=8, surface_key="glass", palette=self.p)
        self.btn_studio.pack(side="left", padx=(0, 6))
        self._themed_widgets.append(self.btn_studio)
        Tooltip(self.btn_studio, "打开工作流与模型中心：一键在 ComfyUI 网页端查看/修改底模与节点参数，保存后自动同步回 GUI")

        self.btn_wizard = GlassButton(top_right, text="环境体检",
                                      command=lambda: self.open_setup_wizard(first_run=False),
                                      variant="ghost", height=30, min_width=80, radius=15,
                                      font_size=8, surface_key="glass", palette=self.p)
        self.btn_wizard.pack(side="left", padx=(0, 6))
        self._themed_widgets.append(self.btn_wizard)
        Tooltip(self.btn_wizard, "配置 ComfyUI 本地地址、检测工作流缺失节点与模型、快速挑选 LoRA")

        self.btn_theme = GlassButton(top_right, text="☀ 亮色", command=self.toggle_theme,
                                     variant="ghost", height=30, min_width=70, radius=15,
                                     font_size=8, surface_key="glass", palette=self.p)
        self.btn_theme.pack(side="left", padx=(0, 6))
        self._themed_widgets.append(self.btn_theme)
        Tooltip(self.btn_theme, "切换暗色 / 亮色磨砂亚克力主题 · Toggle Dark/Light theme")

        self.btn_lang = GlassButton(top_right, text="EN", command=self.toggle_language,
                                    variant="ghost", height=30, min_width=46, radius=15,
                                    font_size=8, surface_key="glass", palette=self.p)
        self.btn_lang.pack(side="left")
        self._themed_widgets.append(self.btn_lang)
        Tooltip(self.btn_lang, "切换界面语言（简体中文 / English）")

        # Header Row 2: Live Hardware Telemetry Strip (RAM + GPU% + VRAM + Power W + Temp °C)
        self.gpu_sep = tk.Frame(self.topbar, height=1, bd=0)
        self.gpu_sep.pack(fill="x", pady=(7, 5))

        gpu_row = ttk.Frame(self.topbar, style="Glass.TFrame")
        gpu_row.pack(fill="x")

        self.lbl_ram = ttk.Label(gpu_row, text="内存 —", style="GlassSmall.TLabel")
        self.lbl_ram.pack(side="left")
        self.ram_bar = GlassProgressBar(gpu_row, width=56, height=8, maximum=100, value=0,
                                        color_key="info", surface_key="glass", palette=self.p)
        self.ram_bar.pack(side="left", padx=(5, 10))
        self._themed_widgets.append(self.ram_bar)

        self.lbl_gpu_name = ttk.Label(gpu_row, text="GPU 检测中…", style="GlassMono.TLabel")
        self.lbl_gpu_name.pack(side="left")

        self.lbl_gpu_util = ttk.Label(gpu_row, text="占用 —", style="GlassSmall.TLabel")
        self.lbl_gpu_util.pack(side="left", padx=(10, 4))
        self.gpu_util_bar = GlassProgressBar(gpu_row, width=52, height=8, maximum=100, value=0,
                                             color_key="accent", surface_key="glass", palette=self.p)
        self.gpu_util_bar.pack(side="left", padx=(0, 10))
        self._themed_widgets.append(self.gpu_util_bar)

        self.lbl_vram_detail = ttk.Label(gpu_row, text="显存 —", style="GlassSmall.TLabel")
        self.lbl_vram_detail.pack(side="left")
        self.vram_bar = GlassProgressBar(gpu_row, width=68, height=8, maximum=100, value=0,
                                         color_key="ok", surface_key="glass", palette=self.p)
        self.vram_bar.pack(side="left", padx=(5, 10))
        self._themed_widgets.append(self.vram_bar)

        self.lbl_gpu_extra = ttk.Label(gpu_row, text="功耗 —", style="GlassSmall.TLabel")
        self.lbl_gpu_extra.pack(side="left")

        self.btn_free_vram = GlassButton(gpu_row, text="清理显存", command=self.on_free_vram,
                                         variant="ghost", height=24, min_width=70, radius=12,
                                         font_size=8, surface_key="glass", palette=self.p)
        self.btn_free_vram.pack(side="right")
        self._themed_widgets.append(self.btn_free_vram)
        Tooltip(self.btn_free_vram, "向 ComfyUI 发送 /free 卸载缓存模型并释放显存")

        self.btn_refresh_gpu = GlassButton(gpu_row, text="刷新", command=self._poll_gpu_async,
                                           variant="ghost", height=24, min_width=48, radius=12,
                                           font_size=8, surface_key="glass", palette=self.p)
        self.btn_refresh_gpu.pack(side="right", padx=(0, 6))
        self._themed_widgets.append(self.btn_refresh_gpu)

        # ---------- Main Horizontal Split View ----------
        main_wrap = ttk.Frame(self._stage, padding=(0, 0, 0, 0))
        main_wrap.pack(fill="both", expand=True, padx=10, pady=(8, 10))

        self.main_paned = ttk.PanedWindow(main_wrap, orient="horizontal")
        self.main_paned.pack(fill="both", expand=True)

        left_pane = ttk.Frame(self.main_paned)
        self.main_paned.add(left_pane, weight=4)

        # Bottom Floating Glass Action Dock
        self.dock_card = GlassCard(left_pane, pad=(10, 8), radius=14, palette=self.p)
        self.dock_card.pack(side="bottom", fill="x", pady=(8, 0))
        self._themed_widgets.append(self.dock_card)
        self.btns = self.dock_card
        self._build_action_dock(self.dock_card.body)

        # Top Apple Floating Segmented Tab Switcher
        self.var_tab = tk.StringVar(value="main")
        self.tab_switcher = SegmentedControl(
            left_pane,
            self.var_tab,
            [("✦ 抽样与控制", "main"), ("✎ 提示词 ①-⑥", "prompts")],
            command=self._switch_tab,
            surface_key="bg",
            height=34,
            font_size=9,
            palette=self.p,
        )
        self.tab_switcher.pack(side="top", fill="x", pady=(0, 8))
        self._themed_widgets.append(self.tab_switcher)
        self._iseg(self.tab_switcher, ["tab_main", "tab_prompts"])

        self.tab_container = ttk.Frame(left_pane)
        self.tab_container.pack(side="top", fill="both", expand=True)

        self.tab_main = ttk.Frame(self.tab_container)
        self.tab_prompts = ttk.Frame(self.tab_container)
        self._build_sampling_tab(self.tab_main)
        self._build_prompt_tab(self.tab_prompts)
        self.tab_main.pack(fill="both", expand=True)

        right_pane = ttk.Frame(self.main_paned)
        self.main_paned.add(right_pane, weight=3)

        self.right_paned = ttk.PanedWindow(right_pane, orient="vertical")
        self.right_paned.pack(fill="both", expand=True)

        # ---- Rightmost Dedicated Gallery Column ----
        self.gallery_pane = ttk.Frame(self.main_paned)
        if self._gallery_open:
            self.main_paned.add(self.gallery_pane, weight=3)

        self._build_preview_pane(self.right_paned, self.gallery_pane)
        self._build_log_pane(self.right_paned)

        self._after_ids.append(self.root.after(160, self._init_sashes))

    def _switch_tab(self, key: str) -> None:
        self.var_tab.set(key)
        self.tab_main.pack_forget()
        self.tab_prompts.pack_forget()
        if key == "prompts":
            self.tab_prompts.pack(fill="both", expand=True)
        else:
            self.tab_main.pack(fill="both", expand=True)

    def _init_sashes(self) -> None:
        try:
            w = self.main_paned.winfo_width()
            if w > 900:
                if self._gallery_open and len(self.main_paned.panes()) >= 3:
                    self.main_paned.sashpos(0, int(w * 0.36))
                    self.main_paned.sashpos(1, int(w * 0.69))
                else:
                    self.main_paned.sashpos(0, int(w * 0.50))
            h = self.right_paned.winfo_height()
            if h > 500:
                self.right_paned.sashpos(0, int(h * 0.58))
        except Exception:
            pass

    def toggle_gallery_panel(self) -> None:
        self._gallery_open = not self._gallery_open
        self.cfg["gallery_panel_open"] = self._gallery_open
        try:
            save_config(self.cfg)
        except Exception:
            pass
        if self._gallery_open:
            if str(self.gallery_pane) not in self.main_paned.panes():
                self.main_paned.add(self.gallery_pane, weight=3)
            self.btn_gallery_toggle.configure(text=self._t("btn_hide_gallery"))
            if not self.gallery.items and not self.gallery._loading_hist:
                self.gallery.load_history_async(silent=True)
        else:
            if str(self.gallery_pane) in self.main_paned.panes():
                self.main_paned.forget(self.gallery_pane)
            self.btn_gallery_toggle.configure(text=self._t("btn_show_gallery"))
        self._after_ids.append(self.root.after(80, self._init_sashes))

    def _build_action_dock(self, parent: ttk.Frame) -> None:
        row_a = ttk.Frame(parent, style="Card.TFrame")
        row_a.pack(fill="x", pady=(0, 6))
        self.btn_start = GlassButton(row_a, text="▶ 开始跑图", command=self.on_start,
                                     variant="accent", height=34, radius=11, font_size=9,
                                     bold=True, surface_key="surface", palette=self.p)
        self.btn_start.pack(side="left", expand=True, fill="x")
        self._themed_widgets.append(self.btn_start)
        Tooltip(self.btn_start, "开始新批次（快捷键 Ctrl+Enter）")

        self.btn_pause = GlassButton(row_a, text="暂停", command=self.on_pause,
                                     variant="secondary", height=34, radius=11, font_size=9,
                                     state="disabled", surface_key="surface", palette=self.p)
        self.btn_pause.pack(side="left", expand=True, fill="x", padx=(6, 0))
        self._themed_widgets.append(self.btn_pause)
        Tooltip(self.btn_pause, "暂停或继续当前批次（快捷键 Ctrl+P）")

        self.btn_skip = GlassButton(row_a, text="跳过本组", command=self.on_skip_group,
                                    variant="secondary", height=34, radius=11, font_size=9,
                                    state="disabled", surface_key="surface", palette=self.p)
        self.btn_skip.pack(side="left", expand=True, fill="x", padx=(6, 0))
        self._themed_widgets.append(self.btn_skip)
        Tooltip(self.btn_skip, "中断当前组并直接抽下一组（不停止整批）")

        self.btn_stop = GlassButton(row_a, text="■ 停止", command=self.on_stop,
                                    variant="danger", height=34, radius=11, font_size=9,
                                    bold=True, state="disabled", surface_key="surface", palette=self.p)
        self.btn_stop.pack(side="left", expand=True, fill="x", padx=(6, 0))
        self._themed_widgets.append(self.btn_stop)
        Tooltip(self.btn_stop, "立即中断并清空队列（快捷键 Ctrl+.）")

        row_b = ttk.Frame(parent, style="Card.TFrame")
        row_b.pack(fill="x")
        for idx, (ikey, txt, cmd, tip) in enumerate((
            ("btn_preflight", "预检", self.on_preflight, "一次性检查服务、模板、模型/LoRA、显存与抽样池"),
            ("btn_save", "保存设置", self.on_save, "原子保存配置到 config.json（Ctrl+S）"),
            ("btn_export_csv", "导出 Seed CSV", self.on_export_csv, "导出本批（或最近一批）Seed 清单"),
            ("btn_open_dir", "打开目录", self.on_open_dir, "打开脚本所在目录"),
        )):
            btn = GlassButton(row_b, text=txt, command=cmd, variant="secondary",
                              height=28, radius=9, font_size=8,
                              surface_key="surface", palette=self.p)
            btn.pack(side="left", expand=True, fill="x", padx=(0 if idx == 0 else 6, 0))
            self._themed_widgets.append(btn)
            self._ib(btn, ikey)
            Tooltip(btn, tip)

    def _build_sampling_tab(self, parent: ttk.Frame) -> None:
        c1 = tk.Canvas(parent, highlightthickness=0, borderwidth=0)
        vsb = ttk.Scrollbar(parent, orient="vertical", command=c1.yview)
        c1.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        c1.pack(side="left", fill="both", expand=True)
        self.left_canvas = c1
        self._left_scroller = SmoothScrollController(c1, step_px=115.0, responsiveness=16.5)

        left = ttk.Frame(c1, padding=(0, 0, 6, 6))
        self._left_window = c1.create_window((0, 0), window=left, anchor="nw")
        left.bind("<Configure>", self._on_left_inner_cfg)
        c1.bind("<Configure>", self._on_left_canvas_cfg)
        c1.bind("<Enter>", lambda _e: self.root.bind_all("<MouseWheel>", self._on_left_wheel))
        c1.bind("<Leave>", lambda _e: self.root.unbind_all("<MouseWheel>"))

        # ---------------- Card 1: 本批跑图 ----------------
        card_run = GlassCard(left, title="本批跑图", subtitle="每批快照一份设置", palette=self.p)
        card_run.pack(fill="x", pady=(0, 8))
        self._themed_widgets.append(card_run)
        self._icard(card_run, "card_run_title", "card_run_sub")
        b1 = card_run.body

        # ANIMA 工作流与字典版本（独立两行，150% DPI 绝不裁切！）
        wf_row = ttk.Frame(b1, style="Card.TFrame")
        wf_row.pack(fill="x", pady=(0, 6))
        self._il(ttk.Label(wf_row, text="工作流", style="CardMuted.TLabel", width=8), "lbl_workflow").pack(side="left")
        labels = [v[0] for v in VARIANTS.values()]
        self._variant_keys = list(VARIANTS.keys())
        self.var_variant = tk.StringVar(value=VARIANTS[self.cfg.get("variant", "standard")][0])
        self.cbo_variant = ttk.Combobox(wf_row, textvariable=self.var_variant,
                                        values=labels, state="readonly", width=13)
        self.cbo_variant.pack(side="left", padx=(4, 8))
        self.cbo_variant.bind("<<ComboboxSelected>>", lambda _e: self._on_variant_change())
        self.lbl_variant = ttk.Label(wf_row, text="", style="CardSmall.TLabel")
        self.lbl_variant.pack(side="left", fill="x", expand=True)
        btn_edit_mod = GlassButton(wf_row, text="改底模/节点", command=self.open_workflow_studio,
                                   variant="secondary", height=24, min_width=76, radius=8,
                                   font_size=8, surface_key="surface", palette=self.p)
        btn_edit_mod.pack(side="right", padx=(6, 0))
        self._themed_widgets.append(btn_edit_mod)
        self._ib(btn_edit_mod, "btn_edit_models")
        Tooltip(btn_edit_mod, "检查/修改本机 UNET 底模、CLIP、VAE、超分、检测器与采样参数，或去 ComfyUI 网页端编辑并同步")

        dv_row = ttk.Frame(b1, style="Card.TFrame")
        dv_row.pack(fill="x", pady=(0, 8))
        self._il(ttk.Label(dv_row, text="字典版", style="CardMuted.TLabel", width=8), "lbl_dict_ver").pack(side="left")
        dict_labels = [v[0] for v in DICT_VARIANTS.values()]
        self.var_dict_variant = tk.StringVar(
            value=DICT_VARIANTS[self.cfg.get("dict_variant", "anima_v3")][0]
        )
        self.cbo_dict_variant = ttk.Combobox(dv_row, textvariable=self.var_dict_variant,
                                             values=dict_labels, state="readonly", width=24)
        self.cbo_dict_variant.pack(side="left", padx=(4, 8))
        self.cbo_dict_variant.bind("<<ComboboxSelected>>", lambda _e: self._on_dict_variant_change())
        Tooltip(self.cbo_dict_variant, "支持跑图途中随时切换字典；配合「+ 追加」即可从下一组改用新字典")
        self.lbl_dict_variant = ttk.Label(dv_row, text="", style="CardSmall.TLabel")
        self.lbl_dict_variant.pack(side="left", fill="x", expand=True)

        ttk.Frame(b1, style="Hairline.TFrame", height=1).pack(fill="x", pady=(0, 8))

        r1 = ttk.Frame(b1, style="Card.TFrame")
        r1.pack(fill="x", pady=(0, 9))
        self._il(ttk.Label(r1, text="跑多少组", style="Card.TLabel"), "lbl_count").pack(side="left")
        self.var_count = tk.StringVar(value=str(self.cfg["count"]))
        ttk.Spinbox(r1, from_=1, to=9999, width=5, textvariable=self.var_count).pack(side="left", padx=(5, 10))

        self._il(ttk.Label(r1, text="每组", style="Card.TLabel"), "lbl_per_group").pack(side="left")
        self.var_min = tk.StringVar(value=str(self.cfg["min_images"]))
        self.var_max = tk.StringVar(value=str(self.cfg["max_images"]))
        ttk.Spinbox(r1, from_=1, to=9, width=2, textvariable=self.var_min).pack(side="left", padx=(4, 2))
        ttk.Label(r1, text="~", style="CardMuted.TLabel").pack(side="left")
        ttk.Spinbox(r1, from_=1, to=9, width=2, textvariable=self.var_max).pack(side="left", padx=(2, 3))
        self._il(ttk.Label(r1, text="张", style="CardMuted.TLabel"), "lbl_imgs_unit").pack(side="left", padx=(0, 10))

        self._il(ttk.Label(r1, text="前缀", style="Card.TLabel"), "lbl_prefix").pack(side="left")
        self.var_prefix = tk.StringVar(value=self.cfg["prefix"])
        ttk.Entry(r1, textvariable=self.var_prefix, width=10).pack(side="left", padx=(5, 0), fill="x", expand=True)

        g2 = ttk.Frame(b1, style="Card.TFrame")
        g2.pack(fill="x", pady=(0, 9))
        g2.columnconfigure(0, weight=1, uniform="g2")
        g2.columnconfigure(1, weight=1, uniform="g2")

        col_mode = ttk.Frame(g2, style="Card.TFrame")
        col_mode.grid(row=0, column=0, sticky="we", padx=(0, 8))
        self._il(ttk.Label(col_mode, text="抽样来源", style="CardMuted.TLabel"), "lbl_source").pack(anchor="w", pady=(0, 4))
        self.var_mode = tk.StringVar(value=self.cfg["mode"])
        self.seg_mode = SegmentedControl(
            col_mode, self.var_mode,
            [("动作", "action"), ("服装", "clothing"), ("混合", "mixed")],
            command=lambda _v: self._on_pool_filter_change(),
            min_width=180, palette=self.p,
        )
        self.seg_mode.pack(fill="x")
        self._themed_widgets.append(self.seg_mode)
        self._iseg(self.seg_mode, ["seg_action", "seg_clothing", "seg_mixed"])

        try:
            tpl_for_mods = load_api_template(self.cfg["api_template"])
            mod_defaults = module_states(tpl_for_mods)
            self._tpl_portrait = portrait_state(tpl_for_mods)
        except Exception:
            mod_defaults = {}
            self._tpl_portrait = bool(self.cfg.get("portrait", True))

        col_port = ttk.Frame(g2, style="Card.TFrame")
        col_port.grid(row=0, column=1, sticky="we")
        port_head = ttk.Frame(col_port, style="Card.TFrame")
        port_head.pack(fill="x", pady=(0, 4))
        self._il(ttk.Label(port_head, text="画幅方向", style="CardMuted.TLabel"), "lbl_aspect").pack(side="left")
        self.lbl_aspect_hint = ttk.Label(port_head, text="1024×1536", style="CardSmall.TLabel")
        self.lbl_aspect_hint.pack(side="right")
        init_aspect = str(self.cfg.get("aspect_mode", "") or "").strip().lower()
        if init_aspect not in ("portrait", "landscape", "random"):
            init_aspect = "portrait" if bool(self.cfg.get("portrait", self._tpl_portrait)) else "landscape"
        self.var_aspect = tk.StringVar(value=init_aspect)
        self.seg_portrait = SegmentedControl(
            col_port, self.var_aspect,
            [("竖图", "portrait"), ("横图", "landscape"), ("随机", "random")],
            command=lambda _v: (self._note_pending(), self._update_aspect_hint()),
            min_width=180, palette=self.p,
        )
        self.seg_portrait.pack(fill="x")
        self._themed_widgets.append(self.seg_portrait)
        self._iseg(self.seg_portrait, ["seg_aspect_port", "seg_aspect_land", "seg_aspect_rand"])
        Tooltip(self.seg_portrait, "选择竖图 1024×1536、横图 1536×1024，或「随机」让每张成图随机抽取竖/横画幅")
        self._update_aspect_hint()

        # 抽样方式（随机 / 顺序）+ 一键跑满动作 / 服饰 / 全部
        r_order = ttk.Frame(b1, style="Card.TFrame")
        r_order.pack(fill="x", pady=(0, 7))
        self._r_order = r_order
        self._il(ttk.Label(r_order, text="抽样方式", style="CardMuted.TLabel"), "lbl_order_mode").pack(side="left")
        self.var_order = tk.StringVar(value=self.cfg.get("order_mode", "random"))
        self.seg_order = SegmentedControl(
            r_order, self.var_order,
            [("随机", "random"), ("顺序", "sequential")],
            command=lambda _v: self._on_order_mode_change(),
            height=26, min_width=138, font_size=8, palette=self.p,
        )
        self.seg_order.pack(side="left", padx=(6, 8))
        self._themed_widgets.append(self.seg_order)
        self._iseg(self.seg_order, ["seg_order_rand", "seg_order_seq"])

        for ikey, txt, mk, tip in (
            ("btn_full_mixed", "跑满全部", "mixed", "一键切换「混合 + 顺序」并设范围 1 ~ 末尾，跑满全部可用 TAG 组"),
            ("btn_full_clothing", "跑满服饰", "clothing", "一键切换「服装 + 顺序」并设范围 1 ~ 末尾，跑满全部服饰 TAG 组"),
            ("btn_full_action", "跑满动作", "action", "一键切换「动作 + 顺序」并设范围 1 ~ 末尾，跑满全部动作 TAG 组"),
        ):
            bf = GlassButton(r_order, text=txt, command=lambda m=mk: self._on_run_all_preset(m),
                             variant="secondary", height=24, min_width=64, radius=8,
                             font_size=8, surface_key="surface", palette=self.p)
            bf.pack(side="right", padx=(4, 0))
            self._themed_widgets.append(bf)
            self._ib(bf, ikey)
            Tooltip(bf, tip)

        # 顺序范围行（仅在「顺序」模式显示：从第 N ~ M 组 + 到末尾 + 首尾组名预览）
        self.r_seq_box = ttk.Frame(b1, style="Card.TFrame")
        r_seq1 = ttk.Frame(self.r_seq_box, style="Card.TFrame")
        r_seq1.pack(fill="x")
        self._il(ttk.Label(r_seq1, text="顺序范围", style="CardMuted.TLabel"), "lbl_seq_range").pack(side="left")
        self._il(ttk.Label(r_seq1, text="第", style="Card.TLabel"), "lbl_seq_from").pack(side="left", padx=(6, 3))
        self.var_seq_start = tk.StringVar(value=str(self.cfg.get("seq_start", 1)))
        self.sp_seq_start = ttk.Spinbox(r_seq1, from_=1, to=99999, width=5, textvariable=self.var_seq_start)
        self.sp_seq_start.pack(side="left")
        ttk.Label(r_seq1, text="~", style="CardMuted.TLabel").pack(side="left", padx=4)
        init_end = int(self.cfg.get("seq_end", 0) or 0)
        self.var_seq_end = tk.StringVar(value=str(init_end) if init_end > 0 else "")
        self.sp_seq_end = ttk.Spinbox(r_seq1, from_=1, to=99999, width=5, textvariable=self.var_seq_end)
        self.sp_seq_end.pack(side="left")
        self._il(ttk.Label(r_seq1, text="组", style="CardMuted.TLabel"), "lbl_grp_unit").pack(side="left", padx=(3, 6))
        btn_end = GlassButton(r_seq1, text="到末尾", command=self._on_seq_to_end,
                              variant="secondary", height=23, min_width=52, radius=8,
                              font_size=8, surface_key="surface", palette=self.p)
        btn_end.pack(side="left")
        self._themed_widgets.append(btn_end)
        self._ib(btn_end, "btn_seq_to_end")
        Tooltip(btn_end, "将结束位置设为当前池最后一组（从起始组一直跑到末尾）")
        self.lbl_seq_count = ttk.Label(r_seq1, text="", style="CardSmall.TLabel")
        self.lbl_seq_count.pack(side="right")

        self.lbl_seq_preview = ttk.Label(self.r_seq_box, text="", style="CardSmall.TLabel",
                                         anchor="w", justify="left", wraplength=620)
        self.lbl_seq_preview.pack(fill="x", pady=(3, 0))
        if self.var_order.get() == "sequential":
            self.r_seq_box.pack(fill="x", pady=(0, 8))

        r4 = ttk.Frame(b1, style="Card.TFrame")
        r4.pack(fill="x", pady=(0, 9))
        self.var_r18g = tk.BooleanVar(value=bool(self.cfg["include_r18g"]))
        self.chk_r18g = AppleCheckbox(r4, self.var_r18g, text="含 R18G / 异种",
                                      command=self._on_pool_filter_change, palette=self.p)
        self.chk_r18g.pack(side="left")
        self._themed_widgets.append(self.chk_r18g)
        self._ic(self.chk_r18g, "chk_r18g")
        Tooltip(self.chk_r18g, "包含触手、虫、兽交等 R18G / 异种分组")

        self.var_clear = tk.BooleanVar(value=bool(self.cfg["clear_clothing_node"]))
        self.chk_clear = AppleCheckbox(r4, self.var_clear, text="服装任务时清空③服饰",
                                       command=self._note_pending, palette=self.p)
        self.chk_clear.pack(side="left", padx=(16, 0))
        self._themed_widgets.append(self.chk_clear)
        self._ic(self.chk_clear, "chk_clear_cloth")

        ttk.Frame(b1, style="Hairline.TFrame", height=1).pack(fill="x", pady=(2, 8))

        r5 = ttk.Frame(b1, style="Card.TFrame")
        r5.pack(fill="x")
        self._il(ttk.Label(r5, text="追加", style="Card.TLabel"), "lbl_extend").pack(side="left")
        self.var_extend = tk.StringVar(value=str(self.cfg.get("extend_count", 10)))
        ttk.Spinbox(r5, from_=1, to=9999, width=5, textvariable=self.var_extend).pack(side="left", padx=(6, 4))
        self._il(ttk.Label(r5, text="组", style="CardMuted.TLabel"), "lbl_grp_unit").pack(side="left")
        self.btn_extend = GlassButton(r5, text="+ 追加", command=self.on_extend,
                                      variant="secondary", height=26, min_width=64, radius=9,
                                      font_size=8, surface_key="surface", palette=self.p)
        self.btn_extend.pack(side="left", padx=(8, 10))
        self._themed_widgets.append(self.btn_extend)
        self._ib(self.btn_extend, "btn_extend")

        self.var_hot_append = tk.BooleanVar(value=bool(self.cfg.get("extend_apply", False)))
        chk_hot = AppleCheckbox(r5, self.var_hot_append, text="用最新设置", palette=self.p)
        chk_hot.pack(side="left")
        self._themed_widgets.append(chk_hot)
        self._ic(chk_hot, "chk_hot_append")
        self.lbl_extend = ttk.Label(r5, text="", style="CardSmall.TLabel")
        self.lbl_extend.pack(side="right")

        self.lbl_stats = ttk.Label(b1, text="字典载入中…", style="CardSmall.TLabel",
                                   anchor="w", justify="left", wraplength=620)
        self.lbl_stats.pack(fill="x", pady=(8, 0))

        # ---------------- Card 2: ANIMA 增强模块 ----------------
        card_mods = GlassCard(left, title="增强模块", subtitle="节点 74 / 75 / 78 / 81 / 82", palette=self.p)
        card_mods.pack(fill="x", pady=(0, 8))
        self._themed_widgets.append(card_mods)
        self._icard(card_mods, "card_mods_title", "card_mods_sub")
        bm = card_mods.body

        for ikey, txt, vals in (
            ("btn_all_on", "全开", {k: True for k in MODULE_NAMES}),
            ("btn_rec", "推荐", {"hires": True, "face": True, "eyes": False, "hands": True, "upscale": True}),
            ("btn_all_off", "全关", {k: False for k in MODULE_NAMES}),
        ):
            b = GlassButton(card_mods.header_right, text=txt,
                            command=lambda v=vals: self._set_modules(v),
                            variant="secondary", height=23, min_width=44, radius=8,
                            font_size=8, surface_key="surface", palette=self.p)
            b.pack(side="right", padx=(4, 0))
            self._themed_widgets.append(b)
            self._ib(b, ikey)

        cfg_mods = self.cfg.get("modules") or {}
        mgrid = ttk.Frame(bm, style="Card.TFrame")
        mgrid.pack(fill="x")
        for col in range(3):
            mgrid.columnconfigure(col, weight=1)
        for idx, (key, label) in enumerate(MODULE_NAMES.items()):
            var = tk.BooleanVar(value=bool(cfg_mods.get(key, mod_defaults.get(key, False))))
            self.var_modules[key] = var
            tog = AppleToggle(
                mgrid, var, text=label,
                command=lambda: (self._update_module_label(), self._note_pending()),
                palette=self.p, width=36, height=20,
            )
            tog.grid(row=idx // 3, column=idx % 3, sticky="w", padx=(0, 8), pady=4)
            self._themed_widgets.append(tog)
            self._ic(tog, f"mod_{key}")
            var.trace_add("write", lambda *_: self._update_module_label())

        self.lbl_modules = ttk.Label(bm, text="", style="CardSmall.TLabel", anchor="w")
        self.lbl_modules.pack(fill="x", pady=(6, 0))

        # ---------------- Card 3: 角色 LoRA ----------------
        card_lora = GlassCard(left, title="角色 LoRA", subtitle="Power Lora Loader", palette=self.p)
        card_lora.pack(fill="x", pady=(0, 8))
        self._themed_widgets.append(card_lora)
        self._icard(card_lora, "card_lora_title", "card_lora_sub")
        bl = card_lora.body

        # 角色预设快捷条（提示词 + LoRA 一键保存与载入，与「提示词」页共享同一预设列表）
        rl0 = ttk.Frame(bl, style="Card.TFrame")
        rl0.pack(fill="x", pady=(0, 7))
        self._il(ttk.Label(rl0, text="角色预设", style="CardMuted.TLabel"), "lbl_char_preset").pack(side="left")
        self.var_preset = tk.StringVar(value="")
        self.cbo_preset_quick = ttk.Combobox(rl0, textvariable=self.var_preset,
                                             state="readonly", width=18)
        self.cbo_preset_quick.pack(side="left", padx=(6, 4), fill="x", expand=True)
        Tooltip(self.cbo_preset_quick, "选择角色预设：一键载入/保存整套 ①②③⑤⑥ 提示词 + 当前角色 LoRA 与强度")
        btn_pl = GlassButton(rl0, text="载入", command=self.on_load_preset,
                             variant="secondary", height=25, min_width=46, radius=8,
                             font_size=8, surface_key="surface", palette=self.p)
        btn_pl.pack(side="left", padx=(0, 4))
        self._themed_widgets.append(btn_pl)
        self._ib(btn_pl, "btn_load")
        btn_ps = GlassButton(rl0, text="存预设", command=self.on_save_preset,
                             variant="secondary", height=25, min_width=54, radius=8,
                             font_size=8, surface_key="surface", palette=self.p)
        btn_ps.pack(side="left")
        self._themed_widgets.append(btn_ps)
        self._ib(btn_ps, "btn_save_preset_short")
        Tooltip(btn_ps, "将当前 ①②③⑤⑥ 提示词与下方角色 LoRA/强度一起保存为预设")

        rl1 = ttk.Frame(bl, style="Card.TFrame")
        rl1.pack(fill="x", pady=(0, 7))
        self._il(ttk.Label(rl1, text="选择", style="Card.TLabel"), "lbl_select").pack(side="left")
        self.var_lora = tk.StringVar(value=self.cfg.get("lora_name", ""))
        self.cbo_lora = ttk.Combobox(rl1, textvariable=self.var_lora, values=[])
        self.cbo_lora.pack(side="left", padx=6, fill="x", expand=True)
        self.cbo_lora.bind("<<ComboboxSelected>>", lambda _e: (self._mark_lora_touched(), self._note_pending()))
        self.cbo_lora.bind("<KeyRelease>", lambda _e: (self._mark_lora_touched(), self._note_pending()))
        btn_ref = GlassButton(rl1, text="刷新", command=self.on_refresh_loras,
                              variant="secondary", height=27, min_width=52, radius=9,
                              font_size=8, surface_key="surface", palette=self.p)
        btn_ref.pack(side="left")
        self._themed_widgets.append(btn_ref)
        self._ib(btn_ref, "btn_refresh")

        rl2 = ttk.Frame(bl, style="Card.TFrame")
        rl2.pack(fill="x")
        self._il(ttk.Label(rl2, text="强度", style="Card.TLabel"), "lbl_strength").pack(side="left")
        self.var_lora_strength = tk.StringVar(value=str(self.cfg.get("lora_strength", 1.0)))
        ttk.Spinbox(rl2, from_=0.1, to=2.0, increment=0.05, width=6,
                    textvariable=self.var_lora_strength).pack(side="left", padx=(6, 12))
        self.var_lora_only = tk.BooleanVar(value=bool(self.cfg.get("lora_only", True)))
        chk_lo = AppleCheckbox(rl2, self.var_lora_only, text="只启用这一个（关掉其它槽位）",
                               command=self._note_pending, palette=self.p)
        chk_lo.pack(side="left")
        self._themed_widgets.append(chk_lo)
        self._ic(chk_lo, "chk_lora_only")
        btn_tpl = GlassButton(rl2, text="打开模板", command=self.on_open_template,
                              variant="secondary", height=26, min_width=72, radius=9,
                              font_size=8, surface_key="surface", palette=self.p)
        btn_tpl.pack(side="right")
        self._themed_widgets.append(btn_tpl)
        self._ib(btn_tpl, "btn_open_tpl")

        self.lbl_lora_slots = ttk.Label(bl, text="模板里的 LoRA：—", style="CardSmall.TLabel",
                                        anchor="w", justify="left", wraplength=580)
        self.lbl_lora_slots.pack(fill="x", pady=(7, 0))

        # ---------------- Card 4: 界面与运行偏好（小肥鱼 · 亚克力 · 画廊与删图规则） ----------------
        card_pref = GlassCard(left, title="界面与运行偏好", subtitle="动画 · 亚克力 · 画廊 · 删图", palette=self.p)
        card_pref.pack(fill="x", pady=(0, 8))
        self._themed_widgets.append(card_pref)
        self._icard(card_pref, "card_pref_title", "card_pref_sub")
        bp = card_pref.body

        rp1 = ttk.Frame(bp, style="Card.TFrame")
        rp1.pack(fill="x", pady=(0, 9))

        self.var_mascot = tk.BooleanVar(value=bool(self.cfg.get("mascot_enabled", True)))
        self.tog_mascot = AppleToggle(rp1, self.var_mascot, text="小肥鱼动画",
                                      command=self._on_toggle_mascot, palette=self.p)
        self.tog_mascot.pack(side="left")
        self._themed_widgets.append(self.tog_mascot)
        self._ic(self.tog_mascot, "tog_mascot")

        self.var_acrylic = tk.BooleanVar(value=bool(self.cfg.get("acrylic_enabled", True)))
        self.tog_acrylic = AppleToggle(rp1, self.var_acrylic, text="磨砂亚克力质感",
                                       command=self._on_toggle_acrylic, palette=self.p)
        self.tog_acrylic.pack(side="left", padx=(16, 0))
        self._themed_widgets.append(self.tog_acrylic)
        self._ic(self.tog_acrylic, "tog_acrylic")

        self.var_preview = tk.BooleanVar(value=bool(self.cfg["preview"]))
        self.tog_preview = AppleToggle(rp1, self.var_preview, text="显示预览",
                                       command=self._on_toggle_preview, palette=self.p)
        self.tog_preview.pack(side="left", padx=(16, 0))
        self._themed_widgets.append(self.tog_preview)
        self._ic(self.tog_preview, "tog_preview")

        rp2 = ttk.Frame(bp, style="Card.TFrame")
        rp2.pack(fill="x", pady=(0, 8))
        self._il(ttk.Label(rp2, text="失败重试", style="Card.TLabel"), "lbl_retry").pack(side="left")
        self.var_retry = tk.StringVar(value=str(self.cfg.get("retry_count", 1)))
        ttk.Spinbox(rp2, from_=0, to=5, width=4, textvariable=self.var_retry).pack(side="left", padx=(6, 4))
        self._il(ttk.Label(rp2, text="次", style="CardMuted.TLabel"), "lbl_times_unit").pack(side="left", padx=(0, 14))

        self._il(ttk.Label(rp2, text="超时", style="Card.TLabel"), "lbl_timeout").pack(side="left")
        self.var_timeout = tk.StringVar(value=str(self.cfg.get("job_timeout", 900)))
        ttk.Spinbox(rp2, from_=60, to=3600, increment=60, width=6,
                    textvariable=self.var_timeout).pack(side="left", padx=(6, 4))
        self._il(ttk.Label(rp2, text="秒", style="CardMuted.TLabel"), "lbl_sec_unit").pack(side="left", padx=(0, 14))

        self.var_shutdown = tk.BooleanVar(value=False)
        chk_sd = AppleCheckbox(rp2, self.var_shutdown, text="完成后自动关机", palette=self.p)
        chk_sd.pack(side="right")
        self._themed_widgets.append(chk_sd)
        self._ic(chk_sd, "chk_shutdown")

        ttk.Frame(bp, style="Hairline.TFrame", height=1).pack(fill="x", pady=(0, 8))

        rp3 = ttk.Frame(bp, style="Card.TFrame")
        rp3.pack(fill="x")
        self._il(ttk.Label(rp3, text="画廊上限", style="Card.TLabel"), "lbl_gal_limit").pack(side="left")
        self.var_gallery_limit = tk.StringVar(value=str(self.cfg.get("gallery_limit", 50)))
        sp_gl = ttk.Spinbox(rp3, from_=5, to=500, increment=10, width=4,
                            textvariable=self.var_gallery_limit, command=self._on_gallery_prefs_change)
        sp_gl.pack(side="left", padx=(5, 3))
        sp_gl.bind("<FocusOut>", lambda _e: self._on_gallery_prefs_change())
        sp_gl.bind("<Return>", lambda _e: self._on_gallery_prefs_change())
        self._il(ttk.Label(rp3, text="张", style="CardMuted.TLabel"), "lbl_imgs_unit").pack(side="left", padx=(0, 12))
        Tooltip(sp_gl, "画廊最多加载并保留的最新成图数量（默认 50 张以防卡顿）")

        self.var_del_shared = tk.BooleanVar(value=bool(self.cfg.get("delete_shared", True)))
        chk_ds = AppleCheckbox(rp3, self.var_del_shared, text="删 _Share_ 无词图",
                               command=self._on_gallery_prefs_change, palette=self.p)
        chk_ds.pack(side="left")
        self._themed_widgets.append(chk_ds)
        self._ic(chk_ds, "chk_del_shared")
        Tooltip(chk_ds, "一键「删龟图」时删除 _Share_ 目录中无 prompts 元数据的共享图（默认开启）")

        self.var_del_output = tk.BooleanVar(value=bool(self.cfg.get("delete_output", False)))
        chk_do = AppleCheckbox(rp3, self.var_del_output, text="同时删 output 原图",
                               command=self._on_gallery_prefs_change, palette=self.p)
        chk_do.pack(side="left", padx=(12, 0))
        self._themed_widgets.append(chk_do)
        self._ic(chk_do, "chk_del_output")
        Tooltip(chk_do, "勾选后一键「删龟图」会同时删除 output 目录带 prompts 的原图（默认关闭，保留原图）")

        rp4 = ttk.Frame(bp, style="Card.TFrame")
        rp4.pack(fill="x", pady=(8, 0))
        self._il(ttk.Label(rp4, text="_Share_ 格式", style="Card.TLabel"), "lbl_share_fmt").pack(side="left")
        self.var_share_format = tk.StringVar(value=self.cfg.get("share_format", "png"))
        self.seg_share_fmt = SegmentedControl(
            rp4, self.var_share_format,
            [("PNG", "png"), ("JPG", "jpg"), ("WebP", "webp")],
            command=lambda _v: self._on_share_format_change(),
            height=24, min_width=162, font_size=8, palette=self.p,
        )
        self.seg_share_fmt.pack(side="left", padx=(6, 10))
        self._themed_widgets.append(self.seg_share_fmt)
        Tooltip(self.seg_share_fmt, "设置 _Share_ 文件夹内无工作流分享副本的输出格式（选 JPG/WebP 可大幅省空间；output 主图始终保留完整 PNG）")

        self._il(ttk.Label(rp4, text="画质", style="CardMuted.TLabel"), "lbl_share_qual").pack(side="left")
        self.var_share_quality = tk.StringVar(value=str(self.cfg.get("share_quality", 95)))
        self.sp_share_qual = ttk.Spinbox(rp4, from_=50, to=100, increment=5, width=4,
                                         textvariable=self.var_share_quality)
        self.sp_share_qual.pack(side="left", padx=(5, 2))
        ttk.Label(rp4, text="%", style="CardMuted.TLabel").pack(side="left")
        self._il(ttk.Label(rp4, text="仅影响 _Share_ 无词副本", style="CardSmall.TLabel"), "lbl_share_hint").pack(side="right")
        self._sync_share_quality_state()

        # ---------------- Collapsible 1: 高级 · 路径与服务地址（默认收起） ----------------
        self.sec_adv = CollapsibleSection(
            left, title="高级 · 路径与服务地址", subtitle="", expanded=False, palette=self.p
        )
        self.sec_adv.pack(fill="x", pady=(0, 8))
        self._themed_widgets.append(self.sec_adv)
        adv = self.sec_adv.content

        self.var_server = tk.StringVar(value=self.cfg["server_url"])
        self.var_dict = tk.StringVar(value=self.cfg["dictionary"])
        self.var_api = tk.StringVar(value=self.cfg["api_template"])
        self.var_ui = tk.StringVar(value=self.cfg.get("ui_workflow", ""))
        self.var_output_dir = tk.StringVar(value=self.cfg.get("comfy_output_dir", ""))

        self._path_row(adv, 0, "ComfyUI 地址", self.var_server, None, "检测", lkey="lbl_server_url", akey="btn_check_srv")
        self._path_row(adv, 1, "TAG 字典", self.var_dict, self._browse_dict, "载入", lkey="lbl_tag_dict", akey="btn_load_dict")
        self._path_row(adv, 2, "API 工作流", self.var_api, self._browse_api, "检查", lkey="lbl_api_wf", akey="btn_check_tpl")
        self._path_row(adv, 3, "界面工作流", self.var_ui, self._browse_ui, None, lkey="lbl_ui_wf")
        self._path_row(adv, 4, "output 目录", self.var_output_dir, self._browse_output_dir, None, lkey="lbl_output_dir")

        # ---------------- Collapsible 2: 批量工具 · 种子 / 起始组 / 跳过（默认收起） ----------------
        self.sec_batch = CollapsibleSection(
            left, title="批量工具 · 种子 / 起始组 / 跳过", subtitle="默认随机种子 · 不放回抽样",
            expanded=False, palette=self.p,
        )
        self.sec_batch.pack(fill="x", pady=(0, 4))
        self._themed_widgets.append(self.sec_batch)
        bt = self.sec_batch.content
        bt.columnconfigure(1, weight=1)

        self._il(ttk.Label(bt, text="种子模式", style="Card.TLabel"), "lbl_seed_mode").grid(row=0, column=0, sticky="w", pady=4)
        seed_row = ttk.Frame(bt, style="Card.TFrame")
        seed_row.grid(row=0, column=1, sticky="we", padx=(8, 0), pady=4)
        self.var_seed_mode = tk.StringVar(value=self.cfg.get("seed_mode", "random"))
        seg_seed = SegmentedControl(seed_row, self.var_seed_mode,
                                    [("随机", "random"), ("固定", "fixed")],
                                    command=lambda _v: self._note_pending(),
                                    height=26, font_size=8, palette=self.p)
        seg_seed.pack(side="left")
        self._themed_widgets.append(seg_seed)
        self._iseg(seg_seed, ["seg_seed_rand", "seg_seed_fixed"])
        self.var_fixed_seed = tk.StringVar(value=str(self.cfg.get("fixed_seed", 0)))
        ttk.Entry(seed_row, textvariable=self.var_fixed_seed, width=16).pack(side="left", padx=(8, 4), fill="x", expand=True)
        btn_rnd = GlassButton(seed_row, text="随机", command=lambda: self.var_fixed_seed.set(str(random.randint(1, MAX_COMFY_SEED))),
                              variant="secondary", height=25, min_width=48, radius=8, font_size=8,
                              surface_key="surface", palette=self.p)
        btn_rnd.pack(side="left")
        self._themed_widgets.append(btn_rnd)
        self._ib(btn_rnd, "btn_rand_seed")

        self._il(ttk.Label(bt, text="从某组开始", style="Card.TLabel"), "lbl_start_grp").grid(row=1, column=0, sticky="w", pady=4)
        self.var_start_group = tk.StringVar(value=self.cfg.get("start_group", ""))
        ttk.Entry(bt, textvariable=self.var_start_group).grid(row=1, column=1, sticky="we", padx=(8, 0), pady=4)

        self._il(ttk.Label(bt, text="跳过关键词", style="Card.TLabel"), "lbl_skip_kw").grid(row=2, column=0, sticky="w", pady=4)
        self.var_skip_groups = tk.StringVar(value=self.cfg.get("skip_groups", ""))
        ttk.Entry(bt, textvariable=self.var_skip_groups).grid(row=2, column=1, sticky="we", padx=(8, 0), pady=4)

        self._il(ttk.Label(
            bt,
            text="说明：起始组可填编号（如 12）或组名子串，将作为本批第 1 组；跳过关键词用逗号分隔。",
            style="CardSmall.TLabel", wraplength=560, justify="left",
        ), "batch_tools_hint").grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))

        self.var_count.trace_add("write", lambda *_: self._on_count_change())
        self.var_seq_start.trace_add("write", lambda *_: self._on_seq_bounds_change())
        self.var_seq_end.trace_add("write", lambda *_: self._on_seq_bounds_change())
        self.var_skip_groups.trace_add("write", lambda *_: self._refresh_seq_ui(clamp_end=True))
        for v in (self.var_min, self.var_max, self.var_prefix, self.var_lora_strength, self.var_fixed_seed, self.var_share_quality):
            v.trace_add("write", lambda *_: self._note_pending())

    def _build_prompt_tab(self, parent: ttk.Frame) -> None:
        box = ttk.Frame(parent, padding=(0, 0, 0, 0))
        box.pack(fill="both", expand=True)

        bar_card = GlassCard(box, pad=(10, 7), radius=12, palette=self.p)
        bar_card.pack(fill="x", pady=(0, 8))
        self._themed_widgets.append(bar_card)
        bar_top = bar_card.body

        self._il(ttk.Label(bar_top, text="预设（含LoRA）", style="CardMuted.TLabel"), "lbl_preset").pack(side="left")
        self.cbo_preset = ttk.Combobox(bar_top, textvariable=self.var_preset,
                                       state="readonly", width=15)
        self.cbo_preset.pack(side="left", padx=(6, 4))
        for ikey, txt, cmd, mw in (
            ("btn_load", "载入", self.on_load_preset, 46),
            ("btn_save_preset", "存为预设", self.on_save_preset, 66),
            ("btn_delete", "删除", self.on_delete_preset, 46),
        ):
            b = GlassButton(bar_top, text=txt, command=cmd, variant="secondary",
                            height=26, min_width=mw, radius=8, font_size=8,
                            surface_key="surface", palette=self.p)
            b.pack(side="left", padx=(4, 0))
            self._themed_widgets.append(b)
            self._ib(b, ikey)

        for ikey, txt, cmd, mw in (
            ("btn_write_tpl", "写回模板", self.on_save_texts_to_api, 68),
            ("btn_from_ui", "界面工作流", self.on_load_texts_from_ui, 76),
            ("btn_from_tpl", "从模板读", self.on_load_texts_from_api, 66),
        ):
            b = GlassButton(bar_top, text=txt, command=cmd, variant="secondary",
                            height=26, min_width=mw, radius=8, font_size=8,
                            surface_key="surface", palette=self.p)
            b.pack(side="right", padx=(4, 0))
            self._themed_widgets.append(b)
            self._ib(b, ikey)

        grid = ttk.Frame(box)
        grid.pack(fill="both", expand=True)
        for col in range(2):
            grid.columnconfigure(col, weight=1, uniform="pcol")
        for row in range(3):
            grid.rowconfigure(row, weight=1, uniform="prow")

        for idx, (key, label) in enumerate(TEXT_SPECS):
            r, c = divmod(idx, 2)
            pcard = GlassCard(grid, pad=(10, 8), radius=12, palette=self.p)
            pcard.grid(row=r, column=c, sticky="nsew",
                       padx=(0 if c == 0 else 4, 4 if c == 0 else 0),
                       pady=(0 if r == 0 else 4, 4 if r < 2 else 0))
            self._themed_widgets.append(pcard)

            hdr = ttk.Frame(pcard.body, style="Card.TFrame")
            hdr.pack(fill="x", pady=(0, 5))
            title_txt = label + ("（抽样·只读）" if key not in EDITABLE_TEXT else "")
            self._il(ttk.Label(hdr, text=title_txt, style="CardBold.TLabel"), f"p_{key}").pack(side="left")

            len_lbl = ttk.Label(hdr, text="0 字", style="CardMono.TLabel")
            len_lbl.pack(side="right")
            self._text_len_labels[key] = len_lbl

            if key in EDITABLE_TEXT:
                b_clr = GlassButton(hdr, text="清空", command=lambda k=key: self._clear_single_text(k),
                                    variant="secondary", height=22, min_width=40, radius=7,
                                    font_size=8, surface_key="surface", palette=self.p)
                b_clr.pack(side="right", padx=(0, 5))
                self._themed_widgets.append(b_clr)
                self._ib(b_clr, "btn_clear")

                b_tpl = GlassButton(hdr, text="还原", command=lambda k=key: self._reload_single_text(k),
                                    variant="secondary", height=22, min_width=40, radius=7,
                                    font_size=8, surface_key="surface", palette=self.p)
                b_tpl.pack(side="right", padx=(0, 4))
                self._themed_widgets.append(b_tpl)
                self._ib(b_tpl, "btn_reset")

            twrap = ttk.Frame(pcard.body, style="Card.TFrame")
            twrap.pack(fill="both", expand=True)
            txt = tk.Text(
                twrap, height=7, wrap="word", font=(MONO_FONT, 9),
                relief="flat", borderwidth=0, padx=7, pady=5, undo=True, maxundo=-1,
            )
            sb = ttk.Scrollbar(twrap, orient="vertical", command=txt.yview)
            txt.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            txt.pack(side="left", fill="both", expand=True)

            txt.bind("<MouseWheel>", lambda e, w=txt: self._text_wheel(e, w))
            txt.bind("<Control-Return>", lambda _e: (self.on_start(), "break")[1])
            txt.bind("<Control-KP_Enter>", lambda _e: (self.on_start(), "break")[1])
            if key not in EDITABLE_TEXT:
                txt.configure(state="disabled")
            else:
                txt.bind("<Control-a>", lambda _e, w=txt: (w.tag_add("sel", "1.0", "end-1c"), "break")[1])
                txt.bind("<<Modified>>", lambda _e, k=key: self._on_text_modified(k))
            self.texts[key] = txt

        foot = ttk.Frame(box)
        foot.pack(fill="x", pady=(5, 0))
        self._il(ttk.Label(foot, text="提示：Ctrl+Enter 可直接开始跑图；留空的段提交时会自动关闭对应段开关。",
                           style="Small.TLabel"), "prompt_foot_note").pack(side="left")
        self.lbl_text_len = ttk.Label(foot, text="", style="Small.TLabel")
        self.lbl_text_len.pack(side="right")

    def _build_preview_pane(self, paned: ttk.PanedWindow, gallery_parent: ttk.Frame | None = None) -> None:
        self.gallery = GalleryPreviewPane(
            paned,
            gallery_parent=gallery_parent,
            palette=self.p,
            tmp_preview=TMP_PREVIEW,
            log_file=LOG_FILE,
            get_server_url=lambda: self.var_server.get().strip(),
            on_log=self._log,
            is_preview_enabled=lambda: bool(self.var_preview.get()),
            get_gallery_limit=self._get_gallery_limit,
            get_delete_options=lambda: (bool(self.var_del_shared.get()), bool(self.var_del_output.get())),
            get_output_dir=lambda: self.var_output_dir.get().strip(),
            lang=self.lang,
        )
        paned.add(self.gallery.card, weight=2)
        if gallery_parent is not None:
            self.gallery.gallery_card.pack(fill="both", expand=True)
        self.card_preview = self.gallery.card
        self.preview_well = self.gallery.preview_well
        self.lbl_preview = self.gallery.lbl_preview
        self.lbl_preview_meta = self.gallery.lbl_meta

    def _get_gallery_limit(self) -> int:
        try:
            return max(5, min(500, int(self.var_gallery_limit.get() or 50)))
        except ValueError:
            return 50

    def _on_gallery_prefs_change(self) -> None:
        lim = self._get_gallery_limit()
        self.var_gallery_limit.set(str(lim))
        self.cfg["gallery_limit"] = lim
        self.cfg["delete_shared"] = bool(self.var_del_shared.get())
        self.cfg["delete_output"] = bool(self.var_del_output.get())
        try:
            save_config(self.cfg)
        except Exception:
            pass
        if hasattr(self, "gallery"):
            self.gallery.refresh_settings_ui()

    def _build_log_pane(self, paned: ttk.PanedWindow) -> None:
        card = GlassCard(paned, title="运行日志", palette=self.p, pad=(12, 9))
        paned.add(card, weight=3)
        self._themed_widgets.append(card)
        self._icard(card, "card_log_title", None)
        self.card_log = card

        hdr_r = card.header_right
        self.var_log_filter = tk.StringVar(value="all")
        self.seg_log_filter = SegmentedControl(
            hdr_r, self.var_log_filter,
            [("全部", "all"), ("结果", "result"), ("错误", "err")],
            command=lambda _v: self._apply_log_filter(),
            height=24, font_size=8, palette=self.p,
        )
        self.seg_log_filter.pack(side="left", padx=(0, 8))
        self._themed_widgets.append(self.seg_log_filter)
        self._iseg(self.seg_log_filter, ["log_all", "log_res", "log_err"])

        self.var_collapse_stages = tk.BooleanVar(value=bool(self.cfg.get("log_collapse_stages", False)))
        chk_fold = AppleCheckbox(hdr_r, self.var_collapse_stages, text="折叠",
                                 command=self._apply_stage_fold, palette=self.p)
        chk_fold.pack(side="left", padx=(0, 6))
        self._themed_widgets.append(chk_fold)
        self._ic(chk_fold, "chk_fold")
        Tooltip(chk_fold, "折叠或展开 WebSocket 实时采样进度条行")

        b_copy = GlassButton(hdr_r, text="复制", command=self.on_copy_batch_log,
                             variant="secondary", height=24, min_width=44, radius=8,
                             font_size=8, surface_key="surface", palette=self.p)
        b_copy.pack(side="left", padx=(0, 4))
        self._themed_widgets.append(b_copy)
        self._ib(b_copy, "btn_copy")
        Tooltip(b_copy, "复制当前批次日志到剪贴板")

        b_clr = GlassButton(hdr_r, text="清空", command=self.on_clear_log,
                            variant="secondary", height=24, min_width=44, radius=8,
                            font_size=8, surface_key="surface", palette=self.p)
        b_clr.pack(side="left")
        self._themed_widgets.append(b_clr)
        self._ib(b_clr, "btn_clear")

        log_wrap = ttk.Frame(card.body, style="Card.TFrame")
        log_wrap.pack(fill="both", expand=True)

        self.log = tk.Text(
            log_wrap, height=12, wrap="word", font=(MONO_FONT, 9),
            relief="flat", borderwidth=0, padx=9, pady=7, state="disabled",
        )
        vsb = ttk.Scrollbar(log_wrap, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)

    def _path_row(self, parent, row, label, var, browse, action,
                  *, lkey: str | None = None, akey: str | None = None):
        lbl = ttk.Label(parent, text=label, style="Card.TLabel")
        lbl.grid(row=row, column=0, sticky="w", pady=4)
        if lkey:
            self._il(lbl, lkey)
        ttk.Entry(parent, textvariable=var).grid(row=row, column=1, sticky="we", padx=(8, 4), pady=4)
        if browse:
            b = GlassButton(parent, text="浏览", command=browse, variant="secondary",
                            height=26, min_width=48, radius=8, font_size=8,
                            surface_key="surface", palette=self.p)
            b.grid(row=row, column=2, padx=(0, 4))
            self._themed_widgets.append(b)
            self._ib(b, "btn_browse")
        act_map = {
            "检测": self.on_check_server,
            "载入": lambda: self._load_dictionary(),
            "检查": self.on_check_template,
        }
        if action in act_map:
            b2 = GlassButton(parent, text=action, command=act_map[action], variant="secondary",
                             height=26, min_width=48, radius=8, font_size=8,
                             surface_key="surface", palette=self.p)
            b2.grid(row=row, column=3)
            self._themed_widgets.append(b2)
            if akey:
                self._ib(b2, akey)
        parent.columnconfigure(1, weight=1)

    def _bind_shortcuts(self) -> None:
        self.root.bind("<Control-Return>", lambda _e: self.on_start())
        self.root.bind("<Control-KP_Enter>", lambda _e: self.on_start())
        self.root.bind("<Control-p>", lambda _e: self.on_pause())
        self.root.bind("<Control-P>", lambda _e: self.on_pause())
        self.root.bind("<Control-period>", lambda _e: self.on_stop())
        self.root.bind("<Control-s>", lambda _e: self.on_save())
        self.root.bind("<Control-S>", lambda _e: self.on_save())

    # ================================================================ GPU / VRAM Monitor
    def _poll_gpu_async(self) -> None:
        if self._closing or self._gpu_busy:
            return
        self._gpu_busy = True
        url = self.var_server.get().strip()

        def work():
            info = query_gpu_stats(None)
            if info:
                self.events.put({"kind": "gpu_stats", "info": info, "keep_busy": True})
            comfy_stats = None
            try:
                comfy_stats = ComfyClient(url, timeout=0.6).stats()
            except Exception:
                pass
            if comfy_stats:
                info = query_gpu_stats(comfy_stats)
            self.events.put({"kind": "gpu_stats", "info": info, "keep_busy": False})

        threading.Thread(target=work, daemon=True).start()

    def _tick_gpu(self) -> None:
        if self._closing:
            return
        self._poll_gpu_async()
        self._gpu_timer = self.root.after(3000, self._tick_gpu)

    def _render_gpu_stats(self, info: dict | None, keep_busy: bool = False) -> None:
        if not keep_busy:
            self._gpu_busy = False
        self._last_gpu = info
        if not info:
            self.lbl_ram.configure(text=f"{self._t('hw_ram')} —")
            self.ram_bar.set_value(0, 100, "info")
            self.lbl_gpu_name.configure(text=self._t("hw_gpu_none"))
            self.lbl_gpu_util.configure(text=f"{self._t('hw_util')} —")
            self.gpu_util_bar.set_value(0, 100, "accent")
            self.lbl_vram_detail.configure(text=f"{self._t('hw_vram')} —")
            self.vram_bar.set_value(0, 100, "accent")
            self.lbl_gpu_extra.configure(text=f"{self._t('hw_power')} —")
            return

        ram = info.get("ram")
        if ram:
            rpct = float(ram["pct"])
            rcol = "err" if rpct >= 90 else ("warn" if rpct >= 75 else "info")
            self.lbl_ram.configure(text=f"{self._t('hw_ram')} {ram['used_gb']:.1f}/{ram['total_gb']:.0f}G ({rpct:.0f}%)")
            self.ram_bar.set_value(rpct, 100.0, rcol)
        else:
            self.lbl_ram.configure(text=f"{self._t('hw_ram')} —")
            self.ram_bar.set_value(0, 100, "info")

        self.lbl_gpu_name.configure(text=f"· {info['name']}")

        util = info.get("util")
        if util is not None:
            ucol = "err" if util >= 95 else ("warn" if util >= 80 else "accent")
            self.lbl_gpu_util.configure(text=f"{self._t('hw_util')} {util}%")
            self.gpu_util_bar.set_value(float(util), 100.0, ucol)
        else:
            self.lbl_gpu_util.configure(text=f"{self._t('hw_util')} —")
            self.gpu_util_bar.set_value(0, 100, "accent")

        total_mb = float(info.get("total_mb") or 0)
        if total_mb > 0:
            used_gb = info["used_mb"] / 1024.0
            total_gb = total_mb / 1024.0
            pct = float(info["pct"])
            vcol = "err" if pct >= 88 else ("warn" if pct >= 70 else "ok")
            self.lbl_vram_detail.configure(text=f"{self._t('hw_vram')} {used_gb:.1f}/{total_gb:.0f}G ({pct:.0f}%)")
            self.vram_bar.set_value(pct, 100.0, vcol)
        else:
            self.lbl_vram_detail.configure(text=f"{self._t('hw_vram')} —")
            self.vram_bar.set_value(0, 100, "ok")

        extras = []
        pw, pl = info.get("power_w"), info.get("power_limit_w")
        if pw is not None:
            extras.append(f"{self._t('hw_power')} {pw:.0f}/{pl:.0f}W" if pl else f"{self._t('hw_power')} {pw:.0f}W")
        if info.get("temp") is not None:
            extras.append(f"{info['temp']}°C")
        self.lbl_gpu_extra.configure(text=" · ".join(extras) if extras else f"{self._t('hw_power')} —")

    def on_free_vram(self) -> None:
        url = self.var_server.get().strip()
        self._log("正在向 ComfyUI 请求卸载模型并释放显存…", "muted")

        def work():
            try:
                ComfyClient(url, timeout=8).free_memory(unload_models=True, free_memory=True)
                self.events.put({"kind": "status", "text": "已发送显存清理指令（/free）"})
                time.sleep(0.5)
                comfy_stats = None
                try:
                    comfy_stats = ComfyClient(url, timeout=2).stats()
                except Exception:
                    pass
                self.events.put({"kind": "gpu_stats", "info": query_gpu_stats(comfy_stats)})
            except ComfyError as exc:
                self.events.put({"kind": "warn", "group": "显存清理", "message": f"失败：{exc}"})

        threading.Thread(target=work, daemon=True).start()

    # ================================================================ Mascot & Acrylic
    def _load_mascot(self) -> None:
        if not MASCOT_DIR.is_dir():
            return
        for fp in sorted(MASCOT_DIR.glob("frame_*.png")):
            try:
                img = tk.PhotoImage(file=str(fp))
                if img.height() > 64:
                    img = img.subsample(2, 2)
                self._mascot_frames.append(img)
            except Exception:
                pass
        if self._mascot_frames:
            self.lbl_mascot.configure(image=self._mascot_frames[0])

    def _on_toggle_mascot(self) -> None:
        enabled = bool(self.var_mascot.get())
        self.cfg["mascot_enabled"] = enabled
        try:
            save_config(self.cfg)
        except Exception:
            pass
        self._apply_mascot_visibility(initial=False)
        self._log(f"小肥鱼动画已{'开启' if enabled else '关闭'}", "muted")

    def _on_toggle_acrylic(self) -> None:
        enabled = bool(self.var_acrylic.get())
        self.cfg["acrylic_enabled"] = enabled
        try:
            save_config(self.cfg)
        except Exception:
            pass
        self.apply_theme(runtime=False)
        self._log(f"磨砂亚克力质感已{'开启' if enabled else '关闭'}", "muted")

    def _apply_window_acrylic(self) -> None:
        if self._closing:
            return
        acrylic_on = bool(self.var_acrylic.get())
        enable_smooth_resize(self.root)
        apply_window_material(
            self.root,
            self.theme_name == "dark",
            self.p,
            acrylic=acrylic_on,
        )
        self._sync_opaque_image_widgets()

    def _sync_opaque_image_widgets(self) -> None:
        use_opaque = bool(self.theme_name == "dark" and self.var_acrylic.get())
        if self.lbl_logo is not None:
            make_image_widget_opaque(
                self.lbl_logo,
                enable=use_opaque,
                colorkey=ACRYLIC_IMAGE_KEY if use_opaque else None,
                fallback_bg=self.p["glass"],
            )
        if self._mascot_frames:
            make_image_widget_opaque(
                self.lbl_mascot,
                enable=use_opaque,
                colorkey=ACRYLIC_IMAGE_KEY if use_opaque else None,
                fallback_bg=self.p["glass"],
            )
        else:
            self.lbl_mascot.configure(bg=self.p["glass"])

    # ================================================================ Mode Switch & Setup Wizard
    def _switch_app_mode(self, target: str) -> None:
        if target == APP_MODE:
            return
        if self.running:
            self.var_app_mode.set(APP_MODE)
            messagebox.showinfo("正在跑图", "请先停止或等待本批跑图完成后，再切换 ANIMA / SDXL 模式。")
            return
        folder = "ANIMA_自动跑图脚本" if target == "anima" else "SDXL_自动跑图脚本"
        target_script = APP_DIR.parent / folder / "tag_gui.py"
        if not target_script.is_file():
            self.var_app_mode.set(APP_MODE)
            messagebox.showerror("切换失败", f"找不到目标脚本：\n{target_script}")
            return
        try:
            state_path = APP_DIR.parent / "launcher_state.json"
            state_path.write_text(json.dumps({"mode": target}, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        geom = self.root.geometry()
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--mode", target, "--geometry", geom]
            cwd = str(APP_DIR.parent)
        else:
            pyw = Path(sys.executable).with_name("pythonw.exe")
            exe = str(pyw) if pyw.is_file() else sys.executable
            cmd = [exe, str(target_script), "--geometry", geom]
            cwd = str(target_script.parent)
        try:
            subprocess.Popen(
                cmd,
                cwd=cwd,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            self.var_app_mode.set(APP_MODE)
            messagebox.showerror("启动失败", str(exc))
            return
        self.on_close()

    def _active_node_overrides(self) -> dict[str, dict]:
        vkey = self._variant_key() if hasattr(self, "var_variant") else str(self.cfg.get("variant", "standard"))
        vo = self.cfg.get("variant_overrides")
        if isinstance(vo, dict) and isinstance(vo.get(vkey), dict):
            return {str(k): dict(v) for k, v in vo[vkey].items() if isinstance(v, dict) and v}
        no = self.cfg.get("node_overrides")
        if isinstance(no, dict):
            return {str(k): dict(v) for k, v in no.items() if isinstance(v, dict) and v}
        return {}

    def open_workflow_studio(self) -> None:
        if self._closing:
            return
        if self._studio_dlg is not None:
            try:
                if self._studio_dlg.dlg.winfo_exists():
                    self._studio_dlg.dlg.lift()
                    return
            except Exception:
                pass
        cur_texts = {k: self._text_get(k) for k in EDITABLE_TEXT if k in self.texts}
        try:
            lstr = float(self.var_lora_strength.get() or 1.0)
        except ValueError:
            lstr = 1.0
        self._studio_dlg = WorkflowStudioDialog(
            self.root,
            app_dir=APP_DIR,
            app_mode=APP_MODE,
            palette=self.p,
            dark=(self.theme_name == "dark"),
            server_url=self.var_server.get().strip(),
            template_path=self.var_api.get().strip(),
            node_overrides=self._active_node_overrides(),
            current_texts=cur_texts,
            current_lora=self.var_lora.get().strip(),
            current_lora_strength=lstr,
            last_sync_workflow=str(self.cfg.get("comfy_sync_workflow") or ""),
            lang=self.lang,
            on_apply=self._on_studio_apply,
        )

    def _on_studio_apply(self, overrides: dict, synced_texts: dict,
                         synced_lora: str | None, synced_lora_strength: float | None,
                         sync_wf_name: str) -> None:
        self._studio_dlg = None
        vkey = self._variant_key()
        vo = dict(self.cfg.get("variant_overrides") or {})
        vo[vkey] = {str(k): dict(v) for k, v in (overrides or {}).items() if isinstance(v, dict) and v}
        self.cfg["variant_overrides"] = vo
        self.cfg["node_overrides"] = dict(vo[vkey])
        if sync_wf_name:
            self.cfg["comfy_sync_workflow"] = sync_wf_name
        if synced_texts:
            self._fill_texts(synced_texts, f"ComfyUI（{sync_wf_name or '工作流'}）", log_it=True)
        if synced_lora:
            self.var_lora.set(synced_lora)
            self._lora_touched = True
            if synced_lora_strength is not None:
                self.var_lora_strength.set(f"{float(synced_lora_strength):g}")
        self._collect_config()
        try:
            save_config(self.cfg)
        except Exception:
            pass
        self._refresh_variant_label()
        self._refresh_slots_label()
        self._note_pending()
        n_ov = sum(len(v) for v in vo[vkey].values())
        self._log(
            f"工作流与模型参数已同步（当前覆盖 {n_ov} 项参数）"
            if n_ov else "工作流与模型参数已恢复为模板默认",
            "ok",
        )

    def open_setup_wizard(self, first_run: bool = False) -> None:
        if self._closing:
            return
        if self._wizard_dlg is not None:
            try:
                if self._wizard_dlg.dlg.winfo_exists():
                    self._wizard_dlg.dlg.lift()
                    return
            except Exception:
                pass
        self._wizard_dlg = SetupWizardDialog(
            self.root,
            app_dir=APP_DIR,
            palette=self.p,
            dark=(self.theme_name == "dark"),
            server_url=self.var_server.get().strip(),
            template_path=self.var_api.get().strip(),
            current_lora=self.var_lora.get().strip(),
            first_run=first_run,
            lang=self.lang,
            node_overrides=self._active_node_overrides(),
            on_open_studio=self.open_workflow_studio,
            on_apply=self._on_wizard_apply,
        )

    def _on_wizard_apply(self, server_url: str, lora_name: str) -> None:
        self._wizard_dlg = None
        if server_url:
            self.var_server.set(server_url)
        if lora_name:
            self.var_lora.set(lora_name)
            self._lora_touched = True
        self.cfg["setup_completed"] = True
        self._collect_config()
        try:
            save_config(self.cfg)
        except Exception:
            pass
        self._update_adv_subtitle()
        self._poll_gpu_async()
        self.on_refresh_loras()
        self._log(f"已完成环境配置：ComfyUI 地址 {server_url}", "ok")

    def _apply_mascot_visibility(self, initial: bool = False) -> None:
        enabled = bool(self.var_mascot.get())
        if self._mascot_timer is not None:
            try:
                self.root.after_cancel(self._mascot_timer)
            except Exception:
                pass
            self._mascot_timer = None
        if enabled and self._mascot_frames:
            self.mascot_slot.pack(side="left", padx=(0, 8), before=self.btn_gallery_toggle)
            self.lbl_mascot.configure(image=self._mascot_frames[self._mascot_idx])
            self._sync_opaque_image_widgets()
            self._mascot_timer = self.root.after(120, self._tick_mascot)
        else:
            self.mascot_slot.pack_forget()

    def _tick_mascot(self) -> None:
        self._mascot_timer = None
        if self._closing or not bool(self.var_mascot.get()) or not self._mascot_frames:
            return
        self._mascot_idx = (self._mascot_idx + 1) % len(self._mascot_frames)
        try:
            self.lbl_mascot.configure(image=self._mascot_frames[self._mascot_idx])
        except Exception:
            return
        self._mascot_timer = self.root.after(80 if self.running else 170, self._tick_mascot)

    def _on_toggle_preview(self) -> None:
        self.gallery.set_preview_enabled_ui(bool(self.var_preview.get()))

    def on_open_preview(self) -> None:
        self.gallery.open_current_image()

    # ================================================================ Wheel & Resize Debounce
    def _on_root_configure(self, event) -> None:
        if event.widget is not self.root or self._closing:
            return
        w, h = event.width, event.height
        if w < 100 or h < 100 or (w, h) == self._stage_size:
            return
        if self._stage_size == (0, 0):
            self._stage_size = (w, h)
            self._stage.place(x=0, y=0, width=w, height=h)
            return
        if self._stage_resize_job is not None:
            try:
                self.root.after_cancel(self._stage_resize_job)
            except Exception:
                pass
        self._stage_resize_job = self.root.after(95, lambda nw=w, nh=h: self._commit_stage_size(nw, nh))

    def _commit_stage_size(self, w: int, h: int) -> None:
        self._stage_resize_job = None
        if self._closing or (w, h) == self._stage_size:
            return
        self._stage_size = (w, h)
        try:
            self._stage.place(x=0, y=0, width=w, height=h)
        except Exception:
            pass

    def _on_left_canvas_cfg(self, event) -> None:
        if event.width == self._left_last_w or event.width < 10:
            return
        self._left_last_w = event.width
        if self._left_w_job is not None:
            try:
                self.root.after_cancel(self._left_w_job)
            except Exception:
                pass
        w = event.width
        self._left_w_job = self.root.after(18, lambda: self._apply_left_width(w))

    def _apply_left_width(self, width: int) -> None:
        self._left_w_job = None
        if not self._closing:
            try:
                self.left_canvas.itemconfigure(self._left_window, width=width)
                wrap = max(280, width - 42)
                if hasattr(self, "lbl_stats"):
                    self.lbl_stats.configure(wraplength=wrap)
                if hasattr(self, "lbl_seq_preview"):
                    self.lbl_seq_preview.configure(wraplength=wrap)
                if hasattr(self, "lbl_lora_slots"):
                    self.lbl_lora_slots.configure(wraplength=wrap)
            except Exception:
                pass

    def _on_left_inner_cfg(self, _event=None) -> None:
        if self._left_sr_job is not None:
            try:
                self.root.after_cancel(self._left_sr_job)
            except Exception:
                pass
        self._left_sr_job = self.root.after(32, self._apply_left_scrollregion)

    def _apply_left_scrollregion(self) -> None:
        self._left_sr_job = None
        if not self._closing:
            try:
                self.left_canvas.configure(scrollregion=self.left_canvas.bbox("all"))
            except Exception:
                pass

    def _on_left_wheel(self, event) -> None:
        try:
            widget = self.root.winfo_containing(event.x_root, event.y_root)
            if isinstance(widget, tk.Text):
                return
            rx = event.x_root - self.left_canvas.winfo_rootx()
            ry = event.y_root - self.left_canvas.winfo_rooty()
            if 0 <= rx <= self.left_canvas.winfo_width() and 0 <= ry <= self.left_canvas.winfo_height():
                self._left_scroller.on_wheel(event)
        except Exception:
            pass

    def _text_wheel(self, event, widget: tk.Text):
        widget.yview_scroll(int(-event.delta / 120), "units")
        return "break"

    # ================================================================ Theme
    def apply_theme(self, runtime: bool = False) -> None:
        acrylic_on = bool(self.var_acrylic.get()) if hasattr(self, "var_acrylic") else bool(self.cfg.get("acrylic_enabled", True))
        self.p = configure_ttk_styles(self.root, self.theme_name, acrylic=acrylic_on)
        p = self.p
        self.root.configure(bg=p["bg"])
        self._stage.configure(bg=p["bg"])
        self.gpu_sep.configure(bg=p["hairline"])
        self.left_canvas.configure(bg=p["bg"], highlightthickness=0)

        for w in self._themed_widgets:
            try:
                w.apply_palette(p)
            except Exception:
                pass

        self.gallery.apply_palette(p)

        self.log.configure(
            background=p["well"], foreground=p["fg"], insertbackground=p["fg"],
            selectbackground=p["sel_bg"], selectforeground=p["sel_fg"],
            highlightthickness=1, highlightbackground=p["border"], highlightcolor=p["accent"],
        )
        self.log.tag_configure("header", foreground=p["info"], font=(MONO_FONT, 9, "bold"))
        self.log.tag_configure("info", foreground=p["fg"])
        self.log.tag_configure("muted", foreground=p["muted"])
        self.log.tag_configure("ok", foreground=p["ok"])
        self.log.tag_configure("warn", foreground=p["warn"])
        self.log.tag_configure("err", foreground=p["err"])
        self.log.tag_configure("stage_line", foreground=p["ok"])
        self.log.tag_configure("stage_skip", foreground=p["muted"])

        for key, txt in self.texts.items():
            bg = p["entry"] if key in EDITABLE_TEXT else p["surface_alt"]
            fg = p["fg"] if key in EDITABLE_TEXT else p["muted"]
            txt.configure(
                background=bg, foreground=fg, insertbackground=p["fg"],
                selectbackground=p["sel_bg"], selectforeground=p["sel_fg"],
                highlightthickness=1, highlightbackground=p["border"], highlightcolor=p["accent"],
            )

        self.btn_theme.configure(text=self._t("btn_theme_light" if self.theme_name == "dark" else "btn_theme_dark"))
        self._apply_window_acrylic()
        self._apply_stage_fold()
        if runtime:
            self._log(
                f"脚本版本 {APP_VERSION}｜工作流 {self.var_variant.get()}｜"
                f"界面主题：{'暗色' if self.theme_name == 'dark' else '亮色'}",
                "header",
            )

    def toggle_theme(self) -> None:
        self.theme_name = "light" if self.theme_name == "dark" else "dark"
        self.cfg["theme"] = self.theme_name
        self._safe_save_config(self.cfg)
        self.apply_theme(runtime=True)

    # ================================================================ Bilingual i18n (ZH / EN)
    def _t(self, key: str, /, **kw) -> str:
        return tr(self.lang, key, **kw)

    def _il(self, widget: tk.Widget, key: str):
        self._i18n_lbls.append((widget, key))
        return widget

    def _ib(self, btn: GlassButton, key: str):
        self._i18n_btns.append((btn, key))
        return btn

    def _ic(self, chk, key: str):
        self._i18n_chks.append((chk, key))
        return chk

    def _icard(self, card: GlassCard, title_key: str, sub_key: str | None = None):
        self._i18n_cards.append((card, title_key, sub_key))
        return card

    def _iseg(self, seg: SegmentedControl, keys: list[str]):
        self._i18n_segs.append((seg, keys))
        return seg

    def toggle_language(self) -> None:
        self.lang = "en" if self.lang == "zh" else "zh"
        self.cfg["language"] = self.lang
        try:
            save_config(self.cfg)
            # Sync language preference to sibling SDXL config if it exists
            sib_cfg = APP_DIR.parent / "SDXL_自动跑图脚本" / "config.json"
            if sib_cfg.is_file():
                d = json.loads(sib_cfg.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    d["language"] = self.lang
                    sib_cfg.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        self.apply_language()

    def apply_language(self) -> None:
        L = self.lang
        self.root.title(self._t("win_title_anima"))
        self.lbl_app_title.configure(text=self._t("app_title_anima"))
        if not self.running:
            self.badge_status.set(self._t("status_ready"), "idle")
            self.lbl_status.configure(text=self._t("status_wait"))
        self.btn_gallery_toggle.configure(text=self._t("btn_hide_gallery" if self._gallery_open else "btn_show_gallery"))
        self.btn_studio.configure(text=self._t("btn_workflow_studio"))
        self.btn_wizard.configure(text=self._t("btn_wizard"))
        self.btn_theme.configure(text=self._t("btn_theme_light" if self.theme_name == "dark" else "btn_theme_dark"))
        self.btn_lang.configure(text=self._t("btn_lang_toggle"))
        self.btn_refresh_gpu.configure(text=self._t("btn_refresh"))
        self.btn_free_vram.configure(text=self._t("btn_free_vram"))

        # Action dock primary buttons
        if self.running:
            self.btn_start.configure(text=self._t("btn_running"))
            self.btn_pause.configure(text=self._t("btn_resume" if self.paused else "btn_pause"))
        else:
            self.btn_start.configure(text=self._t("btn_starting" if self._starting else "btn_start"))
            self.btn_pause.configure(text=self._t("btn_pause"))
        self.btn_skip.configure(text=self._t("btn_skip"))
        self.btn_stop.configure(text=self._t("btn_stop"))

        for w, k in self._i18n_lbls:
            try:
                w.configure(text=tr(L, k))
            except Exception:
                pass
        for b, k in self._i18n_btns:
            try:
                b.configure(text=tr(L, k))
            except Exception:
                pass
        for c, k in self._i18n_chks:
            try:
                c.set_text(tr(L, k))
            except Exception:
                pass
        for card, tk_k, sk_k in self._i18n_cards:
            try:
                card.set_header(tr(L, tk_k), tr(L, sk_k) if sk_k else None)
            except Exception:
                pass
        for seg, keys in self._i18n_segs:
            try:
                seg.set_labels([tr(L, k) for k in keys])
            except Exception:
                pass
        self._update_aspect_hint()
        self.sec_adv.set_title(self._t("sec_adv_title"))
        self.sec_batch.set_title(self._t("sec_batch_title"))
        self.sec_batch.set_subtitle(self._t("sec_batch_sub"))

        # Update workflow & dictionary variant dropdown labels in current language
        v_key = self._variant_key()
        self.cbo_variant.configure(values=[self._t(f"var_{k}") for k in VARIANTS])
        self.var_variant.set(self._t(f"var_{v_key}"))

        dv_key = self._dict_variant_key()
        self.cbo_dict_variant.configure(values=[self._t(f"dvar_{k}") for k in DICT_VARIANTS])
        self.var_dict_variant.set(self._t(f"dvar_{dv_key}"))

        self._refresh_variant_label()
        self._refresh_dict_variant_label()
        self._refresh_slots_label()
        self._update_module_label()
        self._refresh_stats_text()
        self._refresh_seq_ui()
        self._update_len_label()
        self._refresh_topbar_metrics()
        self._render_gpu_stats(self._last_gpu, keep_busy=self._gpu_busy)
        self.gallery.set_language(L)

    # ================================================================ Batched Log
    def _log(self, text: str, level: str = "info") -> None:
        self._log_pending.append((text, level))
        if self.running or self._batch_id:
            self._batch_log_lines.append(text)

    def _flush_logs(self) -> None:
        if not self._log_pending:
            return
        batch = self._log_pending[:]
        self._log_pending.clear()
        filt = self.var_log_filter.get()
        self.log.configure(state="normal")
        try:
            for line, tag in batch:
                self._log_all_records.append((line, tag))
                if len(self._log_all_records) > LOG_MAX_LINES:
                    del self._log_all_records[: len(self._log_all_records) - LOG_MAX_LINES]
                if self._matches_log_filter(tag, filt):
                    self.log.insert("end", line + "\n", (tag,))
            line_count = int(self.log.index("end-1c").split(".")[0])
            if line_count > LOG_MAX_LINES:
                self.log.delete("1.0", f"{line_count - LOG_MAX_LINES + 500}.0")
            self.log.see("end")
        finally:
            self.log.configure(state="disabled")

    @staticmethod
    def _matches_log_filter(tag: str, filt: str) -> bool:
        if filt == "all":
            return True
        if filt == "err":
            return tag in ("err", "warn", "header")
        if filt == "result":
            return tag in ("ok", "err", "warn", "header")
        return True

    def _apply_log_filter(self) -> None:
        self._flush_logs()
        filt = self.var_log_filter.get()
        self.log.configure(state="normal")
        try:
            self.log.delete("1.0", "end")
            for line, tag in self._log_all_records:
                if self._matches_log_filter(tag, filt):
                    self.log.insert("end", line + "\n", (tag,))
            self.log.see("end")
        finally:
            self.log.configure(state="disabled")

    def _apply_stage_fold(self) -> None:
        elide = bool(self.var_collapse_stages.get())
        self.log.tag_configure("stage_line", elide=elide)
        self.log.tag_configure("stage_skip", elide=elide)

    def on_copy_batch_log(self) -> None:
        self._flush_logs()
        content = "\n".join(self._batch_log_lines) if self._batch_log_lines else self.log.get("1.0", "end-1c")
        if not content.strip():
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self._log("已复制当前批次日志到剪贴板", "muted")

    def on_clear_log(self) -> None:
        self._log_pending.clear()
        self._log_all_records.clear()
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    # ================================================================ Variants & Modules (ANIMA)
    def _dict_variant_key(self) -> str:
        label = self.var_dict_variant.get()
        for key, (name, _) in DICT_VARIANTS.items():
            if label in (name, tr("zh", f"dvar_{key}"), tr("en", f"dvar_{key}")):
                return key
        return "standard"

    def _on_dict_variant_change(self) -> None:
        key = self._dict_variant_key()
        paths = self.cfg.get("dict_paths") or {}
        path = paths.get(key)
        if not path:
            self._log(f"　没找到 {DICT_VARIANTS[key][0]} 的文件", "warn")
            return
        self.var_dict.set(path)
        ok = self._load_dictionary()
        self._refresh_dict_variant_label()
        self._update_adv_subtitle()
        if self.running and ok:
            if not self.var_hot_append.get():
                self.var_hot_append.set(True)
            self._log(
                f"字典切换：{DICT_VARIANTS[key][0]} → {Path(path).name}（已自动勾选「用最新设置」，点「+ 追加」将从下一组改用新字典）",
                "ok",
            )
        else:
            self._log(f"字典切换：{DICT_VARIANTS[key][0]} → {Path(path).name}", "info")

    def _refresh_dict_variant_label(self) -> None:
        key = self._dict_variant_key()
        self.lbl_dict_variant.configure(text=self._t(f"dtip_{key}") if f"dtip_{key}" in ("dtip_anima_v3", "dtip_anima_v2", "dtip_anima", "dtip_standard") else "")

    def _variant_key(self) -> str:
        label = self.var_variant.get()
        for key, (name, _) in VARIANTS.items():
            if label in (name, tr("zh", f"var_{key}"), tr("en", f"var_{key}")):
                return key
        return "standard"

    def _on_variant_change(self) -> None:
        key = self._variant_key()
        paths = self.cfg.get("variant_paths") or {}
        path = paths.get(key)
        if not path:
            self._log(f"　没找到 {VARIANTS[key][0]} 的工作流路径", "warn")
            return
        self.var_api.set(path)
        self._refresh_variant_label()
        self._refresh_slots_label()
        self._sync_lora_field()
        self._update_adv_subtitle()
        self._log(f"工作流切换：{VARIANTS[key][0]} → {Path(path).name}", "info")

    def _refresh_variant_label(self) -> None:
        try:
            raw_tpl = load_api_template(self.var_api.get())
            ov = self._active_node_overrides()
            tpl = effective_template(raw_tpl, ov)
            info = template_summary(tpl)
            model = ""
            for node in tpl.values():
                if node.get("class_type") == "UNETLoader":
                    model = (node.get("inputs") or {}).get("unet_name") or ""
                    break
            short_model = Path(model).name if model else "—"
            mark = " ★" if ov else ""
            self.lbl_variant.configure(
                text=self._t("variant_info", model=short_model, steps=info.get("steps"), cfg=info.get("cfg")) + mark
            )
        except Exception as exc:
            self.lbl_variant.configure(text=self._t("variant_err", err=exc))

    def _set_modules(self, values: dict) -> None:
        for key, var in self.var_modules.items():
            if key in values:
                var.set(bool(values[key]))
        self._update_module_label()
        self._note_pending()

    def _update_module_label(self) -> None:
        on = [self._t(f"mod_{k}") for k, v in self.var_modules.items() if v.get()]
        sep = ", " if self.lang == "en" else "、"
        self.lbl_modules.configure(
            text=self._t("mods_enabled", names=sep.join(on)) if on else self._t("mods_none")
        )

    def _modules_state(self) -> dict:
        return {k: bool(v.get()) for k, v in self.var_modules.items()}

    # ================================================================ File Pick / Stats
    def _update_adv_subtitle(self) -> None:
        srv = self.var_server.get().strip().replace("http://", "").replace("https://", "")
        api = Path(self.var_api.get().strip()).name if self.var_api.get().strip() else "—"
        self.sec_adv.set_subtitle(f"{srv} · {api}")

    def _browse_dict(self):
        path = filedialog.askopenfilename(
            title="选择 TAG 字典（JSON 或 HTML）",
            filetypes=[("字典文件", "*.json;*.html"), ("JSON", "*.json"), ("HTML", "*.html"), ("所有文件", "*.*")],
        )
        if path:
            self.var_dict.set(path)
            ok = self._load_dictionary()
            if self.running and ok:
                if not self.var_hot_append.get():
                    self.var_hot_append.set(True)
                self._log(f"已载入新字典 {Path(path).name}（已自动勾选「用最新设置」，点「+ 追加」将从下一组生效）", "ok")

    def _browse_api(self):
        path = filedialog.askopenfilename(title="选择 API 格式工作流 json", filetypes=[("JSON", "*.json")])
        if path:
            self.var_api.set(path)
            self._refresh_variant_label()
            self._update_adv_subtitle()
            self.on_check_template()

    def _browse_ui(self):
        path = filedialog.askopenfilename(title="选择界面工作流 json（用于同步提示词）",
                                          filetypes=[("JSON", "*.json")])
        if path:
            self.var_ui.set(path)

    def _browse_output_dir(self):
        path = filedialog.askdirectory(title="选择 ComfyUI 的 output 目录（留空则自动侦测）")
        if path:
            self.var_output_dir.set(path)
            self.cfg["comfy_output_dir"] = path
            try:
                save_config(self.cfg)
            except Exception:
                pass
            if hasattr(self, "gallery"):
                self.gallery._cached_output_dir = Path(path)

    def _refresh_stats_text(self) -> None:
        s = self._last_dict_stats
        if not s:
            self.lbl_stats.configure(text=self._t("dict_unloaded"))
            return
        self.lbl_stats.configure(
            text=self._t(
                "dict_stats",
                total=s["total"], action=s["action"], clothing=s["clothing"],
                r18g=s["r18g"], sec=s["r18g_section"], kw=s["r18g_kw"],
            )
        )

    def _load_dictionary(self, silent: bool = False) -> bool:
        target_path = self.var_dict.get().strip()
        try:
            self.groups = load_dictionary(target_path)
            self._loaded_dict_path = target_path
        except Exception as exc:
            if not silent:
                messagebox.showerror("字典读取失败", str(exc))
            self._last_dict_stats = None
            self._refresh_stats_text()
            return False
        s = pool_stats(self.groups)
        self._last_dict_stats = s
        self._refresh_stats_text()
        self._refresh_seq_ui(clamp_end=True)
        if not silent:
            self._log(f"字典已载入：共 {s['total']} 组（动作 {s['action']} / 服装 {s['clothing']} / R18G {s['r18g']}）", "ok")
        return True

    # ================================================================ Sequential Tag Range & Run-All
    def _current_filtered_pool(self, mode_override: str | None = None) -> list:
        if not self.groups:
            return []
        mode = mode_override or self.var_mode.get() or "action"
        inc_r18g = bool(self.var_r18g.get())
        skip_expr = self.var_skip_groups.get().strip() if hasattr(self, "var_skip_groups") else ""
        try:
            return filter_pool(self.groups, mode, inc_r18g, skip_expr)
        except Exception:
            return []

    def _update_aspect_hint(self) -> None:
        if not hasattr(self, "lbl_aspect_hint"):
            return
        am = (self.var_aspect.get() or "portrait").strip().lower()
        if am == "random":
            txt = self._t("aspect_hint_rand")
        elif am == "landscape":
            txt = "1536×1024"
        else:
            txt = "1024×1536"
        self.lbl_aspect_hint.configure(text=txt)

    def _sync_share_quality_state(self) -> None:
        if not hasattr(self, "sp_share_qual"):
            return
        fmt = (self.var_share_format.get() or "png").strip().lower()
        self.sp_share_qual.configure(state="disabled" if fmt == "png" else "normal")

    def _on_share_format_change(self) -> None:
        self._sync_share_quality_state()
        self._note_pending()

    def _on_pool_filter_change(self) -> None:
        self._note_pending()
        self._refresh_seq_ui(clamp_end=True)

    def _on_order_mode_change(self) -> None:
        is_seq = (self.var_order.get() == "sequential")
        if is_seq:
            if not self.r_seq_box.winfo_manager():
                self.r_seq_box.pack(fill="x", pady=(0, 8), after=self._r_order)
            pool = self._current_filtered_pool()
            if pool and not self.var_seq_end.get().strip():
                self._syncing_seq = True
                try:
                    s1 = max(1, min(len(pool), int(self.var_seq_start.get() or 1)))
                except ValueError:
                    s1 = 1
                try:
                    cnt = max(1, int(self.var_count.get() or 10))
                except ValueError:
                    cnt = 10
                e1 = min(len(pool), s1 + cnt - 1)
                self.var_seq_start.set(str(s1))
                self.var_seq_end.set(str(e1))
                self.var_count.set(str(max(1, e1 - s1 + 1)))
                self._syncing_seq = False
        else:
            if self.r_seq_box.winfo_manager():
                self.r_seq_box.pack_forget()
        self._refresh_seq_ui()
        self._on_left_inner_cfg()
        self._note_pending()

    def _on_seq_bounds_change(self) -> None:
        if self._syncing_seq or self.var_order.get() != "sequential":
            return
        pool = self._current_filtered_pool()
        if not pool:
            self._refresh_seq_ui()
            return
        try:
            raw_s = int(self.var_seq_start.get().strip())
        except ValueError:
            self._refresh_seq_ui()
            return
        raw_e_str = self.var_seq_end.get().strip()
        try:
            raw_e = int(raw_e_str) if raw_e_str else len(pool)
        except ValueError:
            self._refresh_seq_ui()
            return
        s1, e1, n = resolve_sequential_range(len(pool), raw_s, raw_e)
        self._syncing_seq = True
        try:
            self.var_count.set(str(n))
        finally:
            self._syncing_seq = False
        self._refresh_seq_ui()
        self._note_pending()

    def _on_count_change(self) -> None:
        self._note_pending()
        if self._syncing_seq or self.var_order.get() != "sequential":
            return
        pool = self._current_filtered_pool()
        if not pool:
            return
        try:
            cnt = max(1, int(self.var_count.get().strip()))
        except ValueError:
            return
        try:
            s1 = max(1, min(len(pool), int(self.var_seq_start.get().strip() or 1)))
        except ValueError:
            s1 = 1
        e1 = min(len(pool), s1 + cnt - 1)
        self._syncing_seq = True
        try:
            self.var_seq_end.set(str(e1))
        finally:
            self._syncing_seq = False
        self._refresh_seq_ui()

    def _on_seq_to_end(self) -> None:
        pool = self._current_filtered_pool()
        if not pool:
            return
        try:
            s1 = max(1, min(len(pool), int(self.var_seq_start.get().strip() or 1)))
        except ValueError:
            s1 = 1
        e1 = len(pool)
        self._syncing_seq = True
        try:
            self.var_seq_start.set(str(s1))
            self.var_seq_end.set(str(e1))
            self.var_count.set(str(max(1, e1 - s1 + 1)))
        finally:
            self._syncing_seq = False
        self._refresh_seq_ui()
        self._note_pending()

    def _on_run_all_preset(self, mode_key: str) -> None:
        self._syncing_seq = True
        try:
            self.var_mode.set(mode_key)
            self.var_order.set("sequential")
            if not self.r_seq_box.winfo_manager():
                self.r_seq_box.pack(fill="x", pady=(0, 8), after=self._r_order)
            pool = self._current_filtered_pool(mode_override=mode_key)
            total = len(pool)
            if total > 0:
                self.var_seq_start.set("1")
                self.var_seq_end.set(str(total))
                self.var_count.set(str(total))
        finally:
            self._syncing_seq = False
        self._refresh_seq_ui()
        self._on_left_inner_cfg()
        self._note_pending()
        pool = self._current_filtered_pool(mode_override=mode_key)
        names = {"action": "动作", "clothing": "服饰", "mixed": "全部（混合）"}
        if pool:
            self._log(
                f"已设为一键跑满「{names.get(mode_key, mode_key)}」：顺序第 1 ~ {len(pool)} 组（共 {len(pool)} 组），"
                f"核对设置后点「开始跑图」即可执行",
                "info",
            )
        else:
            self._log(f"当前筛选条件下「{names.get(mode_key, mode_key)}」池子为空", "warn")

    def _refresh_seq_ui(self, clamp_end: bool = False) -> None:
        if not hasattr(self, "lbl_seq_count"):
            return
        pool = self._current_filtered_pool()
        total = len(pool)
        if total <= 0:
            self.lbl_seq_count.configure(text="")
            self.lbl_seq_preview.configure(text=self._t("seq_range_empty"))
            return
        try:
            raw_s = int(self.var_seq_start.get().strip() or 1)
        except ValueError:
            raw_s = 1
        raw_e_str = self.var_seq_end.get().strip()
        try:
            raw_e = int(raw_e_str) if raw_e_str else 0
        except ValueError:
            raw_e = 0
        s1, e1, n = resolve_sequential_range(total, raw_s, raw_e)
        if clamp_end and self.var_order.get() == "sequential":
            self._syncing_seq = True
            try:
                if raw_s > total:
                    self.var_seq_start.set(str(s1))
                if raw_e == 0 or raw_e > total or raw_e < s1:
                    self.var_seq_end.set(str(e1))
                self.var_count.set(str(n))
            finally:
                self._syncing_seq = False
        self.lbl_seq_count.configure(text=self._t("seq_range_count", n=n, total=total))
        first_t = pool[s1 - 1].title[:24]
        last_t = pool[e1 - 1].title[:24]
        self.lbl_seq_preview.configure(
            text=self._t("seq_range_preview", s=s1, e=e1, first=first_t, last=last_t)
        )

    # ================================================================ Prompts & Presets
    def _text_get(self, key: str) -> str:
        return self.texts[key].get("1.0", "end-1c").strip()

    def _text_set(self, key: str, value: str) -> None:
        widget = self.texts[key]
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value or "")
        widget.edit_modified(False)
        if key in EDITABLE_TEXT:
            widget.edit_reset()
        else:
            widget.configure(state="disabled")

    def _update_len_label(self) -> None:
        total = 0
        for key, _ in TEXT_SPECS:
            n = len(self._text_get(key))
            total += n
            lbl = self._text_len_labels.get(key)
            if lbl is not None:
                lbl.configure(text=self._t("prompt_chars", n=n))
        self.lbl_text_len.configure(text=self._t("prompt_total_chars", n=total))

    def _fill_texts(self, values: dict, source: str, log_it: bool = True) -> None:
        for key, _ in TEXT_SPECS:
            if key in values and values[key] is not None:
                self._text_set(key, values[key])
        self._update_len_label()
        if log_it:
            self._log(f"提示词已从{source}读取", "muted")

    def _load_initial_texts(self) -> None:
        if self._closing:
            return
        try:
            tpl = load_api_template(self.var_api.get())
            info = template_summary(tpl)
        except Exception:
            info = {}
        saved = self.cfg.get("texts") or {}
        merged = dict(info)
        for key in EDITABLE_TEXT:
            if key in saved and saved[key] is not None:
                merged[key] = saved[key]
        self._fill_texts(merged, "API 模板（保留已存微调）" if saved else "API 模板")
        self._refresh_slots_label()

    def on_load_texts_from_api(self):
        try:
            tpl = load_api_template(self.var_api.get())
            info = template_summary(tpl)
        except Exception as exc:
            messagebox.showerror("读取模板失败", str(exc))
            return
        self._fill_texts(info, "API 模板")
        self._refresh_slots_label()
        self._note_pending()

    def on_load_texts_from_ui(self):
        path = self.var_ui.get().strip()
        if not path:
            messagebox.showwarning("没有界面工作流", "请先在「高级 · 路径与服务地址」中选择界面工作流 json。")
            return
        try:
            values = ui_text_defaults(path)
        except Exception as exc:
            messagebox.showerror("读取界面工作流失败", str(exc))
            return
        if not values:
            messagebox.showwarning("读不到提示词", "这个 json 里没找到 ①②③⑤⑥ 节点（或它本身就是 API 格式）。")
            return
        self._fill_texts(values, "界面工作流")
        self._note_pending()

    def _clear_single_text(self, key: str) -> None:
        if key not in EDITABLE_TEXT:
            return
        self._text_set(key, "")
        self._update_len_label()
        self._note_pending()

    def _reload_single_text(self, key: str) -> None:
        if key not in EDITABLE_TEXT:
            return
        try:
            info = template_summary(load_api_template(self.var_api.get()))
        except Exception as exc:
            messagebox.showerror("读取模板失败", str(exc))
            return
        if key in info and info[key] is not None:
            self._text_set(key, info[key])
            self._update_len_label()
            self._note_pending()

    def on_save_texts_to_api(self):
        path = Path(self.var_api.get())
        if not path.is_file():
            messagebox.showerror("找不到模板", str(path))
            return
        if not messagebox.askyesno("写回模板",
                                   f"把当前 ①②③⑤⑥ 写进\n{path}\n（④ 不写入）\n继续？"):
            return
        try:
            tpl = load_api_template(path)
            texts = {key: self._text_get(key) for key in EDITABLE_TEXT}
            apply_texts(tpl, texts)
            path.write_text(json.dumps(tpl, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as exc:
            messagebox.showerror("写回失败", str(exc))
            return
        self._log(f"提示词已写回模板：{path}", "ok")
        self.on_load_texts_from_api()
        self.cfg["texts"] = {}
        self._safe_save_config(self.cfg)

    def _refresh_presets_combo(self) -> None:
        presets = self.cfg.get("prompt_presets") or {}
        names = sorted(presets.keys())
        self.cbo_preset.configure(values=names)
        if hasattr(self, "cbo_preset_quick"):
            self.cbo_preset_quick.configure(values=names)
        if names and self.var_preset.get() not in names:
            self.var_preset.set(names[0])
        elif not names:
            self.var_preset.set("")

    def on_save_preset(self) -> None:
        lora_name = self.var_lora.get().strip()
        try:
            lora_strength = float(self.var_lora_strength.get() or 1.0)
        except ValueError:
            lora_strength = 1.0
        lora_only = bool(self.var_lora_only.get())
        lora_disp = f"{Path(lora_name).name} @ {lora_strength:g}" if lora_name else "跟随模板默认"
        cur_name = self.var_preset.get().strip()
        name = simpledialog.askstring(
            "保存角色与提示词预设",
            f"请输入预设名称（同时保存 ①②③⑤⑥ 提示词 + LoRA）：\n当前 LoRA：{lora_disp}",
            initialvalue=cur_name,
            parent=self.root,
        )
        if not name or not name.strip():
            return
        name = name.strip()
        presets = dict(self.cfg.get("prompt_presets") or {})
        entry = {k: self._text_get(k) for k in EDITABLE_TEXT}
        entry["lora_name"] = lora_name
        entry["lora_strength"] = lora_strength
        entry["lora_only"] = lora_only
        presets[name] = entry
        self.cfg["prompt_presets"] = presets
        self._safe_save_config(self.cfg)
        self._refresh_presets_combo()
        self.var_preset.set(name)
        self._log(f"预设已保存：{name}（提示词 + LoRA：{lora_disp}）", "ok")

    def on_load_preset(self) -> None:
        name = self.var_preset.get().strip()
        presets = self.cfg.get("prompt_presets") or {}
        if not name or name not in presets:
            messagebox.showinfo("预设", "请先选择一个已保存的预设。")
            return
        entry = presets[name]
        if not isinstance(entry, dict):
            return
        self._fill_texts(entry, f"预设「{name}」", log_it=False)
        if "lora_name" in entry:
            lname = str(entry.get("lora_name") or "").strip()
            try:
                lstr = float(entry.get("lora_strength", 1.0))
            except (TypeError, ValueError):
                lstr = 1.0
            self.var_lora.set(lname)
            self.var_lora_strength.set(f"{lstr:g}")
            if "lora_only" in entry:
                self.var_lora_only.set(bool(entry["lora_only"]))
            self._mark_lora_touched()
            lora_disp = f"{Path(lname).name} @ {lstr:g}" if lname else "跟随模板默认"
            self._log(f"已载入预设「{name}」：提示词 + LoRA（{lora_disp}）", "ok")
        else:
            self._log(f"已载入预设「{name}」（旧版预设仅含提示词，保留当前 LoRA；重存一次即可绑定 LoRA）", "info")
        self._note_pending()

    def on_delete_preset(self) -> None:
        name = self.var_preset.get().strip()
        presets = dict(self.cfg.get("prompt_presets") or {})
        if not name or name not in presets:
            return
        if not messagebox.askyesno("删除预设", f"确定删除预设「{name}」？"):
            return
        presets.pop(name, None)
        self.cfg["prompt_presets"] = presets
        self._safe_save_config(self.cfg)
        self._refresh_presets_combo()
        self._log(f"已删除预设：{name}", "muted")

    # ================================================================ LoRA & Freeze Notice
    def on_refresh_loras(self):
        if self._closing:
            return
        url = self.var_server.get().strip()

        def work():
            try:
                names = ComfyClient(url, timeout=15).lora_list()
                self.events.put({"kind": "loras", "names": names})
            except ComfyError as exc:
                self.events.put({"kind": "status", "text": f"读取 LoRA 列表失败：{exc}"})

        threading.Thread(target=work, daemon=True).start()

    def _auto_fetch_loras(self):
        self.on_refresh_loras()

    def _note_pending(self) -> None:
        if not self.running or self._dirty_hint:
            return
        self._dirty_hint = True
        self._log("　提示：本批已经带着开跑时的设置，改动不会中途生效；下一批（或勾选「用最新设置」后追加）才用新设置。", "warn")

    def _on_text_modified(self, key: str) -> None:
        widget = self.texts.get(key)
        if widget is None or not widget.edit_modified():
            return
        widget.edit_modified(False)
        self._update_len_label()
        if (key == "clothing" and self.running and self.var_clear.get()
                and not self._clear_hint_shown):
            self._clear_hint_shown = True
            self._log("　提示：勾了「服装任务时清空③服饰」，抽到服装主题组时这行会被清空；"
                      "想让自己写的服饰生效就去掉那个勾。", "warn")
        self._note_pending()

    def _mark_lora_touched(self):
        self._lora_touched = True

    def _active_lora(self) -> tuple[str, float]:
        try:
            slots = lora_summary(load_api_template(self.var_api.get()))
        except Exception:
            return "", 1.0
        for _, name, on, strength in slots:
            if on and name:
                return name, float(strength or 1.0)
        return "", 1.0

    def _sync_lora_field(self):
        if self._lora_touched or self.var_lora.get().strip():
            return
        name, _ = self._active_lora()
        if name:
            self.var_lora.set(name)

    def _refresh_slots_label(self):
        try:
            tpl = load_api_template(self.var_api.get())
            slots = lora_summary(tpl)
        except Exception:
            self.lbl_lora_slots.configure(text=self._t("lora_read_err"))
            return
        if not slots:
            self.lbl_lora_slots.configure(text=self._t("lora_no_slots"))
            return
        parts = []
        active = ""
        for key, name, on, strength in slots:
            short = Path(name).name
            if len(short) > 20:
                short = short[:18] + "…"
            if on or len(slots) <= 4 or len(parts) < 3:
                parts.append(f"{key}={short}{'(on)' if on else ''}")
            if on and name and not active:
                active = self._t("lora_active", name=Path(name).name, slot=key, strength=f"{strength:g}")
        sep = "  " if self.lang == "en" else "　"
        slots_txt = sep.join(parts)
        if len(slots) > 4:
            slots_txt += sep + self._t("lora_slots_more", total=len(slots))
        self.lbl_lora_slots.configure(
            text=(active + sep if active else "") + self._t("lora_slots_prefix") + slots_txt
        )
        self._sync_lora_field()

    def on_open_template(self):
        path = Path(self.var_api.get())
        if path.is_file():
            os.startfile(str(path))  # noqa: S606
        else:
            messagebox.showerror("找不到模板", str(path))

    # ================================================================ Preflight
    def _preflight_check(self, cfg: dict) -> tuple[list[tuple[str, str]], list[str], list[str]]:
        checks: list[tuple[str, str]] = []
        errors: list[str] = []
        warnings: list[str] = []

        groups = self.groups
        if not groups:
            try:
                groups = load_dictionary(cfg["dictionary"])
                self.groups = groups
            except Exception as exc:
                errors.append(f"字典读取失败：{exc}")
                checks.append(("✗", f"字典：{exc}"))
                groups = []
        if groups:
            raw_pool = build_pool(groups, cfg["mode"], cfg["include_r18g"])
            pool = _filter_pool_skips(raw_pool, cfg.get("skip_groups", ""))
            if not pool:
                errors.append("当前筛选条件下抽样池为空，请切换来源 / 开启 R18G / 调整跳过关键词。")
                checks.append(("✗", "抽样池：空"))
            else:
                checks.append(("✓", f"抽样池：{len(pool)} 组可用（字典共 {len(groups)} 组）"))

        tpl = None
        try:
            tpl = load_api_template(cfg["api_template"])
            problems = validate_template(tpl)
            if problems:
                for prob in problems:
                    errors.append(f"模板节点缺失：{prob}")
                checks.append(("✗", f"模板节点：发现 {len(problems)} 项问题"))
            else:
                checks.append(("✓", f"模板节点：{Path(cfg['api_template']).name} 完整"))
        except Exception as exc:
            errors.append(f"模板读取失败：{exc}")
            checks.append(("✗", f"模板：{exc}"))

        client = ComfyClient(cfg["server_url"], timeout=6)
        srv_ok = False
        comfy_stats = None
        try:
            comfy_stats = client.stats()
            ver = comfy_stats.get("system", {}).get("comfyui_version", "?")
            checks.append(("✓", f"ComfyUI 服务：已连接（v{ver} @ {cfg['server_url']}）"))
            srv_ok = True
        except ComfyError as exc:
            errors.append(f"连不上 ComfyUI：{exc}")
            checks.append(("✗", f"ComfyUI 服务：无法连接（{cfg['server_url']}）"))

        gpu = query_gpu_stats(comfy_stats)
        if gpu:
            free_gb = gpu["free_mb"] / 1024.0
            total_gb = gpu["total_mb"] / 1024.0
            if free_gb < 1.5:
                warnings.append(f"剩余显存偏低（{free_gb:.1f}/{total_gb:.1f} GB），建议先点顶部「清理显存」")
                checks.append(("⚠", f"GPU 显存：{gpu['name']} 剩余 {free_gb:.1f}/{total_gb:.1f} GB（偏低）"))
            else:
                checks.append(("✓", f"GPU 显存：{gpu['name']} 剩余 {free_gb:.1f}/{total_gb:.1f} GB"))

        # 检查 ComfyUI 输出盘剩余磁盘空间，防止盘满后空耗 GPU 报错
        try:
            out_dir_raw = (cfg.get("comfy_output_dir") or "").strip()
            check_dir = Path(out_dir_raw) if (out_dir_raw and Path(out_dir_raw).exists()) else None
            if check_dir is None:
                check_dir = parse_comfy_output_dir(comfy_stats)
            if check_dir is None:
                check_dir = APP_DIR
            du = shutil.disk_usage(str(check_dir))
            drv = Path(check_dir).anchor or str(check_dir)
            free_disk_gb = du.free / (1024 ** 3)
            if free_disk_gb < 0.5:
                msg = f"磁盘空间不足（{drv} 仅剩 {free_disk_gb:.2f} GB），请先清理磁盘后再开始跑图！"
                errors.append(msg)
                checks.append(("✗", msg))
            elif free_disk_gb < 5.0:
                msg = f"磁盘空间偏低（{drv} 剩余 {free_disk_gb:.2f} GB），建议清理旧图或将 _Share_ 改为 JPG"
                warnings.append(msg)
                checks.append(("⚠", msg))
            else:
                checks.append(("✓", f"输出磁盘：{drv} 可用 {free_disk_gb:.1f} GB"))
        except Exception:
            pass

        if srv_ok and tpl:
            chosen = (cfg.get("lora_name") or "").strip()
            target_lora = chosen or self._active_lora()[0]
            rep = diagnose_environment(
                cfg["server_url"],
                cfg["api_template"],
                override_lora=target_lora,
                timeout=8.0,
                node_overrides=cfg.get("node_overrides"),
            )
            if rep.missing_nodes:
                miss_names = ", ".join(m["class_type"] for m in rep.missing_nodes[:4])
                msg = f"缺失自定义节点（{len(rep.missing_nodes)} 项）：{miss_names}"
                errors.append(msg)
                checks.append(("✗", msg))
            else:
                checks.append(("✓", f"工作流节点：所需 {rep.total_node_types} 类节点全部已安装"))

            if rep.missing_models:
                for mm in rep.missing_models:
                    sug = f"（本机检测到相近模型：{mm['suggestion']}）" if mm.get("suggestion") else ""
                    msg = f"[{mm['kind']}] 名称不匹配：{mm['name']}{sug}"
                    errors.append(msg)
                    checks.append(("✗", msg))
            else:
                checks.append(("✓", "底模 / CLIP / VAE / 超分 / 检测器：全部精确匹配"))

            if rep.invalid_params:
                for ip in rep.invalid_params[:4]:
                    msg = f"节点 #{ip['node_id']} {ip['field']}={ip['value']} 不在 ComfyUI 列表内"
                    errors.append(msg)
                    checks.append(("✗", msg))

            if rep.missing_loras:
                for lr in rep.missing_loras:
                    msg = f"LoRA 文件不存在：{lr}"
                    errors.append(msg)
                    checks.append(("✗", msg))
            elif target_lora:
                checks.append(("✓", f"角色 LoRA：{Path(target_lora).name} 存在"))
            else:
                checks.append(("✓", "角色 LoRA：未指定覆盖（跟随模板）"))

        return checks, errors, warnings

    def _show_preflight_dialog(self, checks: list[tuple[str, str]],
                               errors: list[str], warnings: list[str],
                               title: str = "开跑前预检") -> None:
        lines = [f"{icon}  {msg}" for icon, msg in checks]
        if warnings:
            lines.append("")
            lines.extend(f"⚠  {w}" for w in warnings)
        body = "\n".join(lines)
        if errors:
            has_model_err = any(("名称不匹配" in e or "不在 ComfyUI" in e or "模型" in e) for e in errors)
            if has_model_err:
                prompt = body + "\n\n是否立即打开「工作流与模型中心」手动改选本机已下载的模型（或从 ComfyUI 同步）？"
                if messagebox.askyesno(title, prompt):
                    self.open_workflow_studio()
            else:
                messagebox.showerror(title, body)
        elif warnings:
            messagebox.showwarning(title, body)
        else:
            messagebox.showinfo(title, body + "\n\n全部检查通过，可以开始跑图。")

    def on_preflight(self) -> None:
        cfg = self._collect_config()
        self._log("正在执行开跑预检…", "muted")

        def work():
            checks, errors, warnings = self._preflight_check(cfg)
            self.events.put({"kind": "preflight_done", "checks": checks,
                             "errors": errors, "warnings": warnings, "auto_start": False})

        threading.Thread(target=work, daemon=True).start()

    # ================================================================ Actions
    def on_check_server(self):
        url = self.var_server.get().strip()
        self._update_adv_subtitle()

        def work():
            try:
                stats = ComfyClient(url, timeout=8).stats()
                ver = stats.get("system", {}).get("comfyui_version", "?")
                self.events.put({"kind": "status", "text": f"ComfyUI 已连接：{ver}"})
                self.events.put({"kind": "gpu_stats", "info": query_gpu_stats(stats)})
                try:
                    names = ComfyClient(url, timeout=15).lora_list()
                    self.events.put({"kind": "loras", "names": names})
                except ComfyError:
                    pass
            except ComfyError as exc:
                self.events.put({"kind": "status", "text": f"连接失败：{exc}"})

        threading.Thread(target=work, daemon=True).start()

    def on_check_template(self):
        try:
            tpl = load_api_template(self.var_api.get())
        except Exception as exc:
            messagebox.showerror("模板读取失败", str(exc))
            return
        problems = validate_template(tpl)
        if problems:
            messagebox.showerror("模板不完整", "\n".join(problems))
            return
        info = template_summary(tpl)
        mods = module_states(tpl)
        self._log("模板 OK：" + "，".join(f"{k}={str(v)[:24]}" for k, v in info.items() if v is not None), "ok")
        messagebox.showinfo(
            "模板 OK",
            f"采样步数 {info.get('steps')}｜CFG {info.get('cfg')}｜采样器 {info.get('sampler')}\n"
            "模板开关：" + "、".join(f"{MODULE_NAMES[k]}{'开' if v else '关'}" for k, v in mods.items()),
        )

    def _safe_save_config(self, cfg: dict | None = None) -> bool:
        try:
            save_config(cfg if cfg is not None else self.cfg)
            return True
        except OSError as exc:
            self._log(f"保存 config.json 失败（磁盘可能已满）：{exc}", "warn")
            return False

    def on_save(self):
        self._collect_config()
        if self._safe_save_config(self.cfg):
            self._update_adv_subtitle()
            self._log("设置已原子保存到 config.json", "ok")
        else:
            messagebox.showwarning("保存失败", "无法写入 config.json，请检查脚本所在磁盘是否空间不足。")

    def on_open_dir(self):
        os.startfile(str(APP_DIR))  # noqa: S606

    def _collect_config(self) -> dict:
        cfg = self.cfg
        cfg["server_url"] = self.var_server.get().strip()
        cfg["dictionary"] = self.var_dict.get().strip()
        cfg["dict_variant"] = self._dict_variant_key()
        dpaths = dict(cfg.get("dict_paths") or {})
        dpaths[cfg["dict_variant"]] = cfg["dictionary"]
        cfg["dict_paths"] = dpaths
        cfg["api_template"] = self.var_api.get().strip()
        cfg["variant"] = self._variant_key()
        paths = dict(cfg.get("variant_paths") or {})
        paths[cfg["variant"]] = cfg["api_template"]
        cfg["variant_paths"] = paths
        cfg["ui_workflow"] = self.var_ui.get().strip()
        cfg["comfy_output_dir"] = self.var_output_dir.get().strip()
        cfg["gallery_limit"] = self._get_gallery_limit()
        cfg["gallery_panel_open"] = bool(self._gallery_open)
        cfg["delete_shared"] = bool(self.var_del_shared.get())
        cfg["delete_output"] = bool(self.var_del_output.get())
        sf = (self.var_share_format.get() or "png").strip().lower()
        cfg["share_format"] = sf if sf in ("png", "jpg", "webp") else "png"
        try:
            cfg["share_quality"] = max(50, min(100, int(self.var_share_quality.get() or 95)))
        except ValueError:
            cfg["share_quality"] = 95
        try:
            cfg["count"] = max(1, int(self.var_count.get() or 1))
        except ValueError:
            cfg["count"] = 1
        cfg["mode"] = self.var_mode.get()
        cfg["order_mode"] = "sequential" if self.var_order.get() == "sequential" else "random"
        try:
            cfg["seq_start"] = max(1, int(self.var_seq_start.get().strip() or 1))
        except ValueError:
            cfg["seq_start"] = 1
        raw_se = self.var_seq_end.get().strip()
        try:
            cfg["seq_end"] = max(0, int(raw_se)) if raw_se else 0
        except ValueError:
            cfg["seq_end"] = 0
        cfg["include_r18g"] = bool(self.var_r18g.get())
        try:
            cfg["min_images"] = max(1, int(self.var_min.get() or 1))
        except ValueError:
            cfg["min_images"] = 1
        try:
            cfg["max_images"] = max(cfg["min_images"], int(self.var_max.get() or 1))
        except ValueError:
            cfg["max_images"] = cfg["min_images"]
        cfg["clear_clothing_node"] = bool(self.var_clear.get())
        cfg["seed_mode"] = self.var_seed_mode.get() if self.var_seed_mode.get() in ("random", "fixed") else "random"
        try:
            cfg["fixed_seed"] = max(0, int(self.var_fixed_seed.get() or 0))
        except ValueError:
            cfg["fixed_seed"] = 0
        cfg["prefix"] = self.var_prefix.get().strip() or "auto"
        cfg["preview"] = bool(self.var_preview.get())
        cfg["mascot_enabled"] = bool(self.var_mascot.get())
        cfg["acrylic_enabled"] = bool(self.var_acrylic.get())
        cfg["modules"] = self._modules_state()
        am = (self.var_aspect.get() or "portrait").strip().lower()
        cfg["aspect_mode"] = am if am in ("portrait", "landscape", "random") else "portrait"
        cfg["portrait"] = (cfg["aspect_mode"] != "landscape")
        cfg["theme"] = self.theme_name
        cfg["language"] = self.lang
        try:
            cfg["extend_count"] = max(1, int(self.var_extend.get() or 10))
        except ValueError:
            cfg["extend_count"] = 10
        cfg["extend_apply"] = bool(self.var_hot_append.get())
        try:
            cfg["retry_count"] = max(0, min(5, int(self.var_retry.get() or 0)))
        except ValueError:
            cfg["retry_count"] = 1
        try:
            cfg["job_timeout"] = max(60, int(self.var_timeout.get() or 900))
        except ValueError:
            cfg["job_timeout"] = 900
        cfg["start_group"] = self.var_start_group.get().strip()
        cfg["skip_groups"] = self.var_skip_groups.get().strip()
        cfg["log_collapse_stages"] = bool(self.var_collapse_stages.get())
        try:
            strength = float(self.var_lora_strength.get() or 1.0)
        except ValueError:
            strength = 1.0
        chosen = self.var_lora.get().strip()
        active_name, active_strength = self._active_lora()
        if chosen and (chosen != active_name or abs(strength - active_strength) > 1e-6):
            cfg["lora_name"] = chosen
            cfg["lora_strength"] = strength
        else:
            cfg["lora_name"] = ""
            cfg["lora_strength"] = strength
        cfg["lora_only"] = bool(self.var_lora_only.get())
        base = {}
        try:
            base = template_summary(load_api_template(self.var_api.get()))
        except Exception:
            base = {}
        texts = {}
        for key in EDITABLE_TEXT:
            value = self._text_get(key)
            if value != (base.get(key) or "").strip():
                texts[key] = value
        cfg["texts"] = texts
        cfg["node_overrides"] = self._active_node_overrides()
        return cfg

    def _build_settings(self, count: int) -> RunSettings:
        cfg = self.cfg
        return RunSettings(
            server_url=cfg["server_url"],
            api_template=cfg["api_template"],
            ui_workflow=cfg.get("ui_workflow", ""),
            dictionary=cfg["dictionary"],
            count=count,
            mode=cfg["mode"],
            order_mode=cfg.get("order_mode", "random"),
            seq_start=int(cfg.get("seq_start", 1) or 1),
            seq_end=int(cfg.get("seq_end", 0) or 0),
            include_r18g=bool(cfg["include_r18g"]),
            min_images=int(cfg["min_images"]),
            max_images=int(cfg["max_images"]),
            clear_clothing_node=bool(cfg["clear_clothing_node"]),
            seed_mode=cfg["seed_mode"],
            fixed_seed=int(cfg.get("fixed_seed") or 0),
            prefix=cfg["prefix"],
            texts=dict(cfg.get("texts") or {}),
            preview=bool(cfg["preview"]),
            modules=dict(cfg.get("modules") or {}),
            portrait=bool(cfg.get("portrait", True)),
            aspect_mode=str(cfg.get("aspect_mode", "") or ""),
            lora_name=cfg.get("lora_name", ""),
            lora_strength=float(cfg.get("lora_strength") or 1.0),
            lora_only=bool(cfg.get("lora_only", True)),
            share_format=str(cfg.get("share_format", "png") or "png"),
            share_quality=int(cfg.get("share_quality", 95) or 95),
            node_overrides=self._active_node_overrides(),
            job_timeout=int(cfg.get("job_timeout") or 900),
            retry_count=int(cfg.get("retry_count", 1)),
            start_group=cfg.get("start_group", ""),
            skip_groups=cfg.get("skip_groups", ""),
        )

    def on_start(self, count_override: int | None = None):
        if self.running or self._starting:
            return
        cfg = self._collect_config()
        if count_override is None and cfg.get("order_mode") == "sequential":
            pool = self._current_filtered_pool()
            if pool:
                s1, e1, n_seq = resolve_sequential_range(len(pool), cfg.get("seq_start", 1), cfg.get("seq_end", 0))
                cfg["seq_start"] = s1
                cfg["seq_end"] = e1
                cfg["count"] = n_seq
                self._syncing_seq = True
                try:
                    self.var_seq_start.set(str(s1))
                    self.var_seq_end.set(str(e1))
                    self.var_count.set(str(n_seq))
                finally:
                    self._syncing_seq = False
                self._refresh_seq_ui()
        self._safe_save_config(cfg)
        count = max(1, int(count_override or cfg["count"]))
        self._starting = True
        self.btn_start.configure(state="disabled", text=self._t("btn_starting"))

        def preflight_then_start():
            checks, errors, warnings = self._preflight_check(cfg)
            self.events.put({
                "kind": "preflight_done", "checks": checks, "errors": errors,
                "warnings": warnings, "auto_start": True,
                "count": count, "count_override": count_override,
            })

        threading.Thread(target=preflight_then_start, daemon=True).start()

    def _launch_runner(self, count: int, count_override: int | None) -> None:
        cfg = self.cfg
        settings = self._build_settings(count)
        self.runner = BatchRunner(settings, list(self.groups), self.events.put, log_path=LOG_FILE)
        self.running = True
        self.paused = False
        self._dirty_hint = False
        self._clear_hint_shown = False
        self._ws_disconnected = False
        self._started_at = time.time()
        self._shot_started_at = self._started_at
        self._batch_id = self.runner.batch_id
        self._done_groups = 0
        self._done_imgs = 0
        self._target_groups = count
        self._current_group = ""
        self._batch_log_lines = []

        self.progress.configure(value=0, maximum=max(1, count))
        self.btn_start.configure(state="disabled", text=self._t("btn_running"))
        self.cbo_variant.configure(state="disabled")
        # 保留字典下拉框可用：支持跑图途中随时切换字典，并通过「+ 追加（用最新设置）」热切换！
        self.btn_pause.configure(state="normal", text=self._t("btn_pause"))
        self.btn_skip.configure(state="normal")
        self.btn_stop.configure(state="normal")
        self.badge_status.set(self._t("status_running"), "running")
        self._refresh_topbar_metrics()

        self._log("=" * 64, "header")
        mods_on = "、".join(MODULE_NAMES[k] for k, v in (cfg.get("modules") or {}).items() if v) or "全关"
        order_info = (
            f"顺序 #{cfg.get('seq_start', 1)}~{cfg.get('seq_end') or '末'}"
            if cfg.get("order_mode") == "sequential" else "随机"
        )
        aspect_info = {"portrait": "竖图", "landscape": "横图", "random": "画幅随机"}.get(
            cfg.get("aspect_mode", "portrait"), "竖图" if cfg.get("portrait", True) else "横图"
        )
        self._log(
            f"{'追加批次' if count_override else '开始'}：{count} 组 · {order_info} · 来源 {cfg['mode']} · "
            f"{'含' if cfg['include_r18g'] else '不含'} R18G · 每组 {cfg['min_images']}~{cfg['max_images']} 张"
            f" · {aspect_info}"
            f" · 模块 {mods_on}"
            f"{' · LoRA ' + cfg['lora_name'] if cfg.get('lora_name') else ''}",
            "header",
        )

        def work():
            try:
                self.runner.run()
            except ComfyError as exc:
                self.events.put({"kind": "error", "group": "", "message": str(exc)})
                self.events.put({"kind": "done", "summary": {
                    "groups": self._done_groups, "images": self._done_imgs,
                    "errors": 1, "stopped": True, "batch": self._batch_id,
                }})
            except Exception as exc:  # noqa: BLE001
                tb = traceback.format_exc()
                append_jsonl(LOG_FILE, {"batch": self._batch_id, "status": "crash",
                                        "source": "worker", "error": str(exc), "traceback": tb[-2000:]})
                self.events.put({"kind": "error", "group": "", "message": f"意外错误（已落盘）：{exc}"})
                self.events.put({"kind": "done", "summary": {
                    "groups": self._done_groups, "images": self._done_imgs,
                    "errors": 1, "stopped": True, "batch": self._batch_id,
                }})

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def on_extend(self):
        try:
            n = max(1, int(self.var_extend.get() or 1))
        except ValueError:
            n = 1
        self.cfg["extend_count"] = n
        self.cfg["extend_apply"] = bool(self.var_hot_append.get())
        self._safe_save_config(self.cfg)
        if self.runner is not None and self.running:
            self.cfg = self._collect_config()
            self._safe_save_config(self.cfg)
            if self.var_hot_append.get():
                try:
                    cur_dict = self.var_dict.get().strip()
                    if cur_dict and cur_dict != self._loaded_dict_path:
                        if not self._load_dictionary(silent=True):
                            raise ValueError(f"无法载入字典：{cur_dict}")
                    detail = self.runner.apply_settings(
                        self._build_settings(self.runner.target_groups),
                        groups=list(self.groups),
                    )
                    if detail:
                        self._log(f"　追加：已按当前界面设置热套用（{'、'.join(detail)}）", "ok")
                    else:
                        self._log("　追加：当前界面设置未变动，沿用当前设置继续", "muted")
                except Exception as exc:  # noqa: BLE001
                    self._log(f"　热套用失败（继续用本批设置）：{exc}", "warn")
            else:
                self._log("　追加：沿用本批开跑时的设置（勾「用最新设置」可热套用新字典/参数）", "muted")
            total = self.runner.add_jobs(n)
            self._target_groups = total
            self.progress.configure(maximum=max(1, total))
            self.lbl_extend.configure(text=self._t("lbl_extend_target", total=total))
            self._refresh_topbar_metrics()
            self._log(f"追加 {n} 组 → 本批目标 {total} 组", "info")
        else:
            self._log(f"当前没有在跑，直接开始新的一批 {n} 组", "info")
            self.on_start(count_override=n)

    def on_pause(self):
        if not self.runner or not self.running:
            return
        if self.paused:
            self.runner.resume()
            self.paused = False
            self.btn_pause.configure(text=self._t("btn_pause"))
            self.badge_status.set(self._t("status_running") if not self._ws_disconnected else self._t("status_ws_disc"),
                                  "running" if not self._ws_disconnected else "warn")
            self._log("继续跑图", "ok")
        else:
            self.runner.pause()
            self.paused = True
            self.btn_pause.configure(text=self._t("btn_resume"))
            self.badge_status.set(self._t("status_paused"), "paused")
            self._log("暂停（当前这张画完就停）", "warn")

    def on_skip_group(self):
        if not self.runner or not self.running:
            return
        self.runner.skip_current_group()
        self._log("已请求跳过当前组…", "warn")

    def on_stop(self):
        if not self.runner or not self.running:
            return
        self.runner.stop()
        try:
            self.runner.client.interrupt()
            self.runner.client.clear_queue()
        except Exception:
            pass
        self._log("已请求停止…", "warn")

    def on_export_csv(self) -> None:
        records = self.runner.snapshot_records() if self.runner else list(self._last_records)
        if not records and LOG_FILE.is_file():
            by_batch: dict[str, list[dict]] = {}
            last_bid = ""
            try:
                for line in LOG_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if "seed" in row and row.get("batch"):
                        bid = str(row["batch"])
                        by_batch.setdefault(bid, []).append(row)
                        last_bid = bid
            except Exception:
                pass
            if last_bid:
                records = by_batch.get(last_bid, [])
        if not records:
            messagebox.showinfo("导出 Seed CSV", "当前没有可导出的批次记录。")
            return
        bid = records[0].get("batch") or self._batch_id or "batch"
        path = filedialog.asksaveasfilename(
            title="导出本批 Seed 清单 CSV", initialdir=str(APP_DIR),
            initialfile=f"seeds_{bid}.csv", defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            n = export_records_csv(records, path)
            self._log(f"已导出 {n} 条 Seed 记录到：{path}", "ok")
        except Exception as exc:
            messagebox.showerror("导出失败", str(exc))

    # ================================================================ Topbar & Clock
    def _format_duration(self, seconds: float) -> str:
        s = max(0, int(seconds))
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        if h > 0:
            return f"{h}h{m:02d}m"
        if m > 0:
            return f"{m}m{sec:02d}s"
        return f"{sec}s"

    def _refresh_topbar_metrics(self) -> None:
        bid = self._batch_id or "—"
        self.lbl_meta_batch.configure(text=self._t("meta_batch", bid=bid))
        self.lbl_meta_prog.configure(text=self._t("meta_prog", done=self._done_groups, total=self._target_groups, imgs=self._done_imgs))
        cur = (self._current_group[:18] + "…") if len(self._current_group) > 18 else (self._current_group or "—")
        self.lbl_meta_cur.configure(text=self._t("meta_cur", cur=cur))

        if self.running and self._target_groups > 0:
            pct = int(round(100 * self._done_groups / max(1, self._target_groups)))
            self.lbl_prog_pct.configure(text=f"{pct}% ({self._done_groups}/{self._target_groups})")
            if self._done_groups > 0 and self._started_at > 0:
                avg = (time.time() - self._started_at) / self._done_groups
                rem = max(0, self._target_groups - self._done_groups) * avg
                self.lbl_meta_eta.configure(text=self._t("meta_eta", eta=self._format_duration(rem)))
            else:
                self.lbl_meta_eta.configure(text=self._t("meta_eta_calc"))
            elapsed = int(max(0, time.time() - self._shot_started_at)) if self._shot_started_at else 0
            self.lbl_meta_queue.configure(text=self._t("meta_queue_busy", run=self._queue_running, pend=self._queue_pending, sec=elapsed))
        else:
            self.lbl_prog_pct.configure(text="100%" if self._done_groups and self._done_groups == self._target_groups else "0%")
            self.lbl_meta_eta.configure(text=self._t("meta_eta", eta="—"))
            self.lbl_meta_queue.configure(text=self._t("meta_queue_idle"))

    def _tick_clock(self) -> None:
        if self._closing:
            return
        if self.running:
            self._refresh_topbar_metrics()
        self._clock_timer = self.root.after(1000, self._tick_clock)

    # ================================================================ Events
    def _poll(self):
        if self._closing:
            return
        try:
            while True:
                ev = self.events.get_nowait()
                self._handle(ev)
        except queue.Empty:
            pass
        self.gallery.drain_history_queue()
        self._flush_logs()
        self._poll_timer = self.root.after(100, self._poll)

    def _handle(self, ev: dict):
        kind = ev.get("kind")
        if kind == "gpu_stats":
            self._render_gpu_stats(ev.get("info"), keep_busy=bool(ev.get("keep_busy", False)))
        elif kind == "preflight_done":
            checks = ev.get("checks") or []
            errors = ev.get("errors") or []
            warnings = ev.get("warnings") or []
            if ev.get("auto_start"):
                self._starting = False
                if errors:
                    self.btn_start.configure(state="normal", text="▶ 开始跑图")
                    self._show_preflight_dialog(checks, errors, warnings, title="预检未通过（已阻止开跑）")
                    return
                if warnings:
                    for w in warnings:
                        self._log(f"　预检提示：{w}", "warn")
                self._launch_runner(ev["count"], ev.get("count_override"))
            else:
                self._show_preflight_dialog(checks, errors, warnings, title="预检报告")
        elif kind == "ws_state":
            st = ev.get("state")
            if not self.running:
                return
            if st == "error":
                if not self._ws_disconnected:
                    self._ws_disconnected = True
                    self.badge_status.set("WS 断开 · 进度条暂停，跑图不受影响", "warn")
                    self._log("　WebSocket 已断开：进度条暂时停止刷新，跑图任务不受影响，后台自动重连中…", "warn")
            elif st == "open":
                if self._ws_disconnected:
                    self._ws_disconnected = False
                    self.badge_status.set("已暂停" if self.paused else "跑图中",
                                          "paused" if self.paused else "running")
                    self._log("　WebSocket 已恢复连接，进度条继续刷新", "ok")
        elif kind == "queue":
            self._queue_running = int(ev.get("running") or 0)
            self._queue_pending = int(ev.get("pending") or 0)
            self._refresh_topbar_metrics()
        elif kind == "status":
            txt = ev["text"].strip()
            self.lbl_status.configure(text=txt)
            if not (ev.get("heartbeat") and self.running):
                self._log("　" + txt, "muted")
        elif kind == "start":
            self._batch_id = ev.get("batch") or self._batch_id
            self._target_groups = ev.get("target") or ev["groups"]
            self.progress.configure(maximum=max(1, self._target_groups), value=0)
            self.lbl_extend.configure(text=self._t("lbl_extend_target", total=self._target_groups))
            self._refresh_topbar_metrics()
            self._log(f"池子 {ev['pool']} 组，本批 {ev['groups']} 组，预计 {ev['images']} 张（批次 {ev['batch']}）", "info")
        elif kind == "extend":
            total = ev.get("target") or 0
            self._target_groups = total
            self.progress.configure(maximum=max(1, total))
            self.lbl_extend.configure(text=self._t("lbl_extend_target", total=total))
            self._refresh_topbar_metrics()
            self._log(f"（引擎确认追加 {ev.get('added')} 组，目标 {total} 组）", "ok")
        elif kind == "progress":
            self._flush_logs()
            self._job_seq += 1
            self._stage_last = None
            self._shot_started_at = time.time()
            self._current_group = ev.get("group") or ""
            self._target_groups = ev.get("total") or self._target_groups
            self.progress.configure(value=ev["index"] - 1)
            pos_tag = (
                f" · #{ev['pool_pos']}/{ev['pool_total']}"
                if (ev.get("order_mode") == "sequential" and ev.get("pool_pos"))
                else ""
            )
            self.lbl_status.configure(text=f"[{ev['index']}/{ev['total']}{pos_tag}] {ev['group']}")
            self._refresh_topbar_metrics()
            chain = ev.get("chain") or ""
            note = "　（服装主题组：③ 服饰已按设置清空）" if ev.get("clear_clothing") else ""
            self._log(
                f"[{ev['index']}/{ev['total']}{pos_tag}] {ev['section']} › {ev['group']}"
                f"（{ev['repeat']} 张）{('　' + chain[:140]) if chain else ''}{note}",
                "header",
            )
            self._flush_logs()
        elif kind == "stage_start":
            self._flush_logs()
            if self._stage_last:
                node, label, maxv, ntype = self._stage_last
                if maxv:
                    self._stage_row(node, label, value=maxv, maxv=maxv)
                else:
                    self._stage_row(node, label, skipped=True)
            node = ev.get("node", "")
            label = ev.get("label", "")
            ntype = ev.get("node_type", "")
            self._stage_last = (node, label, 0, ntype)
            self._stage_row(node, label, running=True)
        elif kind == "stage":
            self._flush_logs()
            node = ev.get("node", "")
            label = ev.get("label", "")
            ntype = ev.get("node_type", "")
            maxv = int(ev.get("max") or 0)
            self._stage_last = (node, label, maxv, ntype)
            self._stage_row(node, label, value=ev.get("value"), maxv=maxv)
        elif kind == "stage_done":
            self._flush_logs()
            if self._stage_last:
                node, label, maxv, ntype = self._stage_last
                if maxv:
                    self._stage_row(node, label, value=maxv, maxv=maxv)
                elif ntype == "FaceDetailer":
                    self._stage_row(node, label, skipped=True)
                else:
                    self._stage_row(node, label, value=1, maxv=1)
                self._stage_last = None
        elif kind == "job":
            self._done_groups = max(self._done_groups, int(ev["index"]))
            self._done_imgs += 1
            self._shot_started_at = time.time()
            self.progress.configure(value=ev["index"])
            self._refresh_topbar_metrics()
            ori_tag = (
                f" [{'竖' if ev.get('portrait', True) else '横'}]"
                if ev.get("aspect_mode") == "random" else ""
            )
            self._log(
                f"　✓ 第 {ev['shot']}/{ev['repeat']} 张{ori_tag} seed={ev['seed']} → {', '.join(ev['images'][:2])}",
                "ok",
            )
        elif kind == "loras":
            names = ev.get("names") or []
            self.cbo_lora.configure(values=names)
            if names:
                self._log(f"LoRA 列表已刷新：{len(names)} 个", "muted")
            else:
                self._log("LoRA 列表为空：确认 ComfyUI 的 models/loras 里有文件，或点「刷新」重试", "warn")
        elif kind == "image":
            self._last_preview_bytes = ev["data"]
            self.gallery.add_image(
                ev["data"],
                group=str(ev.get("group") or ""),
                seed=ev.get("seed", ""),
                filename=str(ev.get("filename") or ""),
                outputs=ev.get("outputs"),
                prepend=True,
            )
        elif kind == "warn":
            self._log(f"　⚠ {ev.get('group') or ''} {ev['message']}", "warn")
        elif kind == "error":
            self._log(f"　✗ {ev.get('group') or ''} {ev['message']}", "err")
        elif kind == "done":
            s = ev["summary"]
            if self.runner:
                self._last_records = self.runner.snapshot_records()
            mins = (time.time() - self._started_at) / 60 if self._started_at else 0
            self._log("=" * 64, "header")
            self._log(
                f"结束：{s['groups']} 组 / {s['images']} 张 / 出错 {s['errors']} 次 / 用时 {mins:.1f} 分钟",
                "ok" if not s.get("errors") else "warn",
            )
            self.running = False
            self.paused = False
            self._ws_disconnected = False
            self.runner = None
            self.btn_start.configure(state="normal", text="▶ 开始跑图")
            self.btn_pause.configure(state="disabled", text="暂停")
            self.btn_skip.configure(state="disabled")
            self.btn_stop.configure(state="disabled")
            self.cbo_variant.configure(state="readonly")
            self.cbo_dict_variant.configure(state="readonly")
            self.lbl_status.configure(text="已停止" if s.get("stopped") else "本批完成")
            self.badge_status.set("已停止" if s.get("stopped") else "完成",
                                  "warn" if s.get("stopped") else "ok")
            self.lbl_extend.configure(text="")
            self._refresh_topbar_metrics()

            if self.var_shutdown.get() and not s.get("stopped"):
                self.var_shutdown.set(False)
                self._prompt_auto_shutdown()

    def _prompt_auto_shutdown(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("自动关机倒计时")
        dlg.geometry("360x155")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.configure(bg=self.p["surface"])

        rem = [60]
        cancelled = [False]
        lbl = ttk.Label(dlg, text="本批跑图已完成，将在 60 秒后自动关机…",
                        style="Card.TLabel", justify="center")
        lbl.pack(pady=(22, 16), padx=16)

        def cancel():
            cancelled[0] = True
            dlg.destroy()
            self._log("已取消自动关机", "warn")

        def shutdown_now():
            cancelled[0] = True
            dlg.destroy()
            try:
                subprocess.Popen(["shutdown", "/s", "/t", "5"])
            except Exception as exc:
                self._log(f"执行关机命令失败：{exc}", "err")

        bf = ttk.Frame(dlg, style="Card.TFrame")
        bf.pack()
        GlassButton(bf, text="取消关机", command=cancel, variant="accent",
                    height=32, min_width=100, surface_key="surface", palette=self.p).pack(side="left", padx=6)
        GlassButton(bf, text="立即关机", command=shutdown_now, variant="danger",
                    height=32, min_width=100, surface_key="surface", palette=self.p).pack(side="left", padx=6)
        dlg.protocol("WM_DELETE_WINDOW", cancel)

        def tick():
            if cancelled[0]:
                return
            rem[0] -= 1
            if rem[0] <= 0:
                shutdown_now()
                return
            lbl.configure(text=f"本批跑图已完成，将在 {rem[0]} 秒后自动关机…")
            dlg.after(1000, tick)

        dlg.after(1000, tick)

    def _stage_row(self, node: str, label: str, value: int | None = None,
                   maxv: int | None = None, running: bool = False,
                   skipped: bool = False) -> None:
        width = 16
        name = (label or node or "?").strip()
        if len(name) > 12:
            name = name[:12]

        def dwidth(text: str) -> int:
            return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)

        pad = " " * max(0, 14 - dwidth(name))
        style_tag = "stage_line"
        if value is not None and maxv:
            fill = max(0, min(width, int(round(width * value / maxv))))
            bar = "█" * fill + "░" * (width - fill)
            line = f"   {name}{pad}{bar} {value}/{maxv}"
        elif skipped:
            bar = "·" * width
            line = f"   {name}{pad}{bar} 跳过（未检测到目标）"
            style_tag = "stage_skip"
        elif running:
            bar = "░" * width
            line = f"   {name}{pad}{bar} …"
        else:
            return
        tag = f"stage_{self._job_seq}_{node}"
        if not self._matches_log_filter(style_tag, self.var_log_filter.get()):
            return
        self.log.configure(state="normal")
        ranges = self.log.tag_ranges(tag)
        try:
            if ranges:
                start = str(ranges[0])
                self.log.delete(start, str(ranges[1]))
                self.log.insert(start, line + "\n", (tag, style_tag))
            else:
                self.log.insert("end-1c", line + "\n", (tag, style_tag))
            self.log.see("end")
        finally:
            self.log.configure(state="disabled")

    def _show_image(self, data: bytes, add_strip: bool = False, meta: str = ""):
        self.gallery.add_image(data, group=meta, prepend=True)

    def on_close(self):
        self._closing = True
        for tid in (*self._after_ids, self._mascot_timer, self._poll_timer, self._clock_timer,
                    self._gpu_timer, self._left_w_job, self._left_sr_job, self._stage_resize_job):
            if tid is not None:
                try:
                    self.root.after_cancel(tid)
                except Exception:
                    pass
        self._after_ids.clear()
        self._mascot_timer = None
        self._poll_timer = None
        self._clock_timer = None
        self._gpu_timer = None
        if self.runner:
            self.runner.stop()
            try:
                self.runner.client.interrupt()
                self.runner.client.clear_queue()
            except Exception:
                pass
        try:
            cfg = self._collect_config()
            try:
                if self.root.state() == "normal":
                    cw, ch = int(self.root.winfo_width()), int(self.root.winfo_height())
                    if cw >= 1000 and ch >= 680:
                        if abs(cw - self._default_w) > 28 or abs(ch - self._default_h) > 28:
                            cfg["window_w"] = cw
                            cfg["window_h"] = ch
                        else:
                            cfg["window_w"] = 0
                            cfg["window_h"] = 0
            except Exception:
                pass
            cfg["layout_version"] = 2
            save_config(cfg)
        except Exception:
            pass
        try:
            self.gallery.cleanup()
        except Exception:
            pass
        self.root.destroy()


def main():
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    geom = None
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == "--geometry" and i + 1 < len(args):
            geom = args[i + 1]
    root = tk.Tk()
    App(root, initial_geometry=geom)
    root.mainloop()


if __name__ == "__main__":
    main()
