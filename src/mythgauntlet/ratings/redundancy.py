"""Redundancy-based cut candidates: what the deck has too MUCH of.

The advisor needs a pool of cards worth cutting. The obvious heuristic — cut the
least-played card — is a trap. What sits at the bottom of a popularity ranking is pet
cards, silver bullets and utility the deck chose on purpose; those are the cards you
least want to lose. The cards actually worth cutting are the *redundant* ones: the
eleventh ramp piece in a deck that wanted ten.

So redundancy here is a property of the DECK, not of the card. A card is a cut candidate
when the functional role it fills is over-supplied relative to that role's target, and it
is a weak contributor to that role. A card with no recognised functional role is
`protected`: it can never be redundant, and it sorts to the back of the pool.

Gold set (spec: docs/SPEC_redundancy.md; role strengths and scores are measured against the
real `tags.analyze` and the live ROLE_TARGETS, not assumed). Deck context: ramp supply 18.0
(target 14 -> oversupply 4.0), removal supply 3.0 (target 4 -> oversupply 0.0).

| card (abridged oracle text)                            | role    | over | within | score |
|--------------------------------------------------------|---------|------|--------|-------|
| Llanowar Elves "{T}: Add {G}."                           | ramp    | 4.0  | 1.0    | 2.00  |
| Worn Powerstone "enters tapped. {T}: Add {C}{C}."        | ramp    | 4.0  | 2.0    | 1.33  |
| Cultivate "Search ... two basic land cards ... tapped"   | ramp    | 4.0  | 3.0    | 1.00  |
| Swords to Plowshares "Exile target creature."            | removal | 0.0  | 1.0    | 0.00  |
| pet card "Whenever a face-down creature ... scry 1."     | None    | 0.0  | 0.0    | 0.00  |

Cut order: Llanowar Elves, Worn Powerstone, Cultivate, Swords to Plowshares, pet card —
monotone in within-role strength across the three ramp spells. The last two rows are the
point: under the old popularity rule the pet card was the FIRST cut.
"""

from __future__ import annotations

from collections.abc import Iterable
import math
import re
from dataclasses import dataclass, replace

from mythgauntlet.model.card import Card
from mythgauntlet.model.deck import ResolvedDeck
from mythgauntlet.semantics import tags
from mythgauntlet.semantics.commander_lens import CommanderLens, LensFacts
from mythgauntlet.semantics.model import EffectVector

# What "too much of this role" means, CALIBRATED against real decks — the 60th percentile
# of what 120 corpus decks actually supply. Regenerate with `python scripts/role_targets.py`
# (`--check` diffs against this table).
#
# These used to be the BUILDER's slot plan (playstyle.DEFAULT_SLOTS), i.e. the app's opinion
# of a deck it is about to construct. That is the wrong baseline for judging a deck someone
# already owns, and measuring showed why: the plan sits BELOW the population median for ramp
# and draw and ABOVE it for removal and wipe —
#
#     role          plan   median supply
#     ramp            10            12.0
#     draw            10            14.5
#     removal          7             4.0
#     wipe             4             3.0
#     counterspell     3             0.0
#
# — so nearly every deck read as draw/ramp-oversupplied and essentially none ever read as
# removal-oversupplied. The cut pool came out systematically lopsided: draw 48.7% and ramp
# 34.5% of all suggestions against removal 1.5% and wipe 1.0%. That is an artifact of the
# baseline, not a judgement about any deck.
#
# p60 (not p50) so a role must clear a modest evidential bar before counting as over-served;
# swept against cut-pool balance, where p60 is the knee and p75 barely improves on it while
# pushing targets so high that little would ever flag. After: top role 32.8%, draw+ramp
# 57.8%, removal+wipe 17.1%.
#
# `counterspell` = 3 is now DERIVED rather than borrowed from the protection slot, which
# closes the calibration gap this module shipped with. A floor of 2 applies because the
# median deck runs ZERO counterspells and "any counterspell is redundant" is obviously wrong.
#
# `tutor` = 4, was 2. That p60 was measured under a `DECKS = 120` cap in the generator while
# the corpus has since reached 499; re-measured over all of them tutor is 4.0 and every other
# role is unchanged, so the cap looked harmless right up until it wasn't. Tutors were judged
# against HALF their real population target and the module over-flagged them accordingly:
# 13.8% of every cut suggestion before, 10.6% after, with the pool changing on 16% of decks.
# `--check` could not catch it because it re-measured under the same cap the constant came
# from — see the note on `DECKS` in `scripts/role_targets.py`.
#
# REGENERATED 2026-10-18 over 1,106 corpus decks, after the role-coverage pass in tags.py
# (treasure / cost-reduction ramp, alt-win / extra-combat / team-anthem finishers, top-of-library
# draw, basic-type land searches no longer tutors, the new `noncreature_removal` role). Two
# rows moved for reasons that predate that pass and were already failing `--check` on the
# untouched code: removal 4 -> 7 and wipe 3 -> 6 (the 2026-09-30 interaction-gating pass grew
# removal by ~1,400 cards and the corpus grew 499 -> 1,106; nothing regenerated). The rows the
# pass itself moved: ramp 14 -> 17, draw 16 -> 17, finisher 2 -> 4, tutor 4 -> 2.
# `noncreature_removal` is new; its raw p60 is 1 card and the MIN_TARGET floor makes it 2.
ROLE_TARGETS: dict[str, int] = {
    "ramp": 17,
    "draw": 18,
    "removal": 7,
    "noncreature_removal": 2,
    "wipe": 6,
    "counterspell": 3,
    "finisher": 4,
    "tutor": 2,
}


