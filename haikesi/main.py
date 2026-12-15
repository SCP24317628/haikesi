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

from . import __version__

MODEL_HASHES = {
    "PP-OCRv6_det_small.onnx": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    "PP-OCRv6_rec_small.onnx": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
}


def _qt():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication, QFontDatabase, QFont, QIcon
    from PySide6.QtWidgets import QApplication
    from .app import STYLE
    from .runtime import resources
    # Qt 6 enables per-monitor-v2 awareness before creating its native windows.
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    application = QApplication.instance() or QApplication(["Haikesi"])
    application.setApplicationName("Haikesi")
    application.setApplicationDisplayName(f"海克斯助手 · 纯净版  {__version__}")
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
        for ids, keys in offers:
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
        return store.recommend(hero_id, offer.slots)

    titles = ("W技能", "透光奇点", "Q - 光之束缚")
    skill_ids = ["3171", "3172", "3170"]
    rows = replay("99", titles, skill_ids)
    best = [pick_text(row)[0] for row in rows if row["preferred"]]
    if best != ["E"]:
        raise ValueError("拉克丝五杀摇滚合成卡片未标出 E")
    cards = replay("39", ("无限循环往复", "最终形态", "艾卡西亚的陷落"), ["1388", "1344", "1361"])
    if not all(pick_text(row)[0] for row in cards) or sum(row["preferred"] for row in cards) != 1:
        raise ValueError("艾瑞莉娅合成卡片缺少评级或唯一首选")
    return {"models": len(MODEL_HASHES), "blank_image_lines": len(blanks), "synthetic_title": target,
            "pentakill": {"synthetic_titles": titles, "recognized_ids": skill_ids, "preferred": best[0]},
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
            from .app import DetailOverlay
            from PySide6.QtCore import QObject
            host = QObject(view)
            host.store, host.view, host.directory = store, view, directory
            host.state, host.detail = GameState(), DetailOverlay()
            pages = Companion(host)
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
                for page in (pages.draft, pages.current.parentWidget(), pages.atlas.parentWidget(), pages.past.parentWidget()):
                    view.tabs.setCurrentWidget(page)
                    app.processEvents()
                    if not page.isVisible() or page.grab().isNull():
                        raise ValueError("2.0 功能页面离线渲染失败")
                report["checks"]["companion"] = {"pages": 4, "missing_titles": len(pages.missing)}
                view.tabs.setCurrentIndex(view.rating_tab)
                app.processEvents()
                names = [name.text() for _, name in view.top_picks.cells if name.text()]
                if len(names) != 3 or not view.top_picks.isVisible() or view.augments.grab().isNull():
                    raise ValueError("当前英雄的三项优选或强化评级表未正常显示")
                view.tabs.setCurrentWidget(view.leaderboard)
                app.processEvents()
                if view.leaderboard.grab().isNull():
                    raise ValueError("海克斯榜渲染失败")
                from PySide6.QtCore import Qt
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
        controller = Controller(view, store, settings, resource_dir, directory, offline=args.offline)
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
        return app.exec()
    finally:
        if mutex:
            kernel.CloseHandle(mutex)
        lock.unlock()


if __name__ == "__main__":
    raise SystemExit(main())
