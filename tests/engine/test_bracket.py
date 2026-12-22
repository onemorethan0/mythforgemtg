"""Bracket estimate: the official gate logic (offline, synthetic decks)."""

import pytest

from mythgauntlet.ratings.bracket import _scan, estimate_bracket


def _gc(make_card, name):
    c = make_card(name, mana_cost="{2}", type_line="Artifact")
    c.game_changer = True
    return c


def test_no_game_changers_is_bracket_1_or_2(make_card, forest, bear):
    est = estimate_bracket([(forest, 40), (bear, 59)], [])
    assert est.bracket == 2
    assert est.game_changers == 0
    # B1 vs B2 is decided by MANA-BASE consistency, not ceiling/speed (measured 2026-07-28:
    # ceiling/speed gave 5.9% B1 recall, i.e. effectively "always B2"). A deck whose colours
    # are well supported stays at Core even with nothing else measured...
    est_ok = estimate_bracket([(forest, 60), (bear, 39)], [], manabase_consistency=0.95)
    assert est_ok.bracket == 2
    # ...and a thin mana base is what drops it to Exhibition.
    est_low = estimate_bracket([(forest, 60), (bear, 39)], [], manabase_consistency=0.50)
    assert est_low.bracket == 1


def test_up_to_three_game_changers_is_bracket_3(make_card, forest):
    cards = [(forest, 40), (_gc(make_card, "GC One"), 1), (_gc(make_card, "GC Two"), 1)]
    est = estimate_bracket(cards, [])
    assert est.bracket == 3
    assert est.game_changers == 2
    assert any("Bracket 3" in r for r in est.reasons)


def test_game_changer_limits_place_a_deck_at_four_or_five(make_card, forest):
    """Bracket 4 allows six Game Changers, Bracket 5 any number (rules of 2026-12-14)."""
    def deck(n):
        return [(forest, 40)] + [(_gc(make_card, f"GC {i}"), 1) for i in range(n)]
    four, six, seven = (estimate_bracket(deck(n), []) for n in (4, 6, 7))
    assert (four.bracket, six.bracket, seven.bracket) == (4, 4, 5)
    assert six.game_changers == 6 and seven.rules_floor == 5


def test_a_two_card_combo_is_a_bracket_4_card_not_a_five(make_card, forest):
    """Combos are allowed at Bracket 4 now, so holding one no longer reads as cEDH."""
    cards = [(forest, 40)] + [(_gc(make_card, f"GC {i}"), 1) for i in range(5)]
    est = estimate_bracket(cards, [], rule_combos=[("A", "B")], combos_checked=True)
    assert est.bracket == 4
    assert est.has_verified_combo is True and est.two_card_combos == 1


def test_meta_rating_distinguishes_5(make_card, forest):
    cards = [(forest, 40)] + [(_gc(make_card, f"GC {i}"), 1) for i in range(5)]
    est = estimate_bracket(cards, [], meta_rating=1700)
    assert est.bracket == 5


def test_two_card_combo_raises_the_floor_to_four_and_names_the_pair(make_card, forest, bear):
    est = estimate_bracket([(forest, 40), (bear, 59)], [],
                           rule_combos=[("Thassa's Oracle", "Demonic Consultation")],
                           combos_checked=True)
    assert est.bracket == est.rules_floor == 4      # barred at 1, 2 and 3
    assert any("Thassa's Oracle + Demonic Consultation" in r and "Bracket 4" in r for r in est.reasons)


def test_multi_card_combo_also_raises_floor_to_three(make_card, forest, bear):
    """A 3-card game-ending combo (e.g. Aang's infinite tokens) counts even with 0 two-card:
    a slow, low-ceiling deck that can still just WIN is not Bracket 1."""
    est = estimate_bracket(
        [(forest, 60), (bear, 39)], [], # would be B1 alone
        two_card_combos=0, combo_count=2, combos_checked=True,
    )
    assert est.bracket == 3 and est.rules_floor == 1   # an expectation; no rule bars it
    assert any("game-ending combo" in r and "expected" in r for r in est.reasons)
    assert est.has_verified_combo is True


