"""中栏「最新出图」+ 右侧独立「画廊」双区联动组件（纯标准库，零闪烁增量更新 + Apple 丝滑过渡动画）。

特性：
1. 独立双卡片布局：
   - `self.card`（中栏上半区）：专注高清大图预览 + `[复制Seed] [原图] [删龟图]`；
   - `self.gallery_card`（右侧独立画廊区）：整列通高 2 列可滚动磨砂画廊 + `[拉取历史]` + 每张卡片一键 `删`；
2. 零闪烁增量画廊（解决出新图时全量重绘导致的闪屏与卡顿）：
   - 新图到达或删除时仅创建/销毁 1 张卡片，其余已有卡片原位平滑重排，绝不清空重建；
   - 单次 PNG 解码同时生成画廊缩略图与缓存大图，切换预览几乎零耗时；
   - 新入库画廊卡片带 GPU 硬件级平滑淡入 + 柔和高亮呼吸描边；
3. 「最新出图」双通道 GPU 丝滑交叉淡入淡出 + 微位移过渡动画（Apple Ease-Out Cubic，~220ms）；
4. 默认只加载并保留最新 50 张成图（左侧可自定义 5~500 张），按 prompt_id 自动去重 `_Share_` 与 `output/`；
5. 一键删龟图：默认只删 `_Share_`（无 prompts 共享图），保留 `output/` 原图，优先移入 Windows 回收站。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import math
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Callable

from i18n import tr
from ios_anim import (
    IOSPhotoViewport,
    SmoothScrollController,
    decode_image_thumb_ppm,
    ease_out_cubic,
    lerp_color,
)
from tag_engine import ComfyClient, ComfyError
from ui_theme import MONO_FONT, UI_FONT, get_dpi_scale, make_image_widget_opaque, set_widget_alpha
from ui_widgets import GlassButton, GlassCard, Tooltip


class _DROPFILES(ctypes.Structure):
    _fields_ = [
        ("pFiles", wintypes.DWORD),
        ("pt", wintypes.POINT),
        ("fNC", wintypes.BOOL),
        ("fWide", wintypes.BOOL),
    ]


def copy_files_to_clipboard(paths: list[Path]) -> tuple[bool, str]:
    """将本地文件以 Windows 原生 CF_HDROP 格式写入剪贴板（可直接 Ctrl+V 粘贴到资源管理器/微信/QQ）。"""
    valid: list[str] = []
    seen: set[str] = set()
    for raw in paths or []:
        try:
            p = Path(raw).resolve()
        except Exception:
            p = Path(raw)
        if p.is_file():
            key = str(p).lower()
            if key not in seen:
                seen.add(key)
                valid.append(str(p))
    if not valid:
        return False, "文件不存在"

    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.restype = ctypes.c_void_p
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL

        df = _DROPFILES()
        df.pFiles = ctypes.sizeof(_DROPFILES)
        df.pt = wintypes.POINT(0, 0)
        df.fNC = 0
        df.fWide = 1  # UTF-16LE

        file_bytes = ("\0".join(valid) + "\0\0").encode("utf-16-le")
        total_size = ctypes.sizeof(_DROPFILES) + len(file_bytes)
        GMEM_MOVEABLE_ZEROINIT = 0x0042
        CF_HDROP = 15

        hglobal = kernel32.GlobalAlloc(GMEM_MOVEABLE_ZEROINIT, total_size)
        if not hglobal:
            return False, "GlobalAlloc 失败"
        ptr = kernel32.GlobalLock(hglobal)
        if not ptr:
            kernel32.GlobalFree(hglobal)
            return False, "GlobalLock 失败"
        try:
            ctypes.memmove(ptr, ctypes.byref(df), ctypes.sizeof(_DROPFILES))
            ctypes.memmove(ptr + ctypes.sizeof(_DROPFILES), file_bytes, len(file_bytes))
        finally:
            kernel32.GlobalUnlock(hglobal)

        opened = False
        for _ in range(5):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.015)
        if not opened:
            kernel32.GlobalFree(hglobal)
            return False, "剪贴板正被其它程序占用"
        try:
            user32.EmptyClipboard()
            res = user32.SetClipboardData(CF_HDROP, hglobal)
            if not res:
                kernel32.GlobalFree(hglobal)
                return False, "SetClipboardData 失败"
            return True, ""
        finally:
            user32.CloseClipboard()
    except Exception as exc:
        return False, str(exc)


def reveal_file_in_explorer(path: Path) -> tuple[bool, str]:
    """在 Windows 资源管理器中打开文件所在目录并高亮选中该文件。"""
    try:
        p = Path(path).resolve()
    except Exception:
        p = Path(path)
    if not p.exists():
        return False, "文件不存在"
    try:
        if p.is_file():
            subprocess.Popen(f'explorer.exe /select,"{p}"')  # noqa: S603
        else:
            os.startfile(str(p))  # noqa: S606
        return True, ""
    except Exception as exc:
        return False, str(exc)


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def recycle_or_delete_file(path: Path) -> tuple[bool, str]:
    """优先通过 Windows SHFileOperationW 移入回收站；失败时再直接删除。"""
    try:
        p = path.resolve()
    except Exception:
        p = path
    if not p.is_file():
        return False, "文件不存在"
    try:
        buf = ctypes.create_unicode_buffer(str(p) + "\0\0")
        op = _SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = 3
        op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
        op.pTo = None
        op.fFlags = 0x0004 | 0x0010 | 0x0040 | 0x0400
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc == 0 and not p.exists():
            return True, "移入回收站"
    except Exception:
        pass
    try:
        p.unlink()
        return True, "已删除"
    except OSError as exc:
        return False, str(exc)


def parse_comfy_output_dir(stats: dict | None) -> Path | None:
    """从 ComfyUI /system_stats 的 argv 自动推导本地 output 目录（零硬编码路径）。"""
    if not isinstance(stats, dict):
        return None
    argv = (stats.get("system") or {}).get("argv") or []
    if not isinstance(argv, list) or not argv:
        return None
    for i, arg in enumerate(argv):
        s = str(arg)
        if s == "--output-directory" and i + 1 < len(argv):
            cand = Path(str(argv[i + 1]))
            if cand.is_dir():
                return cand
        elif s.startswith("--output-directory="):
            cand = Path(s.split("=", 1)[1])
            if cand.is_dir():
                return cand
    main_py = Path(str(argv[0]))
    cand = main_py.resolve().parent / "output"
    if cand.is_dir():
        return cand
    return None


def is_shared_entry(filename: str, subfolder: str = "", full_path: str = "") -> bool:
    """判断该输出文件是否属于 `_Share_` / `shared`（无 prompts 元数据）的共享副本。"""
    sub = (subfolder or "").replace("\\", "/").lower()
    fp = (full_path or "").replace("\\", "/").lower()
    if "share" in sub:
        return True
    if "/_share_/" in fp or "/shared/" in fp or "/share/" in fp:
        return True
    if full_path:
        try:
            if "share" in Path(full_path).parent.name.lower():
                return True
        except Exception:
            pass
    return False


def classify_output_paths(outputs: list[dict], output_dir: Path | None) -> tuple[list[Path], list[Path]]:
    """把一次出图的全部输出文件拆分为 (shared_paths 无词图列表, output_paths 带词原图列表)。"""
    shared: list[Path] = []
    regular: list[Path] = []
    seen_s: set[str] = set()
    seen_r: set[str] = set()

    for rec in outputs or []:
        if not isinstance(rec, dict):
            continue
        if rec.get("type") and rec.get("type") != "output":
            continue
        fn = str(rec.get("filename") or "").strip()
        sub = str(rec.get("subfolder") or "").strip().strip("/\\")
        fp_raw = str(rec.get("full_path") or "").strip()

        resolved: Path | None = None
        if fp_raw:
            resolved = Path(fp_raw)
        elif output_dir is not None and fn:
            resolved = (output_dir / sub / fn) if sub else (output_dir / fn)
        if resolved is None:
            continue

        key = str(resolved).lower()
        if is_shared_entry(fn, sub, fp_raw):
            if key not in seen_s:
                seen_s.add(key)
                shared.append(resolved)
        else:
            if key not in seen_r:
                seen_r.add(key)
                regular.append(resolved)
    return shared, regular


class GalleryPreviewPane:
    """独立双区联动组件：中栏大图预览（带 Apple 交叉淡入过渡动画）+ 右侧零闪烁增量画廊。"""

    def __init__(self, parent, *, gallery_parent=None, palette: dict[str, str], tmp_preview: Path,
                 log_file: Path, get_server_url: Callable[[], str],
                 on_log: Callable[[str, str], None],
                 is_preview_enabled: Callable[[], bool],
                 get_gallery_limit: Callable[[], int] | None = None,
                 get_delete_options: Callable[[], tuple[bool, bool]] | None = None,
                 get_output_dir: Callable[[], str] | None = None,
                 lang: str = "zh") -> None:
        self.lang = "en" if lang == "en" else "zh"
        self.p = palette
        self.tmp_preview = tmp_preview
        self.log_file = log_file
        self.get_server_url = get_server_url
        self.on_log = on_log
        self.is_preview_enabled = is_preview_enabled
        self.get_gallery_limit = get_gallery_limit or (lambda: 50)
        self.get_delete_options = get_delete_options or (lambda: (True, False))
        self.get_output_dir = get_output_dir or (lambda: "")

        self.items: list[dict] = []
        self._photo = None
        self._prev_photos: list[tk.PhotoImage | None] = [None, None]
        self._active_slot = 0
        self._prev_anim_job: str | None = None
        self._card_anim_jobs: dict[int, str] = {}
        self._current_item: dict | None = None
        self._loading_hist = False
        self._hist_queue: queue.Queue[dict] = queue.Queue()
        self._themed: list = []
        # Persistent incremental card registry: id(item) -> (item, card, img_l, meta_row, tit_l, seed_l, del_l)
        self._card_map: dict[int, tuple[dict, tk.Frame, tk.Label, tk.Frame, tk.Label, tk.Label, tk.Label]] = {}
        self._gallery_cards: list[tuple[dict, tk.Frame, tk.Label, tk.Frame, tk.Label, tk.Label, tk.Label]] = []
        self._cached_output_dir: Path | None = None
        self._thumb_cache_dir = Path(tempfile.gettempdir()) / "auto_comfy_gallery_cache"
        self._thumb_cache_dir.mkdir(parents=True, exist_ok=True)
        self._prune_stale_thumb_cache(self._thumb_cache_dir)
        self._seq_counter = 0
        self._ctx_menu: tk.Menu | None = None

        # ==================== 1. Middle Pane Card: 最新出图（高清大图 + 丝滑过渡动画） ====================
        self.card = GlassCard(parent, title="最新出图", pad=(12, 9), radius=14, palette=palette)
        self._themed.append(self.card)

        hdr = self.card.header_right
        self.btn_zoom = GlassButton(hdr, text="100%", command=self._on_zoom_btn_click,
                                    variant="secondary", height=24, min_width=48, radius=8,
                                    font_size=8, surface_key="surface", palette=palette)
        self.btn_zoom.pack(side="left", padx=(0, 4))
        self._themed.append(self.btn_zoom)
        Tooltip(self.btn_zoom, "预览缩放比例：鼠标悬停预览图滚轮缩放（100%~800%）、左键拖拽平移；点击可切换 200% / 复位 100%")

        self.btn_copy_seed = GlassButton(hdr, text="复制Seed", command=self._copy_current_seed,
                                         variant="secondary", height=24, min_width=62, radius=8,
                                         font_size=8, surface_key="surface", palette=palette)
        self.btn_copy_seed.pack(side="left", padx=(0, 4))
        self._themed.append(self.btn_copy_seed)
        Tooltip(self.btn_copy_seed, "复制当前预览图的 Seed 到剪贴板")

        self.btn_open_img = GlassButton(hdr, text="原图", command=self.open_current_image,
                                        variant="secondary", height=24, min_width=44, radius=8,
                                        font_size=8, surface_key="surface", palette=palette)
        self.btn_open_img.pack(side="left", padx=(0, 4))
        self._themed.append(self.btn_open_img)

        self.btn_delete_img = GlassButton(hdr, text="删龟图", command=self.delete_current_image,
                                          variant="danger", height=24, min_width=58, radius=8,
                                          font_size=8, surface_key="surface", palette=palette)
        self.btn_delete_img.pack(side="left")
        self._themed.append(self.btn_delete_img)
        self._tip_delete = Tooltip(self.btn_delete_img, self._delete_tip_text())

        self.lbl_meta = ttk.Label(self.card.body, text="等待出图 · 滚轮缩放预览 · 拖拽平移 · 双击复位/开原图",
                                  style="CardSmall.TLabel", anchor="w", justify="left", wraplength=540)
        self.lbl_meta.pack(fill="x", pady=(0, 6))

        self.preview_well = tk.Frame(self.card.body, bd=0, highlightthickness=1)
        self.preview_well.pack(fill="both", expand=True)
        self.preview_well.bind(
            "<Configure>",
            lambda e: self.lbl_meta.configure(wraplength=max(220, e.width - 6)) if e.width > 80 else None,
            add="+",
        )

        # Native 120 FPS Win32 GDI+ iOS Spring + Zoomable/Pannable Photo Viewport
        self.viewport = IOSPhotoViewport(
            self.preview_well,
            bg_color=palette["well"],
            acrylic=(palette.get("bg") == "#000000"),
            on_zoom_change=self._on_viewport_zoom_change,
            on_double_click_open=self.open_current_image,
        )
        self.viewport.bind("<Button-3>", lambda e: self._show_context_menu(e, self._current_item))
        self.preview_well.bind("<Button-3>", lambda e: self._show_context_menu(e, self._current_item))

        # Placeholder label (shown when no image or preview disabled)
        self.lbl_placeholder = tk.Label(
            self.preview_well,
            text="（跑图后会在这里显示高清成图 · 滚轮缩放 · 拖拽平移）",
            font=(UI_FONT, 9), anchor="center", cursor="hand2",
        )
        self.lbl_placeholder.pack(fill="both", expand=True)
        self.lbl_placeholder.bind("<Double-Button-1>", lambda _e: self.open_current_image())
        self.lbl_placeholder.bind("<Button-3>", lambda e: self._show_context_menu(e, self._current_item))

        # Fallback dual preview slots (only used if native GDI+ is unavailable)
        self._prev_slots: list[tk.Label] = []
        for _ in range(2):
            sl = tk.Label(self.preview_well, text="", bd=0, highlightthickness=0, anchor="center", cursor="hand2")
            sl.bind("<Double-Button-1>", lambda _e: self.open_current_image())
            sl.bind("<Button-3>", lambda e: self._show_context_menu(e, self._current_item))
            self._prev_slots.append(sl)
        # Backward-compatible attribute alias for external tests
        self.lbl_preview = self.lbl_placeholder

        # ==================== 2. Dedicated Right Column Card: 零闪烁独立画廊 ====================
        g_host = gallery_parent if gallery_parent is not None else parent
        self.gallery_card = GlassCard(g_host, title="画廊", pad=(12, 9), radius=14, palette=palette)
        self._themed.append(self.gallery_card)

        ghdr = self.gallery_card.header_right
        self.btn_refresh_gal = GlassButton(ghdr, text="拉取历史", command=self.load_history_async,
                                           variant="secondary", height=24, min_width=64, radius=8,
                                           font_size=8, surface_key="surface", palette=palette)
        self.btn_refresh_gal.pack(side="left", padx=(0, 4))
        self._themed.append(self.btn_refresh_gal)
        self._tip_refresh = Tooltip(self.btn_refresh_gal, self._refresh_tip_text())

        self.btn_clear_gal = GlassButton(ghdr, text="清空列表", command=self.clear_gallery_view,
                                         variant="secondary", height=24, min_width=62, radius=8,
                                         font_size=8, surface_key="surface", palette=palette)
        self.btn_clear_gal.pack(side="left")
        self._themed.append(self.btn_clear_gal)
        Tooltip(self.btn_clear_gal, "仅清空画廊显示列表（不删除任何本地磁盘图片）")

        self.lbl_gal_hint = ttk.Label(
            self.gallery_card.body,
            text="单击预览 · 双击开原图 · 右键菜单（打开位置/复制文件/Seed）· 点「删」删图",
            style="CardSmall.TLabel",
            anchor="w", justify="left", wraplength=480,
        )
        self.lbl_gal_hint.pack(fill="x", pady=(0, 6))

        gal_wrap = ttk.Frame(self.gallery_card.body, style="Card.TFrame")
        gal_wrap.pack(fill="both", expand=True)
        self.gal_canvas = tk.Canvas(gal_wrap, bd=0, highlightthickness=1)
        self.gal_vsb = ttk.Scrollbar(gal_wrap, orient="vertical", command=self._on_gal_yview)
        self.gal_canvas.configure(yscrollcommand=self.gal_vsb.set)
        self.gal_vsb.pack(side="right", fill="y")
        self.gal_canvas.pack(side="left", fill="both", expand=True)

        self.gal_inner = ttk.Frame(self.gal_canvas, style="Well.TFrame", padding=6)
        for col in range(2):
            self.gal_inner.columnconfigure(col, weight=1, uniform="galcol")
        self._gal_win = self.gal_canvas.create_window((0, 0), window=self.gal_inner, anchor="nw")
        self._gal_w_job: str | None = None
        self._gal_sr_job: str | None = None
        self._gal_scroll_paint_job: str | None = None
        self._gal_last_w = 0
        self._gal_scroller = SmoothScrollController(
            self.gal_canvas,
            step_px=135.0,
            responsiveness=16.5,
            on_step=self._schedule_scroll_repaint,
        )
        self.gal_inner.bind("<Configure>", self._on_gal_inner_cfg)
        self.gal_canvas.bind("<Configure>", self._on_gal_canvas_cfg)
        self.gal_canvas.bind("<Destroy>", self._on_gal_destroy, add="+")
        self.gal_canvas.bind("<Enter>", lambda _e: self.gal_canvas.bind_all("<MouseWheel>", self._on_gal_wheel))
        self.gal_canvas.bind("<Leave>", lambda _e: self.gal_canvas.unbind_all("<MouseWheel>"))

        self.lbl_gal_empty: ttk.Label | None = None
        self._show_empty_placeholder()

        self.apply_palette(palette)
        self._update_header_title()

    # ================================================================ Config / Limit Helpers
    def _limit(self) -> int:
        try:
            return max(5, min(500, int(self.get_gallery_limit())))
        except Exception:
            return 50

    def _delete_tip_text(self) -> str:
        del_s, del_o = self.get_delete_options()
        if self.lang == "en":
            if del_s and del_o:
                rule = "Delete BOTH _Share_ and output original"
            elif del_s:
                rule = "Delete _Share_ only, keep output original"
            elif del_o:
                rule = "Delete output original only, keep _Share_"
            else:
                rule = "Nothing checked (local files will not be deleted)"
            return f"Send image to Recycle Bin\nCurrent rule: {rule}\nChange in UI & Runtime Preferences"
        if del_s and del_o:
            rule = "同时删除 _Share_（无词图）与 output（带词原图）"
        elif del_s:
            rule = "仅删除 _Share_（无词图），保留 output 带词原图"
        elif del_o:
            rule = "仅删除 output（带词原图），保留 _Share_ 图"
        else:
            rule = "未勾选任何删除范围（点击不会删本地文件）"
        return f"一键删除当前龟图（优先移入回收站）\n当前规则：{rule}\n可在左侧「界面与运行偏好」修改"

    def _refresh_tip_text(self) -> str:
        if self.lang == "en":
            return f"Load latest {self._limit()} images from ComfyUI history & local logs"
        return f"从 ComfyUI 历史与运行日志载入最新 {self._limit()} 张成图（上限可在左侧设置）"

    def set_language(self, lang: str) -> None:
        """动态切换中/英界面语言（零闪烁、不丢失当前预览和画廊状态）。"""
        self.lang = "en" if lang == "en" else "zh"
        L = self.lang
        self.card.set_header(tr(L, "card_preview_title"))
        self.btn_copy_seed.configure(text=tr(L, "btn_copy_seed"))
        self.btn_open_img.configure(text=tr(L, "btn_open_img"))
        self.btn_delete_img.configure(text=tr(L, "btn_delete_img"))
        self.btn_refresh_gal.configure(text=tr(L, "btn_fetch_hist"))
        self.btn_clear_gal.configure(text=tr(L, "btn_clear_gal"))
        self.lbl_gal_hint.configure(text=tr(L, "gal_hint"))
        if self._current_item is None:
            if self.is_preview_enabled():
                self.lbl_placeholder.configure(text=tr(L, "preview_wait_ph"))
                self.lbl_meta.configure(text=tr(L, "preview_wait_meta"))
            else:
                self.lbl_placeholder.configure(text=tr(L, "preview_off_ph"))
                self.lbl_meta.configure(text=tr(L, "preview_off_meta"))
        if self.lbl_gal_empty is not None and self.lbl_gal_empty.winfo_exists():
            self.lbl_gal_empty.configure(text=tr(L, "gal_empty"))
        del_txt = tr(L, "gal_del_short")
        for _it, _card, _il, _mr, _tl, _sl, del_l in self._gallery_cards:
            try:
                del_l.configure(text=del_txt)
            except Exception:
                pass
        self._tip_delete.set_text(self._delete_tip_text())
        self._tip_refresh.set_text(self._refresh_tip_text())
        self._update_header_title()

    def refresh_settings_ui(self) -> None:
        """左侧画廊上限或删除选项修改后实时同步提示与截断数量（零全量重建）。"""
        self._tip_delete.set_text(self._delete_tip_text())
        self._tip_refresh.set_text(self._refresh_tip_text())
        lim = self._limit()
        if len(self.items) > lim:
            dropped = self.items[lim:]
            self.items = self.items[:lim]
            for it in dropped:
                self._destroy_card_for(it)
                self._cleanup_cache_file(it)
            if self._current_item and self._current_item not in self.items:
                if self.items:
                    self._show_item_large(self.items[0], animate=True)
                else:
                    self._reset_preview_empty()
            self._reflow_gallery_grid()
        self._update_header_title()

    def _update_header_title(self) -> None:
        if self.gallery_card.lbl_title:
            if self.lang == "en":
                self.gallery_card.lbl_title.configure(text=f"Gallery ({len(self.items)}/{self._limit()})")
            else:
                self.gallery_card.lbl_title.configure(text=f"画廊（{len(self.items)}/{self._limit()}）")

    def _resolve_output_dir(self, client: ComfyClient | None = None,
                            manual_dir: str | None = None) -> Path | None:
        manual = (self.get_output_dir() if manual_dir is None else manual_dir).strip()
        if manual:
            p = Path(manual)
            if p.is_dir():
                self._cached_output_dir = p
                return p
        if self._cached_output_dir and self._cached_output_dir.is_dir():
            return self._cached_output_dir
        try:
            c = client or ComfyClient(self.get_server_url(), timeout=3)
            detected = parse_comfy_output_dir(c.stats())
            if detected and detected.is_dir():
                self._cached_output_dir = detected
                return detected
        except Exception:
            pass
        return self._cached_output_dir

    @staticmethod
    def _cleanup_cache_file(item: dict) -> None:
        try:
            p = item.get("path")
            if p and Path(p).is_file():
                Path(p).unlink()
        except Exception:
            pass

    @staticmethod
    def _prune_stale_thumb_cache(
        cache_dir: Path,
        *,
        max_age_sec: float = 7200.0,
        max_bytes: int = 80 * 1024 * 1024,
        protect_recent_sec: float = 600.0,
        exclude: set[Path] | None = None,
    ) -> int:
        """自动清理画廊临时目录中的过期/超额缩略图缓存，防止长期堆积占满系统盘。"""
        removed = 0
        try:
            if not cache_dir.is_dir():
                return 0
            now = time.time()
            keep_set = {str(p).lower() for p in (exclude or set())}
            entries: list[tuple[float, int, Path]] = []
            for fp in cache_dir.iterdir():
                try:
                    if not fp.is_file():
                        continue
                    if str(fp).lower() in keep_set:
                        continue
                    st = fp.stat()
                    age = now - st.st_mtime
                    if age > max_age_sec:
                        fp.unlink(missing_ok=True)
                        removed += 1
                    else:
                        entries.append((st.st_mtime, st.st_size, fp))
                except Exception:
                    continue
            total = sum(sz for _, sz, _ in entries)
            if total > max_bytes:
                entries.sort(key=lambda r: r[0])  # oldest first
                for mtime, sz, fp in entries:
                    if total <= max_bytes:
                        break
                    if (now - mtime) < protect_recent_sec:
                        continue
                    try:
                        fp.unlink(missing_ok=True)
                        total -= sz
                        removed += 1
                    except Exception:
                        pass
        except Exception:
            pass
        return removed

    def cleanup(self) -> None:
        """退出时清理本次会话生成的画廊临时缓存文件，并修剪过期缓存。"""
        self._cancel_preview_anim()
        self._cancel_all_card_anims()
        for it in list(self.items):
            self._cleanup_cache_file(it)
        try:
            if self.tmp_preview and Path(self.tmp_preview).is_file():
                Path(self.tmp_preview).unlink(missing_ok=True)
        except Exception:
            pass
        self._prune_stale_thumb_cache(self._thumb_cache_dir)

    def switch_to(self, key: str) -> None:
        """兼容旧版调用（现已独立常驻显示）。"""
        if key == "gallery":
            self._reflow_gallery_grid()

    def _show_empty_placeholder(self) -> None:
        if self.lbl_gal_empty is None or not self.lbl_gal_empty.winfo_exists():
            self.lbl_gal_empty = ttk.Label(
                self.gal_inner,
                text="画廊暂无图片 · 开始跑图后自动收录\n或点右上角「拉取历史」载入最新成图",
                style="CardSmall.TLabel", wraplength=320, justify="center",
            )
        self.lbl_gal_empty.grid(row=0, column=0, columnspan=2, pady=48)

    def _hide_empty_placeholder(self) -> None:
        if self.lbl_gal_empty is not None and self.lbl_gal_empty.winfo_exists():
            self.lbl_gal_empty.grid_forget()

    def clear_gallery_view(self) -> None:
        self._cancel_all_card_anims()
        for it in self.items:
            self._destroy_card_for(it)
            self._cleanup_cache_file(it)
        self.items.clear()
        self._gallery_cards.clear()
        self._card_map.clear()
        self._reset_preview_empty("（画廊列表已清空，点右上角「拉取历史」可重新载入）")
        self._show_empty_placeholder()
        self._update_header_title()

    # ================================================================ Canvas & Timers Lifecycle
    def _cancel_preview_anim(self) -> None:
        if self._prev_anim_job is not None:
            try:
                self.preview_well.after_cancel(self._prev_anim_job)
            except Exception:
                pass
            self._prev_anim_job = None

    def _cancel_all_card_anims(self) -> None:
        for tid in list(self._card_anim_jobs.values()):
            try:
                self.gal_canvas.after_cancel(tid)
            except Exception:
                pass
        self._card_anim_jobs.clear()

    def _on_gal_destroy(self, _event=None) -> None:
        self._cancel_preview_anim()
        self._cancel_all_card_anims()
        for it in list(self.items):
            self._cleanup_cache_file(it)
        for attr in ("_gal_w_job", "_gal_sr_job", "_gal_scroll_paint_job"):
            tid = getattr(self, attr, None)
            if tid is not None:
                try:
                    self.gal_canvas.after_cancel(tid)
                except Exception:
                    pass
                setattr(self, attr, None)

    def _on_gal_canvas_cfg(self, event) -> None:
        if event.width == self._gal_last_w or event.width < 10:
            return
        self._gal_last_w = event.width
        if self._gal_w_job is not None:
            try:
                self.gal_canvas.after_cancel(self._gal_w_job)
            except Exception:
                pass
        w = event.width
        self._gal_w_job = self.gal_canvas.after(20, lambda: self._apply_gal_width(w))

    def _apply_gal_width(self, w: int) -> None:
        self._gal_w_job = None
        try:
            if self.gal_canvas.winfo_exists():
                self.gal_canvas.itemconfigure(self._gal_win, width=w)
                self.lbl_gal_hint.configure(wraplength=max(200, w - 6))
        except Exception:
            pass

    def _on_gal_inner_cfg(self, _event=None) -> None:
        if self._gal_sr_job is not None:
            try:
                self.gal_canvas.after_cancel(self._gal_sr_job)
            except Exception:
                pass
        self._gal_sr_job = self.gal_canvas.after(32, lambda: self.gal_canvas.configure(scrollregion=self.gal_canvas.bbox("all")))

    def _on_gal_yview(self, *args) -> None:
        self.gal_canvas.yview(*args)
        self._schedule_scroll_repaint()

    def _on_gal_wheel(self, event) -> None:
        try:
            rx = event.x_root - self.gal_canvas.winfo_rootx()
            ry = event.y_root - self.gal_canvas.winfo_rooty()
            if 0 <= rx <= self.gal_canvas.winfo_width() and 0 <= ry <= self.gal_canvas.winfo_height():
                self._gal_scroller.on_wheel(event)
        except Exception:
            pass

    def _schedule_scroll_repaint(self) -> None:
        if not self._is_acrylic() or not self._gallery_cards:
            return
        if self._gal_scroll_paint_job is not None:
            try:
                self.gal_canvas.after_cancel(self._gal_scroll_paint_job)
            except Exception:
                pass
        self._gal_scroll_paint_job = self.gal_canvas.after(45, self._repaint_gallery_thumbs)

    def _repaint_gallery_thumbs(self) -> None:
        self._gal_scroll_paint_job = None
        if not self._is_acrylic():
            return
        try:
            user32 = ctypes.windll.user32
            for _it, _card, img_l, _mr, _tl, _sl, _dl in self._gallery_cards:
                if img_l.winfo_exists():
                    hwnd = img_l.winfo_id()
                    if hwnd:
                        user32.RedrawWindow(hwnd, None, None, 0x0001 | 0x0004 | 0x0100)
        except Exception:
            pass

    def _is_acrylic(self) -> bool:
        return self.p.get("bg") == "#000000"

    def _on_viewport_zoom_change(self, z: float) -> None:
        try:
            pct = int(round(z * 100))
            if z > 1.03:
                self.btn_zoom.configure(text=f"{pct}% ↺")
            else:
                self.btn_zoom.configure(text="100%")
        except Exception:
            pass

    def _on_zoom_btn_click(self) -> None:
        if not self.viewport.has_image:
            return
        if self.viewport.zoom > 1.03:
            self.viewport.reset_zoom(animate=True)
        else:
            self.viewport.zoom_at(2.0)

    def _reset_preview_empty(self, text: str = "（跑图后会在这里显示高清成图 · 滚轮缩放 · 拖拽平移）") -> None:
        self._cancel_preview_anim()
        self._current_item = None
        self._photo = None
        self._prev_photos = [None, None]
        self.viewport.clear()
        self.viewport.pack_forget()
        for sl in self._prev_slots:
            sl.place_forget()
            sl.configure(image="")
        self.lbl_placeholder.configure(image="", text=text)
        self.lbl_placeholder.pack(fill="both", expand=True)
        self.lbl_meta.configure(text="等待出图 · 滚轮缩放预览 · 拖拽平移 · 双击复位/开原图")

    def apply_palette(self, p: dict[str, str]) -> None:
        self.p = p
        acrylic = self._is_acrylic()
        for w in self._themed:
            try:
                w.apply_palette(p)
            except Exception:
                pass
        self.preview_well.configure(bg=p["well"], highlightbackground=p["border"], highlightcolor=p["border"])
        self.lbl_placeholder.configure(bg=p["well"], fg=p["muted"])
        self.viewport.set_theme(p["well"], acrylic=acrylic)
        for idx, sl in enumerate(self._prev_slots):
            sl.configure(bg=p["well"])
            if idx == self._active_slot and self._prev_photos[idx] is not None:
                make_image_widget_opaque(sl, enable=acrylic, fallback_bg=p["well"], initial_alpha=255)
            else:
                make_image_widget_opaque(sl, enable=False, fallback_bg=p["well"])

        self.gal_canvas.configure(bg=p["well"], highlightbackground=p["border"], highlightcolor=p["border"])
        for it, frame, img_l, meta_row, tit_l, seed_l, del_l in self._gallery_cards:
            try:
                bdr = p["accent"] if it is self._current_item else p["border"]
                frame.configure(bg=p["surface"], highlightbackground=bdr)
                meta_row.configure(bg=p["surface"])
                make_image_widget_opaque(img_l, enable=acrylic, fallback_bg=p["well"], initial_alpha=255)
                tit_l.configure(bg=p["surface"], fg=p["fg"])
                seed_l.configure(bg=p["surface"], fg=p["subtle"])
                del_l.configure(bg=p["elevated"], fg=p["err"])
            except Exception:
                pass

    def set_preview_enabled_ui(self, enabled: bool) -> None:
        if not enabled:
            self._cancel_preview_anim()
            self._photo = None
            self.viewport.clear()
            self.viewport.pack_forget()
            for sl in self._prev_slots:
                sl.place_forget()
            self.lbl_placeholder.configure(image="", text="（已关闭预览 · 可在左侧「界面与运行偏好」重新开启）")
            self.lbl_placeholder.pack(fill="both", expand=True)
            self.lbl_meta.configure(text="预览已关闭")
        elif self._current_item:
            self._show_item_large(self._current_item, animate=True)
        else:
            self._reset_preview_empty()

    # ================================================================ Incremental Zero-Flash Gallery
    def _highlight_active_card(self) -> None:
        p = self.p
        for it, frame, _il, _mr, _tl, _sl, _dl in self._gallery_cards:
            try:
                frame.configure(highlightbackground=p["accent"] if it is self._current_item else p["border"])
            except Exception:
                pass

    def _destroy_card_for(self, item: dict) -> None:
        key = id(item)
        tid = self._card_anim_jobs.pop(key, None)
        if tid is not None:
            try:
                self.gal_canvas.after_cancel(tid)
            except Exception:
                pass
        entry = self._card_map.pop(key, None)
        if entry is not None:
            try:
                entry[1].destroy()
            except Exception:
                pass

    def _animate_card_entrance(self, item: dict, card: tk.Frame, img_l: tk.Label,
                               *, is_new_live: bool = False) -> None:
        """120Hz 硬件级单卡 iOS 淡入动画 + 平滑 RGB 流光边框渐变（其余卡片零重绘、零闪烁）。"""
        key = id(item)
        prev_tid = self._card_anim_jobs.pop(key, None)
        if prev_tid is not None:
            try:
                self.gal_canvas.after_cancel(prev_tid)
            except Exception:
                pass
        dur = 0.34 if is_new_live else 0.22
        t0 = time.perf_counter()

        if is_new_live:
            try:
                card.configure(highlightbackground=self.p["accent_spec"])
            except Exception:
                pass

        def tick():
            if not card.winfo_exists() or not img_l.winfo_exists():
                self._card_anim_jobs.pop(key, None)
                return
            elapsed = time.perf_counter() - t0
            t = min(1.0, elapsed / dur)
            ease = ease_out_cubic(t)
            alpha = int(round(255 * ease))
            set_widget_alpha(img_l, alpha, ensure_layered=True)
            if is_new_live:
                try:
                    target_bdr = self.p["accent"] if item is self._current_item else self.p["border"]
                    glow_bdr = lerp_color(self.p["accent_spec"], target_bdr, ease)
                    card.configure(highlightbackground=glow_bdr)
                except Exception:
                    pass
            if t < 1.0:
                self._card_anim_jobs[key] = self.gal_canvas.after(8, tick)
            else:
                self._card_anim_jobs.pop(key, None)
                if not self._is_acrylic():
                    make_image_widget_opaque(img_l, enable=False, fallback_bg=self.p["well"])
                else:
                    set_widget_alpha(img_l, 255)
                try:
                    bdr = self.p["accent"] if item is self._current_item else self.p["border"]
                    card.configure(highlightbackground=bdr)
                except Exception:
                    pass

        self._card_anim_jobs[key] = self.gal_canvas.after(8, tick)

    def _create_gallery_card(self, it: dict, *, animate_in: bool = False,
                             is_new_live: bool = False) -> tuple:
        p = self.p
        bdr = p["accent"] if it is self._current_item else p["border"]
        card = tk.Frame(self.gal_inner, bg=p["surface"], bd=0,
                        highlightthickness=1, highlightbackground=bdr,
                        padx=5, pady=5, cursor="hand2")

        img_l = tk.Label(card, image=it["thumb"], bg=p["well"], bd=0, anchor="center", cursor="hand2")
        img_l.pack(anchor="center", pady=(2, 3))

        meta_row = tk.Frame(card, bg=p["surface"], bd=0)
        meta_row.pack(fill="x", pady=(1, 0))
        short_t = (it["group"][:18] + "…") if len(it["group"]) > 18 else it["group"]
        tit_l = tk.Label(meta_row, text=short_t, bg=p["surface"], fg=p["fg"],
                         font=(UI_FONT, 8, "bold"), anchor="w", cursor="hand2")
        tit_l.pack(side="left", fill="x", expand=True)

        del_l = tk.Label(meta_row, text=tr(self.lang, "gal_del_short"), bg=p["elevated"], fg=p["err"],
                         font=(UI_FONT, 7, "bold"), padx=5, pady=1, cursor="hand2")
        del_l.pack(side="right", padx=(4, 0))
        del_l.bind("<Enter>", lambda _e, b=del_l: b.configure(bg=self.p["danger"], fg="#FFFFFF"))
        del_l.bind("<Leave>", lambda _e, b=del_l: b.configure(bg=self.p["elevated"], fg=self.p["err"]))
        del_l.bind("<Button-1>", lambda _e, x=it: (self.delete_item(x), "break")[1])
        Tooltip(del_l, self._delete_tip_text())

        seed_l = tk.Label(card, text=f"seed {it['seed']}", bg=p["surface"], fg=p["subtle"],
                          font=(MONO_FONT, 7), anchor="w", cursor="hand2")
        seed_l.pack(fill="x")

        def _enter(_e, f=card):
            f.configure(highlightbackground=self.p["accent"])

        def _leave(_e, f=card, x=it):
            f.configure(highlightbackground=self.p["accent"] if x is self._current_item else self.p["border"])

        def _pick(_e, x=it):
            self._show_item_large(x, animate=True)

        def _open(_e, x=it):
            self._current_item = x
            self.open_current_image()

        def _rmenu(e, x=it):
            return self._show_context_menu(e, x)

        for w in (card, img_l, meta_row, tit_l, seed_l):
            w.bind("<Enter>", _enter)
            w.bind("<Leave>", _leave)
            w.bind("<Button-1>", _pick)
            w.bind("<Double-Button-1>", _open)
            w.bind("<Button-3>", _rmenu)
        Tooltip(card, f"{it['group']}\nSeed: {it['seed']}\n单击大图预览 · 双击打开原图 · 右键菜单（打开位置/复制文件/Seed）· 点「删」一键删龟图")

        entry = (it, card, img_l, meta_row, tit_l, seed_l, del_l)
        self._card_map[id(it)] = entry

        if animate_in:
            make_image_widget_opaque(img_l, enable=True, fallback_bg=p["well"], initial_alpha=0)
            self._animate_card_entrance(it, card, img_l, is_new_live=is_new_live)
        else:
            make_image_widget_opaque(img_l, enable=self._is_acrylic(), fallback_bg=p["well"], initial_alpha=255)
        return entry

    def _reflow_gallery_grid(self, *, animate_ids: set[int] | None = None,
                             live_ids: set[int] | None = None) -> None:
        """零闪烁增量排布：仅对新增项建卡，已有卡片原位更新 grid 坐标，绝不清空重建！"""
        if not self.items:
            for key in list(self._card_map.keys()):
                entry = self._card_map.pop(key)
                try:
                    entry[1].destroy()
                except Exception:
                    pass
            self._gallery_cards.clear()
            self._show_empty_placeholder()
            return

        self._hide_empty_placeholder()
        valid_ids = {id(it) for it in self.items}
        for stale_key in [k for k in self._card_map if k not in valid_ids]:
            entry = self._card_map.pop(stale_key)
            try:
                entry[1].destroy()
            except Exception:
                pass

        new_cards = []
        anim_set = animate_ids or set()
        live_set = live_ids or set()
        for idx, it in enumerate(self.items):
            r, c = divmod(idx, 2)
            key = id(it)
            entry = self._card_map.get(key)
            if entry is None:
                entry = self._create_gallery_card(
                    it,
                    animate_in=(key in anim_set),
                    is_new_live=(key in live_set),
                )
            card = entry[1]
            info = card.grid_info()
            if not info or int(info.get("row", -1)) != r or int(info.get("column", -1)) != c:
                card.grid(row=r, column=c, sticky="nsew", padx=4, pady=4)
            new_cards.append(entry)
        self._gallery_cards = new_cards

    # ================================================================ Add & Smooth Preview Transition
    def _scale_for_preview(self, full_img: tk.PhotoImage) -> tuple[tk.PhotoImage, tuple[int, int]]:
        box_w = max(240, self.preview_well.winfo_width() - 16)
        box_h = max(220, self.preview_well.winfo_height() - 16)
        scale = max(1, math.ceil(max(full_img.width() / max(1, box_w),
                                     full_img.height() / max(1, box_h))))
        img = full_img.subsample(scale, scale) if scale > 1 else full_img
        return img, (box_w, box_h)

    def add_image(self, data: bytes, *, group: str = "", seed: str | int = "",
                  filename: str = "", outputs: list[dict] | None = None,
                  shared_paths: list[Path] | None = None,
                  output_paths: list[Path] | None = None,
                  prepend: bool = True, batch_mode: bool = False) -> None:
        """收到新图字节：单次解码同时产出缩略图与预览缓存，零闪烁增量插入画廊并平滑过渡大图。"""
        s_paths = list(shared_paths or [])
        o_paths = list(output_paths or [])
        if outputs:
            for rec in outputs:
                fp = str((rec or {}).get("full_path") or "")
                if fp and is_shared_entry(str(rec.get("filename") or ""), str(rec.get("subfolder") or ""), fp):
                    cand = Path(fp).parent.parent
                    if cand.is_dir():
                        self._cached_output_dir = cand
                        break
            out_dir = self._cached_output_dir
            if out_dir is None:
                manual = (self.get_output_dir() or "").strip()
                if manual and Path(manual).is_dir():
                    out_dir = Path(manual)
                    self._cached_output_dir = out_dir
            cs, co = classify_output_paths(outputs, out_dir)
            for p in cs:
                if p not in s_paths:
                    s_paths.append(p)
            for p in co:
                if p not in o_paths:
                    o_paths.append(p)

        key = (filename, str(seed))
        if filename and any((it.get("filename"), str(it.get("seed"))) == key for it in self.items):
            return
        if s_paths:
            s_set = {str(p).lower() for p in s_paths}
            if any(any(str(ep).lower() in s_set for ep in it.get("shared_paths", [])) for it in self.items):
                return

        # Multi-format decode (PNG / JPG / JPEG / WebP): uses Win32 GDI+ for JPG & bicubic thumbs,
        # Tk PhotoImage for PNG, and optional Pillow fallback for WebP!
        try:
            self._seq_counter += 1
            raw_for_view = data
            ext = ".png"
            if data[:3] == b"\xff\xd8\xff":
                ext = ".jpg"
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                ext = ".webp"
                try:
                    import io as _io
                    from PIL import Image as _PILImage
                    _buf = _io.BytesIO()
                    _PILImage.open(_io.BytesIO(data)).convert("RGB").save(_buf, format="PNG")
                    raw_for_view = _buf.getvalue()
                    ext = ".png"
                except Exception:
                    pass
            tmp_file: Path | None = self._thumb_cache_dir / f"t_{os.getpid()}_{self._seq_counter}_{abs(hash((key, len(data)))) % 999999}{ext}"
            try:
                tmp_file.write_bytes(raw_for_view)
            except OSError:
                tmp_file = None
            dpi = get_dpi_scale(self.gal_canvas)
            tw = int(max(175.0, 185.0 * dpi))
            th = int(max(220.0, 260.0 * dpi))

            ppm = decode_image_thumb_ppm(raw_for_view, tw, th)
            if ppm is not None:
                thumb = tk.PhotoImage(data=ppm)
                if self.viewport._gdi_ok:
                    prev_img, prev_box = None, (0, 0)
                else:
                    box_w = max(240, self.preview_well.winfo_width() - 16)
                    box_h = max(220, self.preview_well.winfo_height() - 16)
                    p_ppm = decode_image_thumb_ppm(raw_for_view, box_w, box_h)
                    prev_img = tk.PhotoImage(data=p_ppm) if p_ppm else thumb
                    prev_box = (box_w, box_h)
            else:
                if tmp_file is None:
                    raise OSError("无法写入临时预览文件（系统盘可能空间不足）")
                full_img = tk.PhotoImage(file=str(tmp_file))
                g_scale = max(1, math.ceil(max(full_img.width() / float(tw), full_img.height() / float(th))))
                thumb = full_img.subsample(g_scale, g_scale) if g_scale > 1 else full_img
                if self.viewport._gdi_ok:
                    prev_img, prev_box = None, (0, 0)
                else:
                    prev_img, prev_box = self._scale_for_preview(full_img)
        except Exception as exc:
            self.lbl_placeholder.configure(image="", text=f"图片解码失败：{exc}")
            return

        item = {
            "data": raw_for_view,
            "path": tmp_file,
            "group": group or (Path(filename).stem if filename else "未命名"),
            "seed": str(seed) if seed != "" else "—",
            "filename": filename or (tmp_file.name if tmp_file is not None else f"preview_{self._seq_counter}{ext}"),
            "shared_paths": s_paths,
            "output_paths": o_paths,
            "raw_outputs": list(outputs or []),
            "thumb": thumb,
            "preview_img": prev_img,
            "preview_box": prev_box,
        }
        if prepend:
            self.items.insert(0, item)
        else:
            self.items.append(item)

        lim = self._limit()
        if len(self.items) > lim:
            dropped = self.items[lim:]
            self.items = self.items[:lim]
            for d in dropped:
                self._destroy_card_for(d)
                self._cleanup_cache_file(d)

        # Incrementally insert ONLY this 1 new card (existing cards stay untouched -> zero flash!)
        iid = id(item)
        self._reflow_gallery_grid(
            animate_ids={iid},
            live_ids={iid} if prepend else set(),
        )
        if prepend:
            self._show_item_large(item, animate=True)
        elif self._current_item is None:
            self._show_item_large(item, animate=True)

        self._update_header_title()

    def _get_preview_photo(self, item: dict) -> tk.PhotoImage | None:
        box_w = max(240, self.preview_well.winfo_width() - 16)
        box_h = max(220, self.preview_well.winfo_height() - 16)
        cached = item.get("preview_img")
        cbox = item.get("preview_box") or (0, 0)
        if cached is not None and abs(cbox[0] - box_w) <= 60 and abs(cbox[1] - box_h) <= 60:
            return cached
        try:
            src = item.get("path")
            if not (src and Path(src).is_file()):
                self.tmp_preview.write_bytes(item["data"])
                src = self.tmp_preview
            full_img = tk.PhotoImage(file=str(src))
            img, new_box = self._scale_for_preview(full_img)
            item["preview_img"] = img
            item["preview_box"] = new_box
            return img
        except Exception:
            return None

    def _show_item_large(self, item: dict, *, animate: bool = True) -> None:
        prev_item = self._current_item
        # Compute natural slide direction from gallery order
        direction = 0
        if prev_item is not None and prev_item is not item:
            try:
                old_i = self.items.index(prev_item)
                new_i = self.items.index(item)
                direction = 1 if new_i < old_i else -1
            except ValueError:
                direction = 0

        self._current_item = item
        tags = []
        if item.get("shared_paths"):
            tags.append("_Share_")
        if item.get("output_paths"):
            tags.append("output")
        tag_s = f"  ·  [{'+'.join(tags)}]" if tags else ""
        self.lbl_meta.configure(text=f"{item['group']}  ·  Seed: {item['seed']}{tag_s}")
        self._highlight_active_card()

        if not self.is_preview_enabled():
            return

        # Primary path: 120 FPS Native Win32 GDI+ iOS Spring Transition + Wheel Zoom Viewport
        if self.viewport._gdi_ok:
            self._cancel_preview_anim()
            self.lbl_placeholder.pack_forget()
            for sl in self._prev_slots:
                sl.place_forget()
            if not self.viewport.winfo_manager():
                self.viewport.pack(fill="both", expand=True)
            if self.viewport.show_image(id(item), item["data"], animate=animate, direction=direction):
                return
            self.viewport.pack_forget()

        # Fallback path (non-Windows or GDI+ unavailable)
        new_img = self._get_preview_photo(item)
        if new_img is None:
            self._reset_preview_empty("预览解码失败")
            return

        self._cancel_preview_anim()
        self.lbl_placeholder.pack_forget()

        old_slot = self._active_slot
        has_old = (self._prev_photos[old_slot] is not None and prev_item is not None and prev_item is not item)
        new_slot = 1 - old_slot if has_old else old_slot
        old_lbl = self._prev_slots[old_slot]
        new_lbl = self._prev_slots[new_slot]

        self._active_slot = new_slot
        self._prev_photos[new_slot] = new_img
        self._photo = new_img
        new_lbl.configure(image=new_img, bg=self.p["well"])

        if not animate:
            if has_old:
                old_lbl.place_forget()
            new_lbl.place(relx=0.5, rely=0.5, y=0, anchor="center")
            new_lbl.lift()
            make_image_widget_opaque(new_lbl, enable=self._is_acrylic(), fallback_bg=self.p["well"], initial_alpha=255)
            return

        # Apple Ease-Out Cubic GPU Crossfade + subtle vertical micro-glide (~220ms)
        start_y = 14
        exit_y = -8
        new_lbl.place(relx=0.5, rely=0.5, y=start_y, anchor="center")
        new_lbl.lift()
        make_image_widget_opaque(new_lbl, enable=True, fallback_bg=self.p["well"], initial_alpha=0)
        if has_old:
            old_lbl.place(relx=0.5, rely=0.5, y=0, anchor="center")
            make_image_widget_opaque(old_lbl, enable=True, fallback_bg=self.p["well"], initial_alpha=255)

        total_steps = 11
        interval_ms = 18
        step = [0]

        def animate_tick():
            if not new_lbl.winfo_exists():
                self._prev_anim_job = None
                return
            step[0] += 1
            t = min(1.0, step[0] / total_steps)
            ease = 1.0 - (1.0 - t) ** 3  # Ease-Out Cubic
            a_in = int(round(255 * ease))
            y_in = int(round(start_y * (1.0 - ease)))
            new_lbl.place_configure(y=y_in)
            set_widget_alpha(new_lbl, a_in, ensure_layered=True)
            if has_old and old_lbl.winfo_exists():
                a_out = int(round(255 * (1.0 - ease)))
                y_out = int(round(exit_y * ease))
                old_lbl.place_configure(y=y_out)
                set_widget_alpha(old_lbl, a_out, ensure_layered=True)

            if step[0] < total_steps:
                self._prev_anim_job = self.preview_well.after(interval_ms, animate_tick)
            else:
                self._prev_anim_job = None
                new_lbl.place_configure(y=0)
                if self._is_acrylic():
                    set_widget_alpha(new_lbl, 255)
                else:
                    make_image_widget_opaque(new_lbl, enable=False, fallback_bg=self.p["well"])
                if has_old and old_lbl.winfo_exists():
                    old_lbl.place_forget()
                    old_lbl.configure(image="")
                    self._prev_photos[old_slot] = None

        self._prev_anim_job = self.preview_well.after(interval_ms, animate_tick)

    # ================================================================ One-Click Delete (删龟图)
    def delete_current_image(self) -> None:
        if not self._current_item:
            self.on_log("当前没有可删除的预览图", "muted")
            return
        self.delete_item(self._current_item)

    def delete_item(self, item: dict) -> dict:
        """按设置规则一键删除指定图片（默认仅删 _Share_ 无词图，保留 output 原图），零闪烁更新画廊。"""
        del_shared, del_output = self.get_delete_options()
        if not del_shared and not del_output:
            self.on_log("⚠ 未勾选任何删除范围（请在左侧勾选「删 _Share_」或「同时删 output」），未删除本地文件", "warn")
            return {"deleted": [], "kept_output": True, "errors": ["未勾选删除范围"]}

        if (not item.get("shared_paths") and not item.get("output_paths")) and item.get("raw_outputs"):
            out_dir = self._resolve_output_dir()
            if out_dir is not None:
                cs, co = classify_output_paths(item["raw_outputs"], out_dir)
                item["shared_paths"] = cs
                item["output_paths"] = co

        if not item.get("shared_paths") and not item.get("output_paths"):
            out_dir = self._resolve_output_dir()
            fn = item.get("filename") or ""
            if out_dir is not None and fn:
                cand_s = out_dir / "_Share_" / fn
                cand_o = out_dir / fn
                if cand_s.is_file():
                    item["shared_paths"] = [cand_s]
                if cand_o.is_file():
                    item["output_paths"] = [cand_o]

        targets: list[tuple[str, Path]] = []
        if del_shared:
            for p in item.get("shared_paths") or []:
                targets.append(("_Share_", Path(p)))
        if del_output:
            for p in item.get("output_paths") or []:
                targets.append(("output", Path(p)))

        if not targets:
            if not del_output and item.get("output_paths"):
                self.on_log(
                    f"⚠ {item['group']} 没有对应的 _Share_ 副本；当前设置保留 output 原图，未删除磁盘文件",
                    "warn",
                )
            else:
                self.on_log(
                    f"⚠ 未在磁盘找到 {item['filename']} 的本地文件（可在「高级 → output 目录」指定 ComfyUI 输出路径）",
                    "warn",
                )
            return {"deleted": [], "kept_output": not del_output, "errors": ["未找到可删文件"]}

        deleted_labels: list[str] = []
        errors: list[str] = []
        methods: set[str] = set()
        for kind, path in targets:
            if not path.is_file():
                continue
            ok, msg = recycle_or_delete_file(path)
            if ok:
                deleted_labels.append(f"{kind}/{path.name}")
                methods.add(msg)
            else:
                errors.append(f"{path.name}: {msg}")

        was_current = (item is self._current_item)
        idx = self.items.index(item) if item in self.items else -1
        if idx >= 0:
            self.items.pop(idx)
        self._destroy_card_for(item)
        self._cleanup_cache_file(item)

        # Incrementally shift remaining cards without destroying/flashing them!
        self._reflow_gallery_grid()

        if was_current:
            if self.items:
                nxt = self.items[min(idx, len(self.items) - 1)]
                self._show_item_large(nxt, animate=True)
            else:
                self._reset_preview_empty()

        self._update_header_title()

        if deleted_labels:
            method_s = "/".join(sorted(methods))
            kept_note = "（已保留 output 原图）" if (not del_output and item.get("output_paths")) else ""
            self.on_log(f"✓ 已删除龟图（{method_s}）：{'、'.join(deleted_labels)}{kept_note}", "ok")
        elif errors:
            self.on_log(f"✗ 删除失败：{'；'.join(errors)}", "err")
        else:
            self.on_log(f"已从画廊移除 {item['group']}（磁盘文件已不存在）", "muted")

        return {"deleted": deleted_labels, "kept_output": not del_output, "errors": errors}

    # ================================================================ Seed / Open / Context Menu / History
    def _resolve_item_files(self, item: dict) -> tuple[list[Path], list[Path], Path | None]:
        """解析该图片在磁盘上真实存在的 (output 原图列表, _Share_ 副本列表, 临时缓存文件)。"""
        out_paths = [Path(p) for p in (item.get("output_paths") or []) if Path(p).is_file()]
        shr_paths = [Path(p) for p in (item.get("shared_paths") or []) if Path(p).is_file()]
        if not out_paths and not shr_paths and item.get("raw_outputs"):
            out_dir = self._cached_output_dir
            if out_dir is None:
                manual = (self.get_output_dir() or "").strip()
                if manual and Path(manual).is_dir():
                    out_dir = Path(manual)
                    self._cached_output_dir = out_dir
            if out_dir is None:
                try:
                    out_dir = self._resolve_output_dir(ComfyClient(self.get_server_url(), timeout=1.5), manual_dir="")
                except Exception:
                    out_dir = None
            if out_dir is not None:
                cs, co = classify_output_paths(item["raw_outputs"], out_dir)
                item["shared_paths"] = cs
                item["output_paths"] = co
                out_paths = [p for p in co if p.is_file()]
                shr_paths = [p for p in cs if p.is_file()]
        cache_p = Path(item["path"]) if item.get("path") and Path(item["path"]).is_file() else None
        return out_paths, shr_paths, cache_p

    def _open_item_file(self, item: dict, path: Path | None = None) -> None:
        target = path
        if target is None:
            o_paths, s_paths, cache_p = self._resolve_item_files(item)
            target = (o_paths[0] if o_paths else (s_paths[0] if s_paths else cache_p))
        if target and Path(target).is_file():
            try:
                os.startfile(str(target))  # noqa: S606
            except Exception as exc:
                self.on_log(f"打开图片失败：{exc}", "err")
        else:
            self.on_log("找不到本地图片文件", "warn")

    def _reveal_item_file(self, path: Path | None) -> None:
        if path is None:
            self.on_log("未找到该图片的本地文件位置", "warn")
            return
        ok, err = reveal_file_in_explorer(path)
        if ok:
            self.on_log(f"已在资源管理器中定位：{path.name}", "muted")
        else:
            self.on_log(f"打开文件位置失败：{err}", "err")

    def _copy_item_file(self, path: Path | None, label: str = "") -> None:
        if path is None:
            self.on_log("未找到可复制的本地图片文件", "warn")
            return
        ok, err = copy_files_to_clipboard([path])
        if ok:
            tag = f"（{label}）" if label else ""
            self.on_log(f"✓ 已复制文件到剪贴板{tag}：{path.name}（可直接 Ctrl+V 粘贴）", "ok")
        else:
            self.on_log(f"复制文件失败：{err}", "err")

    def _copy_item_path(self, path: Path | None) -> None:
        if path is None:
            return
        try:
            s = str(path.resolve())
            self.card.clipboard_clear()
            self.card.clipboard_append(s)
            self.on_log(f"已复制路径：{s}", "muted")
        except Exception:
            pass

    def _copy_item_seed(self, item: dict) -> None:
        s = str(item.get("seed") or "")
        if not s or s == "—":
            return
        try:
            self.card.clipboard_clear()
            self.card.clipboard_append(s)
            self.on_log(f"已复制 Seed：{s}", "muted")
        except Exception:
            pass

    def _show_context_menu(self, event, item: dict | None) -> str:
        """在「最新出图」或「画廊」卡片上弹出右键菜单（打开文件位置 / 复制文件 / 复制路径 / Seed / 删除）。"""
        if item is None:
            return "break"
        if self._ctx_menu is not None:
            try:
                self._ctx_menu.destroy()
            except Exception:
                pass
            self._ctx_menu = None

        p = self.p
        L = self.lang
        menu = tk.Menu(
            self.card,
            tearoff=0,
            bg=p["surface"],
            fg=p["fg"],
            activebackground=p["accent"],
            activeforeground=p["accent_fg"],
            disabledforeground=p["subtle"],
            bd=1,
            relief="flat",
            font=(UI_FONT, 9),
        )

        o_paths, s_paths, cache_p = self._resolve_item_files(item)
        orig_p = o_paths[0] if o_paths else None
        share_p = s_paths[0] if s_paths else None
        primary_p = orig_p or share_p or cache_p

        menu.add_command(
            label=tr(L, "ctx_open_img"),
            command=lambda x=item, tp=primary_p: self._open_item_file(x, tp),
            state="normal" if primary_p else "disabled",
        )
        if orig_p and share_p:
            menu.add_command(
                label=tr(L, "ctx_reveal_orig"),
                command=lambda tp=orig_p: self._reveal_item_file(tp),
            )
            menu.add_command(
                label=tr(L, "ctx_reveal_share"),
                command=lambda tp=share_p: self._reveal_item_file(tp),
            )
        else:
            menu.add_command(
                label=tr(L, "ctx_reveal"),
                command=lambda tp=primary_p: self._reveal_item_file(tp),
                state="normal" if primary_p else "disabled",
            )

        menu.add_separator()

        if orig_p and share_p:
            menu.add_command(
                label=tr(L, "ctx_copy_share_file"),
                command=lambda tp=share_p: self._copy_item_file(tp, "_Share_"),
            )
            menu.add_command(
                label=tr(L, "ctx_copy_orig_file"),
                command=lambda tp=orig_p: self._copy_item_file(tp, "output"),
            )
        else:
            menu.add_command(
                label=tr(L, "ctx_copy_file"),
                command=lambda tp=primary_p: self._copy_item_file(tp),
                state="normal" if primary_p else "disabled",
            )

        menu.add_command(
            label=tr(L, "ctx_copy_path"),
            command=lambda tp=primary_p: self._copy_item_path(tp),
            state="normal" if primary_p else "disabled",
        )
        has_seed = bool(item.get("seed")) and str(item.get("seed")) != "—"
        menu.add_command(
            label=tr(L, "ctx_copy_seed"),
            command=lambda x=item: self._copy_item_seed(x),
            state="normal" if has_seed else "disabled",
        )

        menu.add_separator()
        menu.add_command(
            label=tr(L, "ctx_delete"),
            command=lambda x=item: self.delete_item(x),
        )

        self._ctx_menu = menu
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass
        return "break"

    def _copy_current_seed(self) -> None:
        if not self._current_item:
            return
        self._copy_item_seed(self._current_item)

    def open_current_image(self) -> None:
        target = None
        if self._current_item:
            for p in (*(self._current_item.get("output_paths") or []),
                      *(self._current_item.get("shared_paths") or [])):
                if Path(p).is_file():
                    target = Path(p)
                    break
            if target is None and self._current_item.get("path") and Path(self._current_item["path"]).is_file():
                target = Path(self._current_item["path"])
        elif self.tmp_preview.is_file():
            target = self.tmp_preview
        if target:
            try:
                os.startfile(str(target))  # noqa: S606
            except Exception:
                pass

    def load_history_async(self, silent: bool = False) -> None:
        """后台从 ComfyUI /history 及运行日志.jsonl 拉取最新 N 张（默认 50）成图到画廊。"""
        if self._loading_hist:
            return
        self._loading_hist = True
        url = self.get_server_url()
        limit = self._limit()
        manual_out_dir = (self.get_output_dir() or "").strip()
        if not silent:
            self.on_log(f"正在从 ComfyUI 拉取最新 {limit} 张历史成图到画廊…", "muted")

        def work():
            loaded = 0
            try:
                client = ComfyClient(url, timeout=8)
                out_dir = self._resolve_output_dir(client, manual_dir=manual_out_dir)
                seen_keys: set[str] = set()
                candidates: list[tuple[str, str, str, str, list[Path], list[Path], list[dict]]] = []

                try:
                    hist = client.recent_history(max_items=max(limit * 2, 60))
                    for pid, entry in reversed(list(hist.items())):
                        if len(candidates) >= limit:
                            break
                        seed_found = ""
                        prompt_blob = (entry or {}).get("prompt")
                        nodes_dict = (
                            prompt_blob[2]
                            if isinstance(prompt_blob, list) and len(prompt_blob) > 2 and isinstance(prompt_blob[2], dict)
                            else {}
                        )
                        for nd in nodes_dict.values():
                            if isinstance(nd, dict) and isinstance(nd.get("inputs"), dict):
                                sv = nd["inputs"].get("seed")
                                if isinstance(sv, int) and sv > 0:
                                    seed_found = str(sv)
                                    break

                        all_outs: list[dict] = []
                        for node_out in ((entry or {}).get("outputs") or {}).values():
                            files = node_out.get("files") or []
                            for idx, im in enumerate(node_out.get("images") or []):
                                if im.get("filename") and im.get("type") == "output":
                                    rec = dict(im)
                                    if idx < len(files) and files[idx]:
                                        rec["full_path"] = str(files[idx])
                                    all_outs.append(rec)
                        if not all_outs:
                            continue

                        s_paths, o_paths = classify_output_paths(all_outs, out_dir)
                        view_rec = all_outs[0]
                        for rec in all_outs:
                            rfn = str(rec.get("filename") or "").lower()
                            if is_shared_entry(rfn, str(rec.get("subfolder") or ""), str(rec.get("full_path") or "")) and rfn.endswith((".png", ".jpg", ".jpeg")):
                                view_rec = rec
                                break
                        else:
                            for rec in all_outs:
                                if str(rec.get("filename") or "").lower().endswith((".png", ".jpg", ".jpeg")):
                                    view_rec = rec
                                    break
                        vfn = str(view_rec.get("filename") or "")
                        vsub = str(view_rec.get("subfolder") or "")
                        dedup_key = f"{pid}:{vfn}"
                        if dedup_key in seen_keys:
                            continue
                        seen_keys.add(dedup_key)
                        for rec in all_outs:
                            seen_keys.add(str(rec.get("filename") or ""))
                        candidates.append((vfn, vsub, Path(vfn).stem[:22], seed_found, s_paths, o_paths, all_outs))
                except ComfyError:
                    pass

                if len(candidates) < limit and self.log_file.is_file():
                    try:
                        lines = self.log_file.read_text(encoding="utf-8", errors="ignore").splitlines()
                        for line in reversed(lines[-(limit * 4):]):
                            if len(candidates) >= limit:
                                break
                            if not line.strip():
                                continue
                            row = json.loads(line)
                            if row.get("status") != "ok":
                                continue
                            imgs = row.get("images") or []
                            if not imgs:
                                continue
                            raw_outs = []
                            for pstr in imgs:
                                s = str(pstr).replace("\\", "/")
                                sub, fn = (s.rsplit("/", 1) if "/" in s else ("", s))
                                if fn:
                                    raw_outs.append({"filename": fn, "subfolder": sub, "type": "output"})
                            if not raw_outs:
                                continue
                            if any(r["filename"] in seen_keys for r in raw_outs):
                                continue
                            for r in raw_outs:
                                seen_keys.add(r["filename"])
                            s_paths, o_paths = classify_output_paths(raw_outs, out_dir)
                            vfn = raw_outs[0]["filename"]
                            vsub = raw_outs[0]["subfolder"]
                            candidates.append((
                                vfn, vsub, str(row.get("group") or Path(vfn).stem[:22]),
                                str(row.get("seed") or ""), s_paths, o_paths, raw_outs,
                            ))
                    except Exception:
                        pass

                for vfn, vsub, grp, sd, sp, op, raw_outs in candidates[:limit]:
                    try:
                        raw = client.view(vfn, vsub, "output")
                        self._hist_queue.put({
                            "kind": "item", "data": raw, "group": grp, "seed": sd,
                            "filename": vfn, "shared_paths": sp, "output_paths": op,
                            "outputs": raw_outs,
                        })
                        loaded += 1
                    except ComfyError:
                        continue
            finally:
                self._hist_queue.put({"kind": "done", "loaded": loaded, "limit": limit, "silent": silent})

        threading.Thread(target=work, daemon=True).start()

    def drain_history_queue(self) -> None:
        """在主线程事件轮询中平滑分批消化后台拉取到的画廊图片；动画/缩放/滚动期间自动让路保证 120 FPS 丝滑。"""
        if self.viewport._is_animating() or self._gal_scroller._job is not None:
            return
        processed = 0
        try:
            while processed < 2:
                ev = self._hist_queue.get_nowait()
                if ev["kind"] == "item":
                    self.add_image(
                        ev["data"],
                        group=ev["group"],
                        seed=ev["seed"],
                        filename=ev["filename"],
                        outputs=ev.get("outputs"),
                        shared_paths=ev.get("shared_paths"),
                        output_paths=ev.get("output_paths"),
                        prepend=False,
                        batch_mode=True,
                    )
                    processed += 1
                elif ev["kind"] == "done":
                    self._loading_hist = False
                    if not ev.get("silent"):
                        n = ev.get("loaded", 0)
                        lim = ev.get("limit", self._limit())
                        self.on_log(
                            f"画廊已载入最新 {n} 张历史成图（当前上限 {lim} 张）"
                            if n else "暂未在 ComfyUI 中找到可拉取的历史成图",
                            "ok" if n else "muted",
                        )
                    break
        except queue.Empty:
            pass
