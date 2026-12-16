"""Current round, discovery and personal history. All Qt changes stay on the GUI thread."""
from collections import Counter
from functools import lru_cache
from html import escape
from time import localtime, strftime, monotonic
import threading
from pathlib import Path

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QObject, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QPushButton, QTextBrowser,
                               QVBoxLayout, QWidget, QMessageBox, QSizePolicy, QFileDialog)

from .draft import DraftPanel
from .journal import Journal, stats
from .live import LiveReader
from .shop_advice import ShopAdvisor
from .shop_overlay import shop_guide
from .presentation import CYAN, GOLD, MUTED, RARITY, TEXT, hero_html
from .theme import sigil
from .strategy import PREFERENCES, STYLES, Strategy, review


ROSE = "#ffaaa2"
GAP = "&nbsp;&nbsp;&nbsp;"


def link(action, text, color=CYAN):
    return f'<a style="color:{color};text-decoration:none" href="local:{action}">{text}</a>'


def ink(text, color=MUTED, size=13, bold=False):
    weight = "bold" if bold else "normal"
    return f'<span style="color:{color};font-size:{size}px;font-weight:{weight}">{text}</span>'


@lru_cache(maxsize=16)
def emblem(kind, size=42):
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    sigil(kind, size * 2).save(buffer, "PNG")
    encoded = data.toBase64().data().decode("ascii")
    return f'<img src="data:image/png;base64,{encoded}" width="{size}" height="{size}" valign="middle">'


def panel(title, body="", icon="", right="", accent=GOLD, large=False):
    """Fluid columns also fit the narrow in-game browser."""
    edge = f'style="border-left:3px solid {accent}"'
    lead = f'<td valign="middle" width="{54 if large else 42}" {edge}>{icon}</td>' if icon else ""
    aside = f'<td valign="middle" align="right">{right}</td>' if right else ""
    heading = ink(title, accent, 19 if large else 16, True)
    return (f'<table width="100%" bgcolor="#0c2233" cellspacing="0" cellpadding="10" '
            f'style="margin-bottom:9px">'
            f'<tr>{lead}<td valign="middle" {"" if icon else edge}>{heading}</td>{aside}</tr>'
            + (f'<tr><td colspan="{1 + bool(icon) + bool(right)}" '
               f'style="padding-top:0;border-left:3px solid {accent}">{body}</td></tr>'
               if body else "") + '</table>')


def advice(picks):
    notes = []
    for line in review(picks):
        title, _, tip = line.partition("　")
        if tip:
            notes.append(ink(escape(title), GOLD, 14, True) + "<br>" + ink(escape(tip), TEXT))
        else:
            notes.append(ink(escape(title), ROSE))
    return "<br>".join(notes)


def summary(numbers):
    n, wins, known = numbers
    return f"{n} 局 · {wins}/{known} 胜 · {wins/known:.1%}" if known else f"{n} 局 · 暂无胜负"


def search():
    field = QComboBox()
    field.setEditable(True)
    field.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    field.setMinimumWidth(110)
    field.completer().setFilterMode(Qt.MatchFlag.MatchContains)
    field.lineEdit().setPlaceholderText("输入强化名称")
    field.lineEdit().setClearButtonEnabled(True)
    return field