def test_has_verified_combo_true_even_when_game_changers_already_raised_the_floor(
    make_card, forest,
):
    """The bug this pins: `reasons` only gets a combo entry when the gate actually
    CHANGES the floor (`if floor < 3:`, i.e. gc == 0) -- a deck that already has Game
    Changers gets no combo reason even while holding a real verified combo, so grepping
    `reasons` for combo text (the only way to observe this before `has_verified_combo`
    existed) silently read False for the entire gc>=1 population.
    """
    cards = [(forest, 40)] + [(_gc(make_card, f"GC {i}"), 1) for i in range(6)]  # gc=6 > 3
    est = estimate_bracket(cards, [], two_card_combos=1, combos_checked=True)
    assert est.game_changers == 6
    assert not any("in-deck game-ending combo" in r for r in est.reasons), (
        "the reasons list genuinely carries no combo text here -- that's the exact gap "
        "has_verified_combo exists to close, not a mistake in this test"
    )
    assert est.has_verified_combo is True


def test_has_verified_combo_false_when_declared_but_not_verified(make_card, forest, bear):
    """A DECLARED combo count without `combos_checked=True` is not a verified combo --
    `has_verified_combo` must not report one just because the floor still moved on the
    unchecked count."""
    est = estimate_bracket([(forest, 40), (bear, 59)], [], two_card_combos=1, combos_checked=False)
    assert est.bracket >= 3  # the gate still fires on the declared count
    assert est.has_verified_combo is False


def test_has_verified_combo_false_for_the_go_off_heuristic_alone(make_card, forest, bear):
    """A storm/spellslinger go-off is a real Bracket-3+ escalation but is NOT a
    Spellbook-verified in-deck combo -- the two must not be conflated."""
    est = estimate_bracket([(forest, 60), (bear, 39)], [], can_go_off=True, combos_checked=True)
    assert est.bracket >= 3
    assert est.has_verified_combo is False


def test_has_verified_combo_false_with_no_combo_at_all(make_card, forest, bear):
    est = estimate_bracket([(forest, 40), (bear, 59)], [], combos_checked=True)
    assert est.has_verified_combo is False


def test_go_off_raises_floor_to_three(make_card, forest, bear):
    """A storm/spellslinger deck that reaches lethal on its nut draw (an emergent combo-kill the
    combat clock can't see) is at least Bracket 3, like an in-deck game-ending combo."""
    est = estimate_bracket(
        [(forest, 60), (bear, 39)], [], # would be B1 alone
        can_go_off=True, combos_checked=True,
    )
    assert est.bracket >= 3
    assert any("go-off" in r for r in est.reasons)


def test_no_go_off_does_not_raise_floor(make_card, forest, bear):
    est = estimate_bracket(
        [(forest, 60), (bear, 39)], [], can_go_off=False,
        manabase_consistency=0.50,
    )
    assert est.bracket == 1  # no engine -> no bump (the over-fire guard)


def test_fast_go_off_engine_escalates_past_bracket_3(make_card, forest, bear):
    """A genuine engine (`can_go_off`) that converts on a REALIZED average turn under six
    cannot honestly claim Bracket 3's own promise ("at least six turns before you win or
    lose"). Real numbers: a live Archidekt decklist this rule was written for measures
    avg_kill_turn 4.73 / kill_rate 1.0 / zero Game Changers and its playgroup places it at
    Bracket 4 on exactly that basis — this is that case, not an invented number."""
    est = estimate_bracket(
        [(forest, 60), (bear, 39)], [], can_go_off=True, avg_kill_turn=4.73, combos_checked=True,
    )
    assert est.bracket == 4
    assert any("expected at Bracket 4" in r for r in est.reasons)


def test_slow_go_off_engine_stays_at_bracket_3(make_card, forest, bear):
    """The three real corpus anchors that go off at all are all >= six turns average
    (7.98 / 8.00 / 10.17) and stay at Bracket 3 (or wherever an unrelated gate places
    them) — the escalation must not fire just because `can_go_off` is true."""
    est = estimate_bracket(
        [(forest, 60), (bear, 39)], [], can_go_off=True, avg_kill_turn=7.98, combos_checked=True,
    )
    assert est.bracket == 3
    assert not any("min Bracket 4" in r for r in est.reasons)


def test_fast_go_off_does_not_override_a_higher_gate(make_card, forest):
    """A deck already at Bracket 4+ from Game Changers/combos/MLD is untouched — this rule
    only ever RAISES a gc<=3 deck past its fixed Bracket-3 point, never lowers or re-derives
    a verdict a stronger gate already set."""
    cards = [(forest, 40)] + [(_gc(make_card, f"GC {i}"), 1) for i in range(6)]
    est = estimate_bracket(
        cards, [], can_go_off=True, avg_kill_turn=3.0,
        combos_checked=True,
    )
    assert est.bracket == 4  # unchanged from test_many_game_changers_is_bracket_4_plus
    assert not any("min Bracket 4" in r for r in est.reasons)  # the GC gate already did it


