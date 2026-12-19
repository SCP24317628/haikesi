"""Desktop entry point and strictly offline, non-game diagnostic commands."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from . import APP_TITLE, __version__

MODEL_HASHES = {
    "PP-OCRv6_det_small.onnx": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    "PP-OCRv6_rec_small.onnx": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
}


def _qt():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication, QFontDatabase, QFont, QIcon
    from PySide6.QtWidgets import QApplication
    from .theme import STYLE
    from .runtime import resources
    # Qt 6 enables per-monitor-v2 awareness before creating its native windows.
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    application = QApplication.instance() or QApplication(["Haikesi"])
    application.setApplicationName("Haikesi")
    application.setApplicationDisplayName(APP_TITLE)
    application.setApplicationVersion(__version__)
    application.setOrganizationName("HaikesiPure")
    application.setWindowIcon(QIcon(str(resources() / "haikesi.ico")))
    # Qt's offscreen plugin does not enumerate Windows fonts. Load the existing
    # system font explicitly for diagnostic rendering; nothing is downloaded or
    # copied into the software distribution.
    if not QFontDatabase.families():
        font_directory = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for filename in ("msyh.ttc", "msyhbd.ttc"):
            if (font_directory / filename).is_file():
                QFontDatabase.addApplicationFont(str(font_directory / filename))
    application.setFont(QFont("Microsoft YaHei UI", 10))
    application.setStyleSheet(STYLE)
    return application


def _block_network() -> dict:
    """Permanent process-local guard, only installed for short diagnostic runs."""
    state = {"attempts": [], "blocked_socket_creations": 0}
    def guard(event, _args):
        if event == "socket.__new__":
            # urllib3 checks IPv6 availability at import. Refuse even that local
            # probe with the OSError it expects, without mistaking construction
            # for an outbound data request.
            state["blocked_socket_creations"] += 1
            raise OSError("离线自检禁止创建 socket")
        if event.startswith("socket.") and event != "socket.gethostname":
            state["attempts"].append(event)
            raise OSError("离线自检禁止所有 socket 网络操作")
    sys.addaudithook(guard)
    return state


def _snapshot_check(store, resource_dir: Path) -> dict:
    from PIL import Image
    from .pentakill import priority_for, spell_names
    from .recommendation import recommend
    from .aramhex import pentakill_stats
    root = resource_dir / "tencent"
    manifest = json.loads((root / "snapshot_manifest.json").read_text(encoding="utf-8"))
    if manifest.get("complete") is not True:
        raise ValueError("随包腾讯快照未完整采集")
    verified = 0
    for name, entry in manifest["resources"].items():
        if Path(name).name != name:
            raise ValueError("快照清单包含无效路径")
        data = (root / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError("腾讯资源哈希不匹配：" + name)
        verified += 1
    heroes = store.heroes()
    if not heroes or len(heroes) != manifest["heroes"]:
        raise ValueError("离线英雄字典不完整")
    dictionary = store.augments()
    ranked = set(store.augment_rank())
    spells = json.loads((resource_dir / "spell_names.json").read_bytes())
    priorities = json.loads((resource_dir / "pentakill_priorities.json").read_bytes())
    if not isinstance(spells, dict) or spells.keys() != heroes.keys():
        raise ValueError("五杀乐队技能表与随包英雄字典不一致")
    # Aphelios has a different ability system. Show names only, never a default order.
    if ("523" not in heroes or not isinstance(priorities, dict)
            or priorities.keys() != heroes.keys() - {"523"}):
        raise ValueError("五杀乐队建议应覆盖除厄斐琉斯以外的所有英雄")
    # Use noncanonical column orders so a position-based recommendation fails.
    offers = [(["3172", "3170", "3171"], "EQW"),
              (["3171", "3173", "3170", "3172"], "WRQE")]
    for hero_id in heroes:
        if not store.metadata("hero_" + hero_id):
            raise ValueError("离线英雄详情缺失：" + hero_id)
        ranked.update(row["id"] for row in store.hero_detail(hero_id)["augments"])
        names = spell_names(hero_id)
        if not names or names != spells[hero_id]:
            raise ValueError("五杀乐队技能名不完整：" + hero_id)
        order, reason = priority_for(hero_id)
        if hero_id == "523":
            if order or reason:
                raise ValueError("厄斐琉斯应仅显示技能名")
        elif (sorted(order) != list("EQW") or not reason.strip()
              or priorities[hero_id] != {"order": order, "reason": reason}):
            raise ValueError("五杀乐队建议缺失或无效：" + hero_id)
        ranks = {key: rank for rank, key in enumerate(order, 1)}
        stats = pentakill_stats(hero_id)
        for ids, keys in offers:
            current = recommend(store, hero_id, ids, pure_mode=True)
            if (len(current) != len(keys) or any(
                    row.get("skill_key") != key or row.get("skill_name") != names[key]
                    or row.get("preferred") or row.get("skill_priority")
                    or row.get("holder_stats") != stats.get(key)
                    for row, key in zip(current, keys))):
                raise ValueError("五杀乐队专项统计与当前英雄技能不符：" + hero_id)
            # Keep the original offline editorial table integrity check as well.
            rows = store.recommend(hero_id, ids)
            preferred = [row.get("skill_key") for row in rows if row["preferred"]]
            if len(rows) != len(keys) or preferred != list(order[:1]):
                raise ValueError("五杀乐队首选不唯一或与建议不符：" + hero_id)
            for row, key in zip(rows, keys):
                if (row.get("skill_key") != key or row.get("skill_name") != names[key]
                        or row.get("skill_priority") != ranks.get(key)):
                    raise ValueError(f"五杀乐队技能键、名称或顺序不符：{hero_id} {key}")
    missing = sorted(aid for aid in ranked if not dictionary.get(aid, {}).get("name"))
    if missing:
        raise ValueError("榜单中存在未收录的强化名称：" + ", ".join(missing))
    urls = store.referenced_icons()
    for url in urls:
        icon = store.icon_path(url)
        if icon is None:
            raise ValueError("离线图标缺失或哈希错误")
        with Image.open(icon) as picture:
            picture.verify()
    return {"resources": verified, "heroes": len(heroes), "hero_details": len(heroes),
            "pentakill": {"heroes": len(spells), "spell_names": sum(map(len, spells.values())),
                          "priorities": len(priorities), "names_only": ["523"],
                          "offers_checked": len(heroes) * len(offers)},
            "hero_rank": len(store.hero_rank()), "augment_rank": len(store.augment_rank()),
            "augments": len(dictionary), "ranked_titles": len(ranked),
            "items": len(store.items()), "icons": len(urls)}


def _ocr_check(resource_dir: Path, store, directory: Path) -> dict:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    from .vision.ocr import OCR
    for filename, expected in MODEL_HASHES.items():
        actual = hashlib.sha256((resource_dir / "models" / filename).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError("OCR 模型哈希不匹配：" + filename)
    started = time.perf_counter()
    engine = OCR(resource_dir / "models")
    blanks = engine.detect(np.full((96, 480, 3), 255, dtype=np.uint8), max_upscale=1)
    if blanks:
        raise ValueError("空白图像出现文字识别结果")
    # Use Windows' existing font; no font download or font redistribution.
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyh.ttc"
    if not font_path.is_file():
        raise FileNotFoundError("Windows 中文字体 msyh.ttc 不可用，无法完成合成文字自检")
    target = "珠光莲花"
    font = ImageFont.truetype(str(font_path), 42)
    picture = Image.new("RGB", (240, 80), "white")
    ImageDraw.Draw(picture).text((14, 8), target, fill="black", font=font)
    text, confidence = engine.recognize(np.asarray(picture)[:, :, ::-1].copy())
    if text.replace(" ", "") != target:
        raise ValueError("合成中文标题 OCR 结果不匹配")
    # Check the frozen title matcher and UI with synthetic cards only. Never
    # create a game client, capture session or real overlay during diagnostics.
    from .app import pick_text
    from .recognition import RecognitionEngine
    from .vision.detector import Calibration
    size = (1920, 1080)
    font = ImageFont.truetype(str(font_path), 30)
    recognizer = RecognitionEngine(store.augments(), resource_dir / "models", directory, ocr=engine)

    def replay(hero_id, titles, ids):
        scene = Image.new("RGB", size, (25, 35, 48))
        draw = ImageDraw.Draw(scene)
        for title, (left, top, right, bottom) in zip(titles, Calibration.default(*size).pixel_boxes(*size)):
            draw.text(((left+right)//2, (top+bottom)//2), title, fill="white", anchor="mm", font=font)
        recognizer.reset(hero_id=hero_id)
        offer = recognizer.scan(np.asarray(scene)[:, :, ::-1].copy())
        if not offer or offer.slots != ids:
            raise ValueError("合成标题与识别结果不符：" + "、".join(titles))
        from .recommendation import recommend
        return recommend(store, hero_id, offer.slots, pure_mode=True)

    titles = ("W技能", "透光奇点", "Q - 光之束缚")
    skill_ids = ["3171", "3172", "3170"]
    rows = replay("99", titles, skill_ids)
    keys = [pick_text(row)[0] for row in rows]
    if keys != ["W", "E", "Q"] or any(r["preferred"] or not r.get("holder_stats")
                                       or "持有胜率" not in pick_text(r)[2] for r in rows):
        raise ValueError("五杀摇滚的键位或该英雄专项统计有误")
    cards = replay("39", ("无限循环往复", "最终形态", "艾卡西亚的陷落"), ["1388", "1344", "1361"])
    if not all(pick_text(row)[0] for row in cards) or any(r["preferred"] for r in cards):
        raise ValueError("艾瑞莉娅合成卡片缺少评级或误标首选")
    return {"models": len(MODEL_HASHES), "blank_image_lines": len(blanks), "synthetic_title": target,
            "pentakill": {"synthetic_titles": titles, "recognized_ids": skill_ids, "skills": keys, "preferred": None},
            "irelia": [{k: row[k] for k in ("id", "name", "tier", "rank", "preferred")} for row in cards],
            "recognized": text, "confidence": confidence, "elapsed_seconds": round(time.perf_counter() - started, 3),
            "gameplay_validation": False}


def _shop_check(store, directory: Path) -> dict:
    """Exercise the packaged writer only inside the diagnostic temporary directory."""
    from .builds import BuildWriter
    root = directory / "Game"
    root.mkdir()
    (root / "League of Legends.exe").touch()
    writer = BuildWriter(directory / "builds")
    checked = []
    for hid in ("50", "4", "157"):
        hero = store.heroes()[hid]
        detail = store.hero_detail(hid)
        result = writer.write(root, hero, detail)
        if result["status"] != "written" or len(result["written"]) != 3:
            raise ValueError("临时商店方案写入失败")
        for i, file in enumerate(result["written"]):
            config = json.loads(Path(file).read_bytes())
            main = next(group for group in config["blocks"] if "推荐成装" in group["type"])
            if (config["championKey"] != hero["alias"] or
                    [row["id"] for row in main["items"]] != detail["builds"]["full"][i]["items"]):
                raise ValueError("商店方案与腾讯完整组合不符")
        checked.append(hero["alias"])
    cleanup = writer.cleanup(root)
    if cleanup["status"] != "cleaned" or len(cleanup["removed"]) != 3:
        raise ValueError("临时商店方案清理失败")
    return {"temporary_directory": True, "champions": checked, "sets_per_champion": 3,
            "readback": True, "cleaned": True, "shop_visibility_verified": False}


def _verify_install(root: Path) -> dict:
    """Check packaged files only. Extra local files, including portable settings, are ignored."""
    root = root.resolve()
    entries = set()
    for line in (root / "_internal" / "FILES.sha256").read_text(encoding="utf-8").splitlines():
        expected, sep, name = line.partition("  ")
        relative = Path(name)
        if (not sep or not name or relative.anchor or ".." in relative.parts or
                name.casefold() in entries or ":" in name or "\\" in name):
            raise ValueError("文件清单格式有误，请重新解压。")
        path = root / relative
        if not path.resolve().is_relative_to(root) or not path.is_file():
            raise ValueError("缺少程序文件：" + name)
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != expected:
                raise ValueError("程序文件损坏：" + name)
        entries.add(name.casefold())
    if not {"haikesi.exe", "_internal/python313.dll", "_internal/third_party.md",
            "_internal/resources/haikesi.ico"} <= entries:
        raise ValueError("文件清单不完整，请重新解压。")
    return {"verified": len(entries)}


def diagnostics(report_path: Path | None, screenshot_path: Path | None, verify_files=False) -> int:
    network = _block_network()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    report = {"schema": 1, "version": __version__, "frozen": bool(getattr(sys, "frozen", False)),
              "python": sys.version.split()[0], "offline": True, "gameplay_validation": False,
              "checks": {}, "errors": [], "network_attempts": network["attempts"], "passed": False}
    try:
        if verify_files:
            report["checks"]["files"] = _verify_install(Path(sys.executable).parent)
        from .data import DataStore
        from .runtime import Settings, resources
        from .app import MainWindow
        app = _qt()
        resource_dir = resources()
        with tempfile.TemporaryDirectory(prefix="haikesi-diagnostic-") as temporary:
            directory = Path(temporary)
            store = DataStore(resource_dir / "tencent", directory / "cache")
            if report_path:
                report["checks"]["snapshot"] = _snapshot_check(store, resource_dir)
                report["checks"]["ocr"] = _ocr_check(resource_dir, store, directory)
                report["checks"]["shop"] = _shop_check(store, directory)
            view = MainWindow(store, Settings(directory))
            # Create the product pages without starting polling, global shortcuts,
            # window capture, game discovery or update workers.
            from .companion import Companion
            from .game import GameState
            from .tab_panel import TabPanel
            from PySide6.QtCore import QObject
            host = QObject(view)
            host.store, host.view, host.directory = store, view, directory
            host.settings = view.settings
            host.pure_mode = True
            host.state, host.detail = GameState(), TabPanel()
            pages = Companion(host)
            # Keep a fixed logical size for the packaged display-scale checks.
            view.resize(1120, 760)
            view.set_hero("157" if "157" in store.heroes() else next(iter(store.heroes()), None))
            view.status.setText("离线界面自检 · 未连接游戏")
            view.status_detail.setText("此画面仅验证离线数据与界面加载，不代表游戏识别或商店实测。")
            view.show()
            app.processEvents()
            from PySide6.QtGui import QFontMetrics
            if not QFontMetrics(app.font()).inFontUcs4(ord("海")):
                raise RuntimeError("Qt 中文字形不可用，界面自检失败")
            picture = view.grab()
            if picture.isNull():
                raise RuntimeError("Qt 主界面渲染失败")
            if screenshot_path:
                screenshot_path = screenshot_path.resolve()
                screenshot_path.parent.mkdir(parents=True, exist_ok=True)
                if not picture.save(str(screenshot_path), "PNG"):
                    raise OSError("无法保存界面自检图片")
            report["checks"]["qt"] = {"width": picture.width(), "height": picture.height(), "rendered": True,
                                       "chinese_glyph_available": True}
            if report_path:
                from .app import SettingsDialog
                from .maintenance import MaintenanceDialog
                help_page = MaintenanceDialog(view, store, directory, view.settings, lambda: False, lambda: None, offline=True)
                prefs = SettingsDialog(view.settings, view)
                for window in (help_page, prefs):
                    window.show()
                    app.processEvents()
                    if window.grab().isNull():
                        raise ValueError("帮助或设置窗口渲染失败")
                    window.close()
                view.set_hero(None)
                app.processEvents()
                if not view.lobby.isVisible() or view.lobby.grab().isNull():
                    raise ValueError("英雄首页渲染失败")
                view.set_hero("157" if "157" in store.heroes() else next(iter(store.heroes()), None))
                from PySide6.QtCore import Qt
                queries = {"女警": "51", "青钢影": "164", "卡密尔": "164", "女枪": "21", "nvjing": "51"}
                for query, hero_id in queries.items():
                    view.hero.suggest(query)
                    pages.draft.search.setText(query)
                    first = view.hero.results.index(0, 0).data(Qt.ItemDataRole.UserRole)
                    if first != hero_id or pages.draft.preview_id != hero_id:
                        raise ValueError(f"英雄搜索结果不一致，关键词为{query}")
                pages.draft.search.clear()
                from .quickplay import quickplay
                from .draft_chat import chat_line, format_report
                from .draft_stats import Stats
                from .game import DraftSeat, DraftSlots
                from .draft_overlay import draft_rates, draw_rates
                from PySide6.QtGui import QImage, QPainter
                team = ["51", "22", "21", "99", "40"]
                bench = ["711", "523", "32", "34", "3", "11"]
                example = GameState(connected=True, phase="ChampSelect", is_hex=True, game_id="demo",
                                    hero_id="51", team_ids=team, queue_id=2400, draft_room="demo",
                                    draft_seats=tuple(DraftSeat(i+5, h) for i, h in enumerate(team)),
                                    bench_ids=bench, draft_slots=DraftSlots(tuple(team), tuple(bench)))
                pages.draft.refresh(example)
                badges = draft_rates(example, pages.draft.ranks)
                if ([b.hero for b in badges] != team + example.bench_ids
                        or any(not b.rate.endswith("%") for b in badges)):
                    raise ValueError("选人胜率与英雄栏不匹配")
                canvas = QImage(1280, 720, QImage.Format.Format_ARGB32_Premultiplied)
                canvas.fill(Qt.GlobalColor.transparent)
                with QPainter(canvas) as painter:
                    draw_rates(painter, badges, 1280, 720)
                if not all(canvas.pixelColor(b.bounds().center().toPoint()).alpha() for b in badges):
                    raise ValueError("选人胜率显示异常")
                report["checks"]["draft_rates"] = {"team": len(team), "bench": len(example.bench_ids),
                                                   "rendered": True, "synthetic": True}
                preview = pages.draft.preview.toPlainText()
                if (pages.draft.suggested is not None or "局内基石" not in preview
                        or not all(tip and tip in preview for tip in quickplay("51"))):
                    raise ValueError("选人预览、基石或玩法提示未正常显示")
                # Exercise the packaged report renderer without a client or a send action.
                stats = [(29, 5.1, 3320), (27, 4.1, 2680), (31, 3.8, 2950),
                         (24, 3.5, 2230), (21, 1.1, 1850)]
                rows = [Stats(50, wins, kda, score, {h: (3, 5)})
                        for h, (wins, kda, score) in zip(team, stats, strict=True)]
                message = format_report(example, rows, store, 50)
                compact = chat_line(example, rows, store, 50)
                if (not pages.draft.report_button.isHidden() or len(message.splitlines()) != 8
                        or compact.count("\n") != 4 or len(compact.splitlines()) != 5
                        or "海斗综合分" in compact or compact.count("海斗胜率") != 5
                        or any(t in compact for t in ("个人", "腾讯101", "阵容", "搭配"))
                        or not compact.startswith("1楼 🦄 千里马 | 海斗胜率58% | KDA 5.1\n")
                        or not all(t in row for t, row in zip(("千里马", "中等马", "上等马", "下等马", "纯牛马"),
                                                               compact.split("\n"), strict=True))
                        or message.count("腾讯101胜率") != 5 or not all(t in message for t in (
                            "千里马", "上等马", "中等马", "下等马", "纯牛马",
                            "凯特琳 个人3胜/5场", "阵容分析", "搭配建议"))):
                    raise ValueError("选人简报离线预览未通过核对")
                report["checks"]["draft_report"] = {"synthetic": True, "seats": 5,
                                                    "lines": len(compact.splitlines()), "sent": False,
                                                    "detail_lines": len(message.splitlines())}
                # Render the actual pure guide without registering a shortcut,
                # creating a game connection or relying on captured frames.
                if any(key in pages.draft.report_status.text()
                       for key in ("F6", "F7", "F8")):
                    raise ValueError("主窗口出现额外按键提示")
                from .match_report import format_match_report
                from .match_chat import team_commands, _events, _ENTER, _PASTE
                from .coach import format_coach, valid_coach_lines
                line = format_match_report(example.draft_seats, rows, store, 50)
                expected = [store.heroes()[h]["name"] + " " + row.split(" ", 2)[2]
                            for h, row in zip(team, compact.split("\n"), strict=True)]
                if ("楼" in line or "综合分" in line or any(ord(c) > 0xffff for c in line)
                        or line.split("\n") != expected
                        or team_commands(line) != tuple("/team " + row for row in expected)):
                    raise ValueError("局内简报离线排版异常")
                report["checks"]["match_report"] = {"key": "F6", "synthetic": True, "seats": 5,
                                                    "lines": len(line.splitlines()), "sent": False,
                                                    "champion_names": True}
                from .report_lines import opponent_lines, valid_opponent_lines
                ranked = opponent_lines(team, rows, 50)
                if (not valid_opponent_lines(ranked, team) or ranked.splitlines() != [
                        f"{grade} {store.heroes()[team[index]]['name']} | {expected[index].split(' | ', 1)[1]}"
                        for grade, index in (("千里马", 0), ("上等马", 2), ("中等马", 1),
                                             ("下等马", 3), ("纯牛马", 4))]):
                    raise ValueError("对方排名离线排版异常")
                report["checks"]["opponent_report"] = {"synthetic": True, "lines": 5, "sent": False}
                draft_hint = format_coach(team, store, draft=True, bench=["54"])
                fight_hint = format_coach(team, store, enemies=["11", "238", "67", "103", "40"])
                if (not valid_coach_lines(draft_hint, draft=True) or "墨菲特" not in draft_hint
                        or "突进" not in fight_hint or team_commands(fight_hint, coach=True) != ("/team " + fight_hint,)):
                    raise ValueError("阵容建议检查失败")
                report["checks"]["coach"] = {"synthetic": True, "lines": 1, "sent": False}
                from dataclasses import replace
                # Inspect only the packet layout. No OS input or clipboard calls.
                keys = (*_ENTER, *_PASTE)
                events = _events([(k, 0, 0) for k in keys] + [(k, 0, 2) for k in reversed(keys)])
                packets = [e.payload.keyboard for e in events]
                if (any(p.vk for p in packets) or [p.scan for p in packets] != [28, 29, 47, 47, 29, 28]
                        or [p.flags for p in packets] != [8, 8, 8, 10, 10, 10]):
                    raise ValueError("局内简报按键格式异常")
                report["checks"]["chat_keys"] = {"scan_codes": True, "sent": False}
                solo = replace(example, custom_game=True, queue_id=3270, team_ids=team[:1],
                               draft_seats=example.draft_seats[:1])
                solo_draft = format_report(solo, rows[:1], store, 50)
                solo_line = chat_line(solo, rows[:1], store, 50)
                solo_game = format_match_report(solo.draft_seats, rows[:1], store, 50, custom=True)
                if ("凯特琳 个人3胜/5场" not in solo_draft or "阵容分析" in solo_draft
                        or solo_line != "1楼 单人不分档 | 海斗胜率58% | KDA 5.1"
                        or solo_game != "凯特琳 单人不分档 | 海斗胜率58% | KDA 5.1"
                        or len(solo_line.splitlines()) != 1
                        or not all("单人不分档" in t for t in (solo_draft, solo_line, solo_game))
                        or team_commands(solo_game, custom=True, count=1) != ("/team " + solo_game,)):
                    raise ValueError("单人自定义简报离线预览未通过核对")
                report["checks"]["custom_report"] = {"queue": 3270, "synthetic": True, "seats": 1,
                                                     "sent": False}
                from .shop_overlay import ShopOverlay
                from .vision.window import Rect
                guide = host.detail
                guide.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                try:
                    guide.present(store, "145", Rect(0, 0, 1920, 1080), ("3081", "1029"), ("gold", "gold"))
                    if (not guide.isVisible() or guide.grab().isNull() or len(guide._best) != 3
                            or not guide._pairs or guide._odds != (26.1, 41.9, 32.0)
                            or guide._presented_rect.left < 1673 or guide._presented_rect.width > 224):
                        raise ValueError("Tab 速览、联动或下一轮品质渲染异常")
                    report["checks"]["guide"] = {"pure": True, "hero": "145", "rendered": True,
                                                "compact": True, "key": "Tab", "top": 3,
                                                "odds": guide._odds, "pairs": len(guide._pairs)}
                finally:
                    guide.hide()
                hint = ShopOverlay(pure_mode=True, hint=True)
                hint.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                try:
                    screen = Rect(0, 0, 1920, 1080)
                    hint.present(store, "21", screen)
                    if hint.isVisible():
                        raise ValueError("未选命运之武器却显示了首件")
                    hint.set_context(selected=["3081"])
                    hint.present(store, "21", screen)
                    names = [item.name for item, _ in hint._destiny]
                    if (names != ["风暴狂涌", "视界专注"] or not hint.isVisible()
                            or hint.grab().isNull() or not all(item.icon in hint._icons for item, _ in hint._destiny)):
                        raise ValueError("命运首件图标或提示渲染异常")
                    report["checks"]["destiny_hint"] = {"hero": "21", "items": names, "rendered": True}
                finally:
                    hint.hide()
                shop = ShopOverlay(pure_mode=True)
                shop.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                try:
                    shop.present(store, "145", screen)
                    side = shop.destiny_list
                    if not shop.isVisible() or not shop._guide.sets or side.isVisible():
                        raise ValueError("常规商店出装显示异常")
                    before = shop.grab().toImage()
                    shop.set_context(selected=["3081"])
                    if (not shop.isVisible() or not side.isVisible() or len(side.rows) != 3
                            or side.grab().isNull() or before.isNull() or before != shop.grab().toImage()
                            or side._presented_rect.top < shop._presented_rect.bottom
                            or side._presented_rect.right > screen.width // 2):
                        raise ValueError("命运首件列表与顶部常规出装未能同时显示")
                    choices = [item.name for item, _ in side.rows]
                    shop.set_context(selected=[])
                    if side.isVisible() or not shop.isVisible() or before != shop.grab().toImage():
                        raise ValueError("撤销命运首件后商店显示异常")
                    report["checks"]["destiny_shop"] = {
                        "hero": "145", "items": choices, "top_unchanged": True, "left_list": True,
                        "regular_builds": len(shop._guide.sets), "removed_on_undo": True}
                    shop.present(store, "40", screen)
                    builds = shop._guide.sets
                    if (not shop.isVisible() or shop.grab().isNull() or len(builds) != 3
                            or any(item.icon not in shop._icons or item.name.startswith("ID ")
                                   for _, row in builds for item in row)):
                        raise ValueError("迦娜的商店推荐装备名称或图标缺失")
                    report["checks"]["janna_shop"] = {"rendered": True, "builds": len(builds),
                        "upgrades": [item.name for _, row in builds for item in row if item.id == "2530"]}
                finally:
                    shop.hide()
                pages.draft.refresh(None)
                from . import aramhex
                result = aramhex.augment_stats("115", "1030") or {}
                if (result.get("games"), result.get("wins")) != (189068, 97019):
                    raise ValueError("英雄强化胜负数据未通过核对")
                if len(aramhex.pentakill_stats("115")) != 4 or aramhex.destiny_items("234"):
                    raise ValueError("五杀技能或命运首件例外不正确")
                if [r["item"] for r in aramhex.destiny_items("115")] != ["4646", "3135"]:
                    raise ValueError("命运之武器首件数据不正确")
                view.tabs.setCurrentWidget(view.statistics)
                view.set_hero("115")
                for section in ("augments", "skills", "destiny"):
                    view.statistics.show_section(section)
                    app.processEvents()
                    if not view.statistics.isVisible() or view.statistics.grab().isNull():
                        raise ValueError("专项统计页未正常渲染")
                report["checks"]["aramhex"] = {
                    "patch": aramhex.metadata()["patch"], "seq": aramhex.metadata()["seq"],
                    "hero_augments": sum(len(aramhex.hero_augments(h)) for h in store.heroes()),
                    "destiny_items": sum(len(aramhex.destiny_items(h)) for h in store.heroes()),
                    "pentakill": sum(len(aramhex.pentakill_stats(h)) for h in store.heroes()),
                    "pages": 3}
                view.set_hero("157")
                report["checks"]["player_ui"] = {"home": True, "guide": True, "settings": True, "hero_search": queries}
                for page in (pages.draft, pages.current.parentWidget(), pages.atlas.parentWidget()):
                    view.tabs.setCurrentWidget(page)
                    app.processEvents()
                    if not page.isVisible() or page.grab().isNull():
                        raise ValueError("功能页面离线渲染失败")
                report["checks"]["companion"] = {"pages": 3, "missing_titles": len(pages.missing)}
                view.tabs.setCurrentIndex(view.rating_tab)
                app.processEvents()
                names = [name.text() for _, name in view.top_picks.cells if name.text()]
                if len(names) != 3 or not view.top_picks.isVisible() or view.augments.grab().isNull():
                    raise ValueError("当前英雄的三项优选或强化评级表未正常显示")
                view.tabs.setCurrentWidget(view.leaderboard)
                app.processEvents()
                if view.leaderboard.grab().isNull():
                    raise ValueError("海克斯榜渲染失败")
                portraits = view.leaderboard.item(0, 4).data(Qt.ItemDataRole.UserRole)
                loaded = view.leaderboard.portraits.pixmaps
                if len(portraits) != 5 or any(hid not in loaded or loaded[hid].isNull() for hid in portraits):
                    raise ValueError("海克斯榜首行的五个英雄头像未正常显示")
                report["checks"]["rankings"] = {"hero": view.hero_id, "top_augments": names,
                                                 "first_row_heroes": portraits, "rows": view.leaderboard.rowCount()}
            view.close()
            app.processEvents()
        report["passed"] = not network["attempts"]
    except Exception as exc:
        report["errors"].append({"type": type(exc).__name__, "message": str(exc)[:500]})
    report["blocked_socket_creations"] = network["blocked_socket_creations"]
    if report_path:
        report_path = report_path.resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if sys.stdout is not None:
        print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if report["passed"] else 1


def main(argv=None) -> int:
    if (sys.argv[1:] if argv is None else argv) == ["--install-update"]:
        from .updater import install_after_exit
        return install_after_exit()
    parser = argparse.ArgumentParser(description="海克斯助手·纯净版")
    parser.add_argument("--offline", action="store_true", help="禁用腾讯数据下载，保留本地游戏检测")
    parser.add_argument("--minimized", action="store_true", help="最小化启动，不打断当前游戏")
    parser.add_argument("--self-test", type=Path, metavar="REPORT.json", help="严格离线自检并保存报告，随后退出")
    parser.add_argument("--verify-files", action="store_true", help="离线自检时核对便携包文件清单")
    parser.add_argument("--smoke-test", type=Path, metavar="SCREENSHOT.png", help="只渲染离线主界面并保存图片，随后退出")
    parser.add_argument("--capture-test", type=Path, metavar="REPORT.json", help="在助手自建窗口测试采集、识别和推荐框，随后退出")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)
    if args.capture_test:
        _block_network()
        from .capture_check import run
        return run(_qt(), args.capture_test)
    if args.self_test or args.smoke_test:
        return diagnostics(args.self_test, args.smoke_test, args.verify_files)
    from PySide6.QtCore import QLockFile, Qt
    from PySide6.QtWidgets import QMessageBox
    from .runtime import Settings, resources, state_dir
    from .data import DataStore
    from .app import MainWindow
    from .controller import Controller
    app = _qt()
    try:
        directory = state_dir()
    except PermissionError as error:
        QMessageBox.critical(None, "海克斯助手无法启动", str(error))
        return 1
    lock = QLockFile(str(directory / "instance.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if lock.error() != QLockFile.LockError.LockFailedError:
            QMessageBox.critical(None, "海克斯助手无法启动", "无法创建运行锁，请检查本地目录是否可写。")
            return 1
        if not args.minimized:
            QMessageBox.information(None, "海克斯助手已运行", "已经有一个海克斯助手在运行，请从任务栏打开现有窗口。")
        return 0
    # Let the installer request a clean exit instead of replacing loaded files.
    # QLockFile still owns per-profile single-instance enforcement.
    mutex = None
    if sys.platform == "win32":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        mutex = kernel.CreateMutexW(None, False, "HaikesiPure.Running.37EB199D")
    try:
        resource_dir = resources()
        store = DataStore(resource_dir / "tencent", directory / "cache")
        settings = Settings(directory)
        view = MainWindow(store, settings)
        controller = Controller(view, store, settings, resource_dir, directory, offline=args.offline, pure_mode=True)
        app.aboutToQuit.connect(controller.shutdown)
        if args.minimized:
            view.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            view.showMinimized()
            # Qt on Windows can report Minimized while the native window was
            # shown with SW_SHOWNOACTIVATE. Keep the foreground app unchanged.
            if sys.platform == "win32":
                import ctypes
                hwnd = ctypes.c_void_p(int(view.winId()))
                if not ctypes.windll.user32.IsIconic(hwnd):
                    ctypes.windll.user32.ShowWindow(hwnd, 7)  # SW_SHOWMINNOACTIVE
            view.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        else:
            view.show()
        from . import updater
        from .program_update import ProgramUpdate
        program = None
        # All frozen application launches perform the startup check. Earlier
        # versions gated creation on installed_dir(), so a marker/permission
        # hiccup silently removed both the check and its user-facing prompt.
        # The checker can still stage a verified package for Help & Updates
        # when the install directory cannot be safely recognised.
        if not args.offline and getattr(sys, "frozen", False):
            program = controller.program_update = ProgramUpdate(controller)
            program.installable = updater.installed_dir() is not None
            view.program_update_requested.connect(program.install_pending)
            app.aboutToQuit.connect(program.stop)
            program.start()
        result = app.exec()
        if program and program.handoff and result == 0:
            path, release, minimized = program.handoff
            if mutex:
                kernel.CloseHandle(mutex)
                mutex = None
            try:
                updater.launch_upgrade(path, release, minimized)
                updater.append_log(directory, "automatic", release.number)
            except (OSError, updater.UpdateError):
                updater.append_log(directory, "failed", release.number)
                QMessageBox.warning(None, "更新暂停", "未能启动安装。请重新打开助手，原版本仍可使用。")
        return result
    finally:
        if mutex:
            kernel.CloseHandle(mutex)
        lock.unlock()


if __name__ == "__main__":
    raise SystemExit(main())