# What "too much of this role" means FOR A DECK PLAYING TO IT, where that differs from the
# population. Measured the same way as ROLE_TARGETS - the p60 of real supply - but over only
# the corpus decks detected as each archetype. Regenerate with
# `python scripts/archetype_role_targets.py` (`--check` diffs, `--audit` shows every
# candidate cell and the gate that rejected it).
#
# THE TABLE EXISTS BECAUSE ONE BASELINE CANNOT JUDGE EVERY DECK. `counterspell`'s population
# target is 3 supply units - the weight of a SINGLE card, because the median corpus deck runs
# zero - while the 24 corpus decks that are actually spellslinger decks supply a p60 of 12.
# Each was therefore scored 3x-to-9x over in counterspells and its interaction became the cut
# pool: the module told a Prismari deck to cut Flusterstorm and Mental Misstep, its two best
# counterspells. Same shape as "cut Eaten by Spiders from the spider deck", one level up -
# the earlier fix chose WHICH counterspell to offer, and could not stop the role being
# targeted at all.
#
# IT ONLY EVER RAISES A TARGET. A cell is baked only where the archetype supplies MORE than
# the population; there is no lowering half. The defect being fixed is false-positive cut
# suggestions, and a lower target manufactures more of them.
#
# Three gates, all measured over 499 corpus decks (full derivation in the script): at least
# 20 decks carry the theme; both halves of those decks independently exceed the population
# target; and the archetype wants at least 3 more supply units than the population. Five
# cells survive out of every candidate, and each is Magic-plausible on its face.
ARCHETYPE_ROLE_TARGETS: dict[str, dict[str, int]] = {
    "chaos": {"draw": 24},
    "draw_matters": {"counterspell": 12, "draw": 26},
    "landfall": {"ramp": 26},
    "lifegain": {"wipe": 9},
    "spellslinger": {"counterspell": 12, "draw": 27},
    "theft": {"counterspell": 6, "ramp": 23},
    "tokens": {"finisher": 7},
    "tribal_dragons": {"finisher": 12, "ramp": 27},
    "tribal_elves": {"finisher": 11, "ramp": 24, "tutor": 8},
    "tribal_humans": {"finisher": 8},
    "tribal_warriors": {"finisher": 11, "ramp": 22, "tutor": 6},
}


# Roles a deck's COLOURS cannot (usefully) fill -- measured, not assumed. ROLE_TARGETS is a
# colour-blind population baseline, so a Golgari deck was told it "lacks counterspells": a
# target of 3 supply units is one card the deck's colours do not print. A role is listed here
# only when the corpus shows the gap, by `python scripts/role_targets.py --by-identity` over 862
# decks with a resolved commander (9 more, identity empty = unresolved commander, excluded):
#
#     role          needs any of   decks WITH: p60 / share running any   decks LACKING: p60 / share
#     counterspell  U              9.0 / 84%   (n=450)                   0.0 / 12%   (n=412)
#     wipe          W, B or R      3.0 / 63%   (n=774)                   0.0 / 10%   (n=88)
#     finisher      R or G         3.0 / 60%   (n=639)                   0.0 / 17%   (n=223)
#
# `finisher` WAS REMOVED 2026-10-18. Its R/G gap was an artefact of a finisher role that only
# saw overrun / storm / X-burn / cheat-in effects, which are R/G by construction. Once static
# team anthems (Tempered Steel, Intangible Virtue), alt-wins (Thassa's Oracle, Mechanized
# Production) and extra combats count, decks LACKING R and G measure p60 2.0 with 51% running one
# (n=290; with: 5.0 / 75%, n=803) -- the lacking half is no longer zero, so the role fails the bar
# below and an Esper deck is no longer told its finishers are "not applicable".
#
# Re-measured at the same time (1,093 decks): `wipe` lacking W/B/R now measures p60 3.0 / 43%
# (n=106) -- it fails the bar too. That drift predates the finisher change (wipe tagging was not
# touched; the 2026-09-30 interaction pass counted blue mass bounce like Cyclonic Rift), and
# dropping it is a calibration decision left for its own pass.
#
# THE BAR: the lacking half's p60 is ZERO (a typical such deck supplies none at all, so a target
# of MIN_TARGET or more is unreachable by colours alone) while the having half sits at or above
# the role's own baseline target. Every other role/colour pair failed it -- ramp lacking G is
# still p60 10 (colourless rocks), draw lacking U/B is 12.5, removal and tutor barely move with
# colour -- so they are deliberately absent. The residual 10-17% of lacking decks that DO run the
# role (colourless artifacts) are why the flag says "not applicable", never "impossible".
#
# A requirement only ever ZEROES a target in `targets_for` when a colour identity is passed, and
# an EMPTY identity is treated as unknown (an unresolved commander looks identical to a true
# colourless one, and the two behave oppositely in the corpus).
ROLE_COLOR_REQUIREMENTS: dict[str, frozenset[str]] = {
    "counterspell": frozenset("U"),
    "wipe": frozenset("WBR"),
}


