"""ComfyUI 工作流节点与模型深度体检模块（ANIMA / SDXL 通用，纯标准库）。

核心能力：
1. 同时兼容 ComfyUI V1 列表格式与 V3 `COMBO` 对象格式（如 UpscaleModelLoader）；
2. 按 ComfyUI `/prompt` 的严格精确匹配规则校验所有底模/UNET/CLIP/VAE/超分/检测器/枚举参数，
   彻底消除「检测通过但一跑图就报 value_not_in_list」的问题；
3. 支持 `node_overrides`（用户在 GUI 或 ComfyUI 网页端同步的模型与节点覆盖参数）；
4. 当本地已下载同名/相近名模型但路径或命名不同时，自动给出智能匹配建议。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
import re
from typing import Any

from tag_engine import ComfyClient, ComfyError
from tag_workflow import effective_template, load_api_template, lora_summary, validate_template


KNOWN_NODE_PACKS: dict[str, tuple[str, str]] = {
    "Power Lora Loader (rgthree)": ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy"),
    "Seed (rgthree)": ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy"),
    "FaceDetailer": ("ComfyUI-Impact-Pack", "https://github.com/ltdrdata/ComfyUI-Impact-Pack"),
    "UltralyticsDetectorProvider": ("ComfyUI-Impact-Subpack", "https://github.com/ltdrdata/ComfyUI-Impact-Subpack"),
    "Image Save": ("was-node-suite-comfyui", "https://github.com/WASasquatch/was-node-suite-comfyui"),
    "Switch any [Crystools]": ("ComfyUI-Crystools", "https://github.com/crystian/ComfyUI-Crystools"),
    "Switch image [Crystools]": ("ComfyUI-Crystools", "https://github.com/crystian/ComfyUI-Crystools"),
    "Switch string [Crystools]": ("ComfyUI-Crystools", "https://github.com/crystian/ComfyUI-Crystools"),
    "AnimaTagSections": ("ANIMA 分段标签整理与 Tiefsee 元数据本地自定义节点", ""),
    "AnimaSaveWithTags": ("ANIMA 分段标签整理与 Tiefsee 元数据本地自定义节点", ""),
    "PreviewAny": ("comfy-core 内置节点（请更新 ComfyUI 至较新版本）", ""),
}

# class_type -> (input_field, zh_kind, en_kind, folder_hint)
MODEL_LOADERS: dict[str, tuple[str, str, str, str]] = {
    "CheckpointLoaderSimple": ("ckpt_name", "主模型 (Checkpoint)", "Base Checkpoint", "models/checkpoints"),
    "UNETLoader": ("unet_name", "扩散模型 (UNET)", "Diffusion UNET", "models/diffusion_models"),
    "CLIPLoader": ("clip_name", "文本编码器 (CLIP)", "Text Encoder (CLIP)", "models/text_encoders"),
    "DualCLIPLoader": ("clip_name1", "双文本编码器 (CLIP)", "Dual CLIP", "models/text_encoders"),
    "VAELoader": ("vae_name", "VAE 模型", "VAE Model", "models/vae"),
    "UpscaleModelLoader": ("model_name", "超分放大模型", "Upscale Model", "models/upscale_models"),
    "UltralyticsDetectorProvider": ("model_name", "目标检测模型 (BBOX)", "Detector Model (BBOX)", "models/ultralytics"),
}


@dataclass
class DoctorReport:
    server_url: str
    template_name: str
    server_ok: bool = False
    server_version: str = ""
    server_error: str = ""
    template_errors: list[str] = field(default_factory=list)
    total_node_types: int = 0
    missing_nodes: list[dict[str, str]] = field(default_factory=list)
    missing_models: list[dict[str, Any]] = field(default_factory=list)
    invalid_params: list[dict[str, Any]] = field(default_factory=list)
    missing_loras: list[str] = field(default_factory=list)
    available_loras: list[str] = field(default_factory=list)
    model_nodes: list[dict[str, Any]] = field(default_factory=list)
    installed_node_count: int = 0
    warnings: list[str] = field(default_factory=list)
    object_info: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def ready(self) -> bool:
        return (
            self.server_ok
            and not self.template_errors
            and not self.missing_nodes
            and not self.missing_models
            and not self.invalid_params
        )

    @property
    def has_missing_deps(self) -> bool:
        return bool(self.missing_nodes or self.missing_models or self.invalid_params or self.missing_loras)


def extract_input_choices(obj_info: dict, class_type: str, field_name: str) -> list[str] | None:
    """从 /object_info 提取字段的可选列表（同时兼容 V1 list 与 V3 COMBO）。"""
    node = obj_info.get(class_type)
    if not isinstance(node, dict):
        return None
    inp = node.get("input") or {}
    for group in ("required", "optional"):
        spec = (inp.get(group) or {}).get(field_name)
        if isinstance(spec, list) and spec:
            if isinstance(spec[0], list):
                return [str(x) for x in spec[0]]
            if spec[0] == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
                opts = spec[1].get("options")
                if isinstance(opts, list):
                    return [str(x) for x in opts]
    return None


def _norm_model_name(name: str) -> str:
    return name.replace("\\", "/").strip().lower()


def _stem_tokens(name: str) -> str:
    base = Path(name.replace("\\", "/")).stem.lower()
    return re.sub(r"[^a-z0-9]+", "", base)


def suggest_best_choice(target: str, choices: list[str]) -> str:
    """当模板里的模型名在本地不完全匹配时，从 ComfyUI 本地列表推荐最接近的一项。"""
    if not target or not choices:
        return ""
    if target in choices:
        return target
    t_norm = _norm_model_name(target)
    t_base = Path(t_norm).name
    t_stem = _stem_tokens(target)

    # 1. Exact case/slash-insensitive full path match
    for c in choices:
        if _norm_model_name(c) == t_norm:
            return c
    # 2. Same filename placed inside a subfolder (e.g., SDXL\waiNSFWIllustrious_v140.safetensors)
    for c in choices:
        if Path(_norm_model_name(c)).name == t_base:
            return c
    # 3. Same alphanumeric stem (e.g., anima_baseV10 vs anima-base-v1.0)
    if t_stem:
        for c in choices:
            if _stem_tokens(c) == t_stem:
                return c

    # 4. Fuzzy similarity on normalized stem + basename
    best_score = 0.0
    best_choice = ""
    for c in choices:
        c_stem = _stem_tokens(c)
        c_base = Path(_norm_model_name(c)).name
        s1 = SequenceMatcher(None, t_stem, c_stem).ratio() if (t_stem and c_stem) else 0.0
        s2 = SequenceMatcher(None, t_base, c_base).ratio()
        score = max(s1, s2)
        # Bonus if both share key prefix like "anima", "illustrious", "esrgan", "face", "hand", "eyes", "qwen"
        for kw in ("turbo", "anima", "illustrious", "noob", "esrgan", "face", "hand", "eye", "qwen"):
            if kw in t_stem and kw in c_stem:
                score += 0.12
        if score > best_score:
            best_score = score
            best_choice = c
    return best_choice if best_score >= 0.48 else ""


def diagnose_environment(server_url: str, template_path: str | Path,
                         override_lora: str = "", timeout: float = 8.0,
                         node_overrides: dict | None = None) -> DoctorReport:
    p = Path(template_path)
    rep = DoctorReport(server_url=server_url.strip(), template_name=p.name)

    raw_tpl: dict[str, Any] | None = None
    tpl: dict[str, Any] | None = None
    try:
        raw_tpl = load_api_template(p)
        tpl = effective_template(raw_tpl, node_overrides)
        rep.template_errors = validate_template(tpl)
    except Exception as exc:
        rep.template_errors = [str(exc)]

    client = ComfyClient(rep.server_url, timeout=timeout)
    try:
        st = client.stats()
        rep.server_ok = True
        rep.server_version = str((st.get("system") or {}).get("comfyui_version") or "?")
    except ComfyError as exc:
        rep.server_error = str(exc)
        return rep

    try:
        all_info = client.get_json("/object_info")
        if not isinstance(all_info, dict):
            all_info = {}
    except ComfyError as exc:
        rep.warnings.append(f"读取 /object_info 失败：{exc}")
        return rep

    rep.object_info = all_info
    rep.installed_node_count = len(all_info)

    lora_choices = extract_input_choices(all_info, "LoraLoader", "lora_name")
    if lora_choices is not None:
        rep.available_loras = sorted(lora_choices)

    if not tpl or not raw_tpl:
        return rep

    used_classes = sorted({
        str(n.get("class_type") or "")
        for n in tpl.values()
        if isinstance(n, dict) and n.get("class_type")
    })
    rep.total_node_types = len(used_classes)
    for ct in used_classes:
        if ct not in all_info:
            pack, url = KNOWN_NODE_PACKS.get(ct, ("请在 ComfyUI Manager 中搜索该节点名", ""))
            rep.missing_nodes.append({"class_type": ct, "pack": pack, "url": url})

    # Inspect every model loader node (exact match against ComfyUI's live options!)
    seen_missing_models: set[tuple[str, str, str]] = set()
    for nid, node in sorted(tpl.items(), key=lambda kv: (int(kv[0]) if str(kv[0]).isdigit() else 999999, str(kv[0]))):
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        title = str((node.get("_meta") or {}).get("title") or ct)
        ins = node.get("inputs") or {}

        if ct in MODEL_LOADERS:
            field_name, kind_cn, kind_en, folder_hint = MODEL_LOADERS[ct]
            val = ins.get(field_name)
            orig_val = ((raw_tpl.get(str(nid)) or {}).get("inputs") or {}).get(field_name, val)
            if not isinstance(val, str) or not val.strip():
                continue
            choices = extract_input_choices(all_info, ct, field_name)
            if choices is None:
                status = "missing_node" if ct not in all_info else "unknown"
                rep.model_nodes.append({
                    "node_id": str(nid),
                    "title": title,
                    "class_type": ct,
                    "field": field_name,
                    "kind": kind_cn,
                    "kind_en": kind_en,
                    "folder": folder_hint,
                    "current": val,
                    "template_default": str(orig_val or val),
                    "status": status,
                    "suggestion": "",
                    "choices": [],
                })
                continue

            exact_ok = val in choices
            suggestion = "" if exact_ok else suggest_best_choice(val, choices)
            status = "ok" if exact_ok else "mismatch"
            rep.model_nodes.append({
                "node_id": str(nid),
                "title": title,
                "class_type": ct,
                "field": field_name,
                "kind": kind_cn,
                "kind_en": kind_en,
                "folder": folder_hint,
                "current": val,
                "template_default": str(orig_val or val),
                "status": status,
                "suggestion": suggestion,
                "choices": choices,
            })
            if not exact_ok:
                key = (str(nid), kind_cn, val)
                if key not in seen_missing_models:
                    seen_missing_models.add(key)
                    rep.missing_models.append({
                        "node_id": str(nid),
                        "title": title,
                        "class_type": ct,
                        "field": field_name,
                        "kind": kind_cn,
                        "kind_en": kind_en,
                        "name": val,
                        "folder": folder_hint,
                        "suggestion": suggestion,
                        "choices_count": len(choices),
                    })
            continue

        # Also validate any OTHER combo/enum inputs on installed nodes (e.g., sampler_name / scheduler)
        if ct not in all_info:
            continue
        for fk, fv in ins.items():
            if not isinstance(fv, str):
                continue
            choices = extract_input_choices(all_info, ct, fk)
            if choices is None or not choices:
                continue
            if fv not in choices:
                sug = suggest_best_choice(fv, choices)
                rep.invalid_params.append({
                    "node_id": str(nid),
                    "title": title,
                    "class_type": ct,
                    "field": fk,
                    "value": fv,
                    "suggestion": sug,
                })

    if lora_choices is not None:
        lora_set = set(lora_choices)
        targets: list[str] = []
        if (override_lora or "").strip():
            targets.append(override_lora.strip())
        else:
            for _, lname, on, _ in lora_summary(tpl):
                if on and lname:
                    targets.append(lname)
        for lname in targets:
            if lname not in lora_set:
                rep.missing_loras.append(lname)

    return rep


def format_doctor_report(rep: DoctorReport, lang: str = "zh") -> str:
    en = (lang == "en")
    lines = [
        f"ComfyUI URL: {rep.server_url}" if en else f"ComfyUI 接口：{rep.server_url}",
        f"Workflow Template: {rep.template_name}" if en else f"工作流模板：{rep.template_name}",
    ]
    if not rep.server_ok:
        lines.append(f"✗ Cannot connect to ComfyUI: {rep.server_error}" if en else f"✗ 无法连接 ComfyUI：{rep.server_error}")
        return "\n".join(lines)

    lines.append(
        f"✓ ComfyUI Connected (v{rep.server_version}, {rep.installed_node_count} node types)"
        if en else f"✓ ComfyUI 已连接（v{rep.server_version}，已装节点 {rep.installed_node_count} 类）"
    )
    if rep.template_errors:
        lines.append("\n[Template Structure Issues]" if en else "\n【模板结构问题】")
        for err in rep.template_errors:
            lines.append(f"  ✗ {err}")

    if rep.missing_nodes:
        lines.append(
            f"\n[Missing Custom Nodes ({len(rep.missing_nodes)})] — Install via ComfyUI Manager:"
            if en else f"\n【缺失自定义节点（{len(rep.missing_nodes)} 项）】— 请在 ComfyUI Manager 安装："
        )
        for item in rep.missing_nodes:
            url_part = f" ({item['url']})" if item["url"] else ""
            lines.append(f"  ✗ {item['class_type']}  →  {item['pack']}{url_part}")
    else:
        lines.append(
            f"✓ All {rep.total_node_types} required node types are installed"
            if en else f"✓ 工作流所需全部 {rep.total_node_types} 类节点均已安装"
        )

    if rep.missing_models:
        lines.append(
            f"\n[Model Name Mismatch / Missing ({len(rep.missing_models)})] — Open 'Workflow & Models' to pick your local file:"
            if en else f"\n【模型缺失或名称不匹配（{len(rep.missing_models)} 项）】— 点下方「工作流/模型设置」可直接改选本机已下载的模型："
        )
        for m in rep.missing_models:
            kind = m.get("kind_en") if en else m.get("kind")
            sug = m.get("suggestion") or ""
            if sug:
                hint = f"  → Suggested: {sug}" if en else f"  → 检测到本机相近模型：{sug}"
            else:
                hint = f"  (folder: {m['folder']})" if en else f"  （目录：{m['folder']}）"
            lines.append(f"  ✗ [#{m['node_id']} {kind}] {m['name']}{hint}")
    else:
        lines.append(
            "✓ All models (Checkpoint / UNET / CLIP / VAE / Upscaler / Detectors) match exactly"
            if en else "✓ 工作流引用的底模、CLIP、VAE、超分与检测器名称全部精确匹配"
        )

    if rep.invalid_params:
        lines.append(
            f"\n[Invalid Node Parameter Values ({len(rep.invalid_params)})]:"
            if en else f"\n【节点参数值不在 ComfyUI 可选列表中（{len(rep.invalid_params)} 项）】：")
        for ip in rep.invalid_params:
            sug = f" → {ip['suggestion']}" if ip.get("suggestion") else ""
            lines.append(f"  ✗ [#{ip['node_id']} {ip['class_type']}.{ip['field']}] {ip['value']}{sug}")

    if rep.missing_loras:
        lines.append(
            f"\n[Missing LoRA ({len(rep.missing_loras)})] — Select your own LoRA below or in main UI:"
            if en else f"\n【缺失 LoRA（{len(rep.missing_loras)} 项）】— 可在下方或主界面切换为你自己的 LoRA："
        )
        for lr in rep.missing_loras:
            lines.append(f"  ⚠ {lr}")
    else:
        lines.append(
            "✓ Active Character LoRA is available"
            if en else "✓ 当前角色 LoRA 可用（或未覆盖模板）"
        )

    for w in rep.warnings:
        lines.append(f"⚠ {w}")

    return "\n".join(lines)
