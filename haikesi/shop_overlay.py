"""Read-only, click-through guide for the top of the in-game shop."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication,
                           QLinearGradient, QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import QWidget

from .builds import build_configs
from .shop_advice import ShopAdvisor, canonical
from .vision import window as win


_WIDTH, _HEIGHT = 1260, 102
_GOLD = "#f2ce89"
_MUTED = "#a5bfd2"
_TEXT = "#eff6fc"


@dataclass(frozen=True)
class Item:
    name: str
    icon: str
    id: str = ""


@dataclass(frozen=True)
class Guide:
    hero: Item
    start: tuple[Item, ...]
    sets: tuple[tuple[str, tuple[Item, ...]], ...]


def shop_guide(store, hero_id: str) -> Guide | None:
    """Display the same groups, order and rounded percentages as the shop files."""
    hero = store.heroes().get(hero_id)
    if not hero:
        return None
    configs = build_configs(hero, store.hero_detail(hero_id))
    if not configs:
        return None
    catalog = store.items()

    def contents(block):
        items = []
        for entry in block["items"]:
            item = catalog.get(entry["id"], {})
            name = item.get("name") or f'ID {entry["id"]}'
            if entry["count"] > 1:
                name += f'×{entry["count"]}'
            items.append(Item(name, item.get("icon", ""), str(entry["id"])))
        return tuple(items)

    start = ()
    sets = []
    for config in configs:
        blocks = config["blocks"]
        if blocks[0]["type"] == "推荐出门装":
            start = contents(blocks[0])
            blocks = blocks[1:]
        main = blocks[0]
        rate = main["type"].partition(" · 胜率 ")[2] or "—"
        sets.append((rate, contents(main)))
    return Guide(Item(hero.get("name") or hero["alias"], hero.get("icon", ""), hero_id), start, tuple(sets))


def shop_rect(game: win.Rect) -> win.Rect | None:
    """Place the strip in physical client pixels, including on left-hand monitors."""
    if game.width < 32 or game.height < 32:
        return None
    scale = min((game.width - 16) / _WIDTH, game.height / 680, max(.8, game.height / 1080))
    width, height = round(_WIDTH * scale), round(_HEIGHT * scale)
    return win.Rect(game.left + (game.width - width) // 2, game.top + round(5 * scale), width, height)


class ShopOverlay(QWidget):
    def __init__(self):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle("海克斯助手 · 商店出装参考")
        self._key = self._presented_rect = None
        self._guide = None
        self._context = {}
        self._selected = []
        self._advice = None
        self._advisor = None
        self._icons = {}

    def set_context(self, live: dict | None = None, selected: list[str] | None = None):
        live = live if isinstance(live, dict) else {}
        context = {"gold": live.get("gold")}
        for key in ("items", "enemies", "augments"):
            values = live.get(key)
            context[key] = tuple(values) if isinstance(values, (list, tuple)) else ()
        selected = list(selected or [])
        if self._context == context and self._selected == selected:
            return
        self._context, self._selected = context, selected
        if self._advisor and self.isVisible():
            self._refresh()
            self.update()

    def _refresh(self):
        self._advice = self._advisor.advise(self._context, self._selected)
        advice = self._advice
        if advice and (advice.buy or advice.target):
            entry = self._advisor.items.get(advice.buy or advice.target, {})
            icon = entry.get("icon")
            if icon and icon not in self._icons:
                self._load_icon(self._key[0], icon)

    def _load_icon(self, store, icon):
        try:
            path = store.icon_path(icon)
            if path:
                image = QPixmap(str(path))
                if not image.isNull():
                    self._icons[icon] = image
        except (OSError, ValueError):
            pass  # Names remain available even if a cached icon is damaged.

    def _load_icons(self, store, guide):
        self._icons.clear()
        items = [guide.hero, *guide.start]
        for _, row in guide.sets:
            items.extend(row)
        for icon in {item.icon for item in items if item.icon}:
            self._load_icon(store, icon)

    def present(self, store, hero_id: str, game_rect: win.Rect):
        target = shop_rect(game_rect)
        if not target or not hero_id:
            self.hide()
            return
        visible = self.isVisible()
        try:
            key = (store, hero_id, *(store.metadata(k).get("sha256") for k in ("hero_" + hero_id, "items", "heroes")))
            changed = key != self._key
            if changed:
                guide = shop_guide(store, hero_id)
                if guide:
                    self._load_icons(store, guide)
                self._guide, self._key = guide, key
                self._advisor = ShopAdvisor(store, hero_id, guide) if guide else None
            if self._advisor and (changed or not visible):
                self._refresh()
        except (ValueError, OSError, TypeError, KeyError):
            self.hide()
            return
        if self._guide is None:
            self.hide()
            return
        if not visible or target != self._presented_rect:
            if QGuiApplication.platformName() == "windows":
                hwnd = int(self.winId())
                if not visible:
                    try:
                        ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), 0x11)
                    except (AttributeError, OSError):
                        pass
                win.set_window_rect(hwnd, target)
                if not visible:
                    self.show()
                    win.set_window_rect(hwnd, target)
            else:
                self.setGeometry(target.left, target.top, target.width, target.height)
                if not visible:
                    self.show()
            self._presented_rect = target
            win.set_drawn("shop", [target])
        if changed or not visible:
            self.update()

    def hideEvent(self, event):
        win.set_drawn("shop", [])
        super().hideEvent(event)

    def paintEvent(self, event):
        guide = self._guide
        if not guide:
            return
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            p.scale(self.width() / _WIDTH, self.height() / _HEIGHT)
            self._paint(p, guide)

    def _paint(self, p, guide):
        def text(value, x, y, width, size, color, *, bold=False, center=False):
            font = QFont("Microsoft YaHei UI")
            font.setPixelSize(size)
            font.setBold(bold)
            p.setFont(font)
            p.setPen(QColor(color))
            p.save()
            advance = QFontMetricsF(font).horizontalAdvance(value)
            p.translate(x + (max(0, width - advance) / 2 if center else 0), y)
            p.scale(min(1., (width - 1) / max(1., advance)), 1.)
            p.drawText(QRectF(0, -14, advance + 4, 28), Qt.AlignmentFlag.AlignVCenter, value)
            p.restore()

        def icon(entry, x, y, size, portrait=False):
            rect = QRectF(x, y - size / 2, size, size)
            path = QPainterPath()
            path.addRoundedRect(rect, size / 2 if portrait else 4, size / 2 if portrait else 4)
            image = self._icons.get(entry.icon)
            if image:
                p.save()
                p.setClipPath(path)
                p.drawPixmap(rect, image, QRectF(image.rect()))
                p.restore()
            else:
                p.fillPath(path, QColor("#293c50"))
                text(entry.name[0] if portrait else "?", x, y, size, 15, _MUTED, center=True)
            p.setPen(QPen(QColor(_GOLD if portrait else "#496074"), 1.25 if portrait else .75))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

        background = QLinearGradient(0, 0, _WIDTH, 0)
        background.setColorAt(0, QColor(23, 42, 59, 250))
        background.setColorAt(.26, QColor(12, 23, 36, 249))
        background.setColorAt(1, QColor(17, 30, 43, 250))
        p.setBrush(background)
        p.setPen(QPen(QColor("#63798a"), 1.25))
        p.drawRoundedRect(QRectF(1, 1, _WIDTH - 2, _HEIGHT - 2), 10, 10)
        p.setPen(QColor("#34495c"))
        advice = self._advice
        divider = 404 if advice else 286
        for x in (109, divider, 1150):
            p.drawLine(x, 10, x, 92)
        icon(guide.hero, 34, 29, 42, True)
        text(guide.hero.name, 7, 64, 96, 17, _GOLD, center=True, bold=True)
        gold = f"{advice.gold} 金" if advice and advice.gold is not None else "腾讯101"
        text(gold, 7, 85, 96, 14, _GOLD if advice else _MUTED, center=True)
        if advice:
            catalog = self._advisor.items
            entry = catalog.get(advice.buy or advice.target, {})
            target = catalog.get(advice.target, {}).get("name", "")
            if entry:
                icon(Item(entry["name"], entry.get("icon", "")), 122, 26, 34)
            label = "可买 " if advice.buy else "目标 "
            title = label + entry["name"] if entry else "核对当前方案"
            text(title, 166 if entry else 122, 23, 225, 19, "#83ebca", bold=True)
            lines = []
            if advice.cost is not None:
                goal = f"  →  {target}" if advice.buy != advice.target else "  ·  金币足够"
                lines.append((f"约 {advice.cost} 金{goal}", _TEXT))
            elif advice.missing:
                lines.append((f"下一步还差约 {advice.missing} 金", _TEXT))
            if advice.note:
                lines.append((advice.note, _GOLD))
            if advice.counter:
                lines.append((advice.counter, "#f8b698"))
            if not lines:
                lines.append(("按已购装备匹配方案" if advice.owned else "暂未读取金币", _MUTED))
            for j, (line, color) in enumerate(lines):
                text(line, 122, 50 + (j + (3 - len(lines)) / 2) * 20, 270, 15, color)
        else:
            for i, char in enumerate("出门装"):
                text(char, 116, 33 + 18 * i, 21, 14, _MUTED, center=True, bold=True)
            if not guide.start:
                text("暂无数据", 143, 51, 138, 15, _MUTED, center=True)
            for i, item in enumerate(guide.start):
                y = 51 + (i - (len(guide.start) - 1) / 2) * min(31, 92 / len(guide.start))
                icon(item, 146, y, 24)
                text(item.name, 176, y, 104, 15, _TEXT)

        # Align each slot across the sets. Give longer Chinese names more space.
        slots = max(len(row) for _, row in guide.sets)
        lengths = [max(len(row[i].name) for _, row in guide.sets if i < len(row)) for i in range(slots)]
        padding = (1102 - divider - sum(lengths) * 15) / slots
        offset = divider + 12
        for i, (rate, row) in enumerate(guide.sets):
            y = 51 + (i - (len(guide.sets) - 1) / 2) * 32
            if i:
                p.setPen(QColor("#253a4c"))
                p.drawLine(offset, int(y - 16), 1245, int(y - 16))
            p.setPen(Qt.PenStyle.NoPen)
            active = advice and i == advice.plan
            p.setBrush(QColor("#176350" if active else "#28445a"))
            p.drawRoundedRect(QRectF(offset, y - 11, 24, 22), 5, 5)
            text(str(i + 1), offset, y, 24, 15, "#bdfce2" if active else "#b7e1fc", center=True, bold=True)
            x = offset + 36
            for item, length in zip(row, lengths):
                width = padding + length * 15
                icon(item, x, y, 24)
                owned = bool(advice and canonical(item.id) in advice.owned)
                if owned:
                    p.setBrush(QColor("#148569"))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawEllipse(QRectF(x + 11, y, 15, 15))
                    p.setPen(QPen(QColor("#ecfff6"), 2))
                    p.drawLine(int(x + 14), int(y + 7), int(x + 17), int(y + 10))
                    p.drawLine(int(x + 17), int(y + 10), int(x + 23), int(y + 4))
                text(item.name, x + 30, y, width - 37, 15, "#82eac7" if owned else _TEXT)
                x += width
            text("胜率", 1161, y, 28, 13, _MUTED)
            text(rate, 1193, y, 59, 16, _GOLD, bold=True, center=True)
