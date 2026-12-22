"""Commander Spellbook combo lookup (docs/DATA_SOURCES.md).

Commander Spellbook is the community's canonical combo database. Its open
`find-my-combos` endpoint takes a decklist and returns the combos the deck contains
("included") plus near-misses one card away ("almost included") — exactly what the
Ceiling axis and the official bracket combo gates need.

Network happens only in `find_combos` (cached by decklist hash under data/spellbook/).
Parsing is pure and defensive for offline tests.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import requests

from mythgauntlet.config import USER_AGENT, data_dir
from mythgauntlet.model.card import normalize_name

if TYPE_CHECKING:  # type-only; determinism verdicts are injected, never imported at runtime
    from mythgauntlet.semantics.combo_rules import DeterminismVerdict

# A combo is treated as game-ending when it produces one of these terminal payoffs.
# Deliberately conservative: "infinite mana" alone is NOT a win (it needs an outlet), so
# we require an actually-lethal feature. Heuristic, documented (docs/SIMULATION.md).
_WINNING_FEATURE_RE = re.compile(
    r"win the game|wins the game|loses the game|each opponent loses|"
    r"infinite (?:combat )?damage|infinite (?:life ?loss|drain|mill|poison)|"
    r"infinite turns|near-infinite (?:damage|mill)|"
    r"infinite (?:creature |1/1 )?tokens",  # an infinite board wins the next combat
    re.IGNORECASE,
)

API_URL = "https://backend.commanderspellbook.com/find-my-combos"
HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/json"}
# Re-ask Spellbook weekly, matching scryfall.MAX_AGE_DAYS. Their combo database grows
# continuously and this is the signal that lifts a deck from Bracket 2 to Bracket 3.
MAX_AGE_DAYS = 7


@dataclass(frozen=True)
class Combo:
    id: str
    cards: tuple[str, ...]  # card names the combo uses
    produces: tuple[str, ...]  # result features, e.g. 'Infinite colorless mana'
    bracket_tag: str | None  # Spellbook's own bracket categorization
    mana_needed: str
    popularity: int | None
    # Enrichment (previously discarded) — the qualifiers that separate a real wincon from a
    # durdle. Defaulted so older callers / fixtures that build a Combo positionally still work.
    mana_value: int = 0  # Spellbook's manaValueNeeded (total mana to go off)
    description: str = ""  # the step-by-step loop text
    notable_prerequisites: str = ""  # non-trivial game-state the combo needs
    easy_prerequisites: str = ""  # trivial setup (e.g. "a creature on the battlefield")
    # Per piece, aligned with `cards` (B33's combo clock; empty for hand-built combos, which
    # the clock then declines to time): where the piece must be when the combo starts
    # (Spellbook zone codes: B battlefield, H hand, G graveyard, E exile, L library, C command
    # zone; any one of the listed zones), whether it must be free of summoning sickness,
    # whether Spellbook names any OTHER required state (counters, attached to ...), and how
    # many copies it uses.
    zones: tuple[tuple[str, ...], ...] = ()
    needs_untapped: tuple[bool, ...] = ()
    other_state: tuple[bool, ...] = ()
    quantities: tuple[int, ...] = ()
    # Generic cards the combo also needs ("Persist Creature", "Haste Enabler"): Spellbook
    # templates, not named cards, so a deck may or may not fill them.
    templates: tuple[str, ...] = ()

    @property
    def is_two_card(self) -> bool:
        return len(self.cards) == 2

    def missing_from(self, deck_names: set[str]) -> tuple[str, ...]:
        """Cards this combo needs that a deck (normalized names) doesn't have."""
        return tuple(c for c in self.cards if normalize_name(c) not in deck_names)


@dataclass
class ComboReport:
    identity: str
    included: list[Combo]
    almost_included: list[Combo]

    @property
    def two_card_count(self) -> int:
        return sum(1 for c in self.included if c.is_two_card)


