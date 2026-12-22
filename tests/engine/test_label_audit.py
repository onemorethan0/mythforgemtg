"""Corpus label audit: a bracket label the official card rules forbid is demoted, never guessed."""
from __future__ import annotations

from types import SimpleNamespace

from mythgauntlet.data import label_audit as la
from mythgauntlet.bracket_rules import DeckFacts
from mythgauntlet.data.spellbook import Combo, ComboReport, two_card_rule_combos


def _combo(cards, *produces, tag=None, templates=()):
    return Combo(id="x", cards=tuple(cards), produces=tuple(produces), bracket_tag=tag,
                 mana_needed="", popularity=None, templates=templates)


def _f(**kw):
    return DeckFacts(**kw)


def test_game_changer_limits_per_bracket():
    assert la.audit(2, _f(game_changers=("Rhystic Study",))).reasons == [
        "1 Game Changers (Rhystic Study); Bracket 2 allows none"]
    names = tuple("ABCDEFG")
    assert la.audit(3, _f(game_changers=names[:3])).ok
    assert not la.audit(3, _f(game_changers=names[:4])).ok
    assert la.audit(4, _f(game_changers=names[:6])).ok
    assert not la.audit(4, _f(game_changers=names)).ok
    assert la.audit(5, _f(game_changers=names, mass_land_denial=("Armageddon",), extra_turns=9)).ok


def test_brackets_1_to_3_forbid_two_card_combos():
    pair = _f(two_card_combos=(("Heliod, Sun-Crowned", "Walking Ballista"),))
    assert [la.audit(b, pair).ok for b in range(1, 6)] == [False, False, False, True, True]


def test_which_spellbook_pairs_the_two_card_rule_covers():
    report = ComboReport(identity="WBR", included=[
        _combo(["Blasphemous Act", "Repercussion"], "Near-infinite damage to all players"),
        _combo(["Approach of the Second Sun", "Windfall"], "Win the game", tag="R"),
        _combo(["Rite of Replication", "Biovisionary"], "Win the game", tag="C"),
        _combo(["A", "B", "C"], "Infinite colorless mana"),
        _combo(["Peregrine Drake", "Deadeye Navigator"], "Infinite colorless mana", templates=("a creature",)),
        _combo(["Basalt Monolith", "Rings of Brighthearth"], "Infinite colorless mana"),
        _combo(["Thassa's Oracle", "Demonic Consultation"], "Win the game", tag="R"),
    ], almost_included=[])
    # Demonic Consultation + Thassa's Oracle loops nothing: a check for "infinite" missed it
    assert set(two_card_rule_combos(report)) == {
        ("Basalt Monolith", "Rings of Brighthearth"), ("Thassa's Oracle", "Demonic Consultation")}


def test_audit_resolved_counts_commanders_and_skips_a_failed_lookup(make_card):
    cradle = make_card("Gaea's Cradle", type_line="Legendary Land")
    cradle.game_changer = True
    elf = make_card("Elf", mana_cost="{G}", type_line="Creature — Elf")
    deck = SimpleNamespace(cards=[(elf, 1)], commanders=[cradle])
    assert la.audit_resolved(deck, 2, None).reasons == [
        "1 Game Changers (Gaea's Cradle); Bracket 2 allows none"]


def test_mark_and_unmark_round_trip_keeps_the_layout():
    text = "# Deck\n# source: archidekt:1\n# bracket: 2\n\nCommander:\n1 X\n"
    result = la.audit(2, _f(game_changers=("Rhystic Study",)))
    marked = la.mark(text, result)
    assert marked.startswith("# Deck\n# source: archidekt:1\n# bracket_claimed: 2\n"
                             "# label_audit: fails the official Bracket 2 rules: 1 Game Changers")
    assert "allows none\n\nCommander:" in marked    # the blank line under the header survives
    assert la.LABEL_RE.search(marked) is None       # out of every `# bracket:` reader
    assert la.unmark(marked) == text
    assert la.mark(text, la.audit(2, _f())) == text


def test_mass_land_denial_is_barred_below_bracket_5():
    """Wizards names Blood Moon and Winter Orb as mass land denial; only Bracket 5 allows it."""
    moon = _f(mass_land_denial=("Blood Moon",))
    assert la.audit(3, moon).reasons == ["mass land denial (Blood Moon); Bracket 3 allows none"]
    assert not la.audit(4, moon).ok and la.audit(5, moon).ok


# --- labels from before the 2026-12-14 ladder ---

_OLD = "# D\n# fetched: 2026-11-08\n# bracket: {}\n\n1 X\n"


def test_old_labels_move_to_the_new_ladder():
    combo = _f(two_card_combos=(("A", "B"),))
    assert [la.translate(b, _f()) for b in range(1, 6)] == [1, 2, 3, 5, 5]
    assert la.translate(3, combo) == 4                                     # only legal from 4 up
    assert la.translate(2, combo) == 2                                     # the audit refuses it
    assert la.translate(3, _f(mass_land_denial=("Armageddon",))) == 3      # never allowed at old 3


def test_translating_a_file_keeps_the_original_number_and_runs_once():
    new = la.translate_text(_OLD.format(4), _f())
    assert "# bracket: 5\n# bracket_legacy: 4\n\n1 X" in new
    assert la.translate_text(new, _f()) == new


def test_a_current_label_is_not_translated():
    current = _OLD.format(4).replace("2026-11-08", "2026-12-20")
    assert la.translate_text(current, _f()) == current
    # fetched today, but the builder last touched it under the old ladder
    late = current.replace("# bracket", "# labelled: 2026-06-25\n# bracket", 1)
    assert "# bracket: 5" in la.translate_text(late, _f())


def test_a_label_the_old_rules_refused_is_never_promoted_to_fit():
    refused = _OLD.format(3).replace("# bracket: 3", "# bracket_claimed: 3\n# label_audit: 5 GCs")
    moved = la.translate_text(refused, _f(two_card_combos=(("A", "B"),)))
    assert "# bracket: 3\n# bracket_legacy: 3" in moved


def test_audit_resolved_names_the_land_denial_cards(make_card):
    moon = make_card("Blood Moon", mana_cost="{2}{R}", type_line="Enchantment",
                     oracle_text="Nonbasic lands are Mountains.")
    pox = make_card("Pox", mana_cost="{B}{B}{B}", type_line="Sorcery",
                    oracle_text="Each player loses a third of their life, then discards a third "
                                "of the cards in their hand, then sacrifices a third of the "
                                "creatures they control of their choice, then sacrifices a third "
                                "of the lands they control of their choice. Round up each time.")
    deck = SimpleNamespace(cards=[(moon, 1), (pox, 1)], commanders=[])
    assert la.audit_resolved(deck, 2, None).reasons == [
        "mass land denial (Blood Moon); Bracket 2 allows none"]
