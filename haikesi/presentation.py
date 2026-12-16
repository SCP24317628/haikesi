"""Shared rich text for desktop views, with verified local artwork only."""
from __future__ import annotations

from html import escape

from .runtime import percent, data_date
from .data import stale
from .recommendation import top_augments
from .pentakill import priority_for, spell_names, skill_statistics


GOLD, CYAN, TEXT, MUTED = "#efd196", "#5fe4ef", "#f0f3ed", "#9bb7c6"
CARD = "#0c2233"
RARITY = {"gold": ("黄金", GOLD, "#262b30"), "silver": ("白银", "#c4dcea", "#142d3e"),
          "prismatic": ("棱彩", "#ceaafa", "#20283f")}
SHOP_GUIDE = (
    '<p style="color:#9bb7c6;margin:10px 0"><b style="color:#efd196">按 P 打开游戏商店</b>'
    '　顶部可看出装建议。<br>在“配装方案”中找“海克斯助手·腾讯101·方案1/2/3”。'
    '<br>中途启动时，游戏可能要到下一局才加载方案。</p>'
)
PURE_SHOP_GUIDE = (
    '<p style="color:#9bb7c6;margin:10px 0"><b style="color:#efd196">按 P 打开游戏商店</b>'
    '　顶部显示常规出装。拿到「命运之武器」后，左侧另列首件备选。</p>'
)


def artwork(store, entry, size):
    # Never hand the document an address from the online dictionary.
    url = entry.get("icon")
    path = store.icon_path(url) if url else None
    if not path:
        return ""
    return f'<img src="{escape(path.absolute().as_uri())}" width="{size}" height="{size}">'


def heading(text, aside=""):
    return (f'<p style="margin:12px 0 6px;color:{GOLD};font-size:15px"><b>◆&nbsp;&nbsp;{text}</b>'
            f'<span style="font-size:12px;color:{MUTED}">&nbsp;&nbsp;&nbsp;{aside}</span></p>')


def recommendations(store, ids, dictionary, records=None):
    """Equal columns reflow with the QTextBrowser, including narrow windows."""
    if not ids:
        return ""
    by_id = {row["id"]: row for row in records or []}
    cells = []
    for i, key in enumerate(ids, 1):
        card = dictionary.get(key, {})
        name = escape(card.get("name") or f"强化 {key}")
        rarity, accent, bg = RARITY.get(card.get("rarity"), ("", CYAN, CARD))
        icon = artwork(store, card, 54 if records else 32)
        extra = ""
        if records:
            extra = (f'<br><span style="color:{MUTED};font-size:12px">'
                     f'选取率 {percent(by_id.get(key, {}).get("pick"))}</span>')
        cells.append(f'<td width="{100 / len(ids):.2f}%" align="center" bgcolor="{bg}" '
                     f'style="border-top:2px solid {accent};vertical-align:middle">'
                     f'<span style="font-size:12px;color:{accent}"><b>0{i}&nbsp;·&nbsp;{rarity}</b></span>'
                     f'<br>{icon}<br><span style="color:{TEXT};font-size:14px"><b>{name}</b></span>'
                     f'{extra}</td>')
    return '<table width="100%" cellspacing="4" cellpadding="5"><tr>' + "".join(cells) + "</tr></table>"


