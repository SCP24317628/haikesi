"""Qt desktop UI. Tencent rankings and AramHex historical results are kept separate."""
from __future__ import annotations

import ctypes
import sys
import time
from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QTimer, QAbstractNativeEventFilter, QRectF, QSize, QUrl
from PySide6.QtGui import (QIcon, QPixmap, QFont, QColor, QPainter, QPen, QLinearGradient,
                           QDesktopServices, QPainterPath, QBrush)
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QFrame, QLabel,
    QPushButton, QVBoxLayout, QHBoxLayout, QComboBox, QTabWidget, QTextBrowser,
    QTableWidget, QTableWidgetItem, QHeaderView, QDialog, QCheckBox,
    QLineEdit, QFileDialog, QMessageBox, QProgressBar,
    QSpinBox, QSystemTrayIcon, QMenu, QStackedWidget, QSizePolicy, QGridLayout, QSlider)

from . import APP_TITLE, __version__
from .data import stale, atomic_json
from .journal import load_json
from .passive_overlay import PassiveOverlay
from .presentation import hero_html
from .theme import HexBackdrop, dark_caption, sigil, poly, halo
from .lobby import HeroPicker, Lobby, Pages, label, button
from .aramhex import metadata as stats_metadata
from .stats_page import StatsPage
from .rankings import AugmentLeaderboard, TopAugments
from .recommendation import hero_matches, match_label
from .runtime import percent, data_date
from .draft_chat import KEY as REPORT_KEY, COACH_KEY, OPPONENT_KEY, SAMPLES

TIER_COLORS = {"S": "#ff465d", "A": "#ffca54", "B": "#36eea4", "C": "#c4d8ef", "D": "#9ba9bb"}
DETAIL_TITLE = "英雄优选与加点"
CHOICES = {
    "card_anchor": {"title": "标题上方（原位置）", "above": "整张卡片上方"},
    "shop_align": {"center": "顶部居中", "left": "顶部靠左", "right": "顶部靠右"},
    "shop_size": {"small": "小号", "medium": "标准", "large": "稍大"},
    "tab_side": {"right": "计分板右侧", "left": "计分板左侧"},
}
OPTIONS = {"size": 100, "opacity": 100, "font": 100, "card_anchor": "title",
           "shop_align": "center", "shop_size": "medium", "tab_side": "right",
           "compact": False, "tray": False, "speed": 1,
           "auto_program_update": True, "report_enabled": True, "report_games": 50,
           "report_hotkey": REPORT_KEY, "opponent_hotkey": OPPONENT_KEY,
           "coach_hotkey": COACH_KEY}
RANGES = {"size": (70, 135), "opacity": (40, 100), "font": (85, 120),
          "speed": (0, 2)}

_HOTKEY_MODIFIERS = (("Ctrl", 0x0002, Qt.KeyboardModifier.ControlModifier),
                     ("Alt", 0x0001, Qt.KeyboardModifier.AltModifier),
                     ("Shift", 0x0004, Qt.KeyboardModifier.ShiftModifier))
_HOTKEY_NAMES = {"Tab": 0x09, "Enter": 0x0D, "Esc": 0x1B, "Space": 0x20,
                 "Home": 0x24, "End": 0x23, "Insert": 0x2D, "Delete": 0x2E,
                 **{f"F{i}": 0x6F + i for i in range(1, 13)},
                 **{chr(65 + i): 0x41 + i for i in range(26)},
                 **{str(i): 0x30 + i for i in range(10)}}
_HOTKEY_RESERVED = frozenset(("Tab", "P"))


def parse_hotkey(value):
    """Return a normalized display string, Win32 modifier mask and VK code."""
    if not isinstance(value, str):
        return None
    parts = [part.strip() for part in value.split("+") if part.strip()]
    if len(parts) < 1 or len(parts) > 4:
        return None
    modifiers = 0
    labels = []
    lowered = {part.casefold(): part for part in parts}
    for label, mask, _ in _HOTKEY_MODIFIERS:
        if label.casefold() in lowered:
            modifiers |= mask
            labels.append(label)
            parts.remove(lowered[label.casefold()])
    if len(parts) != 1:
        return None
    key = parts[0].upper() if len(parts[0]) == 1 else parts[0].title()
    if key.startswith("F") and key[1:].isdigit():
        key = "F" + str(int(key[1:]))
    if key not in _HOTKEY_NAMES or key in _HOTKEY_MODIFIERS:
        return None
    labels.append(key)
    return "+".join(labels), modifiers, _HOTKEY_NAMES[key]


def hotkey_from_qt_event(event):
    """Convert one Qt key event to the same normalized chord used by Win32."""
    key = event.key()
    names = {Qt.Key.Key_Tab: "Tab", Qt.Key.Key_Return: "Enter", Qt.Key.Key_Enter: "Enter",
             Qt.Key.Key_Escape: "Esc", Qt.Key.Key_Space: "Space", Qt.Key.Key_Home: "Home",
             Qt.Key.Key_End: "End", Qt.Key.Key_Insert: "Insert", Qt.Key.Key_Delete: "Delete"}
    for index in range(1, 13):
        names[getattr(Qt.Key, f"Key_F{index}")] = f"F{index}"
    for index in range(26):
        names[getattr(Qt.Key, f"Key_{chr(65 + index)}")] = chr(65 + index)
    for index in range(10):
        names[getattr(Qt.Key, f"Key_{index}")] = str(index)
    name = names.get(key)
    if not name:
        return None
    labels = [label for label, _, qt_mask in _HOTKEY_MODIFIERS
              if event.modifiers() & qt_mask]
    labels.append(name)
    return parse_hotkey("+".join(labels))


def read_options(settings):
    data = load_json(settings.path.with_name("display.json")) if hasattr(settings, "path") else {}
    values = dict(OPTIONS)
    for key, default in OPTIONS.items():
        value = data.get(key)
        if key in CHOICES and (not isinstance(value, str) or value not in CHOICES[key]):
            continue
        if key == "report_games" and value not in SAMPLES:
            continue
        if type(value) is type(default) and (key not in RANGES or RANGES[key][0] <= value <= RANGES[key][1]):
            values[key] = value
    return values


def tier_color(tier):
    """Use the same colour for a letter and its +/- variants in both views."""
    return QColor(TIER_COLORS.get((tier or "")[:1], "#a8bad0"))


def pick_text(row):
    """Keep the in-game card scoped to this hero, even when a rating is missing."""
    if row.get("pending"):
        if row.get("timed_out"):
            return "", "未识别 · 正在重试", ""
        return "", "正在识别…", ""
    name = row.get("hero_name") or ""
    if key := row.get("skill_key"):
        priority = row.get("skill_priority")
        detail = f"助手建议 · 第 {priority} 位" if priority else row["message"]
        return key, row.get("skill_name") or name or "五杀摇滚", detail
    rank, tier = row.get("rank"), row.get("tier")
    if not rank or not tier or not name:
        return "", row.get("message") or "暂无官方数据", row.get("reason") or name
    scope = "同稀有度" if row.get("rank_scope") == "hero_rarity" else "强化排名"
    return tier, name, f"{scope}  第 {rank} 名"


