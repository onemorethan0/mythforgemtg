"""Local HTTP strength API.

Serves MythGauntlet's measurements over HTTP to any client — /analyze, /advise, /duel, /pod.
Local-only by default; the card store and semantics store load once at startup. Every response
carries engine_version — a rating is a measurement BY an instrument.

Requires the [serve] extra: pip install -e .[serve]
"""

from __future__ import annotations

import dataclasses
import re
import threading

import requests
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from mythgauntlet import __version__
from mythgauntlet.bracket_rules import RULES_DATE
from mythgauntlet.fingerprint import model_fingerprint
from mythgauntlet.config import corpus_dir, suite_collection_path
from mythgauntlet.data import rulings, scryfall, spellbook
from mythgauntlet.mentor import chat as mentor_chat, deckview, transcript
from mythgauntlet.mentor import tools as mentor_tools
from mythgauntlet.mentor.tools import MentorContext
from mythgauntlet.model.collection import Collection
from mythgauntlet.model.deck import Deck, ResolvedDeck, resolve
from mythgauntlet.ratings import advisor, card_impact, metrics
from mythgauntlet.ratings.analysis import CARD_STATS_RUNS, analyze_deck
from mythgauntlet.semantics.store import SemanticsStore, load_store
from mythgauntlet.sim.tier0 import DEFAULT_ANALYZE_TURNS, SimConfig
from mythgauntlet.sim.tier2 import DuelConfig, duel

# Host/port live in config.STRENGTH_API_HOST/PORT; the `mythgauntlet serve` CLI reads them there.


class AnalyzeRequest(BaseModel):
    deck: str = Field(description="decklist text (plain/Moxfield-ish, Commander: section)")
    name: str = "deck"
    runs: int = Field(default=1000, ge=1, le=50_000)
    seed: int = 42
    turns: int = Field(default=DEFAULT_ANALYZE_TURNS, ge=1, le=30)
    collection: str | None = Field(
        default=None, description="optional collection text (CSV or decklist) for ownership"
    )
    use_suite_collection: bool = Field(
        default=True,
        description="when no collection text is given, fall back to the default collection file "
        "(~/Documents/MythSuite/collection.csv) if present",
    )
    resilience: bool = Field(
        default=True, description="also run the Tier-1 board-wipe resilience pass"
    )
    combos: bool = Field(
        default=False,
        description="also run the Commander Spellbook combo gate (a cached network lookup): "
        "grades in-deck game-ending combos and feeds the bracket. Off by default so the "
        "endpoint stays network-free unless the caller opts in.",
    )
    card_stats: bool = Field(
        default=False,
        description="also return per-card goldfish evidence (cast/stranded rate, kill-turn "
        "uplift when seen early, 90% interval) from a dedicated 2,000-game pass (~3 s). B30.",
    )
    table_speed: bool = Field(
        default=False,
        description="also measure table speed (B32): four-seat pods against corpus decks "
        "labelled with the deck's estimated bracket (or `table_bracket`). ~2 s per 100 games, "
        "plus a one-off field load.",
    )
    table_games: int = Field(default=100, ge=4, le=2_000)
    table_bracket: int | None = Field(default=None, ge=1, le=5)


class CardImpactRequest(BaseModel):
    deck: str = Field(description="decklist text (plain/Moxfield-ish, Commander: section)")
    card: str = Field(description="the single card name to evaluate against this deck")
    name: str = "deck"
    runs: int = Field(default=200, ge=1, le=5_000)
    seed: int = 42
    turns: int = Field(default=DEFAULT_ANALYZE_TURNS, ge=1, le=30)
    cut_pool: int = Field(
        default=3, ge=1, le=10,
        description=(
            "cut candidates the addition is tested against; the best pairing wins. Chosen "
            "by REDUNDANCY (what the deck over-supplies), not by what is least played."
        ),
    )
    themes: list[str] = Field(
        default_factory=list,
        description=(
            "the deck's OWN detected archetypes (Forge's deck_themes.detect_deck_themes). "
            "Same contract as /advise: raises the redundancy targets for roles that "
            "archetype really plays, so the card is not tested against the deck's own plan. "
            "Unknown names are ignored."
        ),
    )
    lift: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "{card name: EDHREC synergy} for this commander (Forge's edhrec_lift). Same "
            "contract as /advise: refines which cut is offered as the card's fair pairing "
            "when nothing is over-supplied (S12), so a generic staple is offered instead of "
            "the deck's own signature piece. Omitting it keeps the pre-existing ordering."
        ),
    )


class ScoutRequest(BaseModel):
    deck: str = Field(description="decklist text (plain/Moxfield-ish, Commander: section)")
    name: str = "deck"
    runs: int = Field(default=300, ge=1, le=5_000)
    seed: int = 42
    turns: int = Field(default=DEFAULT_ANALYZE_TURNS, ge=1, le=30)
    combos: bool = True
    table_speed: bool = True
    matchups: dict | None = Field(
        default=None, description="a cached /matchups response to fold in (optional)")


def _advise_workers() -> int:
    """Worker processes for an Advise search (the ablation pool's size; 0 = serial)."""
    from mythgauntlet.ratings import card_ablation
    return card_ablation._workers()