# --- "No two-card combos" (Brackets 1-3, rules of 2026-12-14) -------------------------------
# Wizards bars two-card COMBOS, not only infinite ones: Demonic Consultation + Thassa's Oracle,
# "arguably the strongest two-card combo in Commander" in their words, loops nothing. What
# counts here, in order of how sure we can be:
#   * any truly INFINITE result;
#   * a result that ends the game for the table, unless Spellbook itself files the pair under its
#     mild tags (C core / O oddball / E exhibition: Rite of Replication + Biovisionary);
#   * a kill Spellbook only calls "near-infinite", or one that takes out a single player, when it
#     tags the pair R (ruthless): Tivit + Time Sieve, Malcolm + Glint-Horn Buccaneer. Blasphemous
#     Act + Repercussion (C) is a big finite play and stays out.
# Never: a variant that also needs a generic card ("requires"), which is a third card; Approach of
# the Second Sun + a tutor, where one card wins by itself. Two-card LOCKS are not counted -- an
# honest under-count, since the announcement does not say.
_TRULY_INFINITE_RE = re.compile(r"(?<!near-)\binfinite\b", re.IGNORECASE)
_TABLE_WIN_RE = re.compile(r"^(?:win the game|each opponent loses the game)$", re.IGNORECASE)
_KILL_RE = re.compile(r"\bloses the game\b|^win the game\b|"
                      r"^near-infinite (?:combat )?(?:damage|life ?loss|mill|turns)\b", re.IGNORECASE)
_WINS_ALONE = frozenset({"approach of the second sun"})


def is_two_card_rule_combo(combo: Combo) -> bool:
    """Whether the "no two-card combos" line of Brackets 1-3 covers this combo."""
    if not combo.is_two_card or combo.templates:
        return False
    if any(_TRULY_INFINITE_RE.search(f) for f in combo.produces):
        return True
    if any(normalize_name(c) in _WINS_ALONE for c in combo.cards):
        return False
    tag = (combo.bracket_tag or "").upper()
    if tag in ("R", "S", "P") and any(_TABLE_WIN_RE.search(f) for f in combo.produces):
        return True
    return tag == "R" and any(_KILL_RE.search(f) for f in combo.produces)


def two_card_rule_combos(report: ComboReport) -> list[tuple[str, ...]]:
    """The in-deck card pairs that Brackets 1-3 do not allow, most popular first, once each."""
    hits = sorted((c for c in report.included if is_two_card_rule_combo(c)),
                  key=lambda c: -(c.popularity or 0))
    return list({frozenset(c.cards): c.cards for c in reversed(hits)}.values())[::-1]


def is_winning_combo(combo: Combo) -> bool:
    """True if any produced feature ends the game (see _WINNING_FEATURE_RE)."""
    return any(_WINNING_FEATURE_RE.search(f) for f in combo.produces)


def winning_combos(report: ComboReport) -> list[frozenset[str]]:
    """Included game-ending combos as sets of normalized piece names.

    The T2 engine (sim/tier2.py) treats a deck as able to win once all pieces of one of
    these sets are simultaneously on its battlefield and no longer summoning-sick.
    """
    out: list[frozenset[str]] = []
    for combo in report.included:
        if is_winning_combo(combo):
            out.append(frozenset(normalize_name(c) for c in combo.cards))
    return out


# --- Combo grading (Layer 1: metadata-only reliability; docs/SIMULATION.md) --------------
# The bracket combo expectation used to treat EVERY game-ending combo identically ("any -> min
# Bracket 3"), so a 3-piece, commander-dependent, {W}{W} infinite-TOKEN loop (Spellbook's
# own bracketTag "E") scored the same as a 2-card, zero-mana "each opponent loses the game".
# These grades expose the qualifiers Spellbook already ships so the gate and the explanations
# can tell a real wincon from a durdle. Deliberately METADATA-ONLY: rules/errata determinism
# (random / coin-flip / mandatory-loop draws, CR 732/104.4b -- verified 2026-08-24; a prior
# version of this comment cited CR 720, since reassigned by WotC to Omen Cards) is a separate
# Layer 2 and is NOT judged here. is_winning_combo() is left untouched -- this only refines
# the winners it already finds.

# Features that WIN the turn the loop assembles, with no extra combat step or outlet needed.
_TERMINAL_FEATURE_RE = re.compile(
    r"win the game|wins the game|loses the game|each opponent loses|"
    r"infinite (?:combat )?damage|infinite (?:life ?loss|drain|mill|poison)|"
    r"infinite turns",
    re.IGNORECASE,
)


def is_terminal_combo(combo: Combo) -> bool:
    """True if this (winning) combo ENDS the game the turn it assembles.

    The complement is an 'advantage' combo (infinite mana / tokens / ETB / storm): still a
    wincon per is_winning_combo(), but it needs an outlet or the next combat to convert, so
    it is slower and more fragile. Only meaningful for combos already game-ending.
    """
    return any(_TERMINAL_FEATURE_RE.search(f) for f in combo.produces)


