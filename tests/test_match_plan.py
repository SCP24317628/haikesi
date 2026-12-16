"""Offline contracts for shared augment and shop advice on the bundled builds."""
from itertools import permutations

import pytest

from haikesi.data import DataStore
from haikesi.match_plan import MatchPlanner
from haikesi.runtime import resources
from haikesi.shop_advice import ShopAdvisor
from haikesi.shop_overlay import shop_guide
from haikesi.strategy import Strategy


ZIGGS = "115"
JANNA = "40"


@pytest.fixture(scope="module")
def store():
    root = resources() / "tencent"
    return DataStore(root, root, client=object())


@pytest.fixture(scope="module")
def planner(store):
    return MatchPlanner(store, store.items())


@pytest.fixture(scope="module")
def strategy(store):
    return Strategy(store)


@pytest.fixture(scope="module")
def shop(store):
    return ShopAdvisor(store, ZIGGS, shop_guide(store, ZIGGS))


def ziggs_offer(store, strategy, live, selected=()):
    rows = store.recommend(ZIGGS, ["1030", "1045", "1048"])
    original = [row.copy() for row in rows]
    strategy.advise(rows, ZIGGS, selected, live.get("items", []), {}, live=live)
    for prev, row in zip(original, rows, strict=True):
        assert all(row[k] == v for k, v in prev.items() if k != "preferred")
    assert sum(bool(row["preferred"]) for row in rows) <= 1
    return {row["id"]: row for row in rows}


@pytest.mark.parametrize("aid, first, second", [
    ("1030", "6655", "3089"),
    ("1045", "2503", "6653"),
])
def test_first_offer_shows_distinct_builds_and_shop_continues_chosen_path(
        store, strategy, planner, shop, aid, first, second):
    early = {"level": 3, "game_time": 25, "items": [], "gold": 4000}
    plan = planner.evaluate(ZIGGS, [], early)
    assert plan.phase == 0
    assert plan.route("1030") != plan.route("1045")
    assert plan.paths[plan.route(aid)][:2] == (first, second)
    row = ziggs_offer(store, strategy, early)[aid]
    assert all(plan.items[i]["name"] in row["explanation"] for i in (first, second))
    assert shop.advise(early, [aid]).target == first
    assert shop.advise(dict(early, augments=[aid]), []).target == first
    # Inventory still provides a direction if the earlier pick was not recorded.
    for selected in ([aid], []):
        state = dict(early, items=[first])
        assert planner.evaluate(ZIGGS, selected, state).priority == second
        advice = shop.advise(state, selected)
        assert advice.target == advice.buy == second


def test_enemy_frontline_changes_early_offer_without_rewriting_official_grades(
        store, strategy, planner):
    early = {"level": 3, "game_time": 25}
    tanks = dict(early, enemies=["12", "201"])
    assert ziggs_offer(store, strategy, early)["1030"]["preferred"]
    assert ziggs_offer(store, strategy, tanks)["1045"]["preferred"]
    plan = planner.evaluate(ZIGGS, [], tanks)
    assert plan.lean == plan.route("1045")
    assert plan.choice("1045").shift > plan.choice("1030").shift


def test_live_choice_and_manual_record_are_used_once_and_never_offered_again(
        store, strategy, planner):
    live = {"augments": ["1045"], "enemies": ["12", "201"]}
    for manual in ([], ["1045"]):
        assert planner.evaluate(ZIGGS, manual, live).phase == 1
        row = ziggs_offer(store, strategy, live, manual)["1045"]
        assert not row["preferred"] and row["reroll"]


def test_existing_ludens_does_not_call_for_another_mana_opener(planner, shop):
    state = {"items": ["6655"], "gold": 4000}
    plan = planner.evaluate(ZIGGS, ["1045"], state)
    assert plan.priority != "2503"
    assert plan.items["2503"]["name"] not in plan.choice("1045").detail
    assert shop.advise(state, ["1045"]).target != "2503"


