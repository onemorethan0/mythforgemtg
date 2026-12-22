"""Scryfall bulk data: download -> slim local store -> CardDb (docs/DATA_SOURCES.md).

We use the `oracle_cards` bulk file (one printing per unique card, ~35k records) — unlike
MythScanner we don't need every printing. The raw download is slimmed to simulation-relevant
fields and deleted; everything afterwards is offline.
"""

from __future__ import annotations

import datetime
import gzip
import json
import time
from collections.abc import Iterable
from pathlib import Path

import requests

from mythgauntlet import __version__, bracket_rules
from mythgauntlet.config import data_dir
from mythgauntlet.model.card import Card, normalize_name

BULK_INDEX_URL = "https://api.scryfall.com/bulk-data"
HEADERS = {
    "User-Agent": f"MythGauntlet/{__version__} (github.com/onemorethan0/mythgauntlet)",
    "Accept": "application/json",
}
SKIP_LAYOUTS = {
    "token", "double_faced_token", "emblem", "art_series",
    "vanguard", "scheme", "planar", "augment", "host",
    # Jumpstart-style booster THEME LABELS ("Thunderbolts", oracle_text "(Theme color:
    # {B})") — not a playable card at all. Found live 2026-09-16: 291 of these share the
    # slim store's flat name->Card dict with real cards on name collision, and
    # `CardDb.__init__`'s `setdefault` means whichever entry loads FIRST wins — for at
    # least 8 real cards (Savage Lands, Inferno, Spider-Verse, Pym Particles, Bounty
    # Hunter, Agents of S.H.I.E.L.D., Drowned, Heroes for Hire, Blink, Grave Robbers)
    # this silently shadowed the genuine card with the unplayable label ("type_line":
    # "Card", "commander_legal": false) depending on bulk-file order — Savage Lands'
    # compile then failed a lint comparing its declared "land" type against the label's
    # own type_line, "Card". Needs a `fetch-data` refresh to take effect; this is a
    # build-time filter, not a stored-field addition, so no schema version bump.
    "front_card",
}
SLIM_FILENAME = "cards_slim.json"
# v2: adds game_changer (Scryfall's WotC Game Changers flag)
# v3: adds commander_legal, so the advisor can stop recommending BANNED cards. A mismatch
#     is a loud, actionable error (see load_card_db) rather than a missing field that would
#     make the ban filter silently inert — the bulk refetches weekly anyway.
# v4: adds keywords (Flying, Trample, Deathtouch, ...), lowercased. Combat resolution read
#     none of this before (docs/PLAN_FIDELITY.md Phase B) — measured 2026-09-10, 39.5% of
#     all creature cards in the store carry at least one. Same "hard error, not a silent
#     gap" reasoning as v3: an old store without this field must not let a keyword check
#     read as "no keywords" for every card, it must refuse to load until refetched.
SLIM_SCHEMA = 4


def slim_path() -> Path:
    return data_dir() / SLIM_FILENAME


def _face_fields(raw: dict) -> dict:
    """Front-face fields for layouts where the top level lacks them (transform, MDFC...)."""
    faces = raw.get("card_faces") or []
    if faces and "oracle_text" not in raw:
        return faces[0]
    return raw


# Layouts where the printed object is genuinely TWO DIFFERENT faces/permanents, not one
# object split across zones — Scryfall's `keywords` array is TOP-LEVEL ONLY and aggregates
# across every face (verified live: Delver of Secrets // Insectile Aberration reports
# `["Flying", "Transform"]`, but Flying belongs to the BACK face; the front face this Card
# represents has no keywords of its own). Crediting the front face with a back-face-only
# keyword would be a fabrication, not an under-count — Delver isn't a flier until it
# transforms, which this engine does not model at all. `adventure`/`split`/`prototype`/
# `leveler` etc. are NOT in this set: those are one physical object (a creature that can
# also be cast as a spell, or has alternate stats/levels), so a printed keyword genuinely
# belongs to it. Measured 2026-09-10: 343 of 19,199 creature cards (1.8%) sit on a risky
# layout — small, so an honest omission here costs little and fabricating would cost more.
_FACE_AMBIGUOUS_KEYWORD_LAYOUTS = frozenset({"transform", "modal_dfc", "meld", "flip"})