def test_missing_avg_kill_turn_does_not_crash_or_escalate(make_card, forest, bear):
    """`avg_kill_turn=None` (a caller that doesn't measure it) must degrade to the
    pre-existing floor-3 behaviour, not raise or silently misbehave."""
    est = estimate_bracket(
        [(forest, 60), (bear, 39)], [], can_go_off=True, avg_kill_turn=None, combos_checked=True,
    )
    assert est.bracket == 3


def test_mass_land_denial_is_bracket_five_only(make_card, forest):
    arma = make_card("Wipe Lands", mana_cost="{3}{W}", type_line="Sorcery",
                     oracle_text="Destroy all lands.")
    est = estimate_bracket([(forest, 98), (arma, 1)], [])
    assert est.bracket == est.rules_floor == 5
    assert est.mass_land_denial_cards == 1


def test_mass_land_denial_does_not_fire_on_nonland_wraths(make_card, forest, bear):
    """A wrath that spares lands is not land denial.

    `_MLD_RES` used to be `each player sacrifices? .*?lands?` with no word boundary,
    so "sacrifices all NONLAND permanents" matched the "land" inside "nonland" — and
    because a single match sets floor=4, one Tragic Arrogance reported an ordinary
    casual deck as Bracket 4. Real oracle text, verbatim.
    """
    tragic = make_card(
        "Tragic Arrogance", mana_cost="{2}{W}{W}", type_line="Sorcery",
        oracle_text=(
            "For each player, you choose from among the permanents that player controls "
            "an artifact, a creature, an enchantment, and a planeswalker. Each player "
            "sacrifices all nonland permanents except the chosen ones."
        ),
    )
    est = estimate_bracket([(forest, 40), (bear, 58), (tragic, 1)], [],
                           manabase_consistency=0.95)
    assert est.mass_land_denial_cards == 0
    assert est.bracket == 2


def test_mass_land_denial_ignores_sweepers_that_spare_lands(make_card, forest, bear):
    """"Destroy all permanents EXCEPT ... lands" keeps every land on the battlefield."""
    for name, text in [
        ("Scourglass", "Destroy all permanents except for artifacts and lands."),
        ("Elspeth Tirel", "Destroy all other permanents except for lands and tokens."),
        # Graveyard hate, not land denial.
        ("Haunting Echoes", "Exile all cards from target player's graveyard other than basic land cards."),
    ]:
        card = make_card(name, mana_cost="{4}", type_line="Sorcery", oracle_text=text)
        est = estimate_bracket([(forest, 40), (bear, 58), (card, 1)], [],
                               manabase_consistency=0.95)
        assert est.mass_land_denial_cards == 0, name
        assert est.bracket == 2, name


def test_mass_land_denial_catches_multi_type_sweepers(make_card, forest):
    """The literal "destroy all lands" appears in almost no real MLD card."""
    for name, text in [
        ("Jokulhaups", "Destroy all artifacts, creatures, and lands. They can't be regenerated."),
        ("Obliterate", "This spell can't be countered. Destroy all artifacts, creatures, and lands."),
        ("Devastation", "Destroy all creatures and lands."),
        ("Death Cloud", "Each player loses X life, discards X cards, sacrifices X creatures "
                        "of their choice, then sacrifices X lands of their choice."),
        ("Realm Razer", "When this creature enters, exile all lands."),
    ]:
        card = make_card(name, mana_cost="{4}{R}{R}", type_line="Sorcery", oracle_text=text)
        est = estimate_bracket([(forest, 59), (card, 40)], [])
        assert est.mass_land_denial_cards == 40, name
        assert est.bracket >= 4, name


def test_extra_turn_chain_raises_to_four(make_card, forest):
    time = make_card("Time Loop", mana_cost="{4}{U}{U}", type_line="Sorcery",
                     oracle_text="Take an extra turn after this one.")
    est = estimate_bracket([(forest, 40), (time, 59)], [])
    assert est.bracket == 4
    assert est.extra_turn_cards == 59


