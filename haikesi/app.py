"""Qt desktop UI. All displayed statistics come from the local Tencent snapshot."""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QTimer, QAbstractNativeEventFilter, QRectF
from PySide6.QtGui import QIcon, QPixmap, QFont, QColor, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QFrame, QLabel,
    QPushButton, QVBoxLayout, QHBoxLayout, QComboBox, QTabWidget, QTextBrowser,
    QTableWidget, QTableWidgetItem, QHeaderView, QDialog, QFormLayout, QCheckBox,
    QLineEdit, QFileDialog, QDialogButtonBox, QMessageBox, QCompleter, QProgressBar,
    QSpinBox, QSystemTrayIcon, QMenu)

from . import __version__
from .data import stale, atomic_json
from .journal import load_json
from .presentation import SHOP_GUIDE, hero_html
from .rankings import AugmentLeaderboard, TopAugments
from .recommendation import hero_matches, match_label
from .runtime import percent, data_date

TIER_COLORS = {"S": "#ff7078", "A": "#f6c35d", "B": "#68df9c", "C": "#c3cedd", "D": "#9ba9bb"}
DETAIL_TITLE = "英雄优选与加点"
OPTIONS = {"size": 100, "opacity": 100, "font": 100, "x": 0, "y": 0,
           "compact": False, "history": True, "tray": False, "speed": 1}
RANGES = {"size": (70, 135), "opacity": (40, 100), "font": (85, 120),
          "x": (-500, 500), "y": (-400, 400), "speed": (0, 2)}


def read_options(settings):
    data = load_json(settings.path.with_name("display.json")) if hasattr(settings, "path") else {}
    values = dict(OPTIONS)
    for key, default in OPTIONS.items():
        value = data.get(key)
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
            return "", "未识别 · 正在重试", "Ctrl+Alt+F9 保存标题反馈"
        return "", "正在识别…", ""
    name = row.get("hero_name") or ""
    if key := row.get("skill_key"):
        priority = row.get("skill_priority")
        detail = f"助手建议 · 第 {priority} 位" if priority else row["message"]
        return key, row.get("skill_name") or name or "五杀摇滚", detail
    rank, tier = row.get("rank"), row.get("tier")
    if not rank or not tier or not name:
        return "", row.get("message") or "暂无官方数据", name
    scope = "同稀有度" if row.get("rank_scope") == "hero_rarity" else "强化排名"
    return tier, name, f"{scope}  第 {rank} 名"


STYLE = """
* { font-family:'Microsoft YaHei UI'; font-size:13px; }
QWidget { background:#10161f; color:#e6eaf0; }
QMainWindow { background:#10161f; }
QFrame#panel { background:#18212d; border:1px solid #283444; border-radius:10px; }
QFrame#topPicks { background:#21293a; border:1px solid #414453; border-radius:6px; }
QFrame#topPicks QLabel { color:#f3cf88; font-weight:600; }
QLabel { background:transparent; border:0; }
QLabel#muted { color:#9ba9bb; }
QLabel#title { font-size:25px; font-weight:700; color:#f2d092; }
QLabel#status { font-size:17px; font-weight:600; }
QLabel#heroName { font-size:22px; font-weight:700; }
QPushButton { background:#233043; border:1px solid #35445b; padding:9px 14px; border-radius:6px; }
QPushButton:hover { background:#30415a; border-color:#c8a665; }
QPushButton:disabled { color:#64748b; }
QPushButton#primary { background:#d1b078; color:#141c26; border:0; font-weight:600; }
QPushButton#primary:hover { background:#e6c48d; }
QPushButton#primary:disabled { background:#24364a; border:1px solid #415a74; color:#b9d6f7; }
QProgressBar { background:#2b3a4c; border:none; border-radius:3px; }
QProgressBar::chunk { background:#edc786; border-radius:3px; }
QLabel#download { color:#a8bad0; }
QLabel#download[phase="success"] { color:#73d8ad; }
QLabel#download[phase="error"] { color:#ff9b8f; }
QLabel#download[phase="working"] { color:#eaca8e; }
QComboBox, QLineEdit { background:#111923; border:1px solid #35445b; border-radius:5px; padding:8px; }
QComboBox QAbstractItemView { background:#18212d; selection-background-color:#35445b; }
QTabWidget::pane { border:1px solid #283444; border-radius:6px; }
QTabBar::tab { background:#17212c; padding:12px 9px; color:#9ba9bb; }
QTabBar::tab:selected { color:#f2d092; border-bottom:2px solid #d1b078; }
QTextBrowser { background:#151e2a; border:0; padding:12px; }
QTableWidget { background:#151e2a; alternate-background-color:#1b2635; border:0; gridline-color:#283444; }
QHeaderView::section { background:#223044; color:#aebcce; padding:8px; border:0; }
QTableWidget::item { padding:7px; }
QScrollBar:vertical { background:#16202c; width:10px; }
QScrollBar::handle:vertical { background:#42516a; border-radius:4px; min-height:25px; }
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical { height:0; }
QCheckBox { spacing:8px; }
"""