@dataclass(frozen=True)
class ComboGrade:
    """A single game-ending combo, graded by the qualifiers that gate real power."""

    combo: Combo
    terminal: bool  # wins the turn it assembles (vs needs an outlet / next combat)
    pieces: int
    mana_value: int
    needs_commander: bool  # a piece is one of the deck's commanders (harder to replace)
    spellbook_tag: str | None
    reliability: str  # 'fast-win' | 'strong' | 'slow'
    determinism: DeterminismVerdict | None = None  # Layer 2 rules verdict (None = not judged)

    @property
    def note(self) -> str:
        """One-line ASCII explanation of WHY it graded this way (for the user-facing panel)."""
        bits = [f"{self.pieces} pieces"]
        if self.mana_value:
            bits.append(f"{self.mana_value} mana")
        bits.append("terminal" if self.terminal else "needs an outlet")
        if self.needs_commander:
            bits.append("commander-dependent")
        if self.spellbook_tag:
            bits.append(f"Spellbook tag {self.spellbook_tag}")
        if self.determinism is not None and not self.determinism.deterministic:
            bits.append(f"NON-DETERMINISTIC ({', '.join(self.determinism.markers)})")
        return f"[{self.reliability}] " + ", ".join(bits)


def classify_combo(
    combo: Combo,
    commander_names: frozenset[str] = frozenset(),
    determinism: DeterminismVerdict | None = None,
) -> ComboGrade:
    """Grade one game-ending combo. Shape comes from Spellbook metadata (no sim, no LLM); the
    optional `determinism` verdict (Layer 2, injected) caps an unreliable win's reliability.
    """
    terminal = is_terminal_combo(combo)
    pieces = len(combo.cards)
    mv = int(combo.mana_value or 0)
    cmd_norm = {normalize_name(n) for n in commander_names}
    needs_cmd = any(normalize_name(c) in cmd_norm for c in combo.cards)

    if terminal and pieces <= 2 and mv <= 2 and not needs_cmd:
        reliability = "fast-win"  # the cEDH-shaped signal
    elif terminal and pieces <= 3:
        reliability = "strong"
    else:
        reliability = "slow"  # advantage-only, or many pieces / high mana / commander-gated
    # A win that hinges on chance or an opponent's choice is never a fast/strong wincon,
    # however clean its shape (CR 104.4b). Cap it, but keep the floor -- it is still a wincon.
    if determinism is not None and not determinism.deterministic:
        reliability = "slow"
    return ComboGrade(
        combo=combo, terminal=terminal, pieces=pieces, mana_value=mv,
        needs_commander=needs_cmd, spellbook_tag=combo.bracket_tag, reliability=reliability,
        determinism=determinism,
    )


@dataclass(frozen=True)
class ComboAssessment:
    """Deck-level view of the graded game-ending combos — the combo-gate's rich input."""

    grades: tuple[ComboGrade, ...]

    @property
    def total(self) -> int:
        return len(self.grades)

    @property
    def terminal_count(self) -> int:
        return sum(1 for g in self.grades if g.terminal)

    @property
    def advantage_count(self) -> int:
        return sum(1 for g in self.grades if not g.terminal)

    @property
    def fast_terminal_two_card(self) -> bool:
        """>=1 fast-win, 2-card, terminal combo — the cEDH-shaped signal (display only)."""
        return any(g.reliability == "fast-win" and g.pieces <= 2 for g in self.grades)

    @property
    def terminal_two_card(self) -> bool:
        """>=1 2-card, terminal combo, at ANY reliability grade — not just fast-win. Display and
        `scripts/bracket_b5_gate.py` only: the bracket reads `two_card_rule_combos`.

        Measured against 252 real B3/B4/B5-labelled decks with a live Spellbook lookup
        (`scripts/bracket_b5_gate.py`, `docs/PLAN_CLOCK.md` Sec 1.4): requiring `fast-win`
        specifically found the qualifying signal on only 38 decks (9 of them real B5).
        Dropping the reliability requirement (keeping terminal + <=2 pieces) more than
        doubles the pool to 78 decks and TRIPLES the real-B5 share within it (9 -> 28) —
        most real cEDH decks' actual win conditions are genuine 2-card terminal combos that
        `classify_combo` simply doesn't grade as "fast" (a slower mana cost, a notable
        prerequisite, etc. do not make a combo any less game-ending once assembled). This
        is a strict superset of `fast_terminal_two_card`, so it only ever WIDENS which
        decks are even eligible for a B5 gate to consider — it does not by itself promote
        anything (the gate's ceiling/speed checks still have to clear separately).
        """
        return any(g.terminal and g.pieces <= 2 for g in self.grades)

    @property
    def nondeterministic_count(self) -> int:
        """Winning combos whose result hinges on chance / an opponent's choice (Layer 2)."""
        return sum(
            1 for g in self.grades
            if g.determinism is not None and not g.determinism.deterministic
        )

    def gate_reason(self) -> str:
        """The ASCII reason string the bracket gate shows in place of a flat count."""
        parts = []
        fast = sum(1 for g in self.grades if g.reliability == "fast-win")
        strong = sum(1 for g in self.grades if g.reliability == "strong")
        slow = sum(1 for g in self.grades if g.reliability == "slow")
        if fast:
            parts.append(f"{fast} fast 2-card terminal")
        if strong:
            parts.append(f"{strong} strong")
        if slow:
            parts.append(f"{slow} slow/needs-outlet")
        breakdown = ", ".join(parts) if parts else "unclassified"
        nd = self.nondeterministic_count
        nd_note = f", {nd} non-deterministic" if nd else ""
        return (
            f"{self.total} in-deck game-ending combo(s) ({breakdown}{nd_note}) "
            "-> expected at Bracket 3 or higher"
        )


