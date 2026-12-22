"""Bracket estimate: synthesize the measured axes into an official 1-5 Commander Bracket.

This is the headline user-facing output ("what bracket is my deck?"), on the official rules of
2026-12-14 (`mythgauntlet.bracket_rules`, the one copy shared with the builder and the label
audit). Three things decide it, in this order:

1. THE CARD RULES set a floor (`rules_floor`): Game Changers, fast mana, two-card combos, extra
   turns, mass land denial. A floor is the lowest bracket that allows the deck, not a placement.
2. TWO EXPECTATIONS can raise that floor. They are this engine's reading of how the brackets are
   described, NOT card rules, and their reasons say "expected":
     * an in-deck game-ending combo of three or more cards, or a storm go-off, plays like at least
       Bracket 3. The rules bar only two-card combos, but Brackets 1-2 are described as games won
       step by step.
     * a go-off engine that kills before turn six on average plays like Bracket 4. "Around seven
       turns" is Bracket 3 and "around five" is Bracket 4; six is the midpoint. Checked on one known
       deck (Prismari, the Inspiration: average kill turn 4.73, zero Game Changers, its playgroup
       calls it high-power) and the three corpus decks that go off (7.98 / 8.00 / 10.17, unmoved).
       That is a small sample, recorded as such.
3. MEASURED STRENGTH (`strength_model`) places the deck from the floor up.

There is no separate "this is cEDH" test. The old one (a terminal two-card combo in a deck that
does not win by combat) told old Bracket 4 from old Bracket 5, and both are Bracket 5 now. On the
translated labels it moved 18 decks that the rules allow at 4, none of them an old 5, and made the
fit no better (65.9% exact with it, 66.0% without), so it is gone.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from mythgauntlet.bracket_rules import (
    BRACKET_LABELS,
    deck_facts,
    extra_turns_of,
    is_mass_land_denial,
    rules_floor,
    violations,
)
from mythgauntlet.data.spellbook import ComboAssessment
from mythgauntlet.model.card import Card
from mythgauntlet.ratings.strength_model import LABELS as _STRENGTH_LABELS
from mythgauntlet.ratings.strength_model import StrengthReading, strength_placement

# Average goldfish kill turn under which a go-off engine is past Bracket 3's "around seven turns".
_BRACKET_4_KILL_TURN = 6.0

# B1 vs B2 without a strength reading (offline scripts, an unfitted model): mean mana-base colour
# consistency, the only measured signal above "weak" at that line (Cohen's d +0.61, 170 anchors:
# accuracy 63.5%, recall 58%/69%). The parameter defaults to 1.0 so a deck nobody measured stays at 2.
_EXHIBITION_MANA = 0.80

# A gauntlet Meta-strength rating this high is a deck that beats tuned decks.
_UNLIMITED_META_RATING = 1650


@dataclass
class BracketEstimate:
    bracket: int  # 1-5
    label: str
    confidence: float  # 0-1
    reasons: list[str] = field(default_factory=list)
    game_changers: int = 0
    two_card_combos: int = 0  # the pairs Brackets 1-3 do not allow
    extra_turn_cards: int = 0
    mass_land_denial_cards: int = 0
    plays_up: bool = False  # strength sits just under the next bracket's cut
    # A VERIFIED in-deck combo (game-ending, or barred by the rules), whether or not it moved the
    # floor. Read this, never `reasons`: a combo that changed nothing gets no reason line.
    has_verified_combo: bool = False
    floor: int = 1         # card rules plus the expectations above
    rules_floor: int = 1   # the official card rules alone
    strength_score: float | None = None  # bracket scale; None without `strength_features`


def _scan(cards: list[tuple[Card, int]]) -> tuple[int, int]:
    """(extra-turn card copies, mass-land-denial card copies)."""
    extra = sum(n for c, n in cards if extra_turns_of(c.name, c.oracle_text))
    mld = sum(n for c, n in cards if is_mass_land_denial(c.name, c.oracle_text))
    return extra, mld


def expected_floor(combos: int, can_go_off: bool, avg_kill_turn: float | None) -> int:
    """The floor from the two expectations in the module docstring (not card rules)."""
    if can_go_off and avg_kill_turn is not None and avg_kill_turn < _BRACKET_4_KILL_TURN:
        return 4
    return 3 if combos or can_go_off else 1


def _driver_text(reading: StrengthReading) -> str:
    parts = [f"{_STRENGTH_LABELS.get(f, f)} {'+' if c >= 0 else '-'}"
             for f, c in reading.drivers if abs(c) >= 0.03]
    return f" (moved most by {', '.join(parts)})" if parts else ""


def _place_by_strength(reading: StrengthReading, floor: int, reasons: list[str]) -> tuple[int, bool]:
    """Bracket = max(floor, measured strength). Appends the reasons; returns (bracket, plays_up)."""
    bracket = max(floor, reading.bracket)
    reasons.append(
        f"measured speed + strength place it at Bracket {reading.bracket} "
        f"({BRACKET_LABELS[reading.bracket]}, score {reading.score:.2f}){_driver_text(reading)}"
    )
    if floor > reading.bracket:
        reasons.append(f"what the deck holds (above) requires at least Bracket {floor}")
    plays_up = reading.plays_up and bracket == reading.bracket and bracket < 5
    if plays_up:
        reasons.append(
            f"strength sits right at the Bracket {bracket}/{bracket + 1} line -- it may play "
            f"like a {bracket + 1} at some tables; read the axes"
        )
    return bracket, plays_up


def _place_by_rules(floor: int, manabase_consistency: float, reasons: list[str]) -> int:
    """No strength reading: the floor is all there is, except 1 vs 2 (see `_EXHIBITION_MANA`)."""
    if floor > 1:
        return floor
    holds = manabase_consistency >= _EXHIBITION_MANA
    bracket = 2 if holds else 1
    reasons.append(
        f"{'mana base holds up' if holds else 'thin mana base'} ({manabase_consistency:.0%} colour "
        f"consistency) -> Bracket {bracket} ({BRACKET_LABELS[bracket]})"
    )
    return bracket


def estimate_bracket(
    cards: list[tuple[Card, int]],
    commanders: list[Card],
    *,
    avg_kill_turn: float | None = None,  # goldfish mean kill turn
    manabase_consistency: float = 1.0,  # ratings/manabase.py mean colour probability (0-1)
    rule_combos: Sequence[tuple[str, ...]] | None = None,  # spellbook.two_card_rule_combos()
    two_card_combos: int = 0,  # a DECLARED count, for callers without a combo report
    combo_count: int = 0,  # in-deck game-ending combos of ANY size
    combo_profile: ComboAssessment | None = None,  # graded combos (a better reason line)
    can_go_off: bool = False,  # a storm/spellslinger nut-draw kill (sim/storm.py)
    combos_checked: bool = False,
    meta_rating: float | None = None,
    coverage_share: float = 1.0,
    strength_features: dict[str, float | None] | None = None,  # strength_model.features()
) -> BracketEstimate:
    """See the module docstring for the order things are decided in."""
    all_cards = list(cards) + [(c, 1) for c in commanders]
    # a combo report that found no barred pair beats a declared count
    pairs = (list(rule_combos) if rule_combos is not None
             else [("two declared pieces",)] * two_card_combos)
    facts = deck_facts(cards, commanders, pairs)
    extra_cards, mld_cards = _scan(all_cards)
    combos = max(combo_count, len(pairs), combo_profile.total if combo_profile is not None else 0)
    reasons: list[str] = []

    # --- 1. the official card rules ---
    official = floor = rules_floor(facts)
    if not facts.game_changers:
        reasons.append("0 Game Changers -> no Game Changer minimum")
    if official > 1:
        reasons.extend(f"{why} -> at least Bracket {official}" for why in violations(official - 1, facts))

    # --- 2. expectations ---
    expected = expected_floor(combos, can_go_off, avg_kill_turn)
    if combos and floor < 3:
        reasons.append(
            combo_profile.gate_reason() if combo_profile is not None and combo_profile.grades
            else f"{combos} in-deck game-ending combo(s) -> expected at Bracket 3 or higher")
    if can_go_off and floor < expected:   # an emergent combo-kill the combat clock cannot see
        reasons.append(
            "storm/spellslinger go-off (nut-draw kill) -> expected at Bracket 3 or higher"
            if expected == 3 else
            f"storm/spellslinger go-off converts by turn {avg_kill_turn:.1f} on average, well before "
            "Bracket 3's \"around seven turns\" -> expected at Bracket 4 or higher")
    floor = max(floor, expected)

    # --- 3. measured strength ---
    reading = strength_placement(strength_features) if strength_features is not None else None
    if reading is not None:
        bracket, plays_up = _place_by_strength(reading, floor, reasons)
    else:
        bracket, plays_up = _place_by_rules(floor, manabase_consistency, reasons), False
    if bracket == 4 and meta_rating is not None and meta_rating >= _UNLIMITED_META_RATING:
        bracket, plays_up = 5, False
        reasons.append(f"high gauntlet rating ({meta_rating:.0f}) -> Bracket 5 ({BRACKET_LABELS[5]})")

    # --- confidence ---
    if reading is not None:
        # how far the strength score sits from the nearest cut: a deck on a boundary is a
        # coin flip between two brackets, one in the middle of a band is not
        confidence = 0.55 + min(0.30, 0.6 * reading.margin)
        if floor > reading.bracket:
            confidence += 0.10  # the deck's own cards decided it, not a soft measurement
    else:
        confidence = 0.75
    if not combos_checked:
        # Two situations: a caller that DECLARED a count has already moved the floor above, so
        # "not checked" beside it would contradict the line that did it.
        reasons.append(
            f"note: {combos} combo(s) were DECLARED but not verified - the floor above used "
            "an unchecked count (run with --combos to verify)"
            if combos else
            "note: combos not checked (run with --combos for the two-card combo rule)"
        )
        confidence -= 0.15 if combos else 0.05
    confidence *= 0.6 + 0.4 * max(0.0, min(1.0, coverage_share))  # lower if semantics thin
    confidence = max(0.2, min(0.95, confidence))

    return BracketEstimate(
        bracket=bracket,
        label=BRACKET_LABELS[bracket],
        confidence=confidence,
        reasons=reasons,
        game_changers=len(facts.game_changers),
        two_card_combos=len(pairs),
        extra_turn_cards=extra_cards,
        mass_land_denial_cards=mld_cards,
        plays_up=plays_up,
        has_verified_combo=bool(combos) and combos_checked,
        floor=floor,
        rules_floor=official,
        strength_score=reading.score if reading is not None else None,
    )
