"""Ordinary, non-explicit prompt groups; HTML is parsed as data, never executed.

Only complete cards whose comma-separated terms are all in SAFE_TERMS are
imported. Unknown cards are rejected as a whole; their names are never used.
The bundled groups remain available when a source contains no suitable cards.
"""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
import random
import re


@dataclass(frozen=True)
class TagGroup:
    key: str
    title: str
    tags: str
    mode: str
    source: str


_TERM_BLOCKS = (
    # General subjects and appearance (explicitly adult).
    "adult woman|adult man|woman|man|1woman|1man|solo|two adults|couple|"
    "portrait|full body|upper body|cowboy shot|face focus|close-up|long hair|"
    "short hair|medium hair|very long hair|ponytail|twintails|braid|braided hair|"
    "white hair|black hair|brown hair|blonde hair|red hair|blue hair|purple hair|"
    "silver hair|pink hair|green hair|orange hair|grey hair|gray hair|"
    "blue eyes|brown eyes|green eyes|purple eyes|red eyes|grey eyes|gray eyes|"
    "golden eyes|yellow eyes|heterochromia|glasses|sunglasses|hair ornament|"
    "hair ribbon|hair bow|hairband|headband|earrings|necklace|wristwatch",
    # Ordinary expressions, actions, and compositions.
    "smile|smiling|grin|laughing|serious|neutral expression|surprised|"
    "closed eyes|closed mouth|open mouth|looking at viewer|looking away|"
    "looking to the side|looking up|looking down|standing|sitting|walking|"
    "running|jumping|dancing|waving|reading|reading a book|holding book|"
    "holding a book|holding cup|holding a cup|holding flower|holding flowers|"
    "holding umbrella|holding an umbrella|playing guitar|playing piano|"
    "painting|drawing|cooking|gardening|hands in pockets|hand on hip|"
    "arms crossed|crossed arms|arms behind back|hands behind back|"
    "arms up|outstretched arms|outstretched arm|peace sign|v|thumbs up|"
    "head tilt|leaning forward|leaning back|from side|from behind|from above|"
    "from below|straight-on|profile|three-quarter view|centered composition|"
    "rule of thirds|wide shot|dutch angle|depth of field|bokeh",
    # Ordinary garments and accessories.
    "shirt|white shirt|black shirt|blue shirt|collared shirt|dress shirt|"
    "t-shirt|white t-shirt|black t-shirt|long sleeves|short sleeves|"
    "sleeveless|blouse|white blouse|sweater|turtleneck|cardigan|hoodie|"
    "jacket|denim jacket|leather jacket|coat|long coat|overcoat|trench coat|"
    "raincoat|windbreaker|vest|suit|business suit|necktie|bowtie|bow tie|"
    "pants|trousers|jeans|blue jeans|black pants|white pants|shorts|"
    "skirt|long skirt|pleated skirt|dress|long dress|white dress|black dress|"
    "blue dress|red dress|green dress|floral dress|sundress|apron|"
    "scarf|hat|beret|beanie|baseball cap|sun hat|straw hat|top hat|"
    "gloves|white gloves|black gloves|fingerless gloves|mittens|"
    "socks|white socks|black socks|tights|black tights|white tights|"
    "shoes|sneakers|boots|leather boots|ankle boots|loafers|sandals|"
    "belt|backpack|handbag|shoulder bag|messenger bag|bag|ribbon|bow|"
    "buttons|zipper|striped shirt|striped|plaid|polka dot|floral print|"
    "casual|casual clothes|formal|formal clothes|winter clothes|summer clothes",
    # Ordinary locations, lighting, and quality descriptors.
    "outdoors|indoors|park|garden|flower garden|forest|bamboo forest|"
    "mountain|mountains|lake|river|beach|seaside|ocean|sky|blue sky|"
    "cloud|clouds|cloudy sky|starry sky|night sky|sunset|sunrise|"
    "city|cityscape|street|cobblestone street|sidewalk|cafe|coffee shop|"
    "library|bookstore|museum|art gallery|kitchen|living room|office|"
    "train station|bridge|balcony|terrace|courtyard|rooftop|"
    "flowers|flower|tree|trees|grass|autumn leaves|fallen leaves|"
    "cherry blossoms|snow|snowing|rain|raining|sunlight|soft lighting|"
    "warm lighting|cool lighting|natural lighting|studio lighting|"
    "cinematic lighting|backlighting|rim lighting|volumetric lighting|"
    "golden hour|morning|day|daytime|evening|night|spring|summer|autumn|"
    "winter|simple background|white background|grey background|gray background|"
    "gradient background|detailed background|scenery|landscape|reflection|"
    "masterpiece|best quality|high quality|highres|absurdres|very aesthetic|"
    "aesthetic|newest|detailed|very detailed|highly detailed|detailed eyes|"
    "detailed face|sharp focus|digital art|illustration|anime|anime style|"
    "watercolor|oil painting|pencil drawing|photorealistic|realistic|"
    "semi-realistic|soft colors|vibrant colors|pastel colors|monochrome",
)

