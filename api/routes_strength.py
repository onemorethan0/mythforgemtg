"""Strength engine routes: proxies to the MythGauntlet engine on :8020 (measure,
advise, card impact, mentor, breakdown, duel) and the helpers that feed it.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import time
import traceback
import uuid
from datetime import datetime as _dt
from typing import Optional

import requests
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel, Field

import edhrec_lift
from api import state
from api.cards import _safe_name
from api.state import (
    _CHAT_RATE_LIMIT_KEY,
    _RATE_LIMIT_CHAT_REQUESTS,
    _RATE_LIMIT_WINDOW,
    _check_rate_limit,
    _jobs,
    _load_deck_from_disk,
    _require_job_id,
    _scryfall,
    _serializable_job,
)
from collection import suite_collection_path

router = APIRouter()


# --- MythGauntlet strength API (Myth Suite contract C3) ---------------------------------
# Simulation-grounded deck strength: MythGauntlet plays thousands of games and returns a
# measured Power Profile. It is the SOLE bracket authority — Forge used to carry its own
# heuristic estimator (deck_analysis.py) as a fallback and the import preview rendered
# both, which let the copies drift: Forge's still applied the tutor restrictions the
# October 2025 bracket update removed. The duplicate is deleted; when :8020 is down the
# UI says so rather than substituting a second, worse opinion.
MYTHGAUNTLET_URL = os.getenv("MYTHGAUNTLET_URL", "http://127.0.0.1:8020").rstrip("/")


def _job_partners(job: dict) -> list[dict]:
    """The rest of the command zone for a stored job, in `_deck_to_lines`'s shape.

    `job["partners"]` is persisted as plain names (see `_run_build`'s checkpoint) — this
    is the one place that turns them back into the `{"name": ...}` dicts every
    `_gauntlet_*` helper expects."""
    return [{"name": n} for n in (job.get("partners") or [])]


def _deck_to_lines(commander, deck, partners=None) -> str:
    """Render an imported deck as MythGauntlet's decklist text format.

    `partners` is the rest of the command zone. `Deck.commanders` (mythgauntlet's own
    parser, model/deck.py) reads every line under the "Commander:" header, so a second
    line here is enough for the engine to resolve BOTH cards and union their colour
    identity in `manabase.analyze` — mirroring `deck_quality.assess_colors`'s own
    partners= fix. Omitting it (as this function always did) makes the strength engine
    and the mentor measure a partner deck's manabase against the LEAD commander's colours
    alone: a real WBUG manabase (duals/fetches that fix all four colours) reads back as
    "0 U sources, 0 G sources" because those colours sit outside the half-identity.
    Found live 2026-08-25 on Tymna the Weaver + Thrasios, Triton Hero.
    """
    lines = []
    zone: set[str] = set()
    if commander and commander.get("name"):
        lines += ["Commander:", f"1 {commander['name']}"]
        zone.add(commander["name"].casefold())
        for p in (partners or []):
            if p.get("name"):
                lines.append(f"1 {p['name']}")
                zone.add(p["name"].casefold())
        lines.append("")
    lines.append("Deck:")
    for c in deck:
        name = c.get("name", "")
        # A stored deck carries its partner(s) INSIDE `deck` (every build/import path
        # appends them so they theme and render as cards). Listing one under Commander:
        # AND under Deck: handed the engine a 101-card deck with the partner castable
        # twice. The command zone is listed once, above.
        if name and name.casefold() not in zone:
            lines.append(f"{c.get('quantity', 1)} {name}")
    return "\n".join(lines)


_ENGINE_FP_CACHE = {"at": 0.0, "fp": None}


def _engine_fingerprint() -> str | None:
    """The running engine's `model_fingerprint` (60 s cache), None when unknown.

    A cached `last_measure` from different scoring code is stale: the deck page used to
    show a Sep 4 Resilience 88 as current beside a fresh 41 for the same list, because
    `engine_version` never moved through the axis re-models. Unknown (engine down) is not
    stale - there is nothing better to show."""
    now = time.time()
    if _ENGINE_FP_CACHE["fp"] is not None and now - _ENGINE_FP_CACHE["at"] < 60:
        return _ENGINE_FP_CACHE["fp"]
    try:
        fp = requests.get(f"{MYTHGAUNTLET_URL}/health", timeout=1.5).json().get("model_fingerprint")
    except Exception:
        return None
    _ENGINE_FP_CACHE.update(at=now, fp=fp)
    return fp


# Every block `_gauntlet_analyze` returns. A saved `last_measure` missing one was measured
# before that block existed and is re-measured on open (routes_decks.get_deck), so the deck page
# never shows less than a fresh import preview. Add a key here when adding one below.
MEASURE_BLOCKS = ("power_profile", "combos", "insight", "kill_speed", "combo_clock",
                  "bracket_rules", "denial", "dials", "exposure")


def _gauntlet_analyze(commander, deck, partners=None):
    """Simulation-grounded strength from MythGauntlet; None if the service is unavailable."""
    try:
        resp = requests.post(
            f"{MYTHGAUNTLET_URL}/analyze",
            json={
                "deck": _deck_to_lines(commander, deck, partners),
                "name": (commander or {}).get("name") or "deck",
                "runs": 300,
                "resilience": True,
                "combos": True,  # graded combo gate: real wincons vs durdles (Spellbook, cached)
            },
            # Measured 2026-10-06: a real 89-card deck takes ~38s through /analyze
            # (runs=300 + resilience + combos), so the old 25s read timeout reported
            # a healthy engine as "unreachable". 120s leaves margin for a loaded box.
            timeout=120,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        return {
            "engine_version": data.get("engine_version"),
            "model_fingerprint": data.get("model_fingerprint"),
            "power_profile": data.get("power_profile"),
            "combos": data.get("combos"),  # graded in-deck combos for the strength panel
            # Deck-specific narrative (archetype/gameplan/pod placement/key cards/strengths
            # & weaknesses) -- fully computed by the engine's own insight.py, deterministic
            # and free (no extra simulation), but previously dropped here: this function
            # reshapes the /analyze response and only ever forwarded the three keys above.
            "insight": data.get("insight"),
            # B32/B33: the unopposed kill as a range, and each combo timed turn by turn with
            # the combined damage-or-combo clock -- both already in the /analyze response
            # (combo_clock needs `combos: true`, sent above), dropped here until now.
            "kill_speed": data.get("kill_speed"),
            "combo_clock": data.get("combo_clock"),
            # which brackets the official rules allow this list at, for the stated-bracket check
            "bracket_rules": data.get("bracket_rules"),
            "denial": data.get("denial"),   # lock pieces, counters, theft (D2)
            "dials": data.get("dials"),     # Denial / Pace / Inevitability (D3)
            "exposure": data.get("exposure"),  # B36: weak against common hate
            "unresolved": (data.get("deck") or {}).get("unresolved", []),
        }
    except Exception as e:
        print(f"  [import-preview] MythGauntlet strength API unavailable: {e}")
        return None


def _deck_archetypes(job: dict) -> list[str]:
    """The deck's OWN detected archetypes, for the engine's redundancy targets.

    The engine judges "what does this deck have too much of" against ONE population
    baseline unless it is told what the deck is trying to DO, and that reads a deck's plan
    as oversupply: a spellslinger deck is scored against a population whose median deck
    plays ZERO counterspells, so its interaction becomes the cut pool. The detector lives
    here (`deck_themes`), not in the engine on :8020, so this is the handoff.

    PREFER THE PERSISTED BLOCK. `stats.archetypes` was computed by `compute_stats` from the
    deck's REAL cards, before theming touched them. Re-deriving it from the stored entries
    is second best on purpose, because theming MUTATES the text those rules read: a tribe
    reskin rewrites rules text ("equip Knight" -> "equip Cowboy") and the self-reference
    pass swaps the card's own name in. `original_type_line` is the un-reskinned line and is
    what the fallback reads; the oracle text has no such rewind, so on a tribe-reskinned
    deck built before `stats.archetypes` existed this can under-detect.

    Under-detection is the safe failure: no archetype means the population baseline, which
    is what the engine did before this existed. Never raises - advice must not fail because
    a descriptive figure could not be derived.
    """
    try:
        stored = ((job.get("stats") or {}).get("archetypes") or {}).get("deck")
        if stored:
            return list(stored)
        import deck_themes
        return deck_themes.detect_deck_themes([
            {
                "name": c.get("original_name", ""),
                "type_line": c.get("original_type_line") or c.get("type_line", ""),
                "oracle_text": c.get("oracle_text", ""),
            }
            for c in (job.get("deck") or [])
        ])
    except Exception:      # noqa: BLE001 - a missing archetype only costs precision
        return []


def _gauntlet_advise(commander, deck, axis=None, themes=None, partners=None, run_id=None):
    """Owned-card upgrade suggestions from MythGauntlet's ablation advisor.

    Returns the advise JSON, {"error": detail} for a meaningful 400 (no collection
    exported / bad axis), or None when the service is unreachable.

    `themes` are the deck's own archetypes (see `_deck_archetypes`); without them the
    engine judges every role against one population baseline and offers the deck its own
    plan as the cut pool.
    """
    try:
        payload = {
            "deck": _deck_to_lines(commander, deck, partners),
            "name": (commander or {}).get("name") or "deck",
            "runs": 300,
            # The advisor ranks owned candidates by TARGET-AXIS relevance + commander fit
            # before spending the eval budget, then returns a NON-OVERLAPPING package
            # (distinct cuts). cut_pool=6 gives up to 6 replaceable slots so the package
            # can be more than 3 swaps; max_eval=16 relevant adds compete for them.
            # NOT "~60s warm" — that estimate was swept at max_eval=10, runs=60.
            # MEASURED 2026-08-26 at this exact config against a real 99-card deck with
            # ComfyUI + llama-swap warm-but-idle: 583s (96 analyses, ~6s/analysis at
            # runs=300). `_gauntlet_advise` now runs off the request thread (see
            # `advise_deck`'s docstring), so the timeout just needs real margin over that
            # measurement. Raised 900 -> 1500 s on 2026-11-10: the multi-axis auto search
            # (fallback_axes, plus the extra-mechanics goldfish) measured 648-704 s on the
            # owner's decks, too close to 900. It is not a UI-responsiveness budget.
            "max_eval": 16,
            "cut_pool": 6,
        }
        if run_id:
            payload["run_id"] = run_id          # lets POST /advise/cancel stop this search
        if themes:
            payload["themes"] = list(themes)
        if axis:
            payload["axis"] = axis
        else:
            # Auto: the weakest axis first, then the next two. Measured 2026-11-09 on the owner's
            # Y'shtola deck: its weakest axis (ceiling) is fixed by the commander + Aura plan, so
            # a ceiling-only search ran 6 minutes and found nothing while resilience swaps cleared
            # their floor by 3x. Same re-simulations, so the same time budget.
            payload["fallback_axes"] = 3
        lift = edhrec_lift.lift_map((commander or {}).get("name") or "")
        if lift:
            payload["lift"] = lift
        resp = requests.post(f"{MYTHGAUNTLET_URL}/advise", json=payload, timeout=1500)
        if resp.status_code == 400:
            try:
                return {"error": resp.json().get("detail", "advise failed")}
            except Exception:
                return {"error": "advise failed"}
        if resp.status_code == 499:
            return {"cancelled": True}
        if resp.status_code != 200:
            return None
        return resp.json()
    except requests.Timeout:
        # Reachable but slower than the budget — saying "unreachable" here sent the
        # 2026-10-23 investigation after the wrong process (the cause was sim cost).
        print("  [advise] MythGauntlet /advise timed out after 1500s")
        return {"error": "The upgrade search took longer than 25 minutes and was stopped. "
                         "The strength engine is running but overloaded — try again, or pick "
                         "a single target axis."}
    except Exception as e:
        print(f"  [advise] MythGauntlet strength API unavailable: {e}")
        return None


def _gauntlet_card_impact(commander, deck, card_name, themes=None, partners=None):
    """Would ONE named card help or hurt this deck (MythGauntlet /card-impact).

    Same shape as _gauntlet_advise: the JSON on success, {"error": detail} for a
    meaningful 400/404 (unknown card name is the common one, and the user needs to see
    that rather than a generic failure), None when the service is unreachable.

    runs is lower than /advise's because this re-simulates the whole Power Profile per
    candidate cut and the user is waiting on it interactively; cut_pool=3 keeps it to
    three analyses.

    `themes` are the deck's own archetypes (see `_deck_archetypes`) - same handoff /advise
    uses, and needed here for the same reason: without them the slot this card is tested
    against can be part of the deck's own plan.
    """
    try:
        payload = {
            "deck": _deck_to_lines(commander, deck, partners),
            "name": (commander or {}).get("name") or "deck",
            "card": card_name,
            "runs": 200,
            "cut_pool": 3,
            "themes": list(themes or []),
        }
        lift = edhrec_lift.lift_map((commander or {}).get("name") or "")
        if lift:
            payload["lift"] = lift
        resp = requests.post(
            f"{MYTHGAUNTLET_URL}/card-impact",
            json=payload,
            timeout=120,
        )
        if resp.status_code in (400, 404):
            try:
                return {"error": resp.json().get("detail", "card lookup failed")}
            except Exception:
                return {"error": "card lookup failed"}
        if resp.status_code != 200:
            return None
        return resp.json()
    except Exception as e:
        print(f"  [card-impact] MythGauntlet strength API unavailable: {e}")
        return None


def _gauntlet_mentor_chat(commander, deck, question, history=None, model=None, themes=None,
                           partners=None, offmeta=None, advice=None, scout=None):
    """Deck Mentor chat turn from MythGauntlet's tool-calling loop + claim-budget gate
    (docs/SPEC_deck_mentor.md Phase 2). Same shape as `_gauntlet_advise`/
    `_gauntlet_card_impact`: JSON on success, {"error": detail} for a meaningful 400/503
    the caller should show verbatim, None when the service process itself is unreachable.

    Unlike the other two, a 503 from :8020 here can mean "the engine is down" (None,
    same as always) OR "the engine is up but hasn't run fetch-rules yet" (a real detail
    message worth showing) -- both are surfaced as {"error": ...} rather than being
    collapsed into the generic "unreachable" case, since only the latter is actionable
    with "start the server"; the former needs "run fetch-rules" instead.

    `offmeta` is this deck's own persisted `lift_stats.stats_block` reading (see
    `mentor_chat_deck`) -- the engine has no EDHREC cache of its own, so this is a
    pass-through of what Forge already computed, exactly like `themes` already is.

    `advice` is `_valid_advice(job)`: the deck's still-current cached full swap searches
    (D2), `{axis key: {"result", "computed_at"}}`, for the engine's `get_measured_swaps`.
    """
    try:
        payload = {
            "deck": _deck_to_lines(commander, deck, partners),
            "name": (commander or {}).get("name") or "deck",
            "question": question,
            "history": history or [],
        }
        if model:
            payload["model"] = model
        if themes:
            payload["themes"] = list(themes)
        if offmeta:
            payload["offmeta"] = offmeta
        if advice:
            payload["advice"] = advice
        if scout:
            payload["scout"] = scout
        lift = edhrec_lift.lift_map((commander or {}).get("name") or "")
        if lift:
            payload["lift"] = lift
        # 300 s, not 120: a cold "weakest cards / what should replace them" turn runs the per-card
        # cut ranking (~30 s, ratings/cut_ranking) and a role swap (~30 s) before the model writes;
        # under load (a Measure or Advise running) that doubled. Warm turns stay seconds.
        resp = requests.post(f"{MYTHGAUNTLET_URL}/mentor/chat", json=payload, timeout=300)
        if resp.status_code in (400, 503):
            try:
                return {"error": resp.json().get("detail", "mentor chat failed")}
            except Exception:
                return {"error": "mentor chat failed"}
        if resp.status_code != 200:
            return None
        return resp.json()
    except Exception as e:
        print(f"  [mentor] MythGauntlet strength API unavailable: {e}")
        return None


class MentorChatDeckRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    history: list[dict] = Field(default_factory=list)
    model: Optional[str] = None  # None -> the engine's own default (qwen3:14b)


@router.post("/api/deck/{job_id}/mentor")
def mentor_chat_deck(job_id: str, req: MentorChatDeckRequest, request: Request):
    """Ask the Deck Mentor a question about this finished deck (docs/SPEC_deck_mentor.md
    Phase 2). Every reply is checked against that turn's own tool calls before it comes
    back — `gated: false` in the response means the answer is an honest "I'm not sure"
    rather than a claim that failed verification, never a silently-stripped one.
    """
    _require_job_id(job_id)
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(client_ip + _CHAT_RATE_LIMIT_KEY, _RATE_LIMIT_CHAT_REQUESTS):
        raise HTTPException(429, f"Rate limited — max {_RATE_LIMIT_CHAT_REQUESTS} requests per {_RATE_LIMIT_WINDOW}s")
    job = _jobs.get(job_id)
    if not job or "commander" not in job:
        disk = _load_deck_from_disk(job_id)
        if not disk:
            raise HTTPException(404, "Deck not found")
        job = disk
    cards = job.get("deck") or []
    if not cards:
        raise HTTPException(400, "A single-card build has no deck for the mentor to read.")
    commander, deck = _job_deck_inputs(job)
    result = _gauntlet_mentor_chat(
        commander, deck, req.question.strip(), history=req.history, model=req.model,
        themes=_deck_archetypes(job), partners=_job_partners(job),
        offmeta=(job.get("stats") or {}).get("offmeta") or None,
        advice=_valid_advice(job) or None, scout=_valid_scout(job),
    )
    if result is None:
        raise HTTPException(
            503,
            "MythGauntlet strength API isn't reachable on :8020 — start Myth Forge "
            "via manage.bat (it auto-starts it) or run 'mythgauntlet serve'.",
        )
    if "error" in result:
        raise HTTPException(400, result["error"])
    return result


def _gauntlet_breakdown(commander, deck, themes=None, partners=None):
    """The engine's /breakdown block (the mentor's own role table, interaction coverage,
    curve, colour sources and per-card roles); {"error": detail} on a 400, None when the
    service is unreachable."""
    try:
        resp = requests.post(
            f"{MYTHGAUNTLET_URL}/breakdown",
            json={"deck": _deck_to_lines(commander, deck, partners),
                  "name": (commander or {}).get("name") or "deck",
                  "themes": list(themes or [])},
            timeout=120,
        )
        if resp.status_code == 400:
            try:
                return {"error": resp.json().get("detail", "breakdown failed")}
            except ValueError:
                return {"error": "breakdown failed"}
        if resp.status_code != 200:
            return None
        return resp.json()
    except Exception as e:
        print(f"  [breakdown] MythGauntlet strength API unavailable: {e}")
        return None


# Bump when the engine's /breakdown payload gains fields, so cached breakdowns re-measure once.
# 2: per-card `commander_synergy`.
BREAKDOWN_SCHEMA = 2


@router.post("/api/deck/{job_id}/breakdown")
def deck_breakdown(job_id: str, refresh: bool = False):
    """The Deck Mentor's measurements for charts and the deck view's group-by-role.

    Persisted in deck.json under `breakdown` with the hash of the decklist text and the
    themes it was measured with, so the panel opens instantly on a revisit and a swap,
    rebuild or edit recomputes it rather than charting the old list. `refresh=true`
    re-measures anyway (a tagger change in the engine moves roles without moving the hash).
    """
    _require_job_id(job_id)
    job = _jobs.get(job_id)
    if not job or "commander" not in job:
        disk = _load_deck_from_disk(job_id)
        if not disk:
            raise HTTPException(404, "Deck not found")
        job = disk
    if not (job.get("deck") or []):
        raise HTTPException(400, "A single-card build has no deck to break down.")
    commander, deck = _job_deck_inputs(job)
    partners = _job_partners(job)
    themes = _deck_archetypes(job)
    key = hashlib.sha1(json.dumps(
        [BREAKDOWN_SCHEMA, _deck_to_lines(commander, deck, partners), sorted(themes)]
    ).encode("utf-8")).hexdigest()
    cached = job.get("breakdown") or {}
    if not refresh and cached.get("key") == key and cached.get("data"):
        return {**cached["data"], "computed_at": cached.get("computed_at"), "cached": True}
    data = _gauntlet_breakdown(commander, deck, themes=themes, partners=partners)
    if data is None:
        raise HTTPException(
            503,
            "MythGauntlet strength API isn't reachable on :8020 — start Myth Forge "
            "via manage.bat (it auto-starts it) or run 'mythgauntlet serve'.",
        )
    if "error" in data:
        raise HTTPException(400, data["error"])
    stamp = {"key": key, "data": data, "computed_at": _dt.now().isoformat(timespec="seconds")}
    try:
        p = state.RENDER_DIR / job_id / "deck.json"
        if p.exists():
            disk_data = json.loads(p.read_text(encoding="utf-8"))
            disk_data["breakdown"] = stamp
            p.write_text(json.dumps(disk_data), encoding="utf-8")
        if job_id in _jobs:
            _jobs[job_id]["breakdown"] = stamp
    except Exception as e:
        print(f"  [breakdown] could not persist: {e}")
    return {**data, "computed_at": stamp["computed_at"], "cached": False}


class MentorFeedbackDeckRequest(BaseModel):
    turn_id: str = Field(min_length=1)
    rating: str = Field(description="'up' or 'down'")
    note: Optional[str] = Field(default=None, max_length=1000)


@router.post("/api/deck/{job_id}/mentor/feedback")
def mentor_feedback_deck(job_id: str, req: MentorFeedbackDeckRequest, request: Request):
    """Thumbs up/down on a logged mentor turn (docs/SPEC_deck_mentor.md, Phase 3
    prerequisite). `job_id` isn't sent to the engine -- `turn_id` alone identifies the
    logged record on :8020's side -- but the route is scoped under the deck anyway so a
    stray or spoofed turn_id from a different session can't be submitted from a page that
    was never shown that turn_id in the first place.
    """
    _require_job_id(job_id)
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(client_ip + _CHAT_RATE_LIMIT_KEY, _RATE_LIMIT_CHAT_REQUESTS):
        raise HTTPException(429, f"Rate limited — max {_RATE_LIMIT_CHAT_REQUESTS} requests per {_RATE_LIMIT_WINDOW}s")
    try:
        resp = requests.post(
            f"{MYTHGAUNTLET_URL}/mentor/feedback",
            json={"turn_id": req.turn_id, "rating": req.rating, "note": req.note},
            timeout=15,
        )
    except Exception as e:
        raise HTTPException(
            503,
            "MythGauntlet strength API isn't reachable on :8020 — start Myth Forge "
            "via manage.bat (it auto-starts it) or run 'mythgauntlet serve'.",
        ) from e
    if resp.status_code == 400:
        detail = "invalid feedback"
        try:
            detail = resp.json().get("detail", detail)
        except ValueError:
            pass
        raise HTTPException(400, detail)
    if resp.status_code != 200:
        raise HTTPException(502, "Feedback was not recorded.")
    return resp.json()


class CardImpactDeckRequest(BaseModel):
    card: str = Field(min_length=1, max_length=200)


def _narrate_suggestions(result: dict, job: dict) -> dict:
    """Rewrite each swap's `reason` as prose, keeping the template as the fallback.

    The engine ships a `brief` per suggestion — the facts the swap is entitled to claim — and
    `swap_narrative` turns one into two or three sentences, then GATES the result against that
    brief. A draft that names a card outside the swap, cites a number nobody measured, calls a
    card something its vector does not show, or claims redundancy on a deck that over-supplies
    nothing is thrown away and the deterministic sentence stands.

    That fallback is what makes the gate affordable: refusing a draft costs polish, while
    shipping an invented claim costs the one thing an MTG-facing tool cannot afford. Every
    failure path here — no brief, LLM down, every attempt rejected — lands on the template.

    The original is preserved as `reason_template` rather than discarded, so the UI and any
    debugging can see both.
    """
    suggestions = result.get("suggestions") or []
    if not suggestions:
        return result
    try:
        import swap_narrative
    except Exception:                       # noqa: BLE001 - advice must never fail on this
        return result

    # Every card the deck actually plays, so the gate can catch an invented one. Read from the
    # stored deck rather than the engine payload: this is the only place that knows the list.
    deck_names = {c.get("original_name", "") for c in (job.get("deck") or [])}
    deck_names.discard("")
    commander = (job.get("commander") or {}).get("original_name")
    if commander:
        deck_names.add(commander)

    kept = 0
    for suggestion in suggestions:
        brief = suggestion.get("brief")
        if not brief:
            continue
        try:
            text = swap_narrative.narrate(brief, deck_card_names=deck_names)
        except Exception:                   # noqa: BLE001 - never fail the route
            text = None
        if text:
            suggestion["reason_template"] = suggestion.get("reason", "")
            suggestion["reason"] = text
            kept += 1
    if suggestions:
        print(f"  [advise] narrated {kept}/{len(suggestions)} suggestions "
              f"({len(suggestions) - kept} kept the measured template)")
    return result


class AdviseDeckRequest(BaseModel):
    axis: Optional[str] = None  # None -> the deck's weakest axis
    narrate: bool = True        # rewrite each reason as prose (gated; falls back silently)


@router.post("/api/deck/{job_id}/card-impact")
def card_impact_deck(job_id: str, req: CardImpactDeckRequest):
    """Ask whether ONE named card would help or hurt this finished deck, and why.

    Legality is judged before anything is simulated, so an off-colour or banned card comes
    back as a refusal with the reason rather than a power score for a card you cannot play.
    """
    _require_job_id(job_id)
    job = _jobs.get(job_id)
    if not job or "commander" not in job:
        disk = _load_deck_from_disk(job_id)
        if not disk:
            raise HTTPException(404, "Deck not found")
        job = disk
    cards = job.get("deck") or []
    if not cards:
        raise HTTPException(400, "A single-card build has no deck to measure against.")
    commander, deck = _job_deck_inputs(job)
    result = _gauntlet_card_impact(commander, deck, req.card.strip(),
                                   themes=_deck_archetypes(job), partners=_job_partners(job))
    if result is None:
        raise HTTPException(
            503,
            "MythGauntlet strength API isn't reachable on :8020 — start Myth Forge "
            "via manage.bat (it auto-starts it) or run 'mythgauntlet serve'.",
        )
    if "error" in result:
        raise HTTPException(400, result["error"])
    return result


def _suite_collection_mtime() -> float | None:
    """mtime of the Myth Suite collection.csv the advisor suggests from, None when absent.
    A cached swap search is only valid while the collection it searched is unchanged."""
    try:
        return suite_collection_path().stat().st_mtime
    except OSError:
        return None


def _advice_deck_hash(commander, deck, partners=None) -> str:
    """Identity of the deck a swap search ran on: sha1 of the exact decklist text the engine
    is sent. A swap, rebuild or edit changes it, so stale advice is never shown."""
    return hashlib.sha1(_deck_to_lines(commander, deck, partners).encode("utf-8")).hexdigest()


def _job_deck_inputs(job: dict) -> tuple[dict, list[dict]]:
    """(commander, deck) in the `{"name": ...}` shape every `_gauntlet_*` helper takes."""
    commander = {"name": (job.get("commander") or {}).get("original_name") or ""}
    deck = [
        {"name": c.get("original_name", ""), "quantity": c.get("quantity", 1)}
        for c in (job.get("deck") or [])
    ]
    return commander, deck


def _valid_advice(job: dict) -> dict:
    """The deck's `advice_cache` entries that still describe THIS deck and THIS collection
    (deck hash and collection mtime both match), as `{axis key: {"result", "computed_at"}}`.
    Anything else is dropped -- the mentor then says no full search has been run."""
    cache = job.get("advice_cache") or {}
    if not cache:
        return {}
    commander, deck = _job_deck_inputs(job)
    deck_hash = _advice_deck_hash(commander, deck, _job_partners(job))
    mtime = _suite_collection_mtime()
    return {
        key: {"result": e["result"], "computed_at": e.get("computed_at")}
        for key, e in cache.items()
        if isinstance(e, dict) and isinstance(e.get("result"), dict)
        and e.get("deck_hash") == deck_hash and mtime is not None
        and e.get("collection_mtime") == mtime
    }


def _persist_advice(deck_job_id: str, axis_key: str, entry: dict) -> None:
    """Write `advice_cache[axis_key] = entry` into the deck's deck.json (and the in-memory job),
    the same read-modify-write `/measure` uses for `last_measure`. Deliberately NOT in
    `_PROVENANCE_KEYS`: a rebuilt/rethemed deck is a different deck and must not inherit it."""
    try:
        p = state.RENDER_DIR / deck_job_id / "deck.json"
        if p.exists():
            disk = json.loads(p.read_text(encoding="utf-8"))
            disk.setdefault("advice_cache", {})[axis_key] = entry
            p.write_text(json.dumps(disk), encoding="utf-8")
        mem = _jobs.get(deck_job_id)
        if mem is not None:
            mem.setdefault("advice_cache", {})[axis_key] = entry
    except Exception as e:
        print(f"  [advise] could not persist advice_cache: {e}")


def _run_advise_job(advise_job_id: str, commander, deck, axis, themes, partners, narrate, deck_job,
                    deck_job_id: str | None = None):
    """Background body of `advise_deck` — see that route for why this is async.

    Mirrors `_run_style_sample`: write status/result/error into `_jobs[advise_job_id]`
    rather than returning, since this runs via `BackgroundTasks` after the POST has
    already responded.

    On success the result is also cached in the DECK's deck.json (`advice_cache`, keyed by the
    requested axis or "auto") so the Deck Mentor's `get_measured_swaps` can cite it (D2). The
    collection mtime is read BEFORE the search: a collection edited mid-run invalidates the
    entry rather than blessing a search that ran on the old file.
    """
    job = _jobs[advise_job_id]
    mtime = _suite_collection_mtime()
    try:
        result = _gauntlet_advise(commander, deck, axis=axis, themes=themes, partners=partners,
                                  run_id=advise_job_id)
        if job.get("status") == "cancelled" or (result or {}).get("cancelled"):
            job.update(status="cancelled")
            return
        if result is not None and "error" not in result and narrate:
            result = _narrate_suggestions(result, deck_job)
        if result is None:
            job.update(status="error", error=(
                "MythGauntlet strength API isn't reachable on :8020 — start Myth Forge "
                "via manage.bat (it auto-starts it) or run 'mythgauntlet serve'."
            ))
        elif "error" in result:
            job.update(status="error", error=result["error"])
        else:
            job.update(status="done", result=result)
            if deck_job_id:
                _persist_advice(deck_job_id, axis or "auto", {
                    "result": result,
                    "deck_hash": _advice_deck_hash(commander, deck, partners),
                    "collection_mtime": mtime,
                    "computed_at": _dt.now().isoformat(timespec="seconds"),
                })
    except Exception as e:
        traceback.print_exc()
        job.update(status="error", error=str(e))


@router.post("/api/deck/{job_id}/advise")
async def advise_deck(job_id: str, req: AdviseDeckRequest, background_tasks: BackgroundTasks, request: Request):
    """Start upgrade-advice from the user's collection for a FINISHED deck (suite C4).

    Every suggestion is a measured axis delta from MythGauntlet's ablation re-simulation,
    never popularity. Needs the strength API (:8020) and a Myth Suite collection export.

    **Runs in the background (2026-08-26) — this used to block on the whole simulation
    inside the POST.** The advisor's own default (`max_eval=16, cut_pool=6, runs=300`)
    was measured end to end at **583s** against a real 99-card deck with Myth Forge's own
    GPU services warm-but-idle (the ordinary state right after a build) — ~10x the "~60s
    warm" estimate in `advisor.advise`'s docstring, which was swept at a smaller
    `max_eval=10` and a 5x-lower `runs=60`. That is far past any synchronous HTTP timeout
    worth setting: covering it would mean holding a live browser connection AND a FastAPI
    worker thread for ten-plus minutes, and a busier machine or bigger deck can only make
    it longer. So the fix is not a bigger timeout number or a smaller `max_eval`/`cut_pool`
    (that would just trade advice quality for a still-dishonest wait) — it's the same
    start-a-job/poll-for-it shape `style_sample` already uses for its own long ComfyUI
    renders. The POST returns a job id immediately; poll
    `GET /api/deck/advise/{advise_job_id}` for the result.
    """
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(client_ip + _CHAT_RATE_LIMIT_KEY, _RATE_LIMIT_CHAT_REQUESTS):
        raise HTTPException(429, f"Rate limited — max {_RATE_LIMIT_CHAT_REQUESTS} requests per {_RATE_LIMIT_WINDOW}s")
    job = _jobs.get(job_id)
    if not job or "commander" not in job:
        disk = _load_deck_from_disk(job_id)
        if not disk:
            raise HTTPException(404, "Deck not found")
        job = disk
    cards = job.get("deck") or []
    if not cards:
        raise HTTPException(400, "A single-card build has no deck to advise on.")
    commander, deck = _job_deck_inputs(job)
    advise_job_id = uuid.uuid4().hex[:16]
    _jobs[advise_job_id] = {"status": "running", "kind": "advise", "result": None,
                            "error": None, "created_at": time.time()}
    background_tasks.add_task(
        _run_advise_job, advise_job_id, commander, deck, req.axis,
        _deck_archetypes(job), _job_partners(job), req.narrate, job, job_id,
    )
    return {"job_id": advise_job_id}


@router.get("/api/deck/advise/{advise_job_id}")
async def advise_status(advise_job_id: str):
    j = _jobs.get(advise_job_id)
    if not j or j.get("kind") != "advise":
        raise HTTPException(404, "Advise job not found")
    if j.get("status") == "done":
        return {"status": "done", "result": j.get("result")}
    if j.get("status") == "error":
        return {"status": "error", "detail": j.get("error")}
    if j.get("status") == "cancelled":
        return {"status": "cancelled"}
    return {"status": "running"}


@router.post("/api/deck/advise/{advise_job_id}/cancel")
async def advise_cancel(advise_job_id: str):
    """Stop a running upgrade search. The job reads `cancelled` at once; the engine drops its
    queued work (analyses already running in workers finish, 10-19 s, and are discarded)."""
    j = _jobs.get(advise_job_id)
    if not j or j.get("kind") != "advise":
        raise HTTPException(404, "Advise job not found")
    if j.get("status") != "running":
        return {"status": j.get("status")}
    j["status"] = "cancelled"
    try:
        requests.post(f"{MYTHGAUNTLET_URL}/advise/cancel", params={"run_id": advise_job_id}, timeout=5)
    except Exception as e:                     # engine down: the job is cancelled on our side anyway
        print(f"  [advise] engine cancel not delivered: {e}")
    return {"status": "cancelled"}


@router.post("/api/deck/{job_id}/measure")
def measure_deck(job_id: str):
    """Simulation-grounded strength for a FINISHED deck (suite C3, result screen).

    Converts the stored deck.json back into a decklist and reuses the same
    MythGauntlet call as import-preview, so imported and generated decks measure
    identically. 503 when the strength API is down (the UI says how to start it);
    400 for a single-card build (nothing to measure).
    """
    _require_job_id(job_id)
    job = _jobs.get(job_id)
    if not job or "commander" not in job:
        disk = _load_deck_from_disk(job_id)
        if not disk:
            raise HTTPException(404, "Deck not found")
        job = disk
    cards = job.get("deck") or []
    if not cards:
        raise HTTPException(400, "A single-card build has no deck to measure.")
    commander, deck = _job_deck_inputs(job)
    sim = _gauntlet_analyze(commander, deck, partners=_job_partners(job))
    if sim is None:
        raise HTTPException(
            503,
            "MythGauntlet strength API isn't reachable on :8020 — start Myth Forge "
            "via manage.bat (it auto-starts it) or run 'mythgauntlet serve'.",
        )
    # Persist the measurement so History/Recent tiles can badge the measured
    # bracket and the result screen shows the cached profile without re-simulating.
    stamp = {"simulation": sim, "date": _dt.now().isoformat(timespec="seconds")}
    try:
        p = state.RENDER_DIR / job_id / "deck.json"
        if p.exists():
            disk_data = json.loads(p.read_text(encoding="utf-8"))
            disk_data["last_measure"] = stamp
            p.write_text(json.dumps(disk_data), encoding="utf-8")
        if job_id in _jobs:
            _jobs[job_id]["last_measure"] = stamp
    except Exception as e:
        print(f"  [measure] could not persist last_measure: {e}")
    return sim


def _recompute_stats(job: dict, cards: list[dict]) -> dict:
    """Fresh compute_stats for an edited stored deck; the old block if anything fails."""
    try:
        from api.cards import _stored_card_to_raw
        from deck_builder import compute_stats
        cmd = job.get("commander") or {}
        raw = [_stored_card_to_raw(c) for c in cards if c.get("original_name")]
        zone = {n.casefold() for n in (job.get("partners") or []) if n}
        partners = [c for c in raw if (c.get("name") or "").casefold() in zone]
        old = job.get("stats") or {}
        import role_coverage
        fresh = compute_stats(_stored_card_to_raw(cmd), raw, partners=partners or None,
                              role_record=role_coverage.record_from_stats(old))
        for key in ("collection",):          # build-time facts compute_stats can't rederive
            if key in old and key not in fresh:
                fresh[key] = old[key]
        return fresh
    except Exception as e:                   # noqa: BLE001 - stale stats beat a failed swap
        print(f"  [apply-swap] stats not recomputed: {e}")
        return job.get("stats") or {}


EDIT_LOG_MAX = 30


class ApplySwapRequest(BaseModel):
    """A swap (both), a plain removal (`cut` only) or a plain addition (`add` only): a card that
    snuck in has to be removable without inventing a replacement, and a short list has to be
    addable to without cutting something (2026-11-11)."""
    add: str | None = None
    cut: str | None = None


@router.post("/api/deck/{job_id}/apply-swap")
def apply_swap(job_id: str, req: ApplySwapRequest):
    """Apply an advisor suggestion to a FINISHED deck: cut one card, add another.

    Closes the build -> test -> improve loop (suite C4): the AdvisePanel's measured
    suggestions become one-click edits instead of a manual re-import. The added card
    is stored UNTHEMED (real name, Scryfall art fallback, swapped_in flag) — theming
    art for it is a later regen, not a blocker for testing. The cached measurement is
    invalidated because the deck changed; the swap is recorded in applied_swaps.
    """
    _require_job_id(job_id)
    job = _jobs.get(job_id)
    if not job or "commander" not in job:
        disk = _load_deck_from_disk(job_id)
        if not disk:
            raise HTTPException(404, "Deck not found")
        _jobs[job_id] = disk
        job = disk
    cards = job.get("deck") or []
    if not cards:
        raise HTTPException(400, "A single-card build has no deck to modify.")
    req_cut = (req.cut or "").strip() or None
    req_add = (req.add or "").strip() or None
    if not req_cut and not req_add:
        raise HTTPException(400, "Name a card to cut, a card to add, or both.")

    cut_norm = (req_cut or "").casefold()
    idx = None
    if req_cut:
        idx = next(
            (i for i, c in enumerate(cards)
             if (c.get("original_name") or "").casefold() == cut_norm),
            None,
        )
        if idx is None:
            raise HTTPException(400, f"'{req_cut}' is not in this deck (already swapped out?)")
    # Partners are stored inside `deck` (they render as cards) but they are the COMMAND
    # ZONE, not the 99: cutting one turned a Tymna + Thrasios deck into a Tymna deck whose
    # identity no longer covered half its cards.
    zone_names = {n.casefold() for n in (job.get("partners") or []) if n}
    if req_cut and cut_norm in zone_names:
        raise HTTPException(400, f"'{req_cut}' is a commander, not a card in the 99.")

    card = name = status = existing = None
    if req_add:
        card = _scryfall.get_card_by_name(req_add, fuzzy=True)
        if not card:
            raise HTTPException(400, f"Card not found on Scryfall: {req_add}")
        name = card.get("_front_name") or card.get("name") or req_add
        # Judge the RESOLVED card, never what was typed: the lookup is fuzzy, so "arcane signt"
        # resolves to "Arcane Signet", which may already be here.
        import deck_legality
        resolved_norm = name.strip().casefold()
        existing = next((c for c in cards
                         if (c.get("original_name") or "").casefold() == resolved_norm), None)
        if existing is not None and deck_legality.copy_limit(card) == 1:
            raise HTTPException(400, f"'{name}' is already in this deck.")
        # The same rules the advisor already applies to its own suggestions, enforced here
        # because this endpoint takes ANY name: an off-colour or banned card used to go
        # straight in.
        status = (card.get("legalities") or {}).get("commander")
        if status in ("banned", "not_legal"):
            raise HTTPException(400, f"'{name}' is not legal in Commander ({status.replace('_', ' ')}).")
        cmd_stored = job.get("commander") or {}
        zone_identity = set(cmd_stored.get("colors") or [])
        for c in cards:
            if (c.get("original_name") or "").casefold() in zone_names:
                zone_identity |= set(c.get("colors") or [])
        # Only when the stored commander SAYS its identity ("colors" holds color_identity in
        # deck.json); an empty list is a real colourless commander, a missing key is unknown.
        off = (set(card.get("color_identity") or []) - zone_identity) if "colors" in cmd_stored else set()
        if off:
            raise HTTPException(400, f"'{name}' is outside this deck's colour identity "
                                     f"({'/'.join(sorted(off))} not allowed).")

    # What undo needs to put the list back (see undo_edit): a cut card's whole entry, since it is
    # gone from the list once cut.
    undo: dict = {"cut": None, "add": None}

    # cut: decrement a stack (imported duplicate basics), else remove the entry
    if req_cut:
        if (cards[idx].get("quantity") or 1) > 1:
            undo["cut"] = {"mode": "decrement", "name": cards[idx]["original_name"]}
            cards[idx]["quantity"] = cards[idx]["quantity"] - 1
        else:
            undo["cut"] = {"mode": "pop", "idx": idx, "entry": copy.deepcopy(cards[idx])}
            cards.pop(idx)

    swap_no = int(job.get("swap_count") or 0) + 1
    job["swap_count"] = swap_no
    new_entry = None if not req_add else {
        "original_name": name,
        "themed_name":   name,               # unthemed — shows the real card
        "art_prompt":    "",
        "custom_prompt": "",
        "use_custom":    False,
        "flavor_text":   "",
        "mana_cost":     card.get("mana_cost", ""),
        "type_line":          card.get("type_line", ""),
        "original_type_line": card.get("type_line", ""),
        "oracle_text":   card.get("oracle_text", ""),
        "cmc":           card.get("cmc", 0),
        "colors":        card.get("color_identity", []),
        "power":         card.get("power"),
        "toughness":     card.get("toughness"),
        "rarity":        card.get("rarity", ""),
        "commander_legality": status,
        "quantity":      1,
        "scryfall_img":  (card.get("image_uris") or {}).get("normal", ""),
        "has_render":    False,              # tile falls back to scryfall_img
        "has_video":     False,
        "render_key":    f"{_safe_name(name)}_swap{swap_no:02d}",
        "swapped_in":    True,               # UI badge: an applied upgrade
    }
    if not req_add:
        pass                                 # a plain removal: nothing goes in
    elif existing is not None:
        # A basic land (or a "any number of cards named" card): add a copy to the stack.
        existing["quantity"] = int(existing.get("quantity") or 1) + 1
        undo["add"] = {"mode": "stack", "name": name}
    else:
        cards.insert(len(cards) if idx is None else min(idx, len(cards)), new_entry)
        undo["add"] = {"mode": "insert", "name": name, "render_key": new_entry["render_key"]}
    # The list changed, so the curve, colour-source, type and legality figures shown
    # beside it must too. They were left as built, so a swap that fixed a colour shortfall
    # still read "short on sources".
    job["stats"] = _recompute_stats(job, cards)

    swap_record = {"add": name, "cut": req_cut,
                   "date": _dt.now().isoformat(timespec="seconds")}
    job.setdefault("applied_swaps", []).append(swap_record)
    job.pop("last_measure", None)            # the measurement no longer matches the list
    undo["label"] = (f"Replaced {req_cut} with {name}" if req_cut and req_add
                     else f"Removed {req_cut}" if req_cut else f"Added {name}")
    log = job.setdefault("edit_log", [])
    log.append(undo)
    del log[:-EDIT_LOG_MAX]                  # keep the latest few; older edits cannot be undone

    try:
        p = state.RENDER_DIR / job_id / "deck.json"
        if p.exists():
            disk_data = json.loads(p.read_text(encoding="utf-8"))
            disk_data["deck"] = cards
            disk_data["stats"] = job["stats"]
            disk_data["swap_count"] = swap_no
            disk_data["edit_log"] = job["edit_log"]
            disk_data.setdefault("applied_swaps", []).append(swap_record)
            disk_data.pop("last_measure", None)
            p.write_text(json.dumps(disk_data), encoding="utf-8")
    except Exception as e:
        print(f"  [apply-swap] could not persist swap: {e}")

    return _serializable_job(job)


@router.post("/api/deck/{job_id}/undo")
def undo_edit(job_id: str):
    """Reverse the most recent add / remove / swap on a finished deck.

    The list is rebuilt on a COPY and only swapped in when every step found what it expected, so an
    undo either happens completely or not at all (409: the list was changed another way since)."""
    _require_job_id(job_id)
    job = _jobs.get(job_id)
    if not job or "commander" not in job:
        disk = _load_deck_from_disk(job_id)
        if not disk:
            raise HTTPException(404, "Deck not found")
        _jobs[job_id] = disk
        job = disk
    log = job.get("edit_log") or []
    if not log:
        raise HTTPException(400, "Nothing to undo.")
    last = log[-1]
    cards = copy.deepcopy(job.get("deck") or [])

    def find(name=None, render_key=None):
        for i, c in enumerate(cards):
            if render_key is not None and c.get("render_key") == render_key:
                return i
            if render_key is None and (c.get("original_name") or "").casefold() == (name or "").casefold():
                return i
        return None

    conflict = HTTPException(
        409, "The list was changed another way since that edit, so it cannot be undone.")
    add = last.get("add")
    if add:                                   # take back what went in first
        if add["mode"] == "stack":
            i = find(name=add["name"])
            if i is None or int(cards[i].get("quantity") or 1) < 2:
                raise conflict
            cards[i]["quantity"] = int(cards[i]["quantity"]) - 1
        else:
            i = find(render_key=add["render_key"])
            if i is None:
                raise conflict
            cards.pop(i)
    cut = last.get("cut")
    if cut:                                   # then put back what came out
        if cut["mode"] == "decrement":
            i = find(name=cut["name"])
            if i is None:
                raise conflict
            cards[i]["quantity"] = int(cards[i].get("quantity") or 1) + 1
        else:
            cards.insert(min(int(cut["idx"]), len(cards)), copy.deepcopy(cut["entry"]))

    log.pop()
    job["deck"] = cards
    swap_no = int(job.get("swap_count") or 0) + 1
    job["swap_count"] = swap_no
    job["stats"] = _recompute_stats(job, cards)
    record = {"undone": last.get("label"), "date": _dt.now().isoformat(timespec="seconds")}
    job.setdefault("applied_swaps", []).append(record)
    job.pop("last_measure", None)
    try:
        p = state.RENDER_DIR / job_id / "deck.json"
        if p.exists():
            disk_data = json.loads(p.read_text(encoding="utf-8"))
            disk_data["deck"] = cards
            disk_data["stats"] = job["stats"]
            disk_data["swap_count"] = swap_no
            disk_data["edit_log"] = log
            disk_data.setdefault("applied_swaps", []).append(record)
            disk_data.pop("last_measure", None)
            p.write_text(json.dumps(disk_data), encoding="utf-8")
    except Exception as e:
        print(f"  [undo] could not persist undo: {e}")
    return _serializable_job(job)


class DuelRequest(BaseModel):
    opponent: str                 # opponent decklist text (pasted, Moxfield/plain)
    opponent_name: str = "Opponent"
    games: int = 120


def _gauntlet_duel(commander, deck, opponent_text, name_a, name_b, games, partners=None):
    """Head-to-head win rate from MythGauntlet's Tier-2 adversarial engine.

    Returns the duel JSON, {"error": detail} for a meaningful 400 (unparseable
    opponent list), or None when the service is unreachable.
    """
    try:
        payload = {
            "deck_a": _deck_to_lines(commander, deck, partners),
            "deck_b": opponent_text,
            "name_a": name_a or "Your deck",
            "name_b": name_b or "Opponent",
            "games": max(20, min(400, int(games))),
            "seed": 42,
        }
        resp = requests.post(f"{MYTHGAUNTLET_URL}/duel", json=payload, timeout=180)
        if resp.status_code == 400:
            try:
                return {"error": resp.json().get("detail", "duel failed")}
            except Exception:
                return {"error": "duel failed"}
        if resp.status_code != 200:
            return None
        return resp.json()
    except Exception as e:
        print(f"  [duel] MythGauntlet strength API unavailable: {e}")
        return None


@router.post("/api/deck/{job_id}/duel")
def duel_deck(job_id: str, req: DuelRequest):
    """Test THIS finished deck head-to-head against a pasted opponent decklist (Tier-2).

    Battlecruiser-fidelity 1v1 win rate — an honest "how does my deck play against
    my friend's?" read, not a bracket verdict. Needs the strength API (:8020).
    """
    _require_job_id(job_id)
    if not (req.opponent or "").strip():
        raise HTTPException(400, "Paste an opponent decklist to test against.")
    job = _jobs.get(job_id)
    if not job or "commander" not in job:
        disk = _load_deck_from_disk(job_id)
        if not disk:
            raise HTTPException(404, "Deck not found")
        job = disk
    cards = job.get("deck") or []
    if not cards:
        raise HTTPException(400, "A single-card build has nothing to duel with.")
    commander, deck = _job_deck_inputs(job)
    name_a = (job.get("commander") or {}).get("themed_name") \
        or (job.get("commander") or {}).get("original_name") or "Your deck"
    result = _gauntlet_duel(
        commander, deck, req.opponent, name_a, req.opponent_name, req.games,
        partners=_job_partners(job),
    )
    if result is None:
        raise HTTPException(
            503,
            "MythGauntlet strength API isn't reachable on :8020 — start Myth Forge "
            "via manage.bat (it auto-starts it) or run 'mythgauntlet serve'.",
        )
    if "error" in result:
        raise HTTPException(400, result["error"])
    return result


# ── Pod check (D4) ────────────────────────────────────────────────────────────

class PodFitSeatIn(BaseModel):
    job_id: str | None = None                       # a saved library deck, or ...
    text: str | None = Field(None, max_length=20000)  # ... a pasted decklist
    name: str | None = Field(None, max_length=120)


class PodFitIn(BaseModel):
    seats: list[PodFitSeatIn] = Field(min_length=1, max_length=5)   # the OTHER decks


def _job_name(job: dict) -> str:
    cmd = job.get("commander") or {}
    return cmd.get("themed_name") or cmd.get("original_name") or "Deck"


def _job_decklist(job_id: str) -> tuple[str, str]:
    """(name, decklist text) for a saved deck, as /measure sends it to the engine."""
    _require_job_id(job_id)
    job = _jobs.get(job_id)
    if not job or "commander" not in job:
        job = _load_deck_from_disk(job_id)
        if not job:
            raise HTTPException(404, f"Deck {job_id} not found")
    if not job.get("deck"):
        raise HTTPException(400, "A single-card build can't sit in a pod.")
    commander, deck = _job_deck_inputs(job)
    return _job_name(job), _deck_to_lines(commander, deck, _job_partners(job))


@router.post("/api/deck/{job_id}/pod-fit")
def pod_fit(job_id: str, req: PodFitIn):
    """Will THIS deck and up to five others have a good game together? (D4)

    Each seat is measured by MythGauntlet (bracket + Denial/Pace/Inevitability dials) and the
    pod is checked for power, pace, denial and predictability mismatches. Seats are saved
    library decks (`job_id`) or pasted lists (`text`)."""
    seats = [_job_decklist(job_id)]
    for i, s in enumerate(req.seats, 2):
        if s.job_id:
            seats.append(_job_decklist(s.job_id))
        elif (s.text or "").strip():
            seats.append(((s.name or "").strip() or f"Seat {i}", s.text))
        else:
            raise HTTPException(400, f"Seat {i} needs a library deck or a pasted list.")
    try:
        resp = requests.post(
            f"{MYTHGAUNTLET_URL}/pod-fit",
            json={"decks": [{"name": n, "deck": t} for n, t in seats], "runs": 150},
            # ~10 s a seat (analysis + Spellbook lookup, cached by decklist)
            timeout=300,
        )
    except Exception as e:
        print(f"  [pod-fit] MythGauntlet strength API unavailable: {e}")
        raise HTTPException(503, "MythGauntlet strength API isn't reachable on :8020 -- start "
                                 "Myth Forge via manage.bat or run 'mythgauntlet serve'.")
    if resp.status_code == 400:
        raise HTTPException(400, resp.json().get("detail", "pod check failed"))
    if resp.status_code != 200:
        raise HTTPException(502, f"strength API returned HTTP {resp.status_code}")
    return resp.json()


# ── Matchups against the reference field (B35) ────────────────────────────────

def _decklist_hash(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@router.get("/api/deck/{job_id}/matchups")
def get_matchups(job_id: str):
    """The cached matchups for this exact decklist, or {"cached": False}."""
    _require_job_id(job_id)
    job = _jobs.get(job_id) or _load_deck_from_disk(job_id)
    if not job:
        raise HTTPException(404, "Deck not found")
    _name, text = _job_decklist(job_id)
    cached = job.get("matchups_cache") or {}
    if cached.get("deck_hash") == _decklist_hash(text):
        return {"cached": True, **cached["result"], "computed_at": cached.get("computed_at")}
    return {"cached": False}


def _scout_key(text: str) -> str:
    return f"{_decklist_hash(text)}:{_engine_fingerprint() or ''}"


def _valid_scout(job: dict):
    """The deck's cached scouting report if it still describes THIS decklist on THIS engine, as
    the `{"report", "text"}` the mentor's get_scouting_report reads; else None. Never raises."""
    try:
        cached = job.get("scout_cache") or {}
        commander, deck = _job_deck_inputs(job)
        text = _deck_to_lines(commander, deck, _job_partners(job))
        if cached.get("key") != _scout_key(text):
            return None
        res = cached.get("result") or {}
        if not res.get("report"):
            return None
        return {"report": res["report"], "text": res.get("text") or ""}
    except Exception:                       # noqa: BLE001 - the mentor must never fail on this
        return None