def test_late_burn_pick_does_not_restart_an_established_build(planner, shop):
    state = {"items": ["6655", "3089"], "gold": 4000, "level": 16}
    plan = planner.evaluate(ZIGGS, ["1045"], state)
    assert plan.completed == 2 and plan.phase >= 2
    assert plan.active == plan.route("1030")
    assert plan.choice("1045").shift <= 0
    assert plan.priority not in {"2503", "6653"}
    assert shop.advise(state, ["1045"]).target not in {"2503", "6653"}


@pytest.mark.parametrize("state", [{"level": 15}, {"game_time": 920}])
def test_progress_survives_missing_pick_history_and_partial_live_data(
        store, strategy, planner, state):
    initial = planner.evaluate(ZIGGS, [], {})
    late = planner.evaluate(ZIGGS, [], state)
    assert late.phase > initial.phase and late.phase >= 2
    assert late.completed == 0 and not late.inventory
    assert not late.priority and not late.counter
    assert late.choice("1045").shift <= initial.choice("1045").shift
    for aid in ("1030", "1045"):
        assert planner.evaluate(ZIGGS, [aid], state).priority not in {"6655", "2503"}
    rows = ziggs_offer(store, strategy, dict(state, enemies=["12", "201"]))
    assert late.items["2503"]["name"] not in rows["1045"]["explanation"]


def test_real_components_reduce_the_purchase_price_but_do_not_count_as_finished(
        planner, shop):
    state = {"items": ["3802", "3020", "2052"], "gold": 1800}
    for aid, target in (("1030", "6655"), ("1045", "2503")):
        plan = planner.evaluate(ZIGGS, [aid], state)
        assert plan.completed == 0 and plan.priority == target
        advice = shop.advise(state, [aid])
        assert advice.buy == advice.target == target
        assert advice.cost == plan.items[target]["price"] - plan.items["3802"]["price"]


def test_inventory_and_augment_order_do_not_change_recommendations(planner, shop):
    results = set()
    for picks in permutations(["1030", "1045"]):
        for slots in permutations(["2503", "3020", "2052"]):
            state = {"items": slots, "gold": 4000}
            plan = planner.evaluate(ZIGGS, picks, state)
            assert plan.completed == 1
            results.add((plan.priority, shop.advise(state, picks).target))
    assert results == {("6653", "6653")}


def test_transforms_and_mode_items_still_count_as_existing_equipment(planner):
    live = {"items": ["3040", "3175", "2052"]}
    plan = planner.evaluate(ZIGGS, ["1045"], live)
    assert plan.completed == 1 and {"3003", "3020"} <= plan.inventory
    assert plan.priority not in {"6655", "2503", "3003"}
    torch = planner.evaluate(ZIGGS, [], {"items": ["222503"]})
    assert torch.completed == 1 and torch.priority == "6653"


def test_full_build_stops_recommending_new_items_even_against_sustain(planner):
    live = {"items": ["2503", "6653", "3089", "3135", "3157", "3020"], "enemies": ["16"]}
    plan = planner.evaluate(ZIGGS, ["1045"], live)
    assert not plan.priority and not plan.counter
    assert not plan.choice("1030").shift


def test_magic_resistance_counts_distinct_opponents_and_respects_existing_pen(planner, shop):
    state = {"items": ["6655"], "gold": 4000, "enemies": ["1", "4"]}
    for gear in ([["3065", "4401"], []], [["3065"]], [["1033"], ["1033"]], []):
        assert planner.evaluate(ZIGGS, [], dict(state, enemy_items=gear)).counter != "3135"
    state["enemy_items"] = [["3065"], ["4401"]]
    plan = planner.evaluate(ZIGGS, [], state)
    assert plan.urgent and plan.counter == "3135"
    assert shop.advise(state, []).target == "3135"
    penetrated = dict(state, items=["6655", "3137"])
    assert planner.evaluate(ZIGGS, [], penetrated).counter != "3135"
    assert shop.advise(penetrated, []).target != "3135"


def test_teammates_wounds_remove_duplicate_purchase(planner, shop):
    state = {"items": ["6655"], "gold": 4000, "enemies": ["16"], "allies": ["22"]}
    assert planner.evaluate(ZIGGS, [], state).counter == "3916"
    assert shop.advise(state, []).target == "3916"
    state["ally_items"] = [["3123"]]
    assert planner.evaluate(ZIGGS, [], state).counter != "3916"
    assert shop.advise(state, []).target != "3916"