def test_one_extra_turn_card_is_fine_anywhere_and_two_are_bracket_four(make_card, forest, bear):
    """"Do you intend to take more than one additional turn?" -- one Time Warp does not."""
    warp = [make_card(f"Warp {i}", mana_cost="{4}{U}", type_line="Sorcery",
                      oracle_text="Take an extra turn after this one.") for i in range(2)]
    base = [(forest, 40), (bear, 57)]
    assert estimate_bracket(base + [(warp[0], 1)], [], manabase_consistency=0.5).bracket == 1
    assert estimate_bracket(base + [(w, 1) for w in warp], []).bracket == 4


def test_extra_turn_name_fallback_catches_blank_oracle_text(make_card, forest):
    """A KNOWN extra-turn card (by name) must still be flagged even when its oracle text is
    missing/blank -- the regex alone would silently miss it, which is worse than a
    duplicated-effort under-count. "Time Walk" is in root bracket.py's EXTRA_TURN_CARDS."""
    time_walk = make_card("Time Walk", mana_cost="{1}{U}", type_line="Sorcery", oracle_text="")
    est = estimate_bracket([(forest, 40), (time_walk, 59)], [])
    assert est.extra_turn_cards == 59
    assert est.bracket >= 4


def test_mass_land_denial_name_fallback_catches_blank_oracle_text(make_card, forest):
    """Same fallback for MLD: "Armageddon" is in root bracket.py's MASS_LAND_DESTRUCTION_CARDS."""
    armageddon = make_card("Armageddon", mana_cost="{2}{W}", type_line="Sorcery", oracle_text="")
    est = estimate_bracket([(forest, 40), (armageddon, 59)], [])
    assert est.mass_land_denial_cards == 59
    assert est.bracket >= 4


def test_confidence_lower_without_combo_check(make_card, forest, bear):
    checked = estimate_bracket([(forest, 40), (bear, 59)], [], combos_checked=True)
    unchecked = estimate_bracket([(forest, 40), (bear, 59)], [], combos_checked=False)
    assert unchecked.confidence < checked.confidence
    assert 0.2 <= unchecked.confidence <= 0.95


def test_an_unverified_combo_count_is_not_reported_as_unchecked(forest, bear):
    """The note contradicted the gate sitting two lines above it.

    A caller may supply a combo COUNT without having run a verified check — the engine
    accepts that and docks confidence. But it then appended "combos not checked", which reads
    as "no combo information was used" while the gate had already promoted the deck to
    Bracket 3 on that very count. Confidence is not in the reason list, so the dock was
    invisible and the two visible lines simply disagreed.

    Found while scoring the estimator against the corpus labels: a harness passed a count by
    mistake and the contradictory pair is what exposed it.
    """
    from mythgauntlet.ratings.bracket import estimate_bracket

    declared = estimate_bracket([(forest, 40), (bear, 59)], [],
                                two_card_combos=2, combos_checked=False)
    notes = [r for r in declared.reasons if r.startswith("note:")]
    assert notes, "an unverified run must still carry a note"
    assert "DECLARED but not verified" in notes[0]
    assert declared.bracket >= 3, "the gate still fires on the supplied count"

    silent = estimate_bracket([(forest, 40), (bear, 59)], [],
                              two_card_combos=0, combos_checked=False)
    quiet = [r for r in silent.reasons if r.startswith("note:")]
    assert quiet and "not checked" in quiet[0], "no count -> the plain note is still right"
    assert "DECLARED" not in quiet[0]


# --- D1: the official mass-land-denial definition, both halves (real oracle text) ---------

_KEEP_TAPPED_OR_REMAP = [
    ("Winter Orb", "As long as this artifact is untapped, players can't untap more than one land "
                   "during their untap steps."),
    ("Static Orb", "As long as this artifact is untapped, players can't untap more than two "
                   "permanents during their untap steps."),
    ("Winter Moon", "Players can't untap more than one nonbasic land during their untap steps."),
    ("Stasis", "Players skip their untap steps.\nAt the beginning of your upkeep, sacrifice this "
               "enchantment unless you pay {U}."),
    ("Rising Waters", "Lands don't untap during their controllers' untap steps.\nAt the beginning "
                      "of each player's upkeep, that player untaps a land they control."),
    ("Back to Basics", "Nonbasic lands don't untap during their controllers' untap steps."),
    ("Blood Moon", "Nonbasic lands are Mountains."),
    ("Harbinger of the Seas", "Nonbasic lands are Islands."),
    ("Contamination", "At the beginning of your upkeep, sacrifice this enchantment unless you "
                      "sacrifice a creature.\nIf a land is tapped for mana, it produces {B} "
                      "instead of any other type and amount."),
]

