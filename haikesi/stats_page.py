"""Player view of the separately dated, offline AramHex observations."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QHeaderView, QLineEdit,
                               QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser,
                               QVBoxLayout, QWidget)

from . import aramhex
from .lobby import label
from .pentakill import SKILL_KEYS, spell_names
from .presentation import CARD, CYAN, GOLD, MUTED, RARITY, TEXT, artwork, heading
from .runtime import percent


class _StatCell(QTableWidgetItem):
    """The text includes separators and units. Always sort by the underlying value."""

    def __init__(self, text, value, color):
        super().__init__(text)
        self.setData(Qt.ItemDataRole.UserRole, value)
        self.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setForeground(QColor(color))

    def __lt__(self, other):
        role = Qt.ItemDataRole.UserRole
        return self.data(role) < other.data(role)


def _record(row):
    if not row:
        return f'<p style="color:{MUTED}">暂无样本</p>'
    small = row["low_sample"]
    tone = GOLD if small else CYAN
    warning = f'　<span style="color:{GOLD}">样本少</span>' if small else ""
    return (f'<p style="margin:8px 0 4px;color:{tone}">'
            f'<b style="font-size:22px">{percent(row["win_rate"])}</b>　胜率</p>'
            f'<p style="margin:0;color:{TEXT}">{row["wins"]:,} 胜　{row["losses"]:,} 负</p>'
            f'<p style="margin:4px 0 0;color:{MUTED}">样本 {row["games"]:,}{warning}</p>')


def _cards(cards):
    width = 99 / len(cards)
    cells = "".join(f'<td width="{width:.2f}%" align="center" bgcolor="{CARD}" '
                    f'style="border-top:2px solid #41798a">{content}</td>' for content in cards)
    return f'<table width="100%" cellpadding="10" cellspacing="4"><tr>{cells}</tr></table>'


def _skills_html(hid):
    rows = aramhex.pentakill_stats(hid)
    names = spell_names(hid)
    cards = []
    for key in "QWE":
        title = escape(names.get(key) or "技能名待补充")
        cards.append(f'<b style="color:{GOLD};font-size:22px">{key}</b>'
                     f'<p style="color:{TEXT};font-size:14px;margin:5px 0 0"><b>{title}</b></p>'
                     + _record(rows.get(key)))
    result = heading("五杀摇滚", "技能强化按键位排列，开局和 18 级的记录合并统计") + _cards(cards)
    ultimate = rows.get("R")
    if ultimate:
        alert = f'　<span style="color:{GOLD}">样本少</span>' if ultimate["low_sample"] else ""
        r_summary = (f'胜率 {percent(ultimate["win_rate"])}　 {ultimate["wins"]:,} 胜　'
                     f'{ultimate["losses"]:,} 负　 样本 {ultimate["games"]:,}{alert}')
    else:
        r_summary = "暂无样本"
    return (result + heading("R 单独统计", escape(names.get("R", "")))
            + f'<p style="color:{TEXT};margin:0 0 10px 8px">{r_summary}</p>'
            + f'<p style="color:{MUTED}">同一局可能强化多个技能，样本不能相加。'
              '无法区分首次选择和后续升级。</p>')


def _destiny_html(store, hid, meta):
    rows = aramhex.destiny_items(hid)
    title = heading("命运之武器", "第一件传说装备会随参与击杀获得属性提升")
    if not rows:
        message = ("本期未提供佛耶戈的首件装备参考。" if hid == "234"
                   else "本期暂无该英雄的首件装备样本。")
        return title + f'<p style="color:{MUTED}">{message}</p>'
    items = store.items()
    cards = []
    for row in rows:
        item = items.get(row["item"], {})
        name = escape(row.get("name") or item.get("name") or f'装备 {row["item"]}')
        style = escape(row["style"]) if row.get("style") else ""
        caption = f'首件传说 · {style}' if style else "首件传说"
        cards.append(f'<span style="color:{MUTED}">{caption}</span>'
                     f'<p style="margin:8px 0 4px">{artwork(store, item, 48)}</p>'
                     f'<b style="color:{GOLD};font-size:15px">{name}</b>' + _record(row))
    pooled = ""
    if any(row.get("pooled") for row in rows):
        previous = meta.get("pooled", {}).get("previous_patch")
        patch = f'与 {escape(str(previous))} ' if previous else "与往期"
        pooled = f'<p style="color:{GOLD}">跨版本样本　已{patch}合并同一英雄、流派和首件的记录。</p>'
    return (title + _cards(cards) + pooled
            + f'<p style="color:{MUTED}">每件都是独立的首件选择。'
              '仅计持有命运之武器且对局满 5 分钟的玩家，已排除部分影响装备的强化。</p>')


class StatsPage(QWidget):
    """One hero, three views. Only prepare the selected view when opened."""

    sections = ("augments", "skills", "destiny")

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.hero_id = None
        self._loaded = set()
        self._empty_text = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("英雄专项统计")
        layout.addWidget(self.tabs, 1)
        self.source = label("", "note", True)
        self.source.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.source)
        augments = QWidget()
        self.tabs.addTab(augments, "英雄 × 强化")
        body = QVBoxLayout(augments)
        body.setContentsMargins(0, 8, 0, 0)
        body.setSpacing(6)
        tools = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索强化名称")
        self.search.setAccessibleName("搜索强化名称")
        tools.addWidget(self.search, 1)
        self.hide_small = QCheckBox("隐藏小样本")
        self.hide_small.setToolTip("剔除样本少、胜率波动大的强化")
        tools.addWidget(self.hide_small)
        tools.addSpacing(8)
        self.count = label("", "muted")
        tools.addWidget(self.count)
        body.addLayout(tools)
        self.table = QTableWidget(0, 5)
        self.table.setAccessibleName("本英雄持有强化时的胜负")
        self.table.setHorizontalHeaderLabels(["强化", "胜率", "胜场", "负场", "样本数"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for index, width in enumerate((100, 92, 92, 133), 1):
            self.table.setColumnWidth(index, width)
        header.setSortIndicator(4, Qt.SortOrder.DescendingOrder)
        header.setToolTip("点击表头切换排序")
        self.table.setShowGrid(False)
        self.table.setIconSize(QSize(28, 28))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        body.addWidget(self.table, 1)
        self.empty = label("", "muted", True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(self.empty, 1)
        self.skills = QTextBrowser()
        self.destiny = QTextBrowser()
        for widget, title in ((self.skills, "五杀摇滚"), (self.destiny, "命运之武器")):
            widget.setAccessibleName(title)
            widget.setOpenLinks(False)
            self.tabs.addTab(widget, title)
        self.search.textChanged.connect(self._filter)
        self.hide_small.toggled.connect(self._filter)
        self.tabs.currentChanged.connect(self._refresh)

    def show_section(self, section):
        self.tabs.setCurrentIndex(self.sections.index(section))

    def set_hero(self, hero_id):
        hid = str(hero_id) if hero_id else None
        self._loaded.clear()
        if hid != self.hero_id:
            self.hero_id = hid
            self.search.clear()
        self._refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh()

    def _refresh(self):
        if not self.isVisible():
            return
        section = self.sections[self.tabs.currentIndex()]
        meta = aramhex.metadata()
        error = ""
        if not meta:
            error = "本机缺少 AramHex 统计资料。"
        elif not self.hero_id:
            error = "请先在上方搜索或选择一名英雄。"
        if meta:
            limit = meta.get("low_sample_threshold", 3000)
            note = "按结算持有统计" if section != "destiny" else "按首件传说装备统计"
            self.source.setText(f'AramHex · 国服常规 {meta["patch"]} · 截至 {meta["stat_date"]}　'
                                f'{note}，少于 {limit:,} 人次为小样本。')
            self.source.setToolTip(f'czgreat/aramhex-data · {meta.get("license", "")}\n{meta.get("source_url", "")}')
        else:
            self.source.clear()
            self.source.setToolTip("")
        if section in self._loaded:
            return
        if section == "augments":
            self._populate(error)
        else:
            view = self.tabs.currentWidget()
            if error:
                view.setPlainText(error)
            elif section == "skills":
                view.setHtml(_skills_html(self.hero_id))
            else:
                view.setHtml(_destiny_html(self.store, self.hero_id, meta))
            view.verticalScrollBar().setValue(0)
        self._loaded.add(section)

    def _populate(self, error):
        rows = {} if error else aramhex.hero_augments(self.hero_id)
        cards = self.store.augments() if rows else {}
        rows = [(aid, row) for aid, row in rows.items() if aid not in SKILL_KEYS]
        self.search.setEnabled(bool(rows))
        self.hide_small.setEnabled(bool(rows))
        self._empty_text = error or "本期暂无该英雄的强化样本。"
        self.table.setSortingEnabled(False)
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        for i, (aid, stats) in enumerate(rows):
            card = cards.get(aid, {})
            name = card.get("name") or aramhex.augment_name(aid) or f"强化 {aid}"
            first = QTableWidgetItem(name)
            icon = self.store.icon_path(card.get("icon", ""))
            if icon:
                first.setIcon(QIcon(str(icon)))
            color = RARITY.get(card.get("rarity"), ("", TEXT, ""))[1]
            first.setForeground(QColor(color))
            first.setToolTip(name)
            first.setData(Qt.ItemDataRole.UserRole, stats["low_sample"])
            self.table.setItem(i, 0, first)
            small = stats["low_sample"]
            for j, key in enumerate(("win_rate", "wins", "losses", "games"), 1):
                number = stats[key]
                value = percent(number) if j == 1 else f"{number:,}"
                color = CYAN if j == 1 and not small else MUTED
                if small and j == 4:
                    value += " · 小样本"
                    color = GOLD
                self.table.setItem(i, j, _StatCell(value, number, color))
        self.table.setSortingEnabled(True)
        self._filter()

    def _filter(self):
        query = self.search.text().strip().casefold()
        shown = 0
        for i in range(self.table.rowCount()):
            first = self.table.item(i, 0)
            small = first.data(Qt.ItemDataRole.UserRole)
            hide = (small and self.hide_small.isChecked()) or query not in first.text().casefold()
            self.table.setRowHidden(i, hide)
            shown += not hide
        self.count.setText(f"{shown} 项" if self.table.rowCount() else "")
        self.empty.setText("没有符合条件的强化，试试其他名称或取消筛选。"
                           if self.table.rowCount() else self._empty_text)
        self.empty.setVisible(not shown)
        self.table.setVisible(bool(shown))
        self.table.scrollToTop()
