# -*- coding: utf-8 -*-
"""生成 ANIMA 专用字典：原字典 + 自然语言描述（光影/镜头/质感/氛围/衣服状态）。

原则：
  · 不动组名、分区、组数、原有 tag；
  · 不加入任何改变身材（胸/腰/腿/身高/胖瘦）或改变服装种类（裙/衬衫/内衣…）的词；
  · 只补充「画面语言」和「衣物状态」（衣领松了、肩带滑落、下摆掀起…）。

用法：python make_anima_dictionary.py 原字典.html 输出.html
"""
from __future__ import annotations

import hashlib
import random
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------- 片段库
# 每条 = (文本, 去重用的锚词)
LIGHT = [
    ("soft window light coming from the left", ["window light", "sunlight"]),
    ("warm late-afternoon sunlight", ["sunlight", "golden hour"]),
    ("cool blue light before sunrise", ["blue light"]),
    ("dim indoor lighting from a single lamp", ["lamp", "indoor lighting"]),
    ("gentle rim light along the silhouette", ["rim light"]),
    ("flat overcast daylight", ["overcast"]),
    ("dappled light through blinds", ["blinds"]),
    ("soft candlelight glow", ["candlelight"]),
    ("direct flash from the camera", ["flash"]),
    ("neon glow spilling in from outside", ["neon"]),
]
CAMERA = [
    ("medium shot, camera slightly above eye level", ["eye level"]),
    ("low-angle shot looking up at the subject", ["low-angle", "from below"]),
    ("close three-quarter view", ["three-quarter"]),
    ("slightly tilted dutch angle", ["dutch angle"]),
    ("shallow depth of field with a softly blurred background", ["depth of field"]),
    ("wider framing that shows part of the room", ["wide shot"]),
    ("framed from behind the shoulder", ["from behind"]),
    ("tight framing on the upper body", ["close-up", "upper body"]),
    ("eye-level composition with the subject centered", ["centered"]),
    ("slight telephoto compression, background gently out of focus", ["telephoto"]),
]
TEXTURE = [
    ("detailed fabric folds", ["fabric folds"]),
    ("fine hair strands catching the light", ["hair strands"]),
    ("subtle skin shading with soft highlights", ["skin shading"]),
    ("crisp lineart with gentle gradient shading", ["lineart"]),
    ("clean anime cel shading", ["cel shading"]),
    ("a touch of film grain", ["film grain"]),
    ("soft bloom around the highlights", ["bloom"]),
    ("careful attention to hands and fingers", ["detailed hands"]),
    ("glossy highlights on the eyes", ["glossy highlights"]),
    ("natural color grading, slightly muted", ["color grading"]),
]
MOOD = [
    ("quiet, intimate atmosphere", ["intimate"]),
    ("relaxed and unhurried mood", ["relaxed"]),
    ("playful, teasing mood", ["teasing"]),
    ("tense anticipation in the air", ["anticipation"]),
    ("warm and cozy feeling", ["cozy"]),
    ("cool, detached mood", ["detached"]),
    ("dreamy, hazy atmosphere", ["hazy", "dreamy"]),
    ("everyday slice-of-life feeling", ["slice-of-life"]),
]
# 衣服「状态」——只描述状态，不点名服装种类
CLOTH_STATE = [
    ("the collar sits loose", ["collar"]),
    ("one strap has slipped off the shoulder", ["strap"]),
    ("the front is unbuttoned", ["unbuttoned", "button"]),
    ("the hem is slightly lifted", ["hem"]),
    ("the sleeves are pushed up", ["sleeves"]),
    ("the fabric is wrinkled from movement", ["wrinkled"]),
    ("the fabric is damp and clings to the skin", ["damp", "wet"]),
    ("the zipper is half open", ["zipper"]),
    ("the waistband is pulled down a little", ["waistband"]),
    ("the clothes are half removed", ["half removed", "undressed"]),
    ("the fabric is stretched tight across the body", ["stretched"]),
    ("a bare shoulder where the fabric slipped", ["bare shoulder"]),
]

# 身材 / 服装种类的黑名单：绝不出现在新增片段里
FORBIDDEN = [
    "breast", "cleavage", "curvy", "plump", "slim", "skinny", "muscular", "tall", "short",
    "thick thighs", "wide hips", "waist", "belly", "abs", "bust", "chest size",
    "skirt", "dress", "shirt", "blouse", "bra", "panties", "underwear", "bikini",
    "leotard", "bodysuit", "coat", "jacket", "shorts", "pants", "jeans", "stockings",
    "pantyhose", "thighhighs", "boots", "heels", "gloves", "hat", "uniform", "kimono",
]