def _slim(raw: dict) -> dict | None:
    if raw.get("layout") in SKIP_LAYOUTS:
        return None
    face = _face_fields(raw)
    layout = raw.get("layout", "normal")
    keywords = (
        [] if layout in _FACE_AMBIGUOUS_KEYWORD_LAYOUTS
        else [str(k).casefold() for k in (raw.get("keywords") or [])]
    )
    return {
        "name": raw.get("name", ""),
        "mana_cost": face.get("mana_cost", raw.get("mana_cost", "")),
        "type_line": face.get("type_line", raw.get("type_line", "")),
        "oracle_text": face.get("oracle_text", ""),
        "colors": face.get("colors", raw.get("colors", [])),
        "color_identity": raw.get("color_identity", []),
        "produced_mana": raw.get("produced_mana", face.get("produced_mana", [])),
        "power": face.get("power"),
        "toughness": face.get("toughness"),
        # Starting loyalty of a planeswalker's front face ("3", "5", or "X"/"*" strings).
        # Additive: an older slim store simply lacks it (readers use .get), and the
        # weekly refetch fills it in.
        "loyalty": face.get("loyalty"),
        "edhrec_rank": raw.get("edhrec_rank"),
        "game_changer": bool(raw.get("game_changer", False)),
        # Scryfall's legalities.commander is one of legal/not_legal/restricted/banned.
        # Only "legal" is playable: "banned" is the ban list, and "not_legal" covers cards
        # that were never in the format at all (acorn/Un-cards, Conspiracy, playtest cards).
        "commander_legal": (raw.get("legalities") or {}).get("commander") == "legal",
        "layout": layout,
        "oracle_id": raw.get("oracle_id", ""),
        "keywords": keywords,
    }


MAX_AGE_DAYS = 7  # refetch the bulk once a week; Scryfall ships new sets faster than that


def _read_bulk(path: Path, jsonl: bool) -> Iterable[dict]:
    """Stream card records out of a bulk download.

    JSONL arrives gzipped and is read a line at a time — the uncompressed payload is
    ~450 MB, so materializing it (as the old json.load of the array did) is wasteful.
    """
    if not jsonl:
        with open(path, encoding="utf-8") as fh:
            yield from json.load(fh)
        return
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def bulk_age_days() -> float | None:
    """Age of the local slim store in days, or None if there isn't one."""
    out = slim_path()
    if not out.exists():
        return None
    return (time.time() - out.stat().st_mtime) / 86400


def fetch_bulk(force: bool = False, max_age_days: float | None = MAX_AGE_DAYS) -> Path:
    """Download + slim the oracle_cards bulk file. Returns the slim store path.

    Refetches when the local store is missing, older than `max_age_days`, or `force`.
    Pass `max_age_days=None` to accept any existing store (offline / test use).

    The age check is the whole point. This used to return early on mere existence, so
    the nightly `fetch-data` phase — added specifically to stop the card universe going
    stale — was a no-op from the moment the file first appeared. It sat frozen at
    2026-07-05 for 26 days: cards printed after that date didn't exist, five corpus
    decks dropped out of every gauntlet because their COMMANDER was unresolvable, and
    the compile pool looked "exhausted" when it was simply frozen.
    """
    out = slim_path()
    if out.exists() and not force:
        age = bulk_age_days()
        if max_age_days is None or (age is not None and age <= max_age_days):
            return out

    resp = requests.get(BULK_INDEX_URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    index = resp.json()
    entry = next(
        (d for d in index.get("data", []) if d.get("type") == "oracle_cards"), None
    )
    # Scryfall moved the bulk payload to gzipped JSON Lines and dropped `download_uri`
    # from the index (observed 2026-07-31; the last successful fetch was 2026-07-05).
    # Prefer JSONL, keep the plain-JSON path for older/mirrored indexes.
    if entry is None:
        raise RuntimeError(
            "Scryfall bulk-data index has no 'oracle_cards' entry "
            "(unexpected response or API change)."
        )
    uri = entry.get("jsonl_download_uri") or entry.get("download_uri")
    if not uri:
        raise RuntimeError(
            "Scryfall's 'oracle_cards' entry has neither jsonl_download_uri nor "
            f"download_uri (fields: {sorted(entry)}) — the bulk API changed again."
        )
    jsonl = uri.endswith((".jsonl", ".jsonl.gz"))

    raw_path = data_dir() / ("oracle_cards.jsonl.gz" if jsonl else "oracle_cards.json")
    part = raw_path.with_suffix(raw_path.suffix + ".part")
    with requests.get(uri, headers=HEADERS, stream=True, timeout=300) as resp:
        resp.raise_for_status()
        with open(part, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                fh.write(chunk)
    part.replace(raw_path)

    slimmed = [s for s in (_slim(r) for r in _read_bulk(raw_path, jsonl)) if s is not None]
    if not slimmed:
        raw_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Scryfall bulk download yielded 0 usable cards ({raw_path.name}) — "
            "refusing to overwrite the existing store."
        )
    tmp = out.with_suffix(".part")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"schema": SLIM_SCHEMA, "cards": slimmed}, fh, ensure_ascii=False)
    tmp.replace(out)
    raw_path.unlink()  # raw file is ~150 MB; the slim store is what we keep
    return out


