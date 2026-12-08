# -*- coding: utf-8 -*-
"""从 ComfyUI /history 把某一批（或几批）提交过的 prompt 原样重跑一遍，用来还原被误删的成图。

用法：
    python restore_from_history.py 232214            # 预览这一批要用多少张、估时
    python restore_from_history.py 232214 --run      # 真的重跑
    python restore_from_history.py 232214 231945 --run
    python restore_from_history.py 232214 --run --limit 5
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:10721"


def get(path: str, timeout: int = 30):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def post(path: str, payload: dict, timeout: int = 30):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def estimate(prompt: dict) -> float:
    """粗略估计单张耗时（秒）。"""
    steps = (prompt.get("42") or {}).get("inputs", {}).get("steps", 41)
    hires = bool((prompt.get("74") or {}).get("inputs", {}).get("boolean"))
    face = bool((prompt.get("75") or {}).get("inputs", {}).get("boolean"))
    hands = bool((prompt.get("81") or {}).get("inputs", {}).get("boolean"))
    up = bool((prompt.get("82") or {}).get("inputs", {}).get("boolean"))
    base = 1.6 * float(steps)                     # 每步约 1.6s（1024×1536 基准）
    if hires:
        base += 12
    if face:
        base += 18
    if hands:
        base += 18
    if up:
        base += 20
    return base


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    run = "--run" in sys.argv
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
        args = [a for a in args if a != str(limit)]
    if not args:
        print(__doc__)
        raise SystemExit(2)

    hist = get("/history?max_items=500", timeout=60)
    picked = []
    for pid, ent in hist.items():
        prompt = (ent.get("prompt") or [None, None, {}])[2]
        prefix = ((prompt.get("48") or {}).get("inputs") or {}).get("filename_prefix", "")
        if any(tag in prefix for tag in args):
            picked.append((prefix, pid, prompt))
    picked.sort(key=lambda x: x[0])
    if limit:
        picked = picked[:limit]
    if not picked:
        print("history 里没找到这些批次，可能已被清理（默认只保留最近 500 条）")
        return

    total = sum(estimate(p) for _, _, p in picked)
    print(f"找到 {len(picked)} 张，预计耗时 {total/60:.0f} 分钟")
    for prefix, _, _ in picked[:5]:
        print("  ", prefix)
    if len(picked) > 5:
        print(f"   … 其余 {len(picked)-5} 张")
    if not run:
        print("\n加 --run 才会真的重跑")
        return

    done = 0
    for prefix, pid, prompt in picked:
        body = {"prompt": prompt, "client_id": f"restore-{int(time.time())}"}
        try:
            resp = post("/prompt", body)
        except urllib.error.HTTPError as exc:  # noqa: F821
            print("提交失败", prefix, exc.read()[:300])
            continue
        new_id = resp.get("prompt_id")
        while True:
            time.sleep(3)
            h = get(f"/history/{new_id}")
            ent = h.get(new_id) or {}
            status = (ent.get("status") or {}).get("status_str")
            if status:
                break
        done += 1
        print(f"[{done}/{len(picked)}] {prefix}  ({status})", flush=True)


if __name__ == "__main__":
    import urllib.error  # noqa: F401
    main()
