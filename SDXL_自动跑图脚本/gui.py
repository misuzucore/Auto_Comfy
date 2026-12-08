"""中文桌面界面；所有网络和批量任务均在后台线程中执行。"""
from __future__ import annotations

import base64
from io import BytesIO
import os
from pathlib import Path
import queue
import struct
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from catalog import load_catalog, select_groups
from engine import (
    BatchConfig,
    BatchRunner,
    DEFAULT_DICTIONARY,
    DEFAULT_WORKFLOW,
    load_config,
    save_config,
)


class BatchApp:
    """主线程只更新界面，后台线程通过事件队列报告进度。"""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("ComfyUI 普通 TAG 批量跑图")
        self.root.geometry("1280x900")
        self.root.minsize(1040, 740)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.events: queue.Queue[dict] = queue.Queue()
        self.runner: BatchRunner | None = None
        self.worker: threading.Thread | None = None
        self.running = False
        self.paused = False
        self.latest_preview: dict | None = None
        self.photo = None
        self.last_run_dir: str | None = None
        self.controls: list[tuple[tk.Widget, str]] = []
        self.prompt_widgets: dict[str, tk.Text] = {}
        self.vars: dict[str, tk.Variable] = {}
        self.catalog_stats_text = tk.StringVar(value="尚未载入词典")
        self.status_text = tk.StringVar(value="就绪：请先启动 ComfyUI")
        self.progress_text = tk.StringVar(value="未开始")
        self.image_text = tk.StringVar(value="图片预览默认关闭；开启后仅更新完成图。")
        self.mode_help = tk.StringVar()
        self._build()
        try:
            config = load_config()
        except Exception as exc:
            config = BatchConfig(
                workflow_path=str(DEFAULT_WORKFLOW),
                dictionary_path=str(DEFAULT_DICTIONARY),
            )
            self._log(f"已使用默认配置；读取上次设置失败：{exc}")
        self._fill(config)
        self.root.after(120, self._drain_events)

    def _control(self, widget: tk.Widget, normal_state: str = "normal"):
        self.controls.append((widget, normal_state))
        return widget

    def _build(self):
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Heading.TLabel", font=("Microsoft YaHei UI", 12, "bold"))
        style.configure("Muted.TLabel", foreground="#59636f")

        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="ComfyUI 批量跑图", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(
            outer,
            text="只使用普通非露骨 TAG；源工作流的正向提示词会替换为下方设置。",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(4, 10))

        panes = ttk.Panedwindow(outer, orient="horizontal")
        panes.pack(fill="both", expand=True)
        form_box = ttk.Frame(panes)
        monitor = ttk.Frame(panes, padding=(12, 0, 0, 0))
        panes.add(form_box, weight=6)
        panes.add(monitor, weight=5)

        canvas = tk.Canvas(form_box, highlightthickness=0)
        scrollbar = ttk.Scrollbar(form_box, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        form = ttk.Frame(canvas, padding=(0, 0, 10, 0))
        form_id = canvas.create_window((0, 0), window=form, anchor="nw")
        form.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(form_id, width=e.width))
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        files = ttk.LabelFrame(form, text="连接与文件", padding=10)
        files.pack(fill="x", pady=(0, 9))
        files.columnconfigure(1, weight=1)
        for row, key, label in (
            (0, "workflow_path", "工作流 JSON"),
            (1, "dictionary_path", "词典 HTML"),
        ):
            self.vars[key] = tk.StringVar()
            ttk.Label(files, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
            self._control(ttk.Entry(files, textvariable=self.vars[key])).grid(
                row=row, column=1, sticky="ew", pady=4
            )
            self._control(ttk.Button(files, text="浏览…", command=lambda k=key: self._browse(k))).grid(
                row=row, column=2, padx=(6, 0), pady=4
            )
        self.vars["server_url"] = tk.StringVar()
        ttk.Label(files, text="ComfyUI 地址").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=4)
        self._control(ttk.Entry(files, textvariable=self.vars["server_url"])).grid(
            row=2, column=1, columnspan=2, sticky="ew", pady=4
        )
        self._control(ttk.Button(files, text="载入词典统计", command=self._load_catalog)).grid(
            row=3, column=0, pady=(8, 0), sticky="w"
        )
        ttk.Label(files, textvariable=self.catalog_stats_text, wraplength=360).grid(
            row=3, column=1, columnspan=2, sticky="w", padx=(8, 0), pady=(8, 0)
        )

        task = ttk.LabelFrame(form, text="任务设置", padding=10)
        task.pack(fill="x", pady=(0, 9))
        self.vars["mode"] = tk.StringVar(value="action")
        self._control(ttk.Radiobutton(
            task, text="普通动作 / 场景（默认）", value="action",
            variable=self.vars["mode"], command=self._mode_changed,
        )).grid(row=0, column=0, columnspan=2, sticky="w", pady=3)
        self._control(ttk.Radiobutton(
            task, text="服饰独立任务", value="clothing",
            variable=self.vars["mode"], command=self._mode_changed,
        )).grid(row=0, column=2, columnspan=2, sticky="w", padx=(10, 0), pady=3)
        ttk.Label(task, textvariable=self.mode_help, style="Muted.TLabel", wraplength=540).grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(2, 8)
        )
        self.vars["groups"] = tk.StringVar(value="100")
        self.vars["min_images"] = tk.StringVar(value="1")
        self.vars["max_images"] = tk.StringVar(value="2")
        self.vars["random_seed"] = tk.StringVar()
        for row, key, label, column, width in (
            (2, "groups", "TAG 组数", 0, 10),
            (2, "random_seed", "抽样种子（留空随机）", 2, 17),
            (3, "min_images", "每组最少张数", 0, 10),
            (3, "max_images", "每组最多张数", 2, 17),
        ):
            ttk.Label(task, text=label).grid(row=row, column=column, sticky="w", padx=(0, 8), pady=5)
            self._control(ttk.Entry(task, textvariable=self.vars[key], width=width)).grid(
                row=row, column=column + 1, sticky="ew", padx=(0, 10), pady=5
            )
        task.columnconfigure(1, weight=1)
        task.columnconfigure(3, weight=1)
        ttk.Label(task, text="例如 100 组、每组 1～2 张，最终生成 100～200 张。", style="Muted.TLabel").grid(
            row=4, column=0, columnspan=4, sticky="w", pady=(3, 6)
        )
        self.vars["repeat"] = tk.BooleanVar(value=False)
        self.vars["preview"] = tk.BooleanVar(value=False)
        self._control(ttk.Checkbutton(task, text="允许重复抽取 TAG 组", variable=self.vars["repeat"])).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=3
        )
        self._control(ttk.Checkbutton(task, text="开启完成图预览", variable=self.vars["preview"])).grid(
            row=5, column=2, columnspan=2, sticky="w", pady=3
        )

        prompts = ttk.LabelFrame(form, text="普通正向提示词（逗号分隔）", padding=10)
        prompts.pack(fill="x", pady=(0, 9))
        prompts.columnconfigure(0, weight=1)
        prompts.columnconfigure(1, weight=1)
        for index, (key, label) in enumerate((
            ("quality", "① 质量词"),
            ("character", "② 成年人物"),
            ("clothing", "③ 固定服饰（服饰任务跳过）"),
            ("scene", "⑤ 固定场景 / 光线"),
            ("extra", "⑥ 其他普通补充词"),
            ("refiner_extra", "细化普通补充词"),
        )):
            frame = ttk.Frame(prompts, padding=(0 if index % 2 == 0 else 5, 0, 5 if index % 2 == 0 else 0, 7))
            frame.grid(row=index // 2, column=index % 2, sticky="nsew")
            ttk.Label(frame, text=label).pack(anchor="w", pady=(0, 3))
            text = tk.Text(frame, height=3, width=25, wrap="word", undo=True)
            text.pack(fill="both", expand=True)
            self.prompt_widgets[key] = text
            self._control(text)
        ttk.Label(prompts, text="④ 由每组抽中的 TAG 自动填写。", style="Muted.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(2, 0)
        )
        negative = ttk.LabelFrame(form, text="负向提示词", padding=10)
        negative.pack(fill="x", pady=(0, 8))
        text = tk.Text(negative, height=3, width=40, wrap="word", undo=True)
        text.pack(fill="x")
        self.prompt_widgets["negative"] = text
        self._control(text)

        plan_box = ttk.LabelFrame(monitor, text="任务计划 / 词组预览", padding=8)
        plan_box.pack(fill="both", expand=True, pady=(0, 8))
        self.plan_text = scrolledtext.ScrolledText(plan_box, height=7, width=44, wrap="word", state="disabled")
        self.plan_text.pack(fill="both", expand=True)

        preview = ttk.LabelFrame(monitor, text="最近完成的图片", padding=8)
        preview.pack(fill="both", expand=True, pady=(0, 8))
        self.image_label = ttk.Label(preview, anchor="center")
        self.image_label.pack(fill="both", expand=True)
        ttk.Label(preview, textvariable=self.image_text, wraplength=450, style="Muted.TLabel").pack(
            fill="x", pady=(5, 0)
        )

        logs = ttk.LabelFrame(monitor, text="运行日志", padding=8)
        logs.pack(fill="both", expand=True)
        self.log_text = scrolledtext.ScrolledText(logs, height=8, width=44, wrap="word", state="disabled")
        self.log_text.pack(fill="both", expand=True)

        actions = ttk.Frame(outer, padding=(0, 10, 0, 0))
        actions.pack(fill="x")
        self._control(ttk.Button(actions, text="保存设置", command=self._save)).pack(side="left", padx=(0, 6))
        self._control(ttk.Button(actions, text="预览 TAG 计划", command=self._preview_plan)).pack(side="left", padx=(0, 6))
        self.start_button = ttk.Button(actions, text="开始跑图", command=self._start)
        self.start_button.pack(side="left", padx=(0, 6))
        self.pause_button = ttk.Button(actions, text="暂停提交", command=self._toggle_pause, state="disabled")
        self.pause_button.pack(side="left", padx=(0, 6))
        self.stop_button = ttk.Button(actions, text="停止后续任务", command=self._stop, state="disabled")
        self.stop_button.pack(side="left", padx=(0, 6))
        self.open_button = ttk.Button(actions, text="打开本次记录", command=self._open_output, state="disabled")
        self.open_button.pack(side="right")
        ttk.Label(outer, textvariable=self.progress_text).pack(anchor="w", pady=(9, 3))
        self.progress = ttk.Progressbar(outer, mode="determinate", maximum=1)
        self.progress.pack(fill="x")
        ttk.Label(outer, textvariable=self.status_text, style="Muted.TLabel", wraplength=1190).pack(
            anchor="w", pady=(5, 0)
        )

    def _fill(self, config: BatchConfig):
        for key, var in self.vars.items():
            value = getattr(config, key, "")
            var.set("" if value is None else value)
        for key, text in self.prompt_widgets.items():
            text.delete("1.0", "end")
            text.insert("1.0", getattr(config, key, ""))
        self._mode_changed()

    def _read_config(self) -> BatchConfig:
        values = {key: var.get() for key, var in self.vars.items()}
        for key, name in (("groups", "TAG 组数"), ("min_images", "每组最少张数"), ("max_images", "每组最多张数")):
            try:
                values[key] = int(str(values[key]).strip())
            except ValueError as exc:
                raise ValueError(f"{name}必须是整数。") from exc
            if values[key] < 1:
                raise ValueError(f"{name}至少为 1。")
        if values["max_images"] < values["min_images"]:
            raise ValueError("每组最多张数不能小于最少张数。")
        seed = str(values["random_seed"]).strip()
        try:
            values["random_seed"] = int(seed) if seed else None
        except ValueError as exc:
            raise ValueError("抽样种子必须是整数，或留空。") from exc
        for key in ("workflow_path", "dictionary_path", "server_url"):
            values[key] = str(values[key]).strip()
        if not values["workflow_path"]:
            raise ValueError("请选择工作流 JSON。")
        if not values["server_url"]:
            raise ValueError("请填写 ComfyUI 地址。")
        values.update({key: text.get("1.0", "end-1c").strip() for key, text in self.prompt_widgets.items()})
        return BatchConfig(**values)

    def _browse(self, key: str):
        is_workflow = key == "workflow_path"
        current = str(self.vars[key].get()).strip()
        initial = str(Path(current).parent) if current and Path(current).parent.exists() else str(Path.cwd())
        path = filedialog.askopenfilename(
            parent=self.root,
            title="选择工作流 JSON" if is_workflow else "选择提示词字典 HTML",
            initialdir=initial,
            filetypes=[("JSON 工作流", "*.json"), ("所有文件", "*.*")] if is_workflow else
                      [("HTML 字典", "*.html *.htm"), ("所有文件", "*.*")],
        )
        if path:
            self.vars[key].set(path)
            if not is_workflow:
                self.catalog_stats_text.set("路径已更改，请重新载入词典统计")

    def _mode_changed(self):
        clothing = self.vars["mode"].get() == "clothing"
        self.mode_help.set(
            "服饰任务：清空③固定服饰，将抽中的普通服饰词组写入④。" if clothing else
            "动作 / 场景任务：保留③固定服饰，将抽中的普通动作或场景词组写入④。"
        )

    def _save(self):
        try:
            config = self._read_config()
            save_config(config)
        except Exception as exc:
            messagebox.showerror("设置未保存", str(exc), parent=self.root)
            return
        self._log("设置已保存。")
        self.status_text.set("设置已保存。")

    @staticmethod
    def _stats_label(groups, stats: dict) -> str:
        action = sum(group.mode == "action" for group in groups)
        clothing = sum(group.mode == "clothing" for group in groups)
        accepted = stats.get("accepted", 0)
        builtin = stats.get("builtin", 0)
        return f"普通动作 / 场景 {action} 组；服饰 {clothing} 组。HTML 接纳 {accepted} 组，内置 {builtin} 组。"

    def _load_catalog(self):
        path = str(self.vars["dictionary_path"].get()).strip()
        try:
            groups, stats = load_catalog(path or None)
        except Exception as exc:
            messagebox.showerror("词典读取失败", str(exc), parent=self.root)
            return
        label = self._stats_label(groups, stats)
        self.catalog_stats_text.set(label)
        self._log(label)

    def _preview_plan(self):
        try:
            config = self._read_config()
            groups, stats = load_catalog(config.dictionary_path or None)
            selected = select_groups(
                groups, config.groups, config.mode, config.random_seed, config.repeat
            )
        except Exception as exc:
            messagebox.showerror("无法预览计划", str(exc), parent=self.root)
            return
        self.catalog_stats_text.set(self._stats_label(groups, stats))
        lines = [
            f"{config.groups} 组 TAG；每组 {config.min_images}～{config.max_images} 张。",
            f"预计 {config.groups * config.min_images}～{config.groups * config.max_images} 张；每次提交 1 张。",
            "模式：服饰独立任务，③清空。" if config.mode == "clothing" else "模式：普通动作 / 场景，③保留。",
            "以下为词组预览；实际完整计划会在开始时保存。",
        ]
        if config.random_seed is None:
            lines.append("未固定抽样种子，开始任务时会重新抽样。")
        for index, group in enumerate(selected[:30], 1):
            lines.append(f"\n{index:03d}. {group.title}\n{group.tags}")
        if len(selected) > 30:
            lines.append(f"\n其余 {len(selected) - 30} 组省略。")
        self._set_plan("\n".join(lines))
        self.status_text.set("TAG 计划预览完成，尚未提交任何任务。")

    def _start(self):
        if self.running:
            return
        try:
            config = self._read_config()
            save_config(config)
            runner = BatchRunner(config, self._runner_event)
        except Exception as exc:
            messagebox.showerror("无法开始任务", str(exc), parent=self.root)
            return
        self.runner = runner
        self.last_run_dir = None
        self.latest_preview = None
        self.photo = None
        self.image_label.configure(image="")
        self.image_text.set("等待第一张完成图…" if config.preview else "图片预览已关闭，不下载完成图。")
        self.open_button.configure(state="disabled")
        self.progress.configure(maximum=1, value=0)
        self.progress_text.set("正在准备任务…")
        self.status_text.set("正在连接 ComfyUI 并检查工作流…")
        self.paused = False
        self._set_running(True)

        def work():
            result = None
            failure = None
            try:
                result = runner.run()
            except Exception as exc:
                failure = str(exc)
                self.events.put({"type": "error", "message": failure})
            finally:
                self.events.put({"type": "_worker_finished", "result": result, "failure": failure})

        self.worker = threading.Thread(target=work, name="comfyui-batch-worker", daemon=True)
        self.worker.start()

    def _runner_event(self, event: dict):
        # 这里只在引擎后台线程中执行；Pillow 存在时先缩小图片，避免主线程解码大图。
        event = dict(event)
        if event.get("type") == "image" and event.get("preview_data"):
            data = event["preview_data"]
            if len(data) > 24 * 1024 * 1024:
                event["preview_data"] = None
                event["preview_note"] = "图片过大，已跳过预览；完整图已由 ComfyUI 保存。"
            else:
                try:
                    from PIL import Image
                    with Image.open(BytesIO(data)) as source:
                        if source.width * source.height > 36_000_000:
                            raise ValueError("图片分辨率过大")
                        source.thumbnail((500, 360))
                        output = BytesIO()
                        source.convert("RGB").save(output, format="PNG")
                        event["preview_data"] = output.getvalue()
                except ImportError:
                    pass
                except Exception:
                    event["preview_data"] = None
                    event["preview_note"] = "缩略图读取失败，完整图已由 ComfyUI 保存。"
        self.events.put(event)

    def _set_running(self, running: bool):
        self.running = running
        for control, normal_state in self.controls:
            try:
                control.configure(state="disabled" if running else normal_state)
            except tk.TclError:
                pass
        self.start_button.configure(state="disabled" if running else "normal")
        self.pause_button.configure(state="normal" if running else "disabled", text="暂停提交")
        self.stop_button.configure(state="normal" if running else "disabled")

    def _toggle_pause(self):
        if not self.running or not self.runner:
            return
        self.paused = not self.paused
        if self.paused:
            self.runner.pause()
            self.pause_button.configure(text="继续提交")
            self.status_text.set("已暂停后续提交；ComfyUI 当前任务继续完成。")
            self._log("已暂停后续提交。")
        else:
            self.runner.resume()
            self.pause_button.configure(text="暂停提交")
            self.status_text.set("继续提交后续任务。")
            self._log("继续提交后续任务。")

    def _stop(self):
        if not self.running or not self.runner:
            return
        self.runner.stop()
        self.stop_button.configure(state="disabled")
        self.pause_button.configure(state="disabled")
        self.status_text.set("已请求停止：不再提交新图，ComfyUI 当前任务不会被中断。")
        self._log("停止后续任务；不会清空 ComfyUI 全局队列。")

    def _drain_events(self):
        latest_image = None
        for _ in range(300):
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            kind = event.get("type")
            if kind in ("log", "state"):
                message = str(event.get("message", ""))
                self._log(message)
                if kind == "state":
                    self.status_text.set(message)
            elif kind == "plan":
                count = event.get("groups", "?")
                if isinstance(count, list):
                    count = len(count)
                total = event.get("total_images", 0)
                self.progress.configure(maximum=max(int(total or 0), 1), value=0)
                self.progress_text.set(f"已规划 {count} 组，共 {total} 张；完成 0 / {total}")
                self._set_plan(f"实际计划：{count} 组，共 {total} 张。\n完整 TAG、种子与状态保存在本次任务记录。")
                self._log(f"实际计划：{count} 组，共 {total} 张。")
                if event.get("run_dir"):
                    self.last_run_dir = str(event["run_dir"])
                    self.open_button.configure(state="normal")
            elif kind == "progress":
                done = event.get("done", 0)
                total = event.get("total", 0)
                self.progress.configure(maximum=max(int(total or 0), 1), value=done)
                self.progress_text.set(f"完成 {done} / {total} 张 · 第 {event.get('group_index', '?')} 组")
                self.status_text.set("正在等待下一张完成图…" if done != total else "所有计划图片已完成。")
            elif kind == "image":
                latest_image = event
            elif kind == "done":
                self._result(event.get("result") or event)
            elif kind == "error":
                message = str(event.get("message", "任务失败，请检查日志。"))
                self._log("错误：" + message)
                self.status_text.set("任务出错：" + message)
            elif kind == "_worker_finished":
                self._set_running(False)
                self.paused = False
                if event.get("result"):
                    self._result(event["result"])
                if event.get("failure"):
                    self.status_text.set("任务已停止，请查看日志中的错误信息。")
                self.runner = None
        if latest_image is not None:
            self._display_image(latest_image)
        self.root.after(120, self._drain_events)

    def _result(self, result: dict):
        if result.get("run_dir"):
            self.last_run_dir = str(result["run_dir"])
            self.open_button.configure(state="normal")
        state = result.get("status", "完成")
        states = {"completed": "任务已完成", "complete": "任务已完成", "stopped": "已停止后续任务", "cancelled": "已停止后续任务", "failed": "任务失败"}
        self.status_text.set(states.get(str(state), f"任务结束：{state}"))

    def _display_image(self, event: dict):
        info = event.get("image") or {}
        filename = str(info.get("filename", ""))
        data = event.get("preview_data")
        if not data:
            self.image_text.set(str(event.get("preview_note") or filename or "完成图已由 ComfyUI 保存。"))
            return
        try:
            # 未安装 Pillow 时，Tk 支持 PNG/GIF；限制原图像素防止预览占用过多内存。
            if data.startswith(b"\x89PNG\r\n\x1a\n"):
                width, height = struct.unpack(">II", data[16:24])
                if width * height > 36_000_000:
                    raise ValueError("原图较大，已跳过预览")
            photo = tk.PhotoImage(data=base64.b64encode(data).decode("ascii"))
            factor = max(1, (photo.width() + 499) // 500, (photo.height() + 359) // 360)
            if factor > 1:
                photo = photo.subsample(factor, factor)
            self.photo = photo
            self.image_label.configure(image=photo)
            self.image_text.set(filename or "最近完成图")
        except Exception:
            self.image_text.set("此图片格式无法预览；完整图已保存。可安装 Pillow 以支持更多格式。")

    def _set_plan(self, text: str):
        self.plan_text.configure(state="normal")
        self.plan_text.delete("1.0", "end")
        self.plan_text.insert("1.0", text)
        self.plan_text.configure(state="disabled")

    def _log(self, message: str):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", time.strftime("%H:%M:%S") + "  " + str(message) + "\n")
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 1200:
            self.log_text.delete("1.0", f"{lines - 1000}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _open_output(self):
        if not self.last_run_dir:
            return
        path = Path(self.last_run_dir)
        if not path.is_dir():
            messagebox.showerror("记录目录不存在", str(path), parent=self.root)
            return
        try:
            os.startfile(str(path))
        except OSError as exc:
            messagebox.showerror("无法打开目录", str(exc), parent=self.root)

    def _close(self):
        if self.running:
            if not messagebox.askyesno(
                "关闭批量工具",
                "关闭后将不再提交新图。ComfyUI 中已经提交的任务仍会继续。确定关闭？",
                parent=self.root,
            ):
                return
            if self.runner:
                self.runner.stop()
        self.root.destroy()


def main():
    root = tk.Tk()
    BatchApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
