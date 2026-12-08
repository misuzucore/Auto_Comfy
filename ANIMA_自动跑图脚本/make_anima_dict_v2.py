# -*- coding: utf-8 -*-
"""从「原始 docx 解析结果」生成 ANIMA v2 字典。

规则（用户要求）：
  · 组名 / 分区 / 组数完全保持原样；
  · **保留 NSFW 内容**（性行为、体液、身体部位、R18G 等一律保留）；
  · 去掉「人物身材」类描述（胸围/腿粗/腰/身高/年龄体型…）；
  · 去掉「具体服装」描述（款式/材质/图案/配饰…），但**衣服状态**保留；
  · 每组末尾追加自然语言描述（光影 / 镜头 / 质感 / 氛围 / 衣物状态）。

输入：structure2.json（parse_doc2.py 的输出）
输出：dictionary_anima_v2.html
"""
from __future__ import annotations

import hashlib
import html as htmlmod
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

# ------------------------------------------------------------------ 分类词表
STATE_RE = re.compile(
    r"\b(lift|lifted|lifting|pull|pulled|pulling|aside|around one leg|unbuttoned|unzipped|"
    r"open (shirt|jacket|coat|clothes)|torn|ripped|wet clothes|see-through|transparent|sheer|"
    r"undress\w*|half-naked|nude|naked|topless|bottomless|no bra|no panties|no shoes|barefoot|"
    r"strap slip|clothes in mouth|panties in mouth|underwear only|clothed|skin tight|cameltoe|"
    r"wedgie|covered nipples|covered pussy|breasts out|clothes off|clothes lift|panty pull|"
    r"pantyhose pull|disheveled|clothes aside|partially undressed)\b", re.I)

# NSFW 内容先保住：体液、生殖器、插入等一律不算「外观」
NSFW_KEEP_RE = re.compile(
    r"\b(cum|semen|precum|ejaculat\w*|pussy juice|saliva|drool\w*|sweat|breast milk|milk|"
    r"blood|bleeding|oiled|nipples?|areola\w*|pussy|penis|testicles|anus|anal|vagina\w*|"
    r"urethra\w*|clitoris|cumdrip|cum string|facial|bukkake|creampie)\b", re.I)

# 「具体某件衣服」——只要出现就删（哪怕同时带 NSFW 词）
SPECIFIC_GARMENT_RE = re.compile(
    r"\b(swimsuits?|swimwear|bikinis?|monokini|leotards?|bodysuits?|catsuits?|kimono|yukata|"
    r"hanfu|qipao|cheongsam|aprons?|uniforms?|serafuku|sailor|armor|armour|capes?|cloaks?|coats?|"
    r"jackets?|blazers?|cardigans?|sweaters?|sweatshirts?|hoodies?|vests?|waistcoats?|gloves?|mittens?|"
    r"boots?|shoes?|shoejob|heels?|sandals?|sneakers?|loafers?|slippers?|socks?|stockings?|pantyhose|"
    r"thighhighs?|thighhights?|tights|leggings?|jeans|trousers?|shorts|pants|pantsu|overalls?|"
    r"nightgowns?|pajamas?|pyjamas?|negligee|babydoll|chemise|petticoats?|bloomers?|buruma|"
    r"sarong|tabard|poncho|bodice|corsets?|girdle|garters?|belts?|suspenders?|harness\w*|"
    r"ribbons?|bows?|bowties?|necktie|necktie|neckerchief|bandana|scarfs?|scarves|mufflers?|"
    r"chokers?|necklaces?|earrings?|bracelets?|anklets?|armlets?|pendant|brooch|jewelry|"
    r"tiara|crown|headdress|veil|hats?|helmets?|glasses|goggles|eyepatch|pasties?|"
    r"cutouts?|slitless|backless|strapless|halterneck|sleeveless|frills?|ruffles?|"
    r"lace|trims?|pleats?|plaid|striped|stripes|floral|checkered|houndstooth|camo|"
    r"embroidery|sequins?|tassels?|fringe|studs?|zipper|buckles?|cuffs?|collars?|"
    r"neckline|hemline|sleeves?|gloved?|apron|maid|nuns?|kasa|geta|zori|clothess|"
    r"towels?|sarashi|fundoshi|loincloth|jumpsuit|capelet|bodystocking)\b",
    re.I)

# 泛指衣服的词：单独出现时仍删，但出现在状态 / NSFW 语境里可以留
GENERIC_CLOTHES_RE = re.compile(
    r"\b(clothes|clothing|cloth|shirt|skirt|dress|bra|panties|underwear|strap|hem)\b", re.I)

