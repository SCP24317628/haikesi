"""Read-only Tab guide beside the scoreboard, positioned in game pixels."""
from __future__ import annotations

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QLinearGradient, QPen, QPixmap

from .augment_tips import TIPS
from .recommendation import top_augments
from .shop_overlay import Item, _ShopWindow, shop_rect
from .tab_data import next_odds, synergies
from .vision import window as win

_WIDTH = 368
_GOLD, _TEXT, _MUTED, _MINT = "#f2ce89", "#eff6fc", "#a8c1d1", "#81e8ca"
_TIERS = {
    "silver": ("白银", "#c8dce9", ("#f3fdff", "#7091a3", "#b8cde5")),
    "gold": ("黄金", "#f9d386", ("#ffe8a0", "#997039", "#ffc767")),
    "prismatic": ("棱彩", "#d5baff", ("#68faff", "#9e97fe", "#fda5e9")),
}


def panel_rect(game: win.Rect, height: int, *, blocked=()) -> win.Rect | None:
    """Fit the largest readable panel outside the scoreboard, shop and minimap."""
    shop = shop_rect(game)
    if not shop or height <= 0:
        return None
    scale = game.height / 1080
    gap = max(1, round(8 * scale))
    # Narrow windows need a larger fraction of the width for the scoreboard.
    left = game.left + round(max(.785 * game.width, .5 * game.width + .507 * game.height))
    right = game.right - round(20 * scale)
    top = max(game.top + round(130 * scale), shop.bottom + gap)
    bottom = game.bottom - round(.32 * game.height)
    obstacles = [r for r in blocked if r and r.width > 0 and r.height > 0
                 and r.left < right and r.right > left and r.bottom > top and r.top < bottom]
    # For each possible right edge, try starting above and below each obstacle.
    # At any origin each overlapping obstacle puts a limit on the panel scale.
    best = None
    limit = round(_WIDTH * scale)
    minimum = round(_WIDTH * max(.55, .65 * scale))
    for x in [right, *(r.left - gap for r in obstacles)]:
        for y in [top, *(r.bottom + gap for r in obstacles)]:
            width = min(limit, x - left, (bottom - y) * _WIDTH // height)
            for r in obstacles:
                if r.left >= x or r.bottom <= y:
                    continue
                # Either squeeze to the right of the obstacle, or end above it.
                width = min(width, max(x - r.right - gap, (r.top - gap - y) * _WIDTH // height))
            if width >= minimum and (best is None or width > best.width):
                best = win.Rect(x - width, y, width, round(height * width / _WIDTH))
    return best


def _lines(value: str, width: int) -> tuple[str, ...]:
    """Allow one extra line for long synergy explanations, then elide."""
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(13)
    metrics = QFontMetricsF(font)
    value = " ".join(value.split())
    if metrics.horizontalAdvance(value) <= width:
        return (value,)
    split = 1
    while split < len(value) and metrics.horizontalAdvance(value[:split + 1]) <= width:
        split += 1
    return value[:split], metrics.elidedText(value[split:], Qt.TextElideMode.ElideRight, width)


def _gradient(x, y, w, h, colors):
    gradient = QLinearGradient(x, y, x + w, y + h)
    for i, color in enumerate(colors):
        gradient.setColorAt(i / (len(colors) - 1), QColor(color))
    return gradient


class TabPanel(_ShopWindow):
    def __init__(self):
        super().__init__("tab-guide", "本局速览")
        self._key = None
        self._icons = {}
        self._height = 0

    def _base_size(self):
        return _WIDTH, self._height

    def present(self, store, hero_id, rect, picks, qualities, *, blocked=()):
        if not hero_id or not rect:
            self.hide()
            return
        hero_id = str(hero_id)
        picks = tuple(map(str, picks or ()))
        history = tuple(qualities) if qualities is not None else None
        if history and (len(history) > 4 or any(not isinstance(q, str) or q not in _TIERS for q in history)):
            history = None
        try:
            key = (store, hero_id, picks, history, *(store.metadata(k).get("sha256") for k in
                                                    ("hero_" + hero_id, "hero_rank", "augments", "heroes")))
            changed = key != self._key
            if changed:
                self._load(store, hero_id, picks, history)
                self._key = key
        except (OSError, ValueError, KeyError, TypeError):
            self._key = None
            self.hide()
            return
        target = panel_rect(rect, self._height, blocked=blocked)
        if target:
            self._place(target, changed)
        else:
            self.hide()

    def _load(self, store, hero_id, picks, history):
        hero = store.heroes().get(hero_id, {})
        self._hero = Item(hero.get("name") or "当前英雄", hero.get("icon", ""), hero_id)
        self._picks, self._history = picks, history
        self._odds = next_odds(history) if history is not None and len(history) < 4 else None
        self._catalog = store.augments()
        self._best = top_augments(store, hero_id, store.hero_detail(hero_id))[:3]
        pairs = synergies(store, hero_id, picks)[:3]
        self._anchor = pairs[0][0] if pairs and len({a for a, *_ in pairs}) == 1 else None
        self._tip = TIPS.get(self._anchor, "")
        self._pairs = [(a, b, _lines(reason, 289), label) for a, b, reason, label in pairs]
        self._height = 68 + (126 if self._best else 73) + (100 if self._odds else 47)
        if self._pairs:
            self._height += 47 + (24 if self._tip else 0)
            self._height += sum(61 + 17 * (len(lines) - 1) for _, _, lines, _ in self._pairs)
        else:
            self._height += 67
        self._height += 9

        urls = {self._hero.icon}
        for aid in [*self._best, *(i for a, b, *_ in pairs for i in (a, b))]:
            urls.add(self._catalog.get(aid, {}).get("icon"))
        self._icons = {url: pix for url, pix in self._icons.items() if url in urls}
        for url in urls:
            if url and url not in self._icons:
                try:
                    path = store.icon_path(url)
                    image = QPixmap(str(path)) if path else None
                    if image and not image.isNull():
                        self._icons[url] = image
                except (OSError, ValueError):
                    pass

    def _draw(self, p, text, icon):
        def rule(y):
            p.setPen(QPen(QColor("#335365"), 1))
            p.drawLine(16, y, 352, y)
            p.setPen(QPen(QColor("#c4a773"), 1))
            p.drawLine(16, y, 59, y)

        def badge(value, x, y, width, color):
            p.setPen(QPen(QColor(color), .65))
            p.setBrush(QColor("#0b2331"))
            p.drawRoundedRect(QRectF(x, y - 10, width, 20), 4, 4)
            text(value, x + 3, y, width - 6, 12, color, bold=True, center=True)

        def name(aid):
            return self._catalog.get(aid, {}).get("name") or "未知强化"

        def augment(aid, x, y, size):
            entry = self._catalog.get(aid, {})
            _, color, rim = _TIERS.get(entry.get("rarity"), ("", _TEXT, ("#a8c1d1", "#496074")))
            area = QRectF(x, y, size, size)
            p.setBrush(QColor("#071521"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(area, 6, 6)
            image = self._icons.get(entry.get("icon"))
            if image:
                p.drawPixmap(area.adjusted(3, 3, -3, -3), image, QRectF(image.rect()))
            else:
                text(name(aid)[0], x, y + size / 2, size, 15, color, center=True)
            p.setPen(QPen(QBrush(_gradient(x, y, size, size, rim)), 1.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(area, 6, 6)
            return color

        icon(self._hero, 16, 34, 41, portrait=True)
        text(self._hero.name, 68, 33, 124, 19, _TEXT, bold=True)
        text("本局速览", 196, 34, 83, 14, _MUTED)
        badge("Tab", 309, 34, 42, _GOLD)

        rule(68)
        text("英雄优选", 16, 90, 220, 15, _GOLD, bold=True)
        text("腾讯 101", 292, 90, 61, 13, _MUTED, center=True)
        for i, aid in enumerate(self._best):
            x = 16 + i * 112
            if i:
                p.setPen(QPen(QColor("#284456"), 1))
                p.drawLine(x, 113, x, 179)
            color = augment(aid, x + 35, 110, 42)
            badge(str(i + 1), x + 26, 147, 18, _GOLD)
            if aid in self._picks:
                badge("已选", x + 63, 115, 36, _MINT)
            text(name(aid), x + 4, 173, 104, 14, color, bold=True, center=True)
        if not self._best:
            text("暂无该英雄的优选数据", 16, 118, 336, 13, _MUTED)

        y = 194 if self._best else 141
        rule(y)
        history = self._history
        if history and len(history) == 4:
            text("常规四轮已发完", 16, y + 23, 210, 15, _GOLD, bold=True)
            text("4 / 4 轮", 300, y + 23, 52, 13, _MUTED)
        elif self._odds:
            text(f"第 {len(history) + 1} 轮品质概率", 16, y + 23, 151, 15, _GOLD, bold=True)
            if history:
                note = "已发 " + " → ".join(_TIERS[q][0] for q in history)
                text(note, 172, y + 23, 180, 13, _MUTED, center=True)
            x = 16
            length = 336 - 3 * (sum(rate > 0 for rate in self._odds) - 1)
            for i, ((title, color, rim), rate) in enumerate(zip(_TIERS.values(), self._odds)):
                col = 16 + i * 112
                text(title, col, y + 56, 34, 14, color, center=True)
                text(f"{rate:.1f}%", col + 34, y + 55, 74, 19, color, bold=True, center=True)
                if rate > 0:
                    segment = length * rate / sum(self._odds)
                    p.fillRect(QRectF(x, y + 77, segment, 6), _gradient(x, y + 77, segment, 0, rim))
                    x += segment + 3
        else:
            text("下轮品质概率", 16, y + 23, 156, 15, _GOLD, bold=True)
            note = "尚未识别完整轮次" if history is None else "首轮发放后显示" if not history else "暂无对应数据"
            text(note, 205, y + 23, 147, 13, _MUTED, center=True)

        y += 100 if self._odds else 47
        rule(y)
        if not self._pairs:
            text("强化联动", 16, y + 22, 190, 15, _GOLD, bold=True)
            text("暂无适合本局的联动资料", 16, y + 50, 336, 13, _MUTED)
            return
        if self._anchor:
            augment(self._anchor, 17, y + 13, 26)
            text(name(self._anchor) + " · 冷门联动", 52, y + 26, 225, 15, _GOLD, bold=True)
            source = "本局已选" if self._anchor in self._picks else "英雄优选"
            text(source, 286, y + 26, 66, 13, _MUTED, center=True)
        else:
            text("强化联动", 16, y + 26, 220, 15, _GOLD, bold=True)
        y += 47
        if self._tip:
            text(self._tip, 16, y + 8, 336, 13, _TEXT)
            y += 24
        for i, (a, b, lines, label) in enumerate(self._pairs):
            if i:
                p.setPen(QPen(QColor("#284456"), 1))
                p.drawLine(16, y, 352, y)
            color = augment(b, 17, y + 13, 34)
            title = name(b) if self._anchor else name(a) + " × " + name(b)
            if b in self._picks:
                title += " · 已选"
            width = min(153, 15 + len(label) * 12) if label else 0
            text(title, 62, y + 19, 281 - width, 14, color, bold=True)
            if label:
                badge(label, 352 - width, y + 19, width, _MINT if "%" in label else _MUTED)
            for index, line in enumerate(lines):
                text(line, 62, y + 41 + 17 * index, 290, 13, _MUTED)
            y += 61 + 17 * (len(lines) - 1)
