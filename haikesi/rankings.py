"""The two Tencent 101 lists, using only the locally verified icon cache."""
from __future__ import annotations

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QFrame, QHeaderView, QHBoxLayout, QLabel,
                               QStyledItemDelegate, QTableWidget, QTableWidgetItem)

from .recommendation import best_heroes
from .runtime import percent


class TopAugments(QFrame):
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.setObjectName("topPicks")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(8)
        layout.addWidget(QLabel("英雄优选"))
        self.cells = []
        for _ in range(3):
            icon, name = QLabel(), QLabel()
            icon.setFixedSize(28, 28)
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
                icon.setPixmap(QPixmap(str(path)).scaled(28, 28, Qt.AspectRatioMode.KeepAspectRatio,
                                                         Qt.TransformationMode.SmoothTransformation))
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
        x = option.rect.left() + (option.rect.width() - 36 * len(ids) + 8) / 2
        for hid in ids:
            rect = QRectF(x, option.rect.top() + (option.rect.height() - 28) / 2, 28, 28)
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
            painter.setPen(QPen(QColor("#ffce73" if active else "#697a90"), 2 if active else 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(rect)
            x += 36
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
        self.setColumnWidth(4, 194)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(40)
        self.setAlternatingRowColors(True)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.portraits = _Portraits(self)
        self.setItemDelegateForColumn(4, self.portraits)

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
                if j == 2:
                    item.setForeground(QColor("#68dfb1"))
                item.setToolTip(value)
                self.setItem(i, j, item)
            ids = best_heroes(row)
            names = "、".join(self.heroes.get(hid, {}).get("name", hid) for hid in ids)
            portraits = QTableWidgetItem("" if ids else "—")
            portraits.setData(Qt.ItemDataRole.UserRole, ids)
            portraits.setData(Qt.ItemDataRole.AccessibleTextRole, names)
            portraits.setToolTip(names)
            self.setItem(i, 4, portraits)
        for column in (0, 2, 3):
            self.resizeColumnToContents(column)
