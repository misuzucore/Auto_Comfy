"""ANIMA 工作流专用：把 tag / 模块开关 / 种子 / 文件名写进 API 工作流。

对应工作流：ANIMA_增强_模块独立开关_C.json
  · 六段提示词：100 质量 / 102 人物 / 104 服装 / 106 动作 / 108 场景 / 110 补充
  · 六段开关：101 / 103 / 105 / 107 / 109 / 111（true = 这一段参与拼接）
  · 模块开关：74 高清修复 / 75 面部细化 / 78 眼睛增强 / 81 手部修复 / 82 最终放大（true = 执行）
  · 画幅：46（true = 竖图 1024×1536，false = 横图 1536×1024）
  · 种子：43（rgthree Seed，-1 = 随机；本脚本按张写死具体数字）
  · 保存：48 SaveImage / 58 Image Save（_Share_）
  · LoRA：47 Power Lora Loader
"""
from __future__ import annotations

import copy
import json
import random
import re
from pathlib import Path

DEFAULT_NODES = {
    "quality": 100,
    "character": 102,
    "clothing": 104,
    "action": 106,
    "scene": 108,
    "extra": 110,
    "negative": 7,
    "seed": 43,
    "saveimage": 48,
    "imagesave": 58,
    "lora": 47,
    "sw_hires": 74,
    "sw_face": 75,
    "sw_eyes": 78,
    "sw_hands": 81,
    "sw_upscale": 82,
    "sw_portrait": 46,
    "seg_quality": 101,
    "seg_character": 103,
    "seg_clothing": 105,
    "seg_action": 107,
    "seg_scene": 109,
    "seg_extra": 111,
}

TEXT_FIELDS = ("quality", "character", "clothing", "action", "scene", "extra")
SEG_FIELDS = {
    "quality": "seg_quality",
    "character": "seg_character",
    "clothing": "seg_clothing",
    "action": "seg_action",
    "scene": "seg_scene",
    "extra": "seg_extra",
}
MODULES = {
    "hires": "sw_hires",
    "face": "sw_face",
    "eyes": "sw_eyes",
    "hands": "sw_hands",
    "upscale": "sw_upscale",
}
MODULE_NAMES = {
    "hires": "高清修复",
    "face": "面部细化",
    "eyes": "眼睛增强",
    "hands": "手部修复",
    "upscale": "最终放大",
}


class TemplateError(RuntimeError):
    pass


def _read_json(path: str | Path) -> dict:
    p = Path(path)
    if not p.is_file():
        raise TemplateError(f"找不到工作流文件：{p}")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise TemplateError(f"工作流不是合法 JSON：{p}（{exc}）") from exc


def is_api_format(data: dict) -> bool:
    if not isinstance(data, dict) or not data:
        return False
    sample = next(iter(data.values()))
    return isinstance(sample, dict) and "class_type" in sample


def load_api_template(path: str | Path) -> dict:
    data = _read_json(path)
    if not is_api_format(data):
        raise TemplateError(
            "这个文件是「界面工作流」而不是「API 工作流」。\n"
            "用同目录的 ui_to_api.py 转一下，或在 ComfyUI 里「工作流 → 导出（API）」再指向新文件。"
        )
    return data


def node_text(node: dict) -> str | None:
    inputs = node.get("inputs") or {}
    for key in ("value", "text", "string"):
        val = inputs.get(key)
        if isinstance(val, str):
            return val
    return None


def _set_text(api: dict, nid: int, text: str) -> None:
    node = api.get(str(nid))
    if not node:
        return
    inputs = node.setdefault("inputs", {})
    if "value" in inputs or node.get("class_type", "").startswith("Primitive"):
        inputs["value"] = text
    else:
        inputs["text"] = text


def _set_bool(api: dict, nid: int, value: bool) -> None:
    node = api.get(str(nid))
    if node is None:
        return
    node.setdefault("inputs", {})["boolean"] = bool(value)


def get_bool(api: dict, nid: int, default: bool = False) -> bool:
    node = api.get(str(nid)) or {}
    val = (node.get("inputs") or {}).get("boolean")
    return bool(val) if isinstance(val, bool) else default


def validate_template(template: dict, nodes: dict | None = None) -> list[str]:
    nodes = nodes or DEFAULT_NODES
    problems = []
    for key in ("action", "seed", "saveimage"):
        if str(nodes[key]) not in template:
            problems.append(f"模板里找不到「{key}」节点 {nodes[key]}")
    for key in ("quality", "character", "clothing", "scene", "extra"):
        node = template.get(str(nodes[key]))
        if node is None:
            problems.append(f"模板里找不到「{key}」节点 {nodes[key]}")
        elif node_text(node) is None:
            problems.append(f"节点 {nodes[key]}（{key}）不是文本节点")
    for name, key in MODULES.items():
        node = template.get(str(nodes[key]))
        if node is None:
            problems.append(f"模板里找不到「{MODULE_NAMES[name]}」开关节点 {nodes[key]}")
        elif "boolean" not in (node.get("inputs") or {}):
            problems.append(f"节点 {nodes[key]}（{MODULE_NAMES[name]}）没有 boolean 开关")
    return problems