SAFE_TERMS = frozenset(
    term.strip() for block in _TERM_BLOCKS for term in block.split("|")
)
_WEIGHT = re.compile(r"^(.+?):(?:\d+(?:\.\d*)?|\.\d+)$")


def _normalize_term(term: str) -> str:
    term = " ".join(term.casefold().replace("_", " ").split())
    # Standard emphasis syntax is accepted, but it cannot introduce new terms.
    for _ in range(4):
        if len(term) > 2 and (term[0], term[-1]) in (("(", ")"), ("[", "]")):
            term = term[1:-1].strip()
            match = _WEIGHT.fullmatch(term)
            if match:
                term = match.group(1).strip()
        else:
            break
    return term


def _terms(text: str) -> list[str]:
    if not isinstance(text, str):
        raise ValueError("提示词必须是文本。")
    if len(text) > 20000:
        raise ValueError("提示词过长。")
    return [_normalize_term(part) for part in text.split(",") if part.strip()]


def validate_safe_prompt(text: str) -> None:
    """Reject any positive-prompt term not in the fixed ordinary vocabulary.

    Empty strings are valid for optional prompt slots. Error messages do not
    echo untrusted source content. This is intentionally a strict vocabulary,
    rather than an assertion that a keyword denylist can classify every prompt.
    """
    if any(term not in SAFE_TERMS for term in _terms(text)):
        raise ValueError("提示词含未列入普通词表的词条，请使用内置普通词组或查看支持词表。")


class _CardParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[tuple[str, str]] = []
        self._depth = 0
        self._card: dict | None = None
        self._chain_depth: int | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        # These source files use nested divs/pre; void tags do not affect depth.
        if tag in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            return
        self._depth += 1
        classes = (attributes.get("class") or "").split()
        if self._card is None and "card" in classes:
            mode = attributes.get("data-theme")
            if mode not in {"action", "clothing"}:
                mode = "clothing" if "th-cloth" in classes else "action"
            self._card = {
                "depth": self._depth,
                "mode": mode,
                "attribute_tags": attributes.get("data-tags") or "",
                "chain": [],
                "has_chain": False,
            }
        elif self._card is not None and "chain" in classes:
            self._chain_depth = self._depth
            self._card["has_chain"] = True

    def handle_endtag(self, tag: str) -> None:
        if tag in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            return
        if self._chain_depth == self._depth:
            self._chain_depth = None
        if self._card is not None and self._card["depth"] == self._depth:
            card = self._card
            raw = "".join(card["chain"]) if card["has_chain"] else card["attribute_tags"]
            self.cards.append((card["mode"], raw))
            self._card = None
            self._chain_depth = None
        self._depth = max(0, self._depth - 1)

    def handle_data(self, data: str) -> None:
        if self._card is not None and self._chain_depth is not None:
            self._card["chain"].append(data)


