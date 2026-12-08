"""读取 tag 字典（NOOBAI_TAG_精简版.html）并按类型抽样。

字典就是导出的 html：每个 <div class="card" data-theme="action|clothing">
下面有一个 <pre class="chain">…</pre> 存着该组 tag 串。本模块只用标准库。
"""
from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
import json
import random
import re

CARD_TOKENS = {"card"}
TITLE_RE = re.compile(r"^h[2-5]$")
R18G_RE = re.compile(r"r18g", re.I)
# 目录里属于「重口 / 异种」性质的分区（不算 R18G 的话默认不抽）
R18G_SECTIONS = {"异种", "兽交", "触手", "虫"}
# 这些 tag 一出现就认为这组带 R18G / 异种元素（触手、虫、兽、血肉、猎奇）
R18G_TAG_RE = re.compile(
    r"\b(tentacles?|tendrils?|insects?|bugs?|worms?|larvae?|maggots?|parasites?|oviposition|"
    r"bestiality|zoophilia|guro|gore|blood|bleeding|corpse|severed|decapitat\w*|dismember\w*|"
    r"eviscerat\w*|intestines|organs|vore|cannibal\w*|flay\w*|impal\w*|castrat\w*|snuff|"
    r"necrophilia|torture\w*|mutilat\w*|amputat\w*|prolapse|monsters?)\b", re.I)


def r18g_reason(path: tuple[str, ...], tags: str) -> str | None:
    """判断一组是否属于 R18G / 异种内容；返回原因，否则 None。"""
    for p in path:
        if R18G_RE.search(p) or p in R18G_SECTIONS:
            return f"分区「{p}」"
    hits = sorted({m.lower() for m in R18G_TAG_RE.findall(tags)})
    if hits:
        return "含 " + "、".join(hits[:3])
    return None


@dataclass(frozen=True)
class Group:
    index: int
    name: str
    tags: str
    theme: str          # action / clothing
    path: tuple[str, ...]
    r18g: bool
    r18g_why: str = ""

    @property
    def title(self) -> str:
        return self.name or "（原文无组名）"

    @property
    def section(self) -> str:
        return " > ".join(self.path)


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[dict] = []
        self.groups: list[Group] = []
        self._card: dict | None = None
        self._in_title = False
        self._in_lv = False
        self._title_buf: list[str] = []
        self._in_chain = False
        self._chain_buf: list[str] = []

    # -- helpers -------------------------------------------------------
    def _section_path(self) -> tuple[str, ...]:
        return tuple(s["name"] for s in self.stack if s["name"])

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        cls = attr.get("class", "") or ""
        if tag == "section":
            level = int(attr.get("data-level") or 1)
            self.stack.append({"level": level, "name": None})
        elif TITLE_RE.match(tag) and "sec-title" in cls:
            self._in_title = True
            self._in_lv = False
            self._title_buf = []
        elif tag == "span" and "lv" in cls.split() and self._in_title:
            self._in_lv = True
        elif tag == "div" and CARD_TOKENS & set(cls.split()):
            self._card = {
                "name": attr.get("data-name") or "",
                "theme": attr.get("data-theme") or "action",
            }
        elif tag == "pre" and "chain" in cls.split():
            self._in_chain = True
            self._chain_buf = []

    def handle_endtag(self, tag):
        if tag == "span" and self._in_lv:
            self._in_lv = False
            return
        if tag == "section":
            if self.stack:
                self.stack.pop()
        elif TITLE_RE.match(tag) and self._in_title:
            self._in_title = False
            text = re.sub(r"\s+", " ", "".join(self._title_buf)).strip()
            text = re.sub(r"^L\d+\s*", "", text).strip()  # 兼容没有 span 的旧导出
            if self.stack:
                self.stack[-1]["name"] = text
        elif tag == "pre" and self._in_chain:
            self._in_chain = False
            if self._card is not None:
                tags = re.sub(r"\s+", " ", "".join(self._chain_buf)).strip()
                path = self._section_path()
                reason = r18g_reason(path, tags)
                self.groups.append(Group(
                    index=len(self.groups),
                    name=self._card["name"],
                    tags=tags,
                    theme=self._card["theme"] if self._card["theme"] in ("action", "clothing") else "action",
                    path=path,
                    r18g=bool(reason),
                    r18g_why=reason or "",
                ))
                self._card = None

    def handle_data(self, data):
        if self._in_title and not self._in_lv:
            self._title_buf.append(data)
        elif self._in_chain:
            self._chain_buf.append(data)


