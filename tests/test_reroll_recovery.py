"""A card reroll and a previously missed neighbour can arrive in the same OCR pass."""
from itertools import permutations

import numpy as np
import pytest

from haikesi.recognition import VisualGuard
from haikesi.vision.detector import AugmentDetector, Calibration
from haikesi.vision.matcher import NameMatcher
from haikesi.vision.window import Rect


NAMES = {"1037": "急救用具", "1205": "物理转魔法", "1308": "火狐",
         "2018": "纯粹主义者 - 术师", "1206": "魔法转物理", "1415": "双生火焰"}


def replay(count):
    # Each uniform title crop encodes its reading. Use the real strip cache, change
    # detection, confirmation and visual guard without screenshots or a live client.
    values = {aid: 40 + n * 32 for n, aid in enumerate([None, *NAMES])}
    reads = {val: (NAMES[aid], .99) if aid else ("", 0.) for aid, val in values.items()}

    class Reader:
        def recognize(self, crop):
            return reads[int(crop[crop.shape[0] // 2, crop.shape[1] // 2, 0])]

    detector = AugmentDetector(NameMatcher(NAMES), ocr=Reader())
    win = Rect(0, 0, 2560, 1440)
    detector.calibration = Calibration.default(win.width, win.height, count=count)
    boxes = detector.calibration.pixel_boxes(win.width, win.height)
    strip = detector.strip_rect(win)
    image = np.zeros((strip.height, strip.width, 3), dtype=np.uint8)
    origin = (strip.left, strip.top)
    guard = VisualGuard()

    def scan(ids):
        for (left, _, right, _), aid in zip(boxes, ids, strict=True):
            image[:, left - strip.left:right - strip.left] = values[aid]
        offer = detector.check_strip(image, win)
        assert offer is not None
        guard.arm(image, offer, origin)
        hidden = guard.changed(image, origin)
        visible = [None if revoked else aid for revoked, aid in zip(hidden, offer.slots, strict=True)]
        return offer, visible

    return scan


@pytest.mark.parametrize("count,rerolled,restored", [
    (count, first, second) for count in (3, 4) for first, second in permutations(range(count), 2)
])
def test_one_replacement_and_one_recovered_title_only_mask_those_two(count, rerolled, restored):
    scan = replay(count)
    current = ["1205", "1308", "2018", "1415"][:count]
    previous = current.copy()
    previous[rerolled], previous[restored] = "1037", None
    assert scan(previous)[1] == previous

    pending, shown = scan(current)
    assert not pending.group_changed
    assert pending.pending_columns == tuple(i in (rerolled, restored) for i in range(count))
    assert shown == [None if i in (rerolled, restored) else aid for i, aid in enumerate(current)]
    assert "1037" not in shown

    confirmed, shown = scan(current)
    assert confirmed.observation > pending.observation
    assert not confirmed.group_changed and not any(confirmed.pending_columns)
    assert shown == current and scan(current)[1] == current


@pytest.mark.parametrize("count", [3, 4])
def test_two_known_replacements_still_mask_the_whole_group_even_when_a_neighbour_recovers(count):
    scan = replay(count)
    previous = ["1037", "1206", None, "1415"][:count]
    current = ["1205", "1308", "2018", "1415"][:count]
    assert scan(previous)[1] == previous
    pending, shown = scan(current)
    assert pending.group_changed and shown == [None] * count
    # A fourth unchanged title may initially be cached. Only fresh reads count.
    for _ in range(2):
        offer, shown = scan(current)
        if not offer.group_changed:
            break
        assert shown == [None] * count
    assert shown == current and not any(offer.pending_columns)