def _builtin_groups() -> list[TagGroup]:
    poses = (
        ("站立", "standing, smile"),
        ("阅读", "reading a book, sitting"),
        ("散步", "walking, looking away"),
        ("挥手", "waving, smile"),
        ("交叉双臂", "arms crossed, neutral expression"),
        ("持花", "holding flowers, smile"),
        ("回望", "looking at viewer, head tilt"),
        ("撑伞", "holding an umbrella, standing"),
        ("绘画", "painting, sitting"),
        ("弹吉他", "playing guitar, sitting"),
        ("喝茶", "holding a cup, sitting"),
        ("双手入袋", "hands in pockets, standing"),
    )
    scenes = (
        ("公园", "park, outdoors, sunlight"),
        ("花园", "flower garden, outdoors, soft lighting"),
        ("湖畔", "lake, outdoors, golden hour"),
        ("街头", "street, cityscape, daytime"),
        ("咖啡馆", "cafe, indoors, warm lighting"),
        ("书店", "bookstore, indoors, natural lighting"),
        ("林间", "forest, outdoors, volumetric lighting"),
        ("露台", "terrace, outdoors, sunset"),
        ("画廊", "art gallery, indoors, soft lighting"),
        ("雪景", "snow, outdoors, winter, cool lighting"),
    )
    outfits = (
        ("休闲衬衫", "white shirt, long sleeves, jeans, sneakers"),
        ("针织开衫", "cardigan, shirt, long skirt, loafers"),
        ("冬日大衣", "coat, scarf, pants, boots"),
        ("牛仔外套", "denim jacket, t-shirt, black pants, sneakers"),
        ("正式西装", "business suit, collared shirt, necktie, shoes"),
        ("花纹连衣裙", "floral dress, sun hat, sandals"),
        ("连帽卫衣", "hoodie, jeans, backpack, sneakers"),
        ("高领毛衣", "turtleneck, long skirt, ankle boots"),
        ("风衣", "trench coat, trousers, loafers"),
        ("条纹上衣", "striped shirt, pants, shoulder bag, shoes"),
        ("夏日衬衫", "blue shirt, short sleeves, white pants, sandals"),
        ("贝雷帽", "beret, sweater, skirt, tights, shoes"),
    )
    result: list[TagGroup] = []
    for mode, choices in (("action", poses), ("clothing", outfits)):
        for label, terms in choices:
            for scene_label, scene in scenes:
                tags = f"{terms}, {scene}"
                validate_safe_prompt(tags)
                result.append(TagGroup(
                    key=f"builtin-{mode}-{len(result) + 1:04d}",
                    title=f"{label} · {scene_label}",
                    tags=tags,
                    mode=mode,
                    source="内置普通词组",
                ))
    return result


def load_catalog(html_path: str | None) -> tuple[list[TagGroup], dict]:
    """Return safe imported groups plus 240 built-ins and integer counters.

    cards_total counts every card, including empty cards. accepted counts
    nonempty approved cards (before deduplication); rejected is its complement.
    imported counts unique groups added; builtin counts bundled groups added.
    An explicitly supplied unreadable file raises an actionable exception.
    """
    groups: list[TagGroup] = []
    stats = {"cards_total": 0, "accepted": 0, "rejected": 0, "imported": 0, "builtin": 0}
    seen: set[tuple[str, str]] = set()
    if html_path:
        path = Path(html_path).expanduser()
        if path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("词典 HTML 超过 32 MB，无法导入。")
        parser = _CardParser()
        parser.feed(path.read_text(encoding="utf-8-sig"))
        parser.close()
        stats["cards_total"] = len(parser.cards)
        for index, (mode, raw) in enumerate(parser.cards, 1):
            try:
                terms = _terms(raw)
                if not terms:
                    raise ValueError("empty")
                validate_safe_prompt(raw)
            except ValueError:
                stats["rejected"] += 1
                continue
            stats["accepted"] += 1
            tags = ", ".join(terms)
            if (mode, tags) in seen:
                continue
            seen.add((mode, tags))
            groups.append(TagGroup(
                key=f"html-{index:05d}",
                title=f"词典普通词组 {index:04d}",
                tags=tags,
                mode=mode,
                source="HTML 普通词组",
            ))
            stats["imported"] += 1
    for group in _builtin_groups():
        if (group.mode, group.tags) not in seen:
            seen.add((group.mode, group.tags))
            groups.append(group)
            stats["builtin"] += 1
    return groups, stats


def select_groups(
    groups: list[TagGroup], count: int, mode: str, seed: int | None,
    allow_repeat: bool = False,
) -> list[TagGroup]:
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 100000:
        raise ValueError("组数必须为 1～100000 的整数。")
    if mode not in {"action", "clothing"}:
        raise ValueError("请选择普通动作或普通服饰模式。")
    pool = [group for group in groups if group.mode == mode]
    if not pool:
        raise ValueError("所选分类没有可用普通词组。")
    if count > len(pool) and not allow_repeat:
        raise ValueError(f"当前分类只有 {len(pool)} 组；请减少组数或允许重复抽取。")
    rng = random.Random(seed)
    return rng.choices(pool, k=count) if allow_repeat else rng.sample(pool, k=count)