CLOTHING_SECTION_KEYS = ("服饰", "服装", "内衣", "泳装", "穿搭", "cosplay", "另类")


def _load_json_dictionary(p: Path) -> list[Group]:
    """ANIMA v3 那种 JSON：{groups: [{name, section_path, prompt, ...}]}"""
    data = json.loads(p.read_text(encoding="utf-8"))
    items = data.get("groups") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError(f"这个 JSON 不是字典格式：{p}")
    groups: list[Group] = []
    for item in items:
        prompt = (item.get("prompt") or "").strip()
        if not prompt:
            continue
        path = tuple(item.get("section_path") or ())
        theme = "clothing" if any(k in part.lower() or k in part
                                  for part in path for k in CLOTHING_SECTION_KEYS) else "action"
        reason = r18g_reason(path, prompt)
        groups.append(Group(
            index=len(groups),
            name=(item.get("name") or "").strip(),
            tags=prompt,
            theme=theme,
            path=path,
            r18g=bool(reason),
            r18g_why=reason or "",
        ))
    if not groups:
        raise ValueError(f"字典里没有解析到任何 tag 组：{p}")
    return groups


def load_dictionary(path: str | Path) -> list[Group]:
    """解析字典（html 或 v3 的 json），返回所有带内容的组（保持原文顺序）。"""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"找不到 tag 字典：{p}")
    if p.suffix.lower() == ".json":
        return _load_json_dictionary(p)
    parser = _Parser()
    parser.feed(p.read_text(encoding="utf-8", errors="ignore"))
    groups = [g for g in parser.groups if g.tags]
    if not groups:
        raise ValueError(f"字典里没有解析到任何 tag 组：{p}")
    return groups


def pool_stats(groups: list[Group]) -> dict:
    action = [g for g in groups if g.theme == "action" and not g.r18g]
    clothing = [g for g in groups if g.theme == "clothing" and not g.r18g]
    r18g = [g for g in groups if g.r18g]
    return {
        "total": len(groups),
        "action": len(action),
        "clothing": len(clothing),
        "r18g": len(r18g),
        "r18g_action": len([g for g in r18g if g.theme == "action"]),
        "r18g_clothing": len([g for g in r18g if g.theme == "clothing"]),
        "r18g_section": len([g for g in r18g if g.r18g_why.startswith("分区")]),
        "r18g_kw": len([g for g in r18g if g.r18g_why.startswith("含")]),
    }


def build_pool(groups: list[Group], mode: str = "action", include_r18g: bool = False) -> list[Group]:
    """mode: action / clothing / mixed"""
    if mode not in ("action", "clothing", "mixed"):
        raise ValueError(f"未知抽样模式：{mode}")
    out = []
    for g in groups:
        if g.r18g and not include_r18g:
            continue
        if mode == "mixed" or g.theme == mode:
            out.append(g)
    return out


def sample_groups(pool: list[Group], count: int, rng: random.Random | None = None) -> list[Group]:
    """不放回抽样；数量超过池子时循环复用（并在结果里体现）。"""
    if count <= 0:
        return []
    rng = rng or random.Random()
    if count <= len(pool):
        return rng.sample(pool, count)
    picked = list(pool)
    rng.shuffle(picked)
    out = []
    while len(out) < count:
        need = count - len(out)
        out.extend(rng.sample(pool, min(need, len(pool))))
    return out


def main() -> None:  # 手动检查用：python tag_catalog.py 字典路径
    import sys
    target = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).with_name("dictionary.html"))
    groups = load_dictionary(target)
    print(json.dumps(pool_stats(groups), ensure_ascii=False, indent=1))
    for g in groups[:3]:
        print(g.theme, "|", g.section, "|", g.title, "|", g.tags[:80])


if __name__ == "__main__":
    main()
