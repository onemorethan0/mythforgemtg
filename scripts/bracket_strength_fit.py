"""Fit the bracket strength model (ratings/strength_model.py) to player-labelled decks.

    python scripts/bracket_strength_fit.py --collect          # sweep labelled decks -> cache
    python scripts/bracket_strength_fit.py --refresh-rules    # labels + rules changed, decks did not
    python scripts/bracket_strength_fit.py                    # CV report from the cache
    python scripts/bracket_strength_fit.py --bake             # fit on all rows, write the block
    python scripts/bracket_strength_fit.py --check            # exit 1 if the baked model drifted

COLLECT runs the live pipeline -- `analyze_deck` with the FULL compiled semantics store,
resilience on, and the real Commander Spellbook combo lookup (cached by decklist hash) -- so
the model is fitted on exactly the numbers the engine produces at runtime. Each row keeps the
model's input features, the player label, and the deck's floor (`estimate_bracket`: the official
card rules, then the combo / go-off expectations), so the CV report scores the live rule.

REFRESH-RULES re-reads what a rules change moves -- the label in the deck file, the Game Changer
count, the floor -- and keeps every simulated number, then simulates only labelled decks the
cache lacks. A label or card-list change does not need the full sweep.

FIT is ridge regression of the label on the standardised features (closed form, numpy only),
then four cut points chosen on the training fold by coordinate ascent to maximise BALANCED
recall (mean per-bracket recall), so a small class is not swallowed by its neighbours. CV is
stratified 5-fold. The label is the builder's own Archidekt bracket: self-reported consensus, not
ground truth (see scripts/bracket_accuracy.py).

READ BRACKET 4 WITH CARE. No player has labelled a deck under the 2026-12-14 ladder yet: a 4 here
is an old 3 whose cards are only legal from 4 up (`label_audit.translate`), so the floor finds
every one of them and Bracket 4 recall is true by construction. Refit when players have relabelled.

NOT CI-SAFE: needs the card store, the compiled CCM store and (first run) network for
Spellbook. ~25 min with 12 workers.
"""

from __future__ import annotations

import argparse
import json
import pprint
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "src", ROOT / "scripts"):
    sys.path.insert(0, str(p))

from mythgauntlet.ratings import strength_model  # noqa: E402

CACHE = ROOT / ".cache" / "bracket_strength_rows.jsonl"
TARGET = ROOT / "src" / "mythgauntlet" / "ratings" / "strength_model.py"
_BLOCK = re.compile(r"(# === BEGIN GENERATED: STRENGTH_MODEL ===\n)(.*?)(# === END GENERATED: STRENGTH_MODEL ===)", re.S)
RUNS = 120
RIDGE_ALPHA = 5.0
FEATURES = strength_model.FEATURES

_DB = _STORE = None


def _init() -> None:
    global _DB, _STORE
    from mythgauntlet.data.scryfall import load_card_db
    from mythgauntlet.semantics.store import load_store
    _DB = load_card_db()
    _STORE = load_store()


def _row(item: tuple[str, int]) -> dict | None:
    from bracket_accuracy import real_combo_lookup
    from mythgauntlet.model.deck import Deck, resolve
    from mythgauntlet.ratings import manabase
    from mythgauntlet.ratings.analysis import analyze_deck
    from mythgauntlet.sim.tier0 import DEFAULT_ANALYZE_TURNS, SimConfig
    path, label = Path(item[0]), item[1]
    try:
        resolved = resolve(Deck.parse_text(path.read_text(encoding="utf-8")), _DB)
        if resolved.card_count < 90 or not resolved.commanders:
            return None
        combo_report, failed = real_combo_lookup(resolved, path.name)
        cfg = SimConfig(turns=DEFAULT_ANALYZE_TURNS, runs=RUNS, seed=42)
        a = analyze_deck(resolved, cfg, _STORE, combo_report=combo_report,
                         combos_checked=combo_report is not None, run_resilience=True)
        r = a.report
        feats = strength_model.features(
            cards=resolved.cards, commanders=resolved.commanders, horizon=cfg.turns,
            consistency=r.consistency_score, kill_rate=r.goldfish_kill_rate,
            avg_kill_turn=r.avg_kill_turn, avg_commander_turn=r.avg_commander_turn,
            resilience=a.resilience.resilience_score if a.resilience else None,
            interaction=a.interaction.score, ceiling=a.ceiling.score, pod=a.pod.score,
            manabase=manabase.analyze(resolved.cards, resolved.commanders).consistency,
        )
        return {"deck": path.name, "label": label, "features": feats,
                "floor": a.bracket.floor, "rules_floor": a.bracket.rules_floor,
                "go_off": a.go_off.goes_off,
                "combos_checked": combo_report is not None and not failed}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{path.name}: {exc}"}