_NOT_LAND_DENIAL = [
    ("Damping Field", "Players can't untap more than one artifact during their untap steps."),
    ("Smoke", "Players can't untap more than one creature during their untap steps."),
    ("Pox", "Each player loses a third of their life, then discards a third of the cards in "
            "their hand, then sacrifices a third of the creatures they control of their choice, "
            "then sacrifices a third of the lands they control of their choice. Round up each time."),
    ("Ajani Vengeant", "+1: Target permanent doesn't untap during its controller's next untap "
                       "step.\n−2: Ajani deals 3 damage to any target and you gain 3 life.\n"
                       "−7: Destroy all lands target player controls."),
    ("Frozen Solid", "Enchant creature\nEnchanted creature doesn't untap during its controller's "
                     "untap step."),
    ("Celestial Dawn", "Lands you control are Plains.\nNonland permanents you control are white."),
]


@pytest.mark.parametrize("name,text", _KEEP_TAPPED_OR_REMAP)
def test_keeping_lands_tapped_or_changing_their_mana_is_mass_land_denial(make_card, name, text):
    """Wizards: "...keep lands tapped, or change what mana is produced by four or more lands per
    player" -- Winter Orb and Blood Moon are the named examples. The gate read only the
    destroy/sacrifice half until 2026-11-08."""
    card = make_card(name, mana_cost="{2}", type_line="Enchantment", oracle_text=text)
    assert _scan([(card, 1)]) == (0, 1), name


@pytest.mark.parametrize("name,text", _NOT_LAND_DENIAL)
def test_not_land_denial(make_card, name, text):
    """Artifact/creature locks, a share of lands (Pox), a planeswalker ultimate, one enchanted
    permanent and remapping your OWN lands are not mass land denial."""
    card = make_card(name, mana_cost="{2}", type_line="Enchantment", oracle_text=text)
    assert _scan([(card, 1)])[1] == 0, name


@pytest.mark.parametrize("name,text", [
    ("Teferi, Timebender", "+2: Untap up to one target artifact or creature.\n−3: You gain 2 "
                           "life and draw two cards.\n−9: Take an extra turn after this one."),
    ("Ichormoon Gauntlet", 'Planeswalkers you control have "[0]: Proliferate" and "[−12]: Take '
                           'an extra turn after this one."'),
    ("Magosi, the Waterveil", "This land enters tapped.\n{T}: Add {U}.\n{U}, {T}: Put an eon counter "
                              "on this land. Skip your next turn.\n{T}, Remove an eon counter from "
                              "this land and return it to its owner's hand: Take an extra turn "
                              "after this one."),
])
def test_ultimates_and_turn_shifts_are_not_extra_turn_cards(make_card, name, text):
    card = make_card(name, mana_cost="{3}", type_line="Legendary Planeswalker", oracle_text=text)
    assert _scan([(card, 1)])[0] == 0, name


def test_a_real_extra_turn_spell_and_a_small_loyalty_cost_still_count(make_card):
    warp = make_card("Time Warp", mana_cost="{3}{U}{U}", type_line="Sorcery",
                     oracle_text="Target player takes an extra turn after this one.")
    small = make_card("Small Walker", mana_cost="{3}", type_line="Planeswalker",
                      oracle_text="−3: Take an extra turn after this one.")
    assert _scan([(warp, 1), (small, 1)])[0] == 2


def test_builder_and_engine_share_one_rules_module():
    """They used to hold two copies of the patterns, kept equal by a test; now there is one."""
    import bracket as root
    from mythgauntlet import bracket_rules
    from mythgauntlet.ratings import bracket as engine
    assert engine.is_mass_land_denial is root.is_mass_land_denial is bracket_rules.is_mass_land_denial
    assert engine.extra_turns_of is root.extra_turns_of
    assert engine.BRACKET_LABELS is root.BRACKET_LABELS


def test_three_fast_mana_game_changers_need_bracket_four(make_card, forest):
    """Fast mana is barred at 3 even inside its three Game Changers, and capped at three at 4."""
    names = ["Mox Opal", "Mana Vault", "Ancient Tomb", "Chrome Mox"]
    def est(n):
        return estimate_bracket([(forest, 90)] + [(_gc(make_card, x), 1) for x in names[:n]], [])
    assert (est(1).bracket, est(3).bracket, est(4).bracket) == (4, 4, 5)
    assert any("fast-mana" in r and "Mox Opal" in r for r in est(1).reasons)