def label(text, name=None, wrap=False):
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    w.setWordWrap(wrap)
    return w


class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置 · 海克斯助手")
        self.resize(560, 260)
        self.settings = settings
        form = QFormLayout(self)
        self.auto = QCheckBox("启动时检查更新（间隔至少 24 小时）")
        self.auto.setChecked(bool(settings.get("auto_update")))
        form.addRow("腾讯数据", self.auto)
        self.hotkey = QComboBox()
        self.hotkey.addItems([f"F{i}" for i in range(6, 13)])
        self.hotkey.setCurrentText(settings.get("hotkey"))
        form.addRow("局内详情快捷键", self.hotkey)
        self.path = QLineEdit(settings.get("game_root"))
        self.path.setPlaceholderText("自动查找英雄联盟 Game 目录")
        row = QHBoxLayout()
        row.addWidget(self.path)
        pick = QPushButton("浏览")
        pick.clicked.connect(self.browse)
        row.addWidget(pick)
        form.addRow("游戏目录", row)
        opts = read_options(settings)
        self.controls = {}
        for keys in (("size", "font", "opacity"), ("x", "y")):
            row = QHBoxLayout()
            for k in keys:
                field = self.controls[k] = QSpinBox()
                field.setRange(*RANGES[k])
                field.setValue(opts[k])
                field.setSuffix(" px" if k in ("x", "y") else "%")
                field.setPrefix({"x": "左右 ", "y": "上下 ", "size": "大小 ", "font": "字号 ", "opacity": "透明度 "}[k])
                row.addWidget(field)
            form.addRow("候选框" if len(keys) == 3 else "位置偏移", row)
        self.speed = QComboBox()
        self.speed.addItems(["节能 · 降低频率", "均衡", "敏捷 · 提高频率"])
        self.speed.setCurrentIndex(opts["speed"])
        form.addRow("本地识别", self.speed)
        for k, title in (("compact", "极简候选框"), ("history", "保存最近 300 局战绩到本机"),
                         ("tray", "关闭主窗口时收至托盘")):
            field = self.controls[k] = QCheckBox(title)
            field.setChecked(opts[k])
            form.addRow("", field)
        form.addRow(label("Ctrl+Alt+F8　隐藏或恢复局内提示\nCtrl+Alt+F9　手动保存候选标题小图到本机 feedback 目录", "muted"))
        form.addRow(label(f"对局期间暂停数据下载，结束后自动继续。\n设置与缓存保存在 {settings.path.parent}", "muted", True))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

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
        try:
            atomic_json(self.settings.path.with_name("display.json"), opts)
            self.settings.set("auto_update", self.auto.isChecked())
            self.settings.set("hotkey", self.hotkey.currentText())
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
        self.setWindowTitle(f"海克斯助手 · 纯净版  {__version__}")
        self.resize(1050, 760)
        self.setMinimumSize(900, 650)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(26, 22, 26, 18)
        layout.setSpacing(18)
        head = QHBoxLayout()
        brand = QVBoxLayout()
        brand.addWidget(label("海克斯助手", "title"))
        brand.addWidget(label("纯净版  /  腾讯101官方数据", "muted"))
        head.addLayout(brand)
        head.addStretch()
        self.pause = QPushButton("暂停识别")
        self.pause.clicked.connect(self.pause_requested)
        head.addWidget(self.pause)
        self.update_button = QPushButton("更新数据")
        self.update_button.setObjectName("primary")
        self.update_button.setMinimumWidth(108)
        self.update_button.setToolTip("核对腾讯 101 的统计日期，优先更新当前英雄。单次最长等待 30 秒，超时可续传，局内暂停。")
        self.update_button.clicked.connect(self.update_requested)
        head.addWidget(self.update_button)
        self.maintenance = QPushButton("维护与更新")
        self.maintenance.setToolTip("检查程序新版本、检测运行环境、导出脱敏反馈")
        head.addWidget(self.maintenance)
        settings_btn = QPushButton("设置")
        settings_btn.clicked.connect(self.show_settings)
        head.addWidget(settings_btn)
        layout.addLayout(head)

        state_panel = QFrame()
        state_panel.setObjectName("panel")
        state_layout = QVBoxLayout(state_panel)
        state_layout.setContentsMargins(18, 14, 18, 14)
        self.status = label("正在连接英雄联盟…", "status")
        self.status_detail = label("选人时同步英雄，进入海克斯大乱斗后自动识别强化。", "muted", True)
        self.download = label("强化榜统计日期  " + data_date(store.metadata("augment_rank")), "download", True)
        self.download.setTextFormat(Qt.TextFormat.PlainText)
        self.progress_bar = QProgressBar()
        self.progress_bar.setAccessibleName("腾讯数据更新进度")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedSize(180, 6)
        self.progress_bar.hide()
        download_row = QHBoxLayout()
        download_row.addWidget(self.download, 1)
        download_row.addWidget(self.progress_bar)
        state_layout.addWidget(self.status)
        state_layout.addWidget(self.status_detail)
        state_layout.addLayout(download_row)
        layout.addWidget(state_panel)

        body = QHBoxLayout()
        side = QFrame()
        side.setObjectName("panel")
        side.setFixedWidth(260)
        column = QVBoxLayout(side)
        column.setContentsMargins(18, 16, 18, 16)
        column.setSpacing(9)
        column.addWidget(label("当前英雄", "muted"))
        self.hero = QComboBox()
        self.hero.setEditable(True)
        self.hero.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.hero.addItem("自动检测 / 请选择英雄", None)
        for hid, h in sorted(store.heroes().items(), key=lambda x: x[1]["name"]):
            self.hero.addItem(f'{h["name"]} · {h["alias"]}', hid)
        self.hero.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.hero.completer().setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.hero.currentIndexChanged.connect(lambda _: self.hero_changed.emit(self.hero.currentData()))
        column.addWidget(self.hero)
        summary = QHBoxLayout()
        summary.setSpacing(12)
        self.portrait = label("")
        self.portrait.setFixedSize(80, 80)
        summary.addWidget(self.portrait)
        self.hero_name = label("等待选择英雄", "heroName", True)
        self.hero_stats = label("胜率 —\n排名 —", wrap=True)
        self.hero_meta = label("", "muted", True)
        stats = QVBoxLayout()
        stats.setSpacing(4)
        stats.addWidget(self.hero_name)
        stats.addWidget(self.hero_stats)
        summary.addLayout(stats, 1)
        column.addLayout(summary)
        column.addWidget(self.hero_meta)
        column.addSpacing(8)
        column.addWidget(label("队伍已选英雄", "muted"))
        self.team = label("等待客户端", wrap=True)
        column.addWidget(self.team)
        column.addStretch()
        self.manual_mode = QCheckBox("手动确认海克斯大乱斗")
        self.manual_mode.setToolTip("LCU 断连时的回退模式，每次启动重新确认。已检测到其他队列时不生效。")
        self.manual_mode.toggled.connect(self.manual_mode_changed)
        column.addWidget(self.manual_mode)
        self.shop = label("商店配装：等待选人", "muted", True)
        column.addWidget(self.shop)
        self.hotkey_hint = label(self.shortcut_text(), "muted")
        column.addWidget(self.hotkey_hint)
        body.addWidget(side)

        self.tabs = QTabWidget()
        self.details = QTextBrowser()
        self.details.setOpenExternalLinks(False)
        self.details.setHtml(hero_html(store, None))
        self.tabs.addTab(self.details, DETAIL_TITLE)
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
        self.augments.setAlternatingRowColors(True)
        self.augments.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        rating_layout.addWidget(self.augments)
        self.rating_tab = self.tabs.addTab(ratings, "强化评级")
        self.tabs.setTabVisible(self.rating_tab, False)
        self.leaderboard = AugmentLeaderboard(store)
        self.leaderboard.populate()
        self.tabs.addTab(self.leaderboard, "海克斯榜")
        self.data_info = QTextBrowser()
        self.tabs.addTab(self.data_info, "数据说明")
        body.addWidget(self.tabs, 1)
        layout.addLayout(body, 1)
        self.footer = label(f"海克斯助手  {__version__}　｜　本地识别　·　无需登录　·　无广告", "muted", True)
        bottom = QHBoxLayout()
        bottom.addWidget(self.footer, 1)
        self.to_tray = QPushButton("收至托盘")
        self.to_tray.setFlat(True)
        self.to_tray.setStyleSheet("padding:3px 10px")
        self.to_tray.setVisible(QSystemTrayIcon.isSystemTrayAvailable())
        self.to_tray.clicked.connect(self.minimize_to_tray)
        bottom.addWidget(self.to_tray)
        layout.addLayout(bottom)
        self.refresh_data_info()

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
        index = self.hero.findData(hero_id)
        self.hero.blockSignals(True)
        self.hero.setCurrentIndex(max(0, index))
        self.hero.blockSignals(False)
        h = self.store.heroes().get(hero_id, {})
        rank = self.store.hero_rank().get(hero_id, {})
        self.hero_name.setText(h.get("name", "英雄资料待更新" if hero_id else "等待选择英雄"))
        self.hero_stats.setText(f'英雄胜率   {percent(rank.get("win"))}\n官方排名   {rank.get("rank") or "—"}\n选取率       {percent(rank.get("pick"))}')
        rank_meta = self.store.metadata("hero_rank")
        self.hero_meta.setText(data_date(rank_meta) + ("\n数据较旧" if stale(rank_meta) else ""))
        self.portrait.clear()
        path = self.store.icon_path(h.get("icon", ""))
        if path:
            self.portrait.setPixmap(QPixmap(str(path)).scaled(80, 80, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        self.details.setHtml(hero_html(self.store, hero_id))
        self.populate_augments()
        self.refresh_data_info()

    def reload_heroes(self):
        self.leaderboard.populate()
        selected = self.hero_id
        self.hero.blockSignals(True)
        self.hero.clear()
        self.hero.addItem("自动检测 / 请选择英雄", None)
        for hid, h in sorted(self.store.heroes().items(), key=lambda x: x[1]["name"]):
            self.hero.addItem(f'{h["name"]} · {h["alias"]}', hid)
        self.hero.setCurrentIndex(max(0, self.hero.findData(selected)))
        self.hero.blockSignals(False)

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
        from html import escape
        parts = ['<h2>数据来源与推荐依据</h2>', '<p>统计来自腾讯101，技能名和强化资料来自腾讯官方资源接口。本地 LCU 仅用于读取游戏状态。</p>']
        keys = [("英雄榜", "hero_rank"), ("海克斯总体榜", "augment_rank")]
        if self.hero_id:
            keys.append(("当前英雄详情", "hero_" + self.hero_id))
        for name, key in keys:
            m = self.store.metadata(key)
            old = ' · <b>数据较旧</b>' if stale(m) else ''
            parts.append(f'<h3>{name}</h3><p>统计日期：{escape(data_date(m))}{old}<br>下载时间：{escape(m.get("fetched_at") or "未提供")}<br>版本：{escape(str(m.get("patch") or "未提供"))}</p>')
        parts.append('<h3>游戏商店配装</h3>' + SHOP_GUIDE +
                     '<p>助手根据腾讯101的英雄数据准备最多三套方案。左侧显示文件写入状态，实际可选方案以游戏商店为准。</p>')
        parts.append('<h3>强化推荐说明</h3><p>红 S、金 A、绿 B、银 C 为当前英雄的官方评级。排名可比时，蓝色“本轮首选”结合本英雄排名、已选强化、装备、流派和个人偏好。联动、冲突和重随是助手经验建议，不改变官方数据。五杀摇滚单独排序。</p>'
                     '<p>“英雄前三”来自腾讯英雄榜的顶级符文。“最适配”表示当前英雄出现在海克斯榜展示的五位英雄中。两项都符合时显示“双榜优选”。这些标记不改变官方排名。</p>'
                     '<p>腾讯 101 未提供当前英雄选择某项强化后的胜率。选取率表示选择频率。全英雄总体胜率仅在海克斯榜中显示。悬停头像可查看名单，金圈标出当前英雄。</p>'
                     '<h3>五杀摇滚</h3><p>Q、W、E 强化优先级是根据技能伤害、治疗、护盾和冷却收益整理的助手建议。腾讯101暂未提供专项统计。技能名和建议随程序升级。</p>'
                     '<h3>离线与隐私</h3><p>模型和快照随包提供。画面默认只在内存处理，Ctrl+Alt+F9 可手动保存候选标题小图到本机。不会自动上传。局内只读本机公开数据来确认装备、金币和对局结果。可在设置停用战绩记录。程序升级须确认。</p>')
        self.data_info.setHtml("\n".join(parts))

    def shortcut_text(self):
        return f'{self.settings.get("hotkey")}  {DETAIL_TITLE}　 P  游戏商店'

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
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(580, 680)
        self.setWindowTitle(f"海克斯助手 · {DETAIL_TITLE}")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        box = QVBoxLayout(self)
        head = QHBoxLayout()
        head.addWidget(label(DETAIL_TITLE, "status"))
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
        ph = int((54 if self.options["compact"] and row.get("tier") else 82) * scale)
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
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        compact = self.options["compact"] and self.row.get("tier")
        height = 54 if compact else 82
        p.scale(self.width() / 250, self.height() / height)
        tier, title, detail = pick_text(self.row)
        preferred = bool(tier and self.row.get("preferred"))
        highlight = QColor("#80dbff")
        p.setPen(QPen(highlight if preferred else QColor("#50647b"), 2 if preferred else 1.25))
        p.setBrush(QColor(13, 22, 35, 248))
        p.drawRoundedRect(QRectF(1, 1, 248, height - 2), 9, 9)

        def draw(text, x, y, w, h, size, color, *, bold=False, center=False):
            font = QFont("Microsoft YaHei UI")
            font.setPixelSize(round(size * self.options["font"] / 100))
            font.setBold(bold)
            p.setFont(font)
            p.setPen(QColor(color))
            flags = Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignHCenter if center else Qt.AlignmentFlag.AlignLeft)
            p.drawText(x, y, w, h, flags, p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, w))

        if not tier:
            draw(title, 10, 9 if detail else 0, 230, 36 if detail else 82, 16, "#d0deee", bold=True, center=True)
            if detail:
                draw(detail, 10, 41, 230, 30, 13, "#99acc2", center=True)
            return
        skill = self.row.get("skill_key")
        grade = (highlight if preferred else QColor("#c6d8ed")) if skill else tier_color(tier)
        if compact and not skill:
            draw(tier, 4, 0, 54, 54, 25, grade, bold=True, center=True)
            draw(detail, 58, 0, 126, 54, 14, "#e6eaf0", bold=True)
            tag = "首选" if preferred else "可重随" if self.row.get("reroll") else self.row.get("match", "")
            draw(tag, 183, 0, 62, 54, 12, highlight if preferred else "#edbd87", bold=True, center=True)
            return
        fill = QColor(grade)
        fill.setAlpha(35)
        p.setBrush(fill)
        p.setPen(Qt.PenStyle.NoPen)
        grade_y = 7 if preferred else 13
        grade_h = 45 if preferred else 56
        p.drawRoundedRect(QRectF(12, grade_y, 56, grade_h), 7, 7)
        draw(tier, 12, grade_y - 2, 56, grade_h, 34 if len(tier) == 1 else 25, grade, bold=True, center=True)
        if preferred:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(highlight)
            p.drawRoundedRect(QRectF(10, 54, 60, 21), 5, 5)
            draw("本轮首选", 10, 54, 60, 21, 12, "#10273b", bold=True, center=True)
        if skill:
            draw(title, 81, 10, 159, 30, 14, "#b4c4d7", bold=True)
            draw(detail, 81, 39, 159, 30, 16, highlight if preferred else "#f2f6fc", bold=True)
            return
        match = self.row.get("match", "")
        if match:
            color = QColor("#91d5e8" if match == "最适配" else "#f3cf88")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color.red(), color.green(), color.blue(), 30))
            p.drawRoundedRect(QRectF(173, 13, 65, 23), 5, 5)
            draw(match, 173, 13, 65, 23, 13, color, bold=True, center=True)
        old = stale({"stat_date": self.row.get("stat_date")})
        draw(title, 81, 11, 90 if match else 155, 27, 12 if match and len(title) > 6 else 14, "#b4c4d7", bold=True)
        note = self.row.get("note", "")
        if self.row.get("reroll"):
            note = "可重随" + (" · " + note if note else "")
        if self.row.get("icon"):
            note = "图标匹配" + (" · " + note if note else "")
        if old:
            note = "数据较旧" + (" · " + note if note else "")
        draw(detail, 81, 33 if note else 39, 161, 28, 16, "#f2f6fc", bold=True)
        if note:
            draw(note, 81, 59, 160, 19, 12, "#edbd87" if old or self.row.get("reroll") else "#99cfdf")


class HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, callback, ident=0x484B, modifiers=0):
        super().__init__()
        self.callback = callback
        self.registered = False
        self.ident = ident
        self.modifiers = modifiers

    def register(self, key):
        self.unregister()
        if sys.platform != "win32":
            return False
        self.registered = bool(ctypes.windll.user32.RegisterHotKey(None, self.ident, 0x4000 | self.modifiers, 0x70 + int(key[1:]) - 1))
        return self.registered

    def unregister(self):
        if self.registered:
            ctypes.windll.user32.UnregisterHotKey(None, self.ident)
        self.registered = False

    def nativeEventFilter(self, event_type, message):
        from ctypes import wintypes
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == 0x312 and msg.wParam == self.ident:
            self.callback()
            return True, 0
        return False, 0