def test_zhonyas_needs_both_exposure_and_dive_threat(planner, shop):
    live = {"items": ["6655"], "gold": 4000, "enemies": ["11", "24"],
            "allies": ["1", "4", "22", "51"]}
    assert planner.evaluate(ZIGGS, [], live).counter == "3157"
    assert shop.advise(live, []).target == "3157"
    for changed in ({"enemies": ["11"]}, {"allies": ["1", "4", "22"]},
                    {"allies": ["12", "4", "22", "51"]}, {"items": ["6655", "3157"]},
                    {"ally_items": [["3084", "3068"], [], [], []]}):
        assert planner.evaluate(ZIGGS, [], {**live, **changed}).counter != "3157"


def test_support_considers_censer_for_two_marksmen(planner, store):
    support = ShopAdvisor(store, JANNA, shop_guide(store, JANNA))
    state = {"items": ["6617"], "gold": 4000, "allies": ["22", "51"]}
    assert planner.evaluate(JANNA, [], state).counter == "3504"
    assert support.advise(state, []).target == "3504"
    assert planner.evaluate(JANNA, [], dict(state, allies=["22", "1"])).counter != "3504"
    assert planner.evaluate(JANNA, [], dict(state, items=["6617", "3504"])).counter != "3504"


def test_absent_snapshot_does_not_imply_roster_or_owned_items(planner, shop):
    plan = planner.evaluate(ZIGGS, [], {})
    assert plan.completed == plan.phase == 0
    assert not any((plan.active, plan.lean, plan.priority, plan.counter, plan.formation))
    assert shop.advise({}, []) is None
    unknown = planner.evaluate("999999", [], {})
    assert not unknown.paths and not unknown.choice("1045").badge


def test_tank_champions_with_completed_ap_builds_are_not_counted_as_two_frontliners(planner):
    live = {"enemies": ["12", "201"]}
    assert planner.evaluate(ZIGGS, [], live).lean
    live["enemy_items"] = [["3089", "6655"], []]
    assert not planner.evaluate(ZIGGS, [], live).lean


def test_every_bundled_plan_references_known_unowned_targets(store, planner):
    for hero in store.heroes():
        for live in ({}, {"items": ["3084", "3020"], "enemies": ["16", "22", "51"]}):
            plan = planner.evaluate(hero, [], live)
            for target in (plan.priority, plan.counter):
                if target:
                    assert target in plan.items and target not in plan.inventory, (hero, target)
            for path in plan.paths.values():
                assert len(set(path)) == len(path) and set(path) <= plan.items.keys(), hero


def test_picking_a_path_against_two_frontliners_does_not_skip_first_item(shop):
    state = {"enemies": ["12", "201"], "level": 3, "gold": 3300}
    assert shop.advise(state, ["1045"]).target == "2503"
    assert shop.advise(state, ["1030"]).target == "6655"
    assert shop.advise(dict(state, items=["2503"]), ["1045"]).target == "6653"
    assert shop.advise({"items": ["2503"]}, ["1030"]).target == "3089"
    assert shop.advise({"items": ["6655"]}, ["1045"]).target == "6653"


def test_two_ap_items_override_an_on_hit_archetype(planner):
    for hero, gear in (("10", ["3115", "2510"]), ("55", ["3115", "2510", "3089"])):
        state = {"items": gear}
        mr = dict(state, enemies=["1", "4"], enemy_items=[["3065"], ["4401"]])
        assert planner.evaluate(hero, [], mr).counter == "3135"
        assert planner.evaluate(hero, [], dict(state, enemies=["16"])).counter == "3916"
        assert planner.evaluate(hero, [], dict(state, enemies=["12", "201"])).counter != "3036"


def test_ad_can_buy_antiheal_after_armor_penetration(planner):
    for hero, item in (("86", "3071"), ("51", "3036"), ("238", "6694")):
        state = {"items": [item], "enemies": ["16", "8"]}
        assert planner.evaluate(hero, [], state).counter == "3123"
        assert planner.evaluate(hero, [], dict(state, items=[item, "6609"])).counter != "3123"


