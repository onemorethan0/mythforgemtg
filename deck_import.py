"""
Import an existing decklist from a URL (Moxfield, Archidekt, ManaBox) or pasted
text, and resolve it into the (commander, deck) card-dict shape the rest of the
build pipeline already consumes (themer → image_gen → renderer → exporter).

This lets a user RETHEME a deck they already own instead of generating a new
99-card list from a commander.

Design notes / concessions:
  • Card data comes from Scryfall via ScryfallClient.get_cards_collection (batch,
    cached) — a 100-card import is ~2 API calls cold and 0 once cached.
  • Resolved decks are cached to cache/imported_decks/ keyed by source+id (or a
    hash of pasted text), so re-importing the same deck costs zero network calls
    (pass force_refresh=True to re-pull).
  • Duplicate cards (basic lands especially) are aggregated into ONE entry with a
    "quantity" field. The pipeline themes/generates art once per unique card; the
    exporter replicates by quantity so every physical proxy is still produced.
  • Moxfield's API is Cloudflare/rate-limit guarded, so it is best-effort. The
    pasted-decklist path always works and covers ManaBox (export as text) and any
    other site.
  • Partner/companion commanders: the first commander is the deck's "face"; the
    rest are kept in `partners` and folded into the maindeck for theming/render.
  • ANY decklist is importable, not just Commander decks. When a deck has no
    commander zone (a 60-card constructed list, an un-tagged singleton, etc.) a
    display "face" is auto-elected from the maindeck (`_apply_auto_face`) — a
    legendary creature if present, else the splashiest card — and one copy is
    pulled into the face slot, so the rest of the pipeline (which expects a face
    card) works unchanged. The user can still override the face by name.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

import requests

from app_paths import app_path
from bracket import RULES_DATE, current_card, old_number_now

_CACHE_DIR = app_path("cache", "imported_decks")
_HTTP_HEADERS = {
    "User-Agent": "MythForgeDeckImporter/1.0 (personal MTG proxy tool)",
    "Accept": "application/json",
}
_HTTP_TIMEOUT = 20

# Basic land names never need a Scryfall round trip to identify as "duplicatable".
_BASICS = {"plains", "island", "swamp", "mountain", "forest", "wastes",
           "snow-covered plains", "snow-covered island", "snow-covered swamp",
           "snow-covered mountain", "snow-covered forest"}


class DeckImportError(Exception):
    """Raised when a deck URL can't be fetched/parsed. Message is user-facing."""


@dataclass
class RawDeck:
    """Source-agnostic intermediate: just names + quantities + which are commanders."""
    name: str
    source: str
    commander_names: list[str]
    card_entries: list[tuple[str, int]]   # (name, quantity), maindeck only
    # Names in the decklist's FIRST paragraph, set only when nothing tagged a
    # commander and the shape encodes one positionally (Moxfield's plain text export
    # writes the commander(s), a blank line, then the maindeck). A hint, not a claim:
    # `_resolve` promotes these only if Scryfall says they're legendary — otherwise
    # they stay ordinary maindeck cards. See _promote_leading_commander.
    leading_names: list[str] = field(default_factory=list)
    # name_lower -> {"id": scryfall_id} | {"set":..., "collector_number":...} | {"set":...}
    # — the EXACT printing the source deck names, when it names one. Populated from
    # Moxfield's card.scryfall_id, Archidekt's card.uid (both verified live to be real
    # Scryfall printing UUIDs — Scryfall's /cards/<id> resolves each straight back to the
    # same set+collector_number), or a pasted line's "(SET) 123" / "[SET] 123" tail.
    # `_resolve` uses it to overlay the exact printing's art/set/rarity/price onto the
    # card `get_cards_collection` resolved by name — see scryfall_client.get_printing_overrides.
    printings: dict[str, dict] = field(default_factory=dict)
    # The bracket the deck's OWN builder gave it, when the source says so: Archidekt's
    # `edhBracket`, or a `# bracket: N` header line in pasted text (our corpus format).
    # Only a prefill for the UI's "your bracket" picker -- never an input to the measurement.
    stated_bracket: Optional[int] = None