def collect(workers: int) -> None:
    from bracket_accuracy import labelled_decks
    items = [(str(p), lab) for p, lab in labelled_decks()]
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with ProcessPoolExecutor(max_workers=workers, initializer=_init) as ex, \
            CACHE.open("w", encoding="utf-8") as fh:
        for row in ex.map(_row, items, chunksize=4):
            n += 1
            if row is None:
                continue
            if "error" in row:
                print("FAILED", row["error"], flush=True)
                continue
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            if n % 50 == 0:
                print(f"{n}/{len(items)}", flush=True)
    print(f"collected -> {CACHE}")


def refresh_rules(workers: int) -> None:
    from bracket_accuracy import labelled_decks, real_combo_lookup
    from mythgauntlet.data.label_audit import facts_of
    from mythgauntlet.data.spellbook import winning_combos
    from mythgauntlet.model.deck import Deck, resolve
    from mythgauntlet.ratings.bracket import expected_floor
    from mythgauntlet.bracket_rules import rules_floor
    _init()
    cached = {r["deck"]: r for r in load_rows()}
    rows, missing = [], []
    for path, label in labelled_decks():
        row = cached.get(path.name)
        if row is None:
            missing.append((str(path), label))
            continue
        resolved = resolve(Deck.parse_text(path.read_text(encoding="utf-8")), _DB)
        report, _failed = real_combo_lookup(resolved, path.name, any_age=True)
        facts = facts_of(resolved, report)
        official = rules_floor(facts)
        combos = len(winning_combos(report)) if report is not None else 0
        row["label"], row["rules_floor"] = label, official
        row["features"]["gc"] = float(len(facts.game_changers))
        row["floor"] = max(official, expected_floor(
            combos + len(facts.two_card_combos or ()), row["go_off"], row["features"]["avg_kill_turn"]))
        rows.append(row)
    if missing:
        print(f"simulating {len(missing)} labelled decks the cache lacks", flush=True)
        with ProcessPoolExecutor(max_workers=workers, initializer=_init) as ex:
            for new in ex.map(_row, missing):
                if new and "error" in new:
                    print("FAILED", new["error"], flush=True)
                elif new:
                    rows.append(new)
    CACHE.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    print(f"{len(rows)} rows -> {CACHE}")


def load_rows() -> list[dict]:
    return [json.loads(line) for line in CACHE.read_text(encoding="utf-8").splitlines() if line]


def _matrix(rows: list[dict], means=None, scales=None) -> tuple[np.ndarray, dict, dict]:
    raw = np.array([[np.nan if r["features"].get(f) is None else r["features"][f]
                     for f in FEATURES] for r in rows], dtype=float)
    if means is None:
        means = {f: float(np.nanmean(raw[:, i])) for i, f in enumerate(FEATURES)}
        scales = {f: float(np.nanstd(raw[:, i]) or 1.0) for i, f in enumerate(FEATURES)}
    z = np.array([[0.0 if np.isnan(v) else (v - means[f]) / scales[f]
                   for v, f in zip(row, FEATURES)] for row in raw])
    return z, means, scales


