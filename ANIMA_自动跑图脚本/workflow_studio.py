"""工作流与模型中心（ComfyUI 网页可视化打开 + 参数双向同步 + 底模/节点检查与覆盖）。

纯 Python 标准库（tkinter / ttk / urllib / webbrowser），ANIMA 与 SDXL 通用，中英双语。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable
import webbrowser

from ios_anim import SmoothScrollController
from tag_engine import ComfyError
from tag_workflow import (
    DEFAULT_NODES,
    apply_lora,
    apply_node_overrides,
    apply_texts,
    effective_template,
    load_api_template,
)
from ui_theme import MONO_FONT, UI_FONT, apply_window_icon, apply_window_material, get_dpi_scale, get_work_area
from ui_widgets import GlassButton, GlassCard, SegmentedControl, StatusBadge, Tooltip
from workflow_doctor import DoctorReport, diagnose_environment, extract_input_choices
from workflow_sync import (
    SyncResult,
    api_to_comfy_ui_workflow,
    default_sync_workflow_name,
    export_local_ui_workflow,
    extract_workflow_sync_diff,
    fetch_comfy_workflow,
    inspect_all_nodes,
    list_comfy_workflows,
    push_comfy_workflow,
)


def _s(lang: str, zh: str, en: str) -> str:
    return en if lang == "en" else zh


class WorkflowStudioDialog:
    """Apple Frosted Glass 风格的工作流与模型同步窗口。"""

    def __init__(
        self,
        parent: tk.Tk,
        *,
        app_dir: Path,
        app_mode: str,
        palette: dict[str, str],
        dark: bool,
        server_url: str,
        template_path: str | Path,
        node_overrides: dict[str, dict[str, Any]] | None = None,
        current_texts: dict[str, str] | None = None,
        current_lora: str = "",
        current_lora_strength: float = 1.0,
        last_sync_workflow: str = "",
        lang: str = "zh",
        on_apply: Callable[[dict[str, dict[str, Any]], dict[str, str], str | None, float | None, str], None],
    ) -> None:
        self.parent = parent
        self.app_dir = app_dir
        self.app_mode = app_mode
        self.p = palette
        self.dark = dark
        self.lang = "en" if lang == "en" else "zh"
        self.server_url = (server_url or "http://127.0.0.1:8188").strip().rstrip("/")
        self.template_path = Path(template_path)
        self.on_apply = on_apply

        self._raw_tpl: dict[str, Any] = {}
        try:
            self._raw_tpl = load_api_template(self.template_path)
        except Exception:
            self._raw_tpl = {}

        self._draft_overrides: dict[str, dict[str, Any]] = {
            str(k): dict(v) for k, v in (node_overrides or {}).items() if isinstance(v, dict)
        }
        self._current_texts: dict[str, str] = dict(current_texts or {})
        self._synced_texts: dict[str, str] = {}
        self._current_lora = (current_lora or "").strip()
        self._current_lora_strength = float(current_lora_strength or 1.0)
        self._synced_lora: str | None = None
        self._synced_lora_strength: float | None = None
        self._default_wf_name = default_sync_workflow_name(app_mode, self.template_path)
        self._last_sync_wf = (last_sync_workflow or "").strip() or self._default_wf_name

        self._report: DoctorReport | None = None
        self._comfy_workflows: list[str] = []
        self._all_nodes: list[dict[str, Any]] = []
        self._selected_nid: str = ""
        self._q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._closed = False
        self._after_ids: list[str] = []
        self._model_vars: dict[tuple[str, str], tk.StringVar] = {}
        self._model_badges: dict[tuple[str, str], ttk.Label] = {}
        self._sampler_vars: dict[tuple[str, str], tuple[tk.StringVar, Any]] = {}
        self._detail_vars: dict[tuple[str, str], tuple[tk.Variable, Any]] = {}

        dlg = tk.Toplevel(parent)
        self.dlg = dlg
        dlg.title(_s(self.lang, "工作流与模型中心 · ComfyUI 同步", "Workflow & Model Studio · ComfyUI Sync"))
        scale = get_dpi_scale(parent)
        wa_l, wa_t, wa_w, wa_h = get_work_area(parent)
        w = min(int(wa_w * 0.88), max(920, int(round(980 * scale))))
        h = min(int(wa_h * 0.86), max(680, int(round(760 * scale))))
        x = wa_l + max(12, (wa_w - w) // 2)
        y = wa_t + max(12, (wa_h - h) // 2)
        dlg.geometry(f"{w}x{h}+{x}+{y}")
        dlg.minsize(min(w, max(820, int(round(780 * scale)))), min(h, max(580, int(round(580 * scale)))))
        dlg.configure(bg=palette["bg"])
        dlg.transient(parent)
        dlg.protocol("WM_DELETE_WINDOW", self._on_cancel)
        apply_window_icon(dlg, app_dir)
        dlg.update_idletasks()
        use_acr = bool(dark and palette.get("bg") == "#000000")
        apply_window_material(dlg, dark, palette, acrylic=use_acr)
        self._after_ids.append(dlg.after(80, lambda: apply_window_material(dlg, dark, palette, acrylic=use_acr)))

        self._build_ui()
        self._after_ids.append(dlg.after(100, self._poll_queue))
        self._after_ids.append(dlg.after(140, self.refresh_async))

    # ================================================================ Build UI
    def _build_ui(self) -> None:
        L = self.lang
        p = self.p
        wrap = ttk.Frame(self.dlg, padding=14)
        wrap.pack(fill="both", expand=True)

        # ---- Top Header Card ----
        head = GlassCard(wrap, pad=(14, 10), radius=14, palette=p)
        head.pack(fill="x", pady=(0, 8))
        r_top = ttk.Frame(head.body, style="Card.TFrame")
        r_top.pack(fill="x")
        ttk.Label(
            r_top,
            text=_s(L, "工作流与模型中心 · ComfyUI 同步", "Workflow & Model Studio · ComfyUI Sync"),
            style="Section.TLabel",
        ).pack(side="left")
        self.badge = StatusBadge(
            r_top,
            text=_s(L, "检测中…", "Checking…"),
            state="idle",
            surface_key="surface",
            palette=p,
        )
        self.badge.pack(side="right")

        self.lbl_sub = ttk.Label(
            head.body,
            text=_s(
                L,
                f"当前模板：{self.template_path.name}  ｜  ComfyUI：{self.server_url}  ｜  支持直接改选本机底模，或在 ComfyUI 网页端编辑保存后一键同步",
                f"Template: {self.template_path.name}  |  ComfyUI: {self.server_url}  |  Pick local models directly or edit visually in ComfyUI Web & sync back",
            ),
            style="CardSmall.TLabel",
            wraplength=920,
            justify="left",
        )
        self.lbl_sub.pack(fill="x", pady=(4, 0))

        # ---- ComfyUI Web Bridge Card ----
        bridge = GlassCard(
            wrap,
            title=_s(L, "ComfyUI 可视化操作界面与双向同步", "ComfyUI Visual Graph & Live Sync"),
            subtitle=_s(L, "在网页端调整底模/节点 → Ctrl+S 保存 → 回此同步", "Edit models/nodes in ComfyUI Web → Ctrl+S → Sync back"),
            pad=(14, 9),
            radius=14,
            palette=p,
        )
        bridge.pack(fill="x", pady=(0, 8))

        br1 = ttk.Frame(bridge.body, style="Card.TFrame")
        br1.pack(fill="x")

        self.btn_open_comfy = GlassButton(
            br1,
            text=_s(L, "↗ 在 ComfyUI 界面打开编辑", "↗ Open in ComfyUI Web"),
            command=self.on_open_in_comfyui,
            variant="accent",
            height=30,
            min_width=176,
            radius=10,
            font_size=8,
            bold=True,
            surface_key="surface",
            palette=p,
        )
        self.btn_open_comfy.pack(side="left", padx=(0, 10))
        Tooltip(
            self.btn_open_comfy,
            _s(
                L,
                "把当前工作流推送到 ComfyUI 工作流列表并打开网页端；修改底模/参数后按 Ctrl+S 保存，再点右侧「从 ComfyUI 同步」即可同步回 GUI",
                "Pushes the active workflow to ComfyUI's Workflows list and opens ComfyUI Web. Edit nodes, press Ctrl+S, then click 'Sync from ComfyUI'.",
            ),
        )

        ttk.Label(br1, text=_s(L, "同步工作流", "Workflow"), style="CardMuted.TLabel").pack(side="left")
        self.var_sync_wf = tk.StringVar(value=self._last_sync_wf)
        self.cbo_sync_wf = ttk.Combobox(br1, textvariable=self.var_sync_wf, values=[self._default_wf_name], width=16)
        self.cbo_sync_wf.pack(side="left", fill="x", expand=True, padx=(6, 8))
        self.cbo_sync_wf.bind("<MouseWheel>", lambda _e: "break")
        self.cbo_sync_wf.bind("<<ComboboxSelected>>", lambda _e: self.cbo_sync_wf.selection_clear())

        self.btn_sync_comfy = GlassButton(
            br1,
            text=_s(L, "↻ 从 ComfyUI 同步", "↻ Sync from ComfyUI"),
            command=self.on_sync_from_comfyui,
            variant="secondary",
            height=30,
            min_width=132,
            radius=10,
            font_size=8,
            surface_key="surface",
            palette=p,
        )
        self.btn_sync_comfy.pack(side="left", padx=(0, 6))

        self.btn_import_json = GlassButton(
            br1,
            text=_s(L, "导入 JSON", "Import JSON"),
            command=self.on_import_json,
            variant="secondary",
            height=30,
            min_width=86,
            radius=10,
            font_size=8,
            surface_key="surface",
            palette=p,
        )
        self.btn_import_json.pack(side="left")

        self.lbl_bridge_status = ttk.Label(
            bridge.body,
            text=_s(
                L,
                "可直接在下方改选本机模型，或推送至 ComfyUI 网页端修改并 Ctrl+S 保存后同步回本界面。",
                "Select local models below, or push to ComfyUI Web, edit & press Ctrl+S, then sync back here.",
            ),
            style="CardSmall.TLabel",
            wraplength=1160,
            justify="left",
        )
        self.lbl_bridge_status.pack(fill="x", pady=(6, 0))

        # ---- Segmented Tabs ----
        self.var_tab = tk.StringVar(value="models")
        self.seg_tab = SegmentedControl(
            wrap,
            self.var_tab,
            [
                (_s(L, "✦ 底模 / 模型与采样参数", "✦ Models & Core Params"), "models"),
                (_s(L, "⚙ 全部节点明细与参数", "⚙ All Nodes & Params"), "nodes"),
            ],
            command=self._switch_tab,
            surface_key="bg",
            height=32,
            font_size=9,
            palette=p,
        )
        self.seg_tab.pack(fill="x", pady=(0, 8))

        self.tab_host = ttk.Frame(wrap)
        self.tab_host.pack(fill="both", expand=True, pady=(0, 8))

        # Tab 1: Scrollable Models & Sampler form
        self.tab_models = ttk.Frame(self.tab_host)
        self._build_models_tab(self.tab_models)

        # Tab 2: All Nodes Treeview + Node Parameter Inspector
        self.tab_nodes = ttk.Frame(self.tab_host)
        self._build_nodes_tab(self.tab_nodes)

        self.tab_models.pack(fill="both", expand=True)

        # ---- Bottom Action Bar ----
        foot = ttk.Frame(wrap)
        foot.pack(fill="x")

        self.btn_automatch = GlassButton(
            foot,
            text=_s(L, "✦ 自动智能匹配模型", "✦ Auto-Match Models"),
            command=self.on_auto_match,
            variant="secondary",
            height=34,
            min_width=144,
            radius=10,
            font_size=8,
            surface_key="bg",
            palette=p,
        )
        self.btn_automatch.pack(side="left")

        GlassButton(
            foot,
            text=_s(L, "↺ 还原模板默认", "↺ Reset Defaults"),
            command=self.on_reset_defaults,
            variant="secondary",
            height=34,
            min_width=112,
            radius=10,
            font_size=8,
            surface_key="bg",
            palette=p,
        ).pack(side="left", padx=(6, 0))

        GlassButton(
            foot,
            text=_s(L, "写回模板 JSON", "Write to JSON"),
            command=self.on_write_back_template,
            variant="secondary",
            height=34,
            min_width=108,
            radius=10,
            font_size=8,
            surface_key="bg",
            palette=p,
        ).pack(side="left", padx=(6, 0))

        GlassButton(
            foot,
            text=_s(L, "✓ 保存并同步到 GUI", "✓ Save & Sync GUI"),
            command=self.on_save_and_close,
            variant="accent",
            height=34,
            min_width=156,
            radius=10,
            font_size=9,
            bold=True,
            surface_key="bg",
            palette=p,
        ).pack(side="right")

        GlassButton(
            foot,
            text=_s(L, "刷新", "Refresh"),
            command=self.refresh_async,
            variant="secondary",
            height=34,
            min_width=72,
            radius=10,
            font_size=8,
            surface_key="bg",
            palette=p,
        ).pack(side="right", padx=(0, 6))

    def _build_models_tab(self, parent: ttk.Frame) -> None:
        p = self.p
        c = tk.Canvas(parent, bg=p["bg"], highlightthickness=0, borderwidth=0)
        vsb = ttk.Scrollbar(parent, orient="vertical", command=c.yview)
        c.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        c.pack(side="left", fill="both", expand=True)
        self._m_canvas = c
        self._m_scroller = SmoothScrollController(c, step_px=110.0, responsiveness=16.5)

        self._m_inner = ttk.Frame(c, padding=(0, 0, 6, 4))
        self._m_win = c.create_window((0, 0), window=self._m_inner, anchor="nw")
        self._m_inner.bind("<Configure>", lambda _e: c.configure(scrollregion=c.bbox("all")))
        c.bind("<Configure>", lambda e: c.itemconfigure(self._m_win, width=max(200, e.width)))
        c.bind("<Enter>", lambda _e: self.dlg.bind_all("<MouseWheel>", self._on_models_wheel))
        c.bind("<Leave>", lambda _e: self.dlg.unbind_all("<MouseWheel>"))

        # Placeholder cards populated once report arrives
        self.card_models = GlassCard(
            self._m_inner,
            title=_s(self.lang, "模型加载节点（底模 / CLIP / VAE / 超分 / 检测器）", "Model Loader Nodes (Checkpoint / UNET / CLIP / VAE / Upscaler / Detectors)"),
            subtitle=_s(self.lang, "下拉列表实时读取自本地 ComfyUI", "Dropdowns populated live from your ComfyUI"),
            pad=(14, 10),
            radius=14,
            palette=p,
        )
        self.card_models.pack(fill="x", pady=(0, 8))

        self.card_sampler = GlassCard(
            self._m_inner,
            title=_s(self.lang, "基础采样器核心参数", "Primary Sampler Core Parameters"),
            subtitle=_s(self.lang, "修改后即时覆盖跑图参数，不破坏原始模板", "Overrides active run params without altering template file"),
            pad=(14, 10),
            radius=14,
            palette=p,
        )
        self.card_sampler.pack(fill="x", pady=(0, 4))

    def _build_nodes_tab(self, parent: ttk.Frame) -> None:
        L = self.lang
        p = self.p
        paned = ttk.PanedWindow(parent, orient="vertical")
        paned.pack(fill="both", expand=True)

        top_card = GlassCard(paned, title=_s(L, "工作流全部节点", "All Workflow Nodes"), pad=(10, 8), radius=14, palette=p)
        paned.add(top_card, weight=3)

        cols = ("id", "title", "type", "status", "summary")
        tree_wrap = ttk.Frame(top_card.body, style="Card.TFrame")
        tree_wrap.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", height=10)
        self.tree.heading("id", text="ID")
        self.tree.heading("title", text=_s(L, "节点标题", "Node Title"))
        self.tree.heading("type", text=_s(L, "节点类型", "Class Type"))
        self.tree.heading("status", text=_s(L, "状态", "Status"))
        self.tree.heading("summary", text=_s(L, "关键参数", "Key Parameters"))
        self.tree.column("id", width=52, anchor="center", stretch=False)
        self.tree.column("title", width=210, anchor="w")
        self.tree.column("type", width=190, anchor="w")
        self.tree.column("status", width=96, anchor="center", stretch=False)
        self.tree.column("summary", width=340, anchor="w")

        tv_sb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tv_sb.set)
        tv_sb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.tag_configure("err", foreground=p["err"])
        self.tree.tag_configure("ovr", foreground=p["info"])
        self.tree.tag_configure("ok", foreground=p["fg"])
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_tree_select())

        bot_card = GlassCard(
            paned,
            title=_s(L, "选中节点详细参数", "Selected Node Parameters"),
            subtitle=_s(L, "点击上方任意节点查看并修改其详细参数", "Click any node above to inspect or edit its parameters"),
            pad=(12, 8),
            radius=14,
            palette=p,
        )
        paned.add(bot_card, weight=2)
        self.bot_node_card = bot_card

        dc = tk.Canvas(bot_card.body, bg=p["surface"], highlightthickness=0, borderwidth=0, height=160)
        dsb = ttk.Scrollbar(bot_card.body, orient="vertical", command=dc.yview)
        dc.configure(yscrollcommand=dsb.set)
        dsb.pack(side="right", fill="y")
        dc.pack(side="left", fill="both", expand=True)
        self._d_canvas = dc
        self._d_inner = ttk.Frame(dc, style="Card.TFrame")
        self._d_win = dc.create_window((0, 0), window=self._d_inner, anchor="nw")
        self._d_inner.bind("<Configure>", lambda _e: dc.configure(scrollregion=dc.bbox("all")))
        dc.bind("<Configure>", lambda e: dc.itemconfigure(self._d_win, width=max(200, e.width)))

    def _on_models_wheel(self, event) -> None:
        if self._closed or self.var_tab.get() != "models":
            return
        try:
            rx = event.x_root - self._m_canvas.winfo_rootx()
            ry = event.y_root - self._m_canvas.winfo_rooty()
            if 0 <= rx <= self._m_canvas.winfo_width() and 0 <= ry <= self._m_canvas.winfo_height():
                self._m_scroller.on_wheel(event)
        except Exception:
            pass

    def _switch_tab(self, key: str) -> None:
        self.var_tab.set(key)
        self.tab_models.pack_forget()
        self.tab_nodes.pack_forget()
        if key == "nodes":
            self.tab_nodes.pack(fill="both", expand=True)
        else:
            self.tab_models.pack(fill="both", expand=True)

    # ================================================================ Async Load & Poll
    def refresh_async(self) -> None:
        if self._closed:
            return
        self.badge.set(_s(self.lang, "检测中…", "Checking…"), "idle")
        ov = copy.deepcopy(self._draft_overrides)

        def work():
            rep = diagnose_environment(
                self.server_url,
                self.template_path,
                override_lora=self._current_lora,
                timeout=8.0,
                node_overrides=ov,
            )
            wfs: list[str] = []
            if rep.server_ok:
                try:
                    wfs = list_comfy_workflows(self.server_url, timeout=6.0)
                except ComfyError:
                    wfs = []
            self._q.put({"kind": "loaded", "rep": rep, "wfs": wfs})

        threading.Thread(target=work, daemon=True).start()

    def _poll_queue(self) -> None:
        if self._closed:
            return
        try:
            while True:
                ev = self._q.get_nowait()
                self._handle_event(ev)
        except queue.Empty:
            pass
        if not self._closed:
            self._after_ids.append(self.dlg.after(100, self._poll_queue))

    def _handle_event(self, ev: dict[str, Any]) -> None:
        kind = ev.get("kind")
        if kind == "loaded":
            self._report = ev["rep"]
            self._comfy_workflows = ev.get("wfs") or []
            self._refresh_workflow_combo()
            self._render_all()
        elif kind == "pushed":
            wf_name = ev["wf_name"]
            local_path = ev.get("local_path")
            pushed_ok = ev.get("pushed_ok", False)
            if wf_name not in self._comfy_workflows:
                self._comfy_workflows = [wf_name] + self._comfy_workflows
            self._refresh_workflow_combo(select=wf_name)
            if pushed_ok:
                self.lbl_bridge_status.configure(
                    text=_s(
                        self.lang,
                        f"✓ 已推送「{wf_name}」至 ComfyUI 并打开浏览器！请在左侧「工作流/Workflows」点击打开、修改底模/参数后按 Ctrl+S 保存，回来点「从 ComfyUI 同步」。",
                        f"✓ Pushed '{wf_name}' to ComfyUI & opened browser! Open it in ComfyUI's Workflows sidebar, edit & press Ctrl+S, then click 'Sync from ComfyUI'.",
                    )
                )
            else:
                self.lbl_bridge_status.configure(
                    text=_s(
                        self.lang,
                        f"已打开 ComfyUI 网页端（本地备份：{local_path}，可直接拖入 ComfyUI 画布编辑后再同步）。",
                        f"Opened ComfyUI Web (local workflow saved at {local_path} — drag & drop onto ComfyUI canvas if needed).",
                    )
                )
            try:
                webbrowser.open(self.server_url)
            except Exception:
                pass
        elif kind == "synced":
            diff: SyncResult = ev["diff"]
            self._apply_sync_result(diff)
        elif kind == "err":
            self.lbl_bridge_status.configure(text=f"✗ {ev['msg']}")
            messagebox.showerror(_s(self.lang, "操作失败", "Action Failed"), ev["msg"], parent=self.dlg)

    def _refresh_workflow_combo(self, select: str | None = None) -> None:
        vals = list(self._comfy_workflows)
        if self._default_wf_name not in vals:
            vals.insert(0, self._default_wf_name)
        self.cbo_sync_wf.configure(values=vals)
        if select:
            self.var_sync_wf.set(select)
        elif self.var_sync_wf.get() not in vals:
            self.var_sync_wf.set(self._default_wf_name)

    # ================================================================ Render Views
    def _update_badge(self) -> None:
        rep = self._report
        if not rep:
            return
        if not rep.server_ok:
            self.badge.set(_s(self.lang, "未连接", "Offline"), "error")
            return
        # Re-evaluate live mismatches against current draft overrides
        mismatches = 0
        for mn in rep.model_nodes:
            cur = self._get_effective_val(mn["node_id"], mn["field"], mn["template_default"])
            ch = mn.get("choices") or []
            if ch and cur not in ch:
                mismatches += 1
        total_issues = mismatches + len(rep.missing_nodes) + len(rep.template_errors)
        if total_issues > 0:
            self.badge.set(
                _s(self.lang, f"{total_issues} 项待处理", f"{total_issues} Issue(s)"),
                "warn",
            )
        else:
            self.badge.set(_s(self.lang, "全部模型就绪", "All Models Ready"), "ok")

    def _get_effective_val(self, nid: str, field: str, default: Any = None) -> Any:
        ov = self._draft_overrides.get(str(nid)) or {}
        if field in ov:
            return ov[field]
        return (((self._raw_tpl.get(str(nid)) or {}).get("inputs") or {}).get(field, default))

    def _set_override_val(self, nid: str, field: str, new_val: Any) -> None:
        nid = str(nid)
        tpl_val = (((self._raw_tpl.get(nid) or {}).get("inputs") or {}).get(field))
        same = False
        if isinstance(tpl_val, bool) or isinstance(new_val, bool):
            same = (bool(tpl_val) is bool(new_val) and type(tpl_val) is type(new_val))
        elif isinstance(tpl_val, (int, float)) and isinstance(new_val, (int, float)):
            same = abs(float(tpl_val) - float(new_val)) < 1e-6
        else:
            same = (tpl_val == new_val)

        if same:
            if nid in self._draft_overrides:
                self._draft_overrides[nid].pop(field, None)
                if not self._draft_overrides[nid]:
                    self._draft_overrides.pop(nid, None)
        else:
            self._draft_overrides.setdefault(nid, {})[field] = new_val

    def _render_all(self) -> None:
        self._update_badge()
        self._render_models_form()
        self._render_sampler_form()
        self._render_nodes_tree()

    def _render_models_form(self) -> None:
        L = self.lang
        body = self.card_models.body
        for w in body.winfo_children():
            w.destroy()
        self._model_vars.clear()
        self._model_badges.clear()

        rep = self._report
        if not rep:
            return
        if not rep.server_ok:
            ttk.Label(
                body,
                text=_s(L, f"无法连接 ComfyUI（{rep.server_error}），请先启动 ComfyUI 后点「刷新」。",
                        f"Cannot reach ComfyUI ({rep.server_error}). Start ComfyUI and click Refresh."),
                style="Card.TLabel",
            ).pack(anchor="w")
            return

        if not rep.model_nodes:
            ttk.Label(body, text=_s(L, "当前工作流未检测到模型加载节点。", "No model loader nodes detected."),
                      style="CardMuted.TLabel").pack(anchor="w")
            return

        for idx, mn in enumerate(rep.model_nodes):
            nid = mn["node_id"]
            fld = mn["field"]
            choices = list(mn.get("choices") or [])
            cur_val = str(self._get_effective_val(nid, fld, mn["template_default"]) or "")
            is_ovr = (str(nid) in self._draft_overrides and fld in self._draft_overrides[str(nid)])
            exact_ok = (cur_val in choices) if choices else (mn["status"] == "ok")

            row = ttk.Frame(body, style="Card.TFrame")
            row.pack(fill="x", pady=(0 if idx == 0 else 7, 0))

            top_line = ttk.Frame(row, style="Card.TFrame")
            top_line.pack(fill="x")

            kind = mn["kind_en"] if L == "en" else mn["kind"]
            title_short = mn["title"]
            if len(title_short) > 34:
                title_short = title_short[:32] + "…"
            ttk.Label(
                top_line,
                text=f"#{nid} {kind}  ·  {title_short}",
                style="CardBold.TLabel",
            ).pack(side="left")

            st_lbl = ttk.Label(top_line, text="", style="CardSmall.TLabel")
            st_lbl.pack(side="right")
            self._model_badges[(nid, fld)] = st_lbl
            self._update_model_row_badge(nid, fld, cur_val, choices, is_ovr, mn["template_default"])

            ctrl_line = ttk.Frame(row, style="Card.TFrame")
            ctrl_line.pack(fill="x", pady=(3, 0))

            var = tk.StringVar(value=cur_val)
            self._model_vars[(nid, fld)] = var
            combo_vals = list(choices)
            if cur_val and cur_val not in combo_vals:
                combo_vals.insert(0, cur_val)
            cbo = ttk.Combobox(ctrl_line, textvariable=var, values=combo_vals)
            cbo.pack(side="left", fill="x", expand=True)

            def _on_pick(_e=None, _nid=nid, _fld=fld, _var=var, _ch=choices, _def=mn["template_default"], _cbo=cbo):
                val = _var.get().strip()
                try:
                    _cbo.selection_clear()
                except Exception:
                    pass
                self._set_override_val(_nid, _fld, val)
                ovr = (str(_nid) in self._draft_overrides and _fld in self._draft_overrides[str(_nid)])
                self._update_model_row_badge(_nid, _fld, val, _ch, ovr, _def)
                self._update_badge()
                self._render_nodes_tree()

            cbo.bind("<<ComboboxSelected>>", _on_pick)
            cbo.bind("<FocusOut>", _on_pick)
            cbo.bind("<Return>", _on_pick)
            # 防止在模型列表中滚轮滚动页面时误触发 Combobox 切换模型
            cbo.bind("<MouseWheel>", lambda e: (self._on_models_wheel(e), "break")[1])

            sug = mn.get("suggestion") or ""
            if (not exact_ok) and sug:
                def _apply_sug(_nid=nid, _fld=fld, _var=var, _sug=sug, _ch=choices, _def=mn["template_default"]):
                    _var.set(_sug)
                    self._set_override_val(_nid, _fld, _sug)
                    self._update_model_row_badge(_nid, _fld, _sug, _ch, True, _def)
                    self._update_badge()
                    self._render_nodes_tree()

                short_sug = Path(sug).name
                if len(short_sug) > 22:
                    short_sug = short_sug[:20] + "…"
                GlassButton(
                    ctrl_line,
                    text=_s(L, f"改用 {short_sug}", f"Use {short_sug}"),
                    command=_apply_sug,
                    variant="accent",
                    height=24,
                    min_width=112,
                    radius=8,
                    font_size=8,
                    surface_key="surface",
                    palette=self.p,
                ).pack(side="left", padx=(6, 0))

    def _update_model_row_badge(self, nid: str, fld: str, cur_val: str, choices: list[str],
                                is_ovr: bool, tpl_def: str) -> None:
        lbl = self._model_badges.get((nid, fld))
        if lbl is None:
            return
        L = self.lang
        if not choices:
            lbl.configure(text=_s(L, "未读取到列表", "No list"), foreground=self.p["muted"])
        elif cur_val in choices:
            if is_ovr:
                lbl.configure(text=_s(L, "★ 已改选 · 匹配", "★ Overridden · OK"), foreground=self.p["info"])
            else:
                lbl.configure(text=_s(L, "✓ 精确匹配", "✓ Exact Match"), foreground=self.p["ok"])
        else:
            lbl.configure(text=_s(L, "✗ 本地未找到此名称（请下拉重选）", "✗ Not in ComfyUI (pick from list)"),
                          foreground=self.p["err"])

    def _render_sampler_form(self) -> None:
        L = self.lang
        body = self.card_sampler.body
        for w in body.winfo_children():
            w.destroy()
        self._sampler_vars.clear()

        if not self._raw_tpl:
            return
        oi = self._report.object_info if self._report else {}

        # Primary KSampler (#5 in SDXL, #42 in ANIMA, or first KSampler)
        ks_id = None
        for cand in ("5", "42"):
            if cand in self._raw_tpl and (self._raw_tpl[cand].get("class_type") == "KSampler"):
                ks_id = cand
                break
        if ks_id is None:
            for nid, node in self._raw_tpl.items():
                if isinstance(node, dict) and node.get("class_type") == "KSampler":
                    ks_id = str(nid)
                    break

        if ks_id is None:
            ttk.Label(body, text=_s(L, "未检测到标准 KSampler 节点。", "No KSampler node found."),
                      style="CardMuted.TLabel").pack(anchor="w")
            return

        ks_node = self._raw_tpl[ks_id]
        ks_title = (ks_node.get("_meta") or {}).get("title") or f"KSampler #{ks_id}"
        ttk.Label(body, text=f"#{ks_id}  {ks_title}", style="CardBold.TLabel").pack(anchor="w", pady=(0, 6))

        grid = ttk.Frame(body, style="Card.TFrame")
        grid.pack(fill="x")
        for col in range(6):
            grid.columnconfigure(col, weight=1 if col % 2 == 1 else 0)

        fields = [
            ("steps", _s(L, "采样步数 (steps)", "Steps"), int, None),
            ("cfg", "CFG", float, None),
            ("denoise", _s(L, "重绘幅度 (denoise)", "Denoise"), float, None),
            ("sampler_name", _s(L, "采样器 (sampler)", "Sampler"), str,
             extract_input_choices(oi, "KSampler", "sampler_name") if oi else None),
            ("scheduler", _s(L, "调度器 (scheduler)", "Scheduler"), str,
             extract_input_choices(oi, "KSampler", "scheduler") if oi else None),
        ]
        for idx, (fk, label, typ, choices) in enumerate(fields):
            r, c_pair = divmod(idx, 3)
            col = c_pair * 2
            ttk.Label(grid, text=label, style="CardMuted.TLabel").grid(row=r, column=col, sticky="w", padx=(0 if col == 0 else 12, 6), pady=4)
            cur = self._get_effective_val(ks_id, fk, (ks_node.get("inputs") or {}).get(fk, ""))
            var = tk.StringVar(value=str(cur))
            self._sampler_vars[(ks_id, fk)] = (var, typ)

            def _commit(_e=None, _nid=ks_id, _fk=fk, _var=var, _typ=typ):
                raw = _var.get().strip()
                if not raw:
                    return
                try:
                    val = _typ(float(raw)) if _typ is int else _typ(raw)
                except ValueError:
                    return
                self._set_override_val(_nid, _fk, val)
                self._render_nodes_tree()

            if choices:
                w = ttk.Combobox(grid, textvariable=var, values=choices, state="readonly", width=18)
                w.bind("<<ComboboxSelected>>", lambda e, _fn=_commit, _w=w: (_w.selection_clear(), _fn(e)))
                w.bind("<MouseWheel>", lambda e: (self._on_models_wheel(e), "break")[1])
            else:
                w = ttk.Entry(grid, textvariable=var, width=10)
                w.bind("<FocusOut>", _commit)
                w.bind("<Return>", _commit)
            w.grid(row=r, column=col + 1, sticky="we", pady=4)

    def _render_nodes_tree(self) -> None:
        if not self._raw_tpl:
            return
        oi = self._report.object_info if self._report else {}
        self._all_nodes = inspect_all_nodes(self._raw_tpl, self._draft_overrides, oi)
        prev_sel = self._selected_nid
        self.tree.delete(*self.tree.get_children())
        L = self.lang
        for row in self._all_nodes:
            nid = row["node_id"]
            st = row["status"]
            if st == "missing_node":
                st_txt, tag = _s(L, "✗ 缺节点", "✗ Missing"), "err"
            elif st == "mismatch":
                st_txt, tag = _s(L, "✗ 名称不符", "✗ Mismatch"), "err"
            elif row["overridden"]:
                st_txt, tag = _s(L, "★ 已覆盖", "★ Custom"), "ovr"
            else:
                st_txt, tag = _s(L, "✓ 正常", "✓ OK"), "ok"
            self.tree.insert("", "end", iid=nid, values=(nid, row["title"], row["class_type"], st_txt, row["summary"]), tags=(tag,))
        if prev_sel and self.tree.exists(prev_sel):
            self.tree.selection_set(prev_sel)
            self._render_node_detail(prev_sel)

    def _on_tree_select(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        self._selected_nid = str(sel[0])
        self._render_node_detail(self._selected_nid)

    def _render_node_detail(self, nid: str) -> None:
        L = self.lang
        for w in self._d_inner.winfo_children():
            w.destroy()
        self._detail_vars.clear()

        row = next((r for r in self._all_nodes if r["node_id"] == nid), None)
        if not row:
            return
        self.bot_node_card.set_header(
            f"#{nid} {row['title']}",
            f"{row['class_type']}  ·  {len(row['params'])} {_s(L, '项参数', 'params')}",
        )
        if not row["params"]:
            ttk.Label(self._d_inner, text=_s(L, "此节点没有可编辑的标量参数（全部为上游连线）。",
                                             "No editable scalar parameters on this node."),
                      style="CardMuted.TLabel").pack(anchor="w", pady=6)
            return

        self._d_inner.columnconfigure(1, weight=1)
        for idx, pm in enumerate(row["params"]):
            fk = pm["field"]
            val = pm["value"]
            choices = pm.get("choices")
            valid = pm.get("valid", True)
            ttk.Label(self._d_inner, text=fk, style="CardMuted.TLabel").grid(row=idx, column=0, sticky="w", padx=(0, 10), pady=3)

            def _apply_scalar(_nid=nid, _fk=fk, _orig=pm["template_default"]):
                pair = self._detail_vars.get((_nid, _fk))
                if not pair:
                    return
                v_obj, orig_t = pair
                raw = v_obj.get()
                if isinstance(orig_t, bool):
                    nv = bool(raw)
                elif isinstance(orig_t, int):
                    try:
                        nv = int(round(float(str(raw).strip())))
                    except ValueError:
                        return
                elif isinstance(orig_t, float):
                    try:
                        nv = float(str(raw).strip())
                    except ValueError:
                        return
                else:
                    nv = str(raw)
                self._set_override_val(_nid, _fk, nv)
                self._update_badge()
                self._render_models_form()
                self._render_sampler_form()
                self._render_nodes_tree()

            if isinstance(val, bool):
                bv = tk.BooleanVar(value=val)
                self._detail_vars[(nid, fk)] = (bv, val)
                ttk.Checkbutton(self._d_inner, variable=bv, text=str(val), command=_apply_scalar).grid(row=idx, column=1, sticky="w", pady=3)
            elif choices is not None:
                sv = tk.StringVar(value=str(val))
                self._detail_vars[(nid, fk)] = (sv, val)
                cvals = list(choices)
                if str(val) not in cvals:
                    cvals.insert(0, str(val))
                cb = ttk.Combobox(self._d_inner, textvariable=sv, values=cvals)
                cb.grid(row=idx, column=1, sticky="we", pady=3)
                cb.bind("<<ComboboxSelected>>", lambda _e, fn=_apply_scalar, _cb=cb: (_cb.selection_clear(), fn()))
                cb.bind("<Return>", lambda _e, fn=_apply_scalar: fn())
                cb.bind("<FocusOut>", lambda _e, fn=_apply_scalar: fn())
                cb.bind("<MouseWheel>", lambda _e: "break")
            else:
                sv = tk.StringVar(value=str(val))
                self._detail_vars[(nid, fk)] = (sv, val)
                ent = ttk.Entry(self._d_inner, textvariable=sv)
                ent.grid(row=idx, column=1, sticky="we", pady=3)
                ent.bind("<Return>", lambda _e, fn=_apply_scalar: fn())
                ent.bind("<FocusOut>", lambda _e, fn=_apply_scalar: fn())

            st_txt = "✓" if valid else _s(L, "✗ 不匹配", "✗ Invalid")
            st_col = self.p["ok"] if valid else self.p["err"]
            ttk.Label(self._d_inner, text=st_txt, style="CardSmall.TLabel", foreground=st_col).grid(row=idx, column=2, padx=(8, 0))

    # ================================================================ Actions
    def _build_effective_api_snapshot(self) -> dict[str, Any]:
        api = effective_template(self._raw_tpl, self._draft_overrides)
        if self._current_texts:
            apply_texts(api, self._current_texts)
        if self._current_lora:
            apply_lora(api, name=self._current_lora, strength=self._current_lora_strength, only=True)
        return api

    def on_open_in_comfyui(self) -> None:
        if not self._raw_tpl:
            messagebox.showerror(_s(self.lang, "错误", "Error"),
                                 _s(self.lang, "当前模板未能加载。", "Active template not loaded."),
                                 parent=self.dlg)
            return
        self.lbl_bridge_status.configure(
            text=_s(self.lang, "正在将当前工作流转换并推送至 ComfyUI 网页端…",
                    "Converting and pushing current workflow to ComfyUI Web…")
        )
        api_snap = self._build_effective_api_snapshot()
        oi = copy.deepcopy(self._report.object_info) if (self._report and self._report.object_info) else {}
        wf_name = self._default_wf_name
        title = "SDXL" if self.app_mode == "sdxl" else ("ANIMA Turbo" if "turbo" in self.template_path.stem.lower() else "ANIMA")

        def work():
            try:
                ui_graph = api_to_comfy_ui_workflow(api_snap, oi, title=title)
                local_p = export_local_ui_workflow(wf_name, ui_graph)
                pushed_ok = False
                try:
                    push_comfy_workflow(self.server_url, wf_name, ui_graph, timeout=8.0)
                    pushed_ok = True
                except ComfyError:
                    pushed_ok = False
                self._q.put({"kind": "pushed", "wf_name": wf_name, "local_path": str(local_p), "pushed_ok": pushed_ok})
            except Exception as exc:  # noqa: BLE001
                self._q.put({"kind": "err", "msg": str(exc)})

        threading.Thread(target=work, daemon=True).start()

    def on_sync_from_comfyui(self) -> None:
        wf_name = self.var_sync_wf.get().strip()
        if not wf_name:
            messagebox.showwarning(_s(self.lang, "请选择工作流", "Select Workflow"),
                                   _s(self.lang, "请先选择要从 ComfyUI 同步的工作流名称。", "Select a ComfyUI workflow to sync."),
                                   parent=self.dlg)
            return
        self.lbl_bridge_status.configure(
            text=_s(self.lang, f"正在从 ComfyUI 读取「{wf_name}」并比对参数…",
                    f"Fetching '{wf_name}' from ComfyUI and diffing parameters…")
        )
        oi = copy.deepcopy(self._report.object_info) if (self._report and self._report.object_info) else {}
        cur_ov = copy.deepcopy(self._draft_overrides)

        def work():
            try:
                src = fetch_comfy_workflow(self.server_url, wf_name, timeout=8.0)
                diff = extract_workflow_sync_diff(
                    src,
                    self._raw_tpl,
                    oi,
                    current_overrides=cur_ov,
                    nodes_map=DEFAULT_NODES,
                    source_label=wf_name,
                )
                self._q.put({"kind": "synced", "diff": diff})
            except Exception as exc:  # noqa: BLE001
                self._q.put({"kind": "err", "msg": str(exc)})

        threading.Thread(target=work, daemon=True).start()

    def on_import_json(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.dlg,
            title=_s(self.lang, "选择 ComfyUI 工作流 JSON（界面版或 API 版均可）", "Select ComfyUI Workflow JSON (UI or API format)"),
            filetypes=[("JSON", "*.json"), (_s(self.lang, "所有文件", "All Files"), "*.*")],
        )
        if not path:
            return
        try:
            src = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            oi = self._report.object_info if (self._report and self._report.object_info) else {}
            diff = extract_workflow_sync_diff(
                src,
                self._raw_tpl,
                oi,
                current_overrides=self._draft_overrides,
                nodes_map=DEFAULT_NODES,
                source_label=Path(path).name,
            )
            self._apply_sync_result(diff)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(_s(self.lang, "导入失败", "Import Failed"), str(exc), parent=self.dlg)

    def _apply_sync_result(self, diff: SyncResult) -> None:
        L = self.lang
        self._draft_overrides = {str(k): dict(v) for k, v in diff.node_overrides.items() if isinstance(v, dict)}
        if diff.texts:
            self._synced_texts.update(diff.texts)
            self._current_texts.update(diff.texts)
        if diff.lora_name:
            self._synced_lora = diff.lora_name
            self._synced_lora_strength = diff.lora_strength
            self._current_lora = diff.lora_name
            if diff.lora_strength is not None:
                self._current_lora_strength = diff.lora_strength

        self._render_all()
        if diff.changes:
            preview = "；".join(
                f"#{c.node_id} {c.field} → {str(c.new_val)[:28]}"
                for c in diff.changes[:5]
            )
            more = f" (+{len(diff.changes) - 5})" if len(diff.changes) > 5 else ""
            self.lbl_bridge_status.configure(
                text=_s(
                    L,
                    f"✓ 已从「{diff.source_label}」同步 {len(diff.changes)} 项变更：{preview}{more}（点右下角「保存并同步到 GUI」生效）",
                    f"✓ Synced {len(diff.changes)} change(s) from '{diff.source_label}': {preview}{more} (click 'Save & Sync GUI' to apply)",
                )
            )
        else:
            self.lbl_bridge_status.configure(
                text=_s(
                    L,
                    f"✓ 已检查「{diff.source_label}」（匹配 {diff.matched_nodes} 个节点），与当前设置完全一致，无需变更。",
                    f"✓ Checked '{diff.source_label}' ({diff.matched_nodes} nodes matched) — already up to date.",
                )
            )

    def on_auto_match(self) -> None:
        rep = self._report
        if not rep or not rep.server_ok:
            return
        fixed = 0
        for mn in rep.model_nodes:
            nid, fld = mn["node_id"], mn["field"]
            cur = str(self._get_effective_val(nid, fld, mn["template_default"]) or "")
            ch = mn.get("choices") or []
            if ch and cur not in ch:
                sug = mn.get("suggestion") or ""
                if sug and sug in ch:
                    self._set_override_val(nid, fld, sug)
                    fixed += 1
        self._render_all()
        if fixed:
            self.lbl_bridge_status.configure(
                text=_s(
                    self.lang,
                    f"✨ 已自动匹配修复 {fixed} 项本地模型文件名！请核对后点右下角「保存并同步到 GUI」。",
                    f"✨ Auto-matched {fixed} local model filename(s)! Review and click 'Save & Sync GUI'.",
                )
            )
        else:
            self.lbl_bridge_status.configure(
                text=_s(
                    self.lang,
                    "当前所有模型均已匹配（或未找到可自动匹配的相近文件名，请直接下拉手动选择）。",
                    "All models already match (or no close fuzzy match found — please pick manually from dropdowns).",
                )
            )

    def on_reset_defaults(self) -> None:
        self._draft_overrides.clear()
        self._synced_texts.clear()
        self._synced_lora = None
        self._synced_lora_strength = None
        self._render_all()
        self.lbl_bridge_status.configure(
            text=_s(self.lang, "已还原为模板默认模型与参数（点「保存并同步到 GUI」确认）。",
                    "Reset to template defaults (click 'Save & Sync GUI' to confirm).")
        )

    def on_write_back_template(self) -> None:
        if not self.template_path.is_file():
            return
        if not self._draft_overrides:
            messagebox.showinfo(_s(self.lang, "写回模板", "Write Template"),
                                _s(self.lang, "当前没有需要写回的参数变更。", "No overrides to write back."),
                                parent=self.dlg)
            return
        if not messagebox.askyesno(
            _s(self.lang, "写回模板 JSON", "Write to Template JSON"),
            _s(
                self.lang,
                f"将当前已修改的模型与节点参数永久写入：\n{self.template_path}\n\n继续？",
                f"Permanently write current model & node parameter overrides into:\n{self.template_path}\n\nContinue?",
            ),
            parent=self.dlg,
        ):
            return
        try:
            tpl = load_api_template(self.template_path)
            apply_node_overrides(tpl, self._draft_overrides)
            self.template_path.write_text(json.dumps(tpl, ensure_ascii=False, indent=1), encoding="utf-8")
            self._raw_tpl = tpl
            self._draft_overrides.clear()
            self.lbl_bridge_status.configure(
                text=_s(self.lang, f"✓ 已永久写回模板：{self.template_path.name}",
                        f"✓ Written permanently to {self.template_path.name}")
            )
            self.refresh_async()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(_s(self.lang, "写回失败", "Write Failed"), str(exc), parent=self.dlg)

    def _cleanup(self) -> None:
        self._closed = True
        for tid in self._after_ids:
            try:
                self.dlg.after_cancel(tid)
            except Exception:
                pass
        self._after_ids.clear()
        try:
            self.dlg.unbind_all("<MouseWheel>")
        except Exception:
            pass

    def _on_cancel(self) -> None:
        self._cleanup()
        self.dlg.destroy()

    def on_save_and_close(self) -> None:
        # Flush any in-progress typed sampler fields
        for (nid, fk), (var, typ) in self._sampler_vars.items():
            raw = var.get().strip()
            if not raw:
                continue
            try:
                val = typ(float(raw)) if typ is int else typ(raw)
                self._set_override_val(nid, fk, val)
            except ValueError:
                pass
        ov_out = {str(k): dict(v) for k, v in self._draft_overrides.items() if v}
        texts_out = dict(self._synced_texts)
        lora_out = self._synced_lora
        lora_str = self._synced_lora_strength
        wf_name = self.var_sync_wf.get().strip()
        self._cleanup()
        try:
            self.on_apply(ov_out, texts_out, lora_out, lora_str, wf_name)
        finally:
            self.dlg.destroy()