@dataclass
class ImportedDeck:
    name: str
    source: str
    commander: Optional[dict]             # scryfall card dict (the "face")
    deck: list[dict]                      # unique maindeck cards, each with "quantity"
    partners: list[dict] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    auto_face: bool = False               # commander was auto-elected (no commander zone)
    stated_bracket: Optional[int] = None  # the builder's own bracket, if the source has one

    def total_cards(self) -> int:
        return (1 if self.commander else 0) + len(self.partners) + \
            sum(c.get("quantity", 1) for c in self.deck)

    def to_json(self) -> dict:
        return {
            "name": self.name, "source": self.source,
            "commander": self.commander, "partners": self.partners,
            "deck": self.deck, "unresolved": self.unresolved,
            "auto_face": self.auto_face,
            "stated_bracket": self.stated_bracket,
            "bracket_rules": RULES_DATE,
        }

    @classmethod
    def from_json(cls, d: dict) -> "ImportedDeck":
        """The cache never expires, so an entry can predate the current bracket rules: its bracket
        moves to today's ladder and its cards get today's Game Changer / ban status."""
        stated = _bracket_or_none(d.get("stated_bracket"))
        if stated and not d.get("bracket_rules"):
            stated = old_number_now(stated)
        commander = d.get("commander")
        return cls(name=d.get("name", ""), source=d.get("source", ""),
                   commander=current_card(commander) if commander else commander,
                   deck=[current_card(c) for c in d.get("deck", [])],
                   partners=[current_card(c) for c in d.get("partners", [])],
                   unresolved=d.get("unresolved", []),
                   auto_face=bool(d.get("auto_face", False)), stated_bracket=stated)


# ── Source detection ───────────────────────────────────────────────────────────

def detect_source(text: str) -> str:
    """Return 'moxfield' | 'archidekt' | 'manabox' | 'text'."""
    t = (text or "").strip()
    if t.lower().startswith(("http://", "https://")):
        host = (urlparse(t).hostname or "").lower()
        if "moxfield" in host:
            return "moxfield"
        if "archidekt" in host:
            return "archidekt"
        if "manabox" in host:
            return "manabox"
        raise DeckImportError(
            f"Unsupported deck site: {host or t}. Supported: Moxfield, Archidekt. "
            "For any other site (incl. ManaBox), paste the decklist text instead."
        )
    return "text"


# ── Site fetchers → RawDeck ─────────────────────────────────────────────────────

def _http_json(url: str) -> dict:
    try:
        resp = requests.get(url, headers=_HTTP_HEADERS, timeout=_HTTP_TIMEOUT)
    except requests.RequestException as e:
        raise DeckImportError(f"Could not reach {url}: {e}")
    if resp.status_code == 404:
        raise DeckImportError("Deck not found (404). Is the deck public, and the URL correct?")
    if resp.status_code in (401, 403):
        raise DeckImportError(
            "The deck site refused the request (it may be private or blocking "
            "automated access). Make the deck public, or paste its decklist text instead."
        )
    if resp.status_code != 200:
        raise DeckImportError(f"Deck site returned HTTP {resp.status_code}.")
    try:
        return resp.json()
    except ValueError:
        raise DeckImportError("Deck site did not return valid JSON.")


def _fetch_moxfield(url: str) -> RawDeck:
    # publicId is the last non-empty path segment of /decks/<publicId>
    parts = [p for p in urlparse(url).path.split("/") if p]
    public_id = parts[-1] if parts else ""
    if not public_id:
        raise DeckImportError("Could not read the Moxfield deck id from that URL.")
    data = _http_json(f"https://api2.moxfield.com/v2/decks/all/{public_id}")
    printings: dict[str, dict] = {}

    def _entries(board) -> list[tuple[str, int]]:
        # v2 boards are dicts: {cardName: {quantity, card:{name}}}
        out = []
        if isinstance(board, dict):
            for entry in board.values():
                card = entry.get("card") or {}
                name = card.get("name") or entry.get("name")
                if name:
                    out.append((name, int(entry.get("quantity", 1) or 1)))
                    # `card.scryfall_id` is Moxfield's own copy of the Scryfall printing
                    # UUID for exactly this printing — verified live (fetching it back
                    # from Scryfall returns the same set+collector_number Moxfield shows).
                    # Recording it is what lets a recalled import show the printing the
                    # user actually has instead of Scryfall's default art for the name.
                    sf_id = card.get("scryfall_id")
                    if sf_id:
                        printings[name.strip().lower()] = {"id": sf_id}
        return out

    commander_names = [n for n, _ in _entries(data.get("commanders"))]
    commander_names += [n for n, _ in _entries(data.get("companions"))]
    card_entries = _entries(data.get("mainboard"))
    return RawDeck(name=data.get("name", "Imported deck"), source="moxfield",
                   commander_names=commander_names, card_entries=card_entries,
                   printings=printings)