def _skill_line(row):
    order = escape(" → ".join(row.get("max", [])))
    head = (f'<b style="font-size:17px;color:{CYAN}">{order}</b>&nbsp;&nbsp;&nbsp;'
            f'<span style="color:{TEXT}">胜率 {percent(row.get("win"))}</span>&nbsp;&nbsp;&nbsp;'
            f'<span style="color:{MUTED}">选取率 {percent(row.get("pick"))}</span>')
    parts = [f'<p style="margin:8px 0 4px">{head}</p>']
    for sequence in row.get("sequences", [])[:1]:
        keys = sequence.get("seq", [])
        if not keys:
            break
        colors = {"Q": "#194257", "W": "#214444", "E": "#343959", "R": "#63472a"}
        # Qt rounds each percentage column separately, overflowing narrow windows.
        cells = "".join(f'<td align="center" bgcolor="{colors.get(k, CARD)}">'
                        f'<b style="color:{GOLD if k == "R" else TEXT};font-size:13px">{escape(k)}</b></td>'
                        for k in keys)
        parts.append(f'<table width="98%" cellspacing="2" cellpadding="2"><tr>{cells}</tr></table>'
                     f'<p style="margin:2px 0 10px;color:{MUTED};font-size:12px">这套顺序&nbsp;&nbsp;&nbsp;'
                     f'胜率 {percent(sequence.get("win"))}&nbsp;&nbsp;&nbsp;选取率 {percent(sequence.get("pick"))}</p>')
    return "".join(parts)


def _sample_row(caption, stats):
    if stats:
        count = f'{stats["games"]:,}人次'
        if stats["low_sample"]:
            count += " · 小样本"
        rate = percent(stats["win_rate"])
        color = GOLD if stats["low_sample"] else CYAN
    else:
        count, rate, color = "暂无样本", "—", MUTED
    return (f'<tr bgcolor="{CARD}"><td style="color:{TEXT};vertical-align:middle">{caption}</td>'
            f'<td align="right" style="color:{color};font-size:13px;vertical-align:middle"><b>{rate}</b></td>'
            f'<td align="right" style="color:{MUTED};font-size:12px;vertical-align:middle">{count}</td></tr>')


def _special_stats(store, hero_id):
    """Source samples have no offer order. Keep Q, W, E in keyboard order and R separate."""
    from . import aramhex

    meta = aramhex.metadata()
    if not meta:
        return heading("五杀摇滚与命运之武器") + '<p>本机暂无 AramHex 专项数据。</p>'
    table = '<table width="100%" cellspacing="2" cellpadding="4">'
    rows = [heading("五杀摇滚", "强化技能 · 结算持有胜率"), table]
    for key, entry in skill_statistics(hero_id).items():
        name = escape(entry["name"] or "技能")
        if key == "R":
            name += f' <span style="color:{MUTED};font-size:12px">单列</span>'
        rows.append(_sample_row(f'<b style="color:{GOLD}">{key}</b>　{name}', entry["stats"]))
    rows.extend(['</table>', heading("命运之武器", "首件传说装备 · 胜率")])
    items = aramhex.destiny_items(hero_id)
    if items:
        rows.append(table)
        catalog = store.items()
        for item in items:
            pic = artwork(store, catalog.get(item["item"], {}), 23)
            name = escape(item["name"])
            style = f' · {escape(item["style"])}' if item.get("style") else ""
            rows.append(_sample_row(f'{pic} {name}{style}', item))
        rows.append('</table>')
        if any(item.get("pooled") for item in items):
            previous = escape(str(meta.get("pooled", {}).get("previous_patch") or "上期"))
            rows.append(f'<p style="color:{GOLD};font-size:12px">首件装备合并了 {previous} 和本期样本。</p>')
    else:
        rows.append(f'<p style="color:{MUTED}">该英雄暂无首件装备样本。</p>')
    patch = escape(str(meta.get("patch") or "—"))
    rows.append(f'<p style="color:{MUTED};font-size:12px">AramHex · {patch} 常规 · 截至 {escape(data_date(meta))}'
                '<br>同局可持有多个强化。各行独立统计，无法区分选择轮次。</p>')
    return "".join(rows)


