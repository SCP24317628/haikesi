"""Plain Tencent facts for the desktop and F7 detail panel."""
from __future__ import annotations

from html import escape

from .runtime import percent, data_date
from .data import stale
from .recommendation import top_augments


SHOP_GUIDE = (
    '<p>按 <b style="color:#f3cf88">P</b> 打开游戏商店，识别到商店后顶部会显示出装参考。'
    '<br>在“配装方案”里查找“海克斯助手·腾讯101·方案1/2/3”。'
    '<br>中途启动时，游戏可能要等下一局才会加载新方案。</p>'
)


def hero_html(store, hero_id: str | None) -> str:
    if not hero_id or hero_id not in store.heroes():
        return '<h2>等待选择英雄</h2><p>连接英雄联盟客户端后自动同步，也可以在助手中手动选择。</p>' + SHOP_GUIDE
    hero = store.heroes()[hero_id]
    detail = store.hero_detail(hero_id)
    meta = store.metadata("hero_" + hero_id)
    old = ' · 数据较旧' if stale(meta) else ''
    parts = [f'<h2>{escape(hero["name"])} · 腾讯101</h2>',
             f'<p style="color:#9eabba">统计 {escape(data_date(meta))}{old}　版本 {escape(str(meta.get("patch") or "未提供"))}</p>']
    top = top_augments(store, hero_id, detail)
    if top:
        dictionary = store.augments()
        names = "　/　".join(escape(dictionary.get(aid, {}).get("name", f"强化 {aid}")) for aid in top)
        parts.append(f'<p style="color:#f3cf88"><b>英雄优选</b>　{names}</p>')
    builds = detail.get("builds") or {}
    if builds.get("core") or builds.get("full"):
        parts.append(SHOP_GUIDE)
    else:
        parts.append('<p>当前英雄暂无腾讯配装数据。</p>')
    skills = detail.get("skills", [])
    parts.append('<h3>技能加点</h3>')
    for row in skills[:2]:
        order = " → ".join(row.get("max", []))
        parts.append(f'<p><b>{escape(order)}</b>　胜率 {percent(row.get("win"))}　选取率 {percent(row.get("pick"))}</p>')
        for seq in row.get("sequences", [])[:1]:
            parts.append(f'<p style="color:#9eabba">{escape(" · ".join(seq.get("seq", [])))}<br>胜率 {percent(seq.get("win"))}　选取率 {percent(seq.get("pick"))}</p>')
    if not skills:
        parts.append('<p>暂无官方加点数据</p>')
    partners = detail.get("partners", [])
    if partners:
        parts.append('<h3>官方搭档参考</h3>')
        for row in partners[:5]:
            name = store.heroes().get(str(row.get("hero")), {}).get("name", str(row.get("hero")))
            parts.append(f'<p>{escape(name)}　配合胜率 {percent(row.get("win"))}　选取率 {percent(row.get("pick"))}</p>')
    parts.append('<p style="color:#9eabba">数据来自腾讯101，缺失的比例以“—”表示。</p>')
    return "\n".join(parts)
