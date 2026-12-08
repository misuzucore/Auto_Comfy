"""纯标准库硬件实时监控模块（ANIMA 版）：系统内存 RAM + GPU 显存 / 占用率 / 功耗 / 温度。"""
from __future__ import annotations

import ctypes
import subprocess
from typing import Any


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def query_ram_stats() -> dict[str, float] | None:
    """使用 Win32 GlobalMemoryStatusEx 读取本机物理内存占用（零依赖、耗时 <1ms）。"""
    try:
        ms = _MEMORYSTATUSEX()
        ms.dwLength = ctypes.sizeof(ms)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
            return None
        total_gb = ms.ullTotalPhys / (1024.0 ** 3)
        avail_gb = ms.ullAvailPhys / (1024.0 ** 3)
        used_gb = max(0.0, total_gb - avail_gb)
        pct = (100.0 * used_gb / total_gb) if total_gb > 0 else float(ms.dwMemoryLoad)
        return {
            "used_gb": used_gb,
            "total_gb": total_gb,
            "free_gb": avail_gb,
            "pct": max(0.0, min(100.0, pct)),
        }
    except Exception:
        return None


def _parse_float(raw: str) -> float | None:
    s = (raw or "").strip()
    if not s or s.upper() in ("N/A", "[N/A]", "NONE", "[NOT SUPPORTED]"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _query_nvidia_smi(timeout: float = 2.5) -> dict[str, Any] | None:
    """调用本机 nvidia-smi 获取显卡名称、显存(MB)、利用率(%)、温度(°C)、功耗与上限(W)。"""
    cmd = [
        "nvidia-smi",
        "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw,power.limit",
        "--format=csv,noheader,nounits",
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            creationflags=creationflags,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        line = res.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            return None
        name = parts[0].replace("NVIDIA GeForce ", "").replace("NVIDIA ", "").strip()
        used_mb = _parse_float(parts[1]) or 0.0
        total_mb = _parse_float(parts[2]) or 0.0
        util_f = _parse_float(parts[3]) if len(parts) > 3 else None
        temp_f = _parse_float(parts[4]) if len(parts) > 4 else None
        power_w = _parse_float(parts[5]) if len(parts) > 5 else None
        power_limit_w = _parse_float(parts[6]) if len(parts) > 6 else None
        pct = (100.0 * used_mb / total_mb) if total_mb > 0 else 0.0
        return {
            "name": name or "GPU",
            "used_mb": used_mb,
            "total_mb": total_mb,
            "free_mb": max(0.0, total_mb - used_mb),
            "pct": max(0.0, min(100.0, pct)),
            "util": int(round(util_f)) if util_f is not None else None,
            "temp": int(round(temp_f)) if temp_f is not None else None,
            "power_w": power_w,
            "power_limit_w": power_limit_w,
            "torch_mb": None,
            "source": "nvidia-smi",
        }
    except Exception:
        return None


def parse_comfy_gpu_stats(stats: dict | None) -> dict[str, Any] | None:
    """从 ComfyUI /system_stats 的 devices[0] 提取显存信息。"""
    if not isinstance(stats, dict):
        return None
    devices = stats.get("devices") or []
    if not devices or not isinstance(devices[0], dict):
        return None
    d = devices[0]
    total_b = float(d.get("vram_total") or 0)
    free_b = float(d.get("vram_free") or 0)
    if total_b <= 0:
        return None
    total_mb = total_b / (1024 * 1024)
    free_mb = free_b / (1024 * 1024)
    used_mb = max(0.0, total_mb - free_mb)
    torch_total = float(d.get("torch_vram_total") or 0)
    torch_free = float(d.get("torch_vram_free") or 0)
    torch_mb = max(0.0, (torch_total - torch_free) / (1024 * 1024)) if torch_total > 0 else None
    raw_name = str(d.get("name") or "GPU")
    clean = raw_name.split(" : ")[0]
    for prefix in ("cuda:0 ", "cuda:1 ", "NVIDIA GeForce ", "NVIDIA "):
        clean = clean.replace(prefix, "")
    return {
        "name": clean.strip() or "GPU",
        "used_mb": used_mb,
        "total_mb": total_mb,
        "free_mb": free_mb,
        "pct": max(0.0, min(100.0, 100.0 * used_mb / total_mb)),
        "util": None,
        "temp": None,
        "power_w": None,
        "power_limit_w": None,
        "torch_mb": torch_mb,
        "source": "comfyui",
    }


def query_gpu_stats(comfy_stats: dict | None = None) -> dict[str, Any] | None:
    """合并系统内存、nvidia-smi（显存/占用/温度/功耗）与 ComfyUI /system_stats。"""
    nv = _query_nvidia_smi()
    cm = parse_comfy_gpu_stats(comfy_stats)
    ram = query_ram_stats()
    out: dict[str, Any] | None
    if nv and cm:
        nv["torch_mb"] = cm.get("torch_mb")
        nv["source"] = "nvidia-smi+comfyui"
        out = nv
    else:
        out = nv or cm
    if out is not None:
        out["ram"] = ram
    elif ram is not None:
        out = {
            "name": "未检测到 NVIDIA 显卡",
            "used_mb": 0.0, "total_mb": 0.0, "free_mb": 0.0, "pct": 0.0,
            "util": None, "temp": None, "power_w": None, "power_limit_w": None,
            "torch_mb": None, "source": "ram-only", "ram": ram,
        }
    return out