ARTIST_RE = re.compile(r"(artist|artists:|\b画师\b|signature|watermark|logo|username|patreon|"
                       r"twitter|web address|dated\b|commentary|artist name)", re.I)
META_RE = re.compile(
    r"\b(masterpiece|best quality|high quality|worst quality|low quality|absurdres|highres|"
    r"very high resolution|official art|nsfw|nsfl|rating|explicit|questionable|sensitive|"
    r"text|english text|chinese text|speech bubble|thought bubble|translation request|"
    r"censored|uncensored|censor\w*|pixelated|mosaic|bar censor|"
    r"monochrome|greyscale|grayscale|sketch|lineart|pixel art|realistic|photorealistic|3d|"
    r"2\.5d|anime style|retro artstyle|traditional media|oil painting|watercolor|vector|"
    r"flat color|high contrast|blurry|depth of field|bokeh|film grain|chromatic aberration|"
    r"lens flare|backlighting|cinematic lighting|volumetric lighting|rim light|ray tracing|"
    r"motion blur|light rays|vignetting|bloom|hdr|jpeg artifacts|scan|dithering|halftone)\b",
    re.I)

APPEARANCE_RE = re.compile(
    r"\b(hair|hairstyle|twintails|ponytail|braid|bangs|ahoge|sidelocks|hime cut|bob cut|"
    r"hairband|hairclip|hair ornament|eyebrows?|eyelashes|makeup|eyeshadow|lipstick|red lips|"
    r"nail polish|freckles|mole|beauty mark|tattoo|scar|bruise|bandaid|piercing|stitches|"
    r"dark skin|pale skin|tanned|tan|light skin|albino|"
    r"animal ears|cat ears|dog ears|fox ears|rabbit ears|ears|tail|horns|wings|pointy ears|"
    r"kemonomimi|monster girl|elf|fangs|scales|futanari|otoko no ko|cat girl|"
    r"loli|shota|child|young girl|mature female|milf|aged down|old woman|grandma|elderly|"
    r"thick thighs|wide hips|narrow waist|curvy|plump|chubby|muscular|abs|toned|petite|"
    r"tall|short stature|height difference|size difference|long legs|short legs|chibi|"
    r"pregnant|amputee|stretch marks|veiny|"
    r"large breasts|huge breasts|gigantic breasts|small breasts|flat chest|medium breasts|"
    r"sagging breasts|hanging breasts|huge ass|big ass|flat ass)\b", re.I)

# 身体特征的「尺寸 / 形状」修饰：huge nipples、long nipples、large areolae、skinny…
BODY_SIZE_RE = re.compile(
    r"\b(huge|large|big|small|tiny|massive|giant|gigantic|long|puffy|swollen|protruding|"
    r"inverted|thick|fat|wide|narrow|slender|skinny|slim|thin|lean|bony|curvy|plump|chubby|"
    r"voluptuous|busty|well-endowed)\b"
    r"[^,]{0,24}?"
    r"\b(nipples?|areola\w*|breasts?|boobs?|ass|butt|thighs?|hips?|waist|legs?|arms?|"
    r"penis|cock|balls|testicles|clitoris|labia|pussy lips)\b", re.I)

# 单独出现的体型词（后面不一定跟部位）
BODY_SHAPE_WORD_RE = re.compile(
    r"\b(skinny|slim|thin|lean|bony|curvy|plump|chubby|voluptuous|busty|well-endowed|petite|"
    r"slim waist|narrow waist|wide hips|thick thighs|love handles|muffin top)\b", re.I)

# 眼睛类：表情性质的白名单（不算外观）
EYE_EXPR = re.compile(r"\b(closed eyes|half-closed eyes|rolling eyes|empty eyes|"
                      r"eyes visible through hair|glowing eyes|creased eyes|one eye closed)\b", re.I)
EYE_RE = re.compile(r"\b(eyes?|pupils?|heterochromia)\b", re.I)

