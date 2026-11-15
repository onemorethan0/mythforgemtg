"""Local role classification over an OWNED card pool (strict collection-aware building).

`DeckBuilder` normally fills each functional slot with a Scryfall `otag:` search sorted by
EDHREC rank. In strict "build only from cards I own" mode there is no search — there is
only a flat list of card dicts. This module classifies those cards into deck roles from
their own oracle text, and partitions them for one commander. Pure, offline, no network.

Gold set — `classify()` must derive exactly these (verified against live oracle text):

    Sol Ring              {ramp}            {T}: Add {C}{C}                  net +2
    Arcane Signet         {ramp}            {T}: Add one mana of any color
    Springleaf Drum       {ramp}            {T}, Tap a creature: Add one mana
    Mind Stone            {ramp, draw}      mana ability + sac-to-draw
    Blasphemous Act       {wipe}            13 damage to EACH CREATURE (singular!)
    Vandalblast           {removal}         destroy target artifact  — NOT a wipe
    Rest in Peace         {}                exile all GRAVEYARDS     — NOT a wipe
    Toxic Deluge          {wipe}            all creatures get -X/-X
    Lightning Bolt        {removal}         3 damage to ANY TARGET
    Chaos Warp            {removal}         owner SHUFFLES IT into their library
    Phyrexian Arena       {draw}
    Seize the Spoils      {draw, ramp}      "Draw TWO cards" + Treasure
    Laughing Mad          {draw}            discard 1 -> draw two = net +1
    Dangerous Wager       {draw}
    Darksteel Plate       {protection}      grants indestructible to another
    Smaug the Impenetrable {ramp}           HAS indestructible — NOT protection, that
                                            guards only itself; IS ramp, it makes Treasures
    Lightning Greaves     {protection}
    Berserkers' Onslaught {finisher}        attacking creatures gain double strike
    Hellkite Tyrant       {finisher}        "you win the game"
    Mana Geyser           {ramp}
    Wayfarer's Bauble     {ramp}            land search — NOT draw
    Solemn Simulacrum     {ramp, draw}      "you MAY draw a card"
    Command Tower         {ramp}            a land; build_pool routes it to .lands
    {1},{T}: Add {B}      {}                net ZERO — not ramp
    {1},{T}: Add {W}{W}   {ramp}            net +1 — is ramp
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import commander_analysis

ROLES: tuple[str, ...] = ("ramp", "draw", "removal", "wipe", "protection", "finisher")

# Oracle text spells CARD COUNTS as words ("Draw two cards") but DAMAGE as digits
# ("deals 3 damage"). Accept both everywhere rather than guessing per-effect.
_NUM = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|x)"
_NUM_WORD = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
             "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


@dataclass(frozen=True)
class PoolStats:
    total_owned: int
    eligible: int
    by_role: dict[str, int]
    lands: int
    creatures: int


@dataclass
class CardPool:
    commander: dict
    roles: dict[str, list[dict]]
    lands: list[dict]
    creatures: list[dict]
    flex: list[dict]
    stats: PoolStats


def rank_key(card: dict) -> tuple:
    """EDHREC-best first, unranked last, name as a deterministic tiebreak.

    PUBLIC and shared: theme_match sorts by the same key. Two independent orderings
    of the same field drifted apart once already — this one guards a non-int rank
    with isinstance, the other compared it straight against float('inf') and would
    have raised TypeError. The builder must be reproducible, so there is one rule."""
    r = card.get("edhrec_rank")
    name = card.get("name", "")
    return (0, r, name) if isinstance(r, int) else (1, 0, name)


# A discard that is a COST paid to draw — the looting shape. Deliberately narrow: it
# must be an additional casting cost, an activation cost, or a "discard …, then draw"
# clause. A card that merely mentions discarding (an opponent-discard payoff, cycling
# reminder text) is not looting and keeps its draw role.
_DISCARD_COST = re.compile(
    r"as an additional cost[^.]{0,60}discard"
    r"|^\s*discard your hand"
    r"|,\s*discard[^:.]{0,40}:"
    r"|discard (?:a card|your hand)[^.]{0,20}(?:,|\.)\s*(?:then )?draw",
    re.I | re.M)


def _count_word(tok: str) -> int:
    tok = tok.lower()
    return int(tok) if tok.isdigit() else _NUM_WORD.get(tok, 0)


# ── Card field readers (multi-face safe) ─────────────────────────────────────────

def card_text(card: dict) -> str:
    """All oracle text, front + every face. A DFC/split may carry text ONLY in faces."""
    parts = []
    if card.get("oracle_text"):
        parts.append(card["oracle_text"])
    for face in card.get("card_faces") or []:
        if face.get("oracle_text"):
            parts.append(face["oracle_text"])
    return "\n".join(parts)


def type_line(card: dict) -> str:
    tl = card.get("type_line")
    if tl:
        return tl
    faces = [f.get("type_line") for f in (card.get("card_faces") or []) if f.get("type_line")]
    return " // ".join(faces)


def is_basic_land(card: dict) -> bool:
    """Token-matched, not substring: 'Basic Snow Land — Forest' must still count."""
    tl = type_line(card).lower()
    return bool(re.search(r"\bbasic\b", tl) and re.search(r"\bland\b", tl))


def is_land(card: dict) -> bool:
    return "land" in type_line(card).lower()


def is_creature(card: dict) -> bool:
    tl = type_line(card).lower()
    return "creature" in tl and "land" not in tl


def is_commander_legal(card: dict) -> bool:
    """A MISSING legalities dict returns True — slim card dicts omit it entirely.

    This is deliberately LENIENT and deliberately DIFFERENT from
    deck_builder._resolve_owned_cards, which requires an explicit "legal" and so treats
    an absent dict as illegal. That asymmetry is safe only because _resolve_owned_cards
    runs FIRST and is the strict gate: by the time cards reach build_pool they have been
    hydrated from the live Scryfall client and carry real legalities. A caller that
    hands build_pool un-hydrated cards (e.g. straight from data/cards_slim.json, which
    has no legalities key at all) gets NO ban filtering from this module — apply one
    upstream."""
    leg = card.get("legalities")
    if not isinstance(leg, dict) or "commander" not in leg:
        return True
    return leg["commander"] == "legal"


# Deliberately conservative land-tier detection. deck_builder gates nonbasic lands by
# bracket via Scryfall `otag:` tiers, which strict mode cannot query. Returning None
# means "not confidently identifiable — allow it": mislabelling an ordinary owned dual
# as a restricted tier would gut a strict manabase, whereas occasionally admitting one
# too-good land only softens a bracket cap. Only the tiers that low brackets actually
# exclude are detected.
_FETCH_RE = re.compile(r"sacrifice (this|[^.]*?land)[^.]*?:.*?search your library for a",
                       re.I | re.S)
_SHOCK_RE = re.compile(r"as this land enters,? you may pay 2 life\.\s*if you don't, "
                       r"(it|this land) enters tapped", re.I)


def land_tier(card: dict) -> str | None:
    """A NONBASIC_LAND_TIERS label when confident, else None (= allow)."""
    if not is_land(card) or is_basic_land(card):
        return None
    if card.get("name") == "Command Tower":
        return "Command Tower"
    text = card_text(card)
    if _SHOCK_RE.search(text):
        return "shock"
    if _FETCH_RE.search(text):
        return "fetch"
    return None


def in_identity(card: dict, ci: set[str]) -> bool:
    """An EMPTY ci is a colourless commander: only colourless cards qualify."""
    card_ci = set(card.get("color_identity") or [])
    return not card_ci if not ci else card_ci <= ci


# The ONE definition (front face only, CR 712.8a) lives in commander_analysis.
is_commander_eligible = commander_analysis.is_commander_eligible


def owned_commanders(cards: list[dict]) -> list[dict]:
    """Does NOT filter by legality — a banned commander is still surfaced so the
    caller can explain why it is unavailable rather than silently hiding it."""
    return sorted((c for c in cards if is_commander_eligible(c)), key=rank_key)


# ── Role gates ───────────────────────────────────────────────────────────────────

_ADD_RE = re.compile(r"\badd\b", re.I)


def _mana_produced(chunk: str) -> int:
    """Mana produced by an 'Add …' clause. `chunk` is the text after the word Add."""
    clause = re.split(r"[.;\n]", chunk, maxsplit=1)[0]
    syms = [s for s in re.findall(r"\{([^}]+)\}", clause) if s.lower() not in ("t", "q")]
    if syms:
        return len(syms)
    # "Add one mana of any color" / "Add two mana of any one color"
    m = re.search(rf"^\s*({_NUM})\s+mana", clause, re.I)
    if m:
        return _count_word(m.group(1)) or 1
    return 1 if re.search(r"^\s*mana\b", clause, re.I) else 0


def _activation_generic(text: str, add_pos: int) -> int:
    """Generic mana in the activation cost preceding this Add, e.g. 2 for '{2}, {T}:'.

    Bug this prevents (failure mode B): '{1}, {T}: Add {B}' nets ZERO and is not ramp,
    but a naive '{T}: Add {' pattern matches the substring inside it."""
    line_start = text.rfind("\n", 0, add_pos) + 1
    seg = text[line_start:add_pos]
    colon = seg.rfind(":")
    if colon == -1:
        return 0                      # a ritual / triggered Add has no activation cost
    cost = seg[seg.rfind(". ", 0, colon) + 1:colon]
    return sum(int(d) for d in re.findall(r"\{(\d+)\}", cost))


def _net_mana_positive(text: str) -> bool:
    """True when some Add ability produces MORE mana than its activation cost.

    Sol Ring ({T}: Add {C}{C}) nets +2. A filter rock ({1},{T}: Add {W}{W}) nets +1 and
    IS ramp. A mana-negative filter ({1},{T}: Add {B}) nets 0 and is NOT."""
    if re.search(r"\badd\b[^.\n]*\bfor each\b", text, re.I):
        return True                   # Mana Geyser: scales, always worth counting
    for m in _ADD_RE.finditer(text):
        after = text[m.end():]
        if _mana_produced(after) - _activation_generic(text, m.start()) > 0:
            return True
    return False


def _is_net_draw(text: str) -> bool:
    """Net card advantage. A discard COST paired with a single draw replaces rather
    than draws (looting); 'discard a card. Draw two cards' is +1 and counts."""
    low = text.lower()
    # Symmetric/opponent draw is not card advantage for us unless we also draw.
    if re.search(r"(each|target) opponent draws", low) and not re.search(r"you draw", low):
        return False
    # A discard COST, not the word appearing anywhere. `"discard" in low` rejected 71
    # cards carrying a genuine self-draw clause: opponent-discard payoffs (Geth's
    # Grimoire, "Whenever an opponent discards a card, you may draw a card") and
    # anything whose reminder text mentions cycling. In strict mode the role lists ARE
    # the deck, so that was 71 real draw spells the collection could not offer.
    has_discard = bool(_DISCARD_COST.search(low))
    m = re.search(rf"draws?\s+({_NUM})\s+cards?", low)
    if m:
        # Painful Truths: "you draw X cards". X is unknown but positive by design —
        # counting it as 0 silently dropped every X-draw spell from the pool.
        if m.group(1) == "x":
            return True
        n = _count_word(m.group(1))
        return n > 1 if has_discard else n > 0
    if re.search(r"draws?\s+a\s+card", low):
        return not has_discard
    if re.search(r"look at the top.*put.*into your hand", low, re.S):
        return True
    return bool(re.search(r"exile the top.*you may play", low, re.S))


def _grants_protection_to_other(card: dict, text: str) -> bool:
    """A creature that merely HAS indestructible/hexproof protects only itself.

    Smaug the Impenetrable ('Flying, indestructible, haste') must NOT be tagged
    protection; Darksteel Plate ('Equipped creature has indestructible') must be."""
    if not is_creature(card):
        return True                   # Equipment / Aura / instant / sorcery grants
    return bool(re.search(r"\btarget\b|\byou control\b|\banother\b", text, re.I))


_REMOVAL_PATTERNS = [
    # Up to three qualifier words between "target" and the object: the old form needed the
    # object word straight after "target", so Go for the Throat ("nonartifact creature"),
    # Doom Blade ("nonblack"), Snuff Out, Shriekmaw ("nonartifact, nonblack") and Royal
    # Assassin ("tapped") were not removal (2026-11-07 role audit).
    # "destroy / exile target ..." are read by _target_removal below, not a bare pattern.
    r"return target .{0,40} to its owner['’]s hand",
    # Not a player alone ("deals 3 damage to target opponent" is burn, not removal), but
    # "target player or planeswalker" can hit a planeswalker and stays.
    # No "deals" required: the second clause of "deals 2 damage to target opponent and 2
    # damage to up to one target creature" (Rakdos Firewheeler) has none. A player choice
    # that lists a creature too ("target opponent, creature an opponent controls, or
    # planeswalker": Nicol Bolas, God-Pharaoh) stays.
    rf"\b{_NUM} damage to (?:any (?:other )?target|(?:up to (?:one|two|three) |another )?target "
    r"(?!(?:player|opponent)\b(?! or\b|,)))",
    # Damage scaled by power: Terror of the Peaks, Bite effects ("deals damage equal to its
    # power to target creature you don't control").
    r"deals? damage equal to [^.]{0,80}? to (?:any (?:other )?target|(?:up to one |another )?"
    r"target (?:[\w-]+ ){0,3}?(?:creature|planeswalker|permanent|battle))",
    # Fight is removal: Brash Taunter, Prey Upon, Ram Through. Not a fight with your own.
    r"fights? (?:up to one |another )?target (?:[\w-]+,? ){0,3}?creature(?! you control)",
    r"target creature (?:gets? -|phases out)",
    r"each opponent sacrifices",
    r"counter target spell",
    # Chaos Warp never says destroy/exile/return — it shuffles the permanent away.
    r"owner of target permanent shuffles",
]

# "destroy / exile [up to N | N | another] target <object>" (2026-11-15). The object is NOT
# a fixed type list: a creature TYPE is still a creature (Aim for the Head "exile target
# Zombie", Undead Slayer), and so are subtypes like Aura and Equipment. What is rejected is
# what isn't a permanent on the battlefield: a CARD (graveyard hate: Scavenging Ooze,
# Deathrite Shaman, Mizzix's Mastery), a PLAYER ("target player's graveyard"), plus your own
# permanent and a flicker that hands it back. "exile target spell" stays: this vocabulary
# counts a counterspell as removal and Spell Queller is the same answer.
_TARGET_REMOVAL = re.compile(
    r"\b(?:exile|destroy) (?:up to (?:one|two|three|four|x|\d+) |(?:one|two|three|four|x|\d+) "
    r"|another )?targets? ([^.]*)(?=\.?([^.]*))")
_PLAYER_OBJECT = re.compile(r"\s*(?:player|opponent)(?:['’]s|s['’]?)?\b")
# The OBJECT is yours: "target creature you control", "target creature or enchantment you
# control". Bound to the words right after the object, so "...the number of Plains you
# control" (Lay Down Arms) and "attacking you or a planeswalker you control" (Soul Snare)
# are not read as your own.
_OWN_OBJECT = re.compile(r"\s*(?:[\w'-]+,? ){0,3}?you (?:own or control|control|own)\b")
_CARD_OBJECT = re.compile(r"\s*(?:[\w'-]+,? ){0,5}?cards?\b")
# The next sentence hands it back at end of turn (Otherworldly Journey, Voyager Staff).
_END_STEP_RETURN = re.compile(
    r"\s*(?:if you do, |at the beginning of the next end step, )?return (?:the exiled cards?|that card|"
    r"it|them|those cards)\b")


def _target_removal(low: str) -> bool:
    """A "destroy / exile target <permanent>" that removes an opponent's permanent.

    Not your own (Displacer Kitten, Charming Prince) and not a flicker that hands it
    straight back: "..., then return it" in the same sentence (Cloudshift, Eldrazi
    Displacer), or a next sentence returning it at the next end step (Flickerwisp).
    Oblivion Ring and Fiend Hunter return the card only when THEY leave, and stay removal.
    Each match is judged on its own sentence, so one mode's flicker does not cancel
    another mode's removal (Settle Beyond Reality).
    """
    for m in _TARGET_REMOVAL.finditer(low):
        clause, after = m.group(1), m.group(2) or ""
        if _OWN_OBJECT.match(clause) or _PLAYER_OBJECT.match(clause):
            continue
        # A card, not a permanent: "target creature or Equipment card ... from your
        # graveyard" (Nahiri, the Unforgiving). Judged on THIS target's phrase only, up to
        # the first "and" / "then": "destroy target permanent and return target ... card from
        # your graveyard" (Ragnarok), "exile target nonland permanent and the top card of your
        # library" (Suspend Aggression) and "destroy target attacking creature, then put this
        # card on top of your library" (Vengeful Pharaoh) are still removal.
        obj = re.split(r"\band\b|\bthen\b", clause, maxsplit=1)[0]
        if _CARD_OBJECT.match(obj) or re.search(r"\bfrom (?:a|your|their|an opponent's) graveyard",
                                                obj):
            continue
        if re.search(r"\bthen return\b", clause):
            continue
        if _END_STEP_RETURN.match(after) and "next end step" in after:
            continue
        return True
    return False


_WIPE_PATTERNS = [
    r"destroy all creatures",
    r"exile all creatures",
    r"all creatures get -",
    r"each creature gets -",
    # "each creature" is SINGULAR in real templating — do not gate this on "creatures".
    rf"deals? {_NUM} damage to each creature",
    r"each player sacrifices .{0,40}creature",
    r"destroy all nonland permanents",
    r"destroy all creatures and",
    # B25 (2026-11-15): the builder drafts wipes from Scryfall's otag:board-wipe, which
    # includes the classes below, and this reader saw none of them, so every build read
    # "0 wipes" while holding four. Each gates the OBJECT (the opponents' board, not your
    # own). A trigger condition does not change what the effect is: Balefire Dragon and
    # Steel Hellkite wipe a board when they connect, and count.
    # Not "destroy all other creatures you control" (Desolation Giant's unkicked half).
    r"(?:destroy|exile) all other (?:creatures|nonland permanents)(?! you control)",
    r"exile all nonland permanents",
    # One-sided damage: "deals 2 damage to each opponent and each creature they control".
    rf"deals? {_NUM} damage to each (?:opponent|player) and each creature",
    # One-sided shrink with a toughness cut (a -1/-0 is not a wipe).
    r"creatures (?:your opponents control|target (?:player|opponent) controls) "
    r"get -(?:\d+|x)/-(?:[1-9]\d*|x)",
    # "Each player sacrifices all permanents they control that are one or more colors."
    # "they control" is required: Liliana of the Veil's -6 sacrifices one PILE, not a board.
    r"\bsacrifices all (?:other )?(?:nontoken )?(?:creatures|permanents|nonland permanents)\b"
    r"[^.]{0,40}? they control",
    # Damage scaled by power to every other creature: Chandra's Ignition ("deals damage equal
    # to its power to each other creature and each opponent").
    r"damage equal to [^.]{0,60}? to each (?:other )?creature\b(?! you control)",
    # Balefire Dragon: "deals that much damage to each creature that player controls".
    r"deals? that much damage to each creature\b(?! you control)",
    # Steel Hellkite: "destroy each nonland permanent with mana value x whose controller...";
    # Nicol Bolas, God-Pharaoh -12: "exile each nonland permanent your opponents control".
    r"(?:destroy|exile) each (?:other )?(?:nonland permanent|creature)\b(?! you control)",
    # One-sided at a player: "deals 2 damage to target player and each creature that player
    # controls" (Chandra's Flame Wave), "...and 1 damage to each creature that player controls"
    # (Radiating Lightning).
    rf"damage to target (?:player|opponent) and (?:{_NUM} damage to )?each creature "
    r"(?:that player|they) controls?",
]


# A wipe that hands the board back at end of turn is a combat trick, not a wipe:
# Sudden Disappearance exiles all nonland permanents and returns them at the end step.
_TEMPORARY_EXILE = re.compile(
    r"return (?:the exiled cards|those cards|them|the exiled permanents) to the battlefield")

# Mass bounce: "Return all creatures to their owners' hands" (Evacuation), "Return all
# nonland permanents target player controls to their owner's hand" (River's Rebuke). The
# owner's-hand clause is required, so "return all creature cards from your graveyard" (a
# graveyard return) never reads; self-bounce ("creatures you control") is excluded, and
# combat-only bounce ("all attacking creatures", Aetherize) is read as removal in classify.
_MASS_BOUNCE = re.compile(
    r"return all (?:other )?(?:nonland, nontoken permanents|nonland permanents|creatures|"
    r"permanents)\b([^.]{0,60}?) to (?:their|its) owner(?:['’]s|s['’]) hands?")

_PROTECTION_KEYWORDS = [
    r"\bhexproof\b", r"\bshroud\b", r"\bindestructible\b",
    r"protection from\b", r"\bward\b",           # \b: 'ward' must not match 'Warden'
    r"\bregenerate\b", r"phases? out\b",
]

_FINISHER_PATTERNS = [
    r"you win the game",
    r"(?:target |each )?opponent loses the game",
    r"(?:an? )?additional combat phase",
    # Mass pump alone is an anthem; the trample half is what makes it a finisher.
    r"deals damage equal to .{0,60} to each opponent",
    rf"each opponent loses {_NUM} life",
]


def classify(card: dict) -> set[str]:
    """Zero or more of ROLES. A card may legitimately fill several."""
    text = card_text(card)
    low = text.lower()
    roles: set[str] = set()

    if (_net_mana_positive(text)
            or re.search(r"search your library for .{0,60}land.{0,60}(?:onto|into) the battlefield",
                         low, re.S)
            or re.search(r"play an additional land", low)
            # Mana doublers and land auras: "adds an additional {G}" (Wild Growth, Utopia
            # Sprawl, Fertile Ground, Crypt Ghast, Nissa) produce no mana on their own line,
            # so _net_mana_positive never saw them.
            or re.search(r"adds? an additional (?:\{|one mana)", low)
            # Counts are spelled as words, as X, or as "that many" (Smaug the
            # Impenetrable). A literal a|two|three list drops all three of those.
            or re.search(rf"creates? (?:{_NUM}|a|that many|[^.]{{0,30}}?) treasure token",
                         low)
            or re.search(r"spells you cast cost \{[^}]+\} less", low)):
        roles.add("ramp")

    if _is_net_draw(text):
        roles.add("draw")

    if any(re.search(p, low) for p in _REMOVAL_PATTERNS) or _target_removal(low):
        roles.add("removal")
    if re.search(r"return all (?:attacking|blocking) creatures|return all creatures blocking", low):
        roles.add("removal")

    wipe_hits = [p for p in _WIPE_PATTERNS if re.search(p, low)]
    if wipe_hits and not (all(p.startswith(("exile", "(?:destroy|exile)")) for p in wipe_hits)
                          and _TEMPORARY_EXILE.search(low)):
        roles.add("wipe")
    for m in _MASS_BOUNCE.finditer(low):
        # Not your own board, and not a combat-scoped bounce ("all creatures blocking or
        # blocked by target creature": Trial // Error).
        if not re.search(r"you control|attacking|blocking|blocked", m.group(1)):
            roles.add("wipe")
    # Overload turns "target" into "each" (CR 702.96): an overload card that is removal
    # on a target creature or nonland permanent (Cyclonic Rift, Mizzium Mortars, Damn) is a
    # wipe when overloaded. A wipe here clears CREATURES or the whole board, so not an
    # artifact-only sweep (Vandalblast, pinned in the gold set above), a card in a graveyard
    # (Mizzix's Mastery), a spell (Counterflux) or a land (Break the Ice).
    if ("removal" in roles and re.search(r"\boverload \{", low)
            and re.search(r"target (?:[\w-]+ ){0,3}?(?:nonland permanent|creature|permanent)\b",
                          low)):
        roles.add("wipe")

    if any(re.search(p, low) for p in _PROTECTION_KEYWORDS) and _grants_protection_to_other(card, text):
        roles.add("protection")
    if re.search(r"can't be countered", low) or re.search(r"counter target spell that targets", low):
        roles.add("protection")

    if any(re.search(p, low) for p in _FINISHER_PATTERNS):
        roles.add("finisher")
    # +X/+X counts, and so does "gain trample and get": Craterhoof Behemoth and Overwhelming
    # Stampede, the format's two best-known overruns, both read "creatures you control gain
    # trample and get +X/+X" and matched neither half of the old digit-only pattern.
    if re.search(r"creatures you control (?:gain trample and )?get \+(?:\d+|x)/\+(?:\d+|x)", low) \
            and "trample" in low:
        roles.add("finisher")
    # Granted double strike is a finisher; a lone creature that HAS it is not.
    if re.search(r"creatures you control (?:have|gain) double strike", low):
        roles.add("finisher")

    return roles


# ── Pool construction ────────────────────────────────────────────────────────────

def build_pool(commander: dict, cards: list[dict]) -> CardPool:
    """Partition the owned cards for this commander, every list EDHREC-best-first.

    The role lists are VIEWS, not a partition: a card filling three roles appears in
    all three, and every eligible nonland card also appears in `flex`."""
    ci = set(commander.get("color_identity") or [])
    cmd_name = commander.get("name", "")

    eligible = [c for c in cards
                if c.get("name") != cmd_name
                and not is_basic_land(c)
                and is_commander_legal(c)
                and in_identity(c, ci)]

    lands = sorted((c for c in eligible if is_land(c)), key=rank_key)
    creatures = sorted((c for c in eligible if is_creature(c)), key=rank_key)
    flex = sorted((c for c in eligible if not is_land(c)), key=rank_key)

    # Roles are NONLAND by construction. classify() legitimately tags lands (Command
    # Tower is a mana source, so it is "ramp"), but every ROLE_QUERY in deck_builder
    # carries `-type:land`, and a caller drafting role slots out of this dict would
    # otherwise pull lands into its ramp slots: that bypasses the bracket land-tier
    # gate, pushes the deck past its planned land count, and starves real ramp.
    roles: dict[str, list[dict]] = {r: [] for r in ROLES}
    for card in (c for c in eligible if not is_land(c)):
        for role in classify(card):
            roles[role].append(card)
    for role in ROLES:
        roles[role].sort(key=rank_key)

    return CardPool(
        commander=commander,
        roles=roles,
        lands=lands,
        creatures=creatures,
        flex=flex,
        stats=PoolStats(
            total_owned=len(cards),
            eligible=len(eligible),
            by_role={r: len(roles[r]) for r in ROLES},
            lands=len(lands),
            creatures=len(creatures),
        ),
    )


def shortfall(pool: CardPool, plan: dict[str, int]) -> dict[str, int]:
    """Per-role deficit. Covered roles are OMITTED, so {} means the collection can
    fill this plan. 'lands' and 'creatures' are honoured; other keys are ignored."""
    out: dict[str, int] = {}
    for key, wanted in plan.items():
        if key in ROLES:
            have = len(pool.roles.get(key, []))
        elif key == "lands":
            have = len(pool.lands)
        elif key == "creatures":
            have = len(pool.creatures)
        else:
            continue
        if wanted > have:
            out[key] = wanted - have
    return out