def _clean(frag: str) -> str:
    low = frag.lower()
    for bad in FORBIDDEN:
        if re.search(rf"\b{re.escape(bad)}\b", low):
            raise SystemExit(f"片段含有禁用词 {bad!r}：{frag}")
    return frag


for _pool in (LIGHT, CAMERA, TEXTURE, MOOD, CLOTH_STATE):
    for _frag, _anchors in _pool:
        _clean(_frag)


def _hit(chain_low: str, anchors: list[str]) -> bool:
    return any(a in chain_low for a in anchors)


def _pick(pool, chain_low: str, rng: random.Random, used: set[str], tries: int = 6):
    candidates = [f for f, a in pool if f not in used and not _hit(chain_low, a)]
    if not candidates:
        return None
    return rng.choice(candidates)


NUDE_RE = re.compile(r"\b(nude|naked|completely nude|topless|bottomless)\b", re.I)
FABRIC_TEXTS = {"detailed fabric folds"}


def extend(chain: str, theme: str, seed_text: str) -> str:
    rng = random.Random(int(hashlib.sha1(seed_text.encode("utf-8")).hexdigest()[:12], 16))
    chain_low = chain.lower()
    nude = bool(NUDE_RE.search(chain_low))
    used: set[str] = set()
    adds: list[str] = []

    def take(pool, n=1):
        for _ in range(n):
            frag = _pick(pool, chain_low, rng, used)
            if frag:
                used.add(frag)
                adds.append(frag)

    texture_pool = TEXTURE
    if nude:                      # 没穿衣服就别写布料
        texture_pool = [(f, a) for f, a in TEXTURE if f not in FABRIC_TEXTS]
        cloth_pool = []
    else:
        cloth_pool = CLOTH_STATE

    take(LIGHT)
    take(CAMERA)
    take(texture_pool)
    if rng.random() < 0.7:
        take(MOOD)
    # 服装主题组：多写两条衣服状态；动作组：一半概率写一条
    if cloth_pool and theme == "clothing":
        take(cloth_pool, 2)
    elif cloth_pool and rng.random() < 0.5:
        take(cloth_pool, 1)

    if not adds:
        return chain
    base = chain.strip().rstrip(",")
    extra = ", ".join(adds)
    return f"{base}, {extra}" if base else extra


CARD_RE = re.compile(
    r'(?P<head>data-tags=")(?P<tags>[^"]*)'
    r'(?P<mid>"[^>]*>.*?<span class="badge">)(?P<badge>\d+)'
    r'(?P<between></span>.*?<pre class="chain"[^>]*>)(?P<pre>.*?)(?P<close></pre>)',
    re.S,
)
THEME_RE = re.compile(r'class="card[^"]*"')
NAME_RE = re.compile(r'data-name="([^"]*)"')


def main() -> None:
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "dictionary.html")
    dst = Path(sys.argv[2] if len(sys.argv) > 2 else "dictionary_anima.html")
    html = src.read_text(encoding="utf-8")

    stats = {"cards": 0, "extended": 0, "skipped": 0, "before": 0, "after": 0}
    last_section = ""

    def repl(m: re.Match) -> str:
        tags = m.group("tags")
        if not tags.strip():
            stats["cards"] += 1
            stats["skipped"] += 1
            return m.group(0)
        head_start = m.start()
        # 找这张卡的主题（data-theme="action|clothing"）与组名
        window = html[max(0, head_start - 600):head_start]
        theme = "clothing" if 'data-theme="clothing"' in window else "action"
        name_m = list(NAME_RE.finditer(window))
        name = name_m[-1].group(1) if name_m else ""
        new_tags = extend(tags, theme, f"{last_section}|{name}")
        stats["cards"] += 1
        if new_tags != tags:
            stats["extended"] += 1
        stats["before"] += len([t for t in tags.split(",") if t.strip()])
        stats["after"] += len([t for t in new_tags.split(",") if t.strip()])
        badge = str(len([t for t in new_tags.split(",") if t.strip()]))
        return (m.group("head") + new_tags + m.group("mid") + badge
                + m.group("between") + new_tags + m.group("close"))

    out = CARD_RE.sub(repl, html)
    dst.write_text(out, encoding="utf-8")
    print(f"cards {stats['cards']}（扩展 {stats['extended']}，空组 {stats['skipped']}）")
    print(f"tag 数 {stats['before']} → {stats['after']}（平均 +"
          f"{(stats['after'] - stats['before']) / max(1, stats['extended']):.1f} 条/组）")
    print("写出：", dst)


if __name__ == "__main__":
    main()
