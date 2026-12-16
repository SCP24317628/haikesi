"""Player-facing home, navigation and hero selector."""
from __future__ import annotations

from PySide6.QtCore import Qt, QSize, Signal, QSignalBlocker, QItemSelectionModel
from PySide6.QtGui import QIcon, QPixmap, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QComboBox, QCompleter, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QTabWidget,
                               QVBoxLayout, QWidget)

from .hero_search import HeroSearch
from .presentation import RARITY
from .runtime import percent
from .theme import CrystalBanner, sigil


def label(text, name=None, wrap=False):
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    w.setWordWrap(wrap)
    return w


def button(text, action, style=None, icon=None, size=22):
    btn = QPushButton(text)
    if style:
        btn.setObjectName(style)
    if icon:
        btn.setIcon(QIcon(sigil(icon, size)))
        btn.setIconSize(QSize(size, size))
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if action is not None:
        btn.clicked.connect(action)
    return btn


class HeroCompleter(QCompleter):
    def __init__(self, model, parent):
        super().__init__(model, parent)
        self.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self.setWrapAround(False)
        popup = self.popup()
        popup.setIconSize(QSize(28, 28))
        popup.setMinimumWidth(245)
        popup.setStyleSheet("QListView::item { min-height:34px; padding:3px 8px; }"
                            "QListView::item:selected { background:#175064; color:#ffe3a7; }"
                            "QListView::item:disabled { color:#a6c2cd; }")
        popup.selectionModel().currentChanged.connect(self.highlight)

    def highlight(self, index):
        if index.isValid() and index.flags() & Qt.ItemFlag.ItemIsEnabled:
            # Selecting the first result must not replace the text still being typed.
            with QSignalBlocker(self):
                self.popup().selectionModel().select(index, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def splitPath(self, path):
        # The search index already ranked these matches. Let Enter accept the
        # first one even when the display text starts with a different name.
        return [""]


class HeroPicker(QComboBox):
    """Keep the full dropdown stable while filtering the editable field's suggestions."""
    def __init__(self, store):
        super().__init__()
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.setMinimumWidth(185)
        self.setMaximumWidth(280)
        self.setAccessibleName("查找英雄")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(36)
        self.setToolTip("支持英雄名、称号、俗称、英文名和拼音。进入对局后以本局英雄为准。")
        self.store = store
        self.results = QStandardItemModel(self)
        self.setCompleter(HeroCompleter(self.results, self))
        editor = self.lineEdit()
        editor.setClearButtonEnabled(True)
        editor.setPlaceholderText("搜英雄名、称号或俗称")
        editor.textEdited.connect(self.suggest)
        self.reload(None)

    def reload(self, selected):
        heroes = self.store.heroes()
        self.icons = {}
        self.heroes = heroes
        with QSignalBlocker(self):
            self.clear()
            self.completer().popup().hide()
            self.results.clear()
            self.index = HeroSearch(heroes)
            self.labels = {}
            self.addItem("自动识别英雄", None)
            for hid in self.index.ids:
                hero = heroes[hid]
                title = hero.get("nick") or hero["alias"]
                self.labels[hid] = f'{hero["name"]} · {title}'
                self.addItem(self.labels[hid], hid)
                self.setItemData(self.count() - 1, hero["alias"], Qt.ItemDataRole.ToolTipRole)
            self.sync(selected)

    def sync(self, hid):
        with QSignalBlocker(self):
            self.setCurrentIndex(max(0, self.findData(hid)))
            if self.currentIndex() == 0:
                self.clearEditText()

    def suggest(self, text):
        self.results.clear()
        if not text.strip():
            return
        hits = self.index.find(text)
        if not hits:
            hint = QStandardItem("没找到英雄，换个叫法试试")
            hint.setEnabled(False)
            self.results.appendRow(hint)
            return
        for hid in hits:
            if hid not in self.icons:
                path = self.store.icon_path(self.heroes[hid].get("icon", ""))
                self.icons[hid] = QIcon(str(path)) if path else QIcon()
            row = QStandardItem(self.icons[hid], self.labels[hid])
            row.setData(hid, Qt.ItemDataRole.UserRole)
            self.results.appendRow(row)


NAV = {"专项统计": ("专项统计", "rank"), "英雄优选与加点": ("英雄攻略", "hero"), "强化评级": ("强化评级", "card"),
       "海克斯榜": ("海克斯榜", "rank"), "选人": ("选人搭配", "draft"), "本局": ("本局强化", "battle"),
       "图鉴": ("强化图鉴", "book"), "战绩": ("我的战绩", "past"), "数据说明": ("推荐说明", "info")}


class Pages(QTabWidget):
    """Keep Qt's page selection semantics while exposing a vertical navigation rail."""
    def __init__(self, rail):
        super().__init__()
        self.setObjectName("pages")
        self.tabBar().hide()
        self.rail = rail
        self.controls = {}
        self.currentChanged.connect(self.sync)

    def tabInserted(self, index):
        super().tabInserted(index)
        key = self.tabText(index)
        title, icon = NAV.get(key, (key, "logo"))
        btn = button("  " + title, lambda: self.go(key), "nav", icon, 23)
        btn.setAccessibleName(title)
        btn.setCheckable(True)
        btn.setMinimumHeight(36)
        btn.setMaximumHeight(46)
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.controls[key] = btn
        self.rail.insertWidget(index, btn, 1)
        self.sync()

    def setTabVisible(self, index, visible):
        super().setTabVisible(index, visible)
        self.sync()

    def go(self, key):
        for i in range(self.count()):
            if self.tabText(i) == key and self.isTabVisible(i):
                self.setCurrentIndex(i)
                self.sync()
                return

    def sync(self):
        for i in range(self.count()):
            key = self.tabText(i)
            btn = self.controls.get(key)
            if btn:
                btn.setVisible(self.isTabVisible(i))
                btn.setChecked(self.currentIndex() == i)


class ArtTile(QPushButton):
    """A clickable hero portrait or augment with an accessible label."""
    def __init__(self, hero):
        super().__init__()
        self.hero = hero
        self.entry = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        row = QVBoxLayout(self) if hero else QHBoxLayout(self)
        row.setContentsMargins(*( (4, 6, 4, 5) if hero else (12, 6, 8, 6) ))
        row.setSpacing(5 if hero else 11)
        self.art = label("")
        self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.art.setFixedSize(56 if hero else 45, 56 if hero else 45)
        self.name = label("")
        self.name.setStyleSheet("color:#edf3f2;font-size:14px;font-weight:600")
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.subtitle = label("", "note")
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        if hero:
            row.addStretch()
        row.addWidget(self.art, 0, Qt.AlignmentFlag.AlignCenter)
        text = QVBoxLayout()
        text.setSpacing(2 if hero else 5)
        for item in (self.name, self.subtitle):
            item.setTextFormat(Qt.TextFormat.PlainText)
            if hero:
                item.setAlignment(Qt.AlignmentFlag.AlignCenter)
            text.addWidget(item)
        if not hero:
            text.insertStretch(0, 1)
            text.addStretch(1)
        row.addLayout(text, 0 if hero else 1)
        if hero:
            row.addStretch()
        for item in (self.name, self.subtitle, self.art):
            item.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def bind(self, store, key, data, sub):
        self.entry = key
        self.full_name = data.get("name", "待更新")
        self.subtitle.setText(sub)
        self.setAccessibleName(self.full_name)
        self.setToolTip(f"{self.full_name}   ·   {sub}")
        path = store.icon_path(data.get("icon", ""))
        art = QPixmap(str(path)) if path else sigil("hero" if self.hero else "card", 54)
        self.art.setPixmap(art.scaled(self.art.width()-4,self.art.height()-4,Qt.AspectRatioMode.KeepAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation))
        accent = "#ae9464" if self.hero else RARITY.get(data.get("rarity"), ("","#73ccde"))[1]
        self.art.setStyleSheet(f"border:1px solid {accent};background:#0a1a28;" if self.hero else "background:transparent")
        side = "" if self.hero else f"border-left:2px solid {accent};"
        self.setStyleSheet("QPushButton{background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #102c40,stop:1 #091d2e);"
                           "border:1px solid #254558; border-radius:4px; padding:0;" + side + "}"
                           "QPushButton:hover,QPushButton:focus{background:#163b4e;border:1px solid #e6c17d}"
                           "QPushButton:pressed{background:#285061}")
        self.fit()

    def fit(self):
        width = self.width() - (10 if self.hero else 77)
        text = getattr(self, "full_name", "")
        self.name.setText(self.name.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(1,width)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()


class Lobby(QWidget):
    choose = Signal(str)
    open_card = Signal(str)
    navigate = Signal(str)

    def __init__(self, store):
        super().__init__()
        self.store = store
        body = QVBoxLayout(self)
        body.setContentsMargins(0,0,0,0)
        body.setSpacing(10)
        banner = CrystalBanner()
        banner.setMinimumHeight(142)
        banner.setMaximumHeight(296)
        title = QVBoxLayout(banner)
        title.setContentsMargins(29,6,8,6)
        title.setSpacing(6)
        title.addStretch()
        title.addWidget(label("对 局 指 南", "kicker"))
        title.addWidget(label("海克斯大乱斗", "bannerTitle"))
        title.addWidget(label("搜英雄查强化胜负、五杀摇滚技能和命运首件。","muted"))
        title.addSpacing(6)
        launch = button("浏览全部英雄    ›", lambda: self.navigate.emit("选人"), "primary")
        launch.setFixedWidth(152)
        title.addWidget(launch)
        title.addStretch()
        body.addWidget(banner, 45)
        self.heroes = self.section(body, "热门英雄", "按选取率排序", "选人搭配", "选人", 6, 33)
        self.augments = self.section(body, "热门强化", "全英雄", "海克斯榜", "海克斯榜", 3, 22)
        self.populate()

    def section(self, layout, title, caption, target, key, n, stretch):
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(label(title,"status"))
        row.addWidget(label(caption,"note"))
        row.addStretch()
        row.addWidget(button(target+"  ›",lambda: self.navigate.emit(key),"link"))
        layout.addLayout(row)
        tiles = QHBoxLayout()
        tiles.setSpacing(10)
        group = []
        for _ in range(n):
            tile = ArtTile(n == 6)
            tile.setMinimumHeight(114 if tile.hero else 64)
            tile.clicked.connect(lambda _, t=tile: (self.choose if t.hero else self.open_card).emit(t.entry))
            tiles.addWidget(tile,1)
            group.append(tile)
        layout.addLayout(tiles, stretch)
        return group

    def populate(self):
        for tiles, ranking, dictionary in ((self.heroes,self.store.hero_rank(),self.store.heroes()),
                                           (self.augments,self.store.augment_rank(),self.store.augments())):
            ids = sorted((k for k in ranking if k in dictionary and ranking[k].get("pick") is not None),
                         key=lambda k: (-ranking[k]["pick"], k))
            for i,tile in enumerate(tiles):
                valid = i < len(ids)
                tile.setVisible(valid)
                if valid:
                    k = ids[i]
                    sub = "选取率 " + percent(ranking[k]["pick"])
                    tile.bind(self.store, k, dictionary[k], sub)
