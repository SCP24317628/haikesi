"""The two Tencent 101 lists, using only the locally verified icon cache."""
from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, QSize
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QFrame, QHeaderView, QHBoxLayout, QLabel,
                               QSizePolicy, QStyledItemDelegate, QTableWidget, QTableWidgetItem)

from .presentation import GOLD, CYAN, MUTED, RARITY
from .recommendation import best_heroes
from .runtime import percent


class TopAugments(QFrame):
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.setObjectName("topPicks")
        self.setStyleSheet("QFrame#topPicks{background:#0c2233;border:1px solid #244657;border-radius:6px}"
                           "QFrame#topPicks QLabel{background:transparent;color:#efd196;font-weight:600}")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 8, 9, 8)
        layout.setSpacing(5)
        layout.addWidget(QLabel("英雄优选"))
        self.cells = []
        for _ in range(3):
            icon, name = QLabel(), QLabel()
            icon.setFixedSize(34, 34)
            name.setWordWrap(True)
            name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            name.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(icon)
            layout.addWidget(name, 1)
            self.cells.append((icon, name))
        self.hide()

    def populate(self, ids, dictionary):
        for i, (icon, name) in enumerate(self.cells):
            aid = ids[i] if i < len(ids) else None
            aug = dictionary.get(aid, {})
            text = aug.get("name") or (f"强化 {aid}" if aid else "")
            icon.clear()
            path = self.store.icon_path(aug.get("icon", ""))
            if path:
                icon.setPixmap(QPixmap(str(path)).scaled(30, 30, Qt.AspectRatioMode.KeepAspectRatio,
                                                         Qt.TransformationMode.SmoothTransformation))
            accent = RARITY.get(aug.get("rarity"), ("", MUTED, ""))[1]
            icon.setStyleSheet(f"background:#0c2233;border:1px solid {accent};border-radius:6px")
            name.setStyleSheet(f"background:transparent;color:{accent};font-weight:600")
            name.setText(text)
            name.setToolTip(text)
            icon.setToolTip(text)
        self.setVisible(bool(ids))


class _Portraits(QStyledItemDelegate):
    """Draw only the visible rows. Reuse the same portrait across all augments."""
    def __init__(self, table):
        super().__init__(table)
        self.table = table
        self.pixmaps = {}

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        ids = index.data(Qt.ItemDataRole.UserRole) or []
        if not ids:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        pitch = min(43, option.rect.width() // 5)
        diameter = min(pitch - 6, option.rect.height() - 9)
        x = option.rect.left() + (option.rect.width() - pitch * len(ids) + pitch - diameter) / 2
        for hid in ids:
            rect = QRectF(x, option.rect.top() + (option.rect.height() - diameter) / 2, diameter, diameter)
            hero = self.table.heroes.get(hid, {})
            if hid not in self.pixmaps:
                path = self.table.store.icon_path(hero.get("icon", ""))
                self.pixmaps[hid] = QPixmap(str(path)) if path else QPixmap()
            pixmap = self.pixmaps[hid]
            if pixmap.isNull():
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, hero.get("name", "?")[:1])
            else:
                mask = QPainterPath()
                mask.addEllipse(rect)
                painter.save()
                painter.setClipPath(mask, Qt.ClipOperation.IntersectClip)
                painter.drawPixmap(rect, pixmap, QRectF(pixmap.rect()))
                painter.restore()
            active = hid == self.table.hero_id
            painter.setPen(QPen(QColor(GOLD if active else "#396176"), 2 if active else 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(rect)
            x += pitch
        painter.restore()


class AugmentLeaderboard(QTableWidget):
    def __init__(self, store):
        super().__init__(0, 5)
        self.store = store
        self.heroes = {}
        self.hero_id = None
        self.setHorizontalHeaderLabels(["排名", "海克斯强化", "总体胜率", "选取率", "最适配英雄"])
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.setColumnWidth(0, 54)
        self.setColumnWidth(2, 84)
        self.setColumnWidth(3, 78)
        self.setColumnWidth(4, 174)
        self.setIconSize(QSize(32, 32))
        self.setShowGrid(False)
        self.setStyleSheet("QTableWidget{background:#071522;alternate-background-color:#0c2233;color:#f0f3ed}"
                           "QTableWidget::item{padding:3px 5px;border-bottom:1px solid #173547}"
                           "QTableWidget::item:hover{background:#15374a}"
                           "QTableWidget::item:selected{background:#194759;color:#f0f3ed}"
                           "QHeaderView::section{padding:9px 3px;color:#9bb7c6;background:#102f40}")
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(49)
        self.setAlternatingRowColors(True)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.portraits = _Portraits(self)
        self.setItemDelegateForColumn(4, self.portraits)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setColumnWidth(4, min(222, max(166, self.viewport().width() // 3 - 8)))

    def populate(self):
        self.heroes = self.store.heroes()
        self.portraits.pixmaps.clear()
        dictionary = self.store.augments()
        rows = sorted(self.store.augment_rank().items(), key=lambda r: r[1].get("win_rank") or 9999)
        self.setRowCount(len(rows))
        for i, (aid, row) in enumerate(rows):
            values = [str(row.get("win_rank") or "—"), dictionary.get(aid, {}).get("name", f"强化 {aid}"),
                      percent(row.get("win")), percent(row.get("pick"))]
            for j, value in enumerate(values):
                item = QTableWidgetItem(value)
                if j != 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if j == 1:
                    path = self.store.icon_path(dictionary.get(aid, {}).get("icon", ""))
                    if path:
                        item.setIcon(QIcon(str(path)))
                if j in (0, 2, 3):
                    item.setForeground(QColor(CYAN if j == 2 else GOLD if j == 0 and i < 3 else MUTED))
                if j == 2 or j == 0 and i < 3:
                    font = self.font()
                    font.setBold(True)
                    if j == 0:
                        font.setPixelSize(18)
                    item.setFont(font)
                item.setToolTip(value)
                self.setItem(i, j, item)
            ids = best_heroes(row)
            names = "、".join(self.heroes.get(hid, {}).get("name", hid) for hid in ids)
            portraits = QTableWidgetItem("" if ids else "—")
            portraits.setData(Qt.ItemDataRole.UserRole, ids)
            portraits.setData(Qt.ItemDataRole.AccessibleTextRole, names)
            portraits.setToolTip(names)
            self.setItem(i, 4, portraits)
