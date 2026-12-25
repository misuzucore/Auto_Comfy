"""ComfyUI 批量跑图引擎：排队、等待、取图、重试、断线重连状态、日志滚动（ANIMA 版）。只用标准库。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
import uuid

from tag_catalog import Group, build_pool, load_dictionary, sample_groups
from tag_ws import WSClient
from tag_workflow import (
    DEFAULT_NODES,
    build_prompt,
    load_api_template,
    random_seed,
    slug,
)


_STAGE_TYPES = {"KSampler", "KSamplerAdvanced", "FaceDetailer",
                "ImageUpscaleWithModel", "UltimateSDUpscale"}
LOG_MAX_BYTES = 10 * 1024 * 1024   # 运行日志.jsonl 超过 10MB 自动滚动
LOG_MAX_BACKUPS = 3
_GLOBAL_LOG_LOCK = threading.Lock()


class ComfyError(RuntimeError):
    pass


class _SkipGroupSignal(Exception):
    """内部控制信号：跳过当前组并继续后续组。"""


def rotate_log_file(log_path: Path, max_bytes: int = LOG_MAX_BYTES,
                    backups: int = LOG_MAX_BACKUPS) -> None:
    """按大小滚动日志文件（运行日志.jsonl → .1.jsonl → .2.jsonl …）。"""
    try:
        if not log_path.is_file() or log_path.stat().st_size < max_bytes:
            return
        stem = log_path.stem
        suffix = log_path.suffix
        parent = log_path.parent
        for idx in range(backups, 0, -1):
            src = parent / f"{stem}.{idx}{suffix}" if idx > 0 else log_path
            if idx == backups and src.exists():
                try:
                    src.unlink()
                except OSError:
                    pass
            elif src.exists():
                dst = parent / f"{stem}.{idx + 1}{suffix}"
                try:
                    os.replace(src, dst)
                except OSError:
                    pass
        first = parent / f"{stem}.1{suffix}"
        os.replace(log_path, first)
    except OSError:
        pass


def append_jsonl(log_path: str | Path | None, row: dict) -> None:
    """线程安全地追加一条 JSONL 记录（含按大小自动滚动；磁盘满/无权时不阻断主流程）。"""
    if not log_path:
        return
    p = Path(log_path)
    payload = {"time": datetime.now().isoformat(timespec="seconds"), **row}
    with _GLOBAL_LOG_LOCK:
        try:
            rotate_log_file(p)
            with p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except OSError:
            pass


class ComfyClient:
    def __init__(self, base_url: str, timeout: float = 30.0) -> None:
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        # 本地服务不要走系统代理
        self._opener = build_opener(ProxyHandler({}))
        self.client_id = uuid.uuid4().hex

    # -- low level -----------------------------------------------------
    def _open(self, req: Request) -> bytes:
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                return resp.read()
        except HTTPError as exc:
            body = exc.read().decode("utf-8", "ignore")
            raise ComfyError(f"HTTP {exc.code}：{body[:600]}") from exc
        except URLError as exc:
            raise ComfyError(f"连不上 ComfyUI（{self.base}）：{exc.reason}") from exc
        except TimeoutError as exc:
            raise ComfyError(f"请求 ComfyUI 超时（{self.base}）：{exc}") from exc
        except OSError as exc:
            raise ComfyError(f"网络通信失败（{self.base}）：{exc}") from exc

    def get_json(self, path: str, params: dict | None = None):
        url = f"{self.base}{path}"
        if params:
            url += "?" + urlencode(params)
        raw = self._open(Request(url, method="GET"))
        return json.loads(raw.decode("utf-8"))

    def post_json(self, path: str, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        req = Request(f"{self.base}{path}", data=data, method="POST",
                      headers={"Content-Type": "application/json"})
        raw = self._open(req)
        return json.loads(raw.decode("utf-8")) if raw else {}

    def get_bytes(self, path: str, params: dict) -> bytes:
        url = f"{self.base}{path}?" + urlencode(params)
        return self._open(Request(url, method="GET"))

    # -- api -----------------------------------------------------------
    def stats(self) -> dict:
        return self.get_json("/system_stats")

    def submit(self, prompt: dict) -> str:
        res = self.post_json("/prompt", {"prompt": prompt, "client_id": self.client_id})
        errors = res.get("node_errors") or {}
        if errors:
            detail = json.dumps(errors, ensure_ascii=False)[:800]
            raise ComfyError(f"工作流校验失败：{detail}")
        pid = res.get("prompt_id")
        if not pid:
            raise ComfyError(f"提交后没有拿到 prompt_id：{res}")
        return pid

    def history(self, prompt_id: str) -> dict | None:
        data = self.get_json(f"/history/{prompt_id}")
        return data.get(prompt_id) if isinstance(data, dict) else None

    def recent_history(self, max_items: int = 30) -> dict:
        data = self.get_json("/history", {"max_items": int(max_items)})
        return data if isinstance(data, dict) else {}

    def queue_state(self) -> dict:
        return self.get_json("/queue")

    def interrupt(self) -> None:
        try:
            self.post_json("/interrupt", {})
        except ComfyError:
            pass

    def clear_queue(self) -> None:
        try:
            self.post_json("/queue", {"clear": True})
        except ComfyError:
            pass

    def free_memory(self, unload_models: bool = True, free_memory: bool = True) -> dict:
        """请求 ComfyUI 卸载缓存模型并释放显存（POST /free）。"""
        return self.post_json("/free", {"unload_models": bool(unload_models),
                                        "free_memory": bool(free_memory)})

    def _object_input_choices(self, node_type: str, field_name: str) -> list[str]:
        data = self.get_json(f"/object_info/{node_type}")
        node = data.get(node_type) or {}
        inp = node.get("input") or {}
        for grp in ("required", "optional"):
            spec = (inp.get(grp) or {}).get(field_name)
            if isinstance(spec, list) and spec:
                if isinstance(spec[0], list):
                    return [str(x) for x in spec[0]]
                if spec[0] == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
                    opts = spec[1].get("options")
                    if isinstance(opts, list):
                        return [str(x) for x in opts]
        return []

    def lora_list(self) -> list[str]:
        """从 ComfyUI 的 LoraLoader 节点定义里取可用 LoRA 文件名列表。"""
        return self._object_input_choices("LoraLoader", "lora_name")

    def checkpoint_list(self) -> list[str]:
        """从 CheckpointLoaderSimple 取可用 Checkpoint 模型列表（供预检使用）。"""
        return self._object_input_choices("CheckpointLoaderSimple", "ckpt_name")

    def unet_list(self) -> list[str]:
        """从 UNETLoader 取可用 UNET 模型列表（供预检使用）。"""
        return self._object_input_choices("UNETLoader", "unet_name")

    def view(self, filename: str, subfolder: str, folder_type: str) -> bytes:
        return self.get_bytes("/view", {"filename": filename,
                                        "subfolder": subfolder or "",
                                        "type": folder_type or "output"})


@dataclass
class RunSettings:
    server_url: str = "http://127.0.0.1:10721"
    api_template: str = "workflow_api.json"
    ui_workflow: str = ""
    dictionary: str = "dictionary.html"
    count: int = 100
    mode: str = "action"          # action / clothing / mixed
    order_mode: str = "random"    # random / sequential
    seq_start: int = 1            # 顺序产图起始组（1 开始，基于当前筛选池）
    seq_end: int = 0              # 顺序产图结束组（0 = 按 count / 直到末尾）
    include_r18g: bool = False
    min_images: int = 1
    max_images: int = 2
    clear_clothing_node: bool = True
    seed_mode: str = "random"     # random / fixed
    fixed_seed: int = 0
    prefix: str = "auto"
    nodes: dict = field(default_factory=lambda: dict(DEFAULT_NODES))
    texts: dict = field(default_factory=dict)   # quality/character/scene/extra 覆盖
    preview: bool = True
    modules: dict = field(default_factory=lambda: {
        "hires": False, "face": False, "eyes": False, "hands": False, "upscale": False})
    portrait: bool = True
    aspect_mode: str = ""         # "" (follow portrait) / portrait / landscape / random
    lora_name: str = ""
    lora_strength: float = 1.0
    lora_only: bool = True
    lora_slot: str = ""
    share_format: str = "png"
    share_quality: int = 95
    node_overrides: dict = field(default_factory=dict)
    job_timeout: int = 900
    retry_count: int = 1
    start_group: str = ""
    skip_groups: str = ""


def effective_aspect_mode(s: RunSettings) -> str:
    """解析有效画幅模式：portrait / landscape / random（向后兼容仅传 portrait bool 的调用方）。"""
    am = str(getattr(s, "aspect_mode", "") or "").strip().lower()
    if am in ("portrait", "landscape", "random"):
        return am
    return "portrait" if bool(getattr(s, "portrait", True)) else "landscape"


def format_comfy_execution_error(entry: dict) -> str:
    """从 ComfyUI /history 报错条目中提取真正的节点异常原因（不再被 execution_cached 截断）。"""
    messages = (entry.get("status") or {}).get("messages") or []
    exec_err = None
    for item in messages:
        if isinstance(item, list) and len(item) >= 2 and item[0] == "execution_error" and isinstance(item[1], dict):
            exec_err = item[1]
    if exec_err:
        nid = str(exec_err.get("node_id") or "?")
        ntype = str(exec_err.get("node_type") or "?")
        etype = str(exec_err.get("exception_type") or "Error").strip()
        emsg = str(exec_err.get("exception_message") or "").strip()
        emsg_short = emsg.splitlines()[0][:260] if emsg else ""
        low = f"{etype} {emsg}".lower()
        if "no space left on device" in low or "errno 28" in low:
            return f"节点 #{nid} ({ntype}) 磁盘空间已满（{etype}: {emsg_short}），请先清理 ComfyUI 输出所在磁盘！"
        if "out of memory" in low or "outofmemoryerror" in low:
            return f"节点 #{nid} ({ntype}) 显存不足（{etype}: {emsg_short}），建议点顶部「清理显存」或关闭部分增强模块"
        return f"节点 #{nid} ({ntype}) 报错 [{etype}]：{emsg_short or '未知异常'}"
    raw = json.dumps(messages, ensure_ascii=False)
    return raw[-420:] if len(raw) > 420 else raw


def _is_fatal_disk_error(msg: str) -> bool:
    low = (msg or "").lower()
    return ("no space left on device" in low) or ("errno 28" in low) or ("磁盘空间已满" in msg)


def make_prefix(prefix: str, batch_id: str, index: int, title: str) -> str:
    """文件名前缀：auto_批次_序号_组名，直接落在 ComfyUI 原来的 output 目录，不建子文件夹。"""
    parts = [prefix.strip(" _/\\") if prefix else "", batch_id, f"{index:03d}", slug(title)]
    return "_".join(p for p in parts if p)


def _filter_pool_skips(pool: list[Group], skip_expr: str) -> list[Group]:
    """按用户可选的跳过关键词/组名过滤池子；留空则原样返回。"""
    raw = (skip_expr or "").strip()
    if not raw:
        return pool
    tokens = [t.strip().lower() for t in re.split(r"[,，;；\n]+", raw) if t.strip()]
    if not tokens:
        return pool
    out = []
    for g in pool:
        hay = f"{g.index} {g.title} {g.section}".lower()
        if any(tok in hay for tok in tokens):
            continue
        out.append(g)
    return out


def filter_pool(groups: list[Group], mode: str = "action",
                include_r18g: bool = False, skip_expr: str = "") -> list[Group]:
    """按抽样来源、R18G 与跳过关键词构建当前有效 TAG 池（保持字典原顺序）。"""
    return _filter_pool_skips(build_pool(groups, mode, include_r18g), skip_expr)


def resolve_sequential_range(pool_len: int, seq_start: int = 1,
                             seq_end: int = 0) -> tuple[int, int, int]:
    """将 1-based 起止范围规整到 [1, pool_len]，返回 (start, end, count)。"""
    if pool_len <= 0:
        return 1, 0, 0
    s = max(1, min(pool_len, int(seq_start or 1)))
    raw_e = int(seq_end or 0)
    e = pool_len if raw_e <= 0 else max(s, min(pool_len, raw_e))
    return s, e, (e - s + 1)


def _find_start_group(pool: list[Group], start_expr: str) -> Group | None:
    """按编号或名称子串定位起始组；留空返回 None。"""
    raw = (start_expr or "").strip()
    if not raw:
        return None
    if raw.lstrip("#").isdigit():
        idx = int(raw.lstrip("#"))
        for g in pool:
            if g.index == idx:
                return g
    low = raw.lower()
    for g in pool:
        if g.title.lower() == low:
            return g
    for g in pool:
        if low in g.title.lower() or low in g.section.lower():
            return g
    return None


class BatchRunner:
    """按组依次提交，每组随机跑 1~N 张。"""

    def __init__(self, settings: RunSettings, groups: list[Group],
                 on_event: Callable[[dict], None], log_path: str | Path | None = None) -> None:
        self.s = settings
        self.groups = list(groups)
        self.emit = on_event
        self.client = ComfyClient(settings.server_url)
        self.template = load_api_template(settings.api_template)
        self.rng = random.Random()
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._skip_group = threading.Event()
        self._lock = threading.Lock()
        self._extra = 0          # 追加进来、还没被取走的组数
        self._remaining = 0      # 当前这一批还剩几组
        self._total_target = 0   # 本批总目标（含追加）
        self._done_groups = 0
        self._done_imgs = 0
        self._used: set[int] = set()
        self._pool: list[Group] = []
        self._forced_next: Group | None = None
        self._seq_cursor: int = 0
        self._seq_pool_pos: int = 0
        self.records: list[dict] = []
        self.log_path = Path(log_path) if log_path else None
        self.batch_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._current_pid: str | None = None
        self._ws: WSClient | None = None
        self._stage_labels: dict[str, str] = {}
        for nid, node in (self.template or {}).items():
            title = ((node.get("_meta") or {}).get("title") or "").strip()
            if not title:
                continue
            parts = [x.strip() for x in title.split("｜") if x.strip() and not x.strip().isdigit()]
            keys = ("采样", "细化", "修复", "超分", "放大", "生成", "重绘", "增强")
            hit = [x for x in parts if any(k in x for k in keys)]
            if hit:
                title = hit[0]          # 取标题里第一个关键词段（05｜眼睛增强｜重绘 0.22 → 眼睛增强）
            elif parts:
                title = max(parts, key=len)
            title = title.split(" / ")[0]
            title = re.sub(r"（[^）]*）", "", title).strip()
            self._stage_labels[str(nid)] = title.strip()[:16]
        self._stage_types = {str(nid): (node.get("class_type") or "")
                             for nid, node in (self.template or {}).items()}

    # -- control -------------------------------------------------------
    def stop(self) -> None:
        self._stop.set()

    def pause(self) -> None:
        self._pause.set()

    def resume(self) -> None:
        self._pause.clear()

    def skip_current_group(self) -> None:
        """跳过当前正在跑的这一组，继续跑后续组。"""
        self._skip_group.set()
        try:
            self.client.interrupt()
        except Exception:
            pass

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def snapshot_records(self) -> list[dict]:
        with self._lock:
            return list(self.records)

    # -- helpers -------------------------------------------------------
    def add_jobs(self, n: int) -> int:
        """追加 n 组（跑图途中也能调用），返回追加后的总目标组数。"""
        n = int(n)
        if n <= 0:
            return self._total_target
        with self._lock:
            self._extra += n
            self._total_target += n
            total = self._total_target
        self.emit({"kind": "extend", "added": n, "target": total})
        return total

    def apply_settings(self, new: "RunSettings",
                       groups: list[Group] | None = None) -> list[str]:
        """跑图途中套用新设置（支持热切换字典、抽样来源、提示词、LoRA、增强模块等）。"""
        detail: list[str] = []
        pool_changed = False
        dict_changed = False
        new_groups_list: list[Group] | None = None

        def _norm_path(p: str) -> str:
            raw = (p or "").strip()
            if not raw:
                return ""
            try:
                return str(Path(raw).resolve()).lower()
            except Exception:
                return raw.lower()

        with self._lock:
            cur_dict_norm = _norm_path(self.s.dictionary)
        new_dict_norm = _norm_path(new.dictionary)
        if new_dict_norm and new_dict_norm != cur_dict_norm:
            dict_changed = True
            if groups is not None:
                new_groups_list = list(groups)
            else:
                new_groups_list = load_dictionary(new.dictionary)
        elif groups is not None and len(groups) > 0:
            with self._lock:
                if len(groups) != len(self.groups) or (
                    groups and self.groups and groups[0].tags != self.groups[0].tags
                ):
                    dict_changed = True
                    new_groups_list = list(groups)

        # 预先校验新字典 + 筛选条件下的抽样池非空，防止切换后中断正在运行的批次
        candidate_pool: list[Group] | None = None
        if dict_changed:
            if not new_groups_list:
                raise ValueError("新字典为空，未切换")
            base_pool = build_pool(new_groups_list, new.mode, new.include_r18g)
            candidate_pool = _filter_pool_skips(base_pool, new.skip_groups)
            if not candidate_pool:
                raise ValueError("新字典在当前抽样来源/跳过规则下抽样池为空，未切换")

        with self._lock:
            s = self.s
            seq_reinit = False
            if dict_changed and new_groups_list is not None and candidate_pool is not None:
                dict_name = Path(new.dictionary).name if new.dictionary else "新字典"
                detail.append(f"字典 {dict_name}（{len(candidate_pool)} 组可用）")
                s.dictionary = new.dictionary
                self.groups = new_groups_list
                self._pool = candidate_pool
                self._used.clear()
                self._forced_next = _find_start_group(candidate_pool, new.start_group) if new.start_group else None
                pool_changed = False
                seq_reinit = True
            if dict(new.texts or {}) != dict(s.texts or {}):
                names = {"quality": "①质量", "character": "②人物", "clothing": "③服饰",
                         "scene": "⑤场景", "extra": "⑥补充"}
                keys = sorted(set(s.texts or {}) | set(new.texts or {}))
                touched = [names.get(k, k) for k in keys
                           if (new.texts or {}).get(k) != (s.texts or {}).get(k)]
                detail.append("提示词 " + "/".join(touched) if touched else "提示词")
            if (new.lora_name, new.lora_strength, new.lora_only) != (s.lora_name, s.lora_strength, s.lora_only):
                detail.append(f"LoRA {new.lora_name or '（跟随模板）'}@{new.lora_strength:g}")
            if (new.min_images, new.max_images) != (s.min_images, s.max_images):
                detail.append(f"每组 {new.min_images}~{new.max_images} 张")
            if (new.mode, new.include_r18g, new.skip_groups) != (s.mode, s.include_r18g, s.skip_groups):
                detail.append(f"来源 {new.mode}{'+R18G' if new.include_r18g else ''}")
                if not dict_changed:
                    pool_changed = True
            new_order = "sequential" if new.order_mode == "sequential" else "random"
            if new_order != s.order_mode:
                detail.append("顺序产图" if new_order == "sequential" else "随机抽样")
                seq_reinit = True
            if new_order == "sequential" and (int(new.seq_start or 1) != int(s.seq_start or 1) or int(new.seq_end or 0) != int(s.seq_end or 0)):
                if int(new.seq_start or 1) != int(s.seq_start or 1):
                    seq_reinit = True
                end_label = str(int(new.seq_end)) if int(new.seq_end or 0) > 0 else "末尾"
                detail.append(f"顺序 #{int(new.seq_start or 1)}~{end_label}")
            if new.prefix != s.prefix:
                detail.append(f"前缀 {new.prefix}")
            if dict(new.modules or {}) != dict(s.modules or {}):
                from tag_workflow import MODULE_NAMES
                changed_mods = [MODULE_NAMES.get(k, k) for k in (new.modules or {})
                                if (new.modules or {}).get(k) != (s.modules or {}).get(k)]
                if changed_mods:
                    on = [m for m in changed_mods if (new.modules or {}).get(
                        [k for k, v in MODULE_NAMES.items() if v == m][0])]
                    detail.append("模块 " + "、".join(
                        f"{m}{'开' if m in on else '关'}" for m in changed_mods))
            new_am = effective_aspect_mode(new)
            old_am = effective_aspect_mode(s)
            if new_am != old_am:
                detail.append({"portrait": "竖图", "landscape": "横图", "random": "画幅随机"}[new_am])
            if dict(new.node_overrides or {}) != dict(s.node_overrides or {}):
                detail.append("模型/节点参数")
            if (new.share_format, new.share_quality) != (s.share_format, s.share_quality):
                fmt_u = str(new.share_format or "png").upper()
                detail.append(f"_Share_ {fmt_u}" + (f" Q{new.share_quality}" if fmt_u != "PNG" else ""))

            s.texts = dict(new.texts or {})
            s.node_overrides = {str(k): dict(v) for k, v in (new.node_overrides or {}).items() if isinstance(v, dict)}
            s.share_format = str(new.share_format or "png").lower()
            s.share_quality = max(50, min(100, int(new.share_quality or 95)))
            s.lora_name = new.lora_name
            s.lora_strength = new.lora_strength
            s.lora_only = new.lora_only
            s.lora_slot = new.lora_slot
            s.prefix = new.prefix
            s.min_images = new.min_images
            s.max_images = new.max_images
            s.clear_clothing_node = new.clear_clothing_node
            s.modules = dict(new.modules or {})
            s.aspect_mode = new_am
            s.portrait = (new_am != "landscape")
            s.seed_mode = new.seed_mode
            s.fixed_seed = new.fixed_seed
            s.job_timeout = new.job_timeout
            s.retry_count = max(0, int(new.retry_count))
            s.mode = new.mode
            s.order_mode = new_order
            s.seq_start = max(1, int(new.seq_start or 1))
            s.seq_end = max(0, int(new.seq_end or 0))
            s.include_r18g = new.include_r18g
            s.skip_groups = new.skip_groups
            s.start_group = new.start_group
            if pool_changed:
                base_pool = build_pool(self.groups, new.mode, new.include_r18g)
                self._pool = _filter_pool_skips(base_pool, new.skip_groups)
                seq_reinit = True
            if s.order_mode == "sequential" and seq_reinit and self._pool:
                self._seq_cursor = max(0, min(len(self._pool) - 1, s.seq_start - 1))
                self._seq_pool_pos = 0
        if detail:
            self.emit({"kind": "status",
                       "text": f"　设置已更新（{'、'.join(detail)}），从下一组开始生效"})
        return detail

    @property
    def target_groups(self) -> int:
        return self._total_target

    def _stage_label(self, node: str) -> str:
        return self._stage_labels.get(node) or (f"节点 {node}" if node else "?")

    def _on_ws_state(self, state: str, detail: str = "") -> None:
        self.emit({"kind": "ws_state", "state": state, "detail": detail})

    def _on_ws(self, msg: dict) -> None:
        """ComfyUI 推送：progress（采样步数）/ executing（开始跑某个节点）。"""
        kind = msg.get("type")
        data = msg.get("data") or {}
        pid = data.get("prompt_id")
        if not pid or not self._current_pid or pid != self._current_pid:
            return
        if kind == "progress":
            node = str(data.get("node") or "")
            maxv = int(data.get("max") or 0)
            value = int(data.get("value") or 0)
            if maxv > 0:
                self.emit({"kind": "stage", "node": node, "label": self._stage_label(node),
                           "node_type": self._stage_types.get(node, ""),
                           "value": value, "max": maxv})
        elif kind == "executing":
            node = data.get("node")
            if node is None:
                self.emit({"kind": "stage_done"})
            else:
                nid = str(node)
                ntype = self._stage_types.get(nid, "")
                if ntype in _STAGE_TYPES:
                    self.emit({"kind": "stage_start", "node": nid,
                               "node_type": ntype,
                               "label": self._stage_label(nid)})

    def _open_ws(self) -> None:
        base = self.s.server_url.rstrip("/")
        ws_url = (base.replace("https://", "wss://").replace("http://", "ws://")
                  + f"/ws?clientId={self.client.client_id}")
        try:
            self._ws = WSClient(ws_url, self._on_ws, on_state=self._on_ws_state)
            self._ws.start()
        except Exception as exc:  # noqa: BLE001
            self._ws = None
            self._on_ws_state("error", str(exc))

    def _next_group(self) -> Group | None:
        """从池子里挑一个组：顺序模式按原顺序递增，随机模式不放回抽样。"""
        if self.s.order_mode == "sequential":
            pop = self._pool
            if not pop:
                return None
            if self._seq_cursor >= len(pop):
                self._seq_cursor = 0
                self.emit({"kind": "status", "text": "　已顺序跑完当前池全部组，从第 1 组继续循环"})
            group = pop[self._seq_cursor]
            self._seq_pool_pos = self._seq_cursor + 1
            self._seq_cursor += 1
            return group
        self._seq_pool_pos = 0
        if self._forced_next is not None:
            group = self._forced_next
            self._forced_next = None
            self._used.add(group.index)
            return group
        pop = self._pool
        if not pop:
            return None
        if len(self._used) >= len(pop):
            self._used.clear()          # 池子用完了才允许重复
            self.emit({"kind": "status", "text": "　池子已经抽完一轮，开始重复抽取"})
        candidates = [g for g in pop if g.index not in self._used]
        if not candidates:
            return None
        group = self.rng.choice(candidates)
        self._used.add(group.index)
        return group

    def _log(self, row: dict) -> None:
        append_jsonl(self.log_path, {"batch": self.batch_id, **row})

    def _wait(self, prompt_id: str, group: Group, index: int) -> dict:
        started = time.time()
        last_note = started
        last_queue = 0.0
        while True:
            if self._stop.is_set():
                self.client.interrupt()
                self.client.clear_queue()
                raise ComfyError("已手动停止")
            if self._skip_group.is_set():
                self.client.interrupt()
                raise _SkipGroupSignal()
            entry = self.client.history(prompt_id)
            if entry:
                status = (entry.get("status") or {}).get("status_str")
                if status == "error":
                    raise ComfyError(f"执行报错：{format_comfy_execution_error(entry)}")
                return entry
            now = time.time()
            if now - last_queue >= 3.0:
                last_queue = now
                q_run, q_pend = 0, 0
                try:
                    q = self.client.queue_state()
                    q_run = len(q.get("queue_running") or [])
                    q_pend = len(q.get("queue_pending") or [])
                except ComfyError:
                    pass
                self.emit({"kind": "queue", "running": q_run, "pending": q_pend,
                           "elapsed": int(now - started)})
            if now - last_note > 15:
                self.emit({"kind": "status", "text": f"　等待第 {index} 组渲染…（{int(now - started)}s）",
                           "heartbeat": True})
                last_note = now
            if now - started > self.s.job_timeout:
                self.client.interrupt()
                self.client.clear_queue()
                raise ComfyError(f"超时（>{self.s.job_timeout}s）")
            time.sleep(1.0)

    @staticmethod
    def _images(entry: dict) -> list[dict]:
        picks = []
        for node_out in (entry.get("outputs") or {}).values():
            files = node_out.get("files") or []
            for idx, img in enumerate(node_out.get("images") or []):
                if img.get("filename"):
                    item = dict(img)
                    if idx < len(files) and files[idx]:
                        item["full_path"] = str(files[idx])
                    picks.append(item)
        # 优先保存到 output 的图（成品），preview(temp) 只做兜底
        saved = [i for i in picks if i.get("type") == "output"]
        return saved or picks

    # -- main ----------------------------------------------------------
    def run(self) -> dict:
        s = self.s
        raw_pool = build_pool(self.groups, s.mode, s.include_r18g)
        pool = _filter_pool_skips(raw_pool, s.skip_groups)
        if not pool:
            raise ComfyError("当前筛选条件下没有可用的 tag 组")
        self._pool = pool
        self._used.clear()
        self._seq_pool_pos = 0
        if s.order_mode == "sequential":
            start_1 = max(1, min(len(pool), int(s.seq_start or 1)))
            self._seq_cursor = start_1 - 1
            self._forced_next = None
            if s.start_group and int(s.seq_start or 1) <= 1:
                found = _find_start_group(pool, s.start_group)
                if found is not None:
                    try:
                        self._seq_cursor = pool.index(found)
                        start_1 = self._seq_cursor + 1
                    except ValueError:
                        pass
                    self.emit({"kind": "status",
                               "text": f"　顺序模式已定位起始组：#{start_1} {found.title}"})
            end_1 = min(len(pool), start_1 + max(1, int(s.count or 1)) - 1)
            self.emit({"kind": "status",
                       "text": f"　顺序产图：从第 {start_1} 组到第 {end_1} 组（池子共 {len(pool)} 组）"})
        else:
            self._seq_cursor = 0
            self._forced_next = _find_start_group(pool, s.start_group)
            if s.start_group and self._forced_next is None:
                self.emit({"kind": "status", "text": f"　未找到起始组「{s.start_group}」，改为正常随机抽取"})
            elif self._forced_next is not None:
                self.emit({"kind": "status",
                           "text": f"　已指定首组：#{self._forced_next.index} {self._forced_next.title}"})
        if len(pool) < len(raw_pool):
            self.emit({"kind": "status",
                       "text": f"　已按跳过规则排除 {len(raw_pool) - len(pool)} 组（剩余池子 {len(pool)} 组）"})

        with self._lock:
            self._remaining = max(0, int(s.count))
            self._total_target = self._remaining
            self._extra = 0
            self.records.clear()
        start_groups = self._remaining
        est = int(start_groups * (s.min_images + s.max_images) / 2)

        order_tag = "顺序" if s.order_mode == "sequential" else "随机"
        self.emit({"kind": "start", "groups": start_groups, "images": est, "target": start_groups,
                   "pool": len(pool), "batch": self.batch_id, "order_mode": s.order_mode})
        self.emit({"kind": "status",
                   "text": f"共 {start_groups} 组 / 预计 {est} 张（池子 {len(pool)} 组，{order_tag} · 来源 {s.mode}"
                           f"{'，含 R18G' if s.include_r18g else ''}）｜跑图途中可以继续「追加」"})

        done_groups = 0
        done_imgs = 0
        summary = {"groups": 0, "images": 0, "errors": 0, "skipped": 0, "batch": self.batch_id}

        self._open_ws()
        try:
            while True:
                if self._stop.is_set():
                    break
                while self._pause.is_set() and not self._stop.is_set():
                    time.sleep(0.2)
                if self._stop.is_set():
                    break

                # 这一批跑完了？看有没有追加（留 3 秒宽限，避免刚跑完就点追加丢单）
                if self._remaining <= 0:
                    deadline = time.time() + 3.0
                    while time.time() < deadline and not self._stop.is_set():
                        with self._lock:
                            if self._extra > 0:
                                self._remaining += self._extra
                                self._extra = 0
                                break
                        time.sleep(0.3)
                    if self._remaining <= 0:
                        break
                    self.emit({"kind": "status",
                               "text": f"　收到追加，本批目标变为 {self._total_target} 组"})

                with self._lock:
                    s = self.s
                    group = self._next_group()
                    if group is None:
                        break
                    self._remaining -= 1
                    total = self._total_target
                    pool_pos = self._seq_pool_pos
                    pool_total = len(self._pool)
                self._skip_group.clear()
                index = done_groups + 1
                self._done_groups = index

                repeat = self.rng.randint(s.min_images, s.max_images)
                clear_here = bool(s.clear_clothing_node and group.theme == "clothing")
                pos_tag = f" · #{pool_pos}/{pool_total}" if (s.order_mode == "sequential" and pool_pos > 0) else ""
                self.emit({"kind": "progress", "index": index, "total": total,
                           "order_mode": s.order_mode, "pool_pos": pool_pos, "pool_total": pool_total,
                           "group": group.title, "section": group.section, "theme": group.theme,
                           "chain": group.tags, "repeat": repeat, "images_done": done_imgs,
                           "clear_clothing": clear_here})
                self.emit({"kind": "status",
                           "text": f"[{index}/{total}{pos_tag}] {group.section} › {group.title}（{repeat} 张）"})

                group_skipped = False
                for shot in range(1, repeat + 1):
                    if self._stop.is_set() or self._skip_group.is_set():
                        if self._skip_group.is_set():
                            group_skipped = True
                        break
                    seed = random_seed(self.rng) if s.seed_mode == "random" else int(s.fixed_seed)
                    prefix = make_prefix(s.prefix, self.batch_id, index, group.title)
                    amode = effective_aspect_mode(s)
                    shot_portrait = bool(self.rng.choice((True, False))) if amode == "random" else (amode != "landscape")
                    api = build_prompt(
                        self.template,
                        action_text=group.tags,
                        seed=seed,
                        prefix=prefix,
                        clear_clothing=s.clear_clothing_node and group.theme == "clothing",
                        modules=dict(s.modules or {}),
                        portrait=shot_portrait,
                        lora_name=(s.lora_name or None),
                        lora_strength=float(s.lora_strength or 1.0),
                        lora_only=bool(s.lora_only),
                        lora_slot=(s.lora_slot or None),
                        texts=s.texts,
                        share_format=s.share_format,
                        share_quality=int(s.share_quality or 95),
                        node_overrides=s.node_overrides,
                        nodes=s.nodes,
                    )
                    max_attempts = 1 + max(0, int(s.retry_count))
                    for attempt in range(1, max_attempts + 1):
                        try:
                            pid = self.client.submit(api)
                            self._current_pid = pid
                            entry = self._wait(pid, group, index)
                            imgs = self._images(entry)
                            paths = [f"{i.get('subfolder')}/{i.get('filename')}".strip("/") for i in imgs]
                            self.emit({"kind": "job", "index": index, "shot": shot, "repeat": repeat,
                                       "group": group.title, "seed": seed, "prompt_id": pid,
                                       "aspect_mode": amode, "portrait": shot_portrait,
                                       "images": paths})
                            rec = {
                                "batch": self.batch_id,
                                "index": index,
                                "shot": shot,
                                "repeat": repeat,
                                "group": group.title,
                                "section": group.section,
                                "theme": group.theme,
                                "seed": seed,
                                "orientation": "portrait" if shot_portrait else "landscape",
                                "prompt_id": pid,
                                "images": paths,
                                "status": "ok",
                                "prefix": prefix,
                                "time": datetime.now().isoformat(timespec="seconds"),
                            }
                            with self._lock:
                                self.records.append(rec)
                            self._log({"group": group.title, "section": group.section, "theme": group.theme,
                                       "seed": seed, "orientation": "portrait" if shot_portrait else "landscape",
                                       "prompt_id": pid, "images": paths, "status": "ok",
                                       "prefix": prefix, "attempt": attempt})
                            done_imgs += 1
                            self._done_imgs = done_imgs
                            if s.preview:
                                target = None
                                for img in imgs:
                                    fn_low = str(img.get("filename") or "").lower()
                                    if img.get("type") == "output" and fn_low.endswith(".png"):
                                        target = img
                                        break
                                if target is None:
                                    for img in imgs:
                                        if img.get("type") == "output":
                                            target = img
                                            break
                                target = target or (imgs[-1] if imgs else None)
                                if target:
                                    try:
                                        data = self.client.view(target["filename"], target.get("subfolder", ""),
                                                                target.get("type", "output"))
                                        self.emit({"kind": "image", "index": index, "shot": shot,
                                                   "group": group.title, "seed": seed,
                                                   "filename": target["filename"],
                                                   "outputs": imgs, "data": data})
                                    except ComfyError as exc:
                                        self.emit({"kind": "status", "text": f"　预览取图失败：{exc}"})
                            break
                        except _SkipGroupSignal:
                            group_skipped = True
                            summary["skipped"] += 1
                            self.emit({"kind": "status", "text": f"　已跳过当前组：{group.title}"})
                            self._log({"group": group.title, "section": group.section, "theme": group.theme,
                                       "seed": seed, "status": "skipped", "prefix": prefix})
                            break
                        except ComfyError as exc:
                            fatal_disk = _is_fatal_disk_error(str(exc))
                            can_retry = (
                                not fatal_disk
                                and attempt < max_attempts
                                and not self._stop.is_set()
                                and not self._skip_group.is_set()
                                and "工作流校验失败" not in str(exc)
                            )
                            if can_retry:
                                self.emit({"kind": "warn", "index": index, "group": group.title,
                                           "message": f"第 {attempt}/{max_attempts} 次失败，2s 后重试：{exc}"})
                                self._log({"group": group.title, "section": group.section, "theme": group.theme,
                                           "seed": seed, "status": "retry", "attempt": attempt,
                                           "error": str(exc), "prefix": prefix})
                                time.sleep(2.0)
                                continue
                            summary["errors"] += 1
                            self.emit({"kind": "error", "index": index, "group": group.title, "message": str(exc)})
                            if fatal_disk:
                                self._stop.set()
                                self.emit({"kind": "error", "group": "",
                                           "message": "检测到磁盘空间已满，已自动停止本批任务，请清理磁盘后再继续。"})
                            rec = {
                                "batch": self.batch_id,
                                "index": index,
                                "shot": shot,
                                "repeat": repeat,
                                "group": group.title,
                                "section": group.section,
                                "theme": group.theme,
                                "seed": seed,
                                "prompt_id": self._current_pid or "",
                                "images": [],
                                "status": "error",
                                "error": str(exc),
                                "prefix": prefix,
                                "time": datetime.now().isoformat(timespec="seconds"),
                            }
                            with self._lock:
                                self.records.append(rec)
                            self._log({"group": group.title, "section": group.section, "theme": group.theme,
                                       "seed": seed, "status": "error", "attempt": attempt,
                                       "error": str(exc), "prefix": prefix})
                            break
                    if group_skipped or self._stop.is_set():
                        break
                done_groups += 1
        finally:
            self._current_pid = None
            if self._ws is not None:
                self._ws.close()
                self._ws = None

        summary["groups"] = done_groups
        summary["images"] = done_imgs
        summary["target"] = self._total_target
        summary["stopped"] = self._stop.is_set()
        self.emit({"kind": "done", "summary": summary})
        self._log({"summary": summary})
        return summary
