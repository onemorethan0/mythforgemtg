"""The December 14, 2026 Commander Brackets rules, checked against Wizards' own text.

Source: https://magic.wizards.com/en/news/announcements/commander-brackets-beta-update-december-14-2026
Every expected value here is read from that page, never from the code under test.
"""
from __future__ import annotations

import pytest

import bracket as b
from bracket import BracketFilter, DeckFacts

FAST = ["Ancient Tomb", "Chrome Mox", "Gaea's Cradle", "Gemstone Caverns", "Grim Monolith",
        "Lion's Eye Diamond", "Mana Vault", "Mishra's Workshop", "Mox Amber", "Mox Diamond",
        "Mox Opal", "Serra's Sanctum"]
SLOW = ["Rhystic Study", "Smothering Tithe", "Cyclonic Rift", "Demonic Tutor", "Farewell",
        "Necropotence", "Seedborn Muse", "Force of Will"]


def _gc(name, **kw):
    return {"name": name, "oracle_text": "", "game_changer": True, **kw}


def _plain(name, text=""):
    return {"name": name, "oracle_text": text, "game_changer": False}


# -- the list --------------------------------------------------------------------------------

def test_the_list_has_59_cards_in_five_categories():
    assert len(b.GAME_CHANGERS) == 59
    assert {k: len(v) for k, v in b.GAME_CHANGER_CATEGORIES.items()} == {
        "Disruption": 17, "Tutors": 15, "Resource Advantage": 11,
        "Permanent Fast Mana": 12, "Combo Pieces": 4}


def test_additions_and_removals():
    for name in ("Griselbrand", "Sylvan Primordial", "Entomb", "Demonic Consultation", "Tainted Pact",
                 "Displacer Kitten", "Mana Drain", "Mox Opal", "Mox Amber", "Gemstone Caverns"):
        assert name in b.GAME_CHANGERS, name
    for name in ("Biorhythm", "Coalition Victory", "Consecrated Sphinx", "Panoptic Mirror"):
        assert name not in b.GAME_CHANGERS, name


def test_fast_mana_category_is_exact_and_leaves_sol_ring_alone():
    assert b.FAST_MANA_GAME_CHANGERS == frozenset(FAST)
    assert "Sol Ring" not in b.GAME_CHANGERS


def test_labels():
    assert b.BRACKET_LABELS == {1: "Exhibition", 2: "Battlecruiser", 3: "Clash",
                                4: "High-Power", 5: "Unlimited"}


def test_expected_turns():
    assert {n: r.expected_turns for n, r in b.BRACKET_RULES.items()} == {1: 9, 2: 8, 3: 7, 4: 5, 5: None}


# -- the lowest bracket the rules allow -------------------------------------------------------

@pytest.mark.parametrize("facts,floor", [
    (DeckFacts(), 1),
    (DeckFacts(game_changers=SLOW[:1]), 3),
    (DeckFacts(game_changers=SLOW[:3]), 3),
    (DeckFacts(game_changers=SLOW[:4]), 4),
    (DeckFacts(game_changers=SLOW[:6]), 4),
    (DeckFacts(game_changers=SLOW[:7]), 5),
    (DeckFacts(game_changers=FAST[:1]), 4),                 # one fast-mana card skips Bracket 3
    (DeckFacts(game_changers=FAST[:3] + SLOW[:3]), 4),
    (DeckFacts(game_changers=FAST[:4]), 5),
    (DeckFacts(two_card_combos=[("A", "B")]), 4),
    (DeckFacts(extra_turns=1), 1),                          # "a single Time Warp is still fine"
    (DeckFacts(extra_turns=2), 4),
    (DeckFacts(mass_land_denial=["Armageddon"]), 5),        # Bracket 4 bars it now too
])
def test_rules_floor(facts, floor):
    assert b.rules_floor(facts) == floor
    assert b.violations(floor, facts) == []
    if floor > 1:
        assert b.violations(floor - 1, facts)


def test_violations_name_the_cards():
    v = " ".join(b.violations(3, DeckFacts(game_changers=["Mox Opal"], two_card_combos=[("X", "Y")],
                                           mass_land_denial=["Armageddon"], extra_turns=2)))
    for want in ("Mox Opal", "X + Y", "Armageddon", "extra turn"):
        assert want in v


def test_unchecked_combos_are_never_assumed_either_way():
    assert b.violations(3, DeckFacts(two_card_combos=None)) == []


# -- the builder's filter ---------------------------------------------------------------------

def test_bracket_3_refuses_fast_mana_without_spending_the_quota():
    f = BracketFilter(3)
    assert not any(f.allows(_gc(n)) for n in FAST)
    assert f.gc_used == 0
    assert [f.allows(_gc(n)) for n in SLOW[:4]] == [True, True, True, False]