class AdviseRequest(BaseModel):
    deck: str = Field(description="decklist text (plain/Moxfield-ish, Commander: section)")
    name: str = "deck"
    axis: str | None = Field(
        default=None, description="target Power Profile axis; None = the deck's weakest"
    )
    runs: int = Field(default=300, ge=1, le=5_000)
    seed: int = 42
    turns: int = Field(default=DEFAULT_ANALYZE_TURNS, ge=1, le=30)
    top: int = Field(default=5, ge=1, le=20)
    max_eval: int = Field(default=8, ge=1, le=40)
    ablate_cuts: bool = Field(
        default=True,
        description=(
            "never offer as a cut a card the paired drawn-games ablation shows the deck killing "
            "measurably sooner with (ratings/card_ablation; ~1 s per candidate cut)"
        ),
    )
    confirm_seeds: int = Field(
        default=3, ge=0, le=8,
        description=(
            "screen every simulated swap on this many FRESH seeds (paired), then re-measure survivors "
            "on 8 in all, before reporting it, and report that unbiased gain: the search keeps the best of many noisy "
            "pairings, so its own number overstates (ratings/advisor._confirm_swap). A swap whose "
            "gain does not repeat is dropped. 0 = report the search-seed gain as before."
        ),
    )
    run_id: str | None = Field(
        default=None, max_length=64,
        description="names this search so POST /advise/cancel can stop it",
    )
    baseline_seeds: int = Field(
        default=3, ge=0, le=8,
        description=(
            "extra seeds the deck's BASELINE is averaged over (and the weakest axis read from). "
            "Every candidate is compared with the baseline, so one seed's luck biases them all "
            "the same way. 0 = the single search seed, as before."
        ),
    )
    fallback_axes: int = Field(
        default=0, ge=0, le=6,
        description=(
            "auto mode (axis None) only: also accept swaps on the next-weakest profile axes, up "
            "to this many axes in all. Every re-simulation measures every axis, so this costs no "
            "extra sims; each suggestion names its own axis. 0 = the weakest axis alone."
        ),
    )
    min_delta: float = Field(
        default=1.0, ge=0.0, le=50.0,
        description=(
            "minimum measured axis gain for a swap to be reported. Raised automatically to "
            "the target axis's own seed-to-seed spread when that is higher (speed 1.7, "
            "ceiling 2.3), so a request can tighten this bar but never drop it below the "
            "noise. The floor actually applied comes back as the report's min_delta."
        ),
    )
    cut_pool: int = Field(
        default=3, ge=1, le=10,
        description=(
            "cut candidates each add is tested against (1 = single global cut). Quality "
            "rises monotonically with this and cost is linear, so it is a latency dial, "
            "not an optimum: measured 7/20 decks helped at 1, 9/20 at 3, 13/20 at 8. "
            "See advisor.advise for the full sweep."
        ),
    )
    collection: str | None = Field(
        default=None,
        description="optional collection text (CSV or decklist); default = the collection file",
    )
    use_suite_collection: bool = True
    themes: list[str] = Field(
        default_factory=list,
        description=(
            "the deck's OWN detected archetypes (Forge's deck_themes.detect_deck_themes), "
            "as plain strings - e.g. ['spellslinger']. Raises the redundancy targets for "
            "roles that archetype really plays, so the deck is not offered its own plan as "
            "the cut pool: a spellslinger deck is judged against the 12 counterspells such "
            "decks run, not the population's 3. Unknown names are ignored; omitting the "
            "field judges against the population, which is correct but blunter. Ignored "
            "when the cut strategy is 'popularity'."
        ),
    )
    lift: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "{card name: EDHREC synergy} for this commander (Forge's edhrec_lift, a "
            "commander-relative signed fraction). Refines the cut pool's ORDER for the "
            "~9% of decks that over-supply nothing (S12 in docs/ROADMAP.md) — negative "
            "lift (a generic staple) is offered ahead of positive lift (this deck's own "
            "plan) rather than falling through to a pure least-played tiebreak. A card "
            "absent from the map is treated as unmeasured, not as a confirmed staple. "
            "Omitting the field keeps the pre-existing ordering; ignored when the cut "
            "strategy is 'popularity'."
        ),
    )


class MentorChatRequest(BaseModel):
    deck: str = Field(description="decklist text (plain/Moxfield-ish, Commander: section)")
    question: str = Field(description="the user's question")
    name: str = "deck"
    history: list[dict] = Field(
        default_factory=list,
        description="prior turns as [{role: 'user'|'assistant', content: str}, ...]. Each "
        "question re-verifies against fresh tool calls rather than trusting a stale result "
        "from an earlier turn -- see mentor.chat.ask.",
    )
    model: str = Field(
        default="qwen3:14b",
        description="llama-swap model id. qwen3:14b is the smoke-tested default -- see "
        "docs/SPEC_deck_mentor.md, 'Model / serving'.",
    )
    runs: int = Field(default=150, ge=1, le=2_000, description="sim games for assess_card")
    seed: int = 42
    turns: int = Field(default=DEFAULT_ANALYZE_TURNS, ge=1, le=30)
    themes: list[str] = Field(
        default_factory=list,
        description="the deck's own detected archetypes (same contract as /advise's themes)",
    )
    offmeta: dict | None = Field(
        default=None,
        description="Forge's own lift_stats.stats_block reading for this deck (EDHREC "
        "synergy/staples%), computed outside this process and passed through as-is -- "
        "this engine has no EDHREC cache of its own. None when Forge has no reading "
        "cached for this deck (an older build, or an unmeasured commander).",
    )
    advice: dict | None = Field(
        default=None,
        description="{axis key ('auto' or an axis name): {'result': <the /advise JSON>, "
        "'computed_at': ...}} -- the full swap searches Forge has already run for THIS deck "
        "(Forge verifies deck hash + collection mtime before sending). Passed through to "
        "MentorContext.advice for the get_measured_swaps tool; None = none run.",
    )
    lift: dict[str, float] | None = Field(
        default=None,
        description="{normalized card name: EDHREC synergy with this commander} from Forge's "
        "cache, same contract as /card-impact's `lift`. Orders the coach's card suggestions.",
    )
    scout: dict | None = Field(
        default=None,
        description="{'report': <scout.build>, 'text': <scout.render>} -- Forge's cached scouting "
        "report for THIS exact decklist (Forge verifies decklist + engine before sending). "
        "Passed through to MentorContext.scout for get_scouting_report; None = not run.",
    )


class BreakdownRequest(BaseModel):
    deck: str = Field(description="decklist text (plain/Moxfield-ish, Commander: section)")
    name: str = "deck"
    runs: int = Field(default=150, ge=1, le=2_000,
                      description="sim games for the finisher combat check (same as the mentor)")
    seed: int = 42
    turns: int = Field(default=DEFAULT_ANALYZE_TURNS, ge=1, le=30)
    themes: list[str] = Field(
        default_factory=list,
        description="the deck's own detected archetypes (same contract as /advise's themes)",
    )


def _trace_entry(rec) -> dict:
    """One tool-trace row for the HTTP reply. Args only, except `get_measured_swaps`, whose
    `available` flag the UI needs to offer "Run full swap search" (D2)."""
    entry = {"tool": rec.name, "args": rec.args}
    if rec.name == "get_measured_swaps":
        entry["available"] = bool((rec.result_data or {}).get("available"))
    return entry


class MentorFeedbackRequest(BaseModel):
    turn_id: str = Field(min_length=1)
    rating: str = Field(description="'up' or 'down'")
    note: str | None = Field(default=None, max_length=1000)


class DuelRequest(BaseModel):
    deck_a: str
    deck_b: str
    name_a: str = "deck_a"
    name_b: str = "deck_b"
    games: int = Field(default=200, ge=1, le=10_000)
    seed: int = 42
    turns: int = Field(default=30, ge=5, le=100)
    life: int = Field(default=40, ge=1)


class PodFitSeat(BaseModel):
    deck: str
    name: str = Field(default="deck", max_length=120)


class PodFitRequest(BaseModel):
    """D4: will these decks have a good game together? Two to six seats."""
    decks: list[PodFitSeat] = Field(min_length=2, max_length=6)
    runs: int = Field(default=150, ge=20, le=1_000)
    seed: int = 42
    combos: bool = True


class MatchupsRequest(BaseModel):
    """B35: duels against the reference field of a bracket (src/mythgauntlet/data/reference_field.json)."""
    deck: str
    name: str = Field(default="deck", max_length=120)
    bracket: int | None = Field(default=None, ge=1, le=5,
                                description="the field to face; default the deck's own estimate")
    games: int = Field(default=120, ge=10, le=1_000)
    seed: int = 42


