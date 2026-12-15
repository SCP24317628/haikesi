"""Exact Pentakill titles scoped to the current champion and a card row."""
from __future__ import annotations

import re

from ..pentakill import SKILL_KEYS, spell_names
from .matcher import NameMatcher, normalize


# Exact misreads observed with the bundled model at 1080p. Gate on champion
# AND canonical name so a future spell change cannot reuse an old alias.
_OCR_ALIASES = {("28", "鞭笞"): "鞭答", ("85", "奥义！千鸟"): "奥义！干鸟"}


def _forms(key: str, label: str, spell: str):
    # Some Tencent names list both forms, e.g. 标枪投掷 / 推倒.
    spells = {spell, *re.split(r"[/|]", spell)} - {""}
    tokens = {key, key + "技能", "技能" + key}
    titles = {label, *tokens, *spells, key + "键"}
    for token in tokens:
        for name in {label, *spells}:
            titles.update((token + name, name + token))
        for name in spells:
            titles.update((label + token + name, label + name + token, token + label + name))
    for name in spells:
        titles.update((label + name, name + label))
    for name in (key, key + "技能", *spells):
        titles.update((label + "强化" + name, label + "升级" + name,
                       "技能强化" + name, "强化你的" + name,
                       "五杀摇滚" + name, "五杀乐队" + name))
    for title in titles:
        yield title
        yield "强化" + title
        yield title + "强化"
        yield "升级" + title


class OfferMatcher(NameMatcher):
    """Keep short keys and spell names out of fuzzy matching entirely."""
    def __init__(self, names, hero_id=None):
        super().__init__(names, threshold=84.0, min_margin=6.0)
        self.skills = {}
        spells = spell_names(hero_id)
        for aid, key in SKILL_KEYS.items():
            if aid not in names:
                continue
            spell = spells.get(key, "")
            for variant in (spell, _OCR_ALIASES.get((str(hero_id), spell))):
                if variant is not None:
                    for form in _forms(key, names[aid], variant):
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
        # A single letter amongst ordinary cards cannot establish this event.
        return [None if aid in SKILL_KEYS else aid for aid in slots]