CLOTHING_RE = re.compile(
    r"\b(shirts?|t-shirts?|blouses?|dress|dresses|skirts?|miniskirt|microskirt|gown|robe|"
    r"cloak|cape|coats?|jackets?|cardigan|sweater|hoodie|vest|suit|uniform|serafuku|"
    r"sailor collar|kimono|yukata|hanfu|qipao|cheongsam|apron|swimsuit|bikini|leotard|"
    r"bodysuit|catsuit|lingerie|bra|pant(y|ies)|underwear|pantyhose|stockings|thighhighs|socks|"
    r"tights|garter|belt|harness|choker|necklace|earrings?|bracelet|glasses|sunglasses|hat|"
    r"cap|headdress|veil|tiara|crown|ribbon|bow|bowtie|tie|scarf|gloves?|mittens|boots?|"
    r"shoes?|heels|sandals|sneakers|loafers?|shorts|pants|jeans|trousers|leggings|overalls|"
    r"fundoshi|loincloth|sarashi|towel|costume|outfit|clothes|clothing|attire|garment|"
    r"cotton|silk|satin|leather|latex|rubber|denim|wool|knit|lace|mesh|nylon|spandex|velvet|"
    r"suede|chiffon|plaid|striped|stripes|floral print|polka dot|checkered|houndstooth|camo|"
    r"embroidery|frills?|ruffles?|pleated|lace trim|cutout|backless|strapless|halterneck|"
    r"off-shoulder|sleeveless|long sleeves|short sleeves|puffy sleeves|detached sleeves|"
    r"collared|v-neck|tube top|crop top|tank top|camisole|slip dress|hairband|hairclip|"
    r"headband|eyepatch|jewelry|pendant|brooch|frilled|ruffled|trim|laced|cross-laced|"
    r"side slits?|slit\w*|crotchless|hood|hoodie|buckle|pocket|seam|zipper|button|studs|chain|"
    r"neckerchief|bandana|footwear|footwears|legwear|armwear|handwear|headwear|eyewear|"
    r"undergarment|outerwear|neckwear|hairband|holster\w*|corset|sash\b|sleeves?|collar|neckline|hemline|shawl|stole|petticoat|girdle|waistcoat|blazer|capelet|armlet|anklet|cuffs?|lapel|pleats?|tassels?|fringe|sequin\w*|goggles|muffler|palette|"
    r"naked shirt|shirt over|jacket over|thong|g-string|briefs|boxers|negligee|babydoll|"
    r"chemise|holster|hairpin|kanzashi|obi|garter belt|stockings?|bodice|bloomer)\b", re.I)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
JUNK_RE = re.compile(r"^[\W_\d]+$")

# ------------------------------------------------------------------ 自然语言
LIGHT = ["soft window light coming from the left", "warm late-afternoon sunlight",
         "cool blue light before sunrise", "dim indoor lighting from a single lamp",
         "gentle rim light along the silhouette", "flat overcast daylight",
         "dappled light through blinds", "soft candlelight glow",
         "direct flash from the camera", "neon glow spilling in from outside"]
CAMERA = ["medium shot, camera slightly above eye level", "low-angle shot looking up at the subject",
          "close three-quarter view", "slightly tilted dutch angle",
          "shallow depth of field with a softly blurred background",
          "wider framing that shows part of the room", "framed from behind the shoulder",
          "tight framing on the upper body", "eye-level composition with the subject centered",
          "slight telephoto compression, background gently out of focus"]
TEXTURE = ["detailed fabric folds", "fine hair strands catching the light",
           "subtle skin shading with soft highlights", "crisp lineart with gentle gradient shading",
           "clean anime cel shading", "a touch of film grain", "soft bloom around the highlights",
           "careful attention to hands and fingers", "glossy highlights on the eyes",
           "natural color grading, slightly muted"]
MOOD = ["quiet, intimate atmosphere", "relaxed and unhurried mood", "playful, teasing mood",
        "tense anticipation in the air", "warm and cozy feeling", "cool, detached mood",
        "dreamy, hazy atmosphere", "everyday slice-of-life feeling"]
CLOTH_STATE = ["the collar sits loose", "one strap has slipped off the shoulder",
               "the front is unbuttoned", "the hem is slightly lifted",
               "the sleeves are pushed up", "the fabric is wrinkled from movement",
               "the fabric is damp and clings to the skin", "the zipper is half open",
               "the waistband is pulled down a little", "the clothes are half removed",
               "the fabric is stretched tight across the body",
               "a bare shoulder where the fabric slipped"]

NUDE_RE = re.compile(r"\b(nude|naked|completely nude|topless|bottomless)\b", re.I)
FABRIC_TEXTS = {"detailed fabric folds"}