def _fetch_archidekt(url: str) -> RawDeck:
    m = re.search(r"/decks/(\d+)", urlparse(url).path)
    if not m:
        raise DeckImportError("Could not read the Archidekt deck id from that URL.")
    deck_id = m.group(1)
    return _parse_archidekt(_http_json(f"https://archidekt.com/api/decks/{deck_id}/"))


def _parse_archidekt(data: dict) -> RawDeck:
    """Archidekt API payload → RawDeck. Pure, so it can be tested without network."""
    # Archidekt decks carry their OWN answer to "is this category in the deck?" —
    # a deck-level `categories` list where each entry has `includedInDeck`. Judging
    # by category NAME instead got it wrong in both directions: a user category
    # marked not-in-deck ("Cuts", "Considering", "Sideboard ideas") was imported as
    # real cards, and a category literally named "Sideboard" that the user had
    # INCLUDED was thrown away. Measured over 40 real corpus decks: the two rules
    # disagree on 7 of them. Worst case (deck 11428593) the name rule imported a
    # 166-card "deck" — 66 cards the user had filed under "cut", "Too sauced",
    # "Other maybeboard stuff" and four more excluded piles; deck 11796422 goes the
    # other way, with 2 real cards in a category named "Sideboard" that the user had
    # includedInDeck=true. Most divergent decks land exactly on 100 under this rule.
    excluded = {str(c.get("name", "")).lower()
                for c in (data.get("categories") or [])
                if isinstance(c, dict) and c.get("includedInDeck") is False}
    # Fallback for responses with no category metadata at all: the old name test.
    _DEFAULT_EXCLUDED = {"maybeboard", "sideboard"}
    known = {str(c.get("name", "")).lower()
             for c in (data.get("categories") or []) if isinstance(c, dict)}

    commander_names: list[str] = []
    card_entries: list[tuple[str, int]] = []
    printings: dict[str, dict] = {}
    for c in data.get("cards", []):
        qty = int(c.get("quantity", 1) or 1)
        cats = [str(x) for x in (c.get("categories") or [])]
        card_obj = c.get("card") or {}
        name = ((card_obj.get("oracleCard") or {}).get("name") or card_obj.get("name"))
        if not name:
            continue
        low = [x.lower() for x in cats]
        if any(k in excluded or (k not in known and k in _DEFAULT_EXCLUDED) for k in low):
            continue
        # `card.uid` is Archidekt's own copy of the Scryfall printing UUID for exactly
        # this printing — verified live the same way as Moxfield's `scryfall_id` above.
        uid = card_obj.get("uid")
        if uid:
            printings[name.strip().lower()] = {"id": uid}
        if "commander" in low:
            commander_names.append(name)
        else:
            card_entries.append((name, qty))
    stated = _bracket_or_none(data.get("edhBracket"))
    if stated and str(data.get("updatedAt") or RULES_DATE)[:10] < RULES_DATE:
        stated = old_number_now(stated)      # last touched under the old ladder
    return RawDeck(name=data.get("name", "Imported deck"), source="archidekt",
                   commander_names=commander_names, card_entries=card_entries,
                   printings=printings, stated_bracket=stated)


def _fetch_manabox(url: str) -> RawDeck:
    # ManaBox is a mobile app with no documented public web-deck API. Share links
    # open the app, not a JSON endpoint. The reliable path is exporting the list
    # from the app and pasting it — direct the user there.
    raise DeckImportError(
        "ManaBox doesn't expose a public web API for deck links. In the ManaBox "
        "app, open your deck → Share/Export → copy as text, then paste the "
        "decklist here instead of the link."
    )


# ── Pasted decklist text → RawDeck ──────────────────────────────────────────────

# "1 Sol Ring", "1x Sol Ring", "1 Sol Ring (C21) 263", "1 Sol Ring *CMDR*"
_QTY_RE = re.compile(r"^\s*(?P<qty>\d+)\s*[xX]?\s+(?P<rest>\S.*)$")

