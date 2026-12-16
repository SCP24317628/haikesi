"""Click-through Tencent 101 champion rates for the League client draft."""
from __future__ import annotations

from dataclasses import dataclass
from time import monotonic

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .game import HEX_QUEUES
from .runtime import percent
from .vision import window as win


@dataclass(frozen=True)
class RateBadge:
    hero: str
    rate: str
    x: float
    y: float
    bench: bool
    mine: bool = False

    def bounds(self):
        return QRectF(self.x, self.y, 54 if self.bench else 79, 18)


def draft_rates(state, ranks, *, manual=False):
    """Use slot order, never a sorted hero list or a player's history."""
    if (not state.connected or state.phase != "ChampSelect" or state.in_game or not state.draft_slots
            or not ((state.is_hex and state.queue_id in HEX_QUEUES) or (manual and state.queue_id is None))):
        return ()

    def rate(hero):
        value = ranks.get(hero, {}).get("win")
        return percent(value) if type(value) in (float, int) and 0 <= value <= 1 else "—"

    # Positions in a 1280 x 720 client. The left roster is vertically centered
    # even in a solo room. Reserve the center timer below bench slots 5 and 6.
    slots = state.draft_slots
    badges = []
    for i, hero in enumerate(slots.team):
        if hero:
            y = 295 + (i - (len(slots.team) - 1) / 2) * 80
            badges.append(RateBadge(hero, rate(hero), 46, y + 24, False, hero == state.hero_id))
    for i, hero in enumerate(slots.bench):
        if hero and hero not in slots.team:
            badges.append(RateBadge(hero, rate(hero), 349 + i * (176 / 3), 53, True))
    return tuple(badges)


def draw_rates(painter, badges, width, height):
    painter.save()
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    painter.scale(width / 1280, height / 720)
    font = QFont("Microsoft YaHei UI")
    font.setBold(True)
    for badge in badges:
        box = badge.bounds()
        accent = QColor("#f8d78d" if badge.mine else "#98eddf")
        painter.setPen(QPen(QColor("#ba9051" if badge.mine else "#357384"), 1))
        painter.setBrush(QColor(5, 20, 32, 242))
        painter.drawRoundedRect(box, 4, 4)
        if not badge.bench:
            font.setPixelSize(11)
            painter.setFont(font)
            painter.setPen(QColor("#e5eff3"))
            painter.drawText(box.adjusted(3, 0, -51, 0), Qt.AlignmentFlag.AlignCenter, "胜率")
            box = box.adjusted(28, 0, -2, 0)
        font.setPixelSize(12 if badge.bench else 13)
        while font.pixelSize() > 9 and QFontMetricsF(font).horizontalAdvance(badge.rate) > box.width()-3:
            font.setPixelSize(font.pixelSize()-1)
        painter.setPen(accent)
        painter.setFont(font)
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, badge.rate)
    painter.restore()


class DraftRateOverlay(QWidget):
    def __init__(self):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle("海克斯助手 · 选人胜率")
        self.badges = ()
        self.target = None
        self._placed = 0.

    def sync(self, state, ranks, *, manual=False):
        badges = draft_rates(state, ranks, manual=manual)
        hwnd = win.find_client_window() if badges else None
        rect = win.client_rect(hwnd) if hwnd and win.foreground_window() == hwnd else None
        # Ignore the client's auxiliary windows, minimized views and popups.
        if not rect or rect.width < 800 or rect.height <= 0 or not 1.68 <= rect.width/rect.height <= 1.88:
            self.hide()
            return
        changed = self.badges != badges
        if changed:
            self.badges = badges
            self.update()
        now = monotonic()
        if self.target == (hwnd, rect) and self.isVisible():
            # The client can recreate its champion grid or raise a companion
            # over this window without moving. Reassert without taking focus.
            if QGuiApplication.platformName() == "windows" and (changed or now - self._placed >= 1):
                win.place_guide(int(self.winId()), rect)
                self._placed = now
            return
        if QGuiApplication.platformName() == "windows":
            handle = int(self.winId())
            win.set_window_rect(handle, rect)
            self.show()
            win.place_guide(handle, rect)
        else:
            self.setGeometry(rect.left, rect.top, rect.width, rect.height)
            self.show()
        self.target = hwnd, rect
        self._placed = now

    def hideEvent(self, event):
        self.badges = ()
        self.target = None
        super().hideEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            draw_rates(painter, self.badges, self.width(), self.height())
