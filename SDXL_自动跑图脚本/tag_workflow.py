"""把 API 格式的 ComfyUI 工作流当模板，往固定节点里注入 tag / 种子 / 文件名前缀。

模板 = ComfyUI 里「保存（API 格式）」导出的 json（dict：节点 id -> {class_type, inputs}）。
本模块只用标准库。
"""
from __future__ import annotations

import copy
import json
import random
import re
from pathlib import Path

# 与“SDXL_分区提示词.json”对应：②人物特征 ③人物服饰 ④人物动作 ⑤场景 ⑥补充词 ①质量 负面 种子 保存
DEFAULT_NODES = {
    "quality": 26,
    "character": 27,
    "clothing": 28,
    "action": 29,
    "scene": 30,
    "extra": 31,
    "negative": 32,
    "seed": 5,
    "saveimage": 56,
    "imagesave": 55,
    "lora": 17,
    "canvas": 6,        # EmptyLatentImage：基础分辨率，竖图/横图就是换它的宽高
}

TEXT_FIELDS = ("quality", "character", "clothing", "action", "scene", "extra")


class TemplateError(RuntimeError):
    pass


def _read_json(path: str | Path) -> dict:
    p = Path(path)
    if not p.is_file():
        raise TemplateError(f"找不到工作流文件：{p}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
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
            "这个文件是 ComfyUI 的「界面工作流」而不是「API 工作流」。\n"
            "请在 ComfyUI 里打开该工作流 → 顶部菜单「工作流 / Workflow」→ 勾选「导出（API）/ Export (API)」"
            "（旧版：设置里打开 Dev Mode 后点「保存（API 格式）」），把导出的 json 放到本脚本目录，"
            "在设置里指向它。"
        )
    return data


def node_text(node: dict) -> str | None:
    """取文本节点的字符串值（PrimitiveString* 用 value，CLIPTextEncode 用 text）。"""
    inputs = node.get("inputs") or {}
    for key in ("value", "text", "string"):
        val = inputs.get(key)
        if isinstance(val, str):
            return val
    return None


def validate_template(template: dict, nodes: dict | None = None) -> list[str]:
    """返回缺失/不对的节点说明；空列表表示可用。"""
    nodes = nodes or DEFAULT_NODES
    problems = []
    for key in ("action", "seed"):
        nid = str(nodes[key])
        if nid not in template:
            problems.append(f"模板里找不到「{key}」节点 {nid}")
    for key in ("quality", "character", "clothing", "scene", "extra"):
        nid = str(nodes[key])
        node = template.get(nid)
        if node is None:
            problems.append(f"模板里找不到「{key}」节点 {nid}")
        elif node_text(node) is None:
            problems.append(f"节点 {nid}（{key}）不是文本节点，取不到 value")
    seed_node = template.get(str(nodes["seed"]))
    if seed_node is not None and "seed" not in (seed_node.get("inputs") or {}):
        problems.append(f"节点 {nodes['seed']} 里没有 seed 输入，无法随机种子")
    return problems


def template_summary(template: dict, nodes: dict | None = None) -> dict:
    nodes = nodes or DEFAULT_NODES
    out = {}
    for key in TEXT_FIELDS:
        node = template.get(str(nodes[key]))
        out[key] = node_text(node) if node else None
    seed_node = template.get(str(nodes["seed"]))
    out["steps"] = None
    if seed_node:
        inputs = seed_node.get("inputs") or {}
        out["steps"] = inputs.get("steps")
        out["cfg"] = inputs.get("cfg")
        out["sampler"] = inputs.get("sampler_name")
    return out


def ui_text_defaults(ui_workflow_path: str | Path, nodes: dict | None = None) -> dict:
    """从 ComfyUI 界面工作流里读 ①②③⑤⑥ 的当前文本，保持和用户在界面里改的一致。"""
    nodes = nodes or DEFAULT_NODES
    data = _read_json(ui_workflow_path)
    if is_api_format(data):
        return {}
    by_id = {}
    for n in data.get("nodes", []):
        by_id[str(n.get("id"))] = n
    out = {}
    for key in ("quality", "character", "clothing", "scene", "extra"):
        n = by_id.get(str(nodes[key]))
        if not n:
            continue
        widgets = n.get("widgets_values")
        if isinstance(widgets, list) and widgets and isinstance(widgets[0], str):
            out[key] = widgets[0]
    return out


def _set_text(api: dict, nid: int, text: str) -> bool:
    node = api.get(str(nid))
    if not node:
        return False
    inputs = node.setdefault("inputs", {})
    for key in ("value", "text"):
        if key in inputs or key == "value":
            inputs[key] = text
            return True
    inputs["value"] = text
    return True


UPSCALER_TYPES = {"ImageUpscaleWithModel", "ImageScaleBy", "ImageScale", "UpscaleImage"}


