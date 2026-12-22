"""
Official WotC Commander Brackets, December 14, 2026 rules -- the ONE place they are written down.

https://magic.wizards.com/en/news/announcements/commander-brackets-beta-update-december-14-2026

  1  Exhibition     no Game Changers, no two-card combos, no mass land denial, ~9 turns
  2  Battlecruiser  the same card rules as 1, ~8 turns
  3  Clash          up to 3 Game Changers, none of them fast mana; no two-card combos or MLD, ~7 turns
  4  High-Power     up to 6 Game Changers, up to 3 of them fast mana; combos and extra turns allowed;
                    still no mass land denial, ~5 turns
  5  Unlimited      no restrictions; includes cEDH (the old Brackets 4 and 5 together)

Extra turns, Brackets 1-3: "Do you intend to take more than one additional turn?" Wizards' own rule
of thumb is no more than one extra-turn card per deck, and that is what is counted here.

The builder (`BracketFilter`), the engine's estimate (`mythgauntlet.ratings.bracket`) and the "your
bracket" check (`mythgauntlet.data.label_audit`) all read this module, so they cannot disagree. It
is stdlib-only: the engine is a separate process that imports it from the repo root.
"""
from __future__ import annotations
import re
from dataclasses import dataclass

RULES_DATE = "2026-12-14"

# -- Bracket metadata ----------------------------------------------------------

BRACKET_LABELS = {
    1: "Exhibition",
    2: "Battlecruiser",
    3: "Clash",
    4: "High-Power",
    5: "Unlimited",
}

BRACKET_DESCRIPTIONS = {
    1: "Theme over power. No Game Changers, two-card combos or mass land denial; expect around nine turns.",
    2: "Longer games won step by step. No Game Changers, two-card combos or mass land denial; expect around eight turns.",
    3: "More power and disruption. Up to 3 Game Changers, none of them fast mana; no two-card combos or mass land denial. Around seven turns.",
    4: "Explosive, well-tuned decks. Up to 6 Game Changers (3 of them fast mana); combos and extra turns allowed, mass land denial is not. Around five turns.",
    5: "No restrictions: any cards, any combos. Includes cEDH, but not every Bracket 5 deck is cEDH.",
}

