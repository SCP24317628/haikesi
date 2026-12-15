"""Read-only champion-select previews. The widget never changes a game selection."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, QSize, QSignalBlocker
from PySide6.QtGui import QBrush, QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QHBoxLayout, QHeaderView, QLabel, QLineEdit, QTextBrowser,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .pentakill import priority_for, spell_names
from .recommendation import top_augments
from .runtime import percent
from .strategy import STYLES, tags


_ROLES = {"tank": "坦克", "fighter": "战士", "marksman": "射手", "mage": "法师",
          "support": "辅助", "assassin": "刺客"}
_COLORS = {"S": "#ff7078", "A": "#f6c35d", "B": "#68df9c", "C": "#c3cedd", "—": "#9ba9bb"}
_TIER_HELP = "助手按腾讯英雄榜排名分档，S 前 10%，A 至 30%，B 至 60%，其余为 C。"


def draft_tier(rank, total):
    """Rank bands, deliberately independent of win rate and champion pairings."""
    if type(rank) is not int or not 1 <= rank <= total:
        return "—"
    for limit, grade in ((10, "S"), (30, "A"), (60, "B")):
        if rank * 100 <= limit * total:
            return grade
    return "C"


def gaps(team, roles):
    """Use only known role tags. Do not infer a player's lane or build."""
    if not team or any(not roles.get(i) for i in team):
        return ()
    present = set().union(*(roles[i] for i in team))
    return tuple(label for needed, label in (
        ({"tank"}, "坦克前排"), ({"marksman"}, "射手"), ({"mage"}, "法师"),
        ({"support"}, "辅助")) if not present.intersection(needed))


def _style(roles, top, equipment):
    choices = []
    for style in STYLES:
        matches = len(set(style.cards).intersection(top))
        role = bool(roles.intersection(style.roles))
        gear = bool(equipment.intersection(style.items))
        if matches >= 2 or role and (matches or gear):
            choices.append((matches * 3 + int(gear) * 2 + int(role), style))
    return max(choices, key=lambda pair: pair[0])[1] if choices else None