# Trailing metadata a decklist line can carry AFTER the card name. Every real
# export appends some combination of these, and a single mega-regex could not
# cover them all — so they're peeled off one at a time, right to left, until the
# remainder is just the name:
#   "(C21) 263"        set code + collector number  (Moxfield / MTGA / Archidekt)
#   "[Ramp{noPrice}]"  Archidekt category tag       ("[Commander{top}]" names the commander!)
#   "[M11] 149"        bracketed set + number       (MTGO / Deckbox style)
#   "*CMDR* *F*"       Moxfield flags
#   "#263"             bare collector-number comment
# Before this, the lazy name group swallowed the whole tail, so
# "1x Sol Ring (c21) 263 [Ramp{noPrice}]" resolved as a card literally named
# "Sol Ring (c21) 263 [Ramp{noPrice}]" — i.e. it silently vanished from the
# user's deck into `unresolved`. Archidekt's own text export takes that path, and
# its "[Commander{top}]" tag was lost with it, so the commander was dropped too
# and _apply_auto_face then elected some other card into the face slot.
_TRAIL_FLAG  = re.compile(r"\s*\*(?P<tag>[^*]*)\*\s*$")
_TRAIL_BRACK = re.compile(r"\s*\[(?P<tag>[^\[\]]*)\]\s*$")
# The trailing collector-number group (`cn`) is captured, not just consumed — it's
# what lets a pasted decklist name its EXACT printing (see RawDeck.printings above).
_TRAIL_SET   = re.compile(r"\s*\((?P<tag>[A-Za-z0-9]{2,6})\)(?:\s+(?P<cn>[A-Za-z0-9★*\-]{1,8}))?\s*$")
_TRAIL_HASH  = re.compile(r"\s+#\S*\s*$")
# "[M11] 149" — a bracketed set followed by its collector number, matched as ONE
# unit. It has to be one pattern: a general "strip a bare trailing number" rule
# looks identical to the end of a card that is genuinely NAMED with a number, and
# stripping it truncated five real cards in the corpus — Pip-Boy 3000, Black Waltz
# No. 3, Avalanche of Sector 7, Behemoth of Vault 0, Michelangelo, Weirdness to 11.
# The number is only metadata when a printing token is sitting right in front of it.
_TRAIL_BRACK_CN = re.compile(r"\s*\[(?P<tag>[^\[\]]*)\]\s+(?P<cn>\d{1,5}[a-z★]?)\s*$")
# "SB: 1 Sol Ring" — Apprentice/MWS sideboard prefix.
_SB_PREFIX   = re.compile(r"^\s*SB:\s*", re.I)


def _strip_line_metadata(rest: str) -> tuple[str, list[str], Optional[dict]]:
    """Peel trailing printing/category metadata off a decklist line.

    Returns ``(card_name, tags, printing)`` where tags are the lower-cased contents
    of any ``*flag*`` / ``[category]`` groups found — the caller reads those to spot
    a commander or a sideboard entry — and ``printing`` is the set+collector-number
    this line named (``{"set":..., "collector_number":...}`` or ``{"set":...}`` alone),
    or ``None`` when the line named no printing. Only the FIRST such group found
    (scanning right-to-left, so the rightmost/most-specific one) is kept — a real
    decklist line never carries two.
    """
    tags: list[str] = []
    printing: Optional[dict] = None
    for _ in range(12):          # bounded: a line has a handful of trailing groups
        m = _TRAIL_FLAG.search(rest)
        if m and rest[:m.start()].strip():
            tags.append((m.group("tag") or "").strip().lower())
            rest = rest[:m.start()].rstrip()
            continue
        # "[M11] 149" before plain "[M11]", so the number goes with its bracket.
        m = _TRAIL_BRACK_CN.search(rest)
        if m and rest[:m.start()].strip():
            set_code = (m.group("tag") or "").strip()
            cn = (m.group("cn") or "").strip()
            if printing is None and set_code and cn:
                printing = {"set": set_code, "collector_number": cn}
            rest = rest[:m.start()].rstrip()
            continue
        m = _TRAIL_BRACK.search(rest)
        if m and rest[:m.start()].strip():
            tags.append((m.group("tag") or "").strip().lower())
            rest = rest[:m.start()].rstrip()
            continue
        m = _TRAIL_SET.search(rest)
        if m and rest[:m.start()].strip():
            set_code = (m.group("tag") or "").strip()
            cn = (m.group("cn") or "").strip()
            if printing is None and set_code:
                printing = {"set": set_code, "collector_number": cn} if cn else {"set": set_code}
            rest = rest[:m.start()].rstrip()
            continue
        m = _TRAIL_HASH.search(rest)
        if m and rest[:m.start()].strip():
            rest = rest[:m.start()].rstrip()
            continue
        break
    return rest.strip(), [t for t in tags if t], printing