def _card_from_slim(rec: dict) -> Card:
    return Card(
        name=rec.get("name", ""),
        mana_cost_str=rec.get("mana_cost") or "",
        type_line=rec.get("type_line") or "",
        oracle_text=rec.get("oracle_text") or "",
        colors=tuple(rec.get("colors") or ()),
        color_identity=tuple(rec.get("color_identity") or ()),
        produced_mana=tuple(rec.get("produced_mana") or ()),
        power=rec.get("power"),
        toughness=rec.get("toughness"),
        loyalty=rec.get("loyalty"),
        edhrec_rank=rec.get("edhrec_rank"),
        game_changer=bool(rec.get("game_changer", False)),
        commander_legal=bool(rec.get("commander_legal", True)),
        layout=rec.get("layout") or "normal",
        oracle_id=rec.get("oracle_id") or "",
        keywords=frozenset(rec.get("keywords") or ()),
    )


def _under_current_rules(rec: dict) -> dict:
    """A record from a store downloaded BEFORE the current bracket rules, corrected to them.

    Scryfall's flags are the authority once refreshed, but nothing refreshes this store except
    `fetch-data`: a month-old copy still calls Griselbrand banned and Mox Opal unlisted.
    """
    name = bracket_rules.front_name(rec.get("name", ""))
    return {**rec, "game_changer": name in bracket_rules.GAME_CHANGERS,
            "commander_legal": rec.get("commander_legal", True) or name in bracket_rules.UNBANNED}


class CardDb:
    """In-memory card index keyed by normalized name (front-face names aliased)."""

    def __init__(self, cards: Iterable[Card]) -> None:
        self._by_name: dict[str, Card] = {}
        for card in cards:
            self._by_name.setdefault(normalize_name(card.name), card)
            if " // " in card.name:
                self._by_name.setdefault(normalize_name(card.front_name), card)

    def get(self, name: str) -> Card | None:
        return self._by_name.get(normalize_name(name))

    def __contains__(self, name: str) -> bool:
        return self.get(name) is not None

    def __len__(self) -> int:
        return len({id(c) for c in self._by_name.values()})


_card_db_cache: tuple[str, float, CardDb] | None = None


def load_card_db(path: Path | None = None) -> CardDb:
    """Load the slim store. Raises FileNotFoundError with a hint if fetch-data hasn't run.

    Cached per-process by (path, mtime): a command that builds the CardDb twice, or a
    benchmark looping decks in one process, parses the ~34k-record store only once.
    """
    global _card_db_cache
    store = path or slim_path()
    if not store.exists():
        raise FileNotFoundError(
            f"Card store not found at {store}. Run `mythgauntlet fetch-data` first."
        )
    mtime = store.stat().st_mtime
    if _card_db_cache and _card_db_cache[0] == str(store) and _card_db_cache[1] == mtime:
        return _card_db_cache[2]

    with open(store, encoding="utf-8") as fh:
        payload = json.load(fh)
    if isinstance(payload, list):  # schema v1 (no game_changer flags)
        raise RuntimeError(
            "Card store is an old schema (missing Game Changers flags). "
            "Run `mythgauntlet fetch-data --force` to refresh."
        )
    if payload.get("schema") != SLIM_SCHEMA or "cards" not in payload:
        raise RuntimeError(
            f"Card store schema is {payload.get('schema')}, expected {SLIM_SCHEMA}. "
            "Run `mythgauntlet fetch-data --force` to refresh."
        )
    records = payload["cards"]
    if datetime.date.fromtimestamp(mtime) < datetime.date.fromisoformat(bracket_rules.RULES_DATE):
        records = [_under_current_rules(r) for r in records]
    db = CardDb(_card_from_slim(r) for r in records)
    _card_db_cache = (str(store), mtime, db)
    return db