class DraftPanel(QWidget):
    """Selection and browsing have their own state, separate from MainWindow.hero."""
    def __init__(self, store):
        super().__init__()
        self.store = store
        self._key = self._version = None
        self._icons = {}
        self.preview_id = None
        self.team, self.bench, self.local = (), (), None
        self.selecting = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(7)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#f3cf88;font-weight:600;padding:2px")
        outer.addWidget(self.status)
        body = QHBoxLayout()
        outer.addLayout(body, 1)
        left = QVBoxLayout()
        body.addLayout(left, 2)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索全部英雄 / 拼音")
        self.search.setAccessibleName("搜索英雄，仅用于预览")
        self.search.textChanged.connect(self._populate)
        left.addWidget(self.search)
        self.list = QTreeWidget()
        self.list.setHeaderHidden(True)
        self.list.setColumnCount(2)
        self.list.setIndentation(0)
        self.list.setRootIsDecorated(False)
        self.list.setUniformRowHeights(True)
        self.list.setItemsExpandable(False)
        self.list.setIconSize(QSize(24, 24))
        self.list.setMinimumWidth(166)
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.list.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.list.setColumnWidth(1, 32)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setStyleSheet("QTreeWidget{background:#151e2a;border:0;outline:0}"
                                "QTreeWidget::item{height:30px;padding:0 4px}"
                                "QTreeWidget::item:selected{background:#334761;color:#fff}"
                                "QTreeWidget::item:hover{background:#25384c}")
        self.list.currentItemChanged.connect(self._preview)
        left.addWidget(self.list, 1)
        self.preview = QTextBrowser()
        self.preview.setOpenLinks(False)
        self.preview.setOpenExternalLinks(False)
        self.preview.setStyleSheet("QTextBrowser{background:#151e2a;border:0;padding:7px}")
        body.addWidget(self.preview, 3)
        footer = QLabel("点击英雄仅预览，不会换人。助手分档依据腾讯英雄榜，悬停查看规则。")
        footer.setObjectName("muted")
        footer.setWordWrap(True)
        footer.setToolTip(_TIER_HELP)
        outer.addWidget(footer)
        self.refresh(None)

    def refresh(self, state):
        selecting = bool(state and state.phase == "ChampSelect" and state.is_hex)
        team = tuple(dict.fromkeys(map(str, state.team_ids))) if selecting else ()
        bench = tuple(dict.fromkeys(str(k) for k in state.bench_ids if str(k) not in team)) if selecting else ()
        local = str(state.hero_id) if selecting and state.hero_id else None
        version = tuple(self.store.metadata(k).get("sha256")
                        for k in ("heroes", "hero_rank", "augments", "items"))
        key = (version, selecting, team, bench, local, state.game_id if selecting else "")
        if key == self._key:
            if self.preview_id and self._detail_key != self._detail_version():
                self._show_details()
            return
        if self._version != version:
            self.heroes = self.store.heroes()
            self.ranks = self.store.hero_rank()
            self.augments = self.store.augments()
            self.items = self.store.items()
            self.roles = tags(self.store, "heroes", "hero", "heroId", "roles")
            self.equipment = tags(self.store, "items", "items", "itemId", "types")
            self._icons.clear()
            self._version = version
        if selecting and (not self.selecting or self._key[-1] != key[-1]):
            self.preview_id = local
            with QSignalBlocker(self.search):
                self.search.clear()
        elif self.preview_id == self.local and local:
            self.preview_id = local
        self._key, self.selecting = key, selecting
        self.team, self.bench, self.local = team, bench, local
        if not selecting:
            self.status.setText("英雄预览　进入海克斯大乱斗选人后，自动同步队伍和备选席")
        elif not team:
            self.status.setText("选人中　等待队友确定英雄")
        elif any(not self.roles.get(i) for i in team):
            self.status.setText("选人中　部分英雄定位待更新")
        else:
            missing = gaps(team, self.roles)
            hint = "可补 " + "、".join(missing) if missing else "坦克、射手、法师和辅助均已覆盖"
            self.status.setText(f"当前阵容　{hint}　·　备选 {len(bench)} 人")
        self._populate()

    def _rank(self, hid):
        return self.ranks.get(hid, {}).get("rank")

    def _populate(self):
        query = self.search.text().strip().casefold()
        if query or not self.selecting:
            ids = [hid for hid, h in self.heroes.items() if not query or query in " ".join(
                str(h.get(k, "")) for k in ("name", "nick", "alias", "keywords")).casefold()]
            ids.sort(key=lambda k: self._rank(k) or 100000)
            groups = [("搜索结果" if query else "全部英雄", ids)]
        else:
            groups = [("己方英雄", self.team), ("备选席", self.bench)]
        selected = first = mine = None
        with QSignalBlocker(self.list):
            self.list.clear()
            for title, ids in groups:
                heading = QTreeWidgetItem(self.list, [f"{title}  {len(ids)}"])
                heading.setFlags(Qt.ItemFlag.ItemIsEnabled)
                heading.setForeground(0, QBrush(QColor("#a1bacf")))
                heading.setFirstColumnSpanned(True)
                for hid in ids:
                    h = self.heroes.get(hid, {})
                    grade = draft_tier(self._rank(hid), len(self.ranks))
                    name = h.get("name") or f"英雄 {hid}"
                    if self.local == hid:
                        name += " · 我"
                    row = QTreeWidgetItem(heading, [name, grade])
                    row.setData(0, Qt.ItemDataRole.UserRole, hid)
                    row.setForeground(1, QBrush(QColor(_COLORS[grade])))
                    row.setToolTip(0, name)
                    row.setToolTip(1, _TIER_HELP)
                    if self.selecting and not query and h.get("icon"):
                        if hid not in self._icons:
                            path = self.store.icon_path(h["icon"])
                            self._icons[hid] = QIcon(QPixmap(str(path))) if path else QIcon()
                        row.setIcon(0, self._icons[hid])
                    if first is None:
                        first = row
                    if hid == self.local:
                        mine = row
                    if hid == self.preview_id:
                        selected = row
                heading.setExpanded(True)
            self.list.setCurrentItem(selected or mine or first)
        self._preview(selected or mine or first)

    def _preview(self, row, previous=None):
        self.preview_id = row.data(0, Qt.ItemDataRole.UserRole) if row else None
        self._show_details()

    def _detail_version(self):
        if self.preview_id not in self.heroes:
            return None
        return self.store.metadata("hero_" + self.preview_id).get("sha256")

    def _show_details(self):
        hid = self.preview_id
        self._detail_key = self._detail_version()
        if not hid or hid not in self.heroes:
            self.preview.setPlainText("英雄资料待更新" if hid else "请搜索或点击英雄查看预览")
            return
        hero = self.heroes[hid]
        rank = self.ranks.get(hid, {})
        grade = draft_tier(rank.get("rank"), len(self.ranks))
        roles = self.roles.get(hid, frozenset())
        tags_text = " / ".join(value for k, value in _ROLES.items() if k in roles) or "定位待更新"
        detail = self.store.hero_detail(hid)
        top = top_augments(self.store, hid, detail)
        core = next((r["items"] for r in detail.get("builds", {}).get("core", []) if r.get("items")), [])
        equipment = set().union(*(self.equipment.get(i, ()) for i in core))
        style = _style(roles, top, equipment)
        # A bench preview replaces my pick. A teammate preview includes me.
        others = tuple(i for i in self.team if i != hid and (hid in self.team or i != self.local))
        teammates = [p for p in detail.get("partners", []) if p.get("hero") in others and p.get("rank")]
        teammates.sort(key=lambda p: p["rank"])
        parts = [f'<span style="font-size:18px;color:{_COLORS[grade]}"><b>{grade}　{escape(hero["name"])}</b></span>'
                 f'　<span style="color:#a5bdd4">{tags_text}</span>',
                 f'<p>腾讯英雄榜　#{rank.get("rank") or "—"}　胜率 {percent(rank.get("win"))}</p>']

        def line(label, value):
            parts.append(f'<p><b style="color:#edca89">{label}</b>　{escape(value)}</p>')

        if others and (hid in self.bench or hid == self.local):
            before = gaps(others, self.roles)
            after = gaps((*others, hid), self.roles)
            filled = [role for role in before if role not in after] if roles else []
            if filled:
                line("阵容补位", "、".join(filled))
        if teammates:
            line("队内搭档", "、".join(f'{self.heroes.get(p["hero"], {}).get("name", "—")}（搭档榜第{p["rank"]}）'
                                      for p in teammates[:2]))
        else:
            allies = [self.heroes[i]["name"] for p in detail.get("partners", []) if (i := p.get("hero")) in self.heroes]
            line("搭档参考", "、".join(allies[:3]) or "暂无搭档数据")
        if style:
            line("助手流派", style.name + " · " + style.tip)
        elif core:
            line("助手流派", tags_text + " · 围绕核心装备成型")
        line("核心强化", "、".join(self.augments.get(i, {}).get("name", f"强化 {i}") for i in top) or "暂无排名")
        line("核心装备", "、".join(self.items.get(i, {}).get("name", f"ID {i}") for i in core) or "暂无装备数据")
        skills = [r for r in detail.get("skills", []) if sorted(r.get("max", [])) == list("EQW")
                  and type(r.get("pick")) in (float, int) and 0 < r["pick"] <= 1]
        if hid == "523":
            line("加点说明", "升级提升属性，换枪后主手技能随之改变")
            line("玩法提示", "留好荧焰打密集阵容，坠明能留住追击目标")
        elif skills:
            preferred = max(skills, key=lambda r: r["pick"])
            line("常规加点", " → ".join(preferred["max"]) + "　选取率 " + percent(preferred["pick"]))
        else:
            line("常规加点", "暂缺")
        order, tip = priority_for(hid)
        if tip:
            line("玩法提示", f'{order[0]} {spell_names(hid).get(order[0], "")} · {tip}')
        self.preview.setHtml("".join(parts))