class Companion(QObject):
    received = Signal(object)

    def __init__(self, c):
        super().__init__(c)
        self.c, self.store, self.tabs = c, c.store, c.view.tabs
        self.pure_mode = getattr(c, 'pure_mode', False)
        self.j = Journal(c.directory)
        self.reader = LiveReader(c.store)
        self.generation = 0
        self.request = None
        self.live = {}
        self.last_live = 0.
        self.received.connect(self.take)
        self.draft = DraftPanel(c.store, pure_mode=self.pure_mode)
        self.draft.guide.clicked.connect(lambda: c.view.select_tile(self.draft.preview_id))
        self.tabs.insertTab(self.tabs.count() - 1, self.draft, "选人")
        self.field, self.find = search(), search()
        self.add = QPushButton("记为已选")
        self.add.setObjectName("primary")
        self.add.setToolTip("补记实际拿到的强化，只看到候选不会计入本局")
        self.add.clicked.connect(self.confirm)
        self.current = self.page("本局", self.field, self.add)
        self.pref = QComboBox()
        for key, name in PREFERENCES.items():
            if not self.pure_mode or key in ("", "star"):
                self.pref.addItem(name, key)
        self.pref.activated.connect(self.preference)
        self.import_button = QPushButton("补充卡名")
        self.import_button.setToolTip("只导入官方榜单中缺失的卡面名称，不会替换已收录的名称或修改排名。")
        self.import_button.clicked.connect(self.import_titles)
        self.atlas = self.page("图鉴", self.find, self.pref, self.import_button)
        self.find.currentTextChanged.connect(self.describe)
        self.reset = QPushButton("清空战绩")
        self.reset.setToolTip("清空本机对局和统计，保留强化偏好与本局记录")
        self.reset.clicked.connect(self.clear)
        self.scope = QComboBox()
        self.scope.addItems(["最近对局与复盘", "英雄统计", "强化统计"])
        self.scope.currentIndexChanged.connect(self.history)
        self.past = self.page("战绩", self.scope, self.reset)
        browsers = [self.current, self.atlas, self.past]
        if not self.pure_mode:
            browsers.append(c.detail.browser)
        for browser in browsers:
            browser.setOpenLinks(False)
            browser.anchorClicked.connect(self.action)
        self.reload()

    def page(self, title, *widgets):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(9)
        row = QHBoxLayout()
        for i, w in enumerate(widgets):
            row.addWidget(w, int(i == 0))
        layout.addLayout(row)
        browser = QTextBrowser()
        browser.setStyleSheet("QTextBrowser { background:#071522; color:#f0f3ed; }")
        browser.document().setDocumentMargin(1)
        layout.addWidget(browser, 1)
        self.tabs.insertTab(self.tabs.count() - 1, widget, title)
        return browser

    def reload(self):
        self.choice_reasons = {}
        self.icon_paths = {}
        self.shop_advisor = None
        self.plan_key = None
        self.strategy = None if self.pure_mode else Strategy(self.store)
        self.cards, self.heroes = self.store.augments(), self.store.heroes()
        self.names = {v["name"]: k for k, v in self.cards.items() if k != "3176"}
        self.missing = sorted(self.store.augment_rank().keys() - self.cards.keys())
        self.import_button.setVisible(bool(self.missing) or any(
            row.get("name_source") == "本地补充" for row in self.cards.values()))
        for field in (self.find, self.field):
            field.blockSignals(True)
            field.clear()
            field.addItems(sorted(self.names))
            field.setCurrentIndex(-1)
            field.blockSignals(False)
        self.draft.refresh(self.c.state)
        self.render()
        self.describe()
        self.history()

    def import_titles(self):
        if self.c.state.in_game or self.c.updating:
            QMessageBox.information(self.c.view, "补充卡名", "请在对局和数据更新结束后导入。")
            return
        filename, _ = QFileDialog.getOpenFileName(self.c.view, "选择完整的本地卡名补充表", "", "JSON (*.json)")
        if not filename:
            return
        try:
            count = self.store.import_titles(Path(filename))
        except (OSError, ValueError, RecursionError):
            QMessageBox.warning(self.c.view, "无法导入", "请核对编号与卡名。只接受榜单内缺失的名称，且不允许重名。")
            return
        self.c.vision.refresh_dictionary()
        self.c.view.reload_heroes()
        self.c.view.set_hero(self.c.active_hero)
        self.reload()
        self.c.notice(f"已应用本地补充表，共 {count} 个卡名。")

    def label(self, aid):
        return escape(self.cards.get(aid, {}).get("name", "强化 " + aid))

    def name(self, hid):
        return escape(self.heroes.get(hid, {}).get("name", "英雄 " + str(hid)))

    def observe(self, state):
        if state is not self.c.state:
            return
        draft = state.phase == "ChampSelect" and state.is_hex
        if draft and not self.draft.selecting:
            self.tabs.setCurrentWidget(self.draft)
        elif not draft and self.draft.selecting and self.tabs.currentWidget() == self.draft:
            self.tabs.setCurrentIndex(0)
        self.draft.refresh(state)
        j = self.j
        before = j.key, j.hero
        enabled = self.c.view.options["history"]
        if state.in_game and state.is_hex and state.game_id:
            hero = state.hero_id
            pick = self.c.manual_shop_pick
            if not hero and pick and pick[:2] == (state.game_root, state.game_id):
                hero = pick[2]
            key = (state.game_root, state.game_id)
            if (key != j.key and j.key and key[0] == j.key[0] and str(j.key[1]).startswith("local-")
                    and not state.game_id.startswith("local-") and j.hero == hero):
                j.key = key
            if hero in self.heroes:
                j.enter(key, hero, state.phase == "InProgress", enabled)
            elif key != j.key:
                j.finish(enabled)
        elif j.key and (not state.in_game or state.queue_id is not None):
            j.finish(enabled)
        if before != (j.key, j.hero):
            self.generation += 1
            self.plan_key = None
            self.choice_reasons = {}
            self.live = {}
            self.c.shop_overlay.set_context({}, [])
            self.c.detail.hide()
            self.render()
            self.history()
            self.describe()
        if (not j.key or self.c.paused or not state.connected or j.hero != self.c.active_hero
                or not state.in_game or not state.is_hex or j.key != (state.game_root, state.game_id)):
            return
        if self.request is not None:
            return
        token = (self.generation, j.hero, monotonic())
        self.request = token

        def poll():
            try:
                data = self.reader.read(token[1])
            except Exception:
                data = {}
            if not self.c.stop.is_set():
                self.received.emit((token, data))

        threading.Thread(target=poll, name="live-summary", daemon=True).start()

    def take(self, packet):
        token, data = packet
        if self.request != token:
            return
        self.request = None
        j, state = self.j, self.c.state
        if (token[:2] != (self.generation, j.hero) or self.c.stop.is_set() or self.c.paused
                or not state.in_game or not state.is_hex or j.key != (state.game_root, state.game_id)
                or self.c.active_hero != j.hero or monotonic() - token[2] > 3):
            return
        picks = set(j.picks), set(j.automatic)
        self.live, self.last_live = data, monotonic()
        j.live(data)
        if self.pure_mode:
            if picks != (set(j.picks), set(j.automatic)):
                self._invalidate_reasons()
            return
        live, picked = self.context(j.hero)
        plan = self.strategy.planner.evaluate(j.hero, picked, live)
        key = (plan.phase, plan.active, plan.priority, plan.formation,
               plan.counter, plan.counter_reason, plan.urgent, plan.responses, tuple(sorted(live.get("items", ()))))
        if self.plan_key != key or picks != (set(j.picks), set(j.automatic)):
            self.plan_key = key
            self._invalidate_reasons()

    def context(self, hero):
        if (self.j.hero != hero or self.j.key != (self.c.state.game_root, self.c.state.game_id)
                or not self.c.state.in_game or not self.c.state.is_hex):
            return {}, []
        live = self.live if monotonic() - self.last_live <= 3 else {}
        team = self.c.state.team_ids
        if (not live.get("allies") and not live.get("ally_items") and len(team) == len(set(team)) == 5
                and hero in team and self.c.state.hero_id == hero):
            live = {**live, "allies": [k for k in team if k != hero]}
        return live, list(self.j.picks)

    def record_choices(self, hero, ids):
        """Keep candidate sightings distinct from confirmed picks."""
        j, state = self.j, self.c.state
        if (not j.key or j.hero != hero or not state.in_game or not state.is_hex
                or j.key != (state.game_root, state.game_id)):
            return
        choices = list(dict.fromkeys(k for k in ids if k in self.cards))
        if choices != j.last_choices:
            j.last_choices = choices
            self._invalidate_reasons()

    def advise(self, rows, hero, ids):
        live, picked = self.context(hero)
        self.strategy.advise(rows, hero, picked, live.get("items", []), self.j.preferences, live=live)
        if (self.j.hero != hero or not self.j.key or not self.c.state.in_game or not self.c.state.is_hex
                or self.j.key != (self.c.state.game_root, self.c.state.game_id)):
            return
        choices = list(dict.fromkeys(k for k in ids if k in self.cards))
        if len(choices) < 2:
            choices = []
        reasons = {}
        if choices and not set(choices).intersection(picked):
            for row in rows:
                if row.get("explanation") and row["id"] in choices:
                    tag = "本轮首选" if row["preferred"] else "可重随" if row.get("reroll") else ""
                    reasons[row["id"]] = tag, row["explanation"]
        if (choices, reasons) != (self.j.last_choices, self.choice_reasons):
            self.j.last_choices, self.choice_reasons = choices, reasons
            self.render()

    def _invalidate_reasons(self):
        # Never recompute from a filtered list. A partial four-card offer can
        # look like a valid three-card group after the pending slot is removed.
        self.choice_reasons = {}
        if self.pure_mode and self.j.key and self.c.active_hero == self.j.hero:
            self.c.shop_overlay.set_context(*self.context(self.j.hero))
        self.render()

    def withdraw_choices(self, revoked):
        if not self.choice_reasons and (revoked is None or not self.j.last_choices):
            return
        if revoked is not None and any(revoked):
            self.j.last_choices = []
            self._invalidate_reasons()
        elif any(tag == "本轮首选" for tag, _ in self.choice_reasons.values()):
            self.choice_reasons = {k: ("" if tag == "本轮首选" else tag, why)
                                   for k, (tag, why) in self.choice_reasons.items()}
            self.render()

    def confirm(self):
        aid = self.names.get(self.field.currentText().strip())
        if aid and self.j.key:
            self.j.change(aid)
            self.field.setCurrentIndex(-1)
            self.field.clearEditText()
            self._invalidate_reasons()

    def preference(self):
        aid = self.names.get(self.find.currentText().strip())
        if not aid:
            return
        key = self.pref.currentData()
        if key:
            self.j.preferences[aid] = key
        else:
            self.j.preferences.pop(aid, None)
        self.j.save()
        self._invalidate_reasons()
        self.describe()

    def action(self, url):
        if url.scheme() != "local":
            return
        verb, _, value = url.path().partition("/")
        j = self.j
        if verb == "view" and value in self.cards:
            self.find.setCurrentText(self.cards[value]["name"])
        elif verb == "all":
            self.find.clearEditText()
        elif verb in ("add", "remove") and value in self.cards and j.key:
            if verb == "add" and value not in j.last_choices:
                return
            j.change(value, verb == "remove")
            self._invalidate_reasons()
        elif verb in ("win", "loss", "undo") and value.isdecimal() and len(value) <= 3 and int(value) < len(j.history):
            j.history[int(value)]["result"] = "" if verb == "undo" else verb
            j.save()
            self.history()
            self.describe()

    def icon(self, key, size=28, hero=False):
        row = (self.heroes if hero else self.cards).get(key, {})
        url = row.get("icon", "")
        if url not in self.icon_paths:
            path = self.store.icon_path(url)
            self.icon_paths[url] = escape(path.resolve().as_uri()) if path else ""
        src = self.icon_paths[url]
        if not src:
            return emblem("hero" if hero else "card", size)
        return f'<img src="{src}" width="{size}" height="{size}" valign="middle">'

    def grid(self, ids, action="view", columns=3):
        """Keep each icon and its label together, including multi-line card names."""
        cells = []
        for k in ids:
            caption = self.label(k)
            icon = self.icon(k)
            if action == "add":
                caption = "＋" + caption
            elif action == "remove" and k not in self.j.automatic:
                caption += " ×"
            if action == "remove" and k in self.j.automatic:
                text = ink(caption, TEXT)
            else:
                text = link(f"{action}/{k}", caption)
                icon = link(f"{action}/{k}", icon)
            cells.append(f'<td width="32" valign="middle">{icon}</td><td valign="middle">{text}</td>')
        if not cells:
            return ""
        rows = ["<tr>" + "".join(cells[i:i + columns]) + "</tr>" for i in range(0, len(cells), columns)]
        return '<table width="100%" cellspacing="0" cellpadding="4">' + "".join(rows) + '</table>'

    def _choices(self, choices):
        if not self.choice_reasons:
            return self.grid(choices, "add", 2)
        rows = []
        for k in choices:
            tag, why = self.choice_reasons.get(k, ("", ""))
            title = link("add/" + k, "＋" + self.label(k))
            if tag:
                title += GAP + ink(tag, GOLD if tag == "本轮首选" else ROSE, 13, True)
            if why:
                title += "<br>" + ink(escape(why), TEXT)
            rows.append(f'<tr><td width="32" valign="middle">{link("add/" + k, self.icon(k))}</td>'
                        f'<td valign="middle">{title}</td></tr>')
        return '<table width="100%" cellspacing="0" cellpadding="4">' + "".join(rows) + '</table>'

    def _build_panel(self, live):
        hero, picks = self.j.hero, self.j.picks
        plan = self.strategy.planner.evaluate(hero, picks, live)
        if not picks and not plan.inventory and not plan.formation and not plan.counter:
            return ""
        lines = []
        if picks or plan.inventory:
            if not self.shop_advisor or self.shop_advisor.hero != hero:
                guide = shop_guide(self.store, hero)
                self.shop_advisor = ShopAdvisor(self.store, hero, guide) if guide else None
            tip = self.shop_advisor.advise(live, picks) if self.shop_advisor else None
            if tip and tip.target:
                target = self.strategy.items[tip.target]["name"]
                lines.append(ink("下一件 · " + escape(target), CYAN, 14, True))
            if tip and tip.note:
                lines.append(ink(escape(tip.note.removeprefix(plan.stage + " · ")), TEXT))
            if tip and tip.counter:
                lines.append(ink(escape(tip.counter), GOLD))
        elif plan.counter:
            name = self.strategy.items[plan.counter]["name"]
            lines.append(ink(escape(plan.counter_reason + " · " + name), GOLD))
        if plan.formation:
            lines.append(ink(escape(plan.formation)))
        return panel("本局出装", "<br>".join(lines), right=ink(plan.stage, CYAN, 13, True)) if lines else ""

    def now(self):
        j = self.j
        if not j.key:
            return "".join((
                panel("等待海克斯对局", ink("进入海克斯大乱斗，确认英雄后就能记录本局强化。", TEXT, 14),
                      emblem("battle"), large=True),
                panel("记下你拿到的强化",
                      ink("在上方搜卡名，点「记为已选」。<br>回到游戏按住 Tab 查看英雄优选、下轮品质和强化联动。"),
                      emblem("card", 32), accent=CYAN),
                panel("查专项统计", ink("先在顶部选英雄。打开「专项统计」看强化胜负、五杀摇滚技能和命运之武器首件。"),
                      emblem("book", 32), accent=CYAN) if self.pure_mode else panel("下一轮怎么选",
                      ink("记下已选强化后，这里会提示可以搭配的卡。<br>"
                          "想提前看搭配，可以去「图鉴」浏览流派和设置偏好。"), emblem("book", 32), accent=CYAN),
            ))
        picks = self.grid(j.picks, "remove", 2)
        if not picks:
            picks = ink("还没记录强化。拿到卡后点最近候选，或在「本局」搜索补记。")
        elif set(j.picks) - set(j.automatic):
            picks += ink("点击带 × 的卡名，撤销手动记录。", MUTED, 12)
        parts = [panel(f"{self.name(j.hero)} · 已选", picks, self.icon(j.hero, 40, hero=True),
                       ink(f"{len(j.picks)} 张", CYAN, 14, True), large=True)]
        choices = [k for k in j.last_choices if k not in j.picks]
        if choices:
            parts.append(panel("最近候选", self._choices(choices),
                               right=ink("只点你在游戏里拿到的卡", MUTED, 12), accent=CYAN))
        if self.pure_mode:
            if "3081" in j.picks:
                parts.append(panel("命运之武器", ink("按 P 打开商店查看本英雄的首件传说装备统计。")))
            return "".join(parts)
        guidance = []
        live, _ = self.context(j.hero)
        if j.hero in self.heroes:
            parts.append(self._build_panel(live))
        if j.picks and j.hero in self.heroes:
            detail = self.store.hero_detail(j.hero)
            ranks = {r["id"]: r["overall_rank"] for r in detail.get("augments", []) if r.get("overall_rank")}
            for _, aid, reason in self.strategy.followups(j.picks, live.get("items", []), j.preferences, ranks):
                guidance.append(ink(self.label(aid), CYAN, 13, True) + GAP + ink(escape(reason), TEXT))
        notes = advice(j.picks)
        if notes or guidance:
            body = "<br>".join(filter(None, (notes, *guidance)))
            parts.append(panel("搭配与后续选择", body))
        return "".join(parts)

    def render(self):
        self.current.setHtml(self.now())
        self.add.setEnabled(bool(self.j.key))
        self.field.setEnabled(bool(self.j.key))
        if self.c.detail.isVisible() and not self.pure_mode:
            self.details()

    def details(self):
        browser = self.c.detail.browser
        y = browser.verticalScrollBar().value() if self.c.detail.isVisible() else 0
        browser.setHtml((self.now() if self.j.key else "") + hero_html(self.store, self.c.active_hero, pure_mode=self.pure_mode))
        browser.verticalScrollBar().setValue(y)

    def describe(self):
        j = self.j
        aid = self.names.get(self.find.currentText().strip())
        self.pref.setEnabled(bool(aid))
        self.pref.setCurrentIndex(max(0, self.pref.findData(j.preferences.get(aid, ""))))
        lines = [ink("保存失败，请检查本地目录写入权限。", ROSE)] if j.dirty else []
        collected = stats(j.history, "picks")
        if aid:
            card = self.cards[aid]
            rarity, tint, _ = RARITY.get(card.get("rarity"), ("强化", GOLD, ""))
            desc = escape(card.get("desc") or "暂时没有这张卡的效果说明。")
            lines.append(panel(self.label(aid), ink(desc, TEXT, 14), self.icon(aid, 44),
                               ink(rarity, tint, 14, True) + GAP + link("all/", "‹ 全部流派"), tint, True))
            hint = {"star": "收藏只作标记，推荐顺序不变。",
                    "boost": "适合本局时，这张卡会优先推荐。遇到冲突仍会提醒你。",
                    "block": "这张卡不会成为本轮首选，依然能看到官方评级。"}
            pref = j.preferences.get(aid)
            if self.pure_mode:
                pref = "star" if pref == "star" else None
            lines.append(panel("个人记录", ink(("已收藏" if pref else "用上方菜单收藏这张卡。") if self.pure_mode else hint.get(pref, "用上方偏好菜单收藏这张卡，或调整它的推荐优先级。")),
                               right=ink(summary(collected.get(aid, (0, 0, 0))), TEXT, 14), accent=CYAN))
        else:
            count = len(collected.keys() & set(self.names.values()))
            lines.append(panel("强化图鉴", ink("点卡名查看效果和个人战绩。想找其他强化？在上方输入名称。"),
                               emblem("book"), ink(f"用过 {count} / {len(self.names)} 张", CYAN, 14, True), large=True))
            if self.missing:
                lines.append(ink("榜单缺少卡名，请更新数据 · " + escape("、".join(self.missing[:30])), ROSE))
            for code, name in PREFERENCES.items():
                if self.pure_mode and code != "star":
                    continue
                picks = [k for k, v in j.preferences.items() if v == code and k in self.cards]
                if picks:
                    lines.append(panel(name, self.grid(picks), accent=CYAN))
        for style in STYLES:
            if aid and aid not in style.cards:
                continue
            group = [k for k in style.cards if k in self.cards]
            if group:
                used = sum(k in collected for k in group)
                lines.append(panel(style.name, ("" if self.pure_mode else ink(style.tip)) + self.grid(group),
                                   right=ink(f"用过 {used} / {len(group)} 张")))
        self.atlas.setHtml("".join(lines))

    def match_panel(self, i, game, pairs):
        result = game["result"]
        status, color = {"win": ("胜利", CYAN), "loss": ("失败", ROSE), "": ("待确认", GOLD)}[result]
        actions = (link(f"undo/{i}", "撤销", MUTED) if result else
                   link(f"win/{i}", "记胜") + GAP + link(f"loss/{i}", "记负", ROSE))
        at = strftime("%m/%d %H:%M", localtime(game["at"])) if game["at"] else ""
        title = self.name(game["hero"]) + GAP + ink(at)
        picks = game["picks"]
        cards = GAP.join(self.icon(k, 23) + "&nbsp;" + self.label(k) for k in picks)
        notes = [ink(cards, TEXT) if cards else ink("这局没有记录强化。"), "" if self.pure_mode else advice(picks)]
        if len(self.j.history) >= 5:
            rare = next((pair for n, k in enumerate(picks) for other in picks[n+1:]
                         if pairs[pair := tuple(sorted((k, other)))] == 1), None)
            if rare:
                notes.append(ink("最近仅搭配过一次" + GAP + " + ".join(map(self.label, rare))))
        return panel(title, "<br>".join(filter(None, notes)), self.icon(game["hero"], 34, hero=True),
                     ink(status, color, 15, True) + GAP + actions, color)

    def history(self):
        j = self.j
        mode = self.scope.currentIndex()
        self.reset.setEnabled(bool(j.history))
        lines = [ink("保存失败，请检查本地目录写入权限。", ROSE)] if j.dirty else []
        if not self.c.view.options["history"]:
            lines.append(panel("已暂停记录新对局", ink("在设置中开启战绩记录后，新对局会保存在本机。")))
        if not j.history:
            lines.append(panel("还没有对局记录", ink("保持助手运行到海克斯对局结束，就能在这里回顾刚才的搭配。", TEXT, 14),
                               emblem("battle"), large=True))
            lines.append(panel("想知道哪套搭配更顺手？",
                               ink("在「本局」记下强化，赛后查看「英雄统计」和「强化统计」。"
                                   "<br>最近 300 局保存在本机，只有确认胜负的对局才计入胜率。"),
                               emblem("book", 32), accent=CYAN))
        else:
            results = Counter(g["result"] for g in j.history)
            known = results["win"] + results["loss"]
            rate = f'{results["win"] / known:.1%}' if known else "—"
            record = f'{results["win"]} 胜{GAP}{results["loss"]} 负{GAP}{results[""]} 待确认'
            lines.append(panel(f"最近 {len(j.history)} 局", ink(record, TEXT, 14) + GAP + ink("仅按已确认胜负计算"),
                               emblem("battle"), ink(f"胜率  {rate}", CYAN, 17, True), large=True))
            if mode:
                counts = stats(j.history, "hero" if mode == 1 else "picks")
                if not counts:
                    lines.append(ink("这些对局还没记录强化。下一局可以在「本局」搜索补记。"))
                for k, values in counts.items():
                    lines.append(panel(self.name(k) if mode == 1 else self.label(k), icon=self.icon(k, 32, mode == 1),
                                       right=ink(summary(values), TEXT, 14), accent=GOLD))
            else:
                pairs = Counter(tuple(sorted((k, other))) for g in j.history for i, k in enumerate(g["picks"])
                                for other in g["picks"][i+1:])
                lines.extend(self.match_panel(i, game, pairs) for i, game in enumerate(j.history))
        y = self.past.verticalScrollBar().value() if mode == getattr(self, "_mode", -1) else 0
        self._mode = mode
        self.past.setHtml("".join(lines))
        self.past.verticalScrollBar().setValue(y)

    def clear(self):
        if QMessageBox.question(self.c.view, "清空战绩", "清空本机历史对局与个人统计？保留强化偏好和本局记录。",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.j.history.clear()
            self.j.save()
            self.history()
            self.describe()