# -- Official Game Changers list (December 14, 2026: 59 cards, Wizards' own categories) --------
# Membership is a FALLBACK: Scryfall ships a live `game_changer` boolean on every card, and
# `BracketFilter` prefers it. The CATEGORIES have no live source, so this is where the "Permanent
# Fast Mana" limits of Brackets 3 and 4 come from. The engine also reads the list to correct a card
# store downloaded before RULES_DATE.
GAME_CHANGER_CATEGORIES: dict[str, frozenset[str]] = {
    "Disruption": frozenset({
        "Aura Shards", "Braids, Cabal Minion", "Cyclonic Rift", "Drannith Magistrate", "Farewell",
        "Fierce Guardianship", "Force of Will", "Glacial Chasm", "Grand Arbiter Augustin IV",
        "Humility", "Narset, Parter of Veils", "Notion Thief", "Opposition Agent",
        "Orcish Bowmasters", "Teferi's Protection", "Tergrid, God of Fright",
        "The Tabernacle at Pendrell Vale",
    }),
    "Tutors": frozenset({
        "Crop Rotation", "Demonic Consultation", "Demonic Tutor", "Enlightened Tutor", "Entomb",
        "Gamble", "Gifts Ungiven", "Imperial Seal", "Intuition", "Mystical Tutor", "Natural Order",
        "Survival of the Fittest", "Tainted Pact", "Vampiric Tutor", "Worldly Tutor",
    }),
    "Resource Advantage": frozenset({
        "Bolas's Citadel", "Field of the Dead", "Griselbrand", "Jeska's Will", "Mana Drain",
        "Necropotence", "Rhystic Study", "Seedborn Muse", "Smothering Tithe", "Sylvan Primordial",
        "The One Ring",
    }),
    "Permanent Fast Mana": frozenset({
        "Ancient Tomb", "Chrome Mox", "Gaea's Cradle", "Gemstone Caverns", "Grim Monolith",
        "Lion's Eye Diamond", "Mana Vault", "Mishra's Workshop", "Mox Amber", "Mox Diamond",
        "Mox Opal", "Serra's Sanctum",
    }),
    "Combo Pieces": frozenset({
        "Ad Nauseam", "Displacer Kitten", "Thassa's Oracle", "Underworld Breach",
    }),
}
GAME_CHANGERS: frozenset[str] = frozenset().union(*GAME_CHANGER_CATEGORIES.values())
FAST_MANA_GAME_CHANGERS: frozenset[str] = GAME_CHANGER_CATEGORIES["Permanent Fast Mana"]
# Unbanned the same day; a card store built before RULES_DATE still says "banned".
UNBANNED: frozenset[str] = frozenset({"Griselbrand", "Sylvan Primordial"})
# The cards whose Game Changer status changed that day (ten added, four removed). Card data is
# cached for weeks or forever, so for THESE names an old copy's flag is wrong; every other card's
# own flag stays the authority. Empty this set when Scryfall's data no longer needs the help.
_ADDED = frozenset({
    "Griselbrand", "Sylvan Primordial", "Entomb", "Demonic Consultation", "Tainted Pact",
    "Displacer Kitten", "Mana Drain", "Mox Opal", "Mox Amber", "Gemstone Caverns",
})
_REMOVED = frozenset({"Biorhythm", "Coalition Victory", "Consecrated Sphinx", "Panoptic Mirror"})


def front_name(name: str) -> str:
    """Some sources call Tergrid "Tergrid, God of Fright // Tergrid's Lantern"."""
    return (name or "").split(" // ")[0].strip()


def current_card(card: dict) -> dict:
    """A Scryfall card dict with the 2026-12-14 list and ban changes applied, whatever its age.
    Returns the same dict when nothing in it is out of date."""
    name = front_name(card.get("name", ""))
    fix: dict = {}
    if name in _ADDED or name in _REMOVED:
        if card.get("game_changer") is not (name in _ADDED):
            fix["game_changer"] = name in _ADDED
        legal = card.get("legalities")
        if name in UNBANNED and isinstance(legal, dict) and legal.get("commander") == "banned":
            fix["legalities"] = {**legal, "commander": "legal"}
    return {**card, **fix} if fix else card


def fast_mana_of(names) -> list[str]:
    return sorted({front_name(n) for n in names} & FAST_MANA_GAME_CHANGERS)


# -- Extra turns ----------------------------------------------------------------
EXTRA_TURN_CARDS: frozenset[str] = frozenset({
    "Time Walk", "Temporal Manipulation", "Time Warp", "Temporal Mastery",
    "Capture of Jingzhou", "Savor the Moment", "Walk the Aeons",
    "Part the Waterveil", "Alrund's Epiphany", "Nexus of Fate",
    "Karn's Temporal Sundering", "Beacon of Tomorrows", "Expropriate",
    "Notorious Throng", "Magistrate's Scepter", "Medomai the Ageless",
    "Lighthouse Chronologist", "Time Stretch",
})

# -- Mass land denial (barred at Brackets 1-4) ------------------------------------
# Cards the text patterns below cannot read, each checked against its oracle text.
MASS_LAND_DESTRUCTION_CARDS: frozenset[str] = frozenset({
    "Armageddon", "Ravages of War", "Decree of Annihilation", "Catastrophe",
    "Cataclysm", "Fall of the Thran", "Jokulhaups", "Obliterate", "Wildfire",
    "Devastation", "Keldon Firebombers", "Sunder", "Impending Disaster",
    "Ruination", "Bend or Break",
    "Burning of Xinye",      # four lands each
    "Cleansing",             # "For each land, destroy that land unless any player pays 1 life"
    "Mist of Stagnation",    # permanents don't untap
    "Storm Cauldron",        # every land tapped for mana goes back to hand
    "Sway of the Stars",     # shuffles all permanents away
    "Hall of Gemstone", "Naked Singularity", "Reality Twist",   # change what lands produce
})

