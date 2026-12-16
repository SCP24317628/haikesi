"""Qt desktop UI. Tencent rankings and AramHex historical results are kept separate."""
from __future__ import annotations

import ctypes
import sys
import time
from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QTimer, QAbstractNativeEventFilter, QRectF, QSize, QUrl
from PySide6.QtGui import QIcon, QPixmap, QFont, QColor, QPainter, QPen, QLinearGradient, QDesktopServices
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QFrame, QLabel,
    QPushButton, QVBoxLayout, QHBoxLayout, QComboBox, QTabWidget, QTextBrowser,
    QTableWidget, QTableWidgetItem, QHeaderView, QDialog, QCheckBox,
    QLineEdit, QFileDialog, QMessageBox, QProgressBar,
    QSpinBox, QSystemTrayIcon, QMenu, QStackedWidget, QSizePolicy, QGridLayout, QSlider)

from . import APP_TITLE, __version__
from .data import stale, atomic_json
from .journal import load_json
from .presentation import hero_html
from .theme import HexBackdrop, dark_caption, sigil, poly, halo
from .lobby import HeroPicker, Lobby, Pages, label, button
from .aramhex import metadata as stats_metadata
from .stats_page import StatsPage
from .rankings import AugmentLeaderboard, TopAugments
from .recommendation import hero_matches, match_label
from .runtime import percent, data_date
from .draft_chat import KEY as REPORT_KEY, SAMPLES

TIER_COLORS = {"S": "#ff7078", "A": "#f6c35d", "B": "#68df9c", "C": "#c3cedd", "D": "#9ba9bb"}
DETAIL_TITLE = "英雄优选与加点"
OPTIONS = {"size": 100, "opacity": 100, "font": 100, "x": 0, "y": 0,
           "compact": False, "history": True, "tray": False, "speed": 1,
           "report_enabled": True, "report_games": 50}
RANGES = {"size": (70, 135), "opacity": (40, 100), "font": (85, 120),
          "x": (-500, 500), "y": (-400, 400), "speed": (0, 2)}


def read_options(settings):
    data = load_json(settings.path.with_name("display.json")) if hasattr(settings, "path") else {}
    values = dict(OPTIONS)
    for key, default in OPTIONS.items():
        value = data.get(key)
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


class BadgePreview(QWidget):
    """Show the actual badge against a sample backdrop, with scaled position offsets."""
    def __init__(self):
        super().__init__()
        self.options = dict(OPTIONS)
        self.setMinimumHeight(132)
        self.setAccessibleName("候选框效果示例")
        self.row = dict(hero_name="吉格斯", tier="S", rank=1, preferred=False,
                        match="", reason="持有胜率 51.31% · 189,068人次")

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
            p.drawText(13, 22, "效果示例")
            opt = self.options
            scale = opt["size"] / 100
            width, height = 250*scale, badge_height(self.row, opt)*scale
            x = (w-width)/2
            y = (h-height)/2
            p.translate(x + (x-8)*opt["x"]/500, y + (y-6)*opt["y"]/400)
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


