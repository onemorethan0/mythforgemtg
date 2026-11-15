"""Role coverage: what the builder planned per role, what each role step drafted, and what
the shared classifier sees in the finished list (B25, DEVELOPMENT_PLAN.md).

The build is open-loop (DECKBUILD_REVIEW F3): a "removal" slot is filled from a Scryfall
query, and nothing checked that the card it drew is removal. This module is the check.
It never changes a deck; it only reports.

Two judges, said plainly. The role steps draft from Scryfall `otag:` queries; the count
here is `collection_pool.classify`, the local reader strict mode and the bench use. They
disagree (classify counts protection only when it is GRANTED to another permanent, so a
counterspell drafted as protection reads as off-role). Until B26 makes them one judge, a
role is named short only from the classifier's count, and every drafted card the
classifier does not read in its role is listed by name so the disagreement can be checked
by hand instead of believed.

Shape of `stats["roles"]` (JSON):

    {"counts":  {role: n, ...},          # classifier, whole list, always present
     "planned": {role: n, ...},          # build-time plan; absent for imports
     "drafted": {role: [names], ...},    # cards each role step added; absent for imports
     "off_role": {role: [names], ...},   # drafted for the role, not read as it
     "read_as":  {name: [roles], ...},   # what each off-role card IS read as ([] = none)
     "short":   [{"role", "planned", "got"}, ...]}

Roles use collection_pool's names: ramp, draw, removal, wipe, protection, finisher.
"""
from __future__ import annotations

import collection_pool
import deck_quality

ROLES: tuple[str, ...] = collection_pool.ROLES

# deck_builder's slot names -> classifier role names (same map deck_builder._POOL_ROLE).
SLOT_TO_ROLE = {
    "ramp": "ramp", "card_draw": "draw", "removal": "removal",
    "board_wipe": "wipe", "protection": "protection", "finisher": "finisher",
}


def plan_record(plan: dict[str, int], picks: dict[str, list[str]]) -> dict:
    """The build-time half: planned counts and drafted names, keyed by classifier role.

    `plan` is deck_builder's slot plan (slot names); `picks` maps slot name -> names the
    role step added. Non-role slots (lands, theme, goodstuff) are dropped.
    """
    planned = {SLOT_TO_ROLE[k]: int(v) for k, v in (plan or {}).items() if k in SLOT_TO_ROLE}
    drafted = {SLOT_TO_ROLE[k]: list(v) for k, v in (picks or {}).items() if k in SLOT_TO_ROLE}
    return {"planned": planned, "drafted": drafted}


def _name(card: dict) -> str:
    return card.get("original_name") or card.get("name") or ""


def counts(deck: list[dict]) -> tuple[dict[str, int], dict[str, set[str]]]:
    """Classifier role counts over the nonland cards, and the roles read per card name.

    One per card entry, not per copy: role cards are singletons, and only basics carry a
    quantity (lands are skipped, as in scripts/builder_bench.py, so the two agree).
    """
    out = dict.fromkeys(ROLES, 0)
    per_card: dict[str, set[str]] = {}
    for card in deck:
        if deck_quality.is_land(card):
            continue
        roles = {r for r in collection_pool.classify(card) if r in out}
        per_card[_name(card).casefold()] = roles
        for r in roles:
            out[r] += 1
    return out, per_card


def report(deck: list[dict], record: dict | None = None) -> dict:
    """The `stats["roles"]` block. `record` is plan_record's output, or None for a list
    the builder did not make (an import): then only the counts are reported."""
    got, per_card = counts(deck)
    block: dict = {"counts": got}
    if not record or not record.get("planned"):
        return block
    planned = {r: int(n) for r, n in record["planned"].items() if r in got}
    drafted = {r: list(v) for r, v in (record.get("drafted") or {}).items() if r in got}
    off_role: dict[str, list[str]] = {}
    for role, names in drafted.items():
        # A drafted card that has since left the deck (a swap, an edit) is not reported:
        # the question is what the CURRENT list holds.
        miss = [n for n in names
                if n.casefold() in per_card and role not in per_card[n.casefold()]]
        if miss:
            off_role[role] = miss
    # What each off-role card IS read as: "Chandra's Ignition" drafted as removal reads as a
    # wipe, which is a different finding from Conjurer's Closet reading as nothing at all.
    read_as = {n: sorted(per_card.get(n.casefold(), ()))
               for names in off_role.values() for n in names}
    block.update({
        "planned": planned,
        "drafted": drafted,
        "off_role": off_role,
        "read_as": read_as,
        "short": [{"role": r, "planned": n, "got": got[r]}
                  for r, n in planned.items() if got[r] < n],
    })
    return block


def record_from_stats(stats: dict | None) -> dict | None:
    """The build-time record back out of a stored `stats["roles"]`, so recomputing stats
    after an edit keeps the plan (compute_stats cannot rederive it)."""
    roles = (stats or {}).get("roles") or {}
    if not roles.get("planned"):
        return None
    return {"planned": roles["planned"], "drafted": roles.get("drafted") or {}}


def log_lines(block: dict) -> list[str]:
    """Build-log lines: one per role, planned vs got, off-role names for the record."""
    if not block.get("planned"):
        return []
    lines = []
    for role, n in block["planned"].items():
        got = block["counts"].get(role, 0)
        flag = "  SHORT" if got < n else ""
        miss = block.get("off_role", {}).get(role) or []
        read_as = block.get("read_as") or {}
        named = [f"{n} ({'/'.join(read_as.get(n) or []) or 'no role'})" for n in miss]
        tail = f"   drafted but not read as {role}: {', '.join(named)}" if miss else ""
        lines.append(f"  [role {role:<10}] planned {n:>2}  counted {got:>2}{flag}{tail}")
    return lines