# Zone headers. Every real export decorates them differently, and all three
# decorations below used to miss — which is worse than dropping a card, because a
# missed "Sideboard (15)" folds fifteen cards the user never wanted INTO their
# maindeck, and a missed "Commander (1)" leaves the commander in the maindeck for
# _apply_auto_face to replace with whatever card happened to cost the most.
#   "Commander"      MTGA / paper
#   "Commander:"     paper (and Myth Forge's own export)
#   "Commander (1)"  Archidekt / TappedOut / Moxfield category exports
#   "//Commander"    Deckstats
_ZONE_HEADER = re.compile(
    r"""^\s*(?://\s*)?
        (?P<zone>commanders?|companions?|deck|mainboard|maindeck
                |sideboard|maybeboard|tokens?)
        \s*(?:\(\s*\d+\s*\))?\s*:?\s*$
    """, re.I | re.VERBOSE)
# INLINE form: "Commander: Krenko, Mob Boss" — the single most common way a paper
# decklist names its commander (and the format Myth Forge's own export writes). The
# header regex above is end-anchored, so this line used to match NOTHING: no quantity,
# no section, so it was silently DISCARDED. With the commander gone, _apply_auto_face
# then elected a face out of the maindeck and pulled that card into the commander slot —
# i.e. importing a paper deck silently changed which cards were in it.
_COMMANDER_INLINE = re.compile(r"^\s*commanders?\s*:\s*(?P<name>\S.*?)\s*$", re.I)
# A NON-zone category header: "Creatures (30)", "//Artifacts", "Ramp (12):". These
# must reset the section to the maindeck — a Deckstats list goes "//Commander" then
# "//Creatures", and treating the second as a plain comment left the section stuck on
# `commander`, so every creature in the deck was read as a commander.
_CATEGORY_HEADER = re.compile(
    r"^\s*(?://\s*)?[A-Za-z][A-Za-z0-9 '&/\-]*\s*\(\s*\d+\s*\)\s*:?\s*$")
_COMMENT_CATEGORY = re.compile(r"^\s*//\s*\S")
_IGNORE_SECTIONS = {"sideboard", "maybeboard", "token", "tokens"}


# `# bracket: 3` -- the corpus/decksources header. Anchored and exact, so a card named
# "...Bracket..." or a comment mentioning brackets never reads as a claim.
_STATED_BRACKET_RE = re.compile(r"^[ \t]*#[ \t]*bracket:[ \t]*([1-5])[ \t]*$", re.MULTILINE)


def _bracket_or_none(value) -> Optional[int]:
    """A bracket 1-5 from a source field, or None (missing, 0, junk)."""
    try:
        b = int(value)
    except (TypeError, ValueError):
        return None
    return b if 1 <= b <= 5 else None


