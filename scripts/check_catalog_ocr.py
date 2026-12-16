"""Standalone synthetic catalog audit. No change to release or detection criteria.

From pure/, run .venv/Scripts/python.exe -B scripts/check_catalog_ocr.py
Outputs are confined to delivery/catalog-ocr-3.0/. No real desktop is read.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import random
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "delivery" / "catalog-ocr-3.0"
SIZES = ((1280, 720), (1920, 1080), (2560, 1440))
MARKER = "3176"


def render(titles, size, font):
    # Keep the release fixture's geometry, font, colors and RGB -> BGR conversion.
    # No icons are supplied. A successful match must be earned from title text.
    import numpy as np
    from PIL import Image, ImageDraw
    from haikesi.vision.detector import Calibration

    layout = Calibration.default(*size, count=len(titles))
    boxes = layout.pixel_boxes(*size)
    image = Image.new("RGB", size, (12, 16, 24))
    draw = ImageDraw.Draw(image)
    overwide = []
    for (left, top, right, bottom), title in zip(boxes, titles):
        draw.rectangle((left - 5, top - 100, right + 5, bottom + 140), fill=(25, 35, 48))
        draw.text(((left + right)//2, (top + bottom)//2), title, fill="white", font=font, anchor="mm")
        overwide.append(font.getlength(title) > right - left)
    return np.asarray(image)[:, :, ::-1].copy(), boxes, overwide


def batches(pool, counts):
    # Count each title exactly once per sweep. Additional cards at the end
    # keep the offer valid but must not inflate the denominator.
    pool = list(pool)
    random.Random(303).shuffle(pool)
    i = cursor = 0
    while cursor < len(pool):
        n = counts[i % len(counts)]
        real = pool[cursor:cursor+n]
        yield real + pool[:n-len(real)], len(real)
        i += 1
        cursor += n


def observe(engine, frame, boxes):
    started = time.perf_counter()
    offer = engine.scan(frame)
    elapsed = round((time.perf_counter() - started) * 1000, 2)
    if not offer:
        return dict(source="none", ms=elapsed, slots=[], raw=[], texts=[], scores=[], reason="no_offer")
    n = len(offer.slots)
    result = dict(source=offer.source, ms=elapsed, slots=[None] * len(boxes), raw=offer.slots,
                  pending=offer.pending_columns, observation=offer.observation,
                  texts=offer.texts, scores=[round(float(x), 2) for x in offer.scores])
    if n != len(boxes):
        return dict(result, reason="wrong_column_count")
    if offer.group_changed:
        return dict(result, reason="pending_group")
    for i, (left, _, right, _) in enumerate(boxes):
        box = offer.boxes[i]
        if (not box or offer.pending_columns[i] or offer.timed_out[i]
                or not left <= (box[0] + box[2])/2 <= right):
            continue
        result["slots"][i] = offer.slots[i]
    return result


def errors(record, read):
    for i, expected in enumerate(record["ids"][:record["counted"]]):
        actual = read["slots"][i] if i < len(read["slots"]) else None
        if actual == expected:
            continue
        text = read["texts"][i] if len(read["texts"]) == len(record["ids"]) else ""
        yield dict(scene=record["scene"], column=i + 1, id=expected, actual=actual,
                   title=record["titles"][i], ocr=text, overwide=record["overwide"][i],
                   hero=record["hero"], cause=read.get("reason", "wrong_id" if actual else "unconfirmed"))


def audit(engine, font, size, cases):
    from haikesi.vision.detector import MISSING_RECHECK_S

    scenes = []
    for i, (hero, ids, titles, counted) in enumerate(cases, 1):
        # Treat each as an independent offer, as in the built-in release check.
        # Preserve learned layout only. Never tell the detector the column count.
        engine.reset(hero_id=hero)
        frame, boxes, overwide = render(titles, size, font)
        row = dict(scene=i, hero=hero, ids=ids, titles=titles, counted=counted, overwide=overwide)
        row["first"] = observe(engine, frame, boxes)
        if row["first"]["slots"] != ids:
            # Report the original outcome even if the player's next frame recovers.
            time.sleep(MISSING_RECHECK_S + .05)
            row["recheck"] = observe(engine, frame, boxes)
            if row["recheck"]["slots"] != ids:
                # Inspect delayed confirmation without replacing either measured pass.
                time.sleep(MISSING_RECHECK_S + .05)
                row["diagnostic"] = observe(engine, frame, boxes)
        scenes.append(row)
    return scenes


def summarize(scenes, when):
    problems, kinds = [], Counter()
    complete = total = 0
    for row in scenes:
        read = row.get(when, row.get("recheck", row["first"]))
        problems.extend(errors(row, read))
        kinds[read["source"]] += 1
        complete += int(read["slots"] == row["ids"])
        total += row["counted"]
    missed = [e for e in problems if not e["actual"]]
    wrong = [e for e in problems if e["actual"]]
    return dict(cards=total, correct=total - len(problems), missed=len(missed), wrong=len(wrong),
                complete_rows=complete, rows=len(scenes), sources=dict(kinds),
                missed_ids=sorted({e["id"] for e in missed}, key=int),
                wrong_ids=sorted({(e["id"], e["actual"]) for e in wrong}), errors=problems)


def groups(catalog, regular, spells):
    from haikesi.pentakill import SKILL_KEYS, spell_names

    for label, counts in (("three", [3]), ("four", [4]), ("mixed", [3, 4])):
        cases = [(None, ids, [catalog[k]["name"] for k in ids], n) for ids, n in batches(regular, counts)]
        counted = [aid for _, ids, _, n in cases for aid in ids[:n]]
        if sorted(counted) != sorted(regular):
            raise ValueError("Incomplete catalog sweep")
        yield label, cases
    # These dictionary names are skill choices. They need a dedicated row.
    cases = []
    for ids in (["3172", "3170", "3171"], ["3171", "3173", "3170", "3172"]):
        cases.append(("99", ids, [catalog[k]["name"] for k in ids], len(ids)))
    yield "pentakill", cases
    if spells:
        ids = ["3171", "3173", "3170", "3172"]
        yield "spell_names", [(h, ids, [spell_names(h)[SKILL_KEYS[k]] for k in ids], 4) for h in spells]


def markdown(report):
    labels = {"three": "三选一", "four": "四选一", "mixed": "三四张交替",
              "pentakill": "五杀专属卡名", "spell_names": "五杀技能全名"}
    lines = [
        "# 离线卡名识别记录",
        "",
        "使用随包模型识别 PIL 合成的白字深色卡面。未读取游戏、桌面或玩家数据，合成卡面没有提供图标。"
        "字体、字号和标题位置沿用发行测试。数字只反映此合成条件，不能代表实战准确率。",
        "",
        f"每档普通测试包含 {report['regular_count']} 个不同标题。三选一和四选一的末组补位不计入卡数。"
        "混排逐组切换张数，每组清除追踪并保留本组测试内自动学习的布局。"
        "首读未整组命中时等待至少 0.35 秒再读一次。如仍有缺口，再等 0.35 秒检查第三帧。"
        "第三帧只有诊断用途，单列恢复情况。",
        "",
        "五杀技能卡单独成组。3176 是通用记录标记，未当作第五张卡。"
        "1361 是助手补齐的游戏卡名。未进腾讯榜单的其他标题单独列在 JSON 中。"
        "部分英雄的整段技能名可能超出标题框，详见 JSON 的 overwide 字段。",
        "",
        "| 分辨率 | 分组 | 卡数 | 首读准确 | 首读漏读 | 首读错认 | 复查后准确 | 复查后漏读 | 复查后错认 | 第三帧后准确 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    issues = []
    for block in report["sweeps"]:
        group = labels[block["group"]]
        height = block["size"][1]
        a, b = block["first"], block["final"]
        lines.append(f"| {height}p | {group} | {a['cards']} | {a['correct']} | {a['missed']} | {a['wrong']} |"
                     f" {b['correct']} | {b['missed']} | {b['wrong']} | {block['diagnostic']['correct']} |")
        for stage, summary in (("首读", a), ("复查后", b), ("诊断", block["diagnostic"])):
            for item in summary["errors"]:
                hid = f"英雄 {item['hero']} · " if item["hero"] else ""
                result = f"误识为 {item['actual']}" if item["actual"] else "未确认"
                issues.append(f"| {height}p | {group} | {stage} | {hid}{item['id']} {item['title']} | "
                              f"{result} | {item['ocr'] or '—'} |")
    lines.extend(["", "## 漏读与误识别", ""])
    if issues:
        lines.extend(["| 分辨率 | 分组 | 阶段 | 目标 | 结果 | 识别文字 |",
                      "| --- | --- | --- | --- | --- | --- |", *issues])
    else:
        lines.append("本次合成样本中未出现漏读或误识别。")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spell-names", action="store_true", help="Also exercise all heroes' four spell names")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    from haikesi import __version__
    from haikesi.main import MODEL_HASHES, _block_network
    guard = _block_network()
    from PIL import ImageFont
    from haikesi.data import DataStore
    from haikesi.pentakill import SKILL_KEYS
    from haikesi.recognition import RecognitionEngine
    from haikesi.vision.ocr import OCR

    models = ROOT / "resources" / "models"
    for name, digest in MODEL_HASHES.items():
        if hashlib.sha256((models / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Unexpected model digest for {name}")
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyh.ttc"
    started = time.perf_counter()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        store = DataStore(ROOT / "resources" / "tencent", root / "cache", client=object())
        catalog = store.augments()
        regular = sorted(set(catalog) - set(SKILL_KEYS) - {MARKER}, key=int)
        unranked = sorted(set(regular) - set(store.augment_rank()), key=int)
        report = dict(version=__version__, synthetic_only=True, gameplay_validation=False, font=font_path.name,
                      dictionary=store.metadata("augments"), models=MODEL_HASHES, seed=303,
                      packages={pkg: version(pkg) for pkg in ("rapidocr", "onnxruntime", "Pillow")},
                      catalog_count=len(catalog), regular_count=len(regular),
                      unranked_titles={k: catalog[k]["name"] for k in unranked},
                      local_titles={k: v["name"] for k, v in catalog.items() if v.get("name_source")},
                      skill_ids=SKILL_KEYS, excluded={MARKER: "Pentakill event marker"}, sweeps=[])
        heroes = sorted(store.heroes(), key=int) if args.spell_names else ()
        ocr = OCR(models)
        for size in SIZES:
            font = ImageFont.truetype(str(font_path), round(30 * size[1] / 1080))
            for group, cases in groups(catalog, regular, heroes):
                state = root / f"{size[1]}-{group}"
                state.mkdir()
                engine = RecognitionEngine(catalog, models, state, ocr=ocr)
                scenes = audit(engine, font, size, cases)
                first, final = summarize(scenes, "first"), summarize(scenes, "recheck")
                diagnostic = summarize(scenes, "diagnostic")
                report["sweeps"].append(dict(size=size, group=group, first=first, final=final,
                                             diagnostic=diagnostic, scenes=scenes))
                print(size[1], group, "first", first["correct"], "final", final["correct"],
                      "of", final["cards"], "miss", final["missed"], "wrong", final["wrong"],
                      "diagnostic", diagnostic["correct"], flush=True)
        if guard["attempts"]:
            raise RuntimeError("Network attempted during audit")
        report["network_attempts"] = len(guard["attempts"])
        report["seconds"] = round(time.perf_counter() - started, 2)

    OUTPUT.mkdir(exist_ok=True, parents=True)
    name = "catalog-with-spells" if args.spell_names else "catalog"
    (OUTPUT / (name + ".json")).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUTPUT / (name + ".md")).write_text(markdown(report), encoding="utf-8")
    print(OUTPUT / (name + ".md"), report["seconds"], "seconds")
    if any(block["first"]["wrong"] or block["final"]["correct"] != block["final"]["cards"]
           or block["final"]["complete_rows"] != block["final"]["rows"] for block in report["sweeps"]):
        raise SystemExit("Catalog OCR had a wrong first read or an unresolved offer after verification")


if __name__ == "__main__":
    main()