def assess_combos(
    report: ComboReport,
    commander_names: frozenset[str] = frozenset(),
    *,
    determinism_fn: Callable[[Combo], DeterminismVerdict | None] | None = None,
) -> ComboAssessment:
    """Grade every game-ending combo the deck actually contains (included + winning).

    `determinism_fn` (Layer 2, injected by the ratings/CLI layer so the data layer stays free
    of the semantics import) maps a combo to its DeterminismVerdict from the pieces' Oracle
    text; when omitted, grading is metadata-only (Layer 1) and determinism is left unjudged.
    """
    grades = tuple(
        classify_combo(
            c, commander_names,
            determinism=determinism_fn(c) if determinism_fn is not None else None,
        )
        for c in report.included
        if is_winning_combo(c)
    )
    return ComboAssessment(grades=grades)


def _variant_to_combo(variant: dict) -> Combo | None:
    uses = variant.get("uses") or []
    named = [u for u in uses if (u.get("card") or {}).get("name")]
    cards = tuple(u["card"]["name"] for u in named)
    if not cards:
        return None
    zones = tuple(tuple(u.get("zoneLocations") or ()) for u in named)
    states = [(u.get("battlefieldCardState") or "").strip().casefold() for u in named]
    needs_untapped = tuple(s.startswith("without summoning sickness") for s in states)
    other_state = tuple(
        bool(re.sub(r"^without summoning sickness", "", s).strip(" ,.")
             or any((u.get(k) or "").strip() for k in
                    ("graveyardCardState", "exileCardState", "libraryCardState")))
        for s, u in zip(states, named))
    quantities = tuple(int(u.get("quantity") or 1) for u in named)
    templates = tuple(
        ((r.get("template") or {}).get("name") or "a generic card")
        for r in variant.get("requires") or [])
    produces = tuple(
        (p.get("feature") or {}).get("name", "")
        for p in variant.get("produces") or []
        if (p.get("feature") or {}).get("name")
    )
    try:
        mana_value = int(variant.get("manaValueNeeded") or 0)
    except (TypeError, ValueError):
        mana_value = 0
    return Combo(
        id=str(variant.get("id", "")),
        cards=cards,
        produces=produces,
        bracket_tag=variant.get("bracketTag"),
        mana_needed=variant.get("manaNeeded") or "",
        popularity=variant.get("popularity"),
        mana_value=mana_value,
        description=variant.get("description") or "",
        notable_prerequisites=variant.get("notablePrerequisites") or "",
        easy_prerequisites=variant.get("easyPrerequisites") or "",
        zones=zones, needs_untapped=needs_untapped, other_state=other_state,
        quantities=quantities, templates=templates,
    )


def parse_response(payload: dict) -> ComboReport:
    results = payload.get("results") or {}

    def combos(key: str) -> list[Combo]:
        out = []
        for variant in results.get(key) or []:
            combo = _variant_to_combo(variant)
            if combo is not None:
                out.append(combo)
        return out

    return ComboReport(
        identity=results.get("identity", ""),
        included=combos("included"),
        almost_included=combos("almostIncluded"),
    )


def _request_body(cards: list[tuple[str, int]], commanders: list[str]) -> dict:
    return {
        "main": [{"card": name, "quantity": count} for name, count in cards],
        "commanders": [{"card": name, "quantity": 1} for name in commanders],
    }