def test_components_are_not_mistaken_for_duplicate_mana_openers(store):
    advisor = ShopAdvisor(store, "13", shop_guide(store, "13"))
    state = {"items": ["6657", "3070", "3108", "3802"], "gold": 500}
    tip = advisor.advise(state, [])
    assert (tip.target, tip.buy, tip.cost) == ("3003", "3003", 450)


def test_stage_constrains_quest_and_scaling_starters(planner, store, shop):
    assert [planner.evaluate("115", ["1011", "1007", "1103"][:n], {}).phase for n in range(4)] == [0, 1, 2, 3]
    assert [planner.evaluate("115", [], {"level": n}).phase for n in (3, 8, 12, 16)] == [0, 1, 2, 3]
    tank = ShopAdvisor(store, "223", shop_guide(store, "223"))
    assert tank.advise({"level": 3}, ["1152"]).target == "3084"
    late = tank.advise({"level": 16, "items": ["3083", "2502"]}, ["1152"])
    assert late.target != "3084" and "暂缓" in late.note
    assert shop.advise({"items": ["6655", "3089"], "level": 15}, ["1156"]).target == "3157"
    assert shop.advise({"items": ["6655", "3089", "3020", "3157", "4645"]}, ["1045"]).target != "3003"


def test_current_threats_can_change_an_offer_without_treating_shoes_as_a_combo(strategy):
    def winner(live):
        rows = [dict(id=aid, rank=rank, rank_scope="hero_overall", tier="A", preferred=rank == 1)
                for rank, aid in enumerate(["1007", "1084", "1034"], 1)]
        strategy.advise(rows, "115", [], ["6655"], {}, live=live)
        return next(row for row in rows if row["preferred"])
    assert winner({})["id"] == "1007"
    mr = winner({"enemies": ["1", "4"], "enemy_items": [["4401"], ["3065"]]})
    assert mr["id"] == "1084" and "魔抗" in mr["explanation"]
    danger = winner({"allies": ["1", "4", "22", "51"], "enemies": ["11", "24"]})
    assert danger["id"] == "1034" and "先手" in danger["explanation"]


def test_converted_ap_cannot_be_counted_as_haste_again(store, strategy):
    gear = ["3078", "3004"]
    picks = ["1206", "1030"]
    rows = store.recommend("81", ["2100", "1098", "1403"])
    strategy.advise(rows, "81", picks, gear, {})
    assert rows[0]["preferred"] and "尤里卡" not in rows[1]["explanation"]
    assert "三相" in rows[1]["explanation"]
    assert not strategy.followups(picks, gear, {}, {"1098": 1})
    assert strategy.followups([*picks, "1388"], gear, {}, {"1098": 1})


@pytest.mark.parametrize("aid,goal", [("1045", "2503"), ("1030", "6655")])
def test_shared_opener_and_partial_tear_do_not_override_chosen_route(shop, aid, goal):
    starter = shop.advise({"gold": 1400}, [aid])
    assert (starter.target, starter.buy) == (goal, "3802")
    for inventory in (["3070"], ["3070", "3802"]):
        assert shop.advise({"items": inventory, "gold": 1700}, [aid]).target == goal


def test_no_physical_counter_or_fallback_on_established_ap_build(store):
    advisor = ShopAdvisor(store, "55", shop_guide(store, "55"))
    live = {"items": ["3115", "2510", "3089"], "gold": 3000, "enemies": ["12", "201"]}
    assert advisor.advise(live, []).target not in {"3036", "6672", "3153"}


def test_pair_from_ad_core_is_not_lost_when_full_samples_are_all_ap(store):
    ezreal = ShopAdvisor(store, "81", shop_guide(store, "81"))
    state = {"items": ["3078", "3004"], "level": 12, "gold": 3500,
             "enemies": ["1", "4"], "enemy_items": [["3065"], ["4401"]]}
    for picks in ([], ["1048", "1373"]):
        tip = ezreal.advise(state, picks)
        assert tip.target == tip.buy == "2517" and tip.plan == -1
        assert "核心装" in tip.note
