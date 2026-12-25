"""ComfyUI 网页工作流双向同步与节点参数解析模块（ANIMA / SDXL 通用，纯标准库）。

核心职责：
1. 将内置 API 工作流（叠加当前 node_overrides / texts / LoRA）转换为标准 ComfyUI 网页端可打开的 UI 工作流 JSON；
2. 通过 ComfyUI 原生 `/api/userdata/workflows%2F...` 接口一键推送工作流到 ComfyUI，供用户在网页端可视化检查/修改；
3. 当用户在 ComfyUI 网页端修改底模（Checkpoint / UNET）、CLIP、VAE、超分、检测器、采样参数或提示词并 Ctrl+S 保存后，
   一键拉取并解析 Diff，精准同步回 Auto Comfy GUI（支持 UI 格式与 API 格式 JSON）。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import json
from pathlib import Path
import tempfile
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener
import uuid

from tag_engine import ComfyClient, ComfyError
from tag_workflow import DEFAULT_NODES, effective_template, is_api_format
from workflow_doctor import MODEL_LOADERS, extract_input_choices, suggest_best_choice


WIDGET_TYPES = {"COMBO", "INT", "FLOAT", "STRING", "BOOLEAN"}
CONTROL_WIDGET_FIELDS = {"seed", "noise_seed"}


@dataclass
class SyncChange:
    node_id: str
    title: str
    class_type: str
    field: str
    old_val: Any
    new_val: Any


@dataclass
class SyncResult:
    node_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    lora_name: str | None = None
    lora_strength: float | None = None
    changes: list[SyncChange] = field(default_factory=list)
    matched_nodes: int = 0
    source_label: str = ""


def default_sync_workflow_name(app_mode: str, template_path: str | Path) -> str:
    stem = Path(template_path).stem.lower()
    if app_mode == "sdxl":
        return "Auto_Comfy_SDXL.json"
    if "turbo" in stem:
        return "Auto_Comfy_ANIMA_Turbo.json"
    if stem == "workflow_api":
        return "Auto_Comfy_ANIMA_Standard.json"
    safe = "".join(ch if (ch.isalnum() or ch in "_-") else "_" for ch in Path(template_path).stem)
    return f"Auto_Comfy_{safe or 'Workflow'}.json"


def _spec_type_and_opts(spec: Any) -> tuple[Any, dict[str, Any]]:
    if not isinstance(spec, list) or not spec:
        return None, {}
    st = spec[0]
    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    return st, opts


def _is_widget_spec(spec: Any) -> bool:
    st, opts = _spec_type_and_opts(spec)
    if opts.get("forceInput") is True:
        return False
    if isinstance(st, list):
        return True
    if isinstance(st, str) and st in WIDGET_TYPES:
        return True
    return False


def _has_control_after_generate(field_name: str, spec: Any) -> bool:
    st, opts = _spec_type_and_opts(spec)
    if "control_after_generate" in opts:
        return bool(opts["control_after_generate"])
    return st == "INT" and field_name in CONTROL_WIDGET_FIELDS


def ordered_input_specs(class_type: str, object_info: dict[str, Any]) -> list[tuple[str, Any, bool]]:
    """按 ComfyUI input_order 返回节点的 [(field_name, spec, is_optional), ...]。"""
    info = object_info.get(class_type)
    if not isinstance(info, dict):
        return []
    inp = info.get("input") or {}
    order = info.get("input_order") or {}
    out: list[tuple[str, Any, bool]] = []
    for grp, is_opt in (("required", False), ("optional", True)):
        grp_dict = inp.get(grp) or {}
        if not isinstance(grp_dict, dict):
            continue
        names = order.get(grp)
        if not isinstance(names, list):
            names = list(grp_dict.keys())
        seen = set()
        for k in names:
            if k in grp_dict and k not in seen:
                seen.add(k)
                out.append((k, grp_dict[k], is_opt))
        for k, spec in grp_dict.items():
            if k not in seen:
                out.append((k, spec, is_opt))
    return out


def ordered_widget_slots(class_type: str, object_info: dict[str, Any]) -> list[tuple[str | None, Any]]:
    """返回 ComfyUI LiteGraph `widgets_values` 对应的有序槽位列表。

    普通参数返回 `(field_name, spec)`；`seed`/`noise_seed` 后紧跟的 `control_after_generate` 槽位返回 `(None, None)`。
    """
    slots: list[tuple[str | None, Any]] = []
    for fname, spec, _is_opt in ordered_input_specs(class_type, object_info):
        if not _is_widget_spec(spec):
            continue
        slots.append((fname, spec))
        if _has_control_after_generate(fname, spec):
            slots.append((None, None))
    return slots


def _default_widget_val(spec: Any) -> Any:
    st, opts = _spec_type_and_opts(spec)
    if "default" in opts:
        return opts["default"]
    if isinstance(st, list):
        return st[0] if st else ""
    if st == "COMBO":
        ch = opts.get("options") or []
        return ch[0] if ch else ""
    if st == "INT":
        return 0
    if st == "FLOAT":
        return 0.0
    if st == "BOOLEAN":
        return False
    return ""


def _coerce_value(val: Any, old_val: Any, spec: Any = None) -> Any:
    """尽量保持与 API 模板一致的数据类型（int / float / bool / str）。"""
    st, _ = _spec_type_and_opts(spec) if spec is not None else (None, {})
    if st == "BOOLEAN" or isinstance(old_val, bool):
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.strip().lower() in ("true", "1", "yes", "on")
        return bool(val)
    if st == "INT" or (isinstance(old_val, int) and not isinstance(old_val, bool)):
        try:
            return int(round(float(val)))
        except (TypeError, ValueError):
            return val
    if st == "FLOAT" or isinstance(old_val, float):
        try:
            return float(val)
        except (TypeError, ValueError):
            return val
    return val


def _extract_widgets_from_ui_node(ui_node: dict[str, Any], api_node: dict[str, Any],
                                  object_info: dict[str, Any]) -> dict[str, Any]:
    """将 ComfyUI UI 节点的 `widgets_values` 解码回 API `inputs` 字典（仅标量参数）。"""
    ct = str(ui_node.get("type") or api_node.get("class_type") or "")
    wv = ui_node.get("widgets_values")
    api_ins = api_node.get("inputs") or {}

    # 特殊节点：Power Lora Loader (rgthree)
    if ct == "Power Lora Loader (rgthree)" and isinstance(wv, list):
        out: dict[str, Any] = {}
        idx = 1
        for entry in wv:
            if isinstance(entry, dict) and "lora" in entry and "on" in entry:
                out[f"lora_{idx}"] = {
                    "on": bool(entry.get("on")),
                    "lora": str(entry.get("lora") or ""),
                    "strength": float(entry.get("strength") if entry.get("strength") is not None else 1.0),
                    "strengthTwo": entry.get("strengthTwo"),
                }
                idx += 1
        return out

    # 特殊节点：Seed (rgthree)
    if ct == "Seed (rgthree)" and isinstance(wv, list) and wv:
        return {"seed": _coerce_value(wv[0], api_ins.get("seed", 0))}

    # 若新版前端导出带 widgets_values_named（精确按字段名映射，兼容自定义节点）
    wvn = ui_node.get("widgets_values_named")
    if isinstance(wvn, dict) and wvn:
        linked_inputs = {
            str(inp.get("name"))
            for inp in (ui_node.get("inputs") or [])
            if isinstance(inp, dict) and inp.get("link") is not None
        }
        named_out: dict[str, Any] = {}
        for k, v in wvn.items():
            if k in linked_inputs or isinstance(api_ins.get(k), list):
                continue
            if k in ("control_after_generate", "USE_LAST_SEED", "PowerLoraLoaderHeaderWidget", "➕ Add Lora"):
                continue
            if k.startswith(("divider", "🎲")) or isinstance(v, (dict, list)):
                continue
            named_out[k] = _coerce_value(v, api_ins.get(k))
        if named_out:
            return named_out

    # 若 widgets_values 本身是 dict（部分新前端节点）
    if isinstance(wv, dict):
        return {k: v for k, v in wv.items() if not isinstance(v, list)}

    if not isinstance(wv, list):
        return {}

    # 常见单值节点兜底（即使 /object_info 暂时缺少该自定义节点定义）
    if ct in MODEL_LOADERS and len(wv) >= 1 and isinstance(wv[0], str):
        fld = MODEL_LOADERS[ct][0]
        res = {fld: wv[0]}
        if ct == "UNETLoader" and len(wv) >= 2 and isinstance(wv[1], str):
            res["weight_dtype"] = wv[1]
        elif ct == "CLIPLoader":
            if len(wv) >= 2 and isinstance(wv[1], str):
                res["type"] = wv[1]
            if len(wv) >= 3 and isinstance(wv[2], str):
                res["device"] = wv[2]
        return res

    if ct in ("PrimitiveStringMultiline", "PrimitiveString") and wv and isinstance(wv[0], str):
        key = "value" if "value" in api_ins else ("text" if "text" in api_ins else "value")
        return {key: wv[0]}
    if ct.startswith("Switch ") and wv and isinstance(wv[0], bool):
        return {"boolean": bool(wv[0])}

    # 通用解码：严格依照 ComfyUI /object_info 的有序槽位映射
    slots = ordered_widget_slots(ct, object_info)
    if not slots:
        return {}

    # 某些老版本 UI 工作流中，已连线的 widget 仍占槽位；以索引对齐为准，跳过连线输入
    linked_inputs = {
        str(inp.get("name"))
        for inp in (ui_node.get("inputs") or [])
        if isinstance(inp, dict) and inp.get("link") is not None
    }
    decoded: dict[str, Any] = {}
    for pos, (fname, spec) in enumerate(slots):
        if fname is None or pos >= len(wv):
            continue
        if fname in linked_inputs:
            continue
        if isinstance(api_ins.get(fname), list):
            continue
        decoded[fname] = _coerce_value(wv[pos], api_ins.get(fname), spec)
    return decoded


def _encode_widgets_for_ui_node(api_node: dict[str, Any], object_info: dict[str, Any]) -> list[Any]:
    """将 API 节点的 `inputs` 编码为 ComfyUI LiteGraph 的 `widgets_values` 列表。"""
    ct = str(api_node.get("class_type") or "")
    ins = api_node.get("inputs") or {}

    if ct == "Power Lora Loader (rgthree)":
        wv: list[Any] = [{}, {"type": "PowerLoraLoaderHeaderWidget"}]
        slots = [
            (k, v) for k, v in ins.items()
            if k.startswith("lora_") and isinstance(v, dict)
        ]
        slots.sort(key=lambda kv: int("".join(ch for ch in kv[0] if ch.isdigit()) or 0))
        for _k, v in slots:
            wv.append({
                "on": bool(v.get("on", False)),
                "lora": str(v.get("lora") or ""),
                "strength": float(v.get("strength") if v.get("strength") is not None else 1.0),
                "strengthTwo": v.get("strengthTwo"),
            })
        wv.extend([{}, ""])
        return wv

    if ct == "Seed (rgthree)":
        return [ins.get("seed", -1), "", "", "okay"]

    slots = ordered_widget_slots(ct, object_info)
    if not slots:
        return [v for v in ins.values() if not isinstance(v, list)]

    wv = []
    for fname, spec in slots:
        if fname is None:
            wv.append("fixed")
            continue
        val = ins.get(fname)
        if isinstance(val, list) or val is None:
            val = _default_widget_val(spec)
        wv.append(val)
    return wv


def _compute_layers(api: dict[str, Any]) -> dict[str, int]:
    """按有向依赖深度为所有节点分层，方便在 ComfyUI 画布上自动排版。"""
    memo: dict[str, int] = {}
    visiting: set[str] = set()

    def depth(nid: str) -> int:
        if nid in memo:
            return memo[nid]
        if nid in visiting or nid not in api:
            return 0
        visiting.add(nid)
        ins = (api.get(nid) or {}).get("inputs") or {}
        d = 0
        for v in ins.values():
            if isinstance(v, list) and v and str(v[0]) in api:
                d = max(d, depth(str(v[0])) + 1)
        visiting.discard(nid)
        memo[nid] = d
        return d

    for k in api:
        depth(str(k))
    return memo


def api_to_comfy_ui_workflow(api: dict[str, Any], object_info: dict[str, Any],
                             *, title: str = "Auto Comfy") -> dict[str, Any]:
    """把 API 工作流转换为 ComfyUI 网页端可直接打开、清晰排版的 UI 工作流 JSON。"""
    # Normalize node IDs as ints where possible
    id_map: dict[str, int] = {}
    next_id = 1
    for k in api:
        if str(k).isdigit():
            val = int(str(k))
            id_map[str(k)] = val
            next_id = max(next_id, val + 1)
    for k in api:
        if str(k) not in id_map:
            id_map[str(k)] = next_id
            next_id += 1

    layers = _compute_layers(api)
    by_layer: dict[int, list[str]] = {}
    for k in sorted(api.keys(), key=lambda x: id_map[str(x)]):
        by_layer.setdefault(layers.get(str(k), 0), []).append(str(k))

    # Build links first so every input/output socket knows its link IDs
    links: list[list[Any]] = []
    in_link_by_node_field: dict[tuple[str, str], tuple[int, str]] = {}
    out_links_by_node_slot: dict[tuple[str, int], list[int]] = {}
    link_id = 1

    # Pre-resolve output types per node
    out_meta: dict[str, tuple[list[str], list[str]]] = {}
    for k, node in api.items():
        ct = str((node or {}).get("class_type") or "")
        info = object_info.get(ct) or {}
        otypes = [str(x) for x in (info.get("output") or [])]
        onames = [str(x) for x in (info.get("output_name") or otypes)]
        if len(onames) < len(otypes):
            onames.extend(otypes[len(onames):])
        out_meta[str(k)] = (otypes, onames)

    # Pre-compute per-node input socket order so link destination slot index is exact
    node_input_entries: dict[str, list[dict[str, Any]]] = {}
    for k, node in api.items():
        ct = str((node or {}).get("class_type") or "")
        ins = (node or {}).get("inputs") or {}
        specs = ordered_input_specs(ct, object_info)
        entries: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for fname, spec, _is_opt in specs:
            is_linked = isinstance(ins.get(fname), list) and len(ins.get(fname)) >= 2
            is_wid = _is_widget_spec(spec)
            if is_wid and not is_linked:
                continue
            st, _opts = _spec_type_and_opts(spec)
            sock_type = st if isinstance(st, str) else "*"
            entry: dict[str, Any] = {"name": fname, "type": sock_type, "link": None}
            if is_wid:
                entry["widget"] = {"name": fname}
            entries.append(entry)
            seen_names.add(fname)
        # Fallback for linked inputs not listed in object_info (e.g. dynamic custom nodes)
        for fname, val in ins.items():
            if fname in seen_names:
                continue
            if isinstance(val, list) and len(val) >= 2:
                entries.append({"name": fname, "type": "*", "link": None})
                seen_names.add(fname)
        node_input_entries[str(k)] = entries

    # Wire links
    for k in sorted(api.keys(), key=lambda x: id_map[str(x)]):
        ins = (api[k] or {}).get("inputs") or {}
        entries = node_input_entries[str(k)]
        for dst_slot, entry in enumerate(entries):
            fname = entry["name"]
            val = ins.get(fname)
            if not (isinstance(val, list) and len(val) >= 2):
                continue
            src_key = str(val[0])
            if src_key not in id_map:
                continue
            src_slot = int(val[1])
            otypes, _ = out_meta.get(src_key, ([], []))
            ltype = otypes[src_slot] if 0 <= src_slot < len(otypes) else (entry.get("type") or "*")
            if entry.get("type") == "*" and ltype != "*":
                entry["type"] = ltype
            entry["link"] = link_id
            links.append([link_id, id_map[src_key], src_slot, id_map[str(k)], dst_slot, ltype])
            in_link_by_node_field[(str(k), fname)] = (link_id, ltype)
            out_links_by_node_slot.setdefault((src_key, src_slot), []).append(link_id)
            link_id += 1

    # Layout nodes cleanly in columns by topological layer (Model loaders always at top-left!)
    nodes_out: list[dict[str, Any]] = []
    col_x_step = 420
    model_bounds: list[tuple[float, float, float, float]] = []

    for layer_idx in sorted(by_layer.keys()):
        nids = by_layer[layer_idx]
        # Prioritize model loaders & prompts at the top of layer 0 for instant visibility
        def _sort_key(nid: str) -> tuple[int, int]:
            ct = str((api[nid] or {}).get("class_type") or "")
            if ct in ("CheckpointLoaderSimple", "UNETLoader", "CLIPLoader", "VAELoader"):
                return (0, id_map[nid])
            if ct in ("Power Lora Loader (rgthree)", "UpscaleModelLoader", "UltralyticsDetectorProvider"):
                return (1, id_map[nid])
            if ct.startswith("Primitive"):
                return (2, id_map[nid])
            return (3, id_map[nid])

        nids.sort(key=_sort_key)
        cur_y = 60
        x = 60 + layer_idx * col_x_step
        for nid in nids:
            node = api[nid] or {}
            ct = str(node.get("class_type") or "")
            ntitle = str((node.get("_meta") or {}).get("title") or ct)
            wv = _encode_widgets_for_ui_node(node, object_info)
            in_entries = node_input_entries[nid]
            otypes, onames = out_meta.get(nid, ([], []))
            # Ensure outputs cover any referenced slot even if object_info lacked it
            max_slot = max([s for (nk, s) in out_links_by_node_slot if nk == nid] + [len(otypes) - 1])
            out_entries = []
            for s in range(max_slot + 1):
                ot = otypes[s] if s < len(otypes) else "*"
                on = onames[s] if s < len(onames) else ot
                out_entries.append({
                    "name": on,
                    "type": ot,
                    "links": out_links_by_node_slot.get((nid, s), []),
                    "slot_index": s,
                })

            w = 340 if ct not in ("FaceDetailer", "Image Save") else 380
            h = max(90, 56 + max(len(in_entries), len(out_entries)) * 22 + min(len(wv), 14) * 26)
            if ct == "PrimitiveStringMultiline":
                h = 160
            elif ct in ("CheckpointLoaderSimple", "UNETLoader", "CLIPLoader", "VAELoader"):
                h = 110

            ui_node: dict[str, Any] = {
                "id": id_map[nid],
                "type": ct,
                "pos": [x, cur_y],
                "size": [w, h],
                "flags": {},
                "order": len(nodes_out),
                "mode": 0,
                "inputs": in_entries,
                "outputs": out_entries,
                "title": ntitle,
                "properties": {"Node name for S&R": ct},
                "widgets_values": wv,
            }
            if ct in ("CheckpointLoaderSimple", "UNETLoader"):
                ui_node["color"] = "#233"
                ui_node["bgcolor"] = "#355"
            elif ct in MODEL_LOADERS:
                ui_node["color"] = "#223"
                ui_node["bgcolor"] = "#335"

            nodes_out.append(ui_node)
            if ct in MODEL_LOADERS or ct == "Power Lora Loader (rgthree)":
                model_bounds.append((x, cur_y, x + w, cur_y + h))
            cur_y += h + 44

    groups = []
    if model_bounds:
        gx0 = min(b[0] for b in model_bounds) - 24
        gy0 = min(b[1] for b in model_bounds) - 52
        gx1 = max(b[2] for b in model_bounds) + 24
        gy1 = max(b[3] for b in model_bounds) + 24
        groups.append({
            "id": 1,
            "title": f"01｜{title} 模型与底模配置（改完按 Ctrl+S 保存后回 GUI 同步）",
            "bounding": [gx0, gy0, gx1 - gx0, gy1 - gy0],
            "color": "#3f789e",
            "font_size": 22,
            "flags": {},
        })

    return {
        "id": str(uuid.uuid4()),
        "revision": 0,
        "last_node_id": max(id_map.values(), default=0),
        "last_link_id": link_id - 1,
        "nodes": nodes_out,
        "links": links,
        "groups": groups,
        "config": {},
        "extra": {
            "auto_comfy_source": title,
            "ds": {"scale": 0.85, "offset": [40, 40]},
        },
        "version": 0.4,
    }


def _http_opener():
    return build_opener(ProxyHandler({}))


def list_comfy_workflows(server_url: str, timeout: float = 6.0) -> list[str]:
    """从 ComfyUI `/api/userdata?dir=workflows` 读取网页端全部已保存工作流名称。"""
    base = server_url.rstrip("/")
    req = Request(f"{base}/api/userdata?dir=workflows", method="GET")
    try:
        with _http_opener().open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, list):
                return sorted(str(x) for x in data if str(x).lower().endswith(".json"))
            return []
    except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise ComfyError(f"无法读取 ComfyUI 工作流列表：{exc}") from exc


def fetch_comfy_workflow(server_url: str, filename: str, timeout: float = 8.0) -> dict[str, Any]:
    """从 ComfyUI UserData 下载指定工作流 JSON（用户在网页端 Ctrl+S 保存的最新版本）。"""
    base = server_url.rstrip("/")
    rel = filename if filename.startswith("workflows/") else f"workflows/{filename}"
    enc = quote(rel, safe="")
    req = Request(f"{base}/api/userdata/{enc}", method="GET")
    try:
        with _http_opener().open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8-sig"))
            if not isinstance(data, dict):
                raise ComfyError("ComfyUI 返回的工作流不是有效 JSON 对象")
            return data
    except HTTPError as exc:
        body = exc.read().decode("utf-8", "ignore")
        raise ComfyError(f"读取工作流失败（HTTP {exc.code}）：{body[:240]}") from exc
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise ComfyError(f"读取工作流失败：{exc}") from exc


def push_comfy_workflow(server_url: str, filename: str, ui_graph: dict[str, Any],
                        timeout: float = 8.0) -> str:
    """将工作流写入 ComfyUI UserData (`workflows/<filename>`)，便于用户在 ComfyUI 网页端直接打开。"""
    base = server_url.rstrip("/")
    clean_name = Path(filename).name
    rel = f"workflows/{clean_name}"
    enc = quote(rel, safe="")
    payload = json.dumps(ui_graph, ensure_ascii=False, indent=2).encode("utf-8")
    url = f"{base}/api/userdata/{enc}?overwrite=true"
    req = Request(url, data=payload, method="POST",
                  headers={"Content-Type": "application/json"})
    try:
        with _http_opener().open(req, timeout=timeout) as resp:
            _ = resp.read()
        return clean_name
    except HTTPError as exc:
        body = exc.read().decode("utf-8", "ignore")
        raise ComfyError(f"推送工作流到 ComfyUI 失败（HTTP {exc.code}）：{body[:240]}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise ComfyError(f"推送工作流到 ComfyUI 失败：{exc}") from exc


def export_local_ui_workflow(filename: str, ui_graph: dict[str, Any]) -> Path:
    """在系统临时目录保存一份本地备份，供旧版 ComfyUI 直接拖拽打开。"""
    out_dir = Path(tempfile.gettempdir()) / "Auto_Comfy_Workflows"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / Path(filename).name
    out_path.write_text(json.dumps(ui_graph, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def _values_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) is bool(b) and type(a) is type(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-6
    return a == b


def extract_workflow_sync_diff(
    source_data: dict[str, Any],
    api_template: dict[str, Any],
    object_info: dict[str, Any],
    *,
    current_overrides: dict[str, dict[str, Any]] | None = None,
    nodes_map: dict[str, int] | None = None,
    source_label: str = "",
) -> SyncResult:
    """比对 ComfyUI 网页端工作流（UI 格式或 API 格式）与当前模板，提取所有变更参数。"""
    nodes_map = nodes_map or DEFAULT_NODES
    eff_cur = effective_template(api_template, current_overrides)
    res = SyncResult(
        node_overrides={str(k): dict(v) for k, v in (current_overrides or {}).items() if isinstance(v, dict)},
        source_label=source_label,
    )

    text_id_to_key = {
        str(nodes_map[k]): k
        for k in ("quality", "character", "clothing", "scene", "extra")
        if k in nodes_map
    }
    action_nid = str(nodes_map.get("action", ""))
    lora_nid = str(nodes_map.get("lora", ""))
    save_nids = {str(nodes_map.get("saveimage", "")), str(nodes_map.get("imagesave", ""))}
    seed_nid = str(nodes_map.get("seed", ""))
    runtime_switch_nids = {
        str(v) for k, v in nodes_map.items()
        if k.startswith(("sw_", "seg_"))
    }
    skip_fields = {"seed", "noise_seed", "filename_prefix"}

    # Build map: template_nid -> extracted scalar inputs dict
    extracted_by_nid: dict[str, dict[str, Any]] = {}

    if is_api_format(source_data):
        # API-format JSON import
        for nid, tpl_node in api_template.items():
            sn = source_data.get(str(nid))
            if isinstance(sn, dict) and sn.get("class_type") == tpl_node.get("class_type"):
                extracted_by_nid[str(nid)] = {
                    k: v for k, v in (sn.get("inputs") or {}).items()
                    if not isinstance(v, list)
                }
        # Fallback match unique model loaders if node IDs changed
        for nid, tpl_node in api_template.items():
            if str(nid) in extracted_by_nid:
                continue
            ct = str(tpl_node.get("class_type") or "")
            if ct not in MODEL_LOADERS:
                continue
            tpl_same = [k for k, n in api_template.items() if n.get("class_type") == ct]
            src_same = [n for n in source_data.values() if isinstance(n, dict) and n.get("class_type") == ct]
            if len(tpl_same) == 1 and len(src_same) == 1:
                extracted_by_nid[str(nid)] = {
                    k: v for k, v in (src_same[0].get("inputs") or {}).items()
                    if not isinstance(v, list)
                }
    elif isinstance(source_data.get("nodes"), list):
        ui_nodes = [n for n in source_data["nodes"] if isinstance(n, dict)]
        by_id = {str(n.get("id")): n for n in ui_nodes}
        for nid, tpl_node in api_template.items():
            ct = str(tpl_node.get("class_type") or "")
            un = by_id.get(str(nid))
            if un is not None and str(un.get("type") or "") == ct:
                extracted_by_nid[str(nid)] = _extract_widgets_from_ui_node(un, tpl_node, object_info)
                continue
            # Fallback for unique model loader / single sampler if ID shifted in user's UI graph
            if ct in MODEL_LOADERS:
                tpl_same = [k for k, n in api_template.items() if n.get("class_type") == ct]
                ui_same = [n for n in ui_nodes if str(n.get("type") or "") == ct]
                if len(tpl_same) == 1 and len(ui_same) == 1:
                    extracted_by_nid[str(nid)] = _extract_widgets_from_ui_node(ui_same[0], tpl_node, object_info)
    else:
        raise ComfyError("无法识别的工作流文件格式（既不是 ComfyUI 界面工作流，也不是 API 工作流）")

    res.matched_nodes = len(extracted_by_nid)

    for nid, new_ins in sorted(extracted_by_nid.items(), key=lambda kv: (int(kv[0]) if kv[0].isdigit() else 999999, kv[0])):
        tpl_node = api_template[nid]
        cur_node = eff_cur[nid]
        ct = str(tpl_node.get("class_type") or "")
        ntitle = str((tpl_node.get("_meta") or {}).get("title") or ct)
        tpl_ins = tpl_node.get("inputs") or {}
        cur_ins = cur_node.get("inputs") or {}

        # Skip dynamic runtime nodes (action prompt, save prefix, seed node)
        if nid == action_nid or nid in save_nids or nid in runtime_switch_nids or ct == "Seed (rgthree)":
            continue

        # Handle editable prompt nodes ①②③⑤⑥
        if nid in text_id_to_key:
            tkey = text_id_to_key[nid]
            for tk_field in ("value", "text", "string"):
                if tk_field in new_ins and isinstance(new_ins[tk_field], str):
                    old_txt = str(cur_ins.get(tk_field) or "")
                    new_txt = new_ins[tk_field]
                    if new_txt.strip() != old_txt.strip():
                        res.texts[tkey] = new_txt
                        res.changes.append(SyncChange(nid, ntitle, ct, f"prompt.{tkey}",
                                                      old_txt[:40], new_txt[:40]))
                    break
            continue

        # Handle Power Lora Loader active LoRA sync
        if nid == lora_nid and ct == "Power Lora Loader (rgthree)":
            active_slots = [
                (k, v) for k, v in new_ins.items()
                if k.startswith("lora_") and isinstance(v, dict) and v.get("on") and v.get("lora")
            ]
            if active_slots:
                active_slots.sort(key=lambda kv: int("".join(ch for ch in kv[0] if ch.isdigit()) or 0))
                slot_val = active_slots[0][1]
                new_lora = str(slot_val.get("lora") or "")
                new_str = float(slot_val.get("strength") or 1.0)
                old_active = ""
                for k, v in cur_ins.items():
                    if k.startswith("lora_") and isinstance(v, dict) and v.get("on") and v.get("lora"):
                        old_active = str(v.get("lora"))
                        break
                if new_lora and new_lora != old_active:
                    res.lora_name = new_lora
                    res.lora_strength = new_str
                    res.changes.append(SyncChange(nid, ntitle, ct, "lora", old_active or "—", f"{new_lora} ({new_str:g})"))
            continue

        # General scalar / model / sampler parameter diff
        for fk, new_val in new_ins.items():
            if fk in skip_fields:
                continue
            if fk not in tpl_ins and ct not in MODEL_LOADERS:
                continue
            if isinstance(tpl_ins.get(fk), list):
                continue
            if fk.startswith("lora_") or isinstance(new_val, (dict, list)):
                continue
            tpl_val = tpl_ins.get(fk)
            cur_val = cur_ins.get(fk)

            # Update override dict relative to original template
            if _values_equal(new_val, tpl_val):
                if nid in res.node_overrides:
                    res.node_overrides[nid].pop(fk, None)
                    if not res.node_overrides[nid]:
                        res.node_overrides.pop(nid, None)
            else:
                res.node_overrides.setdefault(nid, {})[fk] = new_val

            if not _values_equal(new_val, cur_val):
                res.changes.append(SyncChange(nid, ntitle, ct, fk, cur_val, new_val))

    return res


def inspect_all_nodes(api_template: dict[str, Any], node_overrides: dict[str, dict[str, Any]] | None,
                      object_info: dict[str, Any]) -> list[dict[str, Any]]:
    """生成全量节点明细列表（供「工作流与模型中心」全部节点检查与编辑使用）。"""
    eff = effective_template(api_template, node_overrides)
    rows: list[dict[str, Any]] = []
    for nid, node in sorted(eff.items(), key=lambda kv: (int(kv[0]) if str(kv[0]).isdigit() else 999999, str(kv[0]))):
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        title = str((node.get("_meta") or {}).get("title") or ct)
        ins = node.get("inputs") or {}
        tpl_ins = (api_template.get(str(nid)) or {}).get("inputs") or {}

        status = "ok"
        if object_info and ct not in object_info:
            status = "missing_node"

        params: list[dict[str, Any]] = []
        summary_parts: list[str] = []
        for k, v in ins.items():
            if isinstance(v, list):
                continue
            if isinstance(v, dict):
                if v.get("on") and v.get("lora"):
                    summary_parts.append(f"{k}={Path(str(v['lora'])).name}")
                continue
            choices = extract_input_choices(object_info, ct, k) if object_info else None
            p_ok = True
            sug = ""
            if choices is not None and isinstance(v, str):
                p_ok = v in choices
                if not p_ok:
                    status = "mismatch"
                    sug = suggest_best_choice(v, choices)
            changed = not _values_equal(v, tpl_ins.get(k))
            params.append({
                "field": k,
                "value": v,
                "template_default": tpl_ins.get(k),
                "choices": choices,
                "valid": p_ok,
                "suggestion": sug,
                "overridden": changed,
            })
            if k in ("ckpt_name", "unet_name", "clip_name", "vae_name", "model_name",
                     "steps", "cfg", "sampler_name", "scheduler", "denoise", "width", "height"):
                sval = str(v)
                if len(sval) > 36:
                    sval = sval[:33] + "…"
                summary_parts.append(f"{k}={sval}")

        rows.append({
            "node_id": str(nid),
            "title": title,
            "class_type": ct,
            "is_model": ct in MODEL_LOADERS,
            "status": status,
            "overridden": bool((node_overrides or {}).get(str(nid))),
            "summary": "  |  ".join(summary_parts[:5]) or f"{len(params)} params",
            "params": params,
        })
    return rows
