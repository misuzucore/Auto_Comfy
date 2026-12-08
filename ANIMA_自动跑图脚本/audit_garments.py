# -*- coding: utf-8 -*-
"""审计：把 v2 字典里所有 tag 过一遍「服装词表」，列出漏网的服装/配饰 tag。"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

GARMENT_STEMS = """
shirt skirt dress gown robe cloak cape coat jacket cardigan sweater hoodie vest blazer suit uniform
serafuku sailor kimono yukata hanfu qipao cheongsam apron swimsuit bikini monokini leotard bodysuit
catsuit lingerie bra panties panty underwear pantyhose stocking thighhigh sock tights legwarmer garter
belt harness choker necklace earring bracelet anklet armlet glasses sunglasses goggles eyepatch hat cap
hood headdress veil tiara crown ribbon bow bowtie necktie scarf neckerchief bandana muffler glove mitten
boot shoe heel sandal sneaker loafer slipper pump spat gaiter short pants jeans trouser legging overall
fundoshi loincloth sarashi towel costume outfit clothes clothing attire garment corset bodice chemise
negligee babydoll camisole petticoat bloomer buruma sarong tabard poncho habit jumpsuit waistcoat
capelet pleat tassel fringe sequin holster pastie pasties obi kanzashi hairpin hairband hairclip
cuff lapel collar neckline hemline sleeve zipper buckle pocket seam stud suspender
cotton silk satin leather latex rubber denim wool knitwear lace mesh nylon spandex velvet suede chiffon
tulle organza plaid striped stripe floral checkered houndstooth camo embroidery frill ruffle
backless strapless halterneck sleeveless cutout slitless
swimsuit swimwear nightgown pyjama pajama pantsuit shortsuit
""".split()

# 明显不是服装的同形词（避免误伤）
EXCEPTIONS = {
    "cap", "hood", "ring", "tie", "bow", "suit", "vest", "stud", "seam", "cuff", "pleat", "fringe",
    "pump", "pants", "short", "breath", "mesh",
}
# 这些词单独出现时确实可能是服装，但也可能是别的意思 → 只做「组合词」判断
AMBIGUOUS = {"cap", "hood", "ring", "tie", "bow", "suit", "vest", "stud", "seam", "cuff", "pleat",
             "fringe", "pump", "pants", "short", "breath", "mesh", "pocket", "chain"}


def has_garment(tag: str) -> str | None:
    words = re.findall(r"[a-z\-']+", tag.lower())
    for w in words:
        for stem in GARMENT_STEMS:
            if w == stem:
                if stem in AMBIGUOUS:
                    continue
                return stem
            if len(stem) >= 4 and w.startswith(stem) and len(w) <= len(stem) + 3:
                return stem
    return None


STATE_RE = re.compile(
    r"\b(lift|lifted|lifting|pull|pulled|pulling|aside|around one leg|unbuttoned|unzipped|"
    r"open (shirt|jacket|coat|clothes)|torn|ripped|wet clothes|see-through|transparent|sheer|"
    r"undress\w*|half-naked|nude|naked|topless|bottomless|no bra|no panties|no shoes|barefoot|"
    r"strap slip|clothes in mouth|panties in mouth|underwear only|clothed|skin tight|cameltoe|"
    r"wedgie|covered nipples|covered pussy|breasts out|clothes off|clothes lift|panty pull|"
    r"pantyhose pull|disheveled|clothes aside|partially undressed)\b", re.I)


def main() -> None:
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "dictionary_anima_v2.html")
    raw = src.read_text(encoding="utf-8")
    chains = re.findall(r'<pre class="chain">(.*?)</pre>', raw, re.S)
    import html as htmlmod
    tags = Counter()
    for c in chains:
        for t in htmlmod.unescape(c).split(","):
            t = t.strip()
            if t:
                tags[t.lower()] += 1
    print("unique tags in v2:", len(tags))
    leaks = []
    for tag, n in tags.items():
        hit = has_garment(tag)
        if not hit:
            continue
        if STATE_RE.search(tag) and not any(
                k in tag for k in ("swimsuit", "bikini", "leotard", "kimono", "yukata", "apron",
                                   "uniform", "gloves", "boots", "shoes", "socks", "stockings")):
            continue
        leaks.append((n, tag, hit))
    leaks.sort(reverse=True)
    print("leaks:", len(leaks))
    for n, tag, hit in leaks:
        print(f"  {n:>4}  {tag}   ← {hit}")


if __name__ == "__main__":
    main()