def draw_grade(p, tier, x, y, radius):
    """Draw a beveled emblem, including real +/- variants without clipping."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(x, y)
    p.scale(radius / 26, radius / 26)
    color = tier_color(tier)
    glow = QColor(color)
    glow.setAlpha(125)
    halo(p, 0, 0, 34, glow)
    face = QLinearGradient(-8, -22, 6, 22)
    face.setColorAt(0, color.darker(210))
    face.setColorAt(.48, QColor("#0b1627"))
    face.setColorAt(1, color.darker(315))
    p.setBrush(face)
    p.setPen(QPen(color, 1.6))
    p.drawPolygon(poly([(-26, 0), (-13,-22), (13,-22), (26,0), (13,22), (-13,22)]))
    p.setPen(QPen(color.lighter(150), 2))
    p.drawPolyline(poly([(-21,0), (-11,-18), (-4,-18)]))
    p.drawPolyline(poly([(21,0), (11,18), (4,18)]))
    font = QFont("Arial")
    font.setWeight(QFont.Weight.Black)
    font.setItalic(True)
    font.setPixelSize(34 if len(tier) == 1 else 25)
    path = QPainterPath()
    path.addText(0, 0, font, tier)
    path.translate(-path.boundingRect().center())
    ink = QLinearGradient(0, -13, 0, 13)
    ink.setColorAt(0, QColor("#ffffff"))
    ink.setColorAt(.48, color.lighter(120))
    ink.setColorAt(.52, color)
    ink.setColorAt(1, color.lighter(110))
    p.setPen(QPen(color, .55))
    p.setBrush(QBrush(ink))
    p.drawPath(path)
    p.restore()


class LayoutPreview(QWidget):
    """Miniatures use the same anchors and size limits as the live overlays."""
    def __init__(self):
        super().__init__()
        self.options = dict(OPTIONS)
        self.setMinimumHeight(165)
        self.setAccessibleName("商店与计分板位置预览")

    def paintEvent(self, event):
        from .shop_overlay import shop_rect
        from .tab_panel import panel_rect
        from .vision.window import Rect
        game = Rect(0, 0, 1920, 1080)
        size = min((self.width()-18)/3840, (self.height()-34)/1080)
        board = Rect(270, 170, 1380, 674)
        shop = Rect(410, 172, 1100, 774)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            for i, (title, base, target) in enumerate((
                    ("装备推荐", shop, shop_rect(game, options=self.options, bounds=shop)),
                    ("本局速览", board, panel_rect(game, 570, side=self.options["tab_side"])))):
                cx = self.width() * (.25 + i * .5)
                y = (self.height() - 1080 * size + 30) / 2
                p.setPen(QColor("#f0d59f"))
                p.drawText(QRectF(cx-110, y-30, 220, 26), Qt.AlignmentFlag.AlignCenter, title)
                p.save()
                p.translate(cx-960*size, y)
                p.scale(size, size)
                def block(rect, edge, fill):
                    p.setPen(QPen(QColor(edge), 7))
                    p.setBrush(QColor(fill))
                    p.drawRect(QRectF(rect.left, rect.top, rect.width, rect.height))
                block(game, "#345466", "#061522")
                block(base, "#957845", "#122b39")
                for row in range(5):
                    for col in range(2):
                        left = base.left + 44 + col * base.width // 2
                        top = base.top + 66 + row * 119
                        p.fillRect(left, top, 80, 80, QColor("#507689"))
                        p.fillRect(left+110, top+12, base.width//2-220, 18, QColor("#839eb0"))
                        p.fillRect(left+110, top+50, base.width//2-306, 14, QColor("#375666"))
                if target:
                    block(target, "#78f1eb", "#146070")
                    n = 5 if i else 18
                    for j in range(n):
                        cell = (target.height if i else target.width) / n
                        rect = (QRectF(target.left+30, target.top+j*cell+27, target.width-60, cell-54)
                                if i else QRectF(target.left+j*cell+11, target.top+18, cell-22, target.height-36))
                        p.fillRect(rect, QColor("#f4d188" if j%3 == 0 else "#91e6e9"))
                p.restore()


class BadgePreview(QWidget):
    """Render the live badge at either anchor on a sample card."""
    def __init__(self):
        super().__init__()
        self.options = dict(OPTIONS)
        self.setMinimumHeight(132)
        self.setAccessibleName("候选框效果示例")
        self.row = dict(hero_name="吉格斯", tier="S", rank=1, preferred=True,
                        match="最适配", reason="持有胜率 51.31% · 189,068人次")

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillRect(self.rect(), QColor("#061726"))
            halo(p, w/2, h/2, w*.54, "#a01b5673")
            p.setPen(QPen(QColor("#285067"), 1))
            for x in range(-h, w, 42):
                p.drawLine(x, 0, x+h, h)
                p.drawLine(x, h, x+h, 0)
            p.setPen(QPen(QColor("#40616c"), 1))
            p.drawRect(0, 0, w-1, h-1)
            p.setPen(QColor("#a4c2d1"))
            p.drawText(13, 22, "位置预览")
            opt = self.options
            scale = opt["size"] / 100
            width, height = 250*scale, badge_height(self.row, opt)*scale
            x = (w-width)/2
            top = max(10, min(h-58, round(h*.5)))
            p.setBrush(QColor("#112b3b"))
            p.setPen(QPen(QColor("#977a4b"), 2))
            p.drawPolygon(poly([(w/2-132, h), (w/2-132, top+14), (w/2-118, top),
                                (w/2+118, top), (w/2+132, top+14), (w/2+132, h)]))
            p.setPen(QColor("#f2d99e"))
            p.drawText(QRectF(0, h-37, w, 30), Qt.AlignmentFlag.AlignCenter, "炼狱导管")
            for i, grade in enumerate("SABC"):
                draw_grade(p, grade, 44, h/2 - 55 + i*39, 17)
            y = (top-7 if opt["card_anchor"] == "above" else h-41) - height
            p.translate(x, max(5, y))
            # The game applies opacity to the completed window, not each stroke individually.
            dpr = self.devicePixelRatioF()
            layer = QPixmap(round(width * dpr), round(height * dpr))
            layer.setDevicePixelRatio(dpr)
            layer.fill(Qt.GlobalColor.transparent)
            with QPainter(layer) as badge:
                badge.scale(scale, scale)
                draw_badge(badge, self.row, opt)
            p.setOpacity(opt["opacity"]/100)
            p.drawPixmap(0, 0, layer)


class HotkeyEdit(QLineEdit):
    """Capture exactly one key chord, such as F6 or Ctrl+Shift+F6."""
    changed = Signal(str)

    def __init__(self, value, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumWidth(145)
        self.setPlaceholderText("按下组合键")
        self.set_hotkey(value)

    def set_hotkey(self, value):
        parsed = parse_hotkey(value)
        self._hotkey = parsed[0] if parsed else ""
        self.setText(self._hotkey)

    def value(self):
        return self._hotkey

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self._hotkey = ""
            self.clear()
            self.changed.emit("")
            event.accept()
            return
        parsed = hotkey_from_qt_event(event)
        if parsed:
            self._hotkey = parsed[0]
            self.setText(self._hotkey)
            self.changed.emit(self._hotkey)
            event.accept()
            return
        event.ignore()


class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.resize(720, 608)
        self.settings = settings
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        bg = HexBackdrop()
        outer.addWidget(bg)
        body = QVBoxLayout(bg)
        body.setContentsMargins(24, 13, 24, 15)
        body.setSpacing(10)
        head = QHBoxLayout()
        icon = label("")
        icon.setPixmap(sigil("gear", 42))
        head.addWidget(icon)
        head.addWidget(label("设置", "title"))
        head.addStretch()
        head.addWidget(label("保存后立即生效", "muted"))
        body.addLayout(head)
        self.tabs = QTabWidget()
        body.addWidget(self.tabs, 1)
        opts = read_options(settings)
        self.controls = {}
        self.hotkey_edits = {}

        general = QWidget()
        self.tabs.addTab(general, "常规")
        form = QVBoxLayout(general)
        form.setContentsMargins(0, 16, 0, 4)
        form.setSpacing(13)
        keys = QFrame()
        keys.setObjectName("inset")
        grid = QGridLayout(keys)
        grid.setContentsMargins(16, 12, 16, 14)
        grid.setVerticalSpacing(12)
        grid.setColumnStretch(0, 1)
        for i, (title, key) in enumerate((("查看记分板旁的本局速览，松开即收起", "按住 Tab"),
                                           ("打开游戏商店查看出装", "P"))):
            grid.addWidget(label(title), i, 0)
            grid.addWidget(label(key, "status"), i, 1, Qt.AlignmentFlag.AlignRight)
        form.addWidget(keys)
        row = QHBoxLayout()
        row.addWidget(label("识别速度"), 1)
        self.speed = QComboBox()
        self.speed.setAccessibleName("识别速度")
        self.speed.addItems(["节能", "均衡", "敏捷"])
        self.speed.setCurrentIndex(opts["speed"])
        self.speed.setFixedWidth(155)
        row.addWidget(self.speed)
        form.addLayout(row)
        self.auto_accept = QCheckBox("自动接受匹配对局")
        self.auto_accept.setToolTip("检测到英雄联盟的准备接受窗口后，通过客户端接口自动点击“接受”。")
        self.auto_accept.setChecked(bool(settings.get("auto_accept")))
        form.addWidget(self.auto_accept)
        self.auto = QCheckBox("启动时自动更新英雄和强化资料（每天一次，对局中暂停）")
        self.auto.setChecked(bool(settings.get("auto_update")))
        form.addWidget(self.auto)
        for k, title in (("auto_program_update", "启动时检查新版，确认后重启安装"),
                         ("tray", "关闭主窗口时收至托盘")):
            field = self.controls[k] = QCheckBox(title)
            field.setChecked(opts[k])
            form.addWidget(field)
        form.addStretch()
        row = QHBoxLayout()
        row.addWidget(label("游戏目录"))
        self.path = QLineEdit(settings.get("game_root"))
        self.path.setAccessibleName("游戏目录")
        self.path.setPlaceholderText("自动查找。找不到游戏时再选择 Game 文件夹")
        self.path.setClearButtonEnabled(True)
        row.addWidget(self.path, 1)
        row.addWidget(button("选择文件夹", self.browse))
        form.addLayout(row)
        folders = QHBoxLayout()
        folders.addStretch()
        folders.addWidget(button("打开本机数据文件夹",
                                 lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(settings.path.parent))), "link"))
        form.addLayout(folders)

        hints = QWidget()
        self.tabs.addTab(hints, "候选提示")
        layout = QVBoxLayout(hints)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(9)
        self.preview = BadgePreview()
        layout.addWidget(self.preview, 1)

        def choice(key, title):
            combo = self.controls[key] = QComboBox()
            combo.setAccessibleName(title)
            for value, caption in CHOICES[key].items():
                combo.addItem(caption, value)
            combo.setCurrentIndex(combo.findData(opts[key]))
            combo.setMinimumWidth(185)
            return combo

        anchor = QHBoxLayout()
        anchor.addWidget(label("推荐框位置"), 1)
        anchor.addWidget(choice("card_anchor", "推荐框位置"))
        layout.addLayout(anchor)
        compact = self.controls["compact"] = QCheckBox("极简模式")
        compact.setChecked(opts["compact"])
        row = QHBoxLayout()
        row.addWidget(compact)
        row.addWidget(label("普通强化只看评级与排名，五杀保留技能统计", "muted"), 1)
        row.addWidget(button("重置候选框", self.reset_display, "link"))
        layout.addLayout(row)
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(5)
        self.sliders = {}
        for i, (key, title) in enumerate((("size", "大小"), ("font", "字号"), ("opacity", "不透明度"))):
            field = self.controls[key] = QSpinBox()
            field.setAccessibleName(title)
            field.setRange(*RANGES[key])
            field.setSuffix("%")
            field.setValue(opts[key])
            field.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            field.setFixedWidth(108)
            slider = self.sliders[key] = QSlider(Qt.Orientation.Horizontal)
            slider.setAccessibleName(title)
            slider.setRange(*RANGES[key])
            slider.setValue(opts[key])
            slider.valueChanged.connect(field.setValue)
            field.valueChanged.connect(slider.setValue)
            field.valueChanged.connect(self.refresh_preview)
            grid.addWidget(label(title), i, 0)
            grid.addWidget(slider, i, 1)
            grid.addWidget(field, i, 2)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self.controls["card_anchor"].currentIndexChanged.connect(self.refresh_preview)
        compact.toggled.connect(self.refresh_preview)
        self.refresh_preview()

        overlays = QWidget()
        self.tabs.addTab(overlays, "商店与计分板")
        panels = QVBoxLayout(overlays)
        panels.setContentsMargins(0, 14, 0, 4)
        panels.setSpacing(10)
        self.layout_preview = LayoutPreview()
        panels.addWidget(self.layout_preview, 1)
        for key, caption in (("shop_align", "装备推荐位置"), ("shop_size", "装备栏大小"),
                             ("tab_side", "本局速览位置")):
            row = QHBoxLayout()
            row.addWidget(label(caption), 1)
            combo = choice(key, caption)
            combo.currentIndexChanged.connect(self.refresh_layout)
            row.addWidget(combo)
            panels.addLayout(row)
        panels.addWidget(label("装备栏会根据商店留白缩小。位置不足时只显示装备图标，仍放不下时暂时隐藏。", "note", True))
        self.refresh_layout()

        report = QWidget()
        self.tabs.addTab(report, "快捷键")
        report_layout = QVBoxLayout(report)
        report_layout.setContentsMargins(4, 18, 4, 8)
        report_layout.setSpacing(9)
        enabled = self.controls["report_enabled"] = QCheckBox("启用聊天快捷键")
        enabled.setChecked(opts["report_enabled"])
        report_layout.addWidget(enabled)
        conflicts = getattr(parent, "shortcut_conflicts", ())
        if conflicts:
            report_layout.addWidget(label("、".join(conflicts) + " 已被占用，当前不可用", "note"))
        report_layout.addWidget(label("聊天快捷键可以自定义为单键或 Ctrl/Alt/Shift 组合键。Tab 保留给对局面板。", "muted", True))
        for key, title, option in ((REPORT_KEY, "战绩简报 · 己方队聊", "report_hotkey"),
                                   (OPPONENT_KEY, "对方排名 · 所有人频道 /all", "opponent_hotkey"),
                                   (COACH_KEY, "阵容教练 · 己方队聊", "coach_hotkey")):
            row = QHBoxLayout()
            row.addWidget(label(title), 1)
            field = self.hotkey_edits[option] = HotkeyEdit(opts[option])
            field.setAccessibleName(title + "快捷键")
            row.addWidget(field)
            reset = button("恢复默认", lambda f=field, default=key: f.set_hotkey(default), "link")
            row.addWidget(reset)
            report_layout.addLayout(row)
        report_layout.addWidget(label(f"默认绑定　{REPORT_KEY}、{OPPONENT_KEY}、{COACH_KEY}", "muted"))
        report_layout.addWidget(label("选人按楼层、局内按英雄名，每人一行，显示称号、海斗胜率和 KDA。局内称号只用文字。\n"
                                      "选人按过且确认发送失败，开局提示 3 秒后补发一次。", "muted", True))
        samples = QHBoxLayout()
        samples.addWidget(label("个人战绩统计范围"))
        self.report_games = QComboBox()
        self.report_games.setAccessibleName("个人战绩统计范围")
        for value in SAMPLES:
            self.report_games.addItem(f"官方海克斯匹配近 {value} 场", value)
        self.report_games.setCurrentIndex(SAMPLES.index(opts["report_games"]))
        self.report_games.setEnabled(enabled.isChecked())
        enabled.toggled.connect(self.report_games.setEnabled)
        samples.addWidget(self.report_games)
        samples.addStretch()
        report_layout.addLayout(samples)
        report_layout.addWidget(label("按海斗综合分排名，分数不全时先比胜率，再比 KDA。少于两人有战绩时不分档。", "muted", True))
        report_layout.addWidget(label("仅限局内手动发送。按实际人数逐行发送，含称号、英雄名、海斗胜率和 KDA。战绩不全时不发。", "muted", True))
        report_layout.addWidget(label("每按一次发一条。选人时建议补位和备选英雄，局内提示技能配合、进场时机和应对方法。", "muted", True))
        report_layout.addWidget(label("局内请先关闭聊天框，保持游戏在前台", "status"))
        report_layout.addWidget(label("五行约 6 秒，教练约 1 秒。临时使用剪贴板，请勿打字或复制。"
                                      "按 Esc 停止，已发消息无法撤回。", "muted", True))
        report_layout.addStretch()
        actions = QHBoxLayout()
        actions.addStretch()
        self.cancel = button("取消", self.reject)
        self.save = button("保存设置", self.accept, "primary")
        self.save.setDefault(True)
        for btn in (self.cancel, self.save):
            btn.setFixedWidth(106)
            actions.addWidget(btn)
        body.addLayout(actions)
        dark_caption(self)

    def reset_display(self):
        for key in self.sliders:
            self.controls[key].setValue(OPTIONS[key])
        self.controls["compact"].setChecked(OPTIONS["compact"])
        anchor = self.controls["card_anchor"]
        anchor.setCurrentIndex(anchor.findData(OPTIONS["card_anchor"]))

    def refresh_layout(self):
        self.layout_preview.options = {k: self.controls[k].currentData() for k in CHOICES}
        self.layout_preview.update()

    def refresh_preview(self):
        self.preview.options = {k: self.controls[k].value() for k in self.sliders}
        self.preview.options["compact"] = self.controls["compact"].isChecked()
        self.preview.options["card_anchor"] = self.controls["card_anchor"].currentData()
        self.preview.update()

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "选择包含 League of Legends.exe 的 Game 文件夹", self.path.text())
        if path:
            self.path.setText(path)

    def accept(self):
        path = self.path.text().strip()
        if path and not (Path(path) / "League of Legends.exe").is_file():
            QMessageBox.warning(self, "目录不正确", "请选择包含 League of Legends.exe 的 Game 文件夹。")
            return
        opts = {k: w.currentData() if isinstance(w, QComboBox) else
                w.value() if isinstance(w, QSpinBox) else w.isChecked() for k, w in self.controls.items()}
        opts["speed"] = self.speed.currentIndex()
        opts["report_games"] = self.report_games.currentData()
        hotkeys = {key: field.value() for key, field in self.hotkey_edits.items()}
        if any(not parse_hotkey(value) for value in hotkeys.values()):
            QMessageBox.warning(self, "快捷键无效", "请为三个功能分别录入一个单键或组合键。")
            return
        if len(set(hotkeys.values())) != len(hotkeys):
            QMessageBox.warning(self, "快捷键重复", "三个功能不能使用相同的快捷键。")
            return
        if any(value in _HOTKEY_RESERVED for value in hotkeys.values()):
            QMessageBox.warning(self, "快捷键冲突", "Tab 保留给对局面板，P 保留给游戏商店，请选择其他按键。")
            return
        opts.update(hotkeys)
        try:
            atomic_json(self.settings.path.with_name("display.json"), opts)
            self.settings.set("auto_update", self.auto.isChecked())
            self.settings.set("auto_accept", self.auto_accept.isChecked())
            self.settings.set("game_root", path)
        except OSError:
            QMessageBox.warning(self, "保存失败", "请检查本地数据目录写入权限。")
            return
        super().accept()


class MainWindow(QMainWindow):
    hero_changed = Signal(object)
    pause_requested = Signal()
    update_requested = Signal()
    program_update_requested = Signal()
    settings_changed = Signal()
    manual_mode_changed = Signal(bool)
    closing = Signal()

    def __init__(self, store, settings):
        super().__init__()
        self.store, self.settings = store, settings
        self.options = read_options(settings)
        self.tray = None
        self.quitting = False
        self.hero_id = None
        self.setWindowTitle(APP_TITLE)
        area = self.screen().availableGeometry()
        self.setMinimumSize(900, 570)
        self.resize(min(1120, area.width()-20), min(760, area.height()-46))
        root = HexBackdrop()
        self.setCentralWidget(root)
        shell = QHBoxLayout(root)
        shell.setContentsMargins(0,0,0,0)
        shell.setSpacing(0)

        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(187)
        side = QVBoxLayout(rail)
        side.setContentsMargins(0,14,1,11)
        side.setSpacing(4)
        brand = QHBoxLayout()
        brand.setContentsMargins(12,2,0,12)
        brand.setSpacing(7)
        mark = label("")
        mark.setPixmap(sigil("logo", 47))
        brand.addWidget(mark)
        text = QVBoxLayout()
        text.setSpacing(1)
        name = label("海克斯助手")
        name.setStyleSheet("color:#f5d8a0;font-weight:700;font-size:19px;letter-spacing:1px")
        text.addWidget(name)
        text.addWidget(label("纯净版  v" + __version__, "note"))
        brand.addLayout(text)
        brand.addStretch()
        side.addLayout(brand)
        nav = QVBoxLayout()
        nav.setSpacing(2)
        side.addLayout(nav)
        side.addStretch(1)
        self.program_status = label("", "note", True)
        self.program_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.program_status.hide()
        side.addWidget(self.program_status)
        self.program_update_button = button("", self.program_update_requested.emit, "updateBadge", "help", 18)
        self.program_update_button.setFixedHeight(34)
        self.program_update_button.setToolTip("新版已下载并校验，点击后立即更新助手")
        self.program_update_button.hide()
        side.addWidget(self.program_update_button)
        self.maintenance = button("  帮助与助手更新", None, "nav", "help", 23)
        self.maintenance.setToolTip("查看使用说明、解决常见问题或更新助手")
        settings_btn = button("  设置", self.show_settings,"nav","gear",23)
        for btn in (self.maintenance, settings_btn):
            btn.setFixedHeight(38)
            side.addWidget(btn)
        shell.addWidget(rail)

        main = QVBoxLayout()
        main.setContentsMargins(0,0,0,0)
        main.setSpacing(0)
        shell.addLayout(main,1)
        bar = QFrame()
        bar.setObjectName("bar")
        head = QHBoxLayout(bar)
        head.setContentsMargins(21,15,21,15)
        head.setSpacing(11)
        self.hero = HeroPicker(store)
        self.hero.currentIndexChanged.connect(lambda _: self.hero_changed.emit(self.hero.currentData()))
        self.hero.activated.connect(self.hero_activated)
        head.addWidget(self.hero, 4)
        self.status = label("正在连接英雄联盟…", "status", True)
        self.status_detail = label("", "muted", True)
        self.status_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.status_detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head.addWidget(self.status,5)
        self.pause = button("暂停识别", lambda: self.pause_requested.emit())
        head.addWidget(self.pause)
        self.update_button = button("更新胜率数据", lambda: self.update_requested.emit(),"primary")
        self.update_button.setFixedWidth(112)
        self.update_button.setToolTip("更新腾讯 101 资料。专项统计、下轮品质概率和强化联动随助手版本更新。")
        head.addWidget(self.update_button)
        main.addWidget(bar)

        body = QVBoxLayout()
        body.setContentsMargins(21,12,21,11)
        body.setSpacing(9)
        main.addLayout(body,1)
        self.status_detail.hide()
        body.addWidget(self.status_detail)
        self.squad = QFrame()
        self.squad.setObjectName("inset")
        squad = QHBoxLayout(self.squad)
        squad.setContentsMargins(12,7,12,7)
        squad.setSpacing(11)
        self.portrait = label("")
        self.portrait.setFixedSize(42,42)
        self.portrait.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.portrait.setStyleSheet("border:1px solid #af925d")
        self.hero_name = label("", "heroName")
        self.hero_stats = label("", "muted", True)
        self.hero_meta = label("", "note")
        for obj in (self.portrait, self.hero_name, self.hero_stats, self.hero_meta):
            squad.addWidget(obj, int(obj is self.hero_stats))
        self.home_link = button("返回首页", self.go_home, "link")
        squad.addWidget(self.home_link)
        self.squad.hide()
        body.addWidget(self.squad)
        self.team = label("", "muted", True)
        self.shop = label("", "muted", True)
        self.team.setTextFormat(Qt.TextFormat.PlainText)
        self.shop.setTextFormat(Qt.TextFormat.PlainText)
        self.game_info = QFrame()
        info = QHBoxLayout(self.game_info)
        info.setContentsMargins(0,0,0,0)
        info.addWidget(self.team,1)
        info.addWidget(self.shop,1)
        self.game_info.hide()
        body.addWidget(self.game_info)
        self.tabs = Pages(nav)
        self.start = QStackedWidget()
        self.lobby = Lobby(store)
        self.lobby.choose.connect(self.select_tile)
        self.lobby.navigate.connect(self.tabs.go)
        self.lobby.open_card.connect(self.select_augment)
        self.details = QTextBrowser()
        self.details.setOpenExternalLinks(False)
        self.details.setHtml(hero_html(store, None, pure_mode=True))
        self.start.addWidget(self.lobby)
        self.start.addWidget(self.details)
        self.tabs.addTab(self.start, DETAIL_TITLE)
        ratings = QWidget()
        rating_layout = QVBoxLayout(ratings)
        rating_layout.setContentsMargins(0, 0, 0, 0)
        self.top_picks = TopAugments(store)
        rating_layout.addWidget(self.top_picks)
        self.augments = QTableWidget(0, 5)
        self.augments.setHorizontalHeaderLabels(["强化", "官方评级", "排名", "选取率", "榜单推荐"])
        # Size columns once per batch. Live ResizeToContents rescans the entire
        # visible table for every inserted cell and stalls the update button.
        self.augments.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.augments.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.augments.verticalHeader().hide()
        self.augments.setShowGrid(False)
        self.augments.setIconSize(QSize(30,30))
        self.augments.verticalHeader().setDefaultSectionSize(43)
        self.augments.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.augments.setAlternatingRowColors(True)
        self.augments.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        rating_layout.addWidget(self.augments)
        self.rating_tab = self.tabs.addTab(ratings, "强化评级")
        self.tabs.setTabVisible(self.rating_tab, False)
        self.statistics = StatsPage(store)
        self.tabs.addTab(self.statistics, "专项统计")
        self.leaderboard = AugmentLeaderboard(store)
        self.leaderboard.populate()
        self.tabs.addTab(self.leaderboard, "海克斯榜")
        self.data_info = QTextBrowser()
        self.tabs.addTab(self.data_info, "数据说明")
        body.addWidget(self.tabs, 1)
        self.tabs.currentChanged.connect(self.page_changed)
        self.recovery = QFrame()
        help_row = QHBoxLayout(self.recovery)
        help_row.setContentsMargins(0, 0, 0, 0)
        help_row.addWidget(label("无法自动识别时，可在顶部搜索英雄查看资料。", "muted", True), 1)
        self.recovery.hide()
        body.addWidget(self.recovery)
        self.download = label("腾讯 101 日期  " + data_date(store.metadata("augment_rank")), "download", True)
        self.download.setTextFormat(Qt.TextFormat.PlainText)
        self.download.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.progress_bar = QProgressBar()
        self.progress_bar.setAccessibleName("数据更新进度")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedSize(115,5)
        self.progress_bar.hide()
        foot = QFrame()
        foot.setObjectName("foot")
        bottom = QHBoxLayout(foot)
        bottom.setContentsMargins(21,6,17,6)
        self.footer = label("", "note", True)
        self.footer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.footer.setTextFormat(Qt.TextFormat.PlainText)
        self.footer.hide()
        self.notice_timer = QTimer(self)
        self.notice_timer.setSingleShot(True)
        self.notice_timer.timeout.connect(self.footer.hide)
        bottom.addWidget(self.download, 1)
        bottom.addWidget(self.footer, 1)
        bottom.addWidget(self.progress_bar)
        self.manual_link = button("没认出英雄？",lambda: self.tabs.go("数据说明"),"link")
        self.manual_link.setToolTip("查看手动识别方法")
        bottom.addWidget(self.manual_link)
        self.to_tray = button("收至托盘",self.minimize_to_tray,"quiet")
        # A visible parentless button becomes a short-lived native window.
        bottom.addWidget(self.to_tray)
        self.to_tray.setVisible(QSystemTrayIcon.isSystemTrayAvailable())
        main.addWidget(foot)
        self.refresh_data_info()
        dark_caption(self)
        self.tabs.controls[DETAIL_TITLE].setFocus()

    def hero_activated(self, _index):
        if self.tabs.currentWidget() is not self.statistics:
            self.tabs.setCurrentIndex(0)

    def go_home(self):
        self.hero_changed.emit(None)
        self.tabs.setCurrentIndex(0)

    def select_tile(self, hid):
        if hid and self.hero.findData(hid) > 0:
            self.hero_changed.emit(hid)
            self.tabs.setCurrentIndex(0)

    def select_augment(self, aid):
        companion = getattr(getattr(self, "controller", None), "companion", None)
        if companion and aid in companion.cards:
            self.tabs.go("图鉴")
            companion.find.setCurrentText(companion.cards[aid]["name"])
        else:
            self.tabs.setCurrentWidget(self.leaderboard)

    def page_changed(self):
        self.recovery.setVisible(self.tabs.currentWidget() is self.data_info)
        self.squad.setVisible(bool(self.hero_id) and self.tabs.tabText(self.tabs.currentIndex()) in
                              (DETAIL_TITLE,"强化评级","本局","海克斯榜","专项统计"))

    def show_notice(self, message):
        self.footer.setText(message)
        self.footer.show()
        self.notice_timer.start(8000)

    def game_status(self, text, detail, running, attention):
        self.status.setText(text)
        self.status.setToolTip(detail)
        self.manual_link.setVisible(not running or not self.hero_id)
        self.status_detail.setText(detail)
        self.status_detail.setVisible(attention)
        self.game_info.setVisible(running)
        self.home_link.setVisible(not running)

    def update_status(self, phase, text, percent_done=None):
        busy = phase in ("checking", "working")
        caption = {"checking": "正在检查…", "working": "更新中…" if percent_done is None else f"更新中 {percent_done}%",
                   "queued": "已排队", "error": "重试更新", "offline": "离线模式"}.get(phase, "更新胜率数据")
        self.update_button.setText(caption)
        self.update_button.setEnabled(not busy and phase not in ("queued", "offline"))
        if self.download.property("phase") != phase:
            self.download.setProperty("phase", phase)
            self.download.style().unpolish(self.download)
            self.download.style().polish(self.download)
        self.download.setText(text)
        if busy:
            self.progress_bar.setRange(0, 0 if percent_done is None else 100)
            if percent_done is not None:
                self.progress_bar.setValue(percent_done)
        self.progress_bar.setVisible(busy)

    def show_program_update(self, number):
        """Show a compact, high-visibility action after a setup is verified."""
        self.program_update_button.setText(f"立即更新  v{number}")
        self.program_update_button.setToolTip(f"新版 v{number} 已下载并校验，点击后立即更新助手")
        self.program_update_button.show()

    def hide_program_update(self):
        self.program_update_button.hide()

    def set_hero(self, hero_id):
        self.hero_id = hero_id
        self.hero.sync(hero_id)
        self.statistics.set_hero(hero_id)
        h = self.store.heroes().get(hero_id, {})
        rank = self.store.hero_rank().get(hero_id, {})
        self.hero_name.setText(h.get("name", "英雄资料待更新" if hero_id else "等待选择英雄"))
        self.hero_stats.setText(f'胜率  {percent(rank.get("win"))}　   排名  {rank.get("rank") or "—"}　   选取率  {percent(rank.get("pick"))}')
        rank_meta = self.store.metadata("hero_rank")
        self.hero_meta.setText("数据较旧" if stale(rank_meta) else "英雄总榜")
        self.hero_meta.setToolTip(data_date(rank_meta))
        self.start.setCurrentWidget(self.details if hero_id else self.lobby)
        self.page_changed()
        self.portrait.clear()
        path = self.store.icon_path(h.get("icon", ""))
        if path:
            self.portrait.setPixmap(QPixmap(str(path)).scaled(40, 40, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        self.details.setHtml(hero_html(self.store, hero_id, show_portrait=False, pure_mode=True))
        self.populate_augments()
        self.refresh_data_info()

    def reload_heroes(self):
        self.leaderboard.populate()
        self.lobby.populate()
        self.hero.reload(self.hero_id)

    def populate_augments(self):
        self.leaderboard.hero_id = self.hero_id
        self.leaderboard.viewport().update()
        known = bool(self.hero_id and self.hero_id in self.store.heroes())
        self.tabs.setTabVisible(self.rating_tab, known)
        dictionary = self.store.augments()
        if not known:
            self.top_picks.populate([], dictionary)
            self.augments.setRowCount(0)
            return
        detail = self.store.hero_detail(self.hero_id)
        top, suited = hero_matches(self.store, self.hero_id, detail, self.store.augment_rank())
        self.top_picks.populate(top, dictionary)
        records = detail.get("augments", [])
        records.sort(key=lambda r: (r.get("overall_rank") is None, r.get("overall_rank") or 9999, r.get("rarity") or "", r.get("rank") or 9999))
        self.augments.setRowCount(len(records))
        for i, row in enumerate(records):
            overall = row.get("overall_rank") is not None
            rank = row.get("overall_rank") if overall else row.get("rank")
            grade = row.get("overall_tier") if overall else row.get("tier")
            scope = "" if overall else "（同稀有度）"
            values = [dictionary.get(row["id"], {}).get("name", f'强化 {row["id"]}'), grade or "暂无官方数据",
                      f'{rank}{scope}' if rank else "—", percent(row.get("pick")), match_label(row["id"], top, suited)]
            for j, value in enumerate(values):
                item = QTableWidgetItem(value)
                if j:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                else:
                    item.setToolTip(value)
                    icon = self.store.icon_path(dictionary.get(row["id"], {}).get("icon", ""))
                    if icon:
                        item.setIcon(QIcon(str(icon)))
                if j == 4 and value:
                    item.setForeground(QColor("#f3cf88" if value != "最适配" else "#91d5e8"))
                if j == 1 and value[:1] in TIER_COLORS:
                    item.setForeground(tier_color(value))
                    font = self.augments.font()
                    font.setBold(True)
                    item.setFont(font)
                self.augments.setItem(i, j, item)
        for column in (1, 2, 3, 4):
            self.augments.resizeColumnToContents(column)

    def refresh_data_info(self):
        m = stats_metadata()
        label = (f"AramHex · 常规 {m['patch']} · 第 {m['seq']} 期 · 截至 {m['stat_date']}"
                 if m else "AramHex 专项统计未载入，请重新安装助手")
        parts = ['<h2 style="color:#efd196">强化数据怎么看？</h2>',
                 '<p><b style="color:#ff465d">S</b>　<b style="color:#ffca54">A</b>　'
                 '<b style="color:#36eea4">B</b>　<b style="color:#c4d8ef">C</b>　'
                 '评级和排名来自腾讯 101 当前英雄榜。标有“同稀有度”时，只和同品质强化比较。海克斯榜展示全英雄数据。</p>',
                 '<p>“英雄前三”来自该英雄综合榜。“最适配”表示这位英雄进入该强化的推荐英雄前五，两个条件都满足时标为“双榜优选”。</p>',
                 '<h3 style="color:#efd196">专项统计 · 先选英雄，再选项目</h3>',
                 '<p>英雄 × 强化的胜负只统计该英雄结算时持有这张卡的对局。同一局重复持有只算一次。少于 3,000 人次标小样本。'
                 '没有数据时显示暂无记录，选取率与持有胜率分开计算。这些数据无法说明哪一轮拿它更好。</p>',
                 '<p>五杀摇滚展示 Q、W、E 对应的强化记录，R 单独展示。普通技能加点、开局强化和 18 级强化请分开看，样本没有分轮。</p>',
                 '<p>确认拿到「命运之武器」后，首件传说装备提示会显示 8 秒。按 P 打开商店，上方保留本英雄的常规出装，左侧同时列出有记录的全部首件选项。'
                 '仅出现在候选中或本英雄没有样本时，不推荐首件。如未识别，可在「本局强化」补记。助手不会改写游戏配装。</p>',
                 '<p style="color:#efd196">' + escape(label) + '</p>',
                 '<p>“更新胜率数据”刷新腾讯 101 资料。专项统计随助手版本提供。资料由 czgreat 发布，按 CC BY-NC 4.0 许可摘编，'
                 '保留原始场次和胜场，计算负场与胜率。仅供非商业使用。<br>'
                 '<a style="color:#73dbe5" href="https://github.com/czgreat/aramhex-data/tree/data-v27">查看原始数据与口径</a>'
                 '　<a style="color:#73dbe5" href="https://creativecommons.org/licenses/by-nc/4.0/">许可说明</a></p>',
                 '<h3 style="color:#efd196">按住 Tab · 本局速览</h3>'
                 '<p>英雄优选来自腾讯 101。下轮品质参考 '
                 '<a style="color:#73dbe5" href="https://aramkit.cn/zh-CN/augment-rarity">ARAMKit 16.24</a>'
                 '（2026-12-15），根据已经发过的普通强化品质估算。记录不完整时不猜测。</p>'
                 '<p>卡莎选择「虚幻武器」和「小蜜蜂！！！」的双选胜率仅适用该组合，详见'
                 '<a style="color:#73dbe5" href="https://aramkit.cn/zh-CN/champions/kaisa">卡莎资料</a>。'
                 '标有「效果推断」的搭配只解释机制。</p>']
        self.data_info.setOpenExternalLinks(True)
        keys = [("英雄榜", "hero_rank"), ("海克斯榜", "augment_rank")]
        if self.hero_id:
            keys.append(("当前英雄", "hero_" + self.hero_id))
        dates = [name+" "+escape(str(self.store.metadata(key).get("stat_date") or "暂无")) for name,key in keys]
        parts.append('<p style="color:#9bb7c6">腾讯 101　' + "　".join(dates) + '</p>')
        self.data_info.setHtml("".join(parts))

    def show_settings(self):
        if SettingsDialog(self.settings, self).exec():
            self.options = read_options(self.settings)
            self.settings_changed.emit()

    def setup_tray(self, controller):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(QApplication.windowIcon(), self)
        self.tray.setToolTip(f"海克斯助手 · 纯净版 {__version__}")
        menu = QMenu(self)
        menu.addAction("打开助手", self.restore_window)
        menu.addAction("暂停 / 继续识别", controller.toggle_pause)
        menu.addAction("隐藏 / 恢复局内提示", controller.toggle_overlays)
        menu.addSeparator()
        menu.addAction("退出助手", self.quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.restore_window() if reason in (
            QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        self.tray.show()

    def minimize_to_tray(self):
        if self.tray and self.tray.isVisible() and QSystemTrayIcon.isSystemTrayAvailable():
            self.hide()

    def restore_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_app(self):
        self.quitting = True
        QApplication.instance().quit()

    def closeEvent(self, event):
        if not self.quitting and self.options["tray"] and self.tray and QSystemTrayIcon.isSystemTrayAvailable():
            event.ignore()
            self.minimize_to_tray()
            return
        self.closing.emit()
        event.accept()


class DetailOverlay(QWidget):
    def __init__(self):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                 Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.resize(580, 680)
        self.setWindowTitle(f"海克斯助手 · {DETAIL_TITLE}")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        frame = QVBoxLayout(self)
        frame.setContentsMargins(0, 0, 0, 0)
        surface = HexBackdrop()
        frame.addWidget(surface)
        box = QVBoxLayout(surface)
        box.setContentsMargins(9, 8, 9, 9)
        head = QHBoxLayout()
        mark = label("")
        mark.setPixmap(sigil("logo", 34))
        head.addWidget(mark)
        head.addWidget(label("本局攻略", "heroName"))
        head.addStretch()
        close = QPushButton("收起")
        close.clicked.connect(self.hide)
        head.addWidget(close)
        box.addLayout(head)
        self.browser = QTextBrowser()
        box.addWidget(self.browser)

    def sync_capture_mask(self):
        from .vision import window as win
        hwnd = int(self.winId())
        rect = win.window_rect(hwnd)
        win.set_drawn("details", [rect] if rect and self.isVisible() else [])

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_capture_mask()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.sync_capture_mask()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync_capture_mask()

    def hideEvent(self, event):
        from .vision import window as win
        win.set_drawn("details", [])
        super().hideEvent(event)


class CardOverlay(PassiveOverlay):
    """Small click-through badge placed above the recognized card title."""
    def __init__(self, index):
        super().__init__(f"card-{index}", f"强化 {index + 1}")
        self.index, self.row = index, {}
        self.options = dict(OPTIONS)

    def present(self, row, box, game_rect):
        from .vision import window as win
        content_changed = self.row != row
        self.row = dict(row)
        # Leave a gap between columns even at the largest preset on a small screen.
        scale = min(max(.8, game_rect.height / 1080) * self.options["size"] / 100,
                    game_rect.height * .33 / 250, game_rect.width / 765)
        pw = int(250 * scale)
        ph = int(badge_height(row, self.options) * scale)
        cx = (box[0] + box[2]) / 2
        x = max(game_rect.left, min(game_rect.right - pw, int(cx - pw / 2)))
        # OCR gives us the title, not the card's outer frame.
        lift = .235 * game_rect.height if self.options["card_anchor"] == "above" else 0
        y = max(game_rect.top + 8, min(game_rect.bottom - ph, int(box[1] - ph - 8 * scale - lift)))
        self._place(win.Rect(x, y, pw, ph), content_changed)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.scale(self.width() / 250, self.height() / badge_height(self.row, self.options))
            draw_badge(p, self.row, self.options)


def badge_height(row, options):
    compact = "skill_rate" in row if row.get("skill_key") else bool(row.get("tier"))
    return 54 if options["compact"] and compact else 82


def draw_badge(p, row, options):
    """Use identical card layout, text and colors in the game and settings."""
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    h = badge_height(row, options)
    compact = h == 54
    tier, title, detail = pick_text(row)
    preferred = bool(tier and row.get("preferred"))
    highlight = "#6ceaf1"
    panel = QLinearGradient(0, 0, 245, h)
    panel.setColorAt(0, QColor("#fc15374a" if preferred else "#fc112c40"))
    panel.setColorAt(.54, QColor("#fc071625"))
    panel.setColorAt(1, QColor("#fc103649" if preferred else "#fc0c2130"))
    p.setBrush(panel)
    p.setPen(QPen(QColor(highlight if preferred else "#547285"), 2 if preferred else 1))
    p.drawPolygon(poly([(1, 11), (11, 1), (249, 1), (249, h-11), (239, h-1), (1, h-1)]))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#edce8b"), 2))
    p.drawPolyline(poly([(1, 22), (1, 11), (11, 1), (32, 1)]))
    p.drawPolyline(poly([(218, h-1), (239, h-1), (249, h-11), (249, h-22)]))

    def draw(text, x, y, w, height, size, color, *, bold=False, center=False, fit=False):
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(round(size * options["font"] / 100))
        font.setBold(bold)
        p.setFont(font)
        while fit and font.pixelSize() > 11 and p.fontMetrics().horizontalAdvance(text) > w:
            font.setPixelSize(font.pixelSize()-1)
            p.setFont(font)
        p.setPen(QColor(color))
        flags = Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignHCenter if center else Qt.AlignmentFlag.AlignLeft)
        p.drawText(x, y, w, height, flags, p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, w))

    if not tier:
        draw(title, 10, 9 if detail else 0, 230, 36 if detail else h, 16, "#e1edf4", bold=True, center=True, fit=True)
        if detail:
            draw(detail, 10, 41, 230, 30, 13, "#acd0e2", center=True, fit=True)
        return
    skill = row.get("skill_key")
    grade = QColor(highlight if preferred else "#e6d9b5") if skill else tier_color(tier)
    reroll = bool(row.get("reroll")) and not preferred
    x, y, r = (30, 27, 22) if compact else (40, 29, 23) if preferred or reroll else (40, 41, 30)
    if skill:
        fill = QColor(grade)
        fill.setAlpha(38)
        p.setPen(QPen(grade, 1.3))
        p.setBrush(fill)
        p.drawPolygon(poly([(x-r, y), (x-r*.54, y-r*.9), (x+r*.54, y-r*.9),
                            (x+r, y), (x+r*.54, y+r*.9), (x-r*.54, y+r*.9)]))
        draw(tier, x-r, y-r-1, r*2, 2*r, 24 if compact else 29, grade, bold=True, center=True, fit=True)
    else:
        draw_grade(p, tier, x, y, r)
    if skill and "skill_rate" in row:
        # All four keys share the same badge style. Colour only flags a small
        # sample; never rank the keys or replace a missing rate with a pick rate.
        small = (row.get("holder_stats") or {}).get("low_sample")
        rate = row["skill_rate"]
        color = "#ffd180" if small else highlight
        if not compact:
            draw(title, 80, 3, 160, 22, 15, "#f2f6fc", bold=True, fit=True)
        if not rate:
            draw(detail, 60 if compact else 80, 0 if compact else 28, 160, 54 if compact else 42,
                 16, "#bed6e1", bold=True, fit=True)
            return
        if compact:
            draw("持有胜率", 59, 4 if small else 0, 62, 23 if small else h, 14,
                 "#dceaf3", center=True, fit=True)
            draw(rate, 127, 0, 114, h, 24, color, bold=True, center=True, fit=True)
            if small:
                draw("小样本", 59, 26, 62, 22, 13, color, bold=True, center=True, fit=True)
        else:
            draw("持有胜率", 80, 26, 59, 31, 14, "#dceaf3", fit=True)
            draw(rate, 144, 24, 97, 33, 24, color, bold=True, fit=True)
            draw(row["skill_sample"], 80, 56, 160, 22, 13, color if small else "#a2c8dd", fit=True)
        return
    match = "" if row.get("reroll") or row.get("caution") else row.get("match", "")
    if compact:
        tag = "首选" if preferred else "可重随" if row.get("reroll") else match
        draw(detail, 59, 0, 122, h, 14, "#f2f6fa", bold=True, fit=True)
        draw(tag, 181, 0, 60, h, 13, highlight if preferred else "#edc583", bold=True, center=True, fit=True)
        return
    if preferred or reroll:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(highlight if preferred else "#efb478"))
        p.drawPolygon(poly([(5, 64), (11, 53), (69, 53), (75, 64), (69, 75), (11, 75)]))
        draw("本轮首选" if preferred else "可重随", 10, 53, 60, 22, 12, "#072431", bold=True, center=True, fit=True)
    if skill:
        draw(title, 80, 10, 159, 30, 15, "#bed6e1", bold=True, fit=True)
        draw(detail, 80, 39, 159, 30, 16, highlight if preferred else "#f2f6fc", bold=True, fit=True)
        return
    old = stale({"stat_date": row.get("stat_date")})
    tag = "数据较旧" if old else "图标匹配" if row.get("icon") else match
    if tag:
        color = QColor("#82def0" if tag == "最适配" else "#f3cf88")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color.red(), color.green(), color.blue(), 30))
        p.drawRoundedRect(QRectF(173, 9, 65, 22), 3, 3)
        draw(tag, 173, 9, 65, 22, 13, color, bold=True, center=True, fit=True)
    draw(title, 80, 7, 90 if tag else 157, 26, 14, "#c9dfea", bold=True, fit=True)
    note = row.get("reason") or row.get("note", "")
    draw(detail, 80, 30 if note else 37, 161, 27, 16, "#f8f5ea", bold=True, fit=True)
    if note:
        draw(note, 80, 56, 157, 20, 12, "#edbd87" if old or row.get("reroll") or row.get("caution") else "#99cfdf", fit=True)


class ReportNotice(QLabel):
    """Short private feedback about a player's F6 action, never a second chat message."""
    def __init__(self):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setWindowTitle("海克斯助手 · 简报提示")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet("background:#091c2b;color:#f2dfac;border:1px solid #8e7544;"
                           "padding:6px 14px;font-size:14px;font-weight:bold;")
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.hide)

    def present(self, text, hwnd, duration=3000):
        from .vision import window as win
        rect = win.client_rect(hwnd)
        if not rect or win.foreground_window() != hwnd:
            self.hide()
            return
        self.setText(text)
        self.adjustSize()
        scale = self.devicePixelRatioF()
        w, h = round(self.width()*scale), round(self.height()*scale)
        target = win.Rect(rect.left + (rect.width-w)//2, rect.top + round(rect.height*.155), w, h)
        win.set_window_rect(int(self.winId()), target)
        self.show()
        win.place_guide(int(self.winId()), target)
        self.timeout.start(duration)


class HotkeyFilter(QAbstractNativeEventFilter):
    """Register one configurable key chord. Tab stays with the game."""
    def __init__(self, callback, ident=0x484B, modifiers=0, *, poll_fallback=False,
                 binding=REPORT_KEY, shortcut=None):
        super().__init__()
        self.callback = callback
        self.registered = False
        self.ident = ident
        self.modifiers = modifiers
        self.poll_fallback = poll_fallback
        self._armed_at = None
        self._tab_held = False
        self.binding = binding
        self.shortcut = shortcut or binding
        parsed = parse_hotkey(self.shortcut) or parse_hotkey(binding)
        self.shortcut, self.modifiers, self.vk = parsed
        if shortcut is None and modifiers:
            self.modifiers = modifiers
        self.held = False
        # A main-key press that started with the wrong modifier state must not
        # become a valid press when the modifier is released while the key is
        # still held.  Keep this latch until the main key is released.
        self._invalid_press = False
        self.last_press = float("-inf")

    def configure(self, shortcut):
        parsed = parse_hotkey(shortcut)
        if not parsed:
            return False
        self.unregister()
        self.shortcut, self.modifiers, self.vk = parsed
        return True

    def register(self, key):
        self.unregister()
        if sys.platform != "win32" or key != self.binding:
            return False
        self.registered = bool(ctypes.windll.user32.RegisterHotKey(None, self.ident,
                                                                    0x4000 | self.modifiers, self.vk))
        if self.registered and self.poll_fallback:
            self._armed_at = self._tick()
            self._tab_held = self._down(0x09)
            self.held = self._down(self.vk) and self._modifiers_down()
        return self.registered

    def unregister(self):
        if self.registered:
            ctypes.windll.user32.UnregisterHotKey(None, self.ident)
        self.registered = False
        self.held = False
        self._invalid_press = False
        self._armed_at = None
        self._tab_held = False

    @staticmethod
    def _tick():
        # MSG.time uses the same wrapping millisecond clock as GetTickCount.
        return ctypes.windll.kernel32.GetTickCount() & 0xffffffff

    @staticmethod
    def _down(vk):
        return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)

    def _tab_blocks_report(self):
        # A tap may start and end between two polls. Discard WM_HOTKEY
        # from that interval, even if it arrives after the scoreboard closes.
        tab = self._down(0x09)
        was_down, self._tab_held = self._tab_held, tab
        if tab or was_down:
            self._armed_at = self._tick()
            self.held = self._down(self.vk) and self._modifiers_down()
            return True
        return False

    def poll_guide(self):
        """Recover a missing WM_HOTKEY only for registered, opted-in bindings."""
        if not self.registered or not self.poll_fallback or self._tab_blocks_report():
            return
        main_down = self._down(self.vk)
        valid = main_down and self._modifiers_down()
        if main_down and not valid and self._unexpected_modifier_down():
            self._invalid_press = True
        elif not main_down:
            self._invalid_press = False
        down = valid and not self._invalid_press
        if self.held and not down:
            # A late message for this press must not send another team report.
            self._armed_at = self._tick()
        pressed, self.held = down and not self.held, down
        if pressed and not self._invalid_press:
            self._fire()

    def _modifiers_down(self):
        required = {0x10: bool(self.modifiers & 0x0004),
                    0x11: bool(self.modifiers & 0x0002),
                    0x12: bool(self.modifiers & 0x0001)}
        if any(self._down(vk) != needed for vk, needed in required.items()):
            return False
        return not any(self._down(vk) for vk in (0x5B, 0x5C))

    def _unexpected_modifier_down(self):
        """Whether a chord has an extra modifier that cannot become valid."""
        required = {0x10: bool(self.modifiers & 0x0004),
                    0x11: bool(self.modifiers & 0x0002),
                    0x12: bool(self.modifiers & 0x0001),
                    0x5B: False, 0x5C: False}
        return any(self._down(vk) and not needed for vk, needed in required.items())

    def _fire(self):
        if self.poll_fallback:
            now = time.monotonic()
            if now - self.last_press < .16:
                return
            self.last_press = now
        self.callback()

    def nativeEventFilter(self, event_type, message):
        from ctypes import wintypes
        msg = wintypes.MSG.from_address(int(message))
        if (self.registered and msg.message == 0x312 and msg.wParam == self.ident
                and (msg.lParam >> 16) & 0xffff == self.vk and msg.lParam & 0xf == self.modifiers):
            if self.poll_fallback and self._tab_blocks_report():
                return True, 0
            if self.poll_fallback and msg.time and self._armed_at is not None:
                # Ignore a queued press from before the last release or focus change.
                if not 0 < ((msg.time - self._armed_at) & 0xffffffff) < 0x80000000:
                    return True, 0
                self._armed_at = msg.time
            if not self.poll_fallback or not self.held:
                if self.poll_fallback:
                    self.held = self._down(self.vk)
                self._fire()
            return True, 0
        return False, 0
