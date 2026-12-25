"""命令行版：在终端里输入要跑多少组，然后自动跑图。

用法：
    python tag_batch.py                 # 交互输入
    python tag_batch.py 100             # 直接跑 100 组
    python tag_batch.py --count 50 --mode clothing --r18g
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from tag_catalog import build_pool, load_dictionary, pool_stats
from tag_config import load_config, save_config, APP_DIR
from tag_engine import BatchRunner, ComfyClient, ComfyError, RunSettings, filter_pool, resolve_sequential_range
from tag_workflow import load_api_template, validate_template


def ask(prompt: str, default: str) -> str:
    try:
        value = input(f"{prompt}（回车 = {default}）：").strip()
    except EOFError:
        return default
    return value or default


def main() -> int:
    parser = argparse.ArgumentParser(description="ComfyUI 按 tag 字典批量跑图（命令行）")
    parser.add_argument("count", nargs="?", type=int, help="跑多少组 tag")
    parser.add_argument("--count", dest="count_opt", type=int)
    parser.add_argument("--mode", choices=["action", "clothing", "mixed"], help="抽样来源")
    parser.add_argument("--sequential", action="store_true", help="按字典顺序产图（替代随机抽样）")
    parser.add_argument("--seq-start", type=int, help="顺序产图起始组（从 1 开始）")
    parser.add_argument("--seq-end", type=int, help="顺序产图结束组（含该组，0=到末尾）")
    parser.add_argument("--all", dest="run_all", action="store_true", help="一键顺序跑满当前抽样来源的全部组")
    parser.add_argument("--r18g", action="store_true", help="从 R18G 分区一起抽")
    parser.add_argument("--no-r18g", action="store_true", help="不抽 R18G（默认）")
    parser.add_argument("--dictionary", help="tag 字典 html 路径")
    parser.add_argument("--template", help="API 格式工作流 json 路径")
    parser.add_argument("--server", help="ComfyUI 地址，如 http://127.0.0.1:10721")
    parser.add_argument("--min-images", type=int)
    parser.add_argument("--max-images", type=int)
    parser.add_argument("--keep-clothing", action="store_true", help="服装主题任务时不要清空③服饰节点")
    parser.add_argument("--preview", action="store_true", help="（命令行没有预览，仅为兼容）")
    parser.add_argument("--turbo", action="store_true", help="使用 Turbo 工作流（少步低 CFG）")
    parser.add_argument("--variant", default=None, choices=["standard", "turbo"],
                        help="工作流版本：standard / turbo")
    parser.add_argument("--modules", default=None,
                        help="要开启的增强模块，逗号分隔：hires,face,eyes,hands,upscale（不给就用配置）")
    parser.add_argument("--no-modules", action="store_true", help="所有增强模块全关（只跑基础生成）")
    parser.add_argument("--portrait", dest="portrait", action="store_true", default=None,
                        help="竖图 1024x1536")
    parser.add_argument("--landscape", dest="portrait", action="store_false",
                        help="横图 1536x1024")
    parser.add_argument("--random-aspect", action="store_true",
                        help="每张随机抽取竖图或横图")
    parser.add_argument("--lora", help="角色 LoRA 文件名（如 小春_小白.safetensors）")
    parser.add_argument("--lora-strength", type=float, help="角色 LoRA 强度，默认 1.0")
    parser.add_argument("--lora-only", action="store_true", help="只启用这个 LoRA，关掉其它槽位")
    parser.add_argument("--share-format", choices=["png", "jpg", "webp"], help="_Share_ 无工作流副本输出格式")
    parser.add_argument("--share-quality", type=int, help="_Share_ JPG/WebP 压缩画质 (50~100)")
    parser.add_argument("--yes", action="store_true", help="不交互，直接用配置")
    args = parser.parse_args()

    cfg = load_config()
    if args.dictionary:
        cfg["dictionary"] = args.dictionary
    if args.template:
        cfg["api_template"] = args.template
    if args.server:
        cfg["server_url"] = args.server
    if args.mode:
        cfg["mode"] = args.mode
    if args.sequential or args.run_all or args.seq_start is not None or args.seq_end is not None:
        cfg["order_mode"] = "sequential"
    if args.seq_start is not None:
        cfg["seq_start"] = max(1, int(args.seq_start))
    if args.seq_end is not None:
        cfg["seq_end"] = max(0, int(args.seq_end))
    if args.run_all:
        cfg["seq_start"] = 1
        cfg["seq_end"] = 0
    if args.r18g:
        cfg["include_r18g"] = True
    if args.no_r18g:
        cfg["include_r18g"] = False
    if args.min_images:
        cfg["min_images"] = args.min_images
    if args.max_images:
        cfg["max_images"] = args.max_images
    if args.keep_clothing:
        cfg["clear_clothing_node"] = False
    if args.turbo:
        args.variant = "turbo"
    if args.variant:
        cfg["variant"] = args.variant
        paths = cfg.get("variant_paths") or {}
        if paths.get(args.variant):
            cfg["api_template"] = paths[args.variant]
    if args.no_modules:
        cfg["modules"] = {k: False for k in (cfg.get("modules") or {})}
    if args.modules is not None:
        wanted = {m.strip().lower() for m in args.modules.split(",") if m.strip()}
        cfg["modules"] = {k: (k in wanted) for k in (cfg.get("modules") or {})}
    if args.portrait is not None:
        cfg["portrait"] = bool(args.portrait)
        cfg["aspect_mode"] = "portrait" if args.portrait else "landscape"
    if args.random_aspect:
        cfg["aspect_mode"] = "random"
        cfg["portrait"] = True
    if args.lora:
        cfg["lora_name"] = args.lora
    if args.lora_strength is not None:
        cfg["lora_strength"] = args.lora_strength
    if args.lora_only:
        cfg["lora_only"] = True
    if args.share_format:
        cfg["share_format"] = args.share_format
    if args.share_quality is not None:
        cfg["share_quality"] = max(50, min(100, int(args.share_quality)))

    try:
        groups = load_dictionary(cfg["dictionary"])
    except (FileNotFoundError, ValueError) as exc:
        print(f"[错误] {exc}")
        return 2
    stats = pool_stats(groups)
    print("=" * 60)
    print(f"字典：{cfg['dictionary']}")
    print(f"　共 {stats['total']} 组｜动作场景 {stats['action']}｜服装主题 {stats['clothing']}｜R18G {stats['r18g']}")
    print("=" * 60)

    count = args.count_opt or args.count
    if count is None and not args.yes and not args.run_all and cfg.get("order_mode") != "sequential":
        count = int(ask("要跑多少组 tag", str(cfg["count"])))

    if not args.yes and not args.count_opt and not args.count and not args.run_all and not args.mode:
        mode_in = ask("抽样来源 [1]动作场景 [2]服装主题 [3]混合", {"action": "1", "clothing": "2", "mixed": "3"}[cfg["mode"]])
        cfg["mode"] = {"1": "action", "2": "clothing", "3": "mixed"}.get(mode_in.strip(), cfg["mode"])
        r18 = ask("是否包含 R18G 分区 (y/N)", "y" if cfg["include_r18g"] else "n").lower()
        cfg["include_r18g"] = r18.startswith("y")

    pool = filter_pool(groups, cfg["mode"], cfg["include_r18g"], cfg.get("skip_groups", ""))
    if not pool:
        print("[错误] 当前筛选条件下没有可用的 tag 组")
        return 2
    if cfg.get("order_mode") == "sequential":
        s_start, s_end, rng_cnt = resolve_sequential_range(len(pool), cfg.get("seq_start", 1), cfg.get("seq_end", 0))
        if count is None or args.run_all:
            count = rng_cnt
        else:
            count = max(1, int(count))
            s_end = min(len(pool), s_start + count - 1)
        cfg["seq_start"] = s_start
        cfg["seq_end"] = s_end
        print(f"池子：{len(pool)} 组｜顺序产图：第 {s_start}~{s_end} 组（共 {count} 组）｜每组 {cfg['min_images']}~{cfg['max_images']} 张")
    else:
        count = max(1, int(count or cfg["count"]))
        print(f"池子：{len(pool)} 组｜随机抽 {count} 组｜每组 {cfg['min_images']}~{cfg['max_images']} 张")
    mods = [k for k, v in (cfg.get("modules") or {}).items() if v]
    am_txt = {"portrait": "竖图", "landscape": "横图", "random": "随机（竖/横）"}.get(
        cfg.get("aspect_mode", "portrait"), "竖图"
    )
    print(f"增强模块：{', '.join(mods) if mods else '全关（只跑基础生成）'}｜画幅：{am_txt}")
    if cfg.get("lora_name"):
        print(f"角色 LoRA：{cfg['lora_name']}（强度 {cfg.get('lora_strength', 1.0)}"
              f"{'，只启用这一个' if cfg.get('lora_only') else ''}）")

    # 检查服务与模板
    client = ComfyClient(cfg["server_url"])
    try:
        stats_srv = client.stats()
        print(f"ComfyUI 已连接：{stats_srv.get('system', {}).get('comfyui_version', '?')} @ {cfg['server_url']}")
    except ComfyError as exc:
        print(f"[错误] {exc}")
        return 3
    template = load_api_template(cfg["api_template"])
    problems = validate_template(template)
    if problems:
        print("[错误] 工作流模板不对：")
        for p in problems:
            print("　-", p)
        return 4

    settings = RunSettings(
        server_url=cfg["server_url"],
        api_template=cfg["api_template"],
        ui_workflow=cfg.get("ui_workflow", ""),
        dictionary=cfg["dictionary"],
        count=count,
        mode=cfg["mode"],
        order_mode=cfg.get("order_mode", "random"),
        seq_start=int(cfg.get("seq_start", 1) or 1),
        seq_end=int(cfg.get("seq_end", 0) or 0),
        include_r18g=cfg["include_r18g"],
        min_images=int(cfg["min_images"]),
        max_images=int(cfg["max_images"]),
        clear_clothing_node=bool(cfg["clear_clothing_node"]),
        seed_mode=cfg["seed_mode"],
        fixed_seed=int(cfg.get("fixed_seed") or 0),
        prefix=cfg["prefix"],
        texts=cfg.get("texts") or {},
        preview=False,
        modules=dict(cfg.get("modules") or {}),
        portrait=bool(cfg.get("portrait", True)),
        aspect_mode=str(cfg.get("aspect_mode", "") or ""),
        lora_name=cfg.get("lora_name", ""),
        lora_strength=float(cfg.get("lora_strength") or 1.0),
        lora_only=bool(cfg.get("lora_only", True)),
        share_format=str(cfg.get("share_format", "png") or "png"),
        share_quality=int(cfg.get("share_quality", 95) or 95),
        job_timeout=int(cfg.get("job_timeout") or 900),
        retry_count=int(cfg.get("retry_count", 1)),
    )

    started = time.time()

    def on_event(ev: dict) -> None:
        kind = ev.get("kind")
        if kind == "status":
            print("  " + ev["text"])
        elif kind == "progress":
            print(f"\n[{ev['index']}/{ev['total']}] {ev['section']} › {ev['group']}")
        elif kind == "stage_start":
            name = (ev.get("label") or "模块")[:12]
            sys.stdout.write(f"\r   {name:<12}{'░' * 16} …" + "   ")
            sys.stdout.flush()
        elif kind == "stage":
            name = (ev.get("label") or "模块")[:12]
            value, maxv = int(ev.get("value") or 0), int(ev.get("max") or 0)
            if maxv:
                fill = max(0, min(16, int(round(16 * value / maxv))))
                sys.stdout.write(f"\r   {name:<12}{'█' * fill}{'░' * (16 - fill)} {value}/{maxv}" + "   ")
                sys.stdout.flush()
        elif kind == "stage_done":
            sys.stdout.write("\n")
            sys.stdout.flush()
        elif kind == "job":
            print()
            print(f"    ✓ 第 {ev['shot']}/{ev['repeat']} 张 seed={ev['seed']} → {', '.join(ev['images'][:2])}")
        elif kind == "warn":
            print(f"    ! {ev['group']}：{ev['message']}")
        elif kind == "error":
            print(f"    ✗ {ev['group']}：{ev['message']}")
        elif kind == "done":
            s = ev["summary"]
            mins = (time.time() - started) / 60
            print("\n" + "=" * 60)
            print(f"结束：{s['groups']} 组 / {s['images']} 张 / 出错 {s['errors']} 次 / 用时 {mins:.1f} 分钟")
            if s.get("stopped"):
                print("（被手动停止）")
            print("=" * 60)

    runner = BatchRunner(settings, groups, on_event, log_path=APP_DIR / "运行日志.jsonl")
    try:
        runner.run()
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，正在停止…")
        runner.stop()
        client.interrupt()
        client.clear_queue()
    except ComfyError as exc:
        print(f"[错误] {exc}")
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
