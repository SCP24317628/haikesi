"""Champion-select previews and local details. Never changes picks."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, QSize, QSignalBlocker, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QIcon, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QTextBrowser,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .draft_advice import ROLES, bench_order, keystone_hint, lineup, primary_roles
from .draft_chat import ready
from .quickplay import quickplay
from .hero_search import HeroSearch
from .pentakill import priority_for, spell_names
from .presentation import CARD, CYAN, GOLD, MUTED, TEXT, artwork, heading, recommendations
from .recommendation import top_augments
from .runtime import percent
from .strategy import STYLES, tags


_COLORS = {"S": "#ff465d", "A": "#ffca54", "B": "#36eea4", "C": "#c4d8ef", "—": "#9ba9bb"}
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
    report_requested = Signal()

    def __init__(self, store, *, pure_mode=False):
        super().__init__()
        self.pure_mode = pure_mode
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
        self.status.setStyleSheet(f"color:{GOLD};background:{CARD};border-left:3px solid {CYAN};"
                                  "font-weight:600;padding:8px 10px")
        outer.addWidget(self.status)
        self.report_bar = QWidget()
        self.report_bar.hide()
        bar = QHBoxLayout(self.report_bar)
        bar.setContentsMargins(0, 1, 0, 1)
        self.report_status = QLabel()
        self.report_status.setTextFormat(Qt.TextFormat.PlainText)
        self.report_status.setWordWrap(True)
        self.report_status.setObjectName("muted")
        bar.addWidget(self.report_status, 1)
        self.report_detail_button = QPushButton("查看战绩")
        self.report_detail_button.setObjectName("link")
        self.report_detail_button.setToolTip("查看己方近期战绩，仅自己可见")
        self.report_detail_button.setCheckable(True)
        self.report_detail_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.report_detail_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.report_detail_button.toggled.connect(self._toggle_report_detail)
        self.report_detail_button.hide()
        bar.addWidget(self.report_detail_button)
        # Keep the programmatic trigger out of the layout and keyboard focus order.
        self.report_button = QPushButton(self.report_bar)
        self.report_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.report_button.hide()
        self.report_button.clicked.connect(self.report_requested)
        outer.addWidget(self.report_bar)
        self._report_detail_key = None
        self.report_detail = QTextBrowser()
        self.report_detail.setAccessibleName("选人战绩详情")
        self.report_detail.setOpenLinks(False)
        self.report_detail.setOpenExternalLinks(False)
        self.report_detail.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.report_detail.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.report_detail.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.report_detail.setStyleSheet(f"QTextBrowser{{background:{CARD};color:{TEXT};"
                                        f"border:1px solid #244657;border-left:3px solid {GOLD};padding:4px 7px}}")
        self.report_detail.hide()
        outer.addWidget(self.report_detail, 1)
        self._report_enabled, self._report_registered, self._report_games = True, True, 50
        self._report_busy = self._report_ready = False
        self._report_key = None
        self._report_message = ""
        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.timeout.connect(self.report_feedback)
        body = QHBoxLayout()
        outer.addLayout(body, 2)
        left = QVBoxLayout()
        body.addLayout(left, 1)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("英雄名、称号、俗称或拼音")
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
        self.list.setIconSize(QSize(29, 29))
        self.list.setMinimumWidth(166)
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.list.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.list.setColumnWidth(1, 32)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setStyleSheet("QTreeWidget{background:#071522;border:1px solid #244657;outline:0}"
                                "QTreeWidget::item{height:38px;padding:0 4px;border-bottom:1px solid #112c3c}"
                                "QTreeWidget::item:hover{background:#123043}"
                                "QTreeWidget::item:selected{background:#195066;color:#f0f3ed}")
        self.list.currentItemChanged.connect(self._preview)
        self._last_query = ""
        left.addWidget(self.list, 1)
        self.preview = QTextBrowser()
        self.preview.setOpenLinks(False)
        self.preview.setOpenExternalLinks(False)
        self.preview.setStyleSheet("QTextBrowser{background:#071522;border:0;padding:0 3px}")
        body.addWidget(self.preview, 2)
        footer = QLabel("点头像只预览，不会换人。字母评级按腾讯英雄榜名次划分。" if self.pure_mode else "点头像只预览，不会换人。补位按主要定位判断，字母评级看腾讯英雄榜。")
        footer.setObjectName("muted")
        footer.setWordWrap(True)
        footer.setToolTip(_TIER_HELP)
        foot = QHBoxLayout()
        foot.addWidget(footer, 1)
        self.guide = QPushButton("查看英雄攻略  ›")
        self.guide.setObjectName("link")
        self.guide.setCursor(Qt.CursorShape.PointingHandCursor)
        self.guide.hide()
        foot.addWidget(self.guide)
        outer.addLayout(foot)
        self.refresh(None)

    def set_report_detail(self, text):
        """Keep only the current selection's detailed report, collapsed until requested."""
        self.report_detail_button.setChecked(False)
        self.report_detail.clear()
        if not (self._report_enabled and self._report_detail_key and text and text.strip()):
            self.report_detail_button.hide()
            self._sync_report_bar()
            return
        self.report_detail.setPlainText(text)
        document = self.report_detail.document()
        for index in range(document.blockCount()):
            block = document.findBlockByNumber(index)
            if index and not block.text().startswith(("阵容分析", "搭配建议")):
                continue
            cursor = QTextCursor(block)
            cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
            style = QTextCharFormat()
            style.setForeground(QColor(CYAN if index else GOLD))
            cursor.mergeCharFormat(style)
        # Keep the preview usable on small windows. Longer reports scroll independently.
        self.report_detail.setMaximumHeight(self.report_detail.fontMetrics().lineSpacing() * document.blockCount() + 26)
        self.report_detail.verticalScrollBar().setValue(0)
        self.report_detail_button.show()
        self._sync_report_bar()

    def _toggle_report_detail(self, expanded):
        self.report_detail_button.setText("收起战绩" if expanded else "查看战绩")
        self.report_detail.setVisible(expanded)

    def _sync_report_bar(self):
        has_content = bool(self._report_message) or not self.report_detail_button.isHidden()
        self.report_bar.setVisible(self._report_key is not None and self._report_enabled and has_content)

    def configure_report(self, enabled, registered, games):
        if not enabled or games != self._report_games:
            self.set_report_detail("")
        self._report_enabled, self._report_registered, self._report_games = enabled, registered, games
        if not enabled or not self._report_busy:
            self.report_feedback("")

    def set_report_shortcut(self, registered):
        if registered != self._report_registered:
            self._report_registered = registered
            if not self._report_busy:
                self.report_feedback("")

    def report_feedback(self, text="", busy=False):
        self._feedback_timer.stop()
        self._report_message, self._report_busy = text, busy
        self.report_button.setEnabled(self._report_enabled and self._report_ready and not busy)
        self.report_status.setText(text)
        self._sync_report_bar()
        if text and not busy:
            self._feedback_timer.start(8000)

    def refresh(self, state):
        selecting = bool(state and state.phase == "ChampSelect" and state.is_hex)
        report_key = (state.game_root, state.game_id, state.queue_id, state.draft_room) if selecting else None
        changed = report_key != self._report_key
        self._report_key = report_key
        report_ready = bool(selecting and ready(state))
        # A chat room may stay open even after a hero swap or a change in seats.
        detail_key = (report_key, state.custom_game, state.draft_seats, state.hero_id,
                      tuple(state.team_ids)) if report_ready else None
        if detail_key != self._report_detail_key:
            self._report_detail_key = detail_key
            self.set_report_detail("")
        if changed or self._report_ready != report_ready:
            self._report_ready = report_ready
            self.report_feedback("" if changed else self._report_message, self._report_busy and not changed)
        team = tuple(dict.fromkeys(map(str, state.team_ids))) if selecting else ()
        bench = tuple(dict.fromkeys(str(k) for k in state.bench_ids if str(k) not in team)) if selecting else ()
        local = str(state.hero_id) if selecting and state.hero_id else None
        version = tuple(self.store.metadata(k).get("sha256")
                        for k in ("heroes", "hero_rank", "augments", "items"))
        # Partner ranks can be refreshed independently of the static hero dictionary.
        relevant = (*bench, local) if not self.pure_mode and local and len(team) == 5 else ()
        dates = tuple(self.store.metadata("hero_" + i).get("sha256")
                      for i in relevant if i.isascii() and i.isdecimal() and not i.startswith("0"))
        key = (version, selecting, team, bench, local, dates, state.game_id if selecting else "")
        self.guide.setVisible(not (state and (state.hero_id or state.in_game or state.phase in ("ChampSelect", "GameStart", "Reconnect"))))
        if key == self._key:
            if self.preview_id and self._detail_key != self._detail_version():
                self._show_details()
            return
        if self._version != version:
            self.heroes = self.store.heroes()
            self.ranks = self.store.hero_rank()
            self.index = HeroSearch(self.heroes, order=lambda hid: self._rank(hid) or 100000)
            self.augments = self.store.augments()
            self.items = self.store.items()
            self.roles = tags(self.store, "heroes", "hero", "heroId", "roles")
            self.primary = primary_roles(self.store)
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
        partners = {}
        for i in relevant:
            if i in self.heroes:
                rows = self.store.hero_detail(i).get("partners", ())
                partners[i] = [p["hero"] for p in sorted(rows, key=lambda p: p.get("rank") or 999)
                               if p.get("rank") and p.get("hero") in self.heroes]
        known = {k: self.primary[k] for k in (*team, *bench) if k in self.heroes and k in self.primary}
        self.fits = {} if self.pure_mode else lineup(team, bench, local, known, partners)
        self.ordered = bench_order(bench, self.fits, self.ranks)
        self.suggested = None
        if not selecting:
            hint = "英雄预览　进入海克斯大乱斗选人后，自动同步队伍和备选席"
        elif self.pure_mode:
            hint = "选人中　点头像查看英雄资料、搭档和常见装备"
        elif len(team) != 5 or local not in team:
            hint = "选人中　等队伍选齐后推荐补位，点头像可先看连招和出装"
        elif not self.fits:
            hint = "选人中　部分英雄定位待更新，暂不推荐换人"
        else:
            missing = gaps(team, {i: {self.primary[i]} for i in team})
            hint = "当前阵容　" + ("可补 " + "、".join(missing) if missing else "坦克、射手、法师和辅助均已覆盖")
            best = self.ordered[0] if self.ordered else None
            if best in self.fits and self.fits[best].score > max(0, self.fits[local].score):
                self.suggested = best
                hint = f"备选优先　{self.heroes[best]['name']}　·　{self._fit_text(best)}"
            elif self.fits[local].score > 0:
                hint += f"　·　可保留 {self.heroes[local]['name']}"
            elif best in self.fits:
                hint += "　·　备选没有明显补位优势"
        self.status.setText(hint)
        self._populate()

    def _fit_text(self, hid):
        fit = self.fits[hid]
        if fit.partner:
            partner = self.heroes[fit.partner]["name"]
            return f"{fit.reason}，可搭配{partner}"
        return fit.reason

    def _rank(self, hid):
        return self.ranks.get(hid, {}).get("rank")

    def _populate(self):
        query = self.search.text().strip().casefold()
        if query or not self.selecting:
            ids = self.index.find(query)
            groups = [("搜索结果" if query else "全部英雄", ids)]
        else:
            groups = [("己方英雄", self.team), ("备选席", self.ordered)]
        selected = first = mine = None
        with QSignalBlocker(self.list):
            self.list.clear()
            for title, ids in groups:
                heading = QTreeWidgetItem(self.list, [f"{title}  {len(ids)}"])
                heading.setFlags(Qt.ItemFlag.ItemIsEnabled)
                heading.setForeground(0, QBrush(QColor(GOLD)))
                heading.setBackground(0, QBrush(QColor(CARD)))
                heading.setFirstColumnSpanned(True)
                for hid in ids:
                    h = self.heroes.get(hid, {})
                    grade = draft_tier(self._rank(hid), len(self.ranks))
                    name = h.get("name") or f"英雄 {hid}"
                    if self.local == hid:
                        name += " · 我"
                    elif hid == self.suggested:
                        name = "优先 · " + name
                    row = QTreeWidgetItem(heading, [name, grade])
                    if hid == self.suggested:
                        row.setForeground(0, QBrush(QColor(CYAN)))
                    row.setData(0, Qt.ItemDataRole.UserRole, hid)
                    row.setForeground(1, QBrush(QColor(_COLORS[grade])))
                    font = row.font(1)
                    font.setBold(True)
                    row.setFont(1, font)
                    row.setTextAlignment(1, Qt.AlignmentFlag.AlignCenter)
                    row.setToolTip(0, name + ("　" + self._fit_text(hid) if hid in self.fits else ""))
                    row.setToolTip(1, _TIER_HELP)
                    if h.get("icon"):
                        if hid not in self._icons:
                            path = self.store.icon_path(h["icon"])
                            self._icons[hid] = QIcon(str(path)) if path else QIcon()
                        row.setIcon(0, self._icons[hid])
                    if first is None:
                        first = row
                    if hid == self.local:
                        mine = row
                    if hid == self.preview_id:
                        selected = row
                heading.setExpanded(True)
            choice = first if query and query != self._last_query else selected or mine or first
            self.list.setCurrentItem(choice)
        self._last_query = query
        self._preview(choice)

    def _preview(self, row, previous=None):
        self.preview_id = row.data(0, Qt.ItemDataRole.UserRole) if row else None
        self.guide.setEnabled(self.preview_id in self.heroes)
        self._show_details()

    def _detail_version(self):
        if self.preview_id not in self.heroes:
            return None
        return self.store.metadata("hero_" + self.preview_id).get("sha256")

    def _show_details(self):
        hid = self.preview_id
        self._detail_key = self._detail_version()
        if not hid or hid not in self.heroes:
            hint = "没找到英雄，试试英雄名、称号或俗称。" if self.search.text().strip() else "请搜索或点击英雄查看预览"
            self.preview.setPlainText("英雄资料待更新" if hid else hint)
            return
        hero = self.heroes[hid]
        rank = self.ranks.get(hid, {})
        grade = draft_tier(rank.get("rank"), len(self.ranks))
        roles = self.roles.get(hid, frozenset())
        tags_text = " / ".join(value for k, value in ROLES.items() if k in roles) or "定位待更新"
        detail = self.store.hero_detail(hid)
        top = top_augments(self.store, hid, detail)
        core = next((r["items"] for r in detail.get("builds", {}).get("core", []) if r.get("items")), [])
        equipment = set().union(*(self.equipment.get(i, ()) for i in core))
        style = None if self.pure_mode else _style(roles, top, equipment)
        # A bench preview replaces my pick. A teammate preview includes me.
        others = tuple(i for i in self.team if i != hid and (hid in self.team or i != self.local))
        teammates = [p for p in detail.get("partners", []) if p.get("hero") in others and p.get("rank")]
        teammates.sort(key=lambda p: p["rank"])
        parts = [f'<table width="100%" cellspacing="0" cellpadding="6"><tr bgcolor="{CARD}">'
                 f'<td width="56">{artwork(self.store, hero, 54)}</td>'
                 f'<td style="vertical-align:middle"><b style="color:{TEXT};font-size:18px">{escape(hero["name"])}</b>'
                 f'<br><span style="color:{MUTED}">{tags_text}</span></td>'
                 f'<td align="right" style="vertical-align:middle"><b style="color:{_COLORS[grade]};font-size:24px">{grade}</b>'
                 f'&nbsp;&nbsp;</td></tr></table>'
                 f'<p style="color:{MUTED};margin:6px">腾讯英雄榜&nbsp;&nbsp;<b style="color:{GOLD}">#{rank.get("rank") or "—"}</b>'
                 f'&nbsp;&nbsp;&nbsp;胜率&nbsp;&nbsp;<b style="color:{CYAN}">{percent(rank.get("win"))}</b></p>']

        def line(label, value):
            parts.append(f'<p style="margin:8px 4px;color:{TEXT}"><b style="color:{GOLD}">{label}</b>'
                         f'&nbsp;&nbsp;&nbsp;{escape(value)}</p>')

        if hid in self.fits:
            reason = self.fits[hid].reason
            if hid != self.local and self.primary[hid] != self.primary[self.local]:
                role = self.primary[self.local]
                if role in ("tank", "support", "mage", "marksman") and not any(
                        self.primary[i] == role for i in self.team if i != self.local):
                    reason += f" · 换后会缺{ROLES[role]}"
            line("阵容补位", reason)
        combo, fight = quickplay(hid)
        if combo:
            line("连招技巧", combo)
        if fight:
            line("玩法提示", fight)
        skills = [r for r in detail.get("skills", []) if sorted(r.get("max", [])) == list("EQW")
                  and type(r.get("pick")) in (float, int) and 0 < r["pick"] <= 1]
        if hid == "523":
            line("加点说明", "升级提升属性，换枪后主手技能随之改变")
        elif skills:
            preferred = max(skills, key=lambda r: r["pick"])
            line("常规加点", " → ".join(preferred["max"]) + "　选取率 " + percent(preferred["pick"]))
        else:
            line("常规加点", "暂缺")
        if hint := keystone_hint(detail, self.augments):
            line("局内基石", hint)
        if teammates:
            line("队内搭档", "、".join(f'{self.heroes.get(p["hero"], {}).get("name", "—")}（搭档榜第{p["rank"]}）'
                                      for p in teammates[:2]))
        else:
            allies = [self.heroes[i]["name"] for p in detail.get("partners", []) if (i := p.get("hero")) in self.heroes]
            line("搭档参考", "、".join(allies[:3]) or "暂无搭档数据")
        if style:
            line("助手流派", style.name + " · " + style.tip)
        elif core and not self.pure_mode:
            line("助手流派", tags_text + " · 围绕核心装备成型")
        parts.extend([heading("核心强化"), recommendations(self.store, top, self.augments) or "暂无排名"])
        if core:
            parts.append(heading("核心装备"))
            parts.append('<table width="100%" cellspacing="4" cellpadding="4"><tr>')
            for key in core:
                item = self.items.get(key, {})
                title = escape(item.get("name") or f"未知装备 {key}")
                parts.append(f'<td bgcolor="{CARD}" align="center" style="color:{TEXT}">'
                             f'{artwork(self.store, item, 32)}<br>{title}</td>')
            parts.append('</tr></table>')
        else:
            line("核心装备", "暂无装备数据")
        if self.pure_mode:
            line("五杀摇滚", "在「专项统计」选择此英雄，可查看各技能的持有战绩。")
            self.preview.setHtml("".join(parts))
            return
        order, tip = priority_for(hid)
        if tip:
            line("五杀摇滚", f'{" → ".join(order)} · {spell_names(hid).get(order[0], "")} · {tip}')
        self.preview.setHtml("".join(parts))