def role_applicable(role: str, color_identity: Iterable[str] | None) -> bool:
    """False only when `color_identity` is known (non-empty) and shares no colour with the
    role's `ROLE_COLOR_REQUIREMENTS` entry. None / empty identity / an unlisted role: True."""
    required = ROLE_COLOR_REQUIREMENTS.get(role)
    if required is None or not color_identity:
        return True
    return bool(required & set(color_identity))


def targets_for(
    themes: Iterable[str] | None,
    base: dict[str, int] | None = None,
    color_identity: Iterable[str] | None = None,
) -> dict[str, int]:
    """Role targets for a deck known to be playing `themes`.

    THIS IS THE CONTRACT, and its shape is the point. Archetype names arrive as PLAIN
    STRINGS. Detecting them is `deck_themes.detect_deck_themes`, which lives in Forge - a
    different process, whose modules are not on this engine's path - so the engine cannot
    import it and does not try. The caller detects; the engine is told. An unknown name is
    ignored rather than raising, so a Forge that learns a new archetype tomorrow degrades to
    the population baseline instead of breaking the advisor.

    Pass the deck's OWN detected themes, not `merge_themes`' output. The merged list
    deliberately retains commander themes the deck does NOT support (its tier 3), and raising
    a target for a plan the deck is not actually executing would re-open this bug from the
    other side - the deck would be allowed an oversupply it never had. It is also the signal
    the table was calibrated against, so anything else applies the numbers to a different
    measurement than produced them.

    Merges by MAX: with several archetypes, a role is judged against the most permissive
    target any of them earns. Under-flagging is the safe direction here, and a deck holding
    two archetypes has two plans to feed.

    `color_identity` (opt-in, default None = exactly the behaviour above) makes the targets
    colour-aware: a role whose `ROLE_COLOR_REQUIREMENTS` colours the deck lacks gets target 0,
    applied LAST so it beats an archetype raise (a spellslinger deck with no blue has no
    counterspell plan). Callers that do not pass it -- `advise`, `card_impact`, `swap_brief` --
    are unchanged; only the mentor opts in. See `role_applicable` for the empty-identity rule.
    """
    targets = dict(ROLE_TARGETS if base is None else base)   # never mutate the caller's dict
    for theme in themes or ():
        for role, target in ARCHETYPE_ROLE_TARGETS.get(theme, {}).items():
            targets[role] = max(targets.get(role, 0), target)
    if color_identity is not None:
        identity = frozenset(color_identity)
        for role in ROLE_COLOR_REQUIREMENTS:
            if role in targets and not role_applicable(role, identity):
                targets[role] = 0
    return targets


# The same p60 bar as ROLE_TARGETS, measured in CARDS (`role_card_counts`) instead of supply
# strength. A player asking "how many removal spells do I run vs the target" means cards, and
# ROLE_TARGETS cannot answer that: a wipe weighs 3.0, a counterspell 3.0, a tutor 2.0, a fetch
# 2.0 + its ramp, so "2 wipes vs target 6" read as a gap for a deck sitting exactly at the
# typical 2 (found on the Deck Mentor, Vraska, 2026-10-18 -- "ramp 13/17" was likewise 13 cards
# against a strength target; the card target is 12, so that deck is OVER on ramp). Regenerate
# with `python scripts/role_targets.py --cards`. Floor 1, not MIN_TARGET's 2: this is a "how
# many does a typical deck run" figure, and the median deck runs one counterspell / tutor.
# Measured 2026-10-18 over 1,106 corpus decks.
ROLE_CARD_TARGETS: dict[str, int] = {
    "ramp": 12,
    "draw": 11,
    "removal": 7,
    "noncreature_removal": 1,
    "wipe": 2,
    "counterspell": 1,
    "finisher": 2,
    "tutor": 1,
}

