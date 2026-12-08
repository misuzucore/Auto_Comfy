"""Auto Comfy 统一无控制台启动器（集成 ANIMA 与 SDXL 两套工作流 GUI）。

双击运行本文件（.pyw）或 `启动_Auto_Comfy.bat` 即可直接打开图形界面，
不会弹出黑色命令行窗口。可在软件左上角一键在 [ANIMA | SDXL] 间切换。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import sys
import tkinter as tk
from tkinter import messagebox

if getattr(sys, "frozen", False):
    ROOT_DIR = Path(sys.executable).resolve().parent
else:
    ROOT_DIR = Path(__file__).resolve().parent

STATE_FILE = ROOT_DIR / "launcher_state.json"
MODE_FOLDERS = {
    "anima": "ANIMA_自动跑图脚本",
    "sdxl": "SDXL_自动跑图脚本",
}


def _read_last_mode() -> str:
    if STATE_FILE.is_file():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            mode = str(data.get("mode", "")).strip().lower()
            if mode in MODE_FOLDERS:
                return mode
        except Exception:
            pass
    return "anima"


def _save_last_mode(mode: str) -> None:
    try:
        STATE_FILE.write_text(json.dumps({"mode": mode}, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def main() -> None:
    mode = None
    passthrough: list[str] = []
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--mode" and i + 1 < len(args):
            cand = args[i + 1].strip().lower()
            if cand in MODE_FOLDERS:
                mode = cand
            i += 2
            continue
        passthrough.append(args[i])
        i += 1

    mode = mode or _read_last_mode()
    target_dir = ROOT_DIR / MODE_FOLDERS[mode]
    if not target_dir.is_dir():
        # Fallback to the other edition if only one folder exists
        other = "sdxl" if mode == "anima" else "anima"
        alt_dir = ROOT_DIR / MODE_FOLDERS[other]
        if alt_dir.is_dir():
            mode = other
            target_dir = alt_dir

    target_script = target_dir / "tag_gui.py"
    if not target_script.is_file():
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "Auto Comfy 启动失败",
            f"未找到目标程序：\n{target_script}\n\n"
            "请确认 ANIMA_自动跑图脚本 或 SDXL_自动跑图脚本 文件夹位于程序同级目录。",
        )
        root.destroy()
        sys.exit(1)

    _save_last_mode(mode)
    os.chdir(target_dir)
    if str(target_dir) not in sys.path:
        sys.path.insert(0, str(target_dir))
    sys.argv = [str(target_script)] + passthrough
    runpy.run_path(str(target_script), run_name="__main__")


if __name__ == "__main__":
    main()
