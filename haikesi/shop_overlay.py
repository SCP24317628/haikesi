"""Read-only, click-through guide for the top of the in-game shop."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication,
                           QLinearGradient, QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import QWidget

from .builds import build_configs
from .vision import window as win


_WIDTH, _HEIGHT = 1260, 102
_GOLD = "#f2ce89"
_MUTED = "#a5bfd2"
_TEXT = "#eff6fc"


@dataclass(frozen=True)
class Item:
    name: str
    icon: str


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
            items.append(Item(name, item.get("icon", "")))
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
    return Guide(Item(hero.get("name") or hero["alias"], hero.get("icon", "")), start, tuple(sets))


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
        self._icons = {}

    def _load_icons(self, store, guide):
        self._icons.clear()
        items = [guide.hero, *guide.start]
        for _, row in guide.sets:
            items.extend(row)
        for icon in {item.icon for item in items if item.icon}:
            try:
                path = store.icon_path(icon)
                if path:
                    image = QPixmap(str(path))
                    if not image.isNull():
                        self._icons[icon] = image
            except (OSError, ValueError):
                pass  # Names remain available even if a cached icon is damaged.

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
        for x in (109, 286, 1150):
            p.drawLine(x, 10, x, 92)
        icon(guide.hero, 34, 29, 42, True)
        text(guide.hero.name, 7, 64, 96, 17, _GOLD, center=True, bold=True)
        text("腾讯101", 7, 85, 96, 13, _MUTED, center=True)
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
        padding = (816 - sum(lengths) * 15) / slots
        for i, (rate, row) in enumerate(guide.sets):
            y = 51 + (i - (len(guide.sets) - 1) / 2) * 32
            if i:
                p.setPen(QColor("#253a4c"))
                p.drawLine(298, int(y - 16), 1245, int(y - 16))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#28445a"))
            p.drawRoundedRect(QRectF(298, y - 11, 24, 22), 5, 5)
            text(str(i + 1), 298, y, 24, 15, "#b7e1fc", center=True, bold=True)
            x = 334
            for item, length in zip(row, lengths):
                width = padding + length * 15
                icon(item, x, y, 24)
                text(item.name, x + 30, y, width - 37, 15, _TEXT)
                x += width
            text("胜率", 1161, y, 28, 13, _MUTED)
            text(rate, 1193, y, 59, 16, _GOLD, bold=True, center=True)