@router.get("/api/deck/{job_id}/scout")
def get_scout(job_id: str):
    """The cached scouting report (B38) for this exact decklist and engine, or {"cached": False}."""
    _require_job_id(job_id)
    job = _jobs.get(job_id) or _load_deck_from_disk(job_id)
    if not job:
        raise HTTPException(404, "Deck not found")
    _name, text = _job_decklist(job_id)
    cached = job.get("scout_cache") or {}
    if cached.get("key") == _scout_key(text):
        return {"cached": True, **cached["result"], "computed_at": cached.get("computed_at")}
    return {"cached": False}


@router.post("/api/deck/{job_id}/scout")
def run_scout(job_id: str):
    """B38: the deck scouting report -- one page of what the deck is, how fast and how it kills,
    what it is good at and weak against, its strong and weak cards and combos, every line a
    measured field (engine `/scout`). Folds in this list's cached matchups when there are any;
    cached in deck.json per decklist + engine fingerprint."""
    name, text = _job_decklist(job_id)
    job = _jobs.get(job_id) or _load_deck_from_disk(job_id) or {}
    payload = {"deck": text, "name": name, "runs": 300, "combos": True, "table_speed": True}
    mu = job.get("matchups_cache") or {}
    if mu.get("deck_hash") == _decklist_hash(text):
        payload["matchups"] = mu.get("result")
    try:
        resp = requests.post(f"{MYTHGAUNTLET_URL}/scout", json=payload, timeout=600)
    except Exception as e:
        print(f"  [scout] MythGauntlet strength API unavailable: {e}")
        raise HTTPException(503, "MythGauntlet strength API isn't reachable on :8020 -- start "
                                 "Myth Forge via manage.bat or run 'mythgauntlet serve'.")
    if resp.status_code == 400:
        raise HTTPException(400, resp.json().get("detail", "scouting report failed"))
    if resp.status_code != 200:
        raise HTTPException(502, f"strength API returned HTTP {resp.status_code}")
    result = resp.json()
    entry = {"key": _scout_key(text), "result": result,
             "computed_at": _dt.now().isoformat(timespec="seconds")}
    try:
        p = state.RENDER_DIR / job_id / "deck.json"
        if p.exists():
            disk = json.loads(p.read_text(encoding="utf-8"))
            disk["scout_cache"] = entry
            p.write_text(json.dumps(disk), encoding="utf-8")
        if job_id in _jobs:
            _jobs[job_id]["scout_cache"] = entry
    except Exception as e:
        print(f"  [scout] could not persist scout_cache: {e}")
    return {"cached": False, **result, "computed_at": entry["computed_at"]}