class PodRequest(BaseModel):
    deck: str
    name: str = "deck"
    games: int = Field(default=40, ge=1, le=2_000)
    seed: int = 42
    turns: int = Field(default=30, ge=5, le=100)
    life: int = Field(default=40, ge=1)
    players: int = Field(default=4, ge=2, le=6)
    field_bracket: int | None = Field(
        default=None, ge=1, le=5,
        description="seat only corpus decks labelled `# bracket: N`; default the whole corpus",
    )


_BRACKET_LABEL_RE = re.compile(r"^#\s*bracket:\s*([1-5])\s*$", re.IGNORECASE)


def _corpus_bracket_label(path) -> int | None:
    """The deck builder's own `# bracket: N` header line (scripts/bracket_accuracy.py), if any.
    Headers only: the label sits in the leading `#` block, never among the cards."""
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if not line.startswith("#"):
                    break
                m = _BRACKET_LABEL_RE.match(line.strip())
                if m:
                    return int(m.group(1))
    except OSError:
        return None
    return None


def _card_verdicts_block(v) -> dict | None:
    """Strong/weak cards with their evidence (B31). None unless card_stats was requested."""
    if v is None:
        return None
    return {"strong": [dataclasses.asdict(x) for x in v["strong"]],
            "weak": [dataclasses.asdict(x) for x in v["weak"]],
            "instrument": v["instrument"]}


def _card_stats_block(stats) -> dict | None:
    """Per-card goldfish evidence (B30). None when not requested. `significant` marks the cards
    whose uplift interval excludes zero -- the only ones a report may name on uplift. The
    instrument note travels with the data: a goldfish has no opponent, so interaction can only
    cost it tempo and must never be called weak on this figure."""
    if stats is None:
        return None
    from mythgauntlet.ratings import card_stats as cs
    return {
        "runs": CARD_STATS_RUNS,
        "early_turn": cs.EARLY_TURN,
        "min_group": cs.MIN_GROUP,
        "note": ("goldfish (no opponent): early_uplift = turns sooner the deck kills when the card "
                 "is seen by turn 3. Interaction cannot help a goldfish, so its uplift is not a "
                 "verdict on removal, counters or wipes."),
        "cards": [{**dataclasses.asdict(c), "significant": cs.significant(c)} for c in stats],
    }


def _denial_block(d) -> dict:
    """`d` is a `denial.DeckDenial`."""
    return {
        "locks": [dataclasses.asdict(lk) for lk in d.locks],
        "counterspells": d.counterspells,
        "theft": d.theft,
        "extra_turn_cards": d.extra_turn_cards,
        "mass_land_denial": d.mass_land_denial,
    }


def _bracket_rules_block(resolved, report: spellbook.ComboReport | None, checked: bool) -> dict:
    """{"1".."5": {"allowed", "reasons"}} from the official card rules (`data.label_audit`), plus
    `combos_checked`: without the Spellbook lookup the two-card combo rule was not run, and
    the UI must say "not checked" rather than "allowed"."""
    from mythgauntlet.data import label_audit
    by_bracket = {}
    for b in range(1, 6):
        r = label_audit.audit_resolved(resolved, b, report if checked else None)
        by_bracket[str(b)] = {"allowed": r.ok, "reasons": r.reasons}
    return {"by_bracket": by_bracket, "combos_checked": checked}


def _combos_block(
    report: spellbook.ComboReport | None,
    profile,  # ComboAssessment | None
    checked: bool,
) -> dict:
    """Serialise the graded combo assessment for API clients (the combos block)."""
    if not checked or report is None or profile is None:
        return {"checked": checked, "total": 0, "items": []}
    items = []
    for g in profile.grades:
        det = g.determinism
        items.append({
            "cards": list(g.combo.cards),
            "produces": list(g.combo.produces),
            "pieces": g.pieces,
            "mana_value": g.mana_value,
            "terminal": g.terminal,
            "needs_commander": g.needs_commander,
            "reliability": g.reliability,
            "spellbook_tag": g.spellbook_tag,
            "deterministic": None if det is None else det.deterministic,
            "determinism_reason": None if det is None else det.reason,
            "determinism_rule": None if det is None else det.rule,
            "note": g.note,
        })
    return {
        "checked": True,
        "total": profile.total,
        "two_card": report.two_card_count,
        # pairs Brackets 1-3 bar; `items` holds game-ending combos only, so an infinite-mana
        # pair is here and not there
        "rule_two_card": [list(pair) for pair in spellbook.two_card_rule_combos(report)],
        "terminal": profile.terminal_count,
        "advantage": profile.advantage_count,
        "nondeterministic": profile.nondeterministic_count,
        "fast_terminal_two_card": profile.fast_terminal_two_card,
        "almost_included": len(report.almost_included),
        "items": items,
    }


def _table_feel_fields(tf) -> dict:
    """Flat `table_feel_*` keys for power_profile (Forge forwards power_profile verbatim)."""
    if tf is None or not tf.available:
        return {"table_feel": None, "table_feel_band": "unavailable",
                "table_feel_reason": tf.reason if tf is not None else "not measured"}
    return {
        "table_feel": tf.score,
        "table_feel_band": tf.band,
        "table_feel_total_salt": tf.total_salt,
        "table_feel_salty_count": tf.salty_count,
        "table_feel_salty_cards": [{"name": n, "salt": v} for n, v in tf.salty_cards],
        "table_feel_commander_salt": tf.commander_salt,
        "table_feel_source_date": tf.source_date,
    }


def _insight_block(insight) -> dict | None:
    """Serialise the deck-specific narrative (archetype/gameplan/why/cards/verdict) for the UI."""
    if insight is None:
        return None
    return {
        "archetype": insight.archetype,
        "gameplan": insight.gameplan,
        "pod_read": insight.pod_read,
        "strengths": insight.strengths,
        "weaknesses": insight.weaknesses,
        "why": insight.axis_why,
        "key_cards": [
            {"role": kc.role, "names": kc.names, "more": kc.more} for kc in insight.key_cards
        ],
    }


def _resolve_or_400(text: str, name: str, db: scryfall.CardDb) -> ResolvedDeck:
    resolved = resolve(Deck.parse_text(text, name=name), db)
    if not resolved.cards:
        raise HTTPException(status_code=400, detail=f"{name}: no cards resolved")
    return resolved


_UNSET = object()  # distinguishes "not passed -> lazy-load" from "explicitly None"