def hero_html(store, hero_id: str | None, *, show_portrait=True, pure_mode=False) -> str:
    heroes = store.heroes() if hero_id else {}
    shop_guide = PURE_SHOP_GUIDE if pure_mode else SHOP_GUIDE
    if hero_id not in heroes:
        return '<h2>等待选择英雄</h2><p>连接英雄联盟客户端后自动同步，也可以在助手中手动选择。</p>' + shop_guide
    hero = heroes[hero_id]
    detail = store.hero_detail(hero_id)
    meta = store.metadata("hero_" + hero_id)
    if show_portrait:
        portrait = artwork(store, hero, 44)
        parts = ['<table width="100%" cellspacing="0" cellpadding="4"><tr>']
        if portrait:
            parts.append(f'<td width="48">{portrait}</td>')
        parts.append(f'<td style="vertical-align:middle"><b style="font-size:21px;color:{TEXT}">'
                     f'{escape(hero["name"])}</b><br><span style="color:{MUTED}">{escape(hero.get("nick", ""))}'
                     f'</span></td><td align="right" style="vertical-align:middle;color:{GOLD};font-size:16px">'
                     '<b>英雄优选</b></td></tr></table>')
    else:
        parts = [heading("英雄优选", "按当前英雄的强化排名推荐")]
    top = top_augments(store, hero_id, detail)
    if top:
        parts.append(recommendations(store, top, store.augments(), detail.get("augments")))
    else:
        parts.append('<p>暂无强化排名</p>')
    order, reason = ("", "") if pure_mode else priority_for(hero_id)
    if pure_mode:
        parts.append(_special_stats(store, hero_id))
    elif order:
        first = escape(spell_names(hero_id)[order[0]])
        parts.append(f'<table width="100%" cellspacing="4" cellpadding="9"><tr>'
                     f'<td bgcolor="#103344" style="border-left:3px solid {CYAN}">'
                     f'<b style="font-size:15px;color:{GOLD}">五杀摇滚</b>&nbsp;&nbsp;&nbsp;'
                     f'<b style="font-size:17px;color:{CYAN}">{" ＞ ".join(order)}</b>&nbsp;&nbsp;&nbsp;'
                     f'<span style="font-size:12px;color:{MUTED}">助手建议</span><br>'
                     f'<b style="color:{TEXT}">{order[0]} · {first}</b>&nbsp;&nbsp;{escape(reason)}。</td></tr></table>')
    elif hero_id == "523":
        parts.append('<p>五杀摇滚　厄斐琉斯的 E 仅显示武器队列，暂无三键排序。</p>')
    skills = detail.get("skills", [])
    parts.append(heading("常规技能加点", "从左向右依次升级" if skills else ""))
    for row in skills[:2]:
        parts.append(_skill_line(row))
    if not skills:
        parts.append('<p>暂无官方加点数据</p>')
    builds = detail.get("builds") or {}
    parts.append(shop_guide if builds.get("core") or builds.get("full") else '<p>当前英雄暂无腾讯配装数据。</p>')
    partners = detail.get("partners", [])
    if partners:
        parts.extend([heading("官方搭档参考"), '<table width="100%" cellspacing="2" cellpadding="4">'])
        for row in partners[:5]:
            hid = str(row.get("hero"))
            partner = heroes.get(hid, {})
            parts.append(f'<tr bgcolor="{CARD}"><td width="30">{artwork(store, partner, 28)}</td>'
                         f'<td style="vertical-align:middle;color:{TEXT}"><b>{escape(partner.get("name", hid))}</b></td>'
                         f'<td style="vertical-align:middle;color:{CYAN}">配合胜率 {percent(row.get("win"))}</td>'
                         f'<td style="vertical-align:middle;color:{MUTED}">选取率 {percent(row.get("pick"))}</td></tr>')
        parts.append('</table>')
    patch = f'　版本 {escape(str(meta["patch"]))}' if meta.get("patch") else ""
    old = " · 数据较旧" if stale(meta) else ""
    footer = "英雄排名与常规加点来自腾讯101。" if pure_mode else "五杀摇滚按技能效果推荐。"
    parts.append(f'<p style="color:{MUTED};font-size:12px">腾讯101　{escape(data_date(meta))}{patch}{old}'
                 f'<br>{footer}缺失的比例以“—”表示。</p>')
    return "".join(parts)
