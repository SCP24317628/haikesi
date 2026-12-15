"""Current round, discovery and personal history. All Qt changes stay on the GUI thread."""
from collections import Counter
from html import escape
from time import localtime, strftime, monotonic
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QPushButton, QTextBrowser,
                               QVBoxLayout, QWidget, QMessageBox, QSizePolicy, QFileDialog)

from .draft import DraftPanel
from .journal import Journal, stats
from .live import LiveReader
from .presentation import hero_html
from .strategy import Strategy, PREFERENCES, STYLES, review


def link(action, text):
    return f'<a style="color:#87d9ff" href="local:{action}">{text}</a>'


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
    field.lineEdit().setPlaceholderText("搜索强化名称")
    field.lineEdit().setClearButtonEnabled(True)
    return field


class Companion(QObject):
    received = Signal(object)

    def __init__(self, c):
        super().__init__(c)
        self.c, self.store, self.tabs = c, c.store, c.view.tabs
        self.j = Journal(c.directory)
        self.reader = LiveReader(c.store)
        self.generation = 0
        self.request = None
        self.live = {}
        self.last_live = 0.
        self.received.connect(self.take)
        self.draft = DraftPanel(c.store)
        self.tabs.insertTab(self.tabs.count() - 1, self.draft, "选人")
        self.field, self.find = search(), search()
        self.add = QPushButton("记为已选")
        self.add.clicked.connect(self.confirm)
        self.current = self.page("本局", self.field, self.add)
        self.pref = QComboBox()
        for key, name in PREFERENCES.items():
            self.pref.addItem(name, key)
        self.pref.activated.connect(self.preference)
        self.import_button = QPushButton("补充卡名")
        self.import_button.setToolTip("只导入官方榜单中缺失的卡面名称，不会替换已收录的名称或修改排名。")
        self.import_button.clicked.connect(self.import_titles)
        self.atlas = self.page("图鉴", self.find, self.pref, self.import_button)
        self.find.currentTextChanged.connect(self.describe)
        self.reset = QPushButton("清空战绩")
        self.reset.clicked.connect(self.clear)
        self.scope = QComboBox()
        self.scope.addItems(["最近对局与复盘", "英雄统计", "强化统计"])
        self.scope.currentIndexChanged.connect(self.history)
        self.past = self.page("战绩", self.scope, self.reset)
        for browser in (self.current, self.atlas, self.past, c.detail.browser):
            browser.setOpenLinks(False)
            browser.anchorClicked.connect(self.action)
        self.reload()

    def page(self, title, *widgets):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        row = QHBoxLayout()
        for i, w in enumerate(widgets):
            row.addWidget(w, int(i == 0))
        layout.addLayout(row)
        browser = QTextBrowser()
        layout.addWidget(browser, 1)
        self.tabs.insertTab(self.tabs.count() - 1, widget, title)
        return browser

    def reload(self):
        self.strategy = Strategy(self.store)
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
        before = list(j.picks)
        self.live, self.last_live = data, monotonic()
        j.live(data)
        if before != j.picks:
            self.render()

    def context(self, hero):
        if (self.j.hero != hero or self.j.key != (self.c.state.game_root, self.c.state.game_id)
                or not self.c.state.in_game or not self.c.state.is_hex):
            return {}, []
        return (self.live if monotonic() - self.last_live <= 3 else {}), list(self.j.picks)

    def advise(self, rows, hero, ids):
        live, picked = self.context(hero)
        if (self.j.hero == hero and self.j.key and any(ids) and self.c.state.in_game
                and self.j.key == (self.c.state.game_root, self.c.state.game_id)):
            choices = [k for k in ids if k in self.cards]
            if len(choices) >= 2 and choices != self.j.last_choices:
                self.j.last_choices = choices
                self.render()
        self.strategy.advise(rows, hero, picked, live.get("items", []), self.j.preferences)

    def confirm(self):
        aid = self.names.get(self.field.currentText().strip())
        if aid and self.j.key:
            self.j.change(aid)
            self.field.setCurrentIndex(-1)
            self.field.clearEditText()
            self.render()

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
            self.render()
        elif verb in ("win", "loss", "undo") and value.isdecimal() and len(value) <= 3 and int(value) < len(j.history):
            j.history[int(value)]["result"] = "" if verb == "undo" else verb
            j.save()
            self.history()
            self.describe()

    def now(self):
        j = self.j
        if not j.key:
            return ("<h2>等待海克斯对局</h2><p>进入游戏并确认英雄后，可以在这里记录已选强化。"
                    "客户端未提供选取结果时，按局内详情快捷键点选刚才拿到的卡，也可以在上方搜索补记。</p>"
                    "<p>助手只给出建议，不替你选卡或重随。</p>")
        picked = "　".join(self.label(k) if k in j.automatic else link("remove/" + k, self.label(k) + " ×")
                           for k in j.picks)
        choices = "　".join(link("add/" + k, "＋" + self.label(k)) for k in j.last_choices if k not in j.picks)
        lines = [f'<h3>{self.name(j.hero)} · 本局强化</h3>', f'<p>{picked or "尚未确认"}</p>']
        if choices:
            lines.append(f'<p>最近候选 · 仅点击实际选中的强化<br>{choices}</p>')
        lines.extend(f'<p style="color:#f2cf87">{escape(t)}</p>' for t in review(j.picks))
        for style in STYLES:
            if set(j.picks).intersection(style.cards):
                left = [self.label(k) for k in style.cards if k not in j.picks and k in self.cards]
                if left:
                    lines.append(f'<p>{style.name} · 留意 {" / ".join(left[:3])}</p>')
        lines.append('<p style="color:#9ba9bb">× 可撤销手动记录。候选不会自动计为已选。</p>')
        return "".join(lines)

    def render(self):
        self.current.setHtml(self.now())
        self.add.setEnabled(bool(self.j.key))
        self.field.setEnabled(bool(self.j.key))
        if self.c.detail.isVisible():
            self.details()

    def details(self):
        browser = self.c.detail.browser
        y = browser.verticalScrollBar().value() if self.c.detail.isVisible() else 0
        browser.setHtml((self.now() if self.j.key else "") + hero_html(self.store, self.c.active_hero))
        browser.verticalScrollBar().setValue(y)

    def describe(self):
        j = self.j
        aid = self.names.get(self.find.currentText().strip())
        self.pref.setEnabled(bool(aid))
        self.pref.setCurrentIndex(self.pref.findData(j.preferences.get(aid, "")))
        def show(k):
            return link("view/" + k, self.label(k))
        lines = ["<p>保存失败，请检查本地目录写入权限。</p>"] if j.dirty else []
        collected = stats(j.history, "picks")
        if aid:
            lines += [link("all/", "‹ 全部流派"), f"<h2>{self.label(aid)}</h2>",
                      escape(self.cards[aid].get("desc") or "暂无效果说明"),
                      f"<p>个人记录　{summary(collected.get(aid, (0, 0, 0)))}</p>",
                      "<p>右上角可以收藏、提高推荐优先级或屏蔽首选。收藏只作标记。</p>"]
        else:
            lines += [f"<h2>强化图鉴　{len(collected.keys() & set(self.names.values()))} / {len(self.names)}</h2>",
                      "搜索名称查看效果与个人记录，或点选下方流派中的强化设置偏好。"]
            if self.missing:
                lines.append("<p>榜单缺少卡名，请更新数据 · " + escape("、".join(self.missing[:30])) + "</p>")
            for code, name in PREFERENCES.items():
                picks = [show(k) for k, v in j.preferences.items() if v == code]
                if picks:
                    lines.append(f'<p>{name}　{"　".join(picks)}</p>')
        for style in STYLES:
            if aid and aid not in style.cards:
                continue
            group = "　".join(show(k) for k in style.cards if k in self.cards)
            lines.append(f'<h3 style="color:#f3cf88">{style.name}</h3>{style.tip}<p>{group}</p>')
        self.atlas.setHtml("".join(lines))

    def history(self):
        j = self.j
        self.reset.setEnabled(bool(j.history))
        lines = ["<p>保存失败，请检查本地目录写入权限。</p>"] if j.dirty else []
        if not self.c.view.options["history"]:
            lines.append("<p>已暂停记录新对局，可在设置中恢复。</p>")
        lines.append("<p>本机最近 300 局 · 胜率只统计已确认胜负的场次，可手动补记或撤销。</p>")
        if not j.history:
            lines.append("<h3>还没有已结束的对局</h3><p>助手需运行到对局结束。离开游戏后，在这里查看流派和强化搭配。</p>")
        mode = self.scope.currentIndex()
        if mode:
            counts = stats(j.history, "hero" if mode == 1 else "picks")
            for k, values in counts.items():
                lines.append(f"<p><b>{self.name(k) if mode == 1 else self.label(k)}</b>　{summary(values)}</p>")
        else:
            pairs = Counter(tuple(sorted((k, other))) for g in j.history for i, k in enumerate(g["picks"])
                            for other in g["picks"][i+1:])
            for i, game in enumerate(j.history):
                at = strftime("%m/%d %H:%M", localtime(game["at"])) if game["at"] else ""
                status = {"win": "胜利", "loss": "失败", "": "待确认"}[game["result"]]
                actions = link(f"undo/{i}", "撤销") if game["result"] else link(f"win/{i}", "记胜") + "　" + link(f"loss/{i}", "记负")
                picks = game["picks"]
                lines.append(f'<h3 style="color:#f3cf88">{at}　{self.name(game["hero"])}　{status}　{actions}</h3>')
                lines.append("　/　".join(self.label(k) for k in picks) or "未记录强化")
                lines.extend(f"<p>{escape(t)}</p>" for t in review(picks))
                if len(j.history) >= 5:
                    rare = next((pair for n, k in enumerate(picks) for other in picks[n+1:]
                                 if pairs[pair := tuple(sorted((k, other)))] == 1), None)
                    if rare:
                        lines.append("<p>个人少见组合 · 本机仅一次　" + " + ".join(map(self.label, rare)) + "</p>")
        y = self.past.verticalScrollBar().value() if self.scope.currentIndex() == getattr(self, "_mode", -1) else 0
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