def _place(rows: list[dict], scores: np.ndarray, cuts: list[float]) -> np.ndarray:
    """The live rule: max(floor, cut bracket)."""
    return np.maximum([r["floor"] for r in rows], 1 + np.searchsorted(cuts, scores, side="right"))


def _rules_only(rows: list[dict]) -> np.ndarray:
    """The baseline strength must beat: the floor, and the mana base for 1 vs 2."""
    from mythgauntlet.ratings.bracket import _place_by_rules
    return np.array([_place_by_rules(r["floor"], r["features"]["manabase"], []) for r in rows])


def _ridge(z: np.ndarray, y: np.ndarray, keep: list[int]) -> np.ndarray:
    """Ridge on the kept columns; dropped columns get weight 0. beta[0] is the intercept."""
    X = np.hstack([np.ones((len(z), 1)), z[:, keep]])
    reg = RIDGE_ALPHA * np.eye(X.shape[1])
    reg[0, 0] = 0.0
    b = np.linalg.solve(X.T @ X + reg, X.T @ y)
    beta = np.zeros(len(FEATURES) + 1)
    beta[0] = b[0]
    beta[[k + 1 for k in keep]] = b[1:]
    return beta


def fit(rows: list[dict]) -> dict:
    z, means, scales = _matrix(rows)
    y = np.array([r["label"] for r in rows], dtype=float)
    # SIGN-CONSTRAINED: a signal may only push the bracket the way Magic says it does
    # (strength_model.SIGNS). The free fit gave kill rate, kill speed and resilience small
    # NEGATIVE weights (collinear signals traded against each other), which the reasons line
    # would have printed as "a faster deck lowers the bracket" -- a near-miss is a defect.
    # The weakest wrong-signed feature is dropped and the rest refitted until none remain;
    # measured cost ~0.5 pt of CV exact accuracy, with every casual bracket's recall still at
    # or above the gate-banded estimator's.
    keep = list(range(len(FEATURES)))
    while True:
        beta = _ridge(z, y, keep)
        wrong = [i for i in keep if beta[i + 1] * strength_model.SIGNS[FEATURES[i]] < 0]
        if not wrong:
            break
        keep.remove(min(wrong, key=lambda i: abs(beta[i + 1])))
    X = np.hstack([np.ones((len(z), 1)), z])
    scores = X @ beta
    cuts = [1.5, 2.5, 3.5, 4.5]
    grid = np.quantile(scores, np.linspace(0.01, 0.99, 80))
    for _ in range(4):
        for i in range(4):
            lo = cuts[i - 1] if i else -np.inf
            hi = cuts[i + 1] if i < 3 else np.inf
            best, bv = cuts[i], -1.0
            for c in grid:
                if lo < c < hi:
                    trial = cuts[:i] + [float(c)] + cuts[i + 1:]
                    p = _place(rows, scores, trial)
                    # BALANCED recall: plain accuracy let the big classes swallow B1
                    v = float(np.mean([(p[y == b] == b).mean() for b in range(1, 6)]))
                    if v > bv:
                        best, bv = float(c), v
            cuts[i] = best
    return {"means": means, "scales": scales, "intercept": float(beta[0]),
            "weights": {f: float(w) for f, w in zip(FEATURES, beta[1:])}, "cuts": cuts}


def _score(rows: list[dict], m: dict) -> np.ndarray:
    z, _, _ = _matrix(rows, m["means"], m["scales"])
    return m["intercept"] + z @ np.array([m["weights"][f] for f in FEATURES])


def summarize(y: np.ndarray, pred: np.ndarray) -> dict:
    cas = y <= 3
    return {
        "exact": float((pred == y).mean()), "within_one": float((abs(pred - y) <= 1).mean()),
        "casual_exact": float((pred[cas] == y[cas]).mean()), "bias": float((pred - y).mean()),
        "recall": {int(b): float((pred[y == b] == b).mean()) for b in range(1, 6)},
    }