# ARCHETYPE_ROLE_TARGETS' cells, re-measured in cards over the SAME archetype decks (the cells
# already cleared that table's gates in strength units; this only changes the unit). Merged by
# MAX with ROLE_CARD_TARGETS, so landfall's 12 ramp cards -- its raise is fetch strength, not
# more cards -- leaves the population figure in place. `python scripts/archetype_role_targets.py
# --cards` re-measures it. 2026-10-18.
ARCHETYPE_ROLE_CARD_TARGETS: dict[str, dict[str, int]] = {
    "chaos": {"draw": 14},
    "draw_matters": {"counterspell": 4, "draw": 14},
    "landfall": {"ramp": 12},
    "lifegain": {"wipe": 3},
    "spellslinger": {"counterspell": 4, "draw": 16},
    "theft": {"counterspell": 2, "ramp": 13},
    "tokens": {"finisher": 3},
    "tribal_dragons": {"finisher": 5, "ramp": 19},
    "tribal_elves": {"finisher": 3, "ramp": 15, "tutor": 4},
    "tribal_humans": {"finisher": 4},
    "tribal_warriors": {"finisher": 3, "ramp": 14, "tutor": 3},
}


def card_targets_for(
    themes: Iterable[str] | None,
    color_identity: Iterable[str] | None = None,
) -> dict[str, int]:
    """`targets_for`, in CARDS: the same archetype MAX-merge and colour zeroing, applied to
    ROLE_CARD_TARGETS / ARCHETYPE_ROLE_CARD_TARGETS. Compare against `role_card_counts`."""
    targets = dict(ROLE_CARD_TARGETS)
    for theme in themes or ():
        for role, target in ARCHETYPE_ROLE_CARD_TARGETS.get(theme, {}).items():
            targets[role] = max(targets.get(role, 0), target)
    if color_identity is not None:
        identity = frozenset(color_identity)
        for role in ROLE_COLOR_REQUIREMENTS:
            if role in targets and not role_applicable(role, identity):
                targets[role] = 0
    return targets


ONE_SHOT_RAMP_CAP = 2.0  # one-shot lens Treasure as ramp; the weight `fetches_land` already uses
IMPULSE_WEIGHT = 0.5  # one impulse-drawn card, as a fraction of a card actually drawn


def card_roles(ev: EffectVector, facts: LensFacts | None = None) -> dict[str, float]:
    """The functional roles a card fills, and how strongly it fills each.

    An empty dict means the card has no role this module recognises — a pet card, a
    silver bullet, or something the rung-1 EffectVector simply can't see. That is treated
    as "never redundant", not as "worthless": the honest under-count, not a confident
    guess (see `score_card`).
    """
    roles = {
        # A Treasure engine and a magecraft Treasure (`mana_on_cast`, Storm-Kiln Artist) are
        # the same mana read two ways, so the larger of the two, never the sum. A cost reducer
        # (Geist of Saint Thalia, Semblance Anvil, Inspiring Statuary's improvise) is ramp as a
        # player counts it; `cost_reduction` already covers `spell_cost_reduction`'s shapes.
        "ramp": (float(ev.ramp_sources) + (2.0 if ev.fetches_land else 0.0)
                 + float(max(ev.treasure_ramp, ev.mana_on_cast))
                 + float(max(ev.cost_reduction, ev.spell_cost_reduction))
                 + (min(float(facts.payoff_treasure), ONE_SHOT_RAMP_CAP)
                    if facts is not None and facts.payoff_treasure > 0 else 0.0)),
        # Impulse draw (Light Up the Stage, Outpost Siege) counts at HALF a drawn card: the
        # window closes (this turn, or the end of the next one) and lands still need a land drop,
        # so Light Up the Stage's two cards weigh one cantrip and Outpost Siege's one card a
        # turn weighs 0.75 against a draw engine's 1.5.
        "draw": (float(ev.draw_cards) + 1.5 * ev.engine_draw
                 + (1.5 if ev.top_of_library else 0.0)
                 + IMPULSE_WEIGHT * (ev.impulse_draw + 1.5 * ev.impulse_engine)),
        "removal": float(ev.removal),
        # Kept apart from `removal` on purpose (tags._NONCREATURE_OBJECT_RE).
        "noncreature_removal": 1.0 if ev.noncreature_removal else 0.0,
        "wipe": 3.0 if ev.board_wipe else 0.0,
        "counterspell": 3.0 if ev.counterspell else 0.0,
        "tutor": 2.0 if ev.tutor else 0.0,
        "finisher": (
            2.0 * ev.overrun_pump
            + (3.0 if ev.overrun_scales else 0.0)
            + (3.0 if ev.grants_storm else 0.0)
            + (2.0 if ev.scaling_burn or ev.scaling_drain else 0.0)
            + (2.0 if ev.cheats_creatures else 0.0)
            + (3.0 if ev.alt_win else 0.0)
            + (2.0 if ev.extra_combat else 0.0)
            + (2.0 if ev.team_anthem else 0.0)
        ),
    }
    return {role: strength for role, strength in roles.items() if strength > 0.0}


