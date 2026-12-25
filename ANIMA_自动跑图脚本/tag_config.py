"""配置读写（脚本目录下的 config.json）。ANIMA 版。"""
from __future__ import annotations

import json
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"

DEFAULT_MODULES = {"hires": False, "face": False, "eyes": False,
                   "hands": False, "upscale": False}

DICT_VARIANTS = {
    "anima_v3": ("ANIMA v3（JSON·自然语言）", "dictionary_anima_v3.json"),
    "anima_v2": ("ANIMA v2（原始NSFW+自然语言）", "dictionary_anima_v2.html"),
    "anima": ("ANIMA v1（精简版+自然语言）", "dictionary_anima.html"),
    "standard": ("标准 TAG 字典（精简版）", "dictionary.html"),
}

VARIANTS = {
    "standard": ("标准 ANIMA", "workflow_api.json"),
    "turbo": ("Turbo", "workflow_turbo_api.json"),
}


def _dict_default() -> str:
    return str(APP_DIR / "dictionary_anima_v3.json")


def default_config() -> dict:
    return {
        "server_url": "http://127.0.0.1:8188",
        "api_template": str(APP_DIR / "workflow_api.json"),
        "variant": "standard",
        "variant_paths": {k: str(APP_DIR / v[1]) for k, v in VARIANTS.items()},
        "ui_workflow": "",
        "dictionary": _dict_default(),
        "setup_completed": False,
        "gallery_dir": "",
        "comfy_output_dir": "",
        "gallery_limit": 50,
        "gallery_panel_open": True,
        "layout_version": 2,
        "window_w": 0,
        "window_h": 0,
        "delete_shared": True,
        "delete_output": False,
        "share_format": "png",       # _Share_ 无词副本输出格式：png / jpg / webp
        "share_quality": 95,         # JPG / WebP 压缩画质 (50~100)
        "dict_variant": "anima_v3",
        "dict_paths": {k: str(APP_DIR / v[1]) for k, v in DICT_VARIANTS.items()},
        "count": 10,
        "mode": "action",
        "order_mode": "random",      # random / sequential
        "seq_start": 1,              # 顺序产图起始组（1 开始）
        "seq_end": 0,                # 顺序产图结束组（0 = 到末尾）
        "include_r18g": False,
        "min_images": 1,
        "max_images": 2,
        "clear_clothing_node": True,
        "seed_mode": "random",
        "fixed_seed": 0,
        "prefix": "auto",
        "preview": True,
        "theme": "dark",
        "language": "zh",
        "acrylic_enabled": True,
        "mascot_enabled": True,
        "lora_name": "",
        "lora_strength": 1.0,
        "lora_only": True,
        "modules": dict(DEFAULT_MODULES),
        "portrait": True,
        "aspect_mode": "portrait",   # portrait / landscape / random
        "extend_count": 10,
        "extend_apply": False,   # 追加时是否套用最新设置
        "job_timeout": 900,
        "retry_count": 1,
        "start_group": "",
        "skip_groups": "",
        "log_collapse_stages": False,
        "prompt_presets": {},
        "texts": {},
        "node_overrides": {},
        "variant_overrides": {"standard": {}, "turbo": {}},
        "comfy_sync_workflow": "",
    }


