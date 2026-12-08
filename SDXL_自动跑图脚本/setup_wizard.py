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
                 on_apply: Callable[[str, str], None]) -> None:
        self.parent = parent
        self.app_dir = app_dir
        self.p = palette
        self.dark = dark
        self.template_path = Path(template_path)
        self.on_apply = on_apply
        self.first_run = first_run
        self._report: DoctorReport | None = None
        self._q: queue.Queue[DoctorReport] = queue.Queue()
        self._closed = False
        self._after_ids: list[str] = []

        dlg = tk.Toplevel(parent)
        self.dlg = dlg
        dlg.title("首次配置向导 · ComfyUI 环境与节点体检" if first_run else "ComfyUI 环境与节点体检向导")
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
        ttk.Label(r_top, text="ComfyUI 连接配置 & 节点/模型完整性体检", style="Section.TLabel").pack(side="left")
        self.badge = StatusBadge(r_top, text="等待检测", state="idle", surface_key="surface", palette=palette)
        self.badge.pack(side="right")
        ttk.Label(
            hb,
            text="请输入你的本机 ComfyUI 接口地址（默认如 http://127.0.0.1:8188 或 http://127.0.0.1:10721），"
                 "系统将自动检测内置工作流所需的全部自定义节点、模型与 LoRA 是否完整。",
            style="CardSmall.TLabel", wraplength=690, justify="left",
        ).pack(fill="x", pady=(5, 0))

        # Step 1: Server URL Card
        c1 = GlassCard(wrap, title="① ComfyUI 本地接口地址", pad=(14, 10), radius=14, palette=palette)
        c1.pack(fill="x", pady=(0, 10))
        b1 = c1.body
        r1 = ttk.Frame(b1, style="Card.TFrame")
        r1.pack(fill="x")
        self.var_url = tk.StringVar(value=server_url or "http://127.0.0.1:8188")
        ent = ttk.Entry(r1, textvariable=self.var_url)
        ent.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ent.bind("<Return>", lambda _e: self.run_check())
        self.btn_check = GlassButton(r1, text="连接并体检", command=self.run_check,
                                     variant="accent", height=30, min_width=102, radius=10,
                                     font_size=9, bold=True, surface_key="surface", palette=palette)
        self.btn_check.pack(side="left")

        self.var_sync = tk.BooleanVar(value=True)
        AppleCheckbox(b1, self.var_sync, text="同步保存此 ComfyUI 地址到 SDXL 和 ANIMA 两套脚本",
                      palette=palette).pack(anchor="w", pady=(7, 0))

        # Step 2: Diagnostics Result Card
        c2 = GlassCard(wrap, title="② 工作流节点与模型体检报告",
                       subtitle=f"模板：{self.template_path.name}",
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
            text="提示：若有缺失节点/模型，点「打开 ComfyUI 网页端」后在界面顶部打开 Manager 安装缺失节点，再点「重新检测」。",
            style="CardSmall.TLabel", wraplength=690, justify="left",
        ).pack(anchor="w")

        # Step 3: Quick LoRA Selector
        c3 = GlassCard(wrap, title="③ 选择你的角色 LoRA（可选）",
                       subtitle="不选则沿用工作流模板默认设置",
                       pad=(14, 9), radius=14, palette=palette)
        c3.pack(fill="x", pady=(0, 10))
        r3 = ttk.Frame(c3.body, style="Card.TFrame")
        r3.pack(fill="x")
        ttk.Label(r3, text="角色 LoRA", style="Card.TLabel").pack(side="left")
        self.var_lora = tk.StringVar(value=current_lora or "（跟随模板默认）")
        self.cbo_lora = ttk.Combobox(r3, textvariable=self.var_lora, values=["（跟随模板默认）"])
        self.cbo_lora.pack(side="left", fill="x", expand=True, padx=(8, 0))

        # Bottom Action Bar
        foot = ttk.Frame(wrap)
        foot.pack(fill="x")
        GlassButton(foot, text="打开 ComfyUI 网页端", command=self._open_comfy_web,
                    variant="secondary", height=34, min_width=156, radius=10,
                    font_size=8, surface_key="bg", palette=palette).pack(side="left")
        GlassButton(foot, text="工作流目录", command=self._open_wf_dir,
                    variant="secondary", height=34, min_width=94, radius=10,
                    font_size=8, surface_key="bg", palette=palette).pack(side="left", padx=(6, 0))
        GlassButton(foot, text="复制清单", command=self._copy_report,
                    variant="secondary", height=34, min_width=82, radius=10,
                    font_size=8, surface_key="bg", palette=palette).pack(side="left", padx=(6, 0))

        GlassButton(foot, text="保存并进入主界面", command=self._on_finish,
                    variant="accent", height=34, min_width=144, radius=10,
                    font_size=9, bold=True, surface_key="bg", palette=palette).pack(side="right")
        GlassButton(foot, text="重新检测", command=self.run_check,
                    variant="secondary", height=34, min_width=82, radius=10,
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
        self.badge.set("正在体检…", "idle")
        self.btn_check.configure(state="disabled", text="检测中…")
        self._set_report_text(f"正在连接 {url} 并扫描工作流节点与模型，请稍候…")
        chosen_lora = self.var_lora.get().strip()
        if chosen_lora == "（跟随模板默认）":
            chosen_lora = ""

        def work():
            rep = diagnose_environment(url, self.template_path, override_lora=chosen_lora, timeout=8.0)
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
        self.btn_check.configure(state="normal", text="连接并体检")
        if not rep.server_ok:
            self.badge.set("未连接 ComfyUI", "error")
        elif rep.missing_nodes or rep.missing_models or rep.template_errors:
            n_miss = len(rep.missing_nodes) + len(rep.missing_models) + len(rep.template_errors)
            self.badge.set(f"缺少 {n_miss} 项依赖", "warn")
        elif rep.missing_loras:
            self.badge.set("需切换 LoRA", "warn")
        else:
            self.badge.set("环境全部就绪", "ok")

        self._set_report_text(format_doctor_report(rep))
        if rep.available_loras:
            vals = ["（跟随模板默认）"] + rep.available_loras
            self.cbo_lora.configure(values=vals)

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
        if lora == "（跟随模板默认）":
            lora = ""
        if self.var_sync.get():
            _sync_url_to_sibling(self.app_dir, url)
        try:
            self.on_apply(url, lora)
        finally:
            self.dlg.destroy()
