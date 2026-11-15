"""B25: role coverage report (role_coverage.py) and its wiring into compute_stats."""
import deck_builder
import role_coverage


def _card(name, text, type_line="Instant", cmc=2):
    return {"name": name, "oracle_text": text, "type_line": type_line, "cmc": cmc,
            "mana_cost": "{1}{U}", "color_identity": ["U"]}


SOL_RING = _card("Sol Ring", "{T}: Add {C}{C}.", "Artifact", 1)
SIGNET = _card("Arcane Signet", "{T}: Add one mana of any color in your commander's color identity.",
               "Artifact", 2)
DIVINATION = _card("Divination", "Draw two cards.", "Sorcery", 3)
COUNTERSPELL = _card("Counterspell", "Counter target spell.")
GREAVES = _card("Lightning Greaves",
                "Equipped creature has haste and shroud.\nEquip {0}", "Artifact — Equipment", 2)
ISLAND = {"name": "Island", "type_line": "Basic Land — Island", "oracle_text": "({T}: Add {U}.)",
          "quantity": 30}


def test_counts_only_for_an_import():
    block = role_coverage.report([SOL_RING, DIVINATION, ISLAND])
    assert block == {"counts": {"ramp": 1, "draw": 1, "removal": 0, "wipe": 0,
                                "protection": 0, "finisher": 0}}


def test_lands_are_not_counted():
    # A basic's reminder text "Add {U}" must not read as ramp (the bench skips lands too).
    got, _ = role_coverage.counts([ISLAND])
    assert got["ramp"] == 0


def test_planned_vs_got_and_off_role():
    plan = {"lands": 36, "ramp": 2, "card_draw": 2, "protection": 2, "theme": 20, "goodstuff": 30}
    picks = {"ramp": ["Sol Ring", "Arcane Signet"], "card_draw": ["Divination"],
             "protection": ["Counterspell", "Lightning Greaves"]}
    record = role_coverage.plan_record(plan, picks)
    assert record["planned"] == {"ramp": 2, "draw": 2, "protection": 2}
    block = role_coverage.report([SOL_RING, SIGNET, DIVINATION, COUNTERSPELL, GREAVES, ISLAND], record)
    assert block["counts"]["ramp"] == 2
    short = {s["role"]: s for s in block["short"]}
    assert set(short) == {"draw", "protection"}
    assert short["draw"] == {"role": "draw", "planned": 2, "got": 1}
    # The classifier reads Greaves (granted shroud) as protection, not a bare counterspell:
    # the disagreement is NAMED, not hidden.
    assert block["off_role"] == {"protection": ["Counterspell"]}
    # ...and says what it IS read as (this vocabulary files a counterspell under removal).
    assert block["read_as"] == {"Counterspell": ["removal"]}


def test_a_drafted_card_that_left_the_deck_is_not_reported():
    record = role_coverage.plan_record({"protection": 1}, {"protection": ["Counterspell"]})
    block = role_coverage.report([SOL_RING], record)
    assert block["off_role"] == {}


def test_record_round_trips_through_stored_stats():
    record = role_coverage.plan_record({"ramp": 10, "removal": 7}, {"ramp": ["Sol Ring"]})
    stats = {"roles": role_coverage.report([SOL_RING], record)}
    assert role_coverage.record_from_stats(stats) == record
    assert role_coverage.record_from_stats({"roles": {"counts": {}}}) is None
    assert role_coverage.record_from_stats(None) is None


def test_log_lines_flag_short_roles():
    record = role_coverage.plan_record({"ramp": 1, "card_draw": 2}, {"card_draw": ["Counterspell"]})
    lines = role_coverage.log_lines(role_coverage.report([SOL_RING, COUNTERSPELL], record))
    assert len(lines) == 2
    assert "SHORT" not in lines[0] and "ramp" in lines[0]
    assert "SHORT" in lines[1] and "Counterspell (removal)" in lines[1]


def test_slot_map_matches_the_builders():
    # One vocabulary map, two copies: pinned so they cannot drift.
    assert role_coverage.SLOT_TO_ROLE == deck_builder._POOL_ROLE


def test_compute_stats_carries_roles():
    commander = {"name": "Talrand", "type_line": "Legendary Creature", "mana_cost": "{2}{U}{U}",
                 "cmc": 4, "color_identity": ["U"], "oracle_text": ""}
    deck = [SOL_RING, DIVINATION, ISLAND]
    stats = deck_builder.compute_stats(commander, deck)
    assert stats["roles"]["counts"]["ramp"] == 1 and "planned" not in stats["roles"]
    record = role_coverage.plan_record({"ramp": 3}, {"ramp": ["Sol Ring"]})
    stats = deck_builder.compute_stats(commander, deck, role_record=record)
    assert stats["roles"]["short"] == [{"role": "ramp", "planned": 3, "got": 1}]
    assert deck_builder.compute_stats(commander, [])["roles"] == {}


def _stored(card, **kw):
    """A deck.json entry: themed name/type, real text under original_*."""
    d = {"name": "Themed " + card["name"], "original_name": card["name"],
         "type_line": "Themed Thing", "original_type_line": card["type_line"],
         "oracle_text": card["oracle_text"], "cmc": card.get("cmc", 0),
         "mana_cost": card.get("mana_cost", ""), "colors": ["U"], "quantity": 1}
    d.update(kw)
    return d


def test_load_backfill_recounts_and_keeps_the_plan():
    from api import state
    record = role_coverage.plan_record({"ramp": 2, "card_draw": 1},
                                       {"ramp": ["Sol Ring"], "card_draw": ["Divination"]})
    # A stale stored count (0 ramp) must be recounted from the cards, plan kept.
    data = {"stats": {"roles": {"counts": {"ramp": 0}, **record}},
            "deck": [_stored(SOL_RING), _stored(DIVINATION)]}
    state._backfill_roles(data)
    roles = data["stats"]["roles"]
    assert roles["counts"]["ramp"] == 1 and roles["counts"]["draw"] == 1
    assert roles["planned"] == {"ramp": 2, "draw": 1}
    assert roles["short"] == [{"role": "ramp", "planned": 2, "got": 1}]


def test_load_backfill_skips_single_cards_and_decks_without_stats():
    from api import state
    one = {"mode": "single_card", "stats": {}, "deck": []}
    state._backfill_roles(one)
    assert "roles" not in one["stats"]
    bare = {"deck": [_stored(SOL_RING)]}
    state._backfill_roles(bare)                  # no stats block: nothing to fill
    assert "stats" not in bare


def test_an_edit_keeps_the_build_plan():
    from api.routes_strength import _recompute_stats
    record = role_coverage.plan_record({"ramp": 3}, {"ramp": ["Sol Ring", "Arcane Signet"]})
    job = {"commander": {"original_name": "Talrand, Sky Summoner", "type_line": "Legendary Creature",
                         "oracle_text": "", "colors": ["U"], "cmc": 4, "mana_cost": "{2}{U}{U}"},
           "stats": {"roles": role_coverage.report([SOL_RING, SIGNET], record)}}
    # Arcane Signet was cut in the edit: still planned 3, now counted 1, Signet not reported.
    fresh = _recompute_stats(job, [_stored(SOL_RING), _stored(DIVINATION)])
    assert fresh["roles"]["planned"] == {"ramp": 3}
    assert fresh["roles"]["counts"]["ramp"] == 1
    assert fresh["roles"]["off_role"] == {}
