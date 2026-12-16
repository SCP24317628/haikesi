"""Click-through game guides shared by cards, the shop and the scoreboard."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

from .vision import window as win


class PassiveOverlay(QWidget):
    def __init__(self, mask, title, parent=None):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(parent, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle("海克斯助手 · " + title)
        self._mask = mask
        self._presented_rect = None

    def _place(self, target, changed):
        visible = self.isVisible()
        if not visible or target != self._presented_rect:
            # WGC targets the game HWND only. Keep the default display affinity
            # so remote desktops can include these independent tool windows.
            if QGuiApplication.platformName() == "windows":
                hwnd = int(self.winId())
                win.set_window_rect(hwnd, target)
                if not visible:
                    self.show()
                    win.place_guide(hwnd, target)
            else:
                self.setGeometry(target.left, target.top, target.width, target.height)
                if not visible:
                    self.show()
            self._presented_rect = target
            win.set_drawn(self._mask, [target])
        if changed or not visible:
            self.update()

    def hideEvent(self, event):
        win.set_drawn(self._mask, [])
        super().hideEvent(event)