def create_app(
    db: scryfall.CardDb | None = None,
    store: SemanticsStore | None = None,
    mentor_cr=_UNSET,
    mentor_rulings_db=_UNSET,
) -> FastAPI:
    app = FastAPI(title="MythGauntlet strength API", version=__version__)
    db = db if db is not None else scryfall.load_card_db()
    default_store = store is None     # worker processes can only reload the DEFAULT store
    store = store if store is not None else load_store()  # cached; ~35s cold, else instant

    # Deck Mentor's ground-truth corpus (docs/SPEC_deck_mentor.md Phase 0/2). Loaded once
    # at startup like db/store above; a deployment that hasn't run `fetch-rules` yet keeps
    # every OTHER route working and /mentor/chat degrades to a clear 503 rather than
    # taking the whole server down over one feature's missing data. Injectable (like
    # db/store) so tests stay hermetic instead of depending on whatever's on disk --
    # explicitly passing None (as opposed to leaving it unset) forces the unavailable
    # path even on a machine that DOES have the real corpus fetched.
    if mentor_cr is _UNSET or mentor_rulings_db is _UNSET:
        try:
            if mentor_cr is _UNSET:
                mentor_cr = rulings.load_comprehensive_rules()
            if mentor_rulings_db is _UNSET:
                mentor_rulings_db = rulings.load_rulings_db()
        except FileNotFoundError:
            mentor_cr, mentor_rulings_db = None, None
    if mentor_cr is not None:
        # Rules search's embedding vectors: loaded from cache, or built in the background now
        # rather than on the first rules question (data/rules_dense.py).
        rulings.RulesSearchIndex(mentor_cr).warm()

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "engine_version": __version__,
            "model_fingerprint": model_fingerprint(),
            "cards_in_store": len(db),
            "semantics_entries": len(store),
            "semantics_load_warnings": len(store.skipped),
            "mentor_rules_loaded": mentor_cr is not None,
        }

    @app.post("/analyze")
    def analyze(req: AnalyzeRequest) -> dict:
        resolved = _resolve_or_400(req.deck, req.name, db)
        commander = resolved.commanders[0] if resolved.commanders else None
        cfg = SimConfig(turns=req.turns, runs=req.runs, seed=req.seed)
        # Combos are an opt-in network lookup (cached by decklist hash). When requested we
        # fetch + grade them so the bracket gate and the panel reflect them; a Spellbook
        # outage degrades gracefully to the combo-free analysis rather than 500-ing.
        combo_report = None
        combos_checked = False
        if req.combos:
            names = [(c.name, n) for c, n in resolved.cards]
            try:
                combo_report = spellbook.find_combos(
                    names, [c.name for c in resolved.commanders]
                )
                combos_checked = True
            except requests.RequestException:
                combo_report = None  # network down -> analyze without the combo gate
        a = analyze_deck(
            resolved, cfg, store, combo_report=combo_report,
            combos_checked=combos_checked, run_resilience=req.resilience,
            card_stats_runs=CARD_STATS_RUNS if req.card_stats else 0,
        )
        from mythgauntlet.ratings import denial as _denial, dials as _dials
        deck_denial = _denial.deck_denial(list(resolved.cards), list(resolved.commanders))
        table_speed = None
        if req.table_speed:
            from mythgauntlet.ratings import kill_speed as _ks
            from mythgauntlet.ratings.pod import pod_winrate, prepare_seat
            bracket = req.table_bracket or a.bracket.bracket
            opponents, field = _pod_field_for(bracket, exclude=req.name)
            if opponents:
                pod = pod_winrate(
                    prepare_seat(resolved.cards, commander, store), opponents,
                    DuelConfig(max_turns=30, start_life=40), games=req.table_games,
                    seed=req.seed, pod_size=4,
                )
                table_speed = dataclasses.asdict(_ks.table(
                    pod, field, a.pod.pod_close_turn, a.pod.pod_close_rate))
                table_speed["field_bracket"] = bracket
        report, coverage, interaction, ceiling = a.report, a.coverage, a.interaction, a.ceiling
        game_changers = a.game_changers

        resilience = None
        if a.resilience is not None:
            resilience = {
                "score": a.resilience.resilience_score,
                "wipe_turn": a.wipe_turn,
                "clean_kill_rate": a.resilience.clean_kill_rate,
                "wiped_kill_rate": a.resilience.wiped_kill_rate,
                "kill_delay_turns": a.resilience.kill_delay_turns,
                "window_end_turn": a.resilience.window_end_turn,
                "basis": a.resilience.basis,
            }

        # PLAN_CLOCK Phase 2 / docs/SPEC_wincon_redundancy.md: how many pieces of targeted
        # interaction would it take to fully disable the deck's fast non-combat kill(s).
        # Informational, like resilience above -- absent (empty roles) for the majority of
        # decks that have no storm/overrun/burn engine at all.
        wincon_redundancy = {
            "applicable": a.wincon_redundancy.applicable,
            "roles": [
                {
                    "role": r.role,
                    "contributing_cards": list(r.contributing_cards),
                    "pieces_to_disable": r.pieces_to_disable,
                    "involves_commander": r.involves_commander,
                }
                for r in a.wincon_redundancy.roles
            ],
        }

        # A compact, frontend-friendly Power Profile (the measured differentiators).
        power_profile = {
            "consistency": round(report.consistency_score, 1),
            "speed_kill_rate": report.goldfish_kill_rate,
            "speed_avg_kill_turn": report.avg_kill_turn,
            "resilience": round(resilience["score"], 1) if resilience else None,
            "interaction": round(interaction.score, 1),
            "interaction_answers": interaction.answers,
            "interaction_effective_answers": interaction.effective_answers,
            # Breakdown by TYPE, same numbers the CLI already prints ("2 removal, 6 counters,
            # 0 wipes; breadth 2/3") but previously computed only there -- duplicated into
            # power_profile for the same reason as everything else on this list: Forge's
            # _gauntlet_analyze forwards power_profile verbatim and drops the rest.
            "interaction_spot_removal": interaction.spot_removal,
            "interaction_counterspells": interaction.counterspells,
            "interaction_board_wipes": interaction.board_wipes,
            "interaction_breadth": interaction.breadth,
            "interaction_breadth_max": interaction.breadth_max,
            "interaction_noncreature_answers": interaction.noncreature_answers,
            "ceiling": round(ceiling.score, 1),
            "pod": round(a.pod.score, 1),
            "pod_opponents": a.pod.opponents,
            "pod_close_turn": a.pod.pod_close_turn,
            "pod_close_rate": a.pod.pod_close_rate,
            "pod_duel_close_rate": a.pod.duel_close_rate,
            "pod_via_finisher": a.pod.via_finisher,
            # Resilience DETAIL (score alone already lives in "resilience" above) -- the wipe
            # turn simulated against and how much it delays the kill, same numbers the CLI's
            # "Resilience (T1): 89/100 vs a turn-5 board wipe (... +0.0 turns to kill)" line
            # already shows. None when resilience wasn't run (run_resilience=False callers).
            "resilience_wipe_turn": resilience["wipe_turn"] if resilience else None,
            "resilience_clean_kill_rate": resilience["clean_kill_rate"] if resilience else None,
            "resilience_wiped_kill_rate": resilience["wiped_kill_rate"] if resilience else None,
            "resilience_kill_delay_turns": resilience["kill_delay_turns"] if resilience else None,
            "go_off": a.go_off.goes_off,
            "go_off_turn": a.go_off.earliest_turn,
            "overrun_alpha": a.overrun.can_alpha_strike,
            # PLAN_CLOCK Phase 2 / docs/SPEC_wincon_redundancy.md, duplicated into
            # power_profile (not just the top-level key above) so it reaches the Forge
            # frontend for free: Forge's own server.py's _gauntlet_analyze forwards
            # power_profile verbatim but reshapes everything else, so a field living only
            # at the top level here never reaches SimStrengthPanel.jsx at all.
            "wincon_redundancy": wincon_redundancy,
            "semantics_coverage": coverage.executable_share,
            # Table feel (EDHREC community salt) -- a lens, not power; the bracket never reads
            # it. `table_feel` is a percentile among corpus decks, None when unmeasured.
            **_table_feel_fields(a.table_feel),
            "game_changers": len(game_changers),
            # The NAMES, not just the count -- "why is this Bracket 3" is answered far better
            # by seeing which cards did it. The top-level `game_changers` key below already
            # carries this, but that key is dropped by Forge's _gauntlet_analyze (it forwards
            # power_profile verbatim and reshapes everything else away), so it never reached
            # the frontend until now.
            "game_changer_names": game_changers,
            "bracket_hint": metrics.game_changer_bracket_hint(game_changers),
            "bracket_estimate": a.bracket.bracket,
            "bracket_label": a.bracket.label,
            "bracket_confidence": round(a.bracket.confidence, 2),
            "bracket_plays_up": a.bracket.plays_up,  # just under the next bracket's cut
            "bracket_reasons": a.bracket.reasons,  # why this bracket
            "bracket_rules_floor": a.bracket.rules_floor,  # the official card rules alone
            "bracket_rules_date": RULES_DATE,
            "combos_checked": combos_checked,
        }

        ownership = None
        col = None
        source = None
        if req.collection:
            col = Collection.parse(req.collection)
            source = "request"
        elif req.use_suite_collection and suite_collection_path().exists():
            try:
                col = Collection.load(suite_collection_path())  # contract C1 default
                source = "suite"
            except (OSError, UnicodeDecodeError):
                col = None  # sibling file locked/corrupt -> skip ownership, don't 500
        if col is not None:
            owned = 0
            missing = []
            for card, count in resolved.cards + [(c, 1) for c in resolved.commanders]:
                have = min(count, col.owned(card.name))
                owned += have
                if have < count:
                    missing.append({"name": card.name, "need": count - have})
            ownership = {
                "owned": owned,
                "total": resolved.card_count,
                "missing": missing,
                "source": source,
            }

        return {
            "engine_version": __version__,
            # Lets a caller that caches this response tell when it went stale.
            "model_fingerprint": model_fingerprint(),
            "tier": "T0",
            "deck": {
                "name": req.name,
                "cards": resolved.card_count,
                "commander": commander.name if commander else None,
                "unresolved": resolved.missing,
            },
            "report": dataclasses.asdict(report),
            "resilience": resilience,
            "wincon_redundancy": wincon_redundancy,
            "power_profile": power_profile,
            "semantics_coverage": {
                "executable_share": coverage.executable_share,
                "rung3": coverage.rung3,
                "rung2": coverage.rung2,
                "rung1": coverage.rung1,
            },
            "game_changers": game_changers,
            "bracket_hint": metrics.game_changer_bracket_hint(game_changers),
            "ownership": ownership,
            "insight": _insight_block(a.insight),  # deck-specific narrative for the UI
            "combos": _combos_block(combo_report, a.combo_profile, combos_checked),
            "card_stats": _card_stats_block(a.card_stats),
            "card_verdicts": _card_verdicts_block(a.card_verdicts),
            # How it kills (B34): method shares over killing games, damage split, top damage
            # dealers. Goldfish: "how it kills when nobody stops it".
            "kill_methods": dataclasses.asdict(a.kill_methods) if a.kill_methods else None,
            # Kill speed (B32): one player as a range, unopposed; the table as a measured pod
            # (opt-in, `table_speed`), with the goldfish capacity as its "if unopposed" line.
            "kill_speed": dataclasses.asdict(a.kill_speed) if a.kill_speed else None,
            "table_speed": table_speed,
            # Combos on the clock (B33): per graded combo, the share of games it is assembled
            # by each turn, and the combined damage-or-combo clock. Needs `combos: true`.
            "combo_clock": dataclasses.asdict(a.combo_clock) if a.combo_clock else None,
            # Which brackets the official rules ALLOW for this list, so the UI can set a
            # player's stated bracket beside the measured one without re-simulating (or
            # re-implementing the rules): the same audit that cleans the corpus labels.
            "bracket_rules": _bracket_rules_block(resolved, combo_report, combos_checked),
            # D2: what the deck does to OTHER players' turns -- lock pieces by name and kind,
            # counterspells, lasting theft, extra turns, mass land denial. Information beside
            # the bracket; it does not move it (docs/DESIGN_table_brackets.md).
            "denial": _denial_block(deck_denial),
            # D3: the table-contract dials -- Denial, Pace, Inevitability, each Low/Medium/High
            # with its reasons. Beside the bracket, never inside it.
            "dials": dataclasses.asdict(_dials.compute(resolved, a, deck_denial, combos_checked)),
            # B36: weak against -- each common answer the deck leans past the corpus threshold
            "exposure": [dataclasses.asdict(e) for e in (a.exposure or [])],
        }

    @app.post("/card-impact")
    def run_card_impact(req: CardImpactRequest) -> dict:
        """Would ONE named card help or hurt this deck, and why.

        The inverse of /advise: instead of proposing cards from a pool, it answers the
        question a player actually asks — "is <card> good in my deck?". Legality is checked
        first and is disqualifying (an off-colour or banned card is a hard no, whatever its
        power), then the card is swapped in for each of a small pool of REDUNDANT slots -
        the roles the deck over-supplies - and the whole Power Profile is re-measured. Any
        axis move smaller than that axis's own seed-to-seed spread is reported as NO effect
        rather than as an improvement.

        Pass `themes` for the same reason /advise takes them: without the deck's archetypes
        the cut pool is judged against one population baseline and can offer the deck its
        own plan as the slot to displace.
        """
        resolved = _resolve_or_400(req.deck, req.name, db)
        card = db.get(req.card)
        if card is None:
            raise HTTPException(
                status_code=404,
                detail=f"No card named '{req.card}' in the card store. Check the spelling, "
                       "or run `mythgauntlet fetch-data` if it is a very recent printing.",
            )
        cfg = SimConfig(turns=req.turns, runs=req.runs, seed=req.seed)
        imp = card_impact.assess_card(resolved, card, cfg, store,
                                      cut_pool=req.cut_pool, themes=req.themes,
                                      lift=req.lift or None)
        return {
            "engine_version": __version__,
            "card": imp.card,
            "verdict": imp.verdict,
            "headline": imp.headline,
            "reasons": imp.reasons,
            "legal": imp.legal,
            "already_in_deck": imp.already_in_deck,
            "cut": imp.cut,
            "axes": [
                {
                    "axis": m.axis,
                    "label": m.label,
                    "before": round(m.before, 1),
                    "after": round(m.after, 1),
                    "delta": round(m.delta, 1),
                    "meaningful": m.meaningful,
                    "noise_floor": m.floor,
                    # the swap split against an empty slot: own - cut_value == delta
                    "own": None if m.own is None else round(m.own, 1),
                    "cut_value": None if m.cut_value is None else round(m.cut_value, 1),
                    "own_meaningful": m.own_meaningful,
                    "cut_meaningful": m.cut_meaningful,
                }
                for m in imp.axes
            ],
        }

    advise_cancels: dict[str, threading.Event] = {}

    @app.post("/advise/cancel")
    def cancel_advise(run_id: str) -> dict:
        """Stop the running /advise search named `run_id`. Queued analyses are dropped at once;
        ones already running in a worker process finish (10-19 s) and are discarded."""
        ev = advise_cancels.get(run_id)
        if ev is None:
            return {"cancelled": False}
        ev.set()
        return {"cancelled": True}

    @app.post("/advise")
    def run_advise(req: AdviseRequest) -> dict:
        """Owned-card swaps that measurably improve an axis (upgrade advisor, ablation).

        Mirrors the `advise` CLI verb: candidates are cards the user OWNS (request text or
        the default collection file), nonland, inside the deck's colour identity, not already
        in the deck — each is tested against a `cut_pool` of the deck's most REDUNDANT
        nonland cards (the roles it over-supplies, weakest contributor first) and keeps the
        cut it improves the axis most from, so every suggestion is a measured delta, never
        popularity. `cut_strategy` in the response names the rule that chose those cuts.

        Pass `themes` when the caller knows the deck's archetypes - without them a deck is
        judged against one population baseline and reads as over-supplied in exactly what it
        is trying to do. The engine cannot detect them itself: the detector lives in Forge.
        """
        if req.axis is not None and req.axis not in advisor.AXES:
            raise HTTPException(
                status_code=400,
                detail=f"unknown axis '{req.axis}'; choose one of: {', '.join(advisor.AXES)}",
            )
        resolved = _resolve_or_400(req.deck, req.name, db)

        col = None
        source = None
        if req.collection:
            col = Collection.parse(req.collection)
            source = "request"
        elif req.use_suite_collection and suite_collection_path().exists():
            try:
                col = Collection.load(suite_collection_path())  # contract C1 default
                source = "suite"
            except (OSError, UnicodeDecodeError):
                col = None
        if col is None:
            raise HTTPException(
                status_code=400,
                detail="The advisor suggests from cards you OWN - provide 'collection' "
                "text, or place a collection file at ~/Documents/MythSuite/collection.csv.",
            )

        candidates = advisor.owned_candidates(db, resolved, col)

        cfg = SimConfig(turns=req.turns, runs=req.runs, seed=req.seed)
        cancel = threading.Event()
        if req.run_id:
            advise_cancels[req.run_id] = cancel
        try:
            report = advisor.advise(
                resolved, cfg, store, candidates,
                axis=req.axis, top=req.top, max_eval=req.max_eval, cut_pool=req.cut_pool,
                min_delta=req.min_delta, themes=req.themes, lift=req.lift or None,
                fallback_axes=req.fallback_axes,
                ablate_cuts=req.ablate_cuts, confirm_seeds=req.confirm_seeds,
                baseline_seeds=req.baseline_seeds,
                workers=_advise_workers() if default_store else 0,
                cancel=cancel,
            )
        except advisor.AdviseCancelled:
            raise HTTPException(status_code=499, detail="cancelled")
        finally:
            if req.run_id:
                advise_cancels.pop(req.run_id, None)
        return {
            "engine_version": __version__,
            "axis": report.axis,
            "axis_label": report.axis_label,
            "baseline": round(report.baseline, 1),
            "cut": report.cut,
            "evaluated": report.evaluated,
            "analyses": report.analyses,
            "cut_pool": report.cut_pool,
            "cut_strategy": report.cut_strategy,
            "min_delta": report.min_delta,
            "searched_axes": report.searched_axes,
            "headline": advisor.interaction_only_headline(
                s.axis or report.axis for s in report.suggestions),
            "searched_axis_labels": [advisor.AXES[ax][1] for ax in report.searched_axes],
            "candidates_that_fit": len(candidates),
            "collection_source": source,
            "suggestions": [
                {
                    "add": s.add,
                    "cut": s.cut,
                    # the axis THIS swap improves (before/after are on it)
                    "axis": s.axis or report.axis,
                    "axis_label": s.axis_label or report.axis_label,
                    "before": round(s.before, 1),
                    "after": round(s.after, 1),
                    "delta": round(s.delta, 1),
                    # target-axis split against an empty slot: add_value - cut_value == delta
                    "add_value": None if s.add_value is None else round(s.add_value, 1),
                    "cut_value": None if s.cut_value is None else round(s.cut_value, 1),
                    # Whole-deck view: every measured axis's move, the scaled net (> 0 for
                    # every reported swap), and the off-target axes it meaningfully lowers.
                    "axis_deltas": {k: round(v, 1) for k, v in s.axis_deltas.items()},
                    "net": None if s.net is None else round(s.net, 3),
                    "costs": {k: round(v, 1) for k, v in s.costs.items()},
                    "reason": s.reason,
                    # The structured facts behind `reason`. `reason` is the deterministic
                    # template string and stays the fallback; `brief` is what a generated
                    # narrative is written FROM and gated AGAINST, so the engine never has to
                    # call a model and Forge never has to guess what a claim rests on.
                    "brief": s.brief.as_dict() if s.brief else None,
                    # fresh-seed re-measurement behind before/after (None: closed-form axis or off)
                    "confirmation": s.confirmation,
                }
                for s in report.suggestions
            ],
        }

    @app.post("/duel")
    def run_duel(req: DuelRequest) -> dict:
        res_a = _resolve_or_400(req.deck_a, req.name_a, db)
        res_b = _resolve_or_400(req.deck_b, req.name_b, db)
        cfg = DuelConfig(
            games=req.games, seed=req.seed, max_turns=req.turns, start_life=req.life
        )
        from mythgauntlet.ratings.matchups import duel_seat   # partners ride as cards
        cards_a, cmd_a = duel_seat(res_a)
        cards_b, cmd_b = duel_seat(res_b)
        result = duel(cards_a, cmd_a, cards_b, cmd_b, cfg, store=store)
        return {
            "engine_version": __version__,
            "tier": "T2-mvp",
            "names": [req.name_a, req.name_b],
            "result": dataclasses.asdict(result),
            "winrate_a": result.winrate_a,
        }

    # The pod opponent field (the corpus) is static per server -> prepare it once, lazily.
    # Combo win-conditions are skipped for the field (offline/fast); the deck too, for parity.
    _pod_field: list = []

    def _pod_opponents():
        from mythgauntlet.ratings.pod import prepare_seat
        if _pod_field:
            return _pod_field
        for path in sorted(corpus_dir().glob("*.txt")):
            try:
                res = resolve(Deck.parse_text(path.read_text(encoding="utf-8"), name=path.stem), db)
            except OSError:
                continue
            if res.cards:
                _pod_field.append((
                    path.stem,
                    prepare_seat(res.cards, res.commanders[0] if res.commanders else None, store),
                    _corpus_bracket_label(path),
                ))
        return _pod_field

    def _pod_field_for(bracket: int | None, exclude: str) -> tuple[list, str]:
        """The pod field and how to name it: every corpus deck, or those labelled `bracket`."""
        seats = [seat for name, seat, label in _pod_opponents()
                 if name != exclude and (bracket is None or label == bracket)]
        what = "corpus decks" if bracket is None else f"Bracket {bracket} corpus decks"
        return seats, f"a field of {len(seats)} {what}"

    @app.post("/matchups")
    def run_matchups(req: MatchupsRequest) -> dict:
        """B35: win rate with a 90% interval against each archetype of the bracket's reference
        field, the weak/favoured verdicts, and how the losses came. Tier-2 two-player duels;
        directional (the response carries the fidelity note)."""
        from mythgauntlet.ratings import matchups as _mu
        res = _resolve_or_400(req.deck, req.name, db)
        bracket = req.bracket
        if bracket is None:
            quick = analyze_deck(res, SimConfig(turns=DEFAULT_ANALYZE_TURNS, runs=60,
                                                seed=req.seed), store, run_resilience=False)
            bracket = quick.bracket.bracket
        field_bracket = min(bracket, 4)      # the field stops at Bracket 4
        cards, cmd = _mu.duel_seat(res)
        report = _mu.run(cards, cmd, field_bracket, db=db, store=store, games=req.games,
                         seed=req.seed, combos=_mu.combos_for(res))
        if not report.matchups:
            raise HTTPException(status_code=422,
                                detail=f"no reference field for Bracket {field_bracket} -- run "
                                       "scripts/build_reference_field.py")
        return {"engine_version": __version__, "tier": "T2-mvp", "name": req.name,
                "deck_bracket": bracket, **dataclasses.asdict(report)}

    @app.post("/pod-fit")
    def run_pod_fit(req: PodFitRequest) -> dict:
        """Measure each seat (bracket + the D3 dials) and check the pod (`ratings.pod_fit`).

        Each deck is analyzed as /analyze would, without resilience (the dials don't read it).
        Predictions from goldfish measurements and card roles -- not a played pod game."""
        from mythgauntlet.ratings import denial as _denial, dials as _dials, pod_fit as _fit
        cfg = SimConfig(turns=DEFAULT_ANALYZE_TURNS, runs=req.runs, seed=req.seed)
        seats_out, seats = [], []
        for i, seat in enumerate(req.decks):
            resolved = _resolve_or_400(seat.deck, seat.name or f"deck {i + 1}", db)
            report, checked = None, False
            if req.combos:
                try:
                    report = spellbook.find_combos(
                        [(c.name, n) for c, n in resolved.cards],
                        [c.name for c in resolved.commanders])
                    checked = True
                except requests.RequestException:
                    report = None
            a = analyze_deck(resolved, cfg, store, combo_report=report, combos_checked=checked,
                             run_resilience=False)
            dd = _denial.deck_denial(list(resolved.cards), list(resolved.commanders))
            dl = _dials.compute(resolved, a, dd, checked)
            name = seat.name or (resolved.commanders[0].name if resolved.commanders else f"deck {i + 1}")
            seats.append(_fit.Seat(
                name, a.bracket.bracket, dl.denial.band, dl.pace.band, dl.inevitability.band,
                denial_reasons=dl.denial.reasons, inevitability_reasons=dl.inevitability.reasons,
                pace_reasons=dl.pace.reasons))
            seats_out.append({
                "name": name,
                "commander": " and ".join(c.name for c in resolved.commanders),
                "bracket": a.bracket.bracket,
                "bracket_label": a.bracket.label,
                "dials": dataclasses.asdict(dl),
                "unresolved": resolved.missing,
            })
        fit = _fit.check(seats)
        return {"seats": seats_out, "fit": dataclasses.asdict(fit),
                "note": "a prediction from each deck's goldfish measurements and card roles, "
                        "not a simulated pod game"}

    @app.post("/pod")
    def run_pod(req: PodRequest) -> dict:
        from mythgauntlet.ratings.pod import pod_winrate, prepare_seat
        res = _resolve_or_400(req.deck, req.name, db)
        opponents, field = _pod_field_for(req.field_bracket, exclude=req.name)
        if not opponents:
            raise HTTPException(status_code=422, detail="no corpus opponents available for a pod")
        deck_seat = prepare_seat(
            res.cards, res.commanders[0] if res.commanders else None, store
        )
        cfg = DuelConfig(max_turns=req.turns, start_life=req.life)
        rating = pod_winrate(
            deck_seat, opponents, cfg, games=req.games, seed=req.seed, pod_size=req.players,
        )
        return {
            "engine_version": __version__,
            "tier": "T2-multiplayer",
            "name": req.name,
            "opponents": len(opponents),
            "field": field,
            "rating": dataclasses.asdict(rating),
        }

    @app.post("/scout")
    def run_scout(req: ScoutRequest) -> dict:
        """B38: the deck scouting report (ratings/scout.py) -- the /analyze measurement with
        card stats, combos and table speed, assembled into one template-rendered report where
        every line is a measured field. `matchups` passes a cached /matchups result through
        (the engine does not run the reference field here: that is the slow, on-demand part)."""
        body = analyze(AnalyzeRequest(
            deck=req.deck, name=req.name, runs=req.runs, seed=req.seed, turns=req.turns,
            combos=req.combos, card_stats=True, table_speed=req.table_speed,
            use_suite_collection=False))
        from mythgauntlet.ratings import scout as _scout
        report = _scout.build(body, req.matchups)
        return {"engine_version": __version__, "model_fingerprint": body.get("model_fingerprint"),
                "report": report, "text": _scout.render(report)}

    @app.post("/breakdown")
    def run_breakdown(req: BreakdownRequest) -> dict:
        """The Deck Mentor's deterministic measurements as one block, for charts and the
        deck view's group-by-role: role cards vs card target, interaction coverage by
        permanent type, curve, colour sources, and every card's roles.

        Calls the mentor's OWN tool functions rather than recomputing anything, so a chart
        can never disagree with what the mentor says about the same deck (the role table
        shipped in two units once already). No LLM and no rules corpus. Simulation runs
        only through the mentor's cached `analyze_deck`, for two reads: get_deck_stats'
        finisher combat check, and -- only when the commander matches a lens kind -- the
        commander lens's sim context (X credit). A commander matching no kind gets the cheap
        no-context lens and pays for no analysis on its behalf."""
        resolved = _resolve_or_400(req.deck, req.name, db)
        ctx = MentorContext(
            card_db=db, cr=None, rulings_db={}, resolved=resolved,
            cfg=SimConfig(turns=req.turns, runs=req.runs, seed=req.seed), store=store,
            themes=tuple(req.themes),
        )
        stats = mentor_tools.tool_get_deck_stats(ctx).data
        cov = mentor_tools.tool_removal_coverage(ctx).data
        return {
            "engine_version": __version__,
            "commanders": stats["commanders"],
            "detected_themes": stats["detected_themes"],
            "curve": stats["curve"],
            "manabase": stats["manabase"],
            "roles": stats["role_summary"],
            "removal": {k: cov[k] for k in (
                "counts_by_type", "answers_by_type", "unrestricted_answers_by_type",
                "no_answer_for", "no_unrestricted_answer_for", "not_applicable_types",
                "exile_count", "instant_speed_count")},
            # The commander lens from the mentor's own cached analysis, so a card's roles and
            # synergy here are exactly what list_deck_cards tells the mentor.
            "cards": [{"name": r["name"], "qty": r["qty"], "roles": r["roles"],
                       "commander": bool(r.get("commander")),
                       "commander_synergy": r.get("commander_synergy")}
                      for r in deckview.deck_card_rows(resolved, mentor_tools._lens_for(ctx))],
        }

    @app.post("/mentor/chat")
    def run_mentor_chat(req: MentorChatRequest) -> dict:
        """Deck Mentor (docs/SPEC_deck_mentor.md, Phase 2): answer a question about this
        deck, a card, or a rule. Runs the same tool-calling loop + claim-budget gate as
        the Phase 1 CLI (`mythgauntlet mentor`) unchanged -- this route is a thin HTTP
        wrapper, not a second implementation, so nothing about the gate's guarantees
        differs between the CLI and this endpoint.

        Stateless per request, like every other route here: the deck is resolved fresh
        from `deck` text each call, and `history` carries prior turns so the conversation
        state lives with the CALLER, not the server. Each question re-verifies against
        fresh tool calls rather than trusting a stale result from an earlier turn.
        """
        if mentor_cr is None or mentor_rulings_db is None:
            raise HTTPException(
                status_code=503,
                detail="Rulings/Comprehensive Rules corpus not loaded. "
                "Run `mythgauntlet fetch-rules` and restart the server.",
            )
        resolved = _resolve_or_400(req.deck, req.name, db)
        cfg = SimConfig(turns=req.turns, runs=req.runs, seed=req.seed)
        ctx = MentorContext(
            card_db=db, cr=mentor_cr, rulings_db=mentor_rulings_db, resolved=resolved,
            cfg=cfg, store=store, themes=tuple(req.themes), offmeta=req.offmeta,
            advice=req.advice, scout=req.scout, lift=req.lift,
        )
        try:
            reply = mentor_chat.ask(ctx, req.question, history=req.history, model=req.model)
        except mentor_chat.LLMUnavailable as exc:
            # Distinct from the 503 above (rules corpus not fetched): that one needs
            # `fetch-rules`, this one needs the LLM backend started. Same status code and
            # response shape as the established pattern, different actionable detail.
            raise HTTPException(
                status_code=503,
                detail=f"Mentor's language model backend is unreachable ({exc}). Make "
                "sure llama-swap is running (e.g. `manage.bat` option 1/2) and try again.",
            )
        # Phase 3 prerequisite (docs/SPEC_deck_mentor.md): log the FULL turn, including
        # gate_rejections, which the HTTP response below deliberately does NOT expose to
        # the caller -- a rejected draft is internal signal, not something to show a user,
        # but it is exactly the training data a future distillation pass needs most (see
        # mentor.transcript's module docstring). Never let logging fail the request.
        commander = resolved.commanders[0].name if resolved.commanders else None
        try:
            turn_id = transcript.record_turn(
                question=req.question, history=req.history, reply=reply, model=req.model,
                deck_name=req.name, deck_commander=commander,
                deck_card_count=resolved.card_count,
            )
        except Exception:                       # noqa: BLE001 - logging must never break a reply
            turn_id = None
        return {
            "engine_version": __version__,
            "turn_id": turn_id,
            "reply": reply.text,
            "gated": reply.gated,
            "tool_trace": [_trace_entry(rec) for rec in reply.tool_trace],
        }

    @app.post("/mentor/feedback")
    def run_mentor_feedback(req: MentorFeedbackRequest) -> dict:
        """Human approval signal for one logged turn (docs/SPEC_deck_mentor.md, Phase 3
        prerequisite). `gated=True` on a turn only means the gate caught no fabrication --
        it is not the same as the answer being GOOD. A future training corpus is turns
        where BOTH are true, and this is how the second half gets recorded.

        This engine is stateless per request (see `/mentor/chat`'s own docstring) and has
        no concept of a Forge `job_id` -- that mapping lives entirely on the caller's side
        (Forge's `POST /api/deck/{job_id}/mentor/feedback` proxy), which does not
        currently forward `job_id` into this call at all, so a genuine "does this turn_id
        belong to that job_id's session" check cannot be done HERE without a request-shape
        change on that side. What this endpoint DOES check, on its own: `turn_id` must
        name a turn this engine actually logged via `/mentor/chat` -- so a stray, garbled,
        or made-up `turn_id` is rejected (404) rather than being silently appended to the
        transcript as if it referred to a real conversation. That is real protection
        against a spoofed/fabricated id; it is not the same as cross-session isolation,
        and this docstring used to imply the latter without the code doing it -- fixed to
        say only what is actually checked.
        """
        if req.rating not in transcript.VALID_RATINGS:
            raise HTTPException(
                status_code=400,
                detail=f"rating must be one of {sorted(transcript.VALID_RATINGS)}, "
                       f"got {req.rating!r}",
            )
        if not transcript.turn_exists(req.turn_id):
            raise HTTPException(
                status_code=404, detail=f"No logged turn with turn_id {req.turn_id!r}.",
            )
        transcript.record_feedback(req.turn_id, req.rating, note=req.note)
        return {"status": "ok"}

    return app