def classify(tag: str) -> str:
    """返回 keep_state / keep / drop_appearance / drop_clothing / drop_meta / drop_junk"""
    t = re.sub(r"[_-]+", " ", tag.strip().lower())
    if not t or JUNK_RE.match(t) or CJK_RE.search(t):
        return "drop_junk"
    if ARTIST_RE.search(t) or META_RE.search(t):
        return "drop_meta"
    # ① 具体服装优先：连「精液在鞋里」这种也一起删，避免把鞋带进画面
    if SPECIFIC_GARMENT_RE.search(t):
        return "drop_clothing"
    # ② 衣物状态（此时已排除具体款式）
    if STATE_RE.search(t):
        return "keep_state"
    # ③ 人物外观 / 身材 / 身体特征的尺寸形状
    if EYE_RE.search(t) and not EYE_EXPR.search(t):
        return "drop_appearance"
    if BODY_SIZE_RE.search(t) or BODY_SHAPE_WORD_RE.search(t):
        return "drop_appearance"
    if APPEARANCE_RE.search(t):
        return "drop_appearance"
    # ④ 泛指衣服的孤立 tag
    if CLOTHING_RE.search(t):
        return "drop_clothing"
    return "keep"


def clean_raw(raw: str) -> list[str]:
    """把原始 tag 串拆成干净的 tag 列表（去权重符号 / 画师 / 编号 / 空项）。"""
    s = raw
    s = s.replace("\\( ", "(").replace(" \\)", ")").replace("\\(", "\x01").replace("\\)", "\x02")
    s = re.sub(r"[{}\[\]]", "", s)                      # 权重括号
    s = re.sub(r"[()]", "", s) if False else s          # 普通括号保留
    s = s.replace("\x01", "(").replace("\x02", ")")
    s = re.sub(r"(?m)(^|[,，])\s*\d{1,2}\s*[,，]\s*", r"\1", s)   # 「2，」这种编号
    s = re.sub(r"\s+", " ", s)
    out = []
    for part in re.split(r"[,，]", s):
        tok = part.strip().strip(".:;，, ")
        if not tok:
            continue
        tok = re.sub(r"^[\d]+\s+", "", tok)             # 开头的编号
        tok = tok.strip()
        if not tok or JUNK_RE.match(tok):
            continue
        out.append(tok)
    return out


def extend_nl(chain: str, seed_text: str, clothing_theme: bool) -> list[str]:
    rng = random.Random(int(hashlib.sha1(seed_text.encode("utf-8")).hexdigest()[:12], 16))
    low = chain.lower()
    nude = bool(NUDE_RE.search(low))
    tex = [t for t in TEXTURE if not (nude and t in FABRIC_TEXTS)]
    adds = [rng.choice(LIGHT), rng.choice(CAMERA), rng.choice(tex)]
    if rng.random() < 0.7:
        adds.append(rng.choice(MOOD))
    if not nude:
        picks = rng.sample(CLOTH_STATE, 2 if clothing_theme else 1)
        adds.extend(picks)
    return adds