def roles_for(card: Card, lens: CommanderLens | None = None) -> dict[str, float]:
    """The ONE call shape for a card's roles: `card_roles` over `tags.analyze`, plus the
    commander lens facts when a lens is given. No lens is byte-identical to the old call."""
    facts = lens.facts_for(card) if lens is not None else None
    return card_roles(tags.analyze(card), facts)


def role_supply(resolved: ResolvedDeck, lens: CommanderLens | None = None) -> dict[str, float]:
    """How much of each role the deck's nonland spells supply, counts included.

    Commanders are excluded on purpose: the commander is never a cut candidate, and
    counting it would inflate the very role it defines, making the deck look over-supplied
    in its own strategy.
    """
    supply: dict[str, float] = {}
    for card, count in resolved.cards:
        if card.is_land:
            continue
        for role, strength in roles_for(card, lens).items():
            supply[role] = supply.get(role, 0.0) + strength * count
    return supply


def role_card_counts(resolved: ResolvedDeck, lens: CommanderLens | None = None) -> dict[str, int]:
    """How many nonland CARDS (copies counted) fill each role -- the unit a player means by
    "how many wipes do I run". `role_supply` is a STRENGTH score (a wipe is 3.0, a
    counterspell 3.0, a tutor 2.0) and reads as a card count the moment it is printed next
    to a target; this is the count. Same commander exclusion and land skip as `role_supply`
    so the two always describe the same cards."""
    counts: dict[str, int] = {}
    for card, count in resolved.cards:
        if card.is_land:
            continue
        for role in roles_for(card, lens):
            counts[role] = counts.get(role, 0) + count
    return counts


@dataclass(frozen=True)
class RedundancyScore:
    """Why one card is (or isn't) a cut candidate."""

    card: Card
    role: str | None       # the role it is most over-supplied in; None when roleless
    oversupply: float      # supply[role] - target[role], clamped at 0.0
    within_role: float     # this card's own strength in that role
    score: float           # higher = better cut candidate
    protected: bool        # roleless: never redundant, sorts last


def score_card(
    card: Card,
    supply: dict[str, float],
    targets: dict[str, int] | None = None,
    lens: CommanderLens | None = None,
) -> RedundancyScore:
    """Score one card's redundancy against the deck's role supply.

    The card is judged on the role it is MOST over-supplied in. The score combines two
    ideas that pull in opposite directions:

      score = oversupply / (1 + within_role)

    Oversupply raises it — a role the deck has ten too many of is where cuts should come
    from. Within-role strength LOWERS it, because once you've decided ramp is over-served
    you cut the worst ramp spell, not the best one.

    THE SHAPE IS A DESIGN CHOICE THAT MEASUREMENT CANNOT SETTLE, and an earlier version of
    this docstring was too confident about it. `oversupply * within_role` — the inverse —
    was called "a defect, not an approximation" here. Measured over 20 corpus decks it is
    indistinguishable: mean total advisor gain 164.38 against this shape's 165.42 across
    four sim seeds, with the per-seed spread (79 to 231) an order of magnitude larger than
    the difference. A single seed favoured the inverse by 11%, which is noise.

    Nor is the Magic argument one-sided. `within_role` measures DEDICATION to the role, not
    card quality: a high score means a pure ramp spell, a low one a hybrid doing other work
    too. On Atraxa the inverse cuts Crop Rotation / Rampant Growth / Farseek and keeps
    Crystalline Crawler and Biophagus, which also serve the counters plan — a defensible
    answer. Only 1 of 5 sampled decks produced a different pool at all.

    Kept as-is because nothing measured argues for changing it, not because it is proven.

    A card whose roles are all at or under target scores 0.0 — correctly, it is not
    redundant at all.
    """
    if targets is None:            # `or` would silently ignore a deliberate empty dict
        targets = ROLE_TARGETS
    roles = roles_for(card, lens)
    if not roles:
        return RedundancyScore(card, None, 0.0, 0.0, 0.0, protected=True)
    # A card the commander lens flags is doing commander-specific work: never offered as a cut.
    lens_protected = lens is not None and not lens.facts_for(card).empty

    # Highest oversupply wins; ties break on role name so the choice is deterministic.
    best_role, best_over, best_within = None, -1.0, 0.0
    for role in sorted(roles):
        over = max(0.0, supply.get(role, 0.0) - float(targets.get(role, 0)))
        if over > best_over:
            best_role, best_over, best_within = role, over, roles[role]

    best_within += _efficiency(card)
    return RedundancyScore(
        card=card,
        role=best_role,
        oversupply=best_over,
        within_role=best_within,
        score=best_over / (1.0 + best_within),
        protected=lens_protected,
    )


