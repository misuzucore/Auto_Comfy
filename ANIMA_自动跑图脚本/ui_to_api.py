# -*- coding: utf-8 -*-
"""把 ComfyUI 的「界面工作流」转成「API 工作流」（只依赖 /object_info）。

用法：
    python ui_to_api.py 界面工作流.json 输出api.json [--object-info obj.json]
"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

LINK_TYPES = {
    "MODEL", "CLIP", "VAE", "IMAGE", "LATENT", "CONDITIONING", "MASK", "CONTROL_NET",
    "STYLE_MODEL", "CLIP_VISION", "CLIP_VISION_OUTPUT", "UPSCALE_MODEL", "SEGM_MODEL",
    "SAM_MODEL", "DETAILER_HOOK", "SCHEDULER_FUNC", "GUIDER", "SIGMAS", "NOISE",
    "LORA_CONFIG", "BBOX_DETECTOR", "SEGM_DETECTOR", "IPADAPTER", "CLIP_VISION_OUTPUT",
    "ANIMA_TAG_SECTIONS", "*", "ANY",
}
UI_ONLY_WIDGET_KEYS = {
    "control_after_generate", "divider", "PowerLoraLoaderHeaderWidget",
    "➕ Add Lora", "USE_LAST_SEED",
}
PRIMITIVES = {"STRING", "INT", "FLOAT", "BOOLEAN", "COMBO", "IMAGE_LIST", "AUDIO"}


def load_object_info(path: str | None = None) -> dict:
    if path:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    url = "http://127.0.0.1:10721/object_info"
    with urllib.request.urlopen(url, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _is_widget(spec) -> bool:
    typ = spec[0]
    if isinstance(typ, list):
        return True
    if typ in LINK_TYPES:
        return False
    return typ in PRIMITIVES or typ not in LINK_TYPES


def _widget_order(info: dict) -> list[tuple[str, list]]:
    out = []
    for section in ("required", "optional"):
        for name, spec in (info.get("input") or {}).get(section, {}).items():
            if _is_widget(spec):
                out.append((name, spec))
    return out


def _has_control(spec) -> bool:
    meta = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    return bool(meta.get("control_after_generate"))


def convert(ui: dict, object_info: dict) -> dict:
    nodes = {n["id"]: n for n in ui.get("nodes", [])}
    links = {}
    for link in ui.get("links", []):
        # [link_id, from_node, from_slot, to_node, to_slot, type]
        if isinstance(link, list) and len(link) >= 5:
            links[link[0]] = link

    api: dict[str, dict] = {}
    for nid, node in nodes.items():
        ctype = node.get("type")
        if ctype in ("Note", "MarkdownNote"):
            continue
        if node.get("mode") in (2, 4):      # 静音 / 旁路
            continue
        info = object_info.get(ctype) if object_info else None
        wvn = node.get("widgets_values_named")
        if info is None and not isinstance(wvn, dict):
            raise SystemExit(f"object_info 里没有节点类型：{ctype}（节点 {nid}）")

        inputs: dict = {}
        for slot, inp in enumerate(node.get("inputs") or []):
            link_id = inp.get("link")
            if link_id is None:
                continue
            link = links.get(link_id)
            if not link:
                continue
            inputs[inp.get("name") or f"input{slot}"] = [str(link[1]), link[2]]

        wv = node.get("widgets_values")
        if isinstance(wvn, dict) and not ctype.startswith("Power Lora Loader"):
            for k, v in wvn.items():
                if k in inputs or k in UI_ONLY_WIDGET_KEYS or k.startswith(("divider", "🎲")):
                    continue
                if isinstance(v, dict) and not v:
                    continue
                inputs[k] = v
        elif isinstance(wv, dict):
            for name, spec in _widget_order(info or {}):
                if name in wv and name not in inputs:
                    inputs[name] = wv[name]
        elif isinstance(wv, list) and info is not None:
            order = [name for name, _ in _widget_order(info)]
            spec_by = dict(_widget_order(info))
            idx = 0
            for name in order:
                if idx >= len(wv):
                    break
                linked = name in inputs
                value = wv[idx]
                idx += 1            # 即使这个控件被连线占用，也要吃掉它的位置，否则后面全部错位
                # seed 后面紧跟 control_after_generate 的字符串值
                if name in ("seed", "noise_seed") or _has_control(spec_by[name]):
                    if idx < len(wv) and isinstance(wv[idx], str) and wv[idx] in (
                            "fixed", "increment", "decrement", "randomize"):
                        idx += 1
                if not linked:
                    inputs[name] = value

        # rgthree 的 Power Lora Loader：动态槽位
        if ctype.startswith("Power Lora Loader") and isinstance(wv, list):
            dyn = {}
            n = 0
            for item in wv:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "PowerLoraLoaderHeaderWidget":
                    continue
                if "lora" in item:
                    n += 1
                    slot_val = {"on": bool(item.get("on")), "lora": item.get("lora"),
                                "strength": item.get("strength", 1),
                                "strengthTwo": item.get("strengthTwo")}
                    dyn[f"lora_{n}"] = slot_val
            if dyn:
                inputs.update(dyn)

        api[str(nid)] = {"class_type": ctype, "inputs": inputs,
                         "_meta": {"title": node.get("title") or ""}}
    return api


def main() -> None:
    if len(sys.argv) < 3:
        print(__doc__)
        raise SystemExit(2)
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    oi_path = None
    if "--object-info" in sys.argv:
        oi_path = sys.argv[sys.argv.index("--object-info") + 1]
    ui = json.loads(src.read_text(encoding="utf-8-sig"))
    oi = load_object_info(oi_path)
    api = convert(ui, oi)
    dst.write_text(json.dumps(api, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"converted {len(ui.get('nodes', []))} UI nodes -> {len(api)} API nodes -> {dst}")


if __name__ == "__main__":
    main()