# Oracle text patterns — catches reprints and new cards with the same effects.
#
# History: a plain substring check (until 2026-08-24) was wrong in both directions -- it called
# ordinary wraths land denial ("nonland" contains "land") and missed Jokulhaups and Obliterate.
# Two guards are load-bearing: \b around land/lands, and (?!except), which keeps out sweepers that
# SPARE lands (Scourglass: "destroy all permanents except for artifacts and lands").
# Since 2026-12-14 one match means Bracket 5, so a false positive costs more than a miss.
_EXTRA_TURN_RE = re.compile(r"take an extra turn|(?:extra turn|two extra turns) after this one",
                            re.IGNORECASE)
# A turn an OPPONENT gets is not an extra turn you intend to take: Emrakul, the Promised End;
# Eon Frolicker; Perch Protection's gift (keyword plus its reminder text).
_OPPONENT_TURN_RE = re.compile(
    r"^gift an extra turn\b[^\n]*$|"
    r"[^.\n]*\b(?:target opponent|that player|the hydra) takes? an extra turn\b[^.\n]*",
    re.IGNORECASE | re.MULTILINE)
# D1 (docs/DESIGN_table_brackets.md), checked against Wizards' text: mass land denial is
# cards that "regularly destroy, exile, and bounce other lands, keep lands tapped, or change
# what mana is produced by four or more lands per player without replacing them" (examples:
# Armageddon, Ruination, Sunder, Winter Orb, Blood Moon). Diffed old vs new over all 34,733
# cards: +13 (Winter Orb, Static Orb, Winter Moon, Stasis, Rising Waters, Hokori, Back to
# Basics, Blood Moon, Magus of the Moon, Harbinger of the Seas, Contamination, Infernal
# Darkness, Ritual of Subdual), -2 (Pox: a third of your lands, usually under four; Ajani
# Vengeant: a -7 ultimate). Extra turns -6: planeswalker ultimates (Teferi, Timebender -9, Mu
# Yanling -10, Ral Zarek -7, Ichormoon Gauntlet's granted -12) and skip-a-turn-then-take-one
# (Magosi, the Waterveil; Wormfang Manta), which add no turn.
#
# A planeswalker ULTIMATE (loyalty -6 or lower, as an ability line or a granted "[-12]: ...")
# is not something a deck does "regularly", and it is not an extra-turn card a deck chains.
_ULTIMATE_RE = re.compile(
    r'(?:^[−-](?:[6-9]|\d{2,}):[^\n]*$|"\[[−-](?:[6-9]|\d{2,})\]:[^"]*")', re.MULTILINE)