# Mana value at or above which a card earns no efficiency credit, and the credit a free
# spell earns. Deliberately small — this refines an ORDER, it must not swamp `oversupply`.
_EFFICIENCY_CAP = 4
_EFFICIENCY_WEIGHT = 0.5


def _efficiency(card: Card) -> float:
    """Within-role quality from mana cost, because the role tag alone supplies none.

    `card_roles` returns a FIXED strength per role, so `within_role` is constant for four of
    the seven roles — measured over 40 corpus decks: counterspell 3.0 on all 54 cards,
    removal 1.0 on all 167, tutor 2.0 on all 51, wipe 3.0 on all 49. For those roles
    `oversupply / (1 + within_role)` is a per-role constant, so the module's central promise
    — "you cut the worst ramp spell, not the best one" — was simply not implemented: every
    card in the role tied and the ordering fell through to the least-played tiebreak.

    That is how a Prismari spellslinger deck came to be told to cut **Flusterstorm** and
    **Mental Misstep**, its two best counterspells, ahead of a 3-mana Mana Sculpt.

    Cost is the honest signal available at rung 1: within one role, the cheaper card is the
    better one (Swords to Plowshares over a five-mana removal spell; Flusterstorm over Mana
    Sculpt). Cheap cards earn a higher `within_role`, which LOWERS their cut score, so the
    expensive member of an over-served role is offered first. It is a refinement, not a
    quality model — it cannot tell a good three-drop from a bad one.
    """
    mv = getattr(card, "mana_value", None)
    if mv is None:
        return 0.0
    return max(0, _EFFICIENCY_CAP - mv) * _EFFICIENCY_WEIGHT


def _rank_key(card: Card) -> int:
    """EDHREC rank for tie-breaking, with unknown treated as least-played.

    `card.edhrec_rank or 10**9` reads the same and is wrong: it maps rank 0 to unknown.
    Same bug the collection pool already fixed once.
    """
    return card.edhrec_rank if card.edhrec_rank is not None else 10**9


def _normalize_lift_name(name: str) -> str:
    """Lookup key for matching `lift` across the Forge/engine process boundary.

    Forge's `edhrec_lift.normalize_name` (front face, casefolded, whitespace collapsed) is
    the convention a caller's `lift` dict is built under — Forge is the only realistic
    producer of this data (see `rank_redundant`'s docstring). `card.name` here is the
    engine's own exact-cased display name, so the lookup must apply the SAME rule or a
    `lift` dict built by Forge would silently match nothing and this whole tiebreak would
    be a permanent, undetectable no-op — exactly the kind of quiet failure this repo's
    process-boundary contracts (e.g. `commander_slug`, pinned by
    `test_slug_matches_the_engine_implementation`) exist to prevent.
    """
    return " ".join(name.split(" // ")[0].casefold().split())


