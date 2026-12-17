"""Click-through shop guides. Regular builds and Destiny choices have separate windows."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import (QColor, QFont, QFontMetricsF,
                           QLinearGradient, QPainter, QPainterPath, QPen, QPixmap)

from .aramhex import destiny_items, metadata as stats_metadata
from .builds import build_configs
from .destiny import DESTINY
from .passive_overlay import PassiveOverlay
from .shop_advice import ShopAdvisor, canonical
from .theme import poly
from .vision import window as win


_WIDTH, _HEIGHT = 1260, 102
_ICONS = (840, 46)
_LIST_WIDTH, _LIST_HEADER, _LIST_ROW, _LIST_FOOTER = 244, 69, 72, 34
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


def _strip_layout(game, options, bounds):
    """Reserve the measured top gap. Lose text before obscuring the shop."""
    if game.width < 32 or game.height < 32:
        return None, False
    ratio = {"small": .80, "large": 1.10}.get(options.get("shop_size"), 1.)
    desired = max(.8, game.height / 1080) * ratio
    inset = max(2, round(5 * desired))
    room = (bounds.top if bounds else game.bottom) - game.top - 2*inset
    for compact, (w, h) in enumerate(((_WIDTH, _HEIGHT), _ICONS)):
        scale = min((game.width - 16) / w, game.height / 680, desired, room / h)
        if bounds and scale < (.60 if compact else .72) * max(.8, game.height / 1080):
            continue
        width, height = round(w * scale), round(h * scale)
        space = game.width - width
        x = {"left": 8, "right": space-8}.get(options.get("shop_align"), space//2)
        return win.Rect(game.left+x, game.top+inset, width, height), bool(compact)
    return None, False


def shop_rect(game: win.Rect, *, options=None, bounds=None) -> win.Rect | None:
    return _strip_layout(game, options or {}, bounds)[0]


class _ShopWindow(PassiveOverlay):

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            width, height = self._base_size()
            p.scale(self.width() / width, self.height() / height)
            self._paint(p)

    def _paint(self, p):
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

        width, height = self._base_size()
        background = QLinearGradient(0, 0, width, 0)
        background.setColorAt(0, QColor("#fa15394b"))
        background.setColorAt(.26, QColor("#fa071724"))
        background.setColorAt(1, QColor("#fa0d2537"))
        p.setBrush(background)
        p.setPen(QPen(QColor("#478193"), 1.25))
        w, h = width - 1, height - 1
        p.drawPolygon(poly([(1,11),(11,1),(w-10,1),(w,11),(w,h-10),(w-10,h),(11,h),(1,h-10)]))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(_GOLD), 2))
        p.drawPolyline(poly([(1,26),(1,11),(11,1),(68,1)]))
        p.drawPolyline(poly([(w-68,h),(w-10,h),(w,h-10),(w,h-25)]))
        p.setPen(QColor("#335469"))
        self._draw(p, text, icon)


class DestinyList(_ShopWindow):
    """Independent first-item alternatives. None of these replace the normal builds."""
    def __init__(self, shop):
        super().__init__("shop-destiny", "命运之武器 · 首件备选", shop)
        self._icons = shop._icons
        self.mark = Item("命运之武器", "")
        self.hero = ""
        self.rows = []

    def _base_size(self):
        return _LIST_WIDTH, _LIST_HEADER + len(self.rows) * _LIST_ROW + _LIST_FOOTER

    def present(self, game, hero, rows, bounds=None):
        changed = self.rows is not rows or self.hero != hero
        self.hero, self.rows = hero, rows
        w, h = self._base_size()
        # Keep clear of the top strip and the usual lower-left chat area.
        scale = min(max(.80, game.height / 1080), game.width * .19 / w, game.height * .46 / h)
        inset = max(1, round(14 * scale))
        top = game.top + round(.235 * game.height)
        left = game.left + inset
        if bounds:
            room = bounds.left - game.left - inset*2
            if room < w*.55:
                room = game.right - bounds.right - inset*2
                left = game.right - inset - min(round(w*scale), room)
            scale = min(scale, room/w)
            if scale < .55:
                self.hide()
                return
        target = win.Rect(left, top, round(w * scale), round(h * scale))
        self._place(target, changed)

    def _draw(self, p, text, icon):
        w, h = self._base_size()
        if self.mark.icon in self._icons:
            icon(self.mark, 14, 35, 40)
        else:
            text("◆", 14, 35, 40, 26, _GOLD, center=True)
        text("命运之武器", 66, 22, 166, 20, _GOLD, bold=True)
        text(f"{self.hero} · 首件备选", 66, 47, 166, 14, _TEXT)
        for index, (item, row) in enumerate(self.rows):
            y = _LIST_HEADER + index * _LIST_ROW
            p.setPen(QColor("#477080" if not index else "#284456"))
            p.drawLine(13, y, w-13, y)
            icon(item, 13, y + 36, 46)
            style = row["style"]
            text(item.name, 70, y + 23, 124 if style else 162, 17, _TEXT, bold=True)
            if style:
                color = {"AD": "#f9ca85", "AP": "#c9b7ff"}.get(style, "#8de6d8")
                p.setPen(QPen(QColor(color), .7))
                p.setBrush(QColor("#112840"))
                p.drawRoundedRect(QRectF(198, y+13, 33, 20), 4, 4)
                text(style, 198, y + 23, 33, 12, color, bold=True, center=True)
            small = row["low_sample"]
            text(f'{row["win_rate"]:.2%}', 70, y+49, 69, 16,
                 _GOLD if small else "#81e8ca", bold=True)
            sample = f'{row["games"]:,} 人次'
            if small:
                sample += " · 小样本"
            text(sample, 139, y+49, 92, 13, _GOLD if small else _MUTED)
        p.setPen(QColor("#335469"))
        p.drawLine(13, h-_LIST_FOOTER, w-13, h-_LIST_FOOTER)
        m = stats_metadata()
        pooled = any(row["pooled"] for _, row in self.rows)
        period = ("跨期 " + m["pooled"]["previous_patch"] + " / " + m["patch"]
                  if pooled else "截至 " + m["stat_date"] if m else "")
        text("AramHex", 14, h-17, 68, 13, _MUTED)
        text(period, 88, h-17, 142, 13, _MUTED, center=True)


class ShopOverlay(_ShopWindow):
    def __init__(self, *, pure_mode=False, hint=False):
        super().__init__("destiny" if hint else "shop", "命运首件" if hint else "商店出装参考")
        self.hint = hint
        self.shop_bounds = None
        self.options = {}
        self._icons_only = False
        self._key = self._guide = self._game_rect = None
        self._context = {}
        self._selected = []
        self._inferred = False
        self._advice = None
        self._advisor = None
        self._icons = {}
        self.pure_mode = pure_mode
        self.destiny_list = DestinyList(self) if pure_mode and not hint else None
        self._destiny = None

    def set_context(self, live: dict | None = None, selected: list[str] | None = None, *, inferred=False):
        live = live if isinstance(live, dict) else {}
        if self.pure_mode:
            # The offer itself is never a purchase or an accepted augment.
            ids = live.get("augments")
            picked = {str(k) for k in (selected or [])}
            if isinstance(ids, (list, tuple)):
                picked.update(str(k) for k in ids)
            confirmed = [DESTINY] if DESTINY in picked else []
            if confirmed != self._selected or inferred != self._inferred:
                self._selected, self._inferred = confirmed, inferred
                self._destiny = None
                if self._key and self._game_rect:
                    self._load_destiny(*self._key[:2])
                    if self.hint:
                        if not self._destiny:
                            self.hide()
                        else:
                            self.update()
                    else:
                        self._sync_list()
            return
        context = {key: live.get(key) for key in ("gold", "level", "game_time")}
        for key in ("items", "allies", "enemies", "augments"):
            values = live.get(key)
            context[key] = tuple(values) if isinstance(values, (list, tuple)) else ()
        for key in ("ally_items", "enemy_items"):
            groups = live.get(key)
            if isinstance(groups, (tuple, list)):
                context[key] = tuple(tuple(bag) if isinstance(bag, (tuple, list)) else () for bag in groups)
        selected = list(selected or [])
        if self._context == context and self._selected == selected:
            return
        self._context, self._selected = context, selected
        if self._advisor and self.isVisible():
            self._refresh()
            self.update()

    def _load_destiny(self, store, hero):
        self._destiny = None
        if self.pure_mode and (DESTINY in self._selected or self._inferred):
            catalog = store.items()
            self._destiny = []
            for row in destiny_items(hero):
                icon = catalog.get(row["item"], {}).get("icon", "")
                if icon and icon not in self._icons:
                    self._load_icon(store, icon)
                self._destiny.append((Item(row["name"], icon, row["item"]), row))
            if self._destiny and self.destiny_list:
                # The optional badge must not suppress either set of recommendations.
                try:
                    mark = store.augments().get(DESTINY, {}).get("icon", "")
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    mark = ""
                if mark and mark not in self._icons:
                    self._load_icon(store, mark)
                self.destiny_list.mark = Item("命运之武器", mark)

    def _sync_list(self):
        side = self.destiny_list
        if side is None:
            return
        if not self._destiny or not self._game_rect:
            side.hide()
            return
        side.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen,
                          self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen))
        side.present(self._game_rect, self._guide.hero.name, self._destiny, self.shop_bounds)

    def hide(self):
        # A very tall shop may leave room for Destiny only.
        if self.destiny_list:
            self.destiny_list.hide()
        self._game_rect = None
        super().hide()

    def hideEvent(self, event):
        if self.destiny_list:
            self.destiny_list.hide()
        self._game_rect = None
        super().hideEvent(event)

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
        target, compact = _strip_layout(game_rect, self.options, self.shop_bounds)
        if not hero_id or min(game_rect.width, game_rect.height) < 32:
            self.hide()
            return
        visible = self.isVisible()
        try:
            key = (store, hero_id, *(store.metadata(k).get("sha256") for k in ("hero_" + hero_id, "items", "heroes")))
            changed = key != self._key or compact != self._icons_only
            self._icons_only = compact
            if changed:
                if self.hint:
                    # The post-pick notice works even if 101 has no build for this hero.
                    hero = store.heroes().get(hero_id, {})
                    guide = Guide(Item(hero.get("name", ""), "", hero_id), (), ()) if hero else None
                else:
                    guide = shop_guide(store, hero_id)
                if guide:
                    self._load_icons(store, guide)
                self._guide, self._key = guide, key
                self._advisor = ShopAdvisor(store, hero_id, guide) if guide and not self.pure_mode else None
                self._load_destiny(store, hero_id)
            elif not visible and self.pure_mode:
                self._load_destiny(store, hero_id)
            if self._advisor and (changed or not visible):
                self._refresh()
        except (ValueError, OSError, TypeError, KeyError):
            self.hide()
            return
        if self._guide is None or (self.hint and not self._destiny):
            self.hide()
            return
        if self.hint:
            w, h = self._base_size()
            scale = min((game_rect.width - 16) / w, max(.85, game_rect.height / 1080))
            width = round(w * scale)
            target = win.Rect(game_rect.left + (game_rect.width - width) // 2,
                              game_rect.top + round(56 * scale), width, round(h * scale))
        if target:
            self._place(target, changed)
        elif visible:
            super().hide()
        self._game_rect = game_rect
        self._sync_list()

    def _base_size(self):
        if self._icons_only and not self.hint:
            return _ICONS
        return (182 + 228 * len(self._destiny or ()), 76) if self.hint else (_WIDTH, _HEIGHT)

    def _draw(self, p, text, icon):
        guide = self._guide
        if not guide:
            return
        if self.hint:
            text("命运之武器", 17, 24, 142, 20, _GOLD, bold=True)
            text("首件传说装  ·  P 再看", 17, 51, 144, 14, _TEXT)
            for i, (item, row) in enumerate(self._destiny or ()):
                x = 172 + i*228
                p.setPen(QColor("#335469"))
                p.drawLine(x, 11, x, 65)
                icon(item, x+13, 38, 46)
                text(item.name, x+70, 24, 148, 19, _TEXT, bold=True)
                style = (row["style"] + "  ") if row["style"] else ""
                suffix = "  小样本" if row["low_sample"] else "  跨期" if row["pooled"] else ""
                text(f'{style}胜率 {row["win_rate"]:.2%}{suffix}', x+70, 51, 148, 15,
                     _GOLD if row["low_sample"] else "#83ebca")
            return
        if self._icons_only:
            for i, (_, row) in enumerate(guide.sets):
                x = 280*i
                text(str(i+1), x+4, 23, 28, 20, _GOLD, center=True, bold=True)
                for j, item in enumerate(row):
                    icon(item, x+34+40*j, 23, 34)
            return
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
            title = label + entry["name"] if entry else "推荐出装"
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
                lines.append(("按已购装备匹配方案" if advice.owned else "等待金币信息", _MUTED))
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
            p.setBrush(QColor("#176350" if active else "#1a4054"))
            p.drawRoundedRect(QRectF(offset, y - 11, 24, 22), 5, 5)
            text(str(i + 1), offset, y, 24, 15, "#bdfce2" if active else "#91e0eb", center=True, bold=True)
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