def _parse_text(text: str) -> RawDeck:
    commander_names: list[str] = []
    card_entries: list[tuple[str, int]] = []
    printings: dict[str, dict] = {}
    section = "deck"            # current section
    tagged_commander = False    # a header/tag named the commander explicitly
    # Entries in the first paragraph, recorded for the header-less Moxfield form
    # (see RawDeck.leading_names).
    leading: list[str] = []
    paragraph = 0
    blank_run = False
    cmdr_in_section = False     # a card was read under the CURRENT commander header

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            if not blank_run:
                paragraph += 1
                blank_run = True
            # "// COMMANDER", the commander, a blank line, then the whole maindeck with no header
            # (Archidekt / Moxfield text): the blank line ends the commander section. Left open,
            # every card in the deck was read as a partner commander (2026-11-11, Locutus of Borg:
            # 100 partners, so no card could be removed or edited).
            if section == "commander" and cmdr_in_section:
                section = "deck"
                cmdr_in_section = False
            continue
        blank_run = False

        m_zone = _ZONE_HEADER.match(line)
        if m_zone:
            zone = m_zone.group("zone").lower()
            section = "commander" if zone.startswith("commander") else zone
            cmdr_in_section = False
            if section == "commander":
                tagged_commander = True
            continue
        m_inline = _COMMANDER_INLINE.match(line)
        if m_inline:
            # "Commander: <name>" names the commander on the same line — record it and
            # stay in the deck section (the following lines are the maindeck).
            name, _, printing = _strip_line_metadata(m_inline.group("name").strip())
            if name:
                commander_names.append(name)
                tagged_commander = True
                if printing:
                    printings[name.strip().lower()] = printing
            continue
        # A non-zone category header ("Creatures (30)", "//Artifacts") returns the
        # reader to the maindeck. Without this a Deckstats list that opens
        # "//Commander" then "//Creatures" stayed stuck in the commander section and
        # read every creature in the deck as a commander.
        if _CATEGORY_HEADER.match(line) or _COMMENT_CATEGORY.match(line):
            section = "deck"
            cmdr_in_section = False
            continue
        if line.startswith("#"):
            continue
        sb_line = bool(_SB_PREFIX.match(line))
        if sb_line:
            line = _SB_PREFIX.sub("", line, count=1)
        m = _QTY_RE.match(line)
        if not m:
            # A bare "Commander Name" line with no quantity right under the header
            if section == "commander":
                name, _, printing = _strip_line_metadata(line)
                if name:
                    commander_names.append(name)
                    cmdr_in_section = True
                    if printing:
                        printings[name.strip().lower()] = printing
            continue
        qty  = int(m.group("qty"))
        name, tags, printing = _strip_line_metadata(m.group("rest"))
        if not name:
            continue
        if sb_line or section in _IGNORE_SECTIONS:
            continue
        # A per-line tag overrides the current section: Moxfield writes "*CMDR*",
        # Archidekt's text export writes "[Commander{top}]" / "[Sideboard]" with no
        # section headers at all.
        if any(t.startswith(("sideboard", "maybeboard", "token")) for t in tags):
            continue
        if printing:
            printings[name.strip().lower()] = printing
        if (section == "commander"
                or any(t.startswith(("cmdr", "commander")) for t in tags)):
            commander_names.append(name)
            tagged_commander = True
            if section == "commander":
                cmdr_in_section = True
        else:
            card_entries.append((name, qty))
            if paragraph == 0 and qty == 1:
                leading.append(name)

    if not commander_names and not card_entries:
        raise DeckImportError(
            "Couldn't find any cards in that text. Use lines like '1 Sol Ring', "
            "and put your commander under a 'Commander' header (or tag it *CMDR*)."
        )
    # Only meaningful when nothing named a commander, and only for the shape that
    # actually encodes one positionally: a short opening paragraph, more cards after.
    hint = ([] if (tagged_commander or not leading or len(leading) > 2
                   or len(card_entries) <= len(leading)) else list(leading))
    stated = _STATED_BRACKET_RE.search(text or "")
    return RawDeck(name="Imported deck", source="text",
                   commander_names=commander_names, card_entries=card_entries,
                   leading_names=hint, printings=printings,
                   stated_bracket=int(stated.group(1)) if stated else None)


# ── Resolve names → cards ───────────────────────────────────────────────────────

_NON_DECK_LAYOUTS = {"token", "double_faced_token", "emblem", "art_series"}


def _is_non_deck_object(card: dict) -> bool:
    if (card.get("layout") or "") in _NON_DECK_LAYOUTS:
        return True
    return (card.get("type_line") or "").lstrip().lower().startswith(("token ", "emblem"))