def _lift_key(card: Card, lift: dict[str, float] | None) -> float:
    """EDHREC synergy for tie-breaking, most-generic-staple first (KNOWN OPEN S12).

    `lift` is a commander-relative signed fraction from `mythgauntlet.data.edhrec` — negative
    means "this card is played more OUTSIDE this commander's decks than in them" (a generic
    staple, safe to cut), positive means it concentrates on decks with this commander (this
    deck's own plan). Ascending sort puts the most negative first, i.e. offered as a cut
    before a positive-lift card at the same redundancy score.

    A missing `lift` (caller didn't supply one) or a card absent from it (EDHREC's page lists
    only ~250 cards, see `lift_stats.py`'s measured 16-76% coverage) both return 0.0 — NEUTRAL,
    not "safe to cut". Treating an unmeasured card as a known staple would be exactly the
    confident-fabrication failure this repo avoids elsewhere (`edhrec_lift.py`'s "unknown
    outranks measured-negative" rule is the same judgment call in the opposite direction).
    A 0.0 tie falls through to the existing `_rank_key` least-played tiebreak unchanged, so
    supplying no `lift` (every caller before this) reproduces the prior ordering byte-for-byte.

    This is the tiebreak S12 (`docs/ROADMAP.md`) flagged as undecided when nothing is
    over-supplied: `oversupply` is 0.0 for every roled card, so `score` ties across the whole
    pool and ordering fell through entirely to least-played — the rule this module replaced.
    Two PRIOR fixes (un-clamped headroom; inverted tiebreak) were measured and rejected; this
    is a third, independent signal (EDHREC lift, not role/oversupply) tried specifically
    because it comes from data neither prior attempt touched.

    IT ALSO CLOSES S13'S CANARY, UNMODIFIED — measured 2026-08-26, not designed for it. S13
    is a DIFFERENT tie: `card_roles` gives counterspell/wipe a fixed per-card strength, so two
    same-cost counterspells score identically once the role is genuinely over target (not the
    0.0 case above). `_lift_key` sits in the sort key for EVERY tie in `rank_redundant`, not
    only the degenerate one, so it resolves this shape too, for free. Swept over the 255
    corpus decks with a cached commander page: the top redundant pick changes for 66, and on
    the 40 numerically-comparable cases (both old and new picks measured), the new pick's
    lift is lower every time — 0 regressions, same class of result S12 measured for its own
    case. Reproduces the real S13 canary (`archidekt-13708248`, Omo/landfall): without lift,
    Flusterstorm — unmeasured on Omo's own EDHREC page — is offered over An Offer You Can't
    Refuse (measured there at lift -0.07) purely because it is the less-played of the two on
    the trailing tiebreak; with lift wired (the live `/advise` route has passed it since S12
    shipped), the generic staple is offered first instead. Coverage is still the honest
    partial figure `lift_stats.py` already documents (16-76%) — a deck whose commander has no
    cached EDHREC page gets none of this, and the underlying fixed-strength scoring in
    `card_roles` is untouched. See ROADMAP.md S13 for the full write-up.
    """
    if not lift:
        return 0.0
    return lift.get(_normalize_lift_name(card.name), 0.0)


# A typed lord is on-plan when its type covers at least this many of the deck's creatures (and
# this share of them). Calibrated on the owner's Borg Queen list (2026-11-09): Tempered Steel and
# Locutus cover its artifact creatures, and the role model had ranked both as the deck's most
# replaceable "finishers" -- Advise offered Locutus as the cut and the verdicts called Steel weak.
PLAN_LORD_MIN = 6
PLAN_LORD_SHARE = 0.25


def plan_lords(resolved: ResolvedDeck) -> frozenset[str]:
    """Typed lords (sim/tier0_readers.typed_anthems) whose type is a real share of the deck's
    own creatures: plan cards, never offered as a redundant cut. A lord for a type the deck
    barely plays is NOT protected -- that one really is a weak card here."""
    from mythgauntlet.sim.tier0_readers import type_matches, typed_anthems
    bodies = [c for c, n in resolved.cards for _ in range(n) if c.is_creature]
    bodies += [c for c in resolved.commanders if c.is_creature]
    need = max(PLAN_LORD_MIN, math.ceil(PLAN_LORD_SHARE * len(bodies)))
    out = set()
    for card, _n in resolved.cards:
        for ta in typed_anthems(card.name, card.oracle_text or ""):
            hits = sum(1 for c in bodies if not (ta.others and c.name == card.name)
                       and type_matches(ta, c.type_line or "", c.keywords or (), c.colors or ()))
            if hits >= need:
                out.add(card.name)
    return frozenset(out)


_WIN_THE_GAME_RE = re.compile(r"\byou win the game\b", re.IGNORECASE)
# The two selective-wipe shapes whose exemption we can check against the deck itself. Each is a wipe
# that spares exactly what the deck is built from, so it is a plan card, not an interchangeable
# "board wipe" in a role-count (Locutus of Borg, 2026-11-11: Kindred Judgment and Battle of Wolf 359
# were offered as cuts for being the 4th and 5th wipe, in a deck of Borg artifact creatures where
# both wipe only the opponents'). Anything else stays an ordinary wipe.
_SPARES_CHOSEN_TYPE_RE = re.compile(r"creatures that aren'?t of the chosen type", re.IGNORECASE)
_SPARES_ARTIFACTS_RE = re.compile(r"\b(?:all|each) nonartifact creatures?\b", re.IGNORECASE)
_WIPE_VERB_RE = re.compile(r"\b(?:destroy all|exile all|get -|gets -|deals? \d+ damage to each|"
                           r"deals? x damage to each)", re.IGNORECASE)