def test_bracket_4_takes_six_with_at_most_three_fast():
    f = BracketFilter(4)
    assert [f.allows(_gc(n)) for n in FAST[:4]] == [True, True, True, False]
    assert [f.allows(_gc(n)) for n in SLOW[:4]] == [True, True, True, False]


def test_bracket_4_bars_mass_land_denial_and_bracket_5_does_not():
    geddon = _plain("Armageddon", "Destroy all lands.")
    assert not BracketFilter(4).allows(geddon)
    assert BracketFilter(5).allows(geddon)


@pytest.mark.parametrize("n", [1, 2, 3])
def test_one_extra_turn_card_per_deck_below_bracket_4(n):
    f = BracketFilter(n)
    warp = "Target player takes an extra turn after this one."
    assert f.allows(_plain("Time Warp", warp))
    assert not f.allows(_plain("Temporal Manipulation", "Take an extra turn after this one."))


def test_time_stretch_is_two_turns_on_its_own():
    text = "Target player takes two extra turns after this one."
    assert b.extra_turns_of("Time Stretch", text) == 2
    assert not BracketFilter(3).allows(_plain("Time Stretch", text))


def test_the_list_is_only_a_fallback_and_double_faced_names_resolve():
    assert BracketFilter._is_game_changer({"name": "Tergrid, God of Fright // Tergrid's Lantern"})
    assert not BracketFilter._is_game_changer({"name": "Rhystic Study", "game_changer": False})


def test_a_released_card_gives_its_slot_back():
    f = BracketFilter(3)
    for n in SLOW[:3]:
        assert f.allows(_gc(n))
    f.release([_gc(SLOW[0])])
    assert f.allows(_gc(SLOW[3]))
    assert not f.allows(_gc(SLOW[4]))


# -- readers ----------------------------------------------------------------------------------

@pytest.mark.parametrize("name,text", [
    ("Emrakul, the Promised End", "When you cast this spell, you gain control of target opponent during "
     "that player's next turn. After that turn, that player takes an extra turn."),
    ("Eon Frolicker", "When this creature enters, if you cast it, target opponent takes an extra turn "
     "after this one."),
    ("Perch Protection", "Gift an extra turn (You may promise an opponent a gift as you cast this spell. "
     "If you do, they take an extra turn after this one.)\nCreate four 2/2 blue Bird creature tokens."),
])
def test_a_turn_given_to_an_opponent_is_not_yours(name, text):
    assert b.extra_turns_of(name, text) == 0


@pytest.mark.parametrize("name,text", [
    ("Apocalypse", "Exile all permanents. You discard your hand."),
    ("Worldslayer", "Whenever equipped creature deals combat damage to a player, destroy all permanents "
     "other than this Equipment.\nEquip {5}"),
    ("Worldpurge", "Return all permanents to their owners' hands. Each player chooses up to seven cards "
     "in their hand, then shuffles the rest into their library."),
    ("Soulscour", "Destroy all nonartifact permanents."),
    ("Global Ruin", "Each player chooses from the lands they control a land of each basic land type, "
     "then sacrifices the rest."),
    ("Restore Balance", "Suspend 6—{W}\nEach player chooses a number of lands they control equal to the "
     "number of lands controlled by the player who controls the fewest, then sacrifices the rest. "
     "Players sacrifice creatures and discard cards the same way."),
    ("Razia's Purification", "Each player chooses three permanents they control, then sacrifices the rest."),
    ("Armageddon", "Destroy all lands."),
    ("Keldon Firebombers", "When this creature enters, each player sacrifices all lands they control "
     "except for three."),
])
def test_mass_land_denial_is_read(name, text):
    assert b.is_mass_land_denial("Not On Any List", text), name


@pytest.mark.parametrize("name,text", [
    # Wizards' definition ends "without replacing them"
    ("From the Ashes", "Destroy all nonbasic lands. For each land destroyed this way, its controller may "
     "search their library for a basic land card and put it onto the battlefield. Then each player who "
     "searched their library this way shuffles."),
    ("Wave of Vitriol", "Each player sacrifices all artifacts, enchantments, and nonbasic lands they "
     "control. For each land sacrificed this way, its controller may search their library for a basic "
     "land card and put it onto the battlefield tapped."),
    # ... and starts at four lands per player
    ("Ember Swallower", "When this creature becomes monstrous, each player sacrifices three lands of "
     "their choice."),
    ("Tectonic Hellion", "Whenever this creature attacks, each player who controls the most lands "
     "sacrifices two lands of their choice."),
    ("Tragic Arrogance", "For each player, you choose from among the permanents that player controls an "
     "artifact, a creature, an enchantment, and a planeswalker. Then each player sacrifices all other "
     "nonland permanents they control."),
    ("Scourglass", "{T}, Sacrifice this artifact: Destroy all permanents except for artifacts and lands. "
     "Activate only during your upkeep."),
    ("Planar Cleansing", "Destroy all nonland permanents."),
])
def test_not_mass_land_denial(name, text):
    assert not b.is_mass_land_denial(name, text), name