def _resolve(raw: RawDeck, scryfall) -> ImportedDeck:
    all_names = list(raw.commander_names) + [n for n, _ in raw.card_entries]
    resolved = scryfall.get_cards_collection(all_names)   # name_lower -> card

    # Overlay the EXACT printing the source deck named (see RawDeck.printings) onto
    # the generic card `get_cards_collection` resolved by name. Purely additive and
    # best-effort: `get_printing_overrides` is a real method on the live ScryfallClient
    # but isn't implemented by every test stub, and a printing lookup can itself fail
    # (a stale id) — either way the import falls back to exactly the pre-fix behavior
    # for that card rather than blocking on it.
    if raw.printings and hasattr(scryfall, "get_printing_overrides"):
        entries = [(n, raw.printings[key]) for n in all_names
                   if (key := n.strip().lower()) in raw.printings]
        overrides = scryfall.get_printing_overrides(entries) if entries else {}
        for key, fields in overrides.items():
            card = resolved.get(key)
            if card:
                resolved[key] = {**card, **fields}

    def look(n: str) -> Optional[dict]:
        return resolved.get((n or "").strip().lower())

    unresolved: list[str] = []

    commanders: list[dict] = []
    for n in raw.commander_names:
        c = look(n)
        (commanders.append(c) if c else unresolved.append(n))
    commander = commanders[0] if commanders else None
    partners = commanders[1:]

    # Aggregate maindeck by canonical name → one entry with summed quantity.
    agg: dict[str, dict] = {}
    order: list[str] = []
    for name, qty in raw.card_entries:
        if qty <= 0:
            # A source decklist line that explicitly zeroes (or negates) a card's
            # count is a CUT, not a copy — "0 Sol Ring" means the pilot took it out.
            # `max(1, qty)` used to clamp this UP to one physical copy, silently
            # putting a cut card back into the deck. Drop the line entirely: it is
            # neither a real quantity nor an unresolved name, so it doesn't belong
            # in the deck or in the unresolved-names report.
            continue
        c = look(name)
        if not c:
            unresolved.append(name)
            continue
        if _is_non_deck_object(c):
            # A token, emblem or art card is not a card a deck can contain. Archidekt and
            # Moxfield lists often carry a "Tokens" pile the owner left included, and it
            # resolved on Scryfall like any card: a real Azula import held "Dinosaur //
            # Treasure" as its 94th card, outside the commander's identity. Reported
            # with the reason so the export comment and the preview say why.
            unresolved.append(f"{name} (token, not a deck card)")
            continue
        key = c.get("name", name)
        if key not in agg:
            entry = dict(c)
            entry["quantity"] = 0
            agg[key] = entry
            order.append(key)
        agg[key]["quantity"] += qty

    deck = [agg[k] for k in order]
    imported = ImportedDeck(name=raw.name, source=raw.source, commander=commander,
                            deck=deck, partners=partners, unresolved=unresolved,
                            stated_bracket=raw.stated_bracket)
    if commander is None:
        _promote_leading_commander(imported, raw.leading_names)
    return imported


def _is_legendary_creature(card: dict) -> bool:
    # Front face only (a legendary creature that transforms is still a legal commander;
    # a land that transforms INTO one is not). One shared definition, see commander_analysis.
    import commander_analysis
    return commander_analysis.is_commander_eligible(card)


def _promote_leading_commander(imp: "ImportedDeck", leading_names: list[str]) -> None:
    """Promote a positionally-encoded commander out of the maindeck.

    Moxfield's plain text export writes the commander(s), a blank line, then the
    maindeck — with no header and no tag. Every such deck therefore arrived with no
    commander zone, and `_apply_auto_face` then elected whichever legendary creature
    cost the MOST mana into the face slot. On a 100-card list that is usually the
    wrong card, and the real commander stayed buried in the 99.

    This only fires on that exact shape (`RawDeck.leading_names`, which `_parse_text`
    populates only for a short opening paragraph followed by more cards) and only for
    cards Scryfall confirms are legendary. A non-legendary opener is left alone and
    falls through to the ordinary election, so the guess can't invent a commander.
    """
    if imp.commander is not None or not leading_names:
        return
    by_name = {(c.get("name") or "").lower(): c for c in imp.deck}
    picks = [by_name.get(n.lower()) for n in leading_names]
    if not picks or any(c is None or not _is_legendary_creature(c) for c in picks):
        return
    promoted: list[dict] = []
    for entry in picks:
        one = dict(entry)
        one.pop("quantity", None)
        promoted.append(one)
        if int(entry.get("quantity", 1) or 1) > 1:
            entry["quantity"] = int(entry["quantity"]) - 1
        else:
            imp.deck = [c for c in imp.deck if c is not entry]
    imp.commander = promoted[0]
    imp.partners = promoted[1:] + list(imp.partners)


# ── Auto-elect a face for commanderless decks ────────────────────────────────────