def load_config() -> dict:
    cfg = default_config()
    if CONFIG_PATH.is_file():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            saved = {}
        if isinstance(saved, dict):
            for key, value in saved.items():
                if key in cfg and value is not None:
                    cfg[key] = value
            if "setup_completed" not in saved and saved.get("server_url"):
                cfg["setup_completed"] = True
    dpaths = cfg.get("dict_paths")
    if not isinstance(dpaths, dict):
        dpaths = {k: str(APP_DIR / v[1]) for k, v in DICT_VARIANTS.items()}
    else:
        dpaths = {**{k: str(APP_DIR / v[1]) for k, v in DICT_VARIANTS.items()}, **dpaths}
    cfg["dict_paths"] = dpaths
    if cfg.get("dict_variant") not in dpaths:
        cfg["dict_variant"] = "standard"
    if not cfg.get("dictionary"):
        cfg["dictionary"] = dpaths[cfg["dict_variant"]]

    paths = cfg.get("variant_paths")
    if not isinstance(paths, dict):
        paths = {k: str(APP_DIR / v[1]) for k, v in VARIANTS.items()}
    else:
        paths = {**{k: str(APP_DIR / v[1]) for k, v in VARIANTS.items()}, **paths}
    cfg["variant_paths"] = paths
    if cfg.get("variant") not in paths:
        cfg["variant"] = "standard"
    if not cfg.get("api_template") or cfg["api_template"].startswith(str(APP_DIR)):
        cfg["api_template"] = paths.get(cfg["variant"], cfg.get("api_template", ""))
    if not isinstance(cfg.get("modules"), dict):
        cfg["modules"] = dict(DEFAULT_MODULES)
    else:
        merged = dict(DEFAULT_MODULES)
        merged.update({k: bool(v) for k, v in cfg["modules"].items() if k in DEFAULT_MODULES})
        cfg["modules"] = merged

    if not isinstance(cfg.get("texts"), dict):
        cfg["texts"] = {}
    if not isinstance(cfg.get("prompt_presets"), dict):
        cfg["prompt_presets"] = {}
    if not isinstance(cfg.get("node_overrides"), dict):
        cfg["node_overrides"] = {}
    vo = cfg.get("variant_overrides")
    if not isinstance(vo, dict):
        vo = {"standard": {}, "turbo": {}}
    else:
        for vk in VARIANTS:
            if not isinstance(vo.get(vk), dict):
                vo[vk] = {}
    cfg["variant_overrides"] = vo
    cfg["comfy_sync_workflow"] = str(cfg.get("comfy_sync_workflow") or "")
    cfg["mascot_enabled"] = bool(cfg.get("mascot_enabled", True))
    cfg["language"] = "en" if str(cfg.get("language", "zh")).lower() == "en" else "zh"
    cfg["acrylic_enabled"] = bool(cfg.get("acrylic_enabled", True))
    cfg["delete_shared"] = bool(cfg.get("delete_shared", True))
    cfg["delete_output"] = bool(cfg.get("delete_output", False))
    sf = str(cfg.get("share_format", "png") or "png").strip().lower()
    if sf == "jpeg":
        sf = "jpg"
    cfg["share_format"] = sf if sf in ("png", "jpg", "webp") else "png"
    try:
        cfg["share_quality"] = max(50, min(100, int(cfg.get("share_quality", 95) or 95)))
    except (TypeError, ValueError):
        cfg["share_quality"] = 95
    cfg["gallery_panel_open"] = bool(cfg.get("gallery_panel_open", True))
    try:
        lv = int(cfg.get("layout_version", 0) or 0)
    except (TypeError, ValueError):
        lv = 0
    if lv < 2:
        cfg["layout_version"] = 2
        cfg["window_w"] = 0
        cfg["window_h"] = 0
    else:
        cfg["layout_version"] = lv
        try:
            cfg["window_w"] = max(0, int(cfg.get("window_w", 0) or 0))
            cfg["window_h"] = max(0, int(cfg.get("window_h", 0) or 0))
        except (TypeError, ValueError):
            cfg["window_w"] = 0
            cfg["window_h"] = 0
    try:
        cfg["gallery_limit"] = max(5, min(500, int(cfg.get("gallery_limit", 50))))
    except (TypeError, ValueError):
        cfg["gallery_limit"] = 50
    cfg["extend_apply"] = bool(cfg.get("extend_apply", False))
    am = str(cfg.get("aspect_mode", "") or "").strip().lower()
    if am not in ("portrait", "landscape", "random"):
        am = "portrait" if bool(cfg.get("portrait", True)) else "landscape"
    if isinstance(saved, dict) and "aspect_mode" not in saved and "portrait" in saved:
        am = "portrait" if bool(saved.get("portrait", True)) else "landscape"
    cfg["aspect_mode"] = am
    cfg["portrait"] = (am != "landscape")
    cfg["order_mode"] = "sequential" if str(cfg.get("order_mode", "random")).lower() == "sequential" else "random"
    try:
        cfg["seq_start"] = max(1, int(cfg.get("seq_start", 1) or 1))
    except (TypeError, ValueError):
        cfg["seq_start"] = 1
    try:
        cfg["seq_end"] = max(0, int(cfg.get("seq_end", 0) or 0))
    except (TypeError, ValueError):
        cfg["seq_end"] = 0
    cfg["log_collapse_stages"] = bool(cfg.get("log_collapse_stages", False))
    try:
        cfg["retry_count"] = max(0, min(5, int(cfg.get("retry_count", 1))))
    except (TypeError, ValueError):
        cfg["retry_count"] = 1
    return cfg


def save_config(cfg: dict) -> None:
    """原子写入 config.json（先写临时文件并落盘，再替换目标文件，防止断电写坏）。"""
    data = {k: v for k, v in cfg.items() if k != "texts" or v}
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp_path = CONFIG_PATH.with_name(f"{CONFIG_PATH.name}.tmp.{os.getpid()}")
    try:
        with tmp_path.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, CONFIG_PATH)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