@router.post("/api/deck/{job_id}/matchups")
def scout_matchups(job_id: str):
    """B35: duel this deck against its bracket's reference field (one deck per archetype) and
    cache the result in deck.json for this exact decklist. The bracket is the deck's last
    measured one when there is one; else the engine estimates it."""
    name, text = _job_decklist(job_id)
    job = _jobs.get(job_id) or _load_deck_from_disk(job_id) or {}
    pp = (((job.get("last_measure") or {}).get("simulation") or {}).get("power_profile") or {})
    payload = {"deck": text, "name": name, "games": 120}
    if pp.get("bracket_estimate"):
        payload["bracket"] = int(pp["bracket_estimate"])
    try:
        resp = requests.post(f"{MYTHGAUNTLET_URL}/matchups", json=payload, timeout=300)
    except Exception as e:
        print(f"  [matchups] MythGauntlet strength API unavailable: {e}")
        raise HTTPException(503, "MythGauntlet strength API isn't reachable on :8020 -- start "
                                 "Myth Forge via manage.bat or run 'mythgauntlet serve'.")
    if resp.status_code in (400, 422):
        raise HTTPException(resp.status_code, resp.json().get("detail", "matchups failed"))
    if resp.status_code != 200:
        raise HTTPException(502, f"strength API returned HTTP {resp.status_code}")
    result = resp.json()
    entry = {"deck_hash": _decklist_hash(text), "result": result,
             "computed_at": _dt.now().isoformat(timespec="seconds")}
    try:
        p = state.RENDER_DIR / job_id / "deck.json"
        if p.exists():
            disk = json.loads(p.read_text(encoding="utf-8"))
            disk["matchups_cache"] = entry
            p.write_text(json.dumps(disk), encoding="utf-8")
        if job_id in _jobs:
            _jobs[job_id]["matchups_cache"] = entry
    except Exception as e:
        print(f"  [matchups] could not persist matchups_cache: {e}")
    return {"cached": False, **result, "computed_at": entry["computed_at"]}
