"""Read-only Tab guide beside the scoreboard, positioned in game pixels."""
from __future__ import annotations

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QLinearGradient, QPen, QPixmap

from .augment_tips import TIPS
from .recommendation import top_augments
from .shop_overlay import Item, _ShopWindow, shop_rect
from .tab_data import next_odds, synergies
from .vision import window as win

_WIDTH = 224
_GOLD, _TEXT, _MUTED, _MINT = "#f2ce89", "#eff6fc", "#a8c1d1", "#81e8ca"
_TIERS = {
    "silver": ("白银", "#c8dce9", ("#f3fdff", "#7091a3", "#b8cde5")),
    "gold": ("黄金", "#f9d386", ("#ffe8a0", "#997039", "#ffc767")),
    "prismatic": ("棱彩", "#d5baff", ("#68faff", "#9e97fe", "#fda5e9")),
}


def panel_rect(game: win.Rect, height: int, *, blocked=(), side="right") -> win.Rect | None:
    """Fit the largest readable panel outside the scoreboard, shop and minimap."""
    if side == "left":
        def mirror(r):
            return win.Rect(game.left + game.right - r.right, r.top, r.width, r.height)
        target = panel_rect(game, height, blocked=[mirror(r) for r in blocked if r])
        return mirror(target) if target else None
    shop = shop_rect(game)
    if not shop or height <= 0:
        return None
    scale = game.height / 1080
    gap = max(1, round(8 * scale))
    # The Mayhem scoreboard includes the augment grid outside the item rows.
    # Reserve the full half-board (~0.64H) plus a gap before fitting the guide.
    left = game.left + round(.5 * game.width + .66 * game.height)
    right = game.right - round(12 * scale)
    top = max(game.top + round(130 * scale), shop.bottom + gap)
    bottom = game.bottom - round(.32 * game.height)
    obstacles = [r for r in blocked if r and r.width > 0 and r.height > 0
                 and r.left < right and r.right > left and r.bottom > top and r.top < bottom]
    # For each possible right edge, try starting above and below each obstacle.
    # At any origin each overlapping obstacle puts a limit on the panel scale.
    best = None
    limit = round(_WIDTH * scale)
    minimum = max(128, round(_WIDTH * .60 * scale))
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
    # Keep short clauses together in the narrow guide, without losing text.
    comma = value.rfind("，", 0, split) + 1
    if comma >= 4 and metrics.horizontalAdvance(value[comma:]) <= width:
        split = comma
    elif len(value) - split < 4 and split >= 4:
        split = max(1, len(value) - 5)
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
        self.side = "right"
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
        target = panel_rect(rect, self._height, blocked=blocked, side=self.side)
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
        self._pairs = [(a, b, _lines(reason, 200), label) for a, b, reason, label in pairs]
        self._height = 52 + (134 if self._best else 65) + (103 if self._odds else 58)
        if self._pairs:
            self._height += 42 + (21 if self._tip else 0)
            self._height += sum(51 + 16 * (len(lines) - 1) for _, _, lines, _ in self._pairs)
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
            p.drawLine(12, y, 212, y)
            p.setPen(QPen(QColor("#c4a773"), 1))
            p.drawLine(12, y, 49, y)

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

        icon(self._hero, 12, 26, 32, portrait=True)
        text(self._hero.name, 52, 25, 105, 17, _TEXT, bold=True)
        text("本局速览", 159, 26, 53, 12, _MUTED, center=True)

        rule(52)
        text("英雄优选", 12, 70, 112, 15, _GOLD, bold=True)
        text("腾讯 101", 150, 70, 62, 12, _MUTED, center=True)
        for i, aid in enumerate(self._best):
            y = 102 + 32 * i
            text(str(i + 1), 12, y, 14, 13, _GOLD, bold=True, center=True)
            color = augment(aid, 31, y - 13, 26)
            selected = aid in self._picks
            text(name(aid), 65, y, 106 if selected else 147, 14, color, bold=True)
            if selected:
                badge("已选", 176, y, 36, _MINT)
        if not self._best:
            text("暂无该英雄的优选数据", 12, 99, 200, 13, _MUTED)

        y = 186 if self._best else 117
        rule(y)
        history = self._history
        if history and len(history) == 4:
            text("常规四轮已发完", 12, y + 29, 133, 15, _GOLD, bold=True)
            text("4 / 4 轮", 160, y + 29, 52, 13, _MUTED, center=True)
        elif self._odds:
            text(f"第 {len(history) + 1} 轮品质概率", 12, y + 20, 124, 15, _GOLD, bold=True)
            if history:
                past = [_TIERS[q][0] for q in history]
                note = "已发 " + past[0] if len(past) == 1 else " → ".join(q[0] for q in past)
                text(note, 137, y + 20, 75, 12, _MUTED, center=True)
            x = 12
            length = 200 - 3 * (sum(rate > 0 for rate in self._odds) - 1)
            for i, ((title, color, rim), rate) in enumerate(zip(_TIERS.values(), self._odds)):
                col = 12 + i * 68
                text(title, col, y + 44, 64, 13, color, center=True)
                text(f"{rate:.1f}%", col, y + 66, 64, 17, color, bold=True, center=True)
                if rate > 0:
                    segment = length * rate / sum(self._odds)
                    p.fillRect(QRectF(x, y + 84, segment, 6), _gradient(x, y + 84, segment, 0, rim))
                    x += segment + 3
        else:
            text("下轮品质概率", 12, y + 18, 200, 15, _GOLD, bold=True)
            note = "尚未识别完整轮次" if history is None else "首轮发放后显示" if not history else "暂无对应数据"
            text(note, 12, y + 40, 200, 13, _MUTED)

        y += 103 if self._odds else 58
        rule(y)
        if not self._pairs:
            text("强化联动", 12, y + 21, 200, 15, _GOLD, bold=True)
            text("暂无适合本局的联动资料", 12, y + 48, 200, 13, _MUTED)
            return
        if self._anchor:
            augment(self._anchor, 12, y + 10, 24)
            text(name(self._anchor) + " · 联动", 43, y + 22, 125, 14, _GOLD, bold=True)
            source = "已选" if self._anchor in self._picks else "优选"
            text(source, 174, y + 22, 38, 12, _MUTED, center=True)
        else:
            text("强化联动", 12, y + 22, 200, 15, _GOLD, bold=True)
        y += 42
        if self._tip:
            text(self._tip, 12, y + 7, 200, 13, _TEXT)
            y += 21
        for i, (a, b, lines, label) in enumerate(self._pairs):
            if i:
                p.setPen(QPen(QColor("#284456"), 1))
                p.drawLine(12, y, 212, y)
            color = augment(b, 12, y + 6, 23)
            title = name(b) if self._anchor else name(a) + " × " + name(b)
            if b in self._picks:
                title += " · 已选"
            width = (94 if "%" in label else 59) if label else 0
            text(title, 42, y + 17, 165 - width, 14, color, bold=True)
            if label:
                badge(label, 212 - width, y + 17, width, _MINT if "%" in label else _MUTED)
            for index, line in enumerate(lines):
                text(line, 12, y + 39 + 16 * index, 200, 13, _MUTED)
            y += 51 + 16 * (len(lines) - 1)
