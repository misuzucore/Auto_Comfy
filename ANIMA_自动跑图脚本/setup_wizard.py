"""首次启动引导 & ComfyUI 节点/模型完整性诊断向导（纯标准库，面向 GitHub 发行版）。

支持：
1. 首次启动让用户输入本机 ComfyUI 接口地址（例如 http://127.0.0.1:10721），并同步到 SDXL / ANIMA；
2. 自动检测当前工作流所需的全部自定义节点、主模型、CLIP、VAE、超分、Ultralytics 检测器与 LoRA；
3. 若发现缺失，提供一键跳转浏览器打开 ComfyUI 网页端（Manager 安装缺失节点/模型）、打开工作流目录、复制清单；
4. 允许用户直接在向导内挑选自己的角色 LoRA。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import threading
import webbrowser
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from i18n import tr
from ui_theme import MONO_FONT, UI_FONT, apply_window_icon, apply_window_material
from ui_widgets import AppleCheckbox, GlassButton, GlassCard, StatusBadge
from workflow_doctor import DoctorReport, diagnose_environment, format_doctor_report


def _sync_url_to_sibling(app_dir: Path, server_url: str) -> None:
    """将用户输入的 ComfyUI 接口地址同步写入兄弟目录（SDXL ↔ ANIMA）的 config.json。"""
    parent = app_dir.parent
    for sibling_name in ("SDXL_自动跑图脚本", "ANIMA_自动跑图脚本"):
        sib = parent / sibling_name
        if not sib.is_dir() or sib.resolve() == app_dir.resolve():
            continue
        cfg_p = sib / "config.json"
        try:
            data = json.loads(cfg_p.read_text(encoding="utf-8")) if cfg_p.is_file() else {}
            if isinstance(data, dict):
                data["server_url"] = server_url
                data["setup_completed"] = True
                tmp = cfg_p.with_name(f"{cfg_p.name}.tmp.{os.getpid()}")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, cfg_p)
        except Exception:
            pass


class SetupWizardDialog:
    """Apple Frosted Glass 风格的首次启动引导与环境诊断窗口。"""

    def __init__(self, parent: tk.Tk, *, app_dir: Path, palette: dict[str, str],
                 dark: bool, server_url: str, template_path: str | Path,
                 current_lora: str, first_run: bool = False,
                 lang: str = "zh",
                 node_overrides: dict | None = None,
                 on_open_studio: Callable[[], None] | None = None,
                 on_apply: Callable[[str, str], None]) -> None:
        self.lang = "en" if lang == "en" else "zh"
        self.parent = parent
        self.app_dir = app_dir
        self.p = palette
        self.dark = dark
        self.template_path = Path(template_path)
        self.node_overrides = dict(node_overrides or {})
        self.on_open_studio = on_open_studio
        self.on_apply = on_apply
        self.first_run = first_run
        self._report: DoctorReport | None = None
        self._q: queue.Queue[DoctorReport] = queue.Queue()
        self._closed = False
        self._after_ids: list[str] = []
        self._default_lora_label = "(Use template default)" if self.lang == "en" else "（跟随模板默认）"

        dlg = tk.Toplevel(parent)
        self.dlg = dlg
        dlg.title(tr(self.lang, "wiz_win_title_first" if first_run else "wiz_win_title"))
        dlg.geometry("840x780")
        dlg.minsize(720, 680)
        dlg.configure(bg=palette["bg"])
        dlg.transient(parent)
        dlg.protocol("WM_DELETE_WINDOW", self._on_finish)
        apply_window_icon(dlg, app_dir)
        dlg.update_idletasks()
        use_acr = bool(dark and palette.get("bg") == "#000000")
        apply_window_material(dlg, dark, palette, acrylic=use_acr)
        self._after_ids.append(dlg.after(80, lambda: apply_window_material(dlg, dark, palette, acrylic=use_acr)))

        wrap = ttk.Frame(dlg, padding=14)
        wrap.pack(fill="both", expand=True)

        # Header Card
        head = GlassCard(wrap, pad=(14, 10), radius=14, palette=palette)
        head.pack(fill="x", pady=(0, 10))
        hb = head.body
        r_top = ttk.Frame(hb, style="Card.TFrame")
        r_top.pack(fill="x")
        ttk.Label(r_top, text=tr(self.lang, "wiz_hero_title"), style="Section.TLabel").pack(side="left")
        self.badge = StatusBadge(r_top, text=tr(self.lang, "wiz_badge_checking"), state="idle", surface_key="surface", palette=palette)
        self.badge.pack(side="right")
        ttk.Label(
            hb,
            text=tr(self.lang, "wiz_hero_desc"),
            style="CardSmall.TLabel", wraplength=690, justify="left",
        ).pack(fill="x", pady=(5, 0))

        # Step 1: Server URL Card
        c1 = GlassCard(wrap, title=tr(self.lang, "wiz_step1"), pad=(14, 10), radius=14, palette=palette)
        c1.pack(fill="x", pady=(0, 10))
        b1 = c1.body
        r1 = ttk.Frame(b1, style="Card.TFrame")
        r1.pack(fill="x")
        self.var_url = tk.StringVar(value=server_url or "http://127.0.0.1:8188")
        ent = ttk.Entry(r1, textvariable=self.var_url)
        ent.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ent.bind("<Return>", lambda _e: self.run_check())
        self.btn_check = GlassButton(r1, text=tr(self.lang, "wiz_btn_check"), command=self.run_check,
                                     variant="accent", height=30, min_width=108, radius=10,
                                     font_size=9, bold=True, surface_key="surface", palette=palette)
        self.btn_check.pack(side="left")

        self.var_sync = tk.BooleanVar(value=True)
        AppleCheckbox(b1, self.var_sync, text=tr(self.lang, "wiz_sync_both"),
                      palette=palette).pack(anchor="w", pady=(7, 0))

        # Step 2: Diagnostics Result Card
        c2 = GlassCard(wrap, title=tr(self.lang, "wiz_step2"),
                       subtitle=tr(self.lang, "wiz_tpl_sub", name=self.template_path.name),
                       pad=(14, 10), radius=14, palette=palette)
        c2.pack(fill="both", expand=True, pady=(0, 10))
        b2 = c2.body

        twrap = ttk.Frame(b2, style="Card.TFrame")
        twrap.pack(fill="both", expand=True)
        self.txt_report = tk.Text(
            twrap, height=8, wrap="word", font=(MONO_FONT, 9),
            bg=palette["well"], fg=palette["fg"], relief="flat", borderwidth=0,
            padx=10, pady=8, highlightthickness=1, highlightbackground=palette["border"],
            state="disabled",
        )
        sb = ttk.Scrollbar(twrap, orient="vertical", command=self.txt_report.yview)
        self.txt_report.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.txt_report.pack(side="left", fill="both", expand=True)
        self.txt_report.tag_configure("ok", foreground=palette["ok"])
        self.txt_report.tag_configure("err", foreground=palette["err"])
        self.txt_report.tag_configure("warn", foreground=palette["warn"])
        self.txt_report.tag_configure("head", foreground=palette["info"], font=(MONO_FONT, 9, "bold"))

        guide_row = ttk.Frame(b2, style="Card.TFrame")
        guide_row.pack(fill="x", pady=(8, 0))
        ttk.Label(
            guide_row,
            text=tr(self.lang, "wiz_hint_mgr"),
            style="CardSmall.TLabel", wraplength=690, justify="left",
        ).pack(anchor="w")

        # Step 3: Quick LoRA Selector
        c3 = GlassCard(wrap, title=tr(self.lang, "wiz_step3"),
                       subtitle=tr(self.lang, "wiz_step3_sub"),
                       pad=(14, 9), radius=14, palette=palette)
        c3.pack(fill="x", pady=(0, 10))
        r3 = ttk.Frame(c3.body, style="Card.TFrame")
        r3.pack(fill="x")
        ttk.Label(r3, text=tr(self.lang, "wiz_lbl_lora"), style="Card.TLabel").pack(side="left")
        self.var_lora = tk.StringVar(value=current_lora or self._default_lora_label)
        self.cbo_lora = ttk.Combobox(r3, textvariable=self.var_lora, values=[self._default_lora_label])
        self.cbo_lora.pack(side="left", fill="x", expand=True, padx=(8, 0))

        # Bottom Action Bar
        foot = ttk.Frame(wrap)
        foot.pack(fill="x")
        GlassButton(foot, text=tr(self.lang, "wiz_btn_web"), command=self._open_comfy_web,
                    variant="secondary", height=34, min_width=142, radius=10,
                    font_size=8, surface_key="bg", palette=palette).pack(side="left")
        if self.on_open_studio is not None:
            GlassButton(foot, text=tr(self.lang, "wiz_btn_models"), command=self._jump_to_studio,
                        variant="secondary", height=34, min_width=116, radius=10,
                        font_size=8, surface_key="bg", palette=palette).pack(side="left", padx=(6, 0))
        GlassButton(foot, text=tr(self.lang, "wiz_btn_dir"), command=self._open_wf_dir,
                    variant="secondary", height=34, min_width=94, radius=10,
                    font_size=8, surface_key="bg", palette=palette).pack(side="left", padx=(6, 0))
        GlassButton(foot, text=tr(self.lang, "wiz_btn_copy"), command=self._copy_report,
                    variant="secondary", height=34, min_width=86, radius=10,
                    font_size=8, surface_key="bg", palette=palette).pack(side="left", padx=(6, 0))

        GlassButton(foot, text=tr(self.lang, "wiz_btn_save_enter" if first_run else "wiz_btn_save_apply"),
                    command=self._on_finish,
                    variant="accent", height=34, min_width=144, radius=10,
                    font_size=9, bold=True, surface_key="bg", palette=palette).pack(side="right")
        GlassButton(foot, text=tr(self.lang, "wiz_btn_recheck"), command=self.run_check,
                    variant="secondary", height=34, min_width=84, radius=10,
                    font_size=8, surface_key="bg", palette=palette).pack(side="right", padx=(0, 6))

        self._after_ids.append(self.dlg.after(150, self._poll_queue))
        self._after_ids.append(self.dlg.after(220, self.run_check))

    def _set_report_text(self, text: str) -> None:
        self.txt_report.configure(state="normal")
        self.txt_report.delete("1.0", "end")
        for line in text.splitlines():
            tag = ""
            s = line.strip()
            if s.startswith("✓"):
                tag = "ok"
            elif s.startswith("✗"):
                tag = "err"
            elif s.startswith("⚠"):
                tag = "warn"
            elif s.startswith("【"):
                tag = "head"
            self.txt_report.insert("end", line + "\n", (tag,) if tag else ())
        self.txt_report.configure(state="disabled")

    def run_check(self) -> None:
        url = self.var_url.get().strip().rstrip("/")
        if not url:
            messagebox.showwarning("请输入地址", "请先输入 ComfyUI 本地接口地址（例如 http://127.0.0.1:8188）。",
                                   parent=self.dlg)
            return
        if not url.startswith(("http://", "https://")):
            url = "http://" + url
            self.var_url.set(url)
        self.badge.set(tr(self.lang, "wiz_badge_checking"), "idle")
        self.btn_check.configure(state="disabled", text=tr(self.lang, "wiz_badge_checking"))
        self._set_report_text(tr(self.lang, "wiz_scanning"))
        chosen_lora = self.var_lora.get().strip()
        if chosen_lora in ("（跟随模板默认）", "(Use template default)"):
            chosen_lora = ""

        def work():
            rep = diagnose_environment(url, self.template_path, override_lora=chosen_lora,
                                       timeout=8.0, node_overrides=self.node_overrides)
            self._q.put(rep)

        threading.Thread(target=work, daemon=True).start()

    def _poll_queue(self) -> None:
        if self._closed:
            return
        try:
            while True:
                rep = self._q.get_nowait()
                self._apply_report(rep)
        except queue.Empty:
            pass
        if not self._closed:
            self._after_ids.append(self.dlg.after(120, self._poll_queue))

    def _apply_report(self, rep: DoctorReport) -> None:
        self._report = rep
        self.btn_check.configure(state="normal", text=tr(self.lang, "wiz_btn_check"))
        if not rep.server_ok:
            self.badge.set(tr(self.lang, "wiz_badge_unreach"), "error")
        elif rep.missing_nodes or rep.missing_models or rep.invalid_params or rep.template_errors:
            n_miss = len(rep.missing_nodes) + len(rep.missing_models) + len(rep.invalid_params) + len(rep.template_errors)
            self.badge.set(tr(self.lang, "wiz_badge_miss", n=n_miss), "warn")
        elif rep.missing_loras:
            self.badge.set("LoRA?" if self.lang == "en" else "需切换 LoRA", "warn")
        else:
            self.badge.set(tr(self.lang, "wiz_badge_ok"), "ok")

        self._set_report_text(format_doctor_report(rep, lang=self.lang))
        if rep.available_loras:
            vals = [self._default_lora_label] + rep.available_loras
            self.cbo_lora.configure(values=vals)

    def _jump_to_studio(self) -> None:
        cb = self.on_open_studio
        self._on_finish()
        if cb is not None:
            try:
                self.parent.after(40, cb)
            except Exception:
                pass

    def _open_comfy_web(self) -> None:
        url = self.var_url.get().strip() or "http://127.0.0.1:8188"
        if not url.startswith(("http://", "https://")):
            url = "http://" + url
        try:
            webbrowser.open(url)
        except Exception as exc:
            messagebox.showerror("打开浏览器失败", str(exc), parent=self.dlg)

    def _open_wf_dir(self) -> None:
        try:
            os.startfile(str(self.app_dir))  # noqa: S606
        except Exception:
            pass

    def _copy_report(self) -> None:
        txt = format_doctor_report(self._report) if self._report else self.txt_report.get("1.0", "end-1c")
        if not txt.strip():
            return
        self.dlg.clipboard_clear()
        self.dlg.clipboard_append(txt)
        self.badge.set("已复制清单", "ok")

    def _on_finish(self) -> None:
        self._closed = True
        for tid in self._after_ids:
            try:
                self.dlg.after_cancel(tid)
            except Exception:
                pass
        self._after_ids.clear()
        url = self.var_url.get().strip().rstrip("/") or "http://127.0.0.1:8188"
        if not url.startswith(("http://", "https://")):
            url = "http://" + url
        lora = self.var_lora.get().strip()
        if lora in ("（跟随模板默认）", "(Use template default)"):
            lora = ""
        if self.var_sync.get():
            _sync_url_to_sibling(self.app_dir, url)
        try:
            self.on_apply(url, lora)
        finally:
            self.dlg.destroy()
