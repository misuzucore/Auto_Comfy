"""ComfyUI 工作流节点与模型深度体检模块（纯标准库，面向 GitHub 发行版首次引导与排障）。

检查项：
1. ComfyUI 服务可达性与版本；
2. 模板中全部节点 class_type 是否已安装（自动匹配缺失插件包名与 GitHub 仓库）；
3. 模板引用的 Checkpoint / UNET / CLIP / VAE / 超分模型 / Ultralytics 检测器 / LoRA 是否存在；
4. 返回结构化体检报告及可复制安装清单，方便一键跳转 ComfyUI 网页端安装。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

from tag_engine import ComfyClient, ComfyError
from tag_workflow import load_api_template, lora_summary, validate_template


# 常见第三方自定义节点 → 插件包名 + ComfyUI-Manager 搜索名 + GitHub 地址
KNOWN_NODE_PACKS: dict[str, tuple[str, str]] = {
    "Power Lora Loader (rgthree)": ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy"),
    "Seed (rgthree)": ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy"),
    "FaceDetailer": ("ComfyUI-Impact-Pack", "https://github.com/ltdrdata/ComfyUI-Impact-Pack"),
    "UltralyticsDetectorProvider": ("ComfyUI-Impact-Subpack", "https://github.com/ltdrdata/ComfyUI-Impact-Subpack"),
    "Image Save": ("was-node-suite-comfyui", "https://github.com/WASasquatch/was-node-suite-comfyui"),
    "Switch any [Crystools]": ("ComfyUI-Crystools", "https://github.com/crystian/ComfyUI-Crystools"),
    "Switch image [Crystools]": ("ComfyUI-Crystools", "https://github.com/crystian/ComfyUI-Crystools"),
    "Switch string [Crystools]": ("ComfyUI-Crystools", "https://github.com/crystian/ComfyUI-Crystools"),
}

# 模型加载节点 → (字段名, 中文分类, ComfyUI models 子目录提示)
MODEL_LOADERS: dict[str, tuple[str, str, str]] = {
    "CheckpointLoaderSimple": ("ckpt_name", "主模型 (Checkpoint)", "models/checkpoints"),
    "UNETLoader": ("unet_name", "扩散模型 (UNET/Diffusion)", "models/diffusion_models"),
    "CLIPLoader": ("clip_name", "文本编码器 (CLIP)", "models/text_encoders"),
    "VAELoader": ("vae_name", "VAE 模型", "models/vae"),
    "UpscaleModelLoader": ("model_name", "超分放大模型", "models/upscale_models"),
    "UltralyticsDetectorProvider": ("model_name", "目标检测模型 (BBOX)", "models/ultralytics"),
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
    missing_models: list[dict[str, str]] = field(default_factory=list)
    missing_loras: list[str] = field(default_factory=list)
    available_loras: list[str] = field(default_factory=list)
    installed_node_count: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return (
            self.server_ok
            and not self.template_errors
            and not self.missing_nodes
            and not self.missing_models
        )

    @property
    def has_missing_deps(self) -> bool:
        return bool(self.missing_nodes or self.missing_models or self.missing_loras)


def _extract_choices(obj_info: dict, class_type: str, field_name: str) -> set[str] | None:
    node = obj_info.get(class_type)
    if not isinstance(node, dict):
        return None
    inp = node.get("input") or {}
    for group in ("required", "optional"):
        spec = (inp.get(group) or {}).get(field_name)
        if isinstance(spec, list) and spec and isinstance(spec[0], list):
            return {str(x) for x in spec[0]}
    return None


def _norm_model_name(name: str) -> str:
    return name.replace("\\", "/").strip().lower()


def diagnose_environment(server_url: str, template_path: str | Path,
                         override_lora: str = "", timeout: float = 8.0) -> DoctorReport:
    """全面诊断 ComfyUI 服务、工作流节点、所有模型/检测器与 LoRA。"""
    p = Path(template_path)
    rep = DoctorReport(server_url=server_url.strip(), template_name=p.name)

    # 1. 读取并校验本地 API 模板
    tpl: dict[str, Any] | None = None
    try:
        tpl = load_api_template(p)
        rep.template_errors = validate_template(tpl)
    except Exception as exc:
        rep.template_errors = [str(exc)]

    # 2. 连接 ComfyUI 并读取 /system_stats 与 /object_info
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

    rep.installed_node_count = len(all_info)

    # 可用 LoRA 列表
    lora_choices = _extract_choices(all_info, "LoraLoader", "lora_name")
    if lora_choices is not None:
        rep.available_loras = sorted(lora_choices)

    if not tpl:
        return rep

    # 3. 逐个检查工作流用到的所有节点 class_type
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

    # 4. 逐个检查工作流引用的所有模型与检测器文件
    seen_missing_models: set[tuple[str, str]] = set()
    for nid, node in tpl.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        if ct not in MODEL_LOADERS:
            continue
        field_name, kind_cn, folder_hint = MODEL_LOADERS[ct]
        val = (node.get("inputs") or {}).get(field_name)
        if not isinstance(val, str) or not val.strip():
            continue
        choices = _extract_choices(all_info, ct, field_name)
        if choices is None:
            continue
        norm_choices = {_norm_model_name(x) for x in choices}
        if _norm_model_name(val) not in norm_choices:
            key = (kind_cn, val)
            if key not in seen_missing_models:
                seen_missing_models.add(key)
                rep.missing_models.append({
                    "node_id": str(nid),
                    "class_type": ct,
                    "kind": kind_cn,
                    "name": val,
                    "folder": folder_hint,
                })

    # 5. 检查 LoRA（优先检查用户覆盖的 LoRA，否则检查模板启用槽位）
    if lora_choices is not None:
        norm_loras = {_norm_model_name(x) for x in lora_choices}
        targets: list[str] = []
        if (override_lora or "").strip():
            targets.append(override_lora.strip())
        else:
            for _, lname, on, _ in lora_summary(tpl):
                if on and lname:
                    targets.append(lname)
        for lname in targets:
            if _norm_model_name(lname) not in norm_loras:
                rep.missing_loras.append(lname)

    return rep


def format_doctor_report(rep: DoctorReport) -> str:
    """生成清晰可读、可直接复制给用户或安装对照的体检清单。"""
    lines = [
        f"ComfyUI 接口：{rep.server_url}",
        f"工作流模板：{rep.template_name}",
    ]
    if not rep.server_ok:
        lines.append(f"✗ 无法连接 ComfyUI：{rep.server_error}")
        return "\n".join(lines)

    lines.append(f"✓ ComfyUI 已连接（v{rep.server_version}，已装节点 {rep.installed_node_count} 类）")
    if rep.template_errors:
        lines.append("\n【模板结构问题】")
        for err in rep.template_errors:
            lines.append(f"  ✗ {err}")

    if rep.missing_nodes:
        lines.append(f"\n【缺失自定义节点（{len(rep.missing_nodes)} 项）】— 请在 ComfyUI Manager 安装：")
        for item in rep.missing_nodes:
            url_part = f" ({item['url']})" if item["url"] else ""
            lines.append(f"  ✗ {item['class_type']}  →  {item['pack']}{url_part}")
    else:
        lines.append(f"✓ 工作流所需全部 {rep.total_node_types} 类节点均已安装")

    if rep.missing_models:
        lines.append(f"\n【缺失模型 / 检测器（{len(rep.missing_models)} 项）】：")
        for m in rep.missing_models:
            lines.append(f"  ✗ [{m['kind']}] {m['name']}  （放入 {m['folder']}）")
    else:
        lines.append("✓ 工作流引用的主模型、CLIP、VAE、超分与检测器均已就绪")

    if rep.missing_loras:
        lines.append(f"\n【缺失 LoRA（{len(rep.missing_loras)} 项）】— 可在下方或主界面切换为你自己的 LoRA：")
        for lr in rep.missing_loras:
            lines.append(f"  ⚠ {lr}")
    else:
        lines.append("✓ 当前角色 LoRA 可用（或未覆盖模板）")

    for w in rep.warnings:
        lines.append(f"⚠ {w}")

    return "\n".join(lines)