def cross_validate(rows: list[dict], k: int = 5) -> dict:
    y = np.array([r["label"] for r in rows])
    rng = np.random.default_rng(0)
    fold = np.zeros(len(rows), dtype=int)
    for b in range(1, 6):  # stratified
        idx = np.where(y == b)[0]
        rng.shuffle(idx)
        fold[idx] = np.arange(len(idx)) % k
    pred = np.zeros(len(rows), dtype=int)
    for f in range(k):
        tr = [r for r, g in zip(rows, fold) if g != f]
        te_idx = np.where(fold == f)[0]
        te = [rows[i] for i in te_idx]
        m = fit(tr)
        pred[te_idx] = _place(te, _score(te, m), m["cuts"])
    return summarize(y, pred)


def _fmt(s: dict) -> str:
    return (f"exact {s['exact']:.1%}, within-one {s['within_one']:.1%}, B1-3 exact "
            f"{s['casual_exact']:.1%}, bias {s['bias']:+.2f}, recall "
            + " ".join(f"B{b} {v:.0%}" for b, v in s["recall"].items()))


def bake(rows: list[dict]) -> None:
    m = fit(rows)
    cv = cross_validate(rows)
    y = np.array([r["label"] for r in rows])
    baseline = summarize(y, _rules_only(rows))
    note = (f"fitted {time.strftime('%Y-%m-%d')} on {len(rows)} player-labelled decks (full CCM "
            f"store, real Spellbook combos, runs={RUNS}). 5-fold CV of the live rule: "
            f"{_fmt(cv)}. Floors alone on the same decks: {_fmt(baseline)}. Labels are the old ladder "
            "translated to 2026-12-14's; Bracket 4 recall is true by construction (see the script).")
    r4 = lambda d: {k: round(v, 4) for k, v in d.items()}
    body = (
        "# Generated by scripts/bracket_strength_fit.py. Do not edit by hand; re-run with --bake.\n"
        f"MEANS: dict[str, float] = {pprint.pformat(r4(m['means']), width=96, sort_dicts=False)}\n"
        f"SCALES: dict[str, float] = {pprint.pformat(r4(m['scales']), width=96, sort_dicts=False)}\n"
        f"WEIGHTS: dict[str, float] = {pprint.pformat(r4(m['weights']), width=96, sort_dicts=False)}\n"
        f"INTERCEPT = {m['intercept']:.4f}\n"
        f"CUTS: tuple[float, ...] = {tuple(round(c, 4) for c in m['cuts'])!r}\n"
        f"MODEL_NOTE = {note!r}\n"
    )
    src = TARGET.read_text(encoding="utf-8")
    new, n = _BLOCK.subn(lambda mm: mm.group(1) + body + mm.group(3), src)
    if n != 1:
        sys.exit("generated block not found")
    TARGET.write_text(new, encoding="utf-8")
    print(note)


def check(rows: list[dict]) -> int:
    m = fit(rows)
    drift = [f for f in FEATURES if abs(m["weights"][f] - strength_model.WEIGHTS.get(f, 99)) > 0.02]
    drift += [f"cut{i}" for i, (a, b) in enumerate(zip(m["cuts"], strength_model.CUTS)) if abs(a - b) > 0.05]
    if drift:
        print("DRIFT:", drift)
        return 1
    print("strength model is current")
    return 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--collect", action="store_true")
    ap.add_argument("--refresh-rules", action="store_true")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--bake", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if args.collect:
        collect(args.workers)
    if args.refresh_rules:
        refresh_rules(args.workers)
    rows = load_rows()
    if args.check:
        return check(rows)
    if args.bake:
        bake(rows)
        return 0
    y = np.array([r["label"] for r in rows])
    print(f"{len(rows)} rows")
    print("floors alone:      ", _fmt(summarize(y, _rules_only(rows))))
    print("strength model, CV:", _fmt(cross_validate(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
