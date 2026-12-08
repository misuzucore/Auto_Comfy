# -*- coding: utf-8 -*-
"""把「去字_蠕动循环.gif」拆成 GUI 用的逐帧 PNG。

用法：python make_mascot.py [gif路径] [输出目录] [每几帧取一帧]
默认输出到脚本同级的 assets/mascot。
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageSequence

TARGET_H = 112


def build(gif_path: Path, out_dir: Path, step: int = 2) -> int:
    im = Image.open(gif_path)
    frames = []
    for i, fr in enumerate(ImageSequence.Iterator(im)):
        if i % step:
            continue
        frames.append(fr.convert("RGBA"))
    if not frames:
        raise SystemExit("这个文件里没有帧")

    # 所有帧一起算包围盒，避免逐帧裁剪导致抖动
    left = top = 10 ** 9
    right = bottom = -1
    for fr in frames:
        box = fr.getchannel("A").getbbox()
        if not box:
            continue
        left, top = min(left, box[0]), min(top, box[1])
        right, bottom = max(right, box[2]), max(bottom, box[3])
    pad = 2
    crop = (max(0, left - pad), max(0, top - pad),
            min(frames[0].width, right + pad), min(frames[0].height, bottom + pad))
    print("crop box:", crop, "| frames:", len(frames))

    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("frame_*.png"):
        old.unlink()

    w, h = crop[2] - crop[0], crop[3] - crop[1]
    scale = TARGET_H / h
    size = (max(1, round(w * scale)), TARGET_H)
    for i, fr in enumerate(frames):
        fr.crop(crop).resize(size, Image.LANCZOS).save(out_dir / f"frame_{i:02d}.png")
    print(f"saved {len(frames)} frames -> {size[0]}x{size[1]} in {out_dir}")
    return len(frames)


def main() -> None:
    here = Path(__file__).resolve().parent
    gif = Path(sys.argv[1]) if len(sys.argv) > 1 else here / "mascot_source.gif"
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else here / "assets" / "mascot"
    step = int(sys.argv[3]) if len(sys.argv) > 3 else 2
    if not gif.is_file():
        raise SystemExit(f"找不到 gif：{gif}")
    build(gif, out, step)


if __name__ == "__main__":
    main()