HTML_HEAD = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>ANIMA v2 TAG 字典</title>
<style>
:root{--bg:#15171d;--bg2:#1c1f27;--fg:#e6e8ee;--mut:#8d95a6;--line:#2c313d;--acc:#7aa2ff;
--ta:#f0a35e;--tc:#7cd6c3;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.65 "Segoe UI","Microsoft YaHei",system-ui,sans-serif}
header{position:sticky;top:0;z-index:5;background:#11131a;border-bottom:1px solid var(--line);
padding:10px 18px}
h1{margin:0;font-size:16px;letter-spacing:.5px}
.hero{padding:16px 18px 6px;color:var(--mut);font-size:13px}
section.sec{padding:0 18px 6px}
h2.sec-title,h3.sec-title{font-size:14px;margin:16px 0 8px;padding-left:8px;
border-left:3px solid var(--acc);color:#cfd6e6}
h3.sec-title{font-size:13px;border-left-color:var(--tc);color:#b9c2d6}
.lv{display:inline-block;font-size:10px;color:var(--mut);border:1px solid var(--line);
border-radius:4px;padding:0 4px;margin-right:6px}
.card{background:var(--bg2);border:1px solid var(--line);border-radius:8px;margin:6px 0;
padding:8px 10px}
.card-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.gname{margin:0;font-size:13px;font-weight:600}
.theme{font-size:11px;border-radius:4px;padding:0 5px;border:1px solid var(--line)}
.ta{color:var(--ta)} .tc{color:var(--tc)}
.badge{margin-left:auto;font-size:11px;color:var(--mut)}
pre.chain{white-space:pre-wrap;word-break:break-word;margin:6px 0 0;padding:8px;
background:#12141a;border-radius:6px;color:#c8d0e0;font:12px/1.6 Consolas,monospace}
.muted{color:var(--mut);font-size:12px}
footer{padding:24px 18px;color:var(--mut);font-size:12px}
</style></head><body>
<header><h1>ANIMA v2 TAG 字典 · 原始 NSFW 基础 + 自然语言描述</h1></header>
<div class="hero">
共 %d 组；保留全部 NSFW 内容，去掉身材与具体服装，衣服状态保留，每组追加光影 / 镜头 / 质感 / 氛围 / 衣物状态描述。
</div>
"""


def main() -> None:
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "structure2.json")
    dst = Path(sys.argv[2] if len(sys.argv) > 2 else "dictionary_anima_v2.html")
    data = json.loads(src.read_text(encoding="utf-8"))
    groups = data["groups"] if isinstance(data, dict) else data

    # 分区 → 主题（服装 / 动作），用之前字典的分区映射
    theme_by_path: dict[tuple, str] = {}
    old = Path("dictionary.html")
    if old.is_file():
        try:
            import tag_catalog as tc
            tally: dict[tuple, Counter] = defaultdict(Counter)
            for g in tc.load_dictionary(old):
                tally[g.path][g.theme] += 1
            theme_by_path = {p: c.most_common(1)[0][0] for p, c in tally.items()}
        except Exception as exc:  # noqa: BLE001
            print("（读旧字典做主题映射失败，全部按动作处理）", exc)

    stats = Counter()
    parts = [HTML_HEAD % len(groups)]
    cur: list[str] = []

    def close_to(keep: int) -> None:
        while len(cur) > keep:
            cur.pop()
            parts.append("</div></section>")

    for g in groups:
        if g["kind"] != "group":
            continue

        sec = g.get("section") or {}
        path = tuple(sec[k] for k in sorted(sec, key=int))

        # 按分区路径开 / 关 <section>
        common = 0
        while common < min(len(cur), len(path)) and cur[common] == path[common]:
            common += 1
        close_to(common)
        for depth in range(common, len(path)):
            lvl = depth + 1
            title = htmlmod.escape(path[depth])
            tag = "h2" if lvl == 1 else "h3"
            parts.append(f'<section class="sec sec-l{lvl}" data-level="{lvl}">'
                         f'<{tag} class="sec-title"><span class="lv">L{lvl}</span>'
                         f'{title}</{tag}><div class="sec-body">')
            cur.append(path[depth])
        theme = theme_by_path.get(path, "action")
        raw = g.get("raw") or ""
        toks = clean_raw(raw)
        kept: list[str] = []
        seen = set()
        for tok in toks:
            kind = classify(tok)
            stats[kind] += 1
            if kind not in ("keep", "keep_state"):
                continue
            low = tok.lower()
            if low in seen:
                continue
            seen.add(low)
            kept.append(tok)

        name = g.get("name") or ""
        if kept:
            nl = extend_nl(", ".join(kept), f"{'|'.join(path)}|{name}|{raw[:40]}",
                           theme == "clothing")
            chain = ", ".join([t for t in kept if t.strip()] + nl)
            stats["groups"] += 1
        else:
            nl = []
            chain = ""
            stats["groups_empty"] += 1

        cls = "card th-" + ("cloth" if theme == "clothing" else "act")
        empty = "" if kept else ' data-empty="1"'
        theme_label = "服装" if theme == "clothing" else "动作"
        theme_cls = "tc" if theme == "clothing" else "ta"
        parts.append(
            f'<div class="{cls}" data-name="{htmlmod.escape(name)}" '
            f'data-theme="{theme}"{empty}>'
            f'<div class="card-head"><span class="theme {theme_cls}">{theme_label}</span>'
            f'<h6 class="gname">{htmlmod.escape(name) or "（原文无组名）"}</h6>'
            f'<span class="badge">{len(kept) + len(nl)}</span></div>'
            f'<pre class="chain">{htmlmod.escape(chain)}</pre></div>')

    close_to(0)
    parts.append("<footer>由 make_anima_dict_v2.py 生成 · 原始 docx 解析结果 + 自然语言增强</footer>"
                 "</body></html>")
    dst.write_text("".join(parts), encoding="utf-8")

    print(f"有内容的组 {stats['groups']}（全被过滤掉的空组 {stats['groups_empty']}）")
    print("tag 分类：", {k: v for k, v in stats.items() if k.startswith(("keep", "drop"))})
    print("写出：", dst)


if __name__ == "__main__":
    main()