def template_summary(template: dict, nodes: dict | None = None) -> dict:
    nodes = nodes or DEFAULT_NODES
    out = {}
    for key in TEXT_FIELDS:
        node = template.get(str(nodes[key]))
        out[key] = node_text(node) if node else None
    seed_node = template.get(str(nodes["seed"]))
    if seed_node:
        ins = seed_node.get("inputs") or {}
        out["seed"] = ins.get("seed")
    ks = template.get("42") or {}
    out["steps"] = (ks.get("inputs") or {}).get("steps")
    out["cfg"] = (ks.get("inputs") or {}).get("cfg")
    out["sampler"] = (ks.get("inputs") or {}).get("sampler_name")
    return out


def module_states(template: dict, nodes: dict | None = None) -> dict:
    nodes = nodes or DEFAULT_NODES
    return {name: get_bool(template, nodes[key]) for name, key in MODULES.items()}


def portrait_state(template: dict, nodes: dict | None = None) -> bool:
    nodes = nodes or DEFAULT_NODES
    return get_bool(template, nodes["sw_portrait"], True)


def segment_states(template: dict, nodes: dict | None = None) -> dict:
    nodes = nodes or DEFAULT_NODES
    out = {}
    for key, sw_key in SEG_FIELDS.items():
        out[key] = (node_text(template.get(str(nodes[key])) or {}) or "").strip() != "" and \
            get_bool(template, nodes[sw_key], True)
    return out


def ui_text_defaults(ui_workflow_path: str | Path, nodes: dict | None = None) -> dict:
    nodes = nodes or DEFAULT_NODES
    data = _read_json(ui_workflow_path)
    if is_api_format(data):
        return {}
    by_id = {str(n.get("id")): n for n in data.get("nodes", [])}
    out = {}
    for key in ("quality", "character", "clothing", "scene", "extra"):
        n = by_id.get(str(nodes[key]))
        if n and isinstance(n.get("widgets_values"), list) and n["widgets_values"]:
            val = n["widgets_values"][0]
            if isinstance(val, str):
                out[key] = val
    return out


# ---------------------------------------------------------------- LoRA
def lora_slots(api: dict, nodes: dict | None = None) -> dict[str, dict]:
    nodes = nodes or DEFAULT_NODES
    node = api.get(str(nodes["lora"]))
    if not node:
        return {}
    return {k: v for k, v in (node.get("inputs") or {}).items()
            if k.startswith("lora_") and isinstance(v, dict)}


def lora_summary(api: dict, nodes: dict | None = None) -> list[tuple[str, str, bool, float]]:
    out = []
    for key, val in lora_slots(api, nodes).items():
        out.append((key, str(val.get("lora") or ""), bool(val.get("on")),
                    float(val.get("strength") or 1)))
    return sorted(out, key=lambda x: int(re.sub(r"\D", "", x[0]) or 0))


def apply_lora(api: dict, *, name: str | None = None, strength: float = 1.0,
               only: bool = False, slot: str | None = None,
               nodes: dict | None = None) -> dict:
    nodes = nodes or DEFAULT_NODES
    node = api.get(str(nodes["lora"]))
    if node is None or not name:
        return api
    inputs = node.setdefault("inputs", {})
    slots = [k for k in inputs if k.startswith("lora_") and isinstance(inputs[k], dict)]
    if slot and slot.startswith("lora_"):
        target = slot
    else:
        target = sorted(slots, key=lambda x: int(re.sub(r"\D", "", x) or 0))[0] if slots else "lora_1"
    inputs[target] = {"on": True, "lora": name, "strength": float(strength), "strengthTwo": None}
    if only:
        for key in slots:
            if key != target and isinstance(inputs[key], dict):
                inputs[key]["on"] = False
    return api


# ---------------------------------------------------------------- 核心
def apply_texts(api: dict, texts: dict, nodes: dict | None = None) -> dict:
    """写六段文本，并自动开关对应的段开关：有字就开，没字就关。"""
    nodes = nodes or DEFAULT_NODES
    for key in ("quality", "character", "clothing", "scene", "extra"):
        if key in texts and texts[key] is not None:
            value = texts[key]
            _set_text(api, nodes[key], value)
            _set_bool(api, nodes[SEG_FIELDS[key]], bool(str(value).strip()))
    return api