def pre_upscale_ref(api: dict, save_ids: tuple[int, ...]) -> list | None:
    """顺着保存节点的 images 输入往上找，跳过末端超分链路，返回超分前的图像引用。"""
    for sid in save_ids:
        node = api.get(str(sid))
        if not node:
            continue
        ref = (node.get("inputs") or {}).get("images")
        hops = 0
        while isinstance(ref, list) and ref and hops < 8:
            src = api.get(str(ref[0]))
            if not src or src.get("class_type") not in UPSCALER_TYPES:
                return ref
            ref = (src.get("inputs") or {}).get("image")
            hops += 1
    return None


BASE_LATENT_TYPES = {"EmptyLatentImage", "EmptySD3LatentImage", "EmptyImage"}
SAMPLER_TYPES = {"KSampler", "KSamplerAdvanced"}
DECODE_TYPES = {"VAEDecode", "VAEDecodeTiled"}


def _refs(node: dict) -> list[str]:
    """取出一个节点 inputs 里所有「连线上游」的节点 id。"""
    out = []
    for val in (node.get("inputs") or {}).values():
        if isinstance(val, list) and val and isinstance(val[0], (str, int)):
            out.append(str(val[0]))
    return out


def reachable(api: dict, roots) -> set[str]:
    """从 roots 往上溯源，返回需要的全部节点 id。"""
    seen: set[str] = set()
    stack = [str(r) for r in roots]
    while stack:
        nid = stack.pop()
        if nid in seen or nid not in api:
            continue
        seen.add(nid)
        stack.extend(_refs(api[nid]))
    return seen


def find_base_decode(api: dict) -> str | None:
    """找到「基础采样」那一路的 VAEDecode（latent 直接来自空 latent + denoise≈1）。"""
    for nid, node in api.items():
        if node.get("class_type") not in SAMPLER_TYPES:
            continue
        inputs = node.get("inputs") or {}
        latent = inputs.get("latent_image")
        if not isinstance(latent, list) or not latent:
            continue
        src = api.get(str(latent[0])) or {}
        try:
            denoise = float(inputs.get("denoise", 1.0))
        except (TypeError, ValueError):
            denoise = 1.0
        if src.get("class_type") in BASE_LATENT_TYPES and denoise >= 0.99:
            for vid, vnode in api.items():
                if vnode.get("class_type") not in DECODE_TYPES:
                    continue
                samples = (vnode.get("inputs") or {}).get("samples")
                if isinstance(samples, list) and samples and str(samples[0]) == nid:
                    return vid
    return None


def apply_super_fast(api: dict, nodes: dict | None = None) -> bool:
    """只保留基础生图：保存节点直接接基础解码，其余分支（高清/细化/超分/预览）全删掉。"""
    nodes = nodes or DEFAULT_NODES
    decode = find_base_decode(api)
    if not decode:
        return False

    img_save = api.get(str(nodes["imagesave"]))
    if img_save is None:
        return False
    img_save.setdefault("inputs", {})["images"] = [decode, 0]

    file_save = api.get(str(nodes["saveimage"]))
    if file_save is not None:
        file_save.setdefault("inputs", {})["images"] = [str(nodes["imagesave"]), 0]

    keep = reachable(api, [nodes["saveimage"], nodes["imagesave"]])
    for nid in list(api):
        if nid not in keep:
            del api[nid]
    return True


def canvas_sizes(template: dict, nodes: dict | None = None) -> tuple[tuple[int, int], tuple[int, int]]:
    """返回 (竖图尺寸, 横图尺寸)。基于模板里的宽高，长边 / 短边互换。"""
    nodes = nodes or DEFAULT_NODES
    node = template.get(str(nodes.get("canvas", 6)))
    ins = (node or {}).get("inputs") or {}
    w = int(ins.get("width") or 1024)
    h = int(ins.get("height") or 1536)
    short, long_ = min(w, h), max(w, h)
    return (short, long_), (long_, short)


def canvas_state(template: dict, nodes: dict | None = None) -> bool:
    """模板当前是不是竖图。"""
    nodes = nodes or DEFAULT_NODES
    node = template.get(str(nodes.get("canvas", 6)))
    ins = (node or {}).get("inputs") or {}
    return int(ins.get("height") or 0) >= int(ins.get("width") or 0)


def apply_canvas(api: dict, portrait: bool, nodes: dict | None = None) -> dict:
    """按竖图/横图设置 EmptyLatentImage 的宽高（调用前先算好两种尺寸）。"""
    nodes = nodes or DEFAULT_NODES
    node = api.get(str(nodes.get("canvas", 6)))
    if not node:
        return api
    ins = node.setdefault("inputs", {})
    w = int(ins.get("width") or 1024)
    h = int(ins.get("height") or 1536)
    short, long_ = min(w, h), max(w, h)
    ins["width"], ins["height"] = (short, long_) if portrait else (long_, short)
    return api