_SKIP_TURN_RE = re.compile(r"\bskip (?:your|their) next turn\b", re.IGNORECASE)
_MLD_RES = (
    # "Destroy/Exile all ... lands" -- including the multi-type sweepers.
    re.compile(r"\b(?:destroy|exile) all\b(?:(?!except)[^.])*?\blands\b", re.IGNORECASE),
    # Symmetric or one-sided sacrifice of MULTIPLE lands -- not a share of them ("a third of",
    # "half"): Pox takes a third, usually under Wizards' four-lands-per-player line.
    # Nor two or three of them (Tectonic Hellion, Ember Swallower): the line is four.
    re.compile(r"\beach (?:player|opponent)\b(?:(?!\bthird\b|\bhalf\b)[^.])*?\bsacrifices?\b"
               r"(?! (?:two|three) lands\b)(?:(?!\bthird\b|\bhalf\b)[^.])*?\blands\b", re.IGNORECASE),
    # Every permanent, lands included: Apocalypse, Worldslayer, Worldpurge, Soulscour.
    re.compile(r"\b(?:destroy|exile|return) all (?:nonartifact )?permanents"
               r"(?: other than this \w+| to their owners' hands| at the beginning of the next end step)?\.",
               re.IGNORECASE),
    # Keep a few, sacrifice the rest: Global Ruin, Restore Balance, Razia's Purification. Not
    # Planetary Annihilation, which leaves everyone six lands.
    re.compile(r"\beach player chooses\b(?! (?:five|six|seven) lands\b)[^.]*?(?<!nonland )\b(?:lands?|permanents)\b[^.]*?"
               r"\bthen sacrifices the rest\b", re.IGNORECASE),
    # ...or of one land per something, which scales into mass denial (Thoughts of Ruin).
    re.compile(r"\beach (?:player|opponent)\b[^.]*?\bsacrifices?\b[^.]*?\bland\b[^.]*?\bfor each\b",
               re.IGNORECASE),
    # KEEP LANDS TAPPED: Winter Orb, Static Orb ("two permanents"), Winter Moon, Stasis, Rising
    # Waters, Hokori, Back to Basics. Never an artifact/creature lock (Damping Field, Smoke),
    # never your own lands, never one enchanted or target land.
    re.compile(r"\bplayers can'?t untap more than (?:one|two) (?:nonbasic )?(?:lands?|permanents)\b",
               re.IGNORECASE),
    re.compile(r"\bplayers skip their untap steps\b", re.IGNORECASE),
    re.compile(r"(?<!enchanted )(?<!target )\b(?:nonbasic )?lands don'?t untap during their "
               r"controllers'? untap steps\b", re.IGNORECASE),
    # CHANGE WHAT MANA IS PRODUCED: Blood Moon, Magus of the Moon, Harbinger of the Seas,
    # Contamination, Infernal Darkness, Ritual of Subdual.
    re.compile(r"^nonbasic lands are (?:plains|islands|swamps|mountains|forests)\.",
               re.IGNORECASE | re.MULTILINE),
    re.compile(r"\bif a land is tapped for mana, it produces\b", re.IGNORECASE),
)


# "... without replacing them": From the Ashes and Wave of Vitriol hand every land back as a basic.
_LANDS_REPLACED_RE = re.compile(
    r"\bfor each land (?:destroyed|sacrificed|exiled) this way, its controller may search their library "
    r"for a basic land card\b", re.IGNORECASE)


def _gate_text(oracle: str) -> str:
    """Oracle text with planeswalker ultimates removed: what the extra-turn and mass-land-denial
    gates read."""
    return _ULTIMATE_RE.sub("", oracle or "")


def extra_turns_of(name: str, oracle: str) -> int:
    """Extra turns this card is for: 0, 1, or 2 (Time Stretch). Oracle text first; the name list
    only covers a known card whose text is missing."""
    text = _OPPONENT_TURN_RE.sub("", _gate_text(oracle))
    if _EXTRA_TURN_RE.search(text) and not _SKIP_TURN_RE.search(text):
        return 2 if re.search(r"\btwo extra turns after this one\b", text, re.IGNORECASE) else 1
    if name in EXTRA_TURN_CARDS and not (oracle or "").strip():
        return 2 if name == "Time Stretch" else 1
    return 0


def is_mass_land_denial(name: str, oracle: str) -> bool:
    if front_name(name) in MASS_LAND_DESTRUCTION_CARDS:
        return True
    text = _gate_text(oracle)
    return not _LANDS_REPLACED_RE.search(text) and any(r.search(text) for r in _MLD_RES)


# -- Numbers from before RULES_DATE ---------------------------------------------------
_OLD_LABELS = {1: "Exhibition", 2: "Core", 3: "Upgraded", 4: "Optimized", 5: "cEDH"}


