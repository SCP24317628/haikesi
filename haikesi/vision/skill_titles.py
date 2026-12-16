"""Exact Pentakill titles scoped to the current champion and a card row."""
from __future__ import annotations

import re

from ..pentakill import SKILL_KEYS, SKILL_TITLES, spell_names
from .matcher import NameMatcher, normalize


# Exact readings from the bundled model on 720p / 1080p title crops.
# Require the same champion AND canonical spell name across data updates.
_OCR_ALIASES = {
    ("28", "鞭笞"): "鞭答",
    ("85", "奥义！千鸟"): "奥义！干鸟",
    ("77", "坚铁甲胄"): "坚铁甲胃",
    ("84", "我流秘奥义！表里杀缭乱"): "我流秘奥义！表里杀缭舌",
    ("126", "墨丘利之炮 / 墨丘利之锤"): "墨丘利之炮/墨丘利之镇",
    ("223", "巨舌鞭笞"): "巨舌鞭答",
}


def _forms(key: str, label: str, spell: str):
    # Some Tencent names list both forms, e.g. 标枪投掷 / 推倒.
    spells = {spell, *re.split(r"[/|]", spell)} - {""}
    tokens = {key, key + "技能", "技能" + key, key + "键"}
    titles = {label, *tokens, *spells}
    for token in tokens:
        for name in {label, *spells}:
            titles.update((token + name, name + token))
        for name in spells:
            titles.update((label + token + name, label + name + token, token + label + name))
    for name in spells:
        titles.update((label + name, name + label))
    for name in (key, key + "技能", *spells):
        titles.update((label + "强化" + name, label + "升级" + name,
                       "技能强化" + name, "强化你的" + name))
    for title in titles:
        yield title
        yield "强化" + title
        yield title + "强化"
        yield "升级" + title
        yield "五杀摇滚" + title
        yield "五杀乐队" + title


class OfferMatcher(NameMatcher):
    """Keep short keys and spell names out of fuzzy matching entirely."""
    def __init__(self, names, hero_id=None):
        super().__init__(names, threshold=84.0, min_margin=6.0)
        self.skills = {}
        spells = spell_names(hero_id)
        for aid, key in SKILL_KEYS.items():
            spell = spells.get(key, "")
            label = names.get(aid) or SKILL_TITLES[aid]
            for variant in (spell, _OCR_ALIASES.get((str(hero_id), spell))):
                if variant is not None:
                    for form in _forms(key, label, variant):
                        title = normalize(form)
                        if self.skills.setdefault(title, aid) != aid:
                            self.skills[title] = None

    def exact(self, text):
        return super().exact(text) or self.skills.get(normalize(text))

    def match(self, text):
        if self.skills.get(normalize(text)):
            return self.exact(text), 100.0
        aid, score = super().match(text)
        return (None, 0.0) if aid in SKILL_KEYS else (aid, score)

    def resolve_row(self, slots, texts):
        if not any(aid in SKILL_KEYS for aid in slots):
            return slots
        # Only reclassify collisions (瑞兹 Q / 努努 W) when the entire row
        # agrees. Never turn a low-confidence, rejected read into a skill.
        keys = [self.skills.get(normalize(text)) if aid else None
                for aid, text in zip(slots, texts)]
        if None not in keys and len(set(keys)) == len(keys):
            return keys
        # Two independent full titles establish the event even if another
        # card is unreadable. Do not infer a missing key from its position.
        confirmed = [aid for aid in slots if aid]
        if (len(slots) in (3, 4) and len(confirmed) == len(slots) - 1
                and len(set(confirmed)) == len(confirmed)
                and all(not aid or (aid in SKILL_KEYS and aid == key and len(normalize(text)) > 1)
                        for aid, key, text in zip(slots, keys, texts))):
            return slots
        # A single letter amongst ordinary cards cannot establish this event.
        return [None if aid in SKILL_KEYS else aid for aid in slots]