def slug(text: str, limit: int = 40) -> str:
    text = re.sub(r"[\\/:*?\"<>|\r\n\t]+", "_", text or "")
    text = re.sub(r"\s+", "_", text).strip("._")
    return (text or "group")[:limit]


def lora_slots(api: dict, nodes: dict | None = None) -> dict[str, dict]:
    """读出 Power Lora Loader 里的各个槽位（lora_1、lora_2…）。"""
    nodes = nodes or DEFAULT_NODES
    node = api.get(str(nodes["lora"]))
    if not node:
        return {}
    inputs = node.get("inputs") or {}
    return {k: v for k, v in inputs.items() if k.startswith("lora_") and isinstance(v, dict)}


def lora_summary(api: dict, nodes: dict | None = None) -> list[tuple[str, str, bool, float]]:
    """[(槽位, lora 名, 是否启用, 强度)]，给界面显示用。"""
    out = []
    for key, val in lora_slots(api, nodes).items():
        out.append((key, str(val.get("lora") or ""), bool(val.get("on")), float(val.get("strength") or 1)))
    return sorted(out, key=lambda x: x[0])


def apply_lora(api: dict, *, name: str | None = None, strength: float = 1.0,
               only: bool = False, slot: str | None = None,
               nodes: dict | None = None) -> dict:
    """把角色 LoRA 写进 Power Lora Loader；only=True 时关掉其它槽位。"""
    nodes = nodes or DEFAULT_NODES
    node = api.get(str(nodes["lora"]))
    if node is None or not name:
        return api
    inputs = node.setdefault("inputs", {})
    slots = [k for k in inputs if k.startswith("lora_") and isinstance(inputs[k], dict)]
    if slot and slot.startswith("lora_"):
        target = slot
    else:
        target = sorted(slots)[0] if slots else "lora_1"
    inputs[target] = {"on": True, "lora": name, "strength": float(strength)}
    if only:
        for key in slots:
            if key != target and isinstance(inputs[key], dict):
                inputs[key]["on"] = False
    return api


def apply_texts(api: dict, texts: dict, nodes: dict | None = None) -> dict:
    """把 {quality/character/clothing/scene/extra: 文本} 写进对应节点（None 跳过）。"""
    nodes = nodes or DEFAULT_NODES
    for key in ("quality", "character", "clothing", "scene", "extra"):
        if key in texts and texts[key] is not None:
            _set_text(api, nodes[key], texts[key])
    return api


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
    fast_mode: bool = False,
    super_fast: bool = False,
    portrait: bool | None = None,
    lora_name: str | None = None,
    lora_strength: float = 1.0,
    lora_only: bool = False,
    lora_slot: str | None = None,
    texts: dict | None = None,
    share_format: str | None = None,
    share_quality: int | None = None,
    node_overrides: dict | None = None,
    nodes: dict | None = None,
) -> dict:
    """复制模板并写入本次的 tag 串 / 种子 / 文件名前缀。"""
    nodes = nodes or DEFAULT_NODES
    api = copy.deepcopy(template)
    apply_node_overrides(api, node_overrides)

    _set_text(api, nodes["action"], action_text)

    texts = texts or {}
    apply_texts(api, texts, nodes)
    if clear_clothing:
        _set_text(api, nodes["clothing"], "")

    seed_node = api.get(str(nodes["seed"]))
    if seed_node is not None:
        seed_node.setdefault("inputs", {})["seed"] = int(seed)

    if lora_name:
        apply_lora(api, name=lora_name, strength=lora_strength, only=lora_only,
                   slot=lora_slot, nodes=nodes)

    if portrait is not None:
        apply_canvas(api, bool(portrait), nodes)

    if super_fast:
        if not apply_super_fast(api, nodes):
            fast_mode = True        # 找不到基础解码链就退回「跳过末端超分」

    if fast_mode:
        node = api.get(str(nodes["imagesave"]))
        if node is not None:
            ref = pre_upscale_ref(api, (nodes["imagesave"], nodes["saveimage"]))
            if ref:
                node.setdefault("inputs", {})["images"] = ref
                save = api.get(str(nodes["saveimage"]))
                if save is not None and "images" in (save.get("inputs") or {}):
                    save["inputs"]["images"] = [str(nodes["imagesave"]), 0]

    if prefix:
        for key in ("saveimage", "imagesave"):
            node = api.get(str(nodes[key]))
            if not node:
                continue
            inputs = node.setdefault("inputs", {})
            if "filename_prefix" in inputs:
                inputs["filename_prefix"] = prefix
            # Image Save 默认是「0001_前缀」，改成「前缀_0001」才能让文件名以 auto 开头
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