def old_number_now(bracket: int) -> int:
    """An old-ladder bracket on today's: Wizards combined the old 4 and 5 into the new 5. An old 3
    may belong at the new 4, but the number alone cannot say so."""
    return 5 if bracket >= 4 else bracket


def translate_saved_deck(data: dict) -> dict:
    """A deck.json's bracket numbers on today's ladder, in place. `bracket_rules` holds the date of
    the rules its numbers follow, so this runs once; decks saved before 2026-12-14 have no date."""
    if data.get("bracket_rules"):
        return data
    data["bracket_rules"] = RULES_DATE
    old = data.get("bracket")
    if old in _OLD_LABELS:
        data["bracket_was"] = {"bracket": old, "label": _OLD_LABELS[old]}
        data["bracket"] = old_number_now(old)
        data["bracket_label"] = BRACKET_LABELS[data["bracket"]]
    if data.get("stated_bracket") in _OLD_LABELS:
        data["stated_bracket"] = old_number_now(data["stated_bracket"])
    return data


# ── Bracket rules ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class BracketRules:
    bracket:               int
    max_game_changers:     int    # -1 = unlimited
    max_fast_mana:         int    # Game Changers in "Permanent Fast Mana"; -1 = unlimited
    max_extra_turns:       int    # -1 = unlimited
    allow_two_card_combos: bool
    allow_mld:             bool
    expected_turns:        int | None   # "around N turns of setup before losing"
    # Land tier index: controls which non-basic land types are included
    # 1=basics+Command Tower only, 2=+check lands, 3=standard, 4=full power
    land_power:            int
    # Candidate buffer multiplier for Scryfall searches
    # Lower brackets need bigger buffers because top-ranked cards are often filtered
    search_buffer:         int

    @property
    def label(self) -> str:
        return BRACKET_LABELS[self.bracket]

    @property
    def description(self) -> str:
        return BRACKET_DESCRIPTIONS[self.bracket]


BRACKET_RULES: dict[int, BracketRules] = {
    1: BracketRules(1, 0, 0, 1, False, False, 9, land_power=1, search_buffer=12),
    2: BracketRules(2, 0, 0, 1, False, False, 8, land_power=2, search_buffer=8),
    3: BracketRules(3, 3, 0, 1, False, False, 7, land_power=3, search_buffer=6),
    4: BracketRules(4, 6, 3, -1, True, False, 5, land_power=4, search_buffer=4),
    5: BracketRules(5, -1, -1, -1, True, True, None, land_power=4, search_buffer=4),
}


@dataclass(frozen=True)
class DeckFacts:
    """What the card rules look at. Commanders count: they are part of the deck."""
    game_changers: tuple[str, ...] | list[str] = ()
    extra_turns: int = 0
    mass_land_denial: tuple[str, ...] | list[str] = ()
    # Card-name pairs; None = the combo lookup did not run (assumed neither clean nor dirty).
    two_card_combos: tuple | list | None = ()


def _some(names, k: int = 5) -> str:
    names = sorted(names)
    return ", ".join(names[:k]) + ("..." if len(names) > k else "")


def violations(bracket: int, facts: DeckFacts) -> list[str]:
    """Why the official card rules bar this deck from `bracket`; empty when they don't."""
    r = BRACKET_RULES[bracket]
    gcs = {front_name(n) for n in facts.game_changers}
    fast = fast_mana_of(gcs)
    out: list[str] = []
    if 0 <= r.max_game_changers < len(gcs):
        out.append(f"{len(gcs)} Game Changers ({_some(gcs)}); Bracket {bracket} allows "
                   f"{r.max_game_changers or 'none'}")
    # at Brackets 1-2 the line above already says it: no Game Changers at all
    if r.max_game_changers and 0 <= r.max_fast_mana < len(fast):
        out.append(f"{len(fast)} fast-mana Game Changer{'s' if len(fast) > 1 else ''} ({_some(fast)}); "
                   f"Bracket {bracket} allows {r.max_fast_mana or 'none'}")
    if facts.two_card_combos and not r.allow_two_card_combos:
        more = len(facts.two_card_combos) - 1
        out.append("two-card combo " + " + ".join(facts.two_card_combos[0])
                   + (f" (and {more} more)" if more else "") + f"; Bracket {bracket} allows none")
    if 0 <= r.max_extra_turns < facts.extra_turns:
        out.append(f"{facts.extra_turns} extra turns in the list; Bracket {bracket} decks should not plan "
                   f"to take more than {r.max_extra_turns}")
    if facts.mass_land_denial and not r.allow_mld:
        out.append(f"mass land denial ({_some(facts.mass_land_denial)}); Bracket {bracket} allows none")
    return out