class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.resize(720, 576)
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
        hints = QWidget()
        self.tabs.addTab(hints, "候选提示")
        layout = QVBoxLayout(hints)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(9)
        self.preview = BadgePreview()
        layout.addWidget(self.preview, 1)
        self.controls = {}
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
        for i, (key, title) in enumerate((("size", "大小"), ("font", "字号"), ("opacity", "不透明度"),
                                          ("x", "左右位置"), ("y", "上下位置"))):
            field = self.controls[key] = QSpinBox()
            field.setAccessibleName(title)
            field.setRange(*RANGES[key])
            field.setSuffix(" 像素" if key in ("x", "y") else "%")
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
        layout.addWidget(label("位置按比例示意。负数向左或向上移动，正数向右或向下移动。", "note"))
        compact.toggled.connect(self.refresh_preview)
        self.refresh_preview()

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
        for i, (title, key) in enumerate((("选人和局内发送战绩简报到己方队聊，全队可见", REPORT_KEY),
                                           ("查看记分板右侧的本局速览，松开即收起", "按住 Tab"),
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
        self.auto = QCheckBox("启动时自动更新英雄和强化资料（每天一次，对局中暂停）")
        self.auto.setChecked(bool(settings.get("auto_update")))
        form.addWidget(self.auto)
        for k, title in (("history", "在本机保存最近 300 局战绩"), ("tray", "关闭主窗口时收至托盘")):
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
        report = QWidget()
        self.tabs.addTab(report, "选人简报")
        report_layout = QVBoxLayout(report)
        report_layout.setContentsMargins(4, 18, 4, 8)
        report_layout.setSpacing(13)
        report_layout.addWidget(label("发送队伍战绩简报", "heroName"))
        enabled = self.controls["report_enabled"] = QCheckBox(
            f"启用战绩简报　{REPORT_KEY} 发到当前队聊（全队可见）")
        enabled.setChecked(opts["report_enabled"])
        report_layout.addWidget(enabled)
        report_layout.addWidget(label("五人组队时，若有队友的战绩返回较慢，助手会等待，无需重复按键。仅在选人按过 F6 且确认没发出时，开局才自动补发一次。已发出或结果不确定时不会补发。局内可再按 F6 发送。", "muted", True))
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
        report_layout.addWidget(label("队聊内容", "status"))
        report_layout.addWidget(label("队聊只发一条，详情见「选人搭配」。局内先关闭聊天框，保持游戏在前台。助手可能借用剪贴板发送 /team 简报。请勿操作键盘或剪贴板。按 Esc、切窗或退出助手可中止发送。", "muted", True))
        report_layout.addWidget(label("千里马　上等马　中等马　下等马　纯牛马", "status"))
        report_layout.addWidget(label("单人不分档。至少两人有可用战绩才显示称号，按海斗分排序。算不出海斗分时，先比胜率，再比 KDA。", "muted", True))
        report_layout.addWidget(label("统计范围", "status"))
        report_layout.addWidget(label("从客户端可见的最近 100 场中，只统计官方海克斯大乱斗匹配战绩。在自定义房间也沿用这份战绩，自定义对局不计入。", "muted", True))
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

    def refresh_preview(self):
        self.preview.options = {k: self.controls[k].value() for k in self.sliders}
        self.preview.options["compact"] = self.controls["compact"].isChecked()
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
        opts = {k: w.value() if isinstance(w, QSpinBox) else w.isChecked() for k, w in self.controls.items()}
        opts["speed"] = self.speed.currentIndex()
        opts["report_games"] = self.report_games.currentData()
        try:
            atomic_json(self.settings.path.with_name("display.json"), opts)
            self.settings.set("auto_update", self.auto.isChecked())
            self.settings.set("game_root", path)
        except OSError:
            QMessageBox.warning(self, "保存失败", "请检查本地数据目录写入权限。")
            return
        super().accept()


class MainWindow(QMainWindow):
    hero_changed = Signal(object)
    pause_requested = Signal()
    update_requested = Signal()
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
        self.maintenance = button("  帮助与更新", None, "nav", "help", 23)
        self.maintenance.setToolTip("查看使用说明、解决常见问题或更新助手")
        settings_btn = button("  设置", self.show_settings,"nav","gear",23)
        for btn in (self.maintenance, settings_btn):
            btn.setFixedHeight(38)
            side.addWidget(btn)
        self.hotkey_hint = label(self.shortcut_text(), "note", True)
        self.hotkey_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        side.addWidget(self.hotkey_hint)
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
        self.update_button = button("更新数据", lambda: self.update_requested.emit(),"primary")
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
        self.manual_mode = QCheckBox("手动确认海克斯大乱斗")
        self.manual_mode.setToolTip("游戏已开始但助手没有连接时，先选择英雄，再开启手动识别。")
        self.manual_mode.toggled.connect(self.manual_mode_changed)
        self.manual_mode.toggled.connect(lambda enabled: self.home_link.setVisible(not enabled and self.game_info.isHidden()))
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
        help_row.setContentsMargins(0,0,0,0)
        help_row.addWidget(self.manual_mode)
        help_row.addWidget(label("连接不上时，选好英雄再勾选。重启助手后自动关闭。", "muted", True), 1)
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
        self.home_link.setVisible(not running and not self.manual_mode.isChecked())

    def update_status(self, phase, text, percent_done=None):
        busy = phase in ("checking", "working")
        caption = {"checking": "正在检查…", "working": "更新中…" if percent_done is None else f"更新中 {percent_done}%",
                   "queued": "已排队", "error": "重试更新", "offline": "离线模式"}.get(phase, "更新数据")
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
                 '<p><b style="color:#ff7078">S</b>　<b style="color:#f6c35d">A</b>　'
                 '<b style="color:#68df9c">B</b>　<b style="color:#c3cedd">C</b>　'
                 '评级和排名来自腾讯 101 当前英雄榜。标有“同稀有度”时，只和同品质强化比较。海克斯榜展示全英雄数据。</p>',
                 '<p>“英雄前三”来自该英雄综合榜。“最适配”表示这位英雄进入该强化的推荐英雄前五，两个条件都满足时标为“双榜优选”。</p>',
                 '<h3 style="color:#efd196">专项统计 · 先选英雄，再选项目</h3>',
                 '<p>英雄 × 强化的胜负只统计该英雄结算时持有这张卡的对局。同一局重复持有只算一次。少于 3,000 人次标小样本。'
                 '没有数据时显示暂无记录，选取率与持有胜率分开计算。这些数据无法说明哪一轮拿它更好。</p>',
                 '<p>五杀摇滚展示 Q、W、E 对应的强化记录，R 单独展示。普通技能加点、开局强化和 18 级强化请分开看，样本没有分轮。</p>',
                 '<p>确认拿到「命运之武器」后，首件传说装备提示会显示 8 秒。按 P 打开商店，上方保留本英雄的常规出装，左侧同时列出有记录的全部首件选项。'
                 '仅出现在候选中或本英雄没有样本时，不推荐首件。如未识别，可在「本局强化」补记。助手不会改写游戏配装。</p>',
                 '<p style="color:#efd196">' + escape(label) + '</p>',
                 '<p>“更新数据”刷新腾讯 101 资料。专项统计随助手版本提供。资料由 czgreat 发布，按 CC BY-NC 4.0 许可摘编，'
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

    def shortcut_text(self):
        if getattr(getattr(self, "controller", None), "offline", False):
            return "离线模式 · 队聊不可用"
        report = f"{REPORT_KEY} 发队聊" if self.options["report_enabled"] else "队聊简报已关闭"
        return f"{report}\n按住 Tab 速览 · P 商店"

    def show_settings(self):
        if SettingsDialog(self.settings, self).exec():
            self.options = read_options(self.settings)
            self.hotkey_hint.setText(self.shortcut_text())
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
        try:
            ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), 0x11)
        except (AttributeError, OSError):
            pass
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