_RETRY_STATUS = {429, 502, 503, 504}
_MAX_ATTEMPTS = 6


def _post_with_backoff(body: dict) -> dict:
    """POST to find-my-combos, retrying rate limits (429) and transient 5xx.

    A failed lookup silently rates the deck with NO combos, mixing combo and no-combo
    models in one gauntlet (143 decks on 2026-10-07), so a 429 is worth waiting out.
    Honours Retry-After when Spellbook sends it, else backs off 5s, 10s, 20s... (cap 60s).
    """
    for attempt in range(_MAX_ATTEMPTS):
        resp = requests.post(API_URL, headers=HEADERS, json=body, timeout=60)
        if resp.status_code not in _RETRY_STATUS or attempt == _MAX_ATTEMPTS - 1:
            resp.raise_for_status()
            return resp.json()
        try:
            wait = float(resp.headers.get("Retry-After", ""))
        except ValueError:
            wait = 5.0 * 2 ** attempt
        time.sleep(min(max(wait, 1.0), 60.0))
    raise RuntimeError("unreachable")  # loop always returns or raises on the last attempt


def find_combos(
    cards: list[tuple[str, int]],
    commanders: list[str],
    force: bool = False,
    max_age_days: float | None = MAX_AGE_DAYS,
) -> ComboReport:
    """Query find-my-combos for a deck. Cached by decklist hash, refetched when stale.

    The age check matters more here than for the card stores. The cache key is the
    DECKLIST, so an edited deck gets a fresh key automatically — but a deck the user keeps
    unchanged never re-asked. Commander Spellbook's database grows continuously, and this
    can lift a casual deck out of Brackets 1-3 (`estimate_bracket`'s two-card combo rule). So a deck saved today kept its "no combos" verdict
    for good, even after Spellbook learned that two cards in it go infinite.

    Pass `max_age_days=None` to accept any cached copy (offline / test use).
    """
    body = _request_body(cards, commanders)
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False)
    cache = _cache_path(hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24])
    if cache.exists() and not force and _fresh(cache, max_age_days):
        try:
            with open(cache, encoding="utf-8") as fh:
                return parse_response(json.load(fh))
        except (json.JSONDecodeError, OSError):
            pass  # truncated/corrupt cache -> refetch below
    payload = _post_with_backoff(body)
    # Unique per call (pid + a random suffix), not a fixed ".json.part" -- two processes
    # racing to cache the SAME decklist (the live server's /analyze route and a corpus
    # sweep script both hash to the identical cache key) would otherwise share one temp
    # path with no locking, and an interleaved write there can rename a garbled file into
    # place despite the rename itself being atomic. A unique temp name per writer means
    # the atomic rename is the only thing that can happen to `cache` -- last writer wins
    # with a WHOLE, valid file, never a splice of two.
    tmp = cache.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex[:8]}.part")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    tmp.replace(cache)  # atomic
    return parse_response(payload)


def is_cached(cards: list[tuple[str, int]], commanders: list[str],
              max_age_days: float | None = MAX_AGE_DAYS) -> bool:
    """Whether `find_combos` would serve this exact decklist from a fresh cache entry
    rather than making a live request. A corpus harness sweeping hundreds of decks
    needs this to decide whether a politeness throttle applies to a given deck --
    sleeping after every call regardless defeats the point of the cache on a rerun.

    MUST mirror `find_combos`'s cache-hit condition exactly, not just approximate it:
    `find_combos` treats a fresh-but-CORRUPT cache file as a miss (`json.JSONDecodeError`/
    `OSError` on read falls through to a live request), so checking only
    `exists() and _fresh()` here would report "cached" -- and skip the caller's throttle --
    for a file `find_combos` is about to refetch live anyway. Read+parse it here too.
    """
    body = _request_body(cards, commanders)
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False)
    cache = _cache_path(hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24])
    if not (cache.exists() and _fresh(cache, max_age_days)):
        return False
    try:
        with open(cache, encoding="utf-8") as fh:
            json.load(fh)
        return True
    except (json.JSONDecodeError, OSError):
        return False


def _cache_path(key: str) -> Path:
    cache = data_dir() / "spellbook"
    cache.mkdir(parents=True, exist_ok=True)
    return cache / f"{key}.json"


def _fresh(path: Path, max_age_days: float | None) -> bool:
    """Whether a cache file is young enough to serve. None = accept any age."""
    if max_age_days is None:
        return True
    try:
        return (time.time() - path.stat().st_mtime) / 86400 <= max_age_days
    except OSError:
        return False