def rules_floor(facts: DeckFacts) -> int:
    """The lowest bracket whose card rules this deck meets. A minimum, never a placement."""
    return next(n for n in sorted(BRACKET_RULES) if not violations(n, facts))


# ── Stateful filter ───────────────────────────────────────────────────────────

class BracketFilter:
    """
    Enforces bracket rules on individual cards while a deck is drafted.
    Stateful: counts the Game Changers, fast mana and extra turns accepted so far. Two-card
    combos are not visible card by card; `bracket_repair` cuts those from the finished list.
    """

    def __init__(self, bracket: int = 3):
        self.rules = BRACKET_RULES.get(bracket, BRACKET_RULES[3])
        self._gc_used = self._fast_used = self._turns_used = 0

    # ── Public ────────────────────────────────────────────────────────────────

    def _cost(self, card: dict) -> tuple[int, int, int]:
        """What a card uses up: (Game Changer slots, fast-mana slots, extra turns)."""
        gc = self._is_game_changer(card)
        name = card.get("name", "")
        return (int(gc), int(gc and front_name(name) in FAST_MANA_GAME_CHANGERS),
                extra_turns_of(name, card.get("oracle_text") or ""))

    def allows(self, card: dict) -> bool:
        """True if this card is permitted, in which case it is charged. A refused card costs
        nothing: every rule is checked before any count moves."""
        r = self.rules
        gc, fast, turns = self._cost(card)
        for cost, used, cap in ((gc, self._gc_used, r.max_game_changers),
                                (fast, self._fast_used, r.max_fast_mana),
                                (turns, self._turns_used, r.max_extra_turns)):
            if cost and cap >= 0 and used + cost > cap:
                return False
        if not r.allow_mld and is_mass_land_denial(card.get("name", ""), card.get("oracle_text") or ""):
            return False
        self._charge(card, +1)
        return True

    def _charge(self, card: dict, sign: int) -> None:
        gc, fast, turns = self._cost(card)
        self._gc_used = max(0, self._gc_used + sign * gc)
        self._fast_used = max(0, self._fast_used + sign * fast)
        self._turns_used = max(0, self._turns_used + sign * turns)

    @staticmethod
    def _is_game_changer(card: dict) -> bool:
        """Scryfall's live flag when the card carries one (None = absent, not False), else the list."""
        gc_field = current_card(card).get("game_changer")
        return bool(gc_field) if gc_field is not None else front_name(card.get("name", "")) in GAME_CHANGERS

    def count_existing(self, cards) -> int:
        """Charge the limits for cards ALREADY in the deck: a refill into an existing list, and the
        commander(s), which count toward the deck's Game Changers like any other card."""
        for card in cards:
            self._charge(card, +1)
        return self._gc_used

    def release(self, cards) -> None:
        """Give back what cards leaving the deck had used."""
        for card in cards:
            self._charge(card, -1)

    def candidate_buffer(self, want: int) -> int:
        return want * self.rules.search_buffer

    @property
    def gc_used(self) -> int:
        return self._gc_used

    @property
    def gc_limit(self) -> int:
        return self.rules.max_game_changers