def _creature_subtypes(card: Card) -> set[str]:
    front = (card.type_line or "").split("//")[0]
    if "—" not in front and " - " not in front:
        return set()
    return {w for w in re.split(r"[—\-]", front, maxsplit=1)[1].split() if w}


def plan_protected(resolved: ResolvedDeck) -> dict[str, str]:
    """Cards that are the deck's PLAN even though a role count calls them spare: {name: why}.

    - a card that wins the game by its own text ("you win the game"): an alternate win condition
      the goldfish cannot play out, so no measurement will ever defend it and a "surplus finisher"
      count would cut it (Mechanized Production in a deck whose Borg tokens share one name).
    - a selective wipe that spares the deck's own bodies: "creatures that aren't of the chosen type"
      when one creature type is a real share of the deck, "nonartifact creatures" when artifact
      creatures are."""
    bodies = [c for c, n in resolved.cards for _ in range(n) if c.is_creature]
    bodies += [c for c in resolved.commanders if c.is_creature]
    need = max(PLAN_LORD_MIN, math.ceil(PLAN_LORD_SHARE * len(bodies)))
    types: dict[str, int] = {}
    for c in bodies:
        for t in _creature_subtypes(c):
            types[t] = types.get(t, 0) + 1
    top_type, top_n = max(types.items(), key=lambda kv: kv[1], default=("", 0))
    artifact_bodies = sum(1 for c in bodies if c.has_type("Artifact"))
    zone = {c.name for c in resolved.commanders}
    out: dict[str, str] = {}
    for card, _n in resolved.cards:
        if card.name in zone:
            continue
        text = card.oracle_text or ""
        if _WIN_THE_GAME_RE.search(text):
            out[card.name] = "it can win the game by its own text (an alternate win condition)"
        elif (not card.is_creature and _WIPE_VERB_RE.search(text)
              and _SPARES_CHOSEN_TYPE_RE.search(text) and top_n >= need):
            out[card.name] = (f"a wipe that spares the deck's own {top_type} creatures "
                              f"({top_n} of its {len(bodies)})")
        elif (not card.is_creature and _WIPE_VERB_RE.search(text)
              and _SPARES_ARTIFACTS_RE.search(text) and artifact_bodies >= need):
            out[card.name] = (f"a wipe that spares the deck's own artifact creatures "
                              f"({artifact_bodies} of its {len(bodies)})")
    return out


def selective_wipes(resolved: ResolvedDeck) -> frozenset[str]:
    """Names of the deck's wipes that spare what the deck is built from (see `plan_protected`):
    a plan card, not a sign the deck wants to sweep the board."""
    return frozenset(n for n, why in plan_protected(resolved).items()
                     if why.startswith("a wipe that spares"))


def rank_redundant(
    resolved: ResolvedDeck,
    k: int,
    *,
    targets: dict[str, int] | None = None,
    lift: dict[str, float] | None = None,
    lens: CommanderLens | None = None,
) -> list[Card]:
    """The deck's `k` best cut candidates, most redundant first.

    Ordering: redundant cards by score (descending), then by EDHREC lift ascending (see
    `_lift_key` — most generic-staple first, a no-op when `lift` is None or a card is
    unmeasured), then — among cards still tied — the least-played one first, since that is
    the safest of a set of interchangeable pieces. Protected (roleless) cards always sort
    last and are only returned when there aren't enough scored cards to fill `k`, so a deck
    of pure pet cards still yields a pool rather than nothing.

    `lift` is a plain `{card name: synergy}` dict, exactly the contract `targets_for(themes)`
    already uses for archetype names: this module is pure and offline, so it does not fetch
    EDHREC itself (mirrors why `targets_for` is *told* archetypes rather than detecting them).
    Build one from `mythgauntlet.data.edhrec.fetch_commander`/`parse_commander_page` and pass
    it in; omit it for the pre-existing, network-free ordering.

    Deterministic: equal scores, equal lift and equal ranks fall through to card name.
    """
    k = max(1, k)
    supply = role_supply(resolved, lens)

    scored: list[RedundancyScore] = []
    seen: set[str] = set()             # Card is a mutable dataclass -> unhashable; key by name
    for card, _count in resolved.cards:
        if card.is_land or card.name in seen:
            continue
        seen.add(card.name)
        scored.append(score_card(card, supply, targets, lens))
    lords = plan_lords(resolved)
    if lords:
        scored = [replace(s, protected=True) if s.card.name in lords else s for s in scored]

    candidates = [s for s in scored if not s.protected]
    protected = [s for s in scored if s.protected]
    candidates.sort(
        key=lambda s: (-s.score, _lift_key(s.card, lift), -_rank_key(s.card), s.card.name)
    )
    protected.sort(key=lambda s: s.card.name)

    return [s.card for s in (candidates + protected)[:k]]
