"""Sequential ComfyUI batch runner using only the Python standard library.

The source workflow is treated as data. Positive prompts, dynamic LoRA
widgets, wildcard expansion and original save paths are never imported.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from datetime import datetime
import base64
import copy
import io
import json
from pathlib import Path
import random
import secrets
import threading
import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
import uuid

from catalog import load_catalog, select_groups, validate_safe_prompt


APP_DIR = Path(__file__).resolve().parent
DEFAULT_WORKFLOW = str(APP_DIR / "workflow_template.json")
DEFAULT_DICTIONARY = "E:/大肥鱼的闲聊/NOOBAI_TAG_精简版.html"
CONFIG_PATH = APP_DIR / "config.json"
PROMPT_NODES = {"quality": 26, "character": 27, "clothing": 28,
                "action": 29, "scene": 30, "extra": 31,
                "negative": 32, "refiner_extra": 33}


@dataclass
class BatchConfig:
    workflow_path: str = DEFAULT_WORKFLOW
    dictionary_path: str = DEFAULT_DICTIONARY
    server_url: str = "http://127.0.0.1:8188"
    groups: int = 100
    mode: str = "action"
    min_images: int = 1
    max_images: int = 2
    repeat: bool = False
    random_seed: int | None = None
    preview: bool = False
    quality: str = "masterpiece, best quality"
    character: str = "adult woman, solo"
    clothing: str = "shirt, long skirt"
    scene: str = ""
    extra: str = ""
    refiner_extra: str = ""
    negative: str = "low quality, blurry"

    def to_dict(self) -> dict:
        return asdict(self)

    def validate(self) -> None:
        for name in ("groups", "min_images", "max_images"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} 必须为整数。")
        if not 1 <= self.groups <= 100000:
            raise ValueError("组数必须为 1～100000。")
        if not 1 <= self.min_images <= self.max_images <= 2:
            raise ValueError("每组张数应为 1～2，且最少张数不能大于最多张数。")
        if self.mode not in {"action", "clothing"}:
            raise ValueError("任务分类应为普通动作或普通服饰。")
        if self.random_seed is not None and (isinstance(self.random_seed, bool)
                                             or not isinstance(self.random_seed, int)):
            raise ValueError("随机种子必须留空或填写整数。")
        parsed = urlsplit(self.server_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("ComfyUI 地址应形如 http://127.0.0.1:8188。")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("ComfyUI 地址不能含账号、查询参数或片段。")
        if not Path(self.workflow_path).is_file():
            raise ValueError("找不到工作流文件，请选择 workflow_template.json 或原分区工作流。")
        for name in ("quality", "character", "clothing", "scene", "extra", "refiner_extra"):
            validate_safe_prompt(getattr(self, name))
        if not isinstance(self.negative, str) or len(self.negative) > 20000:
            raise ValueError("负向提示词格式不正确。")


def load_config() -> BatchConfig:
    if not CONFIG_PATH.exists():
        return BatchConfig()
    data = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    known = {field.name for field in fields(BatchConfig)}
    return BatchConfig(**{key: value for key, value in data.items() if key in known})


def _write_json(path: Path, data: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def save_config(config: BatchConfig) -> None:
    _write_json(CONFIG_PATH, config.to_dict())


def load_workflow(path: str) -> dict:
    source = Path(path)
    if source.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("工作流文件超过 16 MB。")
    workflow = json.loads(source.read_text(encoding="utf-8-sig"))
    nodes = {int(node["id"]): node for node in workflow.get("nodes", [])}
    for name, node_id in PROMPT_NODES.items():
        if nodes.get(node_id, {}).get("type") != "PrimitiveStringMultiline":
            raise ValueError(f"工作流不匹配：提示词节点 {node_id}（{name}）不存在或类型改变。")
    if nodes.get(56, {}).get("type") != "SaveImage":
        raise ValueError("工作流不匹配：找不到最终 SaveImage 节点 56。")
    return workflow


_PROCESSING_TYPES = {
    "CheckpointLoaderSimple", "CLIPSetLastLayer", "CLIPTextEncode",
    "EmptyLatentImage", "KSampler", "VAEDecode", "VAEEncode", "ImageScaleBy",
    "UltralyticsDetectorProvider", "UpscaleModelLoader", "ImageUpscaleWithModel",
    "FaceDetailer", "SaveImage",
}


def compile_prompt(workflow: dict, object_info: dict, config: BatchConfig,
                   tags: str, seeds: dict[str, int], filename_prefix: str) -> dict:
    """Compile this partitioned UI workflow using live server input schemas.

    String nodes are evaluated locally; original rgthree LoRAs are bypassed.
    The final native SaveImage receives the final image without double-saving
    through the source's additional Image Save extension.
    """
    validate_safe_prompt(tags)
    nodes = {str(node["id"]): node for node in workflow["nodes"]}
    links = {link[0]: (str(link[1]), int(link[2])) for link in workflow["links"]}
    overrides = {str(node_id): getattr(config, name)
                 for name, node_id in PROMPT_NODES.items() if name != "action"}
    overrides["29"] = tags
    if config.mode == "clothing":
        overrides["28"] = ""

    def linked(node: dict, name: str) -> tuple[str, int] | None:
        for socket in node.get("inputs", []):
            if socket.get("name") == name and socket.get("link") is not None:
                link_id = socket["link"]
                if link_id not in links:
                    raise ValueError(f"工作流连线 {link_id} 不存在。")
                return links[link_id]
        return None

    active: set[str] = set()
    prompt: dict = {}

    def resolve(node_id: str, slot: int = 0):
        if node_id not in nodes:
            raise ValueError(f"工作流节点 {node_id} 不存在。")
        node = nodes[node_id]
        node_type = node["type"]
        if node_id in active:
            raise ValueError("工作流存在循环连线。")
        active.add(node_id)
        try:
            named = node.get("widgets_values_named", {})
            if node_type == "PrimitiveStringMultiline":
                if node_id not in overrides:
                    raise ValueError("工作流存在未映射的文本节点；请使用配套模板。")
                return overrides[node_id]
            if node_type == "StringConcatenate":
                values = []
                for name in ("string_a", "string_b"):
                    connection = linked(node, name)
                    value = resolve(*connection) if connection else named.get(name, "")
                    if not isinstance(value, str):
                        raise ValueError("提示词拼接输入不是文本。")
                    # Never import unconnected positive text from the source.
                    if connection is None and value.strip():
                        raise ValueError("工作流拼接节点含未映射文本，请使用配套模板。")
                    values.append(value.strip(" ,\n"))
                # Source delimiter is UI data; use a normal comma consistently.
                return ", ".join(value for value in values if value)
            if node_type == "Power Lora Loader (rgthree)":
                name = "model" if slot == 0 else "clip" if slot == 1 else None
                connection = linked(node, name) if name else None
                if connection is None:
                    raise ValueError("无法绕过原工作流的 LoRA 节点。")
                return resolve(*connection)
            if node_type == "Image Save" and node_id == "55":
                connection = linked(node, "images")
                if connection is None:
                    raise ValueError("额外保存节点没有图片输入。")
                return resolve(*connection)
            if node_type not in _PROCESSING_TYPES:
                raise ValueError(f"工作流使用未支持的处理节点：{node_type}。")
            if node.get("mode", 0) != 0:
                raise ValueError(f"节点 {node_id} 已设置静音或旁路，请使用配套模板。")
            if node_type not in object_info:
                raise ValueError(f"ComfyUI 缺少节点 {node_type}；请先在网页中确认工作流能正常运行。")
            schema = object_info[node_type]
            outputs = schema.get("output", [])
            if slot >= len(outputs) and node_type != "SaveImage":
                raise ValueError(f"节点 {node_id} 输出接口与当前版本不兼容。")
            if node_id in prompt:
                return [node_id, slot]
            specs = schema.get("input", {})
            required = specs.get("required", {})
            optional = specs.get("optional", {})
            inputs: dict = {}
            for name, spec in {**required, **optional}.items():
                connection = linked(node, name)
                if connection is not None:
                    value = resolve(*connection)
                elif name in named:
                    value = copy.deepcopy(named[name])
                elif name in required:
                    options = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
                    if "default" not in options:
                        raise ValueError(f"节点 {node_id}（{node_type}）缺少参数 {name}；可能是插件版本不同。")
                    value = options["default"]
                else:
                    continue
                if node_type == "KSampler" or node_type == "FaceDetailer":
                    if name == "seed":
                        value = seeds[node_id]
                if node_type == "FaceDetailer" and name == "wildcard":
                    value = ""
                if node_type == "EmptyLatentImage" and name == "batch_size":
                    value = 1
                if node_type == "SaveImage" and name == "filename_prefix":
                    value = filename_prefix
                if node_type == "CLIPTextEncode" and name == "text":
                    if connection is None:
                        raise ValueError("编码节点存在未映射的提示词，请使用配套模板。")
                    if node_id != "4":
                        validate_safe_prompt(value)
                # Combo choices cover checkpoint, detector, upscaler, sampler, etc.
                if spec and isinstance(spec[0], list) and not isinstance(value, list):
                    if value not in spec[0]:
                        raise ValueError(f"节点 {node_id}（{node_type}）的 {name} 在本机不可用：{value}")
                inputs[name] = value
            prompt[node_id] = {"class_type": node_type, "inputs": inputs}
            return [node_id, slot]
        finally:
            active.remove(node_id)

    resolve("56")
    return prompt


class ComfyClient:
    def __init__(self, base_url: str, timeout: float = 15) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        # A local ComfyUI request should never go through a system HTTP proxy.
        self.opener = build_opener(ProxyHandler({}))

    def request(self, route: str, data: dict | None = None):
        body = json.dumps(data).encode("utf-8") if data is not None else None
        request = Request(self.base_url + route, data=body,
                          headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            detail = exc.read(32768).decode("utf-8", errors="replace")
            try:
                parsed = json.loads(detail)
                error = parsed.get("error", {})
                message = error.get("message", str(error)) if isinstance(error, dict) else str(error)
                node_ids = ", ".join(parsed.get("node_errors", {}).keys())
                if node_ids:
                    message += f"；有问题的节点：{node_ids}"
            except (ValueError, AttributeError, TypeError):
                message = detail[:500]
            raise RuntimeError(f"ComfyUI HTTP {exc.code}：{message}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ConnectionError(f"无法连接 ComfyUI（{self.base_url}）：{exc}") from exc

    def thumbnail(self, image: dict) -> bytes | None:
        query = urlencode({name: image.get(name, "") for name in ("filename", "subfolder", "type")})
        with self.opener.open(self.base_url + "/view?" + query, timeout=self.timeout) as response:
            if int(response.headers.get("Content-Length", "0")) > 20 * 1024 * 1024:
                return None
            data = response.read(20 * 1024 * 1024 + 1)
        if len(data) > 20 * 1024 * 1024:
            return None
        try:
            from PIL import Image
        except ImportError:
            # Tk can decode PNG. The GUI subsamples this completed image once.
            return data if data.startswith(b"\x89PNG\r\n\x1a\n") else None
        with Image.open(io.BytesIO(data)) as source:
            if source.width * source.height > 40_000_000:
                return None
            source.thumbnail((720, 720))
            output = io.BytesIO()
            source.convert("RGB").save(output, format="PNG")
            return output.getvalue()


class _Stopped(Exception):
    pass


class BatchRunner:
    def __init__(self, config: BatchConfig, event_callback: Callable[[dict], None] | None = None):
        self.config = copy.deepcopy(config)
        self.event_callback = event_callback or (lambda event: None)
        self.pause_event = threading.Event()
        self.pause_event.set()
        self.stop_event = threading.Event()
        self.client = ComfyClient(self.config.server_url)
        self.run_dir: Path | None = None
        self._manifest = None
        self._current_prompt: str | None = None

    def _emit(self, event_type: str, **data) -> None:
        self.event_callback({"type": event_type, **data})

    def _record(self, event_type: str, **data) -> None:
        event = {"time": datetime.now().astimezone().isoformat(), "type": event_type, **data}
        if self._manifest is not None:
            self._manifest.write(json.dumps(event, ensure_ascii=False) + "\n")
            self._manifest.flush()

    def pause(self) -> None:
        self.pause_event.clear()
        self._emit("state", message="已暂停后续提交；当前已入队图片继续完成。")

    def resume(self) -> None:
        self.pause_event.set()
        self._emit("state", message="已继续。")

    def stop(self) -> None:
        self.stop_event.set()
        self.pause_event.set()
        self._emit("state", message="正在停止本批次；当前正在生成的图片不会被全局中断。")

    def _checkpoint(self) -> None:
        while not self.pause_event.wait(0.25):
            if self.stop_event.is_set():
                raise _Stopped()
        if self.stop_event.is_set():
            raise _Stopped()

    def _wait_for_history(self, prompt_id: str) -> dict:
        failures = 0
        ticks = 0
        while True:
            if self.stop_event.is_set():
                # Delete only this tool's waiting prompt; never call /interrupt.
                try:
                    self.client.request("/queue", {"delete": [prompt_id]})
                    self._record("stop_requested", prompt_id=prompt_id)
                except Exception as exc:
                    self._emit("log", message=f"未能移除本工具的等待任务：{exc}")
                raise _Stopped()
            try:
                history = self.client.request("/history/" + prompt_id)
                failures = 0
            except ConnectionError:
                failures += 1
                if failures > 8:
                    raise ConnectionError("ComfyUI 连接连续中断；本批次已停止。请检查队列后再开始，避免重复。")
                self._emit("log", message=f"连接暂时中断，正在重新查询同一任务（{failures}/8）；不会重新提交。")
                self.stop_event.wait(min(failures, 5))
                continue
            if prompt_id in history:
                entry = history[prompt_id]
                status = entry.get("status", {})
                messages = status.get("messages", [])
                error_messages = [item[1] for item in messages
                                  if isinstance(item, list) and len(item) > 1
                                  and item[0] in {"execution_error", "execution_interrupted"}]
                if status.get("status_str") == "error" or error_messages:
                    detail = error_messages[-1] if error_messages else {}
                    message = detail.get("exception_message", "执行出错或被中断") if isinstance(detail, dict) else str(detail)
                    raise RuntimeError(f"ComfyUI 任务失败：{message[:1500]}")
                if status.get("completed") or "56" in entry.get("outputs", {}):
                    return entry
            ticks += 1
            if ticks % 60 == 0:
                self._emit("log", message=f"仍在等待本次图片完成：{prompt_id}（可能正在排队或细化）。")
            self.stop_event.wait(1)

    def run(self) -> dict:
        done = 0
        total = 0
        status = "error"
        try:
            self.config.validate()
            workflow = load_workflow(self.config.workflow_path)
            catalog, stats = load_catalog(self.config.dictionary_path or None)
            random_seed = self.config.random_seed if self.config.random_seed is not None else secrets.randbits(63)
            chosen = select_groups(catalog, self.config.groups, self.config.mode, random_seed, self.config.repeat)
            rng = random.Random(random_seed ^ 0x5A17C0DE)
            plan = []
            for group_index, group in enumerate(chosen, 1):
                for image_index in range(1, rng.randint(self.config.min_images, self.config.max_images) + 1):
                    plan.append({"group_index": group_index, "image_index": image_index,
                                 "key": group.key, "title": group.title, "tags": group.tags,
                                 "source": group.source,
                                 "seeds": {key: rng.randrange(2**63) for key in ("5", "43", "18", "47")}})
            total = len(plan)
            self._emit("state", message="正在连接 ComfyUI 并检查节点、模型与参数……")
            self._checkpoint()
            object_info = self.client.request("/object_info")
            if not isinstance(object_info, dict):
                raise ValueError("ComfyUI 节点信息格式不正确。")
            run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
            prefix_root = "AutoBatch/" + run_id
            # Compile before creating a run or submitting any GPU work.
            compile_prompt(workflow, object_info, self.config, plan[0]["tags"],
                           plan[0]["seeds"], prefix_root + "/check")
            self.run_dir = APP_DIR / "runs" / run_id
            self.run_dir.mkdir(parents=True, exist_ok=False)
            _write_json(self.run_dir / "plan.json", {"config": self.config.to_dict(),
                        "random_seed": random_seed, "stats": stats, "total_images": total,
                        "output_prefix": prefix_root, "tasks": plan})
            self._manifest = (self.run_dir / "manifest.jsonl").open("a", encoding="utf-8")
            self._emit("plan", groups=self.config.groups, total_images=total, stats=stats,
                       source=stats, run_dir=str(self.run_dir), random_seed=random_seed)
            self._emit("log", message=f"已计划 {self.config.groups} 组、{total} 张；随机种子 {random_seed}。")
            self._emit("log", message=f"图片由 ComfyUI 保存到 output/{prefix_root}/；任务记录：{self.run_dir}")
            client_id = "auto-batch-" + uuid.uuid4().hex
            for task_index, task in enumerate(plan, 1):
                self._checkpoint()
                prefix = f"{prefix_root}/g{task['group_index']:04d}_{task['image_index']:02d}"
                prompt = compile_prompt(workflow, object_info, self.config,
                                        task["tags"], task["seeds"], prefix)
                self._record("submitting", task_index=task_index, **task)
                try:
                    response = self.client.request("/prompt", {"prompt": prompt, "client_id": client_id})
                except ConnectionError as exc:
                    self._record("submission_unknown", task_index=task_index)
                    raise ConnectionError("提交结果未知，为避免重复跑图没有自动重试。请先检查 ComfyUI 队列和任务记录。") from exc
                prompt_id = response.get("prompt_id")
                if not prompt_id or response.get("node_errors"):
                    raise RuntimeError("ComfyUI 拒绝了任务，请检查节点和模型；本工具未重试。")
                self._current_prompt = prompt_id
                self._record("submitted", task_index=task_index, prompt_id=prompt_id)
                self._emit("state", message=f"正在生成第 {task_index}/{total} 张 · 第 {task['group_index']} 组")
                entry = self._wait_for_history(prompt_id)
                images = entry.get("outputs", {}).get("56", {}).get("images", [])
                if not images:
                    raise RuntimeError("任务完成但最终节点 56 没有图片，请检查工作流输出。")
                done += 1
                self._record("completed", task_index=task_index, prompt_id=prompt_id,
                             images=images, **task)
                self._current_prompt = None
                self._emit("progress", done=done, total=total,
                           group_index=task["group_index"], prompt_id=prompt_id)
                self._emit("log", message=f"[{done}/{total}] 第 {task['group_index']} 组 · {task['title']} · {images[0]['filename']}")
                if self.config.preview and not self.stop_event.is_set():
                    try:
                        data = self.client.thumbnail(images[0])
                        self._emit("image", image=images[0], preview_data=data)
                    except Exception as exc:
                        self._emit("log", message=f"缩略图读取失败，继续跑图：{exc}")
            status = "completed"
        except _Stopped:
            status = "stopped"
        except Exception as exc:
            self._record("error", message=str(exc), prompt_id=self._current_prompt)
            self._emit("error", message=str(exc))
            raise
        finally:
            result = {"status": status, "done": done, "total": total,
                      "run_dir": str(self.run_dir) if self.run_dir else "",
                      "pending_prompt_id": self._current_prompt}
            if self.run_dir is not None:
                _write_json(self.run_dir / "summary.json", result)
            if self._manifest is not None:
                self._manifest.close()
                self._manifest = None
            self._emit("done", result=result)
        return result