def _elect_face(deck: list[dict]) -> Optional[dict]:
    """Pick a display "face" for a deck that has no commander zone — a pasted
    60-card constructed list, a singleton list with the commander un-tagged, etc.
    Prefers the most natural hero: a legendary creature, then a 'can be your
    commander' card / legendary planeswalker, then the splashiest creature, then
    the highest-mana-value card. Returns a dict that is an element of `deck` (the
    caller pulls one physical copy out into the face slot)."""
    if not deck:
        return None

    def mv(c) -> float:
        try:
            return float(c.get("cmc", 0) or 0)
        except (TypeError, ValueError):
            return 0.0

    def tl(c) -> str:
        return (c.get("type_line") or "").lower()

    def otext(c) -> str:
        return (c.get("oracle_text") or "").lower()

    tiers = [
        lambda c: "legendary" in tl(c) and "creature" in tl(c),
        lambda c: "can be your commander" in otext(c),
        lambda c: "legendary" in tl(c) and "planeswalker" in tl(c),
        lambda c: "creature" in tl(c),
        lambda c: True,
    ]
    for pred in tiers:
        cands = [c for c in deck if pred(c)]
        if cands:
            return max(cands, key=mv)
    return None


def _apply_auto_face(imp: ImportedDeck) -> None:
    """If an imported deck has no commander, elect a display face from the
    maindeck and pull ONE physical copy into the commander slot, so the rest of
    the build/theme/render/export pipeline (which everywhere expects a face card)
    works for ANY imported decklist, not just Commander decks. Idempotent: a
    no-op when a commander is already present. Applied on every import_deck
    return (fresh OR cached) so it also upgrades pre-existing cache entries."""
    if imp.commander is not None or not imp.deck:
        return
    face = _elect_face(imp.deck)
    if face is None:
        return
    commander = dict(face)
    commander.pop("quantity", None)
    if int(face.get("quantity", 1) or 1) > 1:
        face["quantity"] = int(face["quantity"]) - 1
    else:
        imp.deck = [c for c in imp.deck if c is not face]
    imp.commander = commander
    imp.auto_face = True


# ── Public API ──────────────────────────────────────────────────────────────────

_FETCHERS = {
    "moxfield":  _fetch_moxfield,
    "archidekt": _fetch_archidekt,
    "manabox":   _fetch_manabox,
}


def _cache_id(source: str, source_input: str) -> str:
    if source == "text":
        h = hashlib.sha1(source_input.strip().encode("utf-8")).hexdigest()[:16]
        return f"text_{h}"
    # URL: use host + last id-ish path segment
    p = urlparse(source_input)
    seg = [s for s in p.path.split("/") if s]
    ident = seg[-1] if seg else "deck"
    ident = re.sub(r"[^A-Za-z0-9_\-]", "", ident)[:40]
    return f"{source}_{ident}"


def import_deck(source_input: str, scryfall, force_refresh: bool = False) -> ImportedDeck:
    """
    Import a deck from a URL or pasted decklist text. Results are cached to disk;
    re-importing the same source returns the cached deck with no network calls
    unless force_refresh=True.
    """
    source_input = (source_input or "").strip()
    if not source_input:
        raise DeckImportError("No deck URL or decklist provided.")
    source = detect_source(source_input)
    cache_id = _cache_id(source, source_input)
    cache_file = _CACHE_DIR / f"{cache_id}.json"

    if not force_refresh and cache_file.exists():
        try:
            imported = ImportedDeck.from_json(json.loads(cache_file.read_text(encoding="utf-8")))
            _apply_auto_face(imported)   # also upgrades older commanderless caches
            return imported
        except Exception:
            pass   # corrupt cache → re-fetch

    if source == "text":
        raw = _parse_text(source_input)
    else:
        raw = _FETCHERS[source](source_input)

    imported = _resolve(raw, scryfall)

    # Cache what Scryfall ANSWERED; never cache what we failed to ask. A card that is
    # missing because the lookup request died is indistinguishable, in the cached JSON,
    # from a card Scryfall says doesn't exist — and since a cache hit costs zero network
    # calls, writing it makes a one-off outage permanent. That is exactly how the
    # "Prismari, the Inspiration" import lost 7 ordinary cards on every retry until the
    # cache file was deleted. Skipping the write costs one re-fetch; writing it costs the
    # user cards with no way to notice or recover.
    if getattr(scryfall, "last_lookup_incomplete", False):
        print(f"  [deck_import] lookup incomplete ({len(imported.unresolved)} unresolved) "
              f"— not caching, so a retry can still succeed")
    else:
        try:
            _CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(imported.to_json()), encoding="utf-8")
        except Exception as e:
            print(f"  [deck_import] cache write failed ({e})")

    # Elect a face AFTER caching the raw resolution, so the cache stays a faithful
    # mirror of the source and election (deterministic) re-runs on each load.
    _apply_auto_face(imported)
    return imported