class CardOverlay(QWidget):
    """Small click-through badge placed above the recognized card title."""
    def __init__(self, index):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                 Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.index, self.row = index, {}
        self.options = dict(OPTIONS)
        self._presented_rect = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setWindowTitle(f"海克斯助手 · 强化 {index + 1}")

    def present(self, row, box, game_rect):
        from .vision import window as win
        content_changed = self.row != row
        self.row = dict(row)
        scale = max(.8, game_rect.height / 1080) * self.options["size"] / 100
        pw = int(250 * scale)
        ph = int(badge_height(row, self.options) * scale)
        cx = (box[0] + box[2]) / 2
        x = max(game_rect.left, min(game_rect.right - pw, int(cx - pw / 2) + self.options["x"]))
        y = max(game_rect.top + 8, min(game_rect.bottom - ph, int(box[1] - ph - 8 * scale) + self.options["y"]))
        rect = win.Rect(x, y, pw, ph)
        visible = self.isVisible()
        geometry_changed = self._presented_rect != rect
        if visible and not geometry_changed and not content_changed:
            return
        hwnd = int(self.winId())
        # Exclude our pixels from GDI capture where supported; masks are a fallback.
        try:
            ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), 0x11)
        except (AttributeError, OSError):
            pass
        if not visible or geometry_changed:
            win.set_window_rect(hwnd, rect)
        if not visible:
            self.show()
            win.set_window_rect(hwnd, rect)
        self._presented_rect = rect
        if not visible or geometry_changed:
            win.set_drawn(f"card-{self.index}", [rect])
        if not visible or content_changed:
            self.update()

    def hideEvent(self, event):
        from .vision import window as win
        win.set_drawn(f"card-{self.index}", [])
        super().hideEvent(event)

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
    fill = QColor(grade)
    fill.setAlpha(38)
    p.setPen(QPen(grade, 1.3))
    p.setBrush(fill)
    p.drawPolygon(poly([(x-r, y), (x-r*.54, y-r*.9), (x+r*.54, y-r*.9),
                        (x+r, y), (x+r*.54, y+r*.9), (x-r*.54, y+r*.9)]))
    draw(tier, x-r, y-r-1, r*2, 2*r, 24 if compact else 29, grade, bold=True, center=True, fit=True)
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
    """Only plain F6 may be registered. The game keeps its own Tab and shop keys."""
    def __init__(self, callback, ident=0x484B, modifiers=0, *, poll_fallback=False):
        super().__init__()
        self.callback = callback
        self.registered = False
        self.ident = ident
        self.modifiers = modifiers
        self.poll_fallback = poll_fallback
        self._armed_at = None
        self._tab_held = False
        self.vk = 0x75  # VK_F6
        self.held = False
        self.last_press = float("-inf")

    def register(self, key):
        self.unregister()
        if sys.platform != "win32" or key != REPORT_KEY or self.modifiers:
            return False
        self.registered = bool(ctypes.windll.user32.RegisterHotKey(None, self.ident, 0x4000, self.vk))
        if self.registered and self.poll_fallback:
            self._armed_at = self._tick()
            self._tab_held = self._down(0x09)
            self.held = self._down(self.vk)
        return self.registered

    def unregister(self):
        if self.registered:
            ctypes.windll.user32.UnregisterHotKey(None, self.ident)
        self.registered = False
        self.held = False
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
            self.held = self._down(self.vk)
            return True
        return False

    def poll_guide(self):
        """Recover a missing WM_HOTKEY only for registered, opted-in bindings."""
        if not self.registered or not self.poll_fallback or self._tab_blocks_report():
            return
        down = self._down(self.vk)
        if self.held and not down:
            # A late message for this press must not send another team report.
            self._armed_at = self._tick()
        pressed, self.held = down and not self.held, down
        if pressed and not any(self._down(k) for k in (0x10, 0x11, 0x12, 0x5B, 0x5C)):
            self._fire()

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