def apply_seed(api: dict, seed: int, nodes: dict | None = None) -> dict:
    """把所有接在 Seed(rgthree) 上的种子换成固定值，并把那个节点删掉。"""
    nodes = nodes or DEFAULT_NODES
    seed_id = str(nodes["seed"])
    used = False
    for node in api.values():
        ins = node.get("inputs") or {}
        val = ins.get("seed")
        if isinstance(val, list) and val and str(val[0]) == seed_id:
            ins["seed"] = int(seed)
            used = True
    if used:
        still = False
        for node in api.values():
            for val in (node.get("inputs") or {}).values():
                if isinstance(val, list) and val and str(val[0]) == seed_id:
                    still = True
                    break
            if still:
                break
        if not still:
            api.pop(seed_id, None)
    return api


def apply_modules(api: dict, modules: dict | None, portrait: bool | None = None,
                  nodes: dict | None = None) -> dict:
    nodes = nodes or DEFAULT_NODES
    for name, key in MODULES.items():
        if modules and name in modules:
            _set_bool(api, nodes[key], bool(modules[name]))
    if portrait is not None:
        _set_bool(api, nodes["sw_portrait"], bool(portrait))
    return api


def slug(text: str, limit: int = 40) -> str:
    text = re.sub(r"[\\/:*?\"<>|\r\n\t]+", "_", text or "")
    text = re.sub(r"\s+", "_", text).strip("._")
    return (text or "group")[:limit]


def apply_node_overrides(api: dict, overrides: dict | None) -> dict:
    """将用户在「工作流与模型中心」或 ComfyUI 同步得到的节点参数覆盖写入工作流。"""
    if not overrides or not isinstance(overrides, dict):
        return api
    for nid, fields in overrides.items():
        node = api.get(str(nid))
        if not isinstance(node, dict) or not isinstance(fields, dict):
            continue
        inputs = node.setdefault("inputs", {})
        for k, v in fields.items():
            # 不覆盖连线引用（除非显式传入非 None 标量或 Power Lora 字典）
            if isinstance(inputs.get(k), list) and not isinstance(v, list):
                continue
            inputs[k] = copy.deepcopy(v)
    return api


def effective_template(template: dict, overrides: dict | None = None) -> dict:
    """返回套用了 node_overrides 后的有效工作流副本（不修改磁盘模板文件）。"""
    api = copy.deepcopy(template)
    return apply_node_overrides(api, overrides)


def build_prompt(
    template: dict,
    *,
    action_text: str,
    seed: int,
    prefix: str | None = None,
    clear_clothing: bool = False,
    modules: dict | None = None,
    portrait: bool | None = None,
    texts: dict | None = None,
    lora_name: str | None = None,
    lora_strength: float = 1.0,
    lora_only: bool = False,
    lora_slot: str | None = None,
    share_format: str | None = None,
    share_quality: int | None = None,
    node_overrides: dict | None = None,
    nodes: dict | None = None,
) -> dict:
    nodes = nodes or DEFAULT_NODES
    api = copy.deepcopy(template)
    apply_node_overrides(api, node_overrides)

    apply_texts(api, texts or {}, nodes)

    # 抽到的 tag 串 → 动作/姿势段（106），并打开该段
    if action_text:
        _set_text(api, nodes["action"], action_text)
        _set_bool(api, nodes[SEG_FIELDS["action"]], True)

    # 服装：抽到服装主题组时清空这一段并关掉开关
    if clear_clothing:
        _set_text(api, nodes["clothing"], "")
        _set_bool(api, nodes[SEG_FIELDS["clothing"]], False)

    if lora_name:
        apply_lora(api, name=lora_name, strength=lora_strength, only=lora_only,
                   slot=lora_slot, nodes=nodes)

    apply_modules(api, modules, portrait, nodes)
    apply_seed(api, seed, nodes)

    if prefix:
        for key in ("saveimage", "imagesave"):
            node = api.get(str(nodes[key]))
            if not node:
                continue
            inputs = node.setdefault("inputs", {})
            if "filename_prefix" in inputs:
                inputs["filename_prefix"] = prefix
            if "filename_number_start" in inputs:
                inputs["filename_number_start"] = "false"

    if share_format:
        sf = str(share_format).strip().lower()
        if sf == "jpeg":
            sf = "jpg"
        if sf in ("png", "jpg", "webp"):
            img_save = api.get(str(nodes["imagesave"]))
            if img_save and isinstance(img_save.get("inputs"), dict):
                ins = img_save["inputs"]
                if "extension" in ins or img_save.get("class_type") == "Image Save":
                    ins["extension"] = sf
                    if sf in ("jpg", "webp"):
                        q = max(50, min(100, int(share_quality or 95)))
                        ins["quality"] = q
                        if sf == "jpg":
                            ins["optimize_image"] = "true"
                        elif sf == "webp":
                            ins["lossless_webp"] = "false"
    return api


# ComfyUI / rgthree 标准随机种子上限（2^50 = 1125899906842624，15 位 JS 安全整数，避免前端精度截断成 ...000）
MAX_COMFY_SEED = 1125899906842624


def random_seed(rng: random.Random | None = None) -> int:
    rng = rng or random.Random()
    return rng.randint(1, MAX_COMFY_SEED)
