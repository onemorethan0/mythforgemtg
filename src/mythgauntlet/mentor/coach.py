"""The coach: a complete, useful answer to each kind of whole-deck question, built without an LLM.

Why (review of real transcripts, 2026-12-21). The mentor's tools could check a claim, but nothing
handed it ADVICE, so the questions players ask most came back empty: "how do I improve this deck"
ended at "I didn't find a measured improvement, run Advise"; "what is my deck weak against" listed
the deck's weakest cards; "my strongest combos" listed Sol Ring; "how do I play it" got no tool at
all; and a draft the gate rejected three times became "I couldn't put together an answer".

Each topic here renders a short brief from what the engine already knows about the deck (the
cached analysis, role counts, exposures, removal coverage, Commander Spellbook, the player's
collection). `chat` hands the brief to the model to put in its own words, and ships the brief
itself when the draft drops its substance, fails the gate, or the model is not running.

What a brief may say:
  * facts about the deck: only from the analysis and counts above;
  * cards to add: legal, in the commander's colours, filling the job the deck is short on, never a
    Game Changer, extra turn, mass land denial or a card the community finds very salty (adding
    one would change the bracket or the mood). Cards the player owns come first; cards they do not
    own are always labelled so. They are picks by JOB, not simulated, and the brief says so;
  * cards to cut: only from the shared cut ranking (ratings/cut_ranking), with its reason;
  * play advice: fixed sentences keyed on a measured exposure. They are ordinary Commander
    practice, name no card, and make no claim about the deck.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from datetime import date
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from mythgauntlet.bracket_rules import (
    BRACKET_DESCRIPTIONS, RULES_DATE, deck_facts, extra_turns_of, is_mass_land_denial, rules_floor,
    violations,
)
from mythgauntlet.config import suite_collection_path
from mythgauntlet.mentor import removal, verdicts
from mythgauntlet.model.card import Card
from mythgauntlet.model.collection import Collection
from mythgauntlet.ratings import advisor, exposure, redundancy
from mythgauntlet.ratings.strength_model import CUTS
from mythgauntlet.semantics import tags

IMPROVE, WEAKNESS, COMBOS, HOWTO, BRACKET, OVERVIEW, TROUBLE = (
    "improve", "weakness", "combos", "howto", "bracket", "overview", "trouble")
TOPICS = (IMPROVE, WEAKNESS, COMBOS, HOWTO, BRACKET, OVERVIEW, TROUBLE)

# --- a complaint in the player's own words -> what it is about --------------------------------
_COMPLAINT = (r"\b(?:keeps?|always|constantly|often|usually|tend\s+to|kept|too\s+(?:many|few)|never|"
              r"a\s+lot|weak|vulnerable|can'?t|cannot|struggl\w*|problem|lose|losing|lost|dies?|runs?\s+out|running\s+out)\b")
_TROUBLE_RES: tuple[tuple[str, re.Pattern], ...] = (
    ("draw", re.compile(r"\bout\s+of\s+(?:gas|cards|steam|things\s+to\s+do)\b|\bempty[- ]handed\b|"
                        r"\bno\s+cards?\s+(?:left\s+)?in\s+(?:my\s+)?hand\b|\btop-?deck\w*\b", re.I)),
    ("mana", re.compile(r"\bmana[- ]?(?:screw\w*|flood\w*|starv\w*)\b|\b(?:color|colour)[- ]?screw\w*\b|"
                        r"\bflood(?:ed|ing)?\s+out\b|\b(?:stuck|short)\s+on\s+(?:lands?|mana)\b|"
                        r"\b(?:enough|many|few)\s+lands\b", re.I)),
    ("wipes", re.compile(r"\b(?:board\s*wipes?|sweepers?|wraths?|boards?\s+(?:gets?\s+)?wiped)\b", re.I)),
    ("commander", re.compile(r"\bcommander\b[^.?!]*\b(?:removed|killed|dies|dying|countered|targeted|"
                             r"exiled|destroyed)\b|\b(?:remove|kill|counter|target|destroy|exile)s?\s+"
                             r"my\s+commander\b", re.I)),
    ("flyers", re.compile(r"\bfl(?:y|i)ers?\b|\bflying\s+creatures?\b", re.I)),
    ("graveyard", re.compile(r"\bgraveyard\s+hate\b|\bexil\w+\s+my\s+graveyard\b", re.I)),
)


def trouble_key(question: str) -> str | None:
    """The complaint a question makes ("I keep losing to board wipes"), or None. A bare mention
    ("which board wipes do I run") is not one."""
    q = verdicts.normalize_apostrophes(question or "")
    if not re.search(_COMPLAINT, q, re.I):
        return None
    return next((k for k, p in _TROUBLE_RES if p.search(q)), None)


# --- which topic a question is about ---------------------------------------------------------
# Whole-deck questions only: a question about one named card, or a rule, is not the coach's (the
# caller passes `names_card`). First match wins, so the narrow topics come before the broad ones.
_DECK = r"(?:my|this|the|our)\s+(?:\w+\s+){0,2}?(?:deck|list|build|brew)"
_TOPIC_RES: tuple[tuple[str, re.Pattern], ...] = (
    (COMBOS, re.compile(
        r"\bcombos?\b(?!\s+with\b)|\binfinite\s+(?:loops?|combos?)\b|"
        r"\bbest\s+synerg\w+\b|\bsynergies\s+(?:in|does|do|are)\b", re.I)),
    (BRACKET, re.compile(
        r"\b(?:what|which)\s+(?:commander\s+)?bracket\b|\bwhy\s+is\s+(?:it|this|my\s+deck)\s+"
        r"(?:a\s+)?bracket\b|\b(?:right|good|ok(?:ay)?|fit|fair|fine|suitable|appropriate|legal|"
        r"allowed|on[- ]level)\b[^.?!]*\b(?:bracket|pod|table|playgroup)\b|"
        r"\btoo\s+(?:strong|weak|powerful|good|slow|fast)\s+for\b|\bpower\s+level\b|"
        r"\b(?:lower|raise|get|drop|move|bring)\b[^.?!]*\b(?:to|into|down\s+to|up\s+to)\s+"
        r"(?:a\s+)?bracket\b", re.I)),
    (WEAKNESS, re.compile(
        r"\bweak(?:ness(?:es)?)?\s+(?:to|against|vs\.?|versus)\b|\bvulnerable\b|"
        r"\b(?:biggest|main|worst|greatest)\s+(?:weakness|weak\s+spot|threat|problem)\b|"
        r"\bwhat\s+(?:beats|stops|hoses|counters|shuts\s+down)\s+(?:me|my|this|it)\b|"
        r"\bmatch-?ups?\b|\bstruggles?\s+(?:with|against)\b|"
        r"\bwhat\s+should\s+i\s+(?:watch\s+out|look\s+out|worry)\b", re.I)),
    (HOWTO, re.compile(
        r"\bhow\s+(?:do|should|would|can)\s+(?:i|you)\s+(?:best\s+)?(?:play|pilot|run|use|win\s+with)\s+"
        r"(?:it|" + _DECK + r")\b|\bgame\s*plan\b|\bopening\s+hands?\b|\bmulligan\w*\b|"
        r"\bhow\s+(?:does|do)\s+(?:it|" + _DECK + r"|i)\s+(?:actually\s+|usually\s+)?win\b|"
        r"\bwin\s*con(?:dition)?s?\b|\b(?:early|first\s+few|opening)\s+turns\b|"
        r"\bpilot(?:ing)?\s+(?:it|" + _DECK + r")\b", re.I)),
    (IMPROVE, re.compile(
        r"\bimprov\w*\b|\bupgrad\w*\b|\b(?:make|making)\s+(?:it|" + _DECK + r")\s+(?:\w+\s+)?better\b|"
        r"\bwhat\s+(?:\w+\s+){0,2}?(?:should|could|would|can|do)\s+(?:i|you)\s+(?:\w+\s+){0,2}?"
        r"(?:add|change|cut|swap|replace|buy|pick\s+up|work\s+on|fix)\b|"
        r"\b(?:what'?s|what\s+is)\s+(?:missing|lacking)\b|"
        r"\bwhat\s+(?:is|does)\s+" + _DECK + r"\s+(?:missing|lacking|lack|need)\b|"
        r"\b(?:keep|always|constantly)\s+los(?:e|ing)\b|\bnext\s+steps?\b|"
        r"\b(?:any\s+)?(?:suggestions?|advice|tips|recommend\w*)\b[^.?!]*\b(?:deck|list|build)\b", re.I)),
    (OVERVIEW, re.compile(
        r"\b(?:do(?:es)?|is)\b[^.?!]*\b(?:well|good\s+at|poorly|bad\s+at)\b|\bstrengths?\b|"
        r"\bscout\w*\b|\b(?:thoughts|opinion|overview|summary|rundown)\b|"
        r"\bwhat\s+do\s+you\s+think\b|\bis\s+" + _DECK + r"\s+(?:any\s+)?good\b|"
        r"\b(?:rate|review|analy[sz]e|assess|evaluate|describe)\s+" + _DECK + r"\b|"
        r"\btell\s+me\s+about\s+" + _DECK + r"\b", re.I)),
)
# Questions other parts of the mentor answer better, whatever else they mention: a stated axis goal
# has its measured swap path, card counts have the role table, weakest CARDS the verdicts list.
_NOT_COACH_RE = re.compile(
    r"\b(?:faster|quicker|speed(?:ing)?\s+up|more\s+(?:resilien\w*|consisten\w*|interacti\w*))\b|"
    r"\b(?:weakest|worst|strongest|best|under-?perform\w*)\s+(?:\w+\s+)?cards?\b|"
    r"\bneeds?\s+(?:the\s+)?most\b|\brules?\b|\bruling\b|\boracle\s+text\b|\bsalty?\b", re.I)


def topic_for(question: str, names_card: bool = False) -> str | None:
    """The coach topic a question is about, or None when another path answers it better."""
    q = verdicts.normalize_apostrophes(question or "")
    if names_card or not q.strip():
        return None
    if trouble_key(q) and not re.search(r"\brules?\b|\bhow\s+many\b", q, re.I):
        return TROUBLE
    for topic, pattern in _TOPIC_RES:
        if pattern.search(q):
            return None if topic != COMBOS and _NOT_COACH_RE.search(q) else topic
    return None


def topics_in(question: str) -> list[str]:
    """Every topic a question touches, in the order it is asked ("what does it do well, and what
    should I cut"): one brief is not the whole answer to two."""
    q = verdicts.normalize_apostrophes(question or "")
    hits = [(m.start(), t) for t, p in _TOPIC_RES if (m := p.search(q))]
    return [t for _pos, t in sorted(hits)]


def asked_bracket(question: str) -> int | None:
    m = re.search(r"\bbracket\s*([1-5])\b|\bB([1-5])\b", question or "", re.I)
    return int(m.group(1) or m.group(2)) if m else None


# --- the brief -------------------------------------------------------------------------------

@dataclass
class Brief:
    topic: str
    text: str
    # Names or phrases a rewrite must keep: the substance of the answer. See `covers`.
    anchors: list[str] = field(default_factory=list)
    card_names: set[str] = field(default_factory=set)
    not_owned: list[str] = field(default_factory=list)
    facts: dict = field(default_factory=dict)
    whole_names: list[str] = field(default_factory=list)    # names with a comma, see `covers`


COVER_SHARE = 0.6


def covers(draft: str, brief: Brief) -> bool:
    """Whether a rewrite kept enough of the brief's substance to stand in for it, and never
    presents a card the player does not own without saying so."""
    body = verdicts.normalize_apostrophes(draft or "").casefold()
    if not body.strip():
        return False
    for name in brief.not_owned:
        if name.casefold() in body and not re.search(
                r"\b(?:don't own|do not own|not own|not in your collection|don't have|"
                r"isn't in your collection|aren't in your collection|to buy|pick up|picking up|"
                r"unowned|outside your collection)\b", body):
            return False
    for name in brief.whole_names:
        # "Smaug or Wicked Worm": one card's name broken into two cards
        tail = name.split(", ", 1)[1].casefold()
        if tail in body.replace(name.casefold(), ""):
            return False
    if not brief.anchors:
        return True
    kept = sum(a.casefold() in body for a in brief.anchors)
    return kept >= COVER_SHARE * len(brief.anchors)


# --- shared pieces ---------------------------------------------------------------------------

def _join(items: Iterable[str], word: str = "and") -> str:
    xs = list(items)
    if len(xs) < 2:
        return "".join(xs)
    if len(xs) > 2 and any("," in x for x in xs):     # "High Score, Mikey & Leo, Chaos & Order"
        return "; ".join(xs[:-1]) + f"; {word} " + xs[-1]
    return ", ".join(xs[:-1]) + f" {word} " + xs[-1]


def _n(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else many or one + 's'}"


_ROLE_WORDS = {   # role -> (singular, plural) as a player says it
    "ramp": ("ramp card", "ramp cards"),
    "draw": ("card-draw spell or engine", "card-draw cards"),
    "removal": ("removal spell", "removal spells"),
    "noncreature_removal": ("answer to artifacts or enchantments",
                            "answers to artifacts or enchantments"),
    "wipe": ("board wipe", "board wipes"),
    "counterspell": ("counterspell", "counterspells"),
    "finisher": ("finisher", "finishers"),
    "tutor": ("tutor", "tutors"),
}
_ROLE_WHY = {
    "draw": "without it you run out of things to do once your opening hand is spent",
    "ramp": "it gets your commander and your bigger spells out before the table is set up",
    "removal": "you need a way to stop the one creature that is about to beat you",
    "noncreature_removal": "some problems are artifacts or enchantments your creature removal "
                           "cannot touch",
    "wipe": "it is how you come back when someone else's board has run away with the game",
    "finisher": "you want a card that turns a good board or a lot of mana into an actual win",
}
# tutors make games samey and counterspells are a taste, so being short of either is not a problem
# to fix at a casual table
_COACHED_ROLES = tuple(_ROLE_WHY)

def _interactive(card: Card) -> bool:
    fx = tags.analyze(card)
    return bool(fx.removal or fx.noncreature_removal)


_PROTECT_ONE_RE = re.compile(
    r"(?:equipped|enchanted) (?:creature|permanent) (?:has|gets|gains)[^.]*\b(?:hexproof|shroud|indestructible|ward)\b|"
    r"\btarget (?:creature|permanent|legendary creature)s? you control[^.]*\b(?:gains?|phases? out)\b"
    r"(?:[^.]*\b(?:hexproof|indestructible|protection from)\b)?|"
    r"\bcommanders? you control[^.]*\b(?:hexproof|indestructible)\b", re.I)
_PROTECT_WORD_RE = re.compile(r"hexproof|shroud|indestructible|ward\b|protection from|phases? out", re.I)
_SURVIVE_WIPE_RE = re.compile(
    # the whole board only: "Commander creatures you control" (Bastion Protector) is one card
    r"(?:^|[.,:;—•]\s*|\b(?:other|and|all|then)\s+)(?:creatures|permanents) you control "
    r"(?:gain|have|get)[^.]*\bindestructible\b|"
    r"\b(?:all |any number of )?(?:creatures|permanents)[^.]* you control phase out\b", re.I | re.M)

_MAX_MANA = 6       # a seven-drop is no fix for a problem that comes up on turn five
_SALT_MAX = 1.5     # EDHREC community salt; Counterspell 0.96, Sol Ring 1.59


def protects_one(card: Card) -> bool:
    text = card.oracle_text or ""
    m = _PROTECT_ONE_RE.search(text)
    return bool(m and _PROTECT_WORD_RE.search(m.group(0)))


def survives_wipe(card: Card) -> bool:
    return bool(_SURVIVE_WIPE_RE.search(card.oracle_text or ""))


class _Shelf:
    """Cards this deck could add: the player's own first, then popular ones they do not own."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.lift = getattr(ctx, "lift", None) or {}
        self.in_deck = {c.name for c, _ in ctx.resolved.cards} | {
            c.name for c in ctx.resolved.commanders}
        self.identity = advisor._commander_identity(ctx.resolved)
        self.used: set[str] = set()
        from mythgauntlet.data.salt import load_salt
        self.salt = load_salt()
        self.collection_read = False
        self._owned: list[Card] = []
        path = suite_collection_path()
        if path.exists():
            try:
                self._owned = advisor.owned_candidates(
                    ctx.card_db, ctx.resolved, Collection.load(path))
                self.collection_read = True
            except (OSError, UnicodeDecodeError):
                pass
        self._everything: list[Card] | None = None

    def synergy(self, card: Card) -> float:
        return float(self.lift.get(redundancy._normalize_lift_name(card.name), 0.0))

    def _friendly(self, card: Card) -> bool:
        if card.is_land or card.game_changer or card.mana_value > _MAX_MANA or not advisor._is_legal_candidate(card, self.identity):
            return False
        if extra_turns_of(card.name, card.oracle_text) or is_mass_land_denial(
                card.name, card.oracle_text):
            return False
        return self.salt is None or (self.salt.get(card) or 0.0) <= _SALT_MAX

    def _pick(self, pool: Iterable[Card], fits: Callable[[Card], bool], k: int,
              by_job: bool = False) -> list[Card]:
        seen, hits = set(), []
        for c in pool:
            if (c.name in seen or c.name in self.in_deck or c.name in self.used
                    or not self._friendly(c) or not fits(c)):
                continue
            seen.add(c.name)
            hits.append(c)
        # `by_job`: for an answer or a mana rock the most played card is the better pick, whoever
        # the commander is. Otherwise synergy leads, and only a positive one orders: a negative
        # one marks a generic staple, not a bad card.
        hits.sort(key=lambda c: (0.0 if by_job else -max(self.synergy(c), 0.0),
                                 c.edhrec_rank or 10**9, c.name))
        out = hits[:k]
        self.used.update(c.name for c in out)
        return out

    def has(self, fits) -> bool:
        return any(c.name not in self.in_deck and self._friendly(c) and fits(c)
                   for c in self._owned)

    def owned(self, fits, k: int = 3, by_job: bool = False) -> list[Card]:
        return self._pick(self._owned, fits, k, by_job)

    def others(self, fits, k: int = 2, by_job: bool = False) -> list[Card]:
        if self._everything is None:
            mine = {c.name for c in self._owned}
            uniq = {c.name: c for c in self.ctx.card_db._by_name.values()}
            # popular cards only: an obscure card nobody plays is no advice
            self._everything = [c for c in uniq.values() if c.name not in mine
                                and (c.edhrec_rank or 10**9) <= 3000]
        return self._pick(self._everything, fits, k, by_job)


def _some(names: Iterable[str], k: int = 4) -> str:
    """Up to `k` names, marked "such as" when there are more, so a list never looks complete."""
    xs = list(names)
    return ("such as " if len(xs) > k else "") + _join(xs[:k])


def _label(card: Card) -> str:
    return f"{card.name} ({card.mana_value} mana)"


_BY_JOB_ROLES = frozenset({"ramp", "removal", "noncreature_removal", "wipe"})


def answers(card: Card, *types: str) -> bool:
    """A spot answer that can hit ANY permanent of every one of these types, read from its own
    text (mentor/removal): an artifact-only answer is no help against an enchantment."""
    cov = removal.coverage_for_cards([card])
    if not any(r["kind"] == "spot" for r in cov["cards"]):
        return False
    free = cov["unrestricted_answers_by_type"]
    return all(free.get(t) for t in types)


def _fits_role(role: str, lens) -> Callable[[Card], bool]:
    def has(c):
        return role in redundancy.roles_for(c, lens)
    if role == "removal":
        return lambda c: has(c) and answers(c, "creature")
    if role == "noncreature_removal":
        # a flexible answer (Vindicate) does this job too, though its role is plain removal
        return lambda c: (has(c) or "removal" in redundancy.roles_for(c, lens)) and (
            answers(c, "artifact") or answers(c, "enchantment"))
    if role == "draw":
        # Mind Stone and Commander's Sphere do draw, but nobody short on cards wants a mana rock
        return lambda c: has(c) and "ramp" not in redundancy.roles_for(c, lens)
    return has


def _blocks_well(card: Card) -> bool:
    """A flying or reach blocker with a body (Birds of Paradise trades with nothing)."""
    try:
        return exposure.blocks_flyers(card) and int(card.power or 0) >= 1 \
            and int(card.toughness or 0) >= 2
    except ValueError:
        return False


def _options(b: Brief, shelf: _Shelf, fits, what: str, by_job: bool = False) -> str:
    """One sentence of cards to try for a job: owned first, others only to fill the gap."""
    mine = shelf.owned(fits, by_job=by_job)
    more = shelf.others(fits, by_job=by_job) if len(mine) < 2 else []
    b.card_names.update(c.name for c in mine + more)
    b.anchors.extend(c.name for c in (mine or more)[:2])
    parts = []
    if mine:
        parts.append(f"From your collection, try {_join([_label(c) for c in mine], 'or')}.")
    elif not shelf.collection_read:
        parts.append("I couldn't read your collection, so I can't say which you own.")
    else:
        parts.append(f"You don't own a spare {what} in these colours.")
    if more:
        b.not_owned.extend(c.name for c in more)
        parts.append(f"Popular choices {'not in your collection' if shelf.collection_read else 'to look for'}: "
                     f"{_join([_label(c) for c in more])}.")
    return " ".join(parts)


# exposure key -> (what it means at the table, what kind of card helps, card test or None)
_FIXES: dict[str, tuple[str, str, Callable[[Card], bool] | None]] = {
    "commander": ("Don't run your commander out into open mana if you can wait a turn and hold up "
                  "protection.", "way to protect your commander", protects_one),
    "wipes": ("Once you are clearly ahead, stop adding creatures and keep a couple in hand, so a "
              "wipe doesn't take everything.", "card that keeps your board through a wipe",
              survives_wipe),
    "flyers": ("Save removal for the evasive attacker, since you can't block it.",
               "creature with flying or reach", _blocks_well),
    "graveyard": ("Use the graveyard as you fill it instead of saving it all for one big turn, and "
                  "keep an answer for the card that would exile it.", "", None),
    "artifacts": ("Don't lean on mana rocks alone: keep making land drops, and trade a rock or two "
                  "for land-based ramp if your colours allow it.", "", None),
    "enchantments": ("Spread your key enchantments over several turns, so one sweeper doesn't "
                     "catch them all.", "", None),
    "mana_base": ("Fetch or play your basics first, and swap a few nonbasic lands for basics if "
                  "your group plays land hate.", "", None),
    "single_combo": ("Have a normal way to win as well, and don't start the combo into open mana.",
                     "", None),
    "speed": ("Spend the early turns on ramp and cheap blockers, and use removal on the fastest "
              "player first.", "cheap ramp card",
              lambda c: c.mana_value <= 2 and "ramp" in redundancy.roles_for(c)),
}


def _sentence(text: str) -> str:
    text = text.strip().rstrip(".")
    return text[:1].upper() + text[1:] + "."


# The well-known sweepers ratings/exposure names as examples of the hate a deck is weak to.
_HATE_EXAMPLES = ("Rest in Peace", "Vandalblast", "Back to Nature", "Blood Moon")


_EXPOSURE_WORD = {"wipes": "wipe", "flyers": "flying", "speed": "fast", "mana_base": "nonbasic",
                  "commander": "commander", "graveyard": "graveyard", "artifacts": "artifact",
                  "enchantments": "enchantment"}


def _cap_exposure(b: Brief, e) -> str:
    """An exposure row as a sentence (the rows are written as fragments)."""
    b.anchors.append(_EXPOSURE_WORD.get(e.key, "combo"))
    t = e.text
    b.card_names.update(n for n in _HATE_EXAMPLES if n in t)
    b.card_names.update(n for n in e.evidence if not n.startswith("+"))
    return _sentence("The deck " + t if t.split(" ", 1)[0] in ("leans", "loses") else t)


def _cut_reason(cut, several: bool) -> str:
    if cut.kind == "surplus":
        one, many = _ROLE_WORDS.get(cut.role, (cut.role, f"{cut.role} cards"))
        spare = cut.role_cards - cut.card_target
        return (f"you run {_n(cut.role_cards, one, many)} and about {cut.card_target} is typical, "
                + (f"so you can spare {'one of them' if spare == 1 else 'a couple'}" if several
                   else "so you can spare one"))
    if cut.kind == "drag":
        return ("in test games the deck wins slightly later when it draws "
                + ("them" if several else "it"))
    return f"drawing {'them' if several else 'it'} makes no measurable difference in test games"


def _cut_lines(ctx, tools, b: Brief, k: int = 3) -> str:
    """The shared ranking's first cuts, minus any card doing a job this deck is told it needs
    (cutting a Curator's Ward right after "protect your commander" contradicts itself)."""
    needed = [_FIXES[e.key][2] for e in tools._analysis_for(ctx).exposure or []
              if e.key in _FIXES and _FIXES[e.key][2]]
    cards = {c.name: c for c, _ in ctx.resolved.cards}
    cuts = [c for c in tools._ranking_for(ctx).cuts
            if not any(fits(cards[c.name]) for fits in needed)
            # test games can't show what a tutor or a Game Changer is worth at a real table
            and not cards[c.name].game_changer
            and "tutor" not in redundancy.roles_for(cards[c.name])][:k]
    if not cuts:
        return ("No card stands out as a cut: everything is either part of the plan or filling a "
                "job you need, so make room with your least favourite card.")
    b.card_names.update(c.name for c in cuts)
    b.anchors.extend(c.name for c in cuts[:2])
    grouped: dict[tuple, list] = {}
    for c in cuts:
        grouped.setdefault((c.kind, c.role if c.kind == "surplus" else None), []).append(c)
    return "Easiest cards to take out: " + "; ".join(
        f"{_join([c.name for c in cs])} ({_cut_reason(cs[0], len(cs) > 1)})"
        for cs in grouped.values()) + "."


_GAP_SHARE = 0.25   # one card short of eleven is noise, not something to work on


def _role_gaps(summary: dict) -> list[dict]:
    rows = [r for r in summary["rows"] if r["role"] in _COACHED_ROLES
            and r["short_by"] >= _GAP_SHARE * r["card_target"] and r["short_by"] > 0]
    return sorted(rows, key=lambda r: (-(r["short_by"] / r["card_target"]), -r["short_by"],
                                       _COACHED_ROLES.index(r["role"])))


def _gap_line(b: Brief, shelf: _Shelf, lens, row: dict) -> str:
    one, many = _ROLE_WORDS[row["role"]]
    have = "no " + many if row["cards"] == 0 else "only " + _n(row["cards"], one, many)
    return (f"More {'card draw' if row['role'] == 'draw' else many}. You run {have}, and about {row['card_target']} is typical; "
            f"{_ROLE_WHY[row['role']]}. " + _options(
                b, shelf, _fits_role(row["role"], lens), one, row["role"] in _BY_JOB_ROLES))


def _numbered(lines: list[str]) -> str:
    return "\n\n".join(f"{i}. {t}" for i, t in enumerate(lines, 1))


# --- topics ----------------------------------------------------------------------------------

def _measured_swaps(ctx, b: Brief) -> str:
    """Swaps a full Advise search already measured for this deck, best first."""
    out = []
    for entry in (ctx.advice or {}).values():
        res = entry.get("result") if isinstance(entry, dict) else None
        for s in (res or {}).get("suggestions") or []:
            if isinstance(s, dict) and s.get("add") and s.get("cut"):
                axis = s.get("axis") or res.get("axis")
                pair = (s["add"], s["cut"], axis)
                if pair not in out:
                    out.append(pair)
    if not out:
        return ""
    out = out[:2]
    b.card_names.update(n for a, c, _ in out for n in (a, c))
    b.anchors.append(out[0][0])
    return ("Already tested by your Advise search: " + "; ".join(
        f"{a} in for {c}" + (f" (measured on {ax})" if ax else "") for a, c, ax in out) + ".")


def _improve(ctx, tools, question: str) -> Brief:
    b = Brief(IMPROVE, "")
    a, lens = tools._analysis_for(ctx), tools._lens_for(ctx)
    summary = tools.tool_get_deck_stats(ctx).data["role_summary"]
    shelf = _Shelf(ctx)
    steps: list[str] = []
    for row in _role_gaps(summary)[:2]:
        steps.append(_gap_line(b, shelf, lens, row))
    for e in a.exposure or []:
        if len(steps) >= 3 or e.key not in _FIXES:
            continue
        tip, what, fits = _FIXES[e.key]
        if fits is None:        # nothing to add for it: that is play advice, not an upgrade
            continue
        steps.append(_cap_exposure(b, e) + " " + _options(b, shelf, fits, what))
    if len(steps) < 3:
        # the measured drivers of the axis that sits lowest among decks of its bracket
        prof = tools.tool_get_power_profile(ctx).data
        low = [ax for ax in ("consistency", "interaction") if ((prof.get("axes") or {}).get(ax, {})
               .get("vs_bracket") or {}).get("standing") == "bottom_quarter"]
        for ax in low[:3 - len(steps)]:
            levers = tools.tool_diagnose_axis(ctx, ax).data.get("levers") or []
            if levers:
                steps.append(f"{ax.capitalize()} is in the bottom quarter for decks of its bracket. "
                             + levers[0])
    if steps:
        head = ("Here is what I would work on first, most important at the top:" if len(steps) > 1
                else "One thing stands out:")
        body = _numbered(steps)
    else:
        head, body = ("Nothing important is missing: the deck has about the usual number of cards "
                      "for every job and no unusual weak spot. From here it is fine-tuning."), ""
    fav = [c for c in shelf.owned(lambda c: shelf.synergy(c) >= 0.10, 3)]
    extra = ""
    if fav:
        b.card_names.update(c.name for c in fav)
        b.anchors.append(fav[0].name)
        extra = (f"You also own {_join([c.name for c in fav])}, which players run with this "
                 "commander noticeably more often than with others (EDHREC).")
    tail = ("The cards to add are picked by the job they do, not simulated: run Advise on the deck "
            "page to test a swap before you commit.")
    b.text = "\n\n".join(x for x in (head, body, extra, _cut_lines(ctx, tools, b),
                                     _measured_swaps(ctx, b), tail) if x)
    b.facts = {"role_gaps": _role_gaps(summary), "exposures": [e.key for e in a.exposure or []]}
    return b


def _weakness(ctx, tools, question: str) -> Brief:
    b = Brief(WEAKNESS, "")
    a = tools._analysis_for(ctx)
    shelf = _Shelf(ctx)
    lines: list[str] = []
    for e in (a.exposure or [])[:4]:
        tip, what, fits = _FIXES.get(e.key, ("", "", None))
        line = _cap_exposure(b, e)
        named = [n for n in e.evidence if not n.startswith("+") and n not in line]
        if named and e.key in ("graveyard", "enchantments"):
            line = line[:-1] + f". Yours include {_join(named[:3])}."
        if tip:
            line += " " + tip
        if fits is not None:
            line += " " + _options(b, shelf, fits, what)
        lines.append(line)
    cov = tools.tool_removal_coverage(ctx).data
    gone = [t for t in cov["no_answer_for"] if t in ("creature", "artifact", "enchantment")]
    if gone:
        plural = _join([t + "s" for t in gone], "or")

        def covers_all(c):
            return _interactive(c) and answers(c, *gone)

        def covers_some(c):
            return _interactive(c) and any(answers(c, t) for t in gone)
        # one card for the whole gap when there is one, else a card for part of it
        fits = covers_all if shelf.has(covers_all) else covers_some
        b.anchors.append(gone[0])
        lines.append(f"You have nothing that removes {plural}, so one that hurts you stays. "
                     + _options(b, shelf, fits,
                                f"answer to {plural}", by_job=True))
    matchups = []
    report = (ctx.scout or {}).get("report") if isinstance(ctx.scout, dict) else None
    if isinstance(report, dict):
        matchups = [w["text"] for w in report.get("weak_against") or []
                    if isinstance(w, dict) and w.get("source") == "matchup"][:2]
        for t in matchups:
            b.card_names.update(tools.names_in_text(ctx, t))
    if lines:
        head = "The things most likely to beat this deck:" if len(lines) > 1 else \
            "One weak spot stands out:"
        body = _numbered(lines)
    else:
        res = a.resilience.resilience_score if a.resilience else None
        head = ("I found no unusual weak spot. It doesn't lean on the graveyard, on one card or on "
                "one permanent type more than most decks do"
                + (f", and it keeps about {res:.0f}% of its pressure after a board wipe"
                   if res is not None else "") + ".")
        lo = [r for r in _role_gaps(tools.tool_get_deck_stats(ctx).data["role_summary"])][:1]
        body = ("The nearest thing to one: " + _gap_line(b, shelf, tools._lens_for(ctx), lo[0])
                if lo else "")
    m = ("In test duels it did worst here: " + "; ".join(t.rstrip(".") for t in matchups) + "."
         if matchups else "")
    b.text = "\n\n".join(x for x in (head, body, m) if x)
    b.facts = {"exposures": [{"key": e.key, "evidence": e.evidence} for e in a.exposure or []],
               "no_answer_for": gone}
    return b


_RESULT_ORDER = (r"win the game|loses the game", r"damage|lifeloss|life loss|mill", r"turns|combat",
                 r"mana|tokens|draw", r"")


def _plain_result(combo) -> str:
    """What the combo does, its most decisive result first, in words (no ETB / LTB)."""
    feats = sorted(combo.produces, key=lambda f: next(
        i for i, p in enumerate(_RESULT_ORDER) if re.search(p, f, re.I)))
    text = _join([f[:1].lower() + f[1:] for f in feats[:2]]) or "a combo"
    text = re.sub(r"\bETB\b", "enters-the-battlefield triggers", text)
    text = re.sub(r"\bLTB\b", "leaves-the-battlefield triggers", text)
    return text


def _plain_lens(reason: str, who: str) -> str:
    """The commander lens's reason, as a player would say it about several cards."""
    said = []
    for bit in reason.rstrip(".").split("; "):
        if bit.endswith("is dealt this damage"):
            said.append(f"they damage {who}, which triggers it")
        elif "survives this" in bit:
            said.append(f"{who} survives them")
        elif bit.endswith("pays off your creatures dying"):
            said.append(f"{who} triggers when your creatures die")
        elif bit:
            said.append(bit)
    return "; ".join(said)


def _combos(ctx, tools, question: str) -> Brief:
    b = Brief(COMBOS, "")
    from mythgauntlet.data import spellbook
    report = tools.combo_report(ctx)
    parts: list[str] = []
    if report is None:
        parts.append("I couldn't reach Commander Spellbook, so I can't say which combos are in the "
                     "list; that is not the same as there being none.")
    else:
        hits = sorted((c for c in report.included if spellbook.is_winning_combo(c)
                       and not c.templates), key=lambda c: (len(c.cards), -(c.popularity or 0)))
        barred = {frozenset(p) for p in spellbook.two_card_rule_combos(report)}
        if hits:
            lines = []
            for c in hits[:3]:
                b.card_names.update(c.cards)
                b.anchors.append(c.cards[0])
                line = f"{_join(c.cards)}: {_plain_result(c)}."
                if frozenset(c.cards) in barred:
                    line += (" This is a two-card combo, which Brackets 1 to 3 don't allow, so ask "
                             "your table first.")
                lines.append(line)
            count = f"{len(hits)} game-ending {'combo' if len(hits) == 1 else 'combos'}"
            parts.append(f"Your deck holds {count} (from Commander Spellbook)"
                         + (", the most compact being:" if len(hits) > 3 else ":"))
            parts.append(_numbered(lines))
        else:
            parts.append("There is no game-ending combo in the list (checked with Commander "
                         "Spellbook), so this deck wins by playing its cards well together.")
            b.anchors.append("combo")
        in_deck = {spellbook.normalize_name(c.name) for c, _ in ctx.resolved.cards} | {
            spellbook.normalize_name(c.name) for c in ctx.resolved.commanders}
        near = []
        for c in sorted(report.almost_included, key=lambda c: -(c.popularity or 0)):
            miss = c.missing_from(in_deck)
            # a two-card combo is not something to add to a Bracket 1-3 deck
            if len(miss) == 1 and len(c.cards) >= 3 and not c.templates \
                    and spellbook.is_winning_combo(c):
                near.append((c, miss[0]))
        if near:
            c, miss = near[0]
            b.card_names.update(c.cards)
            parts.append(f"You are one card short of another: {miss} would complete "
                         f"{_join([x for x in c.cards if x != miss])} ({_plain_result(c)}). "
                         "Worth it only if your group enjoys combo finishes.")
    lens = tools._lens_for(ctx)
    cards = {c.name: c for c, _ in ctx.resolved.cards if not c.is_land}
    flagged = [n for n in cards if lens is not None and n in lens.flagged(cards.values())]
    who = _join([c.name for c in ctx.resolved.commanders])
    if flagged:
        shelf = _Shelf(ctx)
        flagged.sort(key=lambda n: (-shelf.synergy(cards[n]), cards[n].edhrec_rank or 10**9, n))
        by_reason: dict[str, list[str]] = {}
        for n in flagged[:6]:
            by_reason.setdefault(_plain_lens(lens.facts_for(cards[n]).reason, who), []).append(n)
        b.card_names.update(flagged[:6])
        b.anchors.extend(flagged[:2])
        parts.append(f"Cards that work directly with {who}: " + "; ".join(
            _join(ns) + (f" ({why})" if why else "") for why, ns in by_reason.items()) + ".")
    else:
        shelf = _Shelf(ctx)
        top = sorted((c for c in cards.values() if shelf.synergy(c) >= 0.15),
                     key=lambda c: -shelf.synergy(c))[:5]
        if top:
            b.card_names.update(c.name for c in top)
            b.anchors.extend(c.name for c in top[:2])
            parts.append(f"The cards in your list that players most associate with {who} (EDHREC): "
                         f"{_join([c.name for c in top])}. Those are the ones to build around and "
                         "protect.")
    b.card_names.update(c.name for c in ctx.resolved.commanders)
    b.text = "\n\n".join(parts)
    return b


def _howto(ctx, tools, question: str) -> Brief:
    b = Brief(HOWTO, "")
    a = tools._analysis_for(ctx)
    r, lens = a.report, tools._lens_for(ctx)
    who = _join([c.name for c in ctx.resolved.commanders]) or "your commander"
    b.card_names.update(c.name for c in ctx.resolved.commanders)
    deck = [c for c, _ in ctx.resolved.cards if not c.is_land]
    lines = []
    ramp = sorted((c for c in deck if "ramp" in redundancy.roles_for(c, lens) and c.mana_value <= 2),
                  key=lambda c: (c.mana_value, c.edhrec_rank or 10**9))
    keep = "Opening hand: keep three or four lands and something to do early."
    if ramp:
        b.card_names.update(c.name for c in ramp[:3])
        b.anchors.append(ramp[0].name)
        keep += (f" The best early plays are your {_n(len(ramp), 'cheap ramp card')}, such as "
                 f"{_join([c.name for c in ramp[:3]])}.")
    lines.append(keep)
    if r.avg_commander_turn:
        lines.append(f"Early turns: ramp and set up. {who} usually comes down around turn "
                     f"{r.avg_commander_turn:.0f} in test games.")
    engines = sorted((c for c in deck if tags.analyze(c).engine_draw),
                     key=lambda c: c.edhrec_rank or 10**9)[:3]
    if engines:
        b.card_names.update(c.name for c in engines)
        b.anchors.append(engines[0].name)
        lines.append(f"Middle turns: land a card that keeps your hand full ({_join([c.name for c in engines], 'or')}), "
                     "then spend removal only on what actually stops you or is about to kill you.")
    fin = [c for c in deck if "finisher" in redundancy.roles_for(c, lens)][:3]
    kill = r.avg_kill_turn
    how = f"Closing: the plan is {a.insight.archetype.lower()}." if a.insight else "Closing:"
    if fin:
        b.card_names.update(c.name for c in fin)
        b.anchors.append(fin[0].name)
        them = "them until they" if len(fin) > 1 else "it until it"
        how += (f" The {'cards that end games are' if len(fin) > 1 else 'card that ends games is'} "
                f"{_join([c.name for c in fin])}; hold {them} can win or you can protect "
                f"{'them' if len(fin) > 1 else 'it'}.")
    if kill:
        how += (f" With nobody stopping it, it finishes one opponent around turn {kill:.0f}; a real "
                "table takes longer.")
    lines.append(how)
    if a.exposure:
        tips = [_FIXES[e.key][0] for e in a.exposure if e.key in _FIXES][:1]
        lines += [f"Watch out: {_cap_exposure(b, e)} {tips[0]}"
                  for e in [e for e in a.exposure if e.key in _FIXES][:1]]
    b.text = "\n\n".join(lines)
    b.facts = {"archetype": a.insight.archetype if a.insight else None}
    return b


def _plain_rule(violation: str) -> str:
    return re.sub(r"\b1 Game Changers\b", "1 Game Changer", violation)


def _placement(ctx, tools):
    """(bracket, deck facts, combo report or None): ONE number for every topic. The cached
    analysis runs without the combo lookup, so the floors a combo sets are applied here."""
    from mythgauntlet.data import spellbook
    report = tools.combo_report(ctx)
    pairs = spellbook.two_card_rule_combos(report) if report is not None else []
    facts = deck_facts(list(ctx.resolved.cards), list(ctx.resolved.commanders), pairs)
    here = max(tools._analysis_for(ctx).bracket.bracket, rules_floor(facts))
    if report is not None and any(spellbook.is_winning_combo(c) and not c.templates
                                  for c in report.included):
        here = max(here, 3)
    return here, facts, report


def _bracket(ctx, tools, question: str) -> Brief:
    b = Brief(BRACKET, "")
    a = tools._analysis_for(ctx)
    est = a.bracket
    here, facts, report = _placement(ctx, tools)
    pairs = facts.two_card_combos
    asked = asked_bracket(question)
    rules = date.fromisoformat(RULES_DATE).strftime("%B %Y")
    parts = [f"I'd call this a Bracket {here} deck under the {rules} rules. "
             f"Bracket {here}: {BRACKET_DESCRIPTIONS[here]}"]
    b.anchors.append(f"bracket {here}")
    why = []
    barred = here > 1 and here == rules_floor(facts) and violations(here - 1, facts)
    if barred:      # the card rules decide it: say which cards, and what the rest plays like
        why.append(f"the card rules keep it out of Bracket {here - 1}: "
                   + "; ".join(_plain_rule(v) for v in barred))
    if facts.game_changers:
        b.card_names.update(facts.game_changers)
        b.anchors.append(facts.game_changers[0])
        if not barred:
            why.append(f"it runs {_n(len(facts.game_changers), 'Game Changer')} "
                       f"({_join(facts.game_changers[:6])})")
    if pairs:
        b.card_names.update(n for p in pairs for n in p)
        b.anchors.append(pairs[0][0])
        if not barred:
            why.append(f"it holds the two-card combo {_join(pairs[0])}")
    if facts.mass_land_denial:
        b.card_names.update(facts.mass_land_denial)
        if not barred:
            why.append(f"it has mass land denial ({_join(facts.mass_land_denial[:3])})")
    if not why:
        why.append("it breaks none of the card rules, so this comes from how fast and strong it "
                   "measures")
        if est.floor > est.rules_floor:
            why[-1] = ("it breaks none of the card rules, but it can win in one big spell turn, "
                       "which players expect from Bracket 3 up")
    if a.report.avg_kill_turn:
        why.append(f"with nobody stopping it, it kills one opponent around turn "
                   f"{a.report.avg_kill_turn:.0f}")
    parts.append(_sentence("Why: " + "; ".join(why)))
    if barred and est.strength_score is not None:
        plays = 1 + bisect_right(CUTS, est.strength_score)
        if plays < here:
            parts.append(f"On speed and strength alone it measures like a Bracket {plays} deck, so "
                         "taking those cards out would bring it down.")
    if asked is not None:
        broken = violations(asked, facts)
        b.anchors.append(f"bracket {asked}")
        if broken:
            parts.append(f"For Bracket {asked} these would have to go first: "
                         + "; ".join(_plain_rule(x) for x in broken) + ".")
        elif here > asked:
            parts.append(f"At a Bracket {asked} table nothing in it is against the rules, but it is "
                         "likely to be the strongest deck there. Tell the group first, and to tone "
                         "it down take out the fastest ramp or the cards that end games at once.")
        elif here < asked:
            parts.append(f"You can bring it to a Bracket {asked} table, but expect to be behind: "
                         "those decks are usually faster and answer more. Ask me how to improve it "
                         "for the cards I'd add first.")
        else:
            parts.append(f"So yes, it is on level for a Bracket {asked} table.")
    elif est.plays_up:
        parts.append(f"It sits close to the line, so some tables will feel it as a Bracket {here + 1}.")
    if report is None:
        parts.append("I couldn't check for combos just now, and a two-card combo would raise it.")
    b.text = "\n\n".join(parts)
    b.facts = {"bracket": here, "asked": asked}
    return b


def _overview(ctx, tools, question: str) -> Brief:
    b = Brief(OVERVIEW, "")
    a = tools._analysis_for(ctx)
    here = _placement(ctx, tools)[0]
    score = a.bracket.strength_score
    # a deck only its card rules lift to this bracket is not "fast for" it
    lifted = score is not None and 1 + bisect_right(CUTS, score) < here
    prof = tools.tool_get_power_profile(ctx, compare_bracket=here).data
    who = _join([c.name for c in ctx.resolved.commanders]) or "This deck"
    b.card_names.update(c.name for c in ctx.resolved.commanders)
    arch = a.insight.archetype.lower() if a.insight else "deck"
    r = a.report
    parts = [f"{who}: {arch}, about Bracket {here}."
             + (f" With nobody stopping it, it kills one opponent around turn {r.avg_kill_turn:.0f}."
                if r.avg_kill_turn else "")]
    names = {"consistency": ("doing its thing every game", "getting its plan going reliably"),
             "resilience": ("recovering after a board wipe", "recovering after a board wipe"),
             "interaction": ("answering what opponents do", "answering what opponents do")}
    good, bad = [], []
    for ax, (g, w) in names.items():
        st = ((prof.get("axes") or {}).get(ax, {}).get("vs_bracket") or {}).get("standing")
        if st == "top_quarter":
            good.append(f"{g} (top quarter for its bracket)")
        elif st == "above_median":
            good.append(f"{g} (better than most of its bracket)")
        elif st == "bottom_quarter":
            bad.append(_sentence(f"{w} (bottom quarter for its bracket)"))
    kill_st = (prof["clock"].get("avg_kill_turn_vs_bracket") or {}).get("standing")
    if kill_st == "top_quarter" and not lifted:
        good.append("winning early (faster than most of its bracket)")
    if good:
        parts.append(_sentence("Does well: " + "; ".join(good)))
    else:
        parts.append("Does well: nothing measures clearly above other decks of its bracket.")
    for e in a.exposure or []:
        if not (e.key == "wipes" and any("wipe" in x for x in bad)):
            bad.append(_cap_exposure(b, e))
    gaps = _role_gaps(tools.tool_get_deck_stats(ctx).data["role_summary"])[:1]
    for g in gaps:
        one, many = _ROLE_WORDS[g["role"]]
        bad.insert(0, f"Short on {many}: {g['cards']}, and about {g['card_target']} is typical.")
    parts.append("Does poorly:\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(bad[:4], 1)) if bad else
                 "Does poorly: nothing stands out against decks of its bracket.")
    shelf = _Shelf(ctx)
    if gaps:
        one, many = _ROLE_WORDS[gaps[0]["role"]]
        b.anchors.append(many.split()[-1])
        parts.append(f"Where to start: add {many}; {_ROLE_WHY[gaps[0]['role']]}. " + _options(
            b, shelf, _fits_role(gaps[0]["role"], tools._lens_for(ctx)), one,
            gaps[0]["role"] in _BY_JOB_ROLES))
    else:
        for e in a.exposure or []:
            tip, what, fits = _FIXES.get(e.key, ("", "", None))
            if tip:
                parts.append("Where to start: " + tip
                             + (" " + _options(b, shelf, fits, what) if fits else ""))
                break
    b.text = "\n\n".join(parts)
    b.facts = {"standings_basis": here}
    return b


def _trouble(ctx, tools, question: str) -> Brief:
    """One complaint, answered on its own: what the deck measures there, what to do at the table,
    and which cards help."""
    b = Brief(TROUBLE, "")
    key = trouble_key(question)
    if key is None:
        raise ValueError("no complaint in the question; use the topic 'improve' or 'weakness'")
    a, lens = tools._analysis_for(ctx), tools._lens_for(ctx)
    stats = tools.tool_get_deck_stats(ctx).data
    rows = {r["role"]: r for r in stats["role_summary"]["rows"]}
    shelf = _Shelf(ctx)
    deck = [c for c, _ in ctx.resolved.cards if not c.is_land]
    who = _join([c.name for c in ctx.resolved.commanders]) or "your commander"
    b.card_names.update(c.name for c in ctx.resolved.commanders)
    parts: list[str] = []
    if key == "draw":
        have = rows.get("draw", {"cards": 0, "card_target": 0, "short_by": 0})
        engines = [c for c in deck if tags.analyze(c).engine_draw]
        b.card_names.update(c.name for c in engines)
        b.anchors.append("draw")
        few = have["short_by"] >= _GAP_SHARE * max(have["card_target"], 1)
        parts.append(
            f"You run {_n(have['cards'], 'card that draws', 'cards that draw')}, and about "
            f"{have['card_target']} is typical, so " + ("that is the problem: you need more."
                                                        if few else "the count is about right.")
            + (f" {_n(len(engines), 'of them keeps', 'of them keep')} drawing turn after turn"
               f" ({_some(c.name for c in engines)})." if engines else
               " None of them keeps drawing turn after turn."))
        parts.append("At the table: play a repeatable draw card early, before your bigger threats, "
                     "and don't empty your hand onto a board that is already winning.")
        parts.append("Cards that draw every turn help more than one-shot ones. " + _options(
            b, shelf, lambda c: tags.analyze(c).engine_draw > 0, "repeatable draw card"))
    elif key == "mana":
        lands = stats["curve"]["land_count"]
        ramp = rows.get("ramp", {"cards": 0, "card_target": 0})
        b.anchors.extend(["land", "ramp"])
        parts.append(f"You run {_n(lands, 'land')} and {_n(ramp['cards'], 'ramp card')} (about "
                     f"{ramp['card_target']} is typical) for an average cost of "
                     f"{stats['curve']['average_mana_value']} mana, and the deck keeps "
                     f"{round(100 * a.report.keep_rate)}% of its opening hands in test games.")
        worst = next(iter(stats["manabase"]["worst_colors"]), None)
        if worst and worst["probability"] < 0.8 and ctx.card_db.get(worst["example"]):
            b.card_names.add(worst["example"])
            colour = {"W": "white", "U": "blue", "B": "black", "R": "red", "G": "green"}.get(
                worst["color"], worst["color"])
            b.anchors.append(colour)
            line = (f"The tightest colour is {colour}: {worst['example']} on turn "
                    f"{worst['turn']} is castable only {round(100 * worst['probability'])}% of "
                    f"the time with your {worst['have']} {colour} sources, lands and ramp together. ")
            lacking = lands - sum(n for c, n in ctx.resolved.cards
                                  if c.is_land and worst["color"] in (c.produced_mana or ()))
            # with nearly every land already making the colour, the card's cost is the problem
            line += (f"{lacking} of your lands don't make {colour}, so swap one or two of those "
                     "for ones that do." if lacking > 0.15 * lands else
                     f"Nearly all your lands already make {colour}, so this is about its cost: "
                     "plan on casting it a turn or two later.")
            parts.append(line)
        parts.append("At the table: send back hands with fewer than three lands unless they hold "
                     "cheap ramp, and hands with six or more.")
        parts.append("Cheap ramp helps with both screw and flood. " + _options(
            b, shelf, lambda c: c.mana_value <= 2 and "ramp" in redundancy.roles_for(c, lens),
            "cheap ramp card", by_job=True))
    else:
        tip, what, fits = _FIXES[key]
        hit = next((e for e in a.exposure or [] if e.key == key), None)
        b.anchors.append(_EXPOSURE_WORD[key])
        if hit is not None:
            parts.append("That matches what I measure. " + _cap_exposure(b, hit))
        elif key == "wipes" and a.resilience is not None:
            res = a.resilience
            parts.append(f"After a board wipe on turn {a.wipe_turn} the deck keeps about "
                         f"{res.resilience_score:.0f}% of its pressure in test games, which is "
                         "not unusually bad, so how you play around a wipe matters as much as "
                         "the list.")
        elif key == "commander":
            parts.append(f"In test games the deck copes about as well as most when {who} is "
                         "removed, so timing and a little protection should be enough for your "
                         "commander.")
        elif key == "flyers":
            own = [c for c in deck if exposure.blocks_flyers(c)]
            b.card_names.update(c.name for c in own)
            parts.append(f"You have {_n(len(own), 'creature')} with flying or reach to block with"
                         + (f" ({_some(c.name for c in own)})." if own else "."))
            if own:
                tip = ("Keep one of them back as a blocker when someone builds an air force, and "
                       "save removal for the flyer it can't stop.")
        else:
            parts.append("Your deck doesn't use its graveyard more than most, so graveyard hate "
                         "should cost you a few cards rather than the game.")
        parts.append("At the table: " + tip[:1].lower() + tip[1:])
        if key == "wipes":
            engines = [c for c in deck if tags.analyze(c).engine_draw]
            if engines:
                b.card_names.update(c.name for c in engines[:3])
                parts.append(f"A card that keeps your hand full is the best insurance: get one of "
                             f"these down before you commit creatures: "
                             f"{_join([c.name for c in engines[:3]], 'or')}.")
        if fits is not None:
            parts.append(f"To fix it in the list, add a {what}. " + _options(b, shelf, fits, what))
    parts.append(_cut_lines(ctx, tools, b, 2))
    b.text = "\n\n".join(parts)
    b.facts = {"complaint": key}
    return b


# Swap-search axis -> (what the player asked for, the kind of card that helps, how to find it)
def _axis_help(ctx, axis: str) -> tuple[str, str, Callable[[Card], bool]] | None:
    from mythgauntlet.mentor import tools
    lens = tools._lens_for(ctx)
    if axis in ("clock", "speed"):
        ramp = next((r for r in tools.tool_get_deck_stats(ctx).data["role_summary"]["rows"]
                     if r["role"] == "ramp"), None)
        if ramp and ramp["cards"] >= ramp["card_target"]:       # it has the mana: end games sooner
            return "speed", "finisher", _fits_role("finisher", lens)
        return ("speed", "cheap ramp card",
                lambda c: c.mana_value <= 2 and "ramp" in redundancy.roles_for(c, lens))
    if axis == "resilience":
        return "board wipes", _FIXES["wipes"][1], survives_wipe
    if axis == "consistency":
        return "consistency", "card-draw card", _fits_role("draw", lens)
    if axis == "interaction":
        return "interaction", "removal spell", _fits_role("removal", lens)
    return None


def axis_brief(ctx, axes: Iterable[str]) -> Brief:
    """What usually helps with goals the swap search found nothing for, so the answer does not end
    at "no measured improvement". Picks by job, and says so."""
    b = Brief(IMPROVE, "")
    shelf, parts = _Shelf(ctx), []
    for axis in axes:
        found = _axis_help(ctx, axis)
        if found is None:
            continue
        goal, what, fits = found
        parts.append(f"For {goal}, the usual fix is a {what}. "
                     + _options(b, shelf, fits, what, by_job=True))
    if parts:
        parts.append("Those are picked by the job they do. No test games were run on them.")
    b.text = "\n\n".join(parts)
    return b


_BUILD = {TROUBLE: _trouble, IMPROVE: _improve, WEAKNESS: _weakness, COMBOS: _combos, HOWTO: _howto,
          BRACKET: _bracket, OVERVIEW: _overview}


def brief(ctx, topic: str, question: str = "") -> Brief:
    """The brief for `topic`. `ctx` is a `tools.MentorContext`."""
    from mythgauntlet.mentor import tools
    b = _BUILD[topic](ctx, tools, question)
    b.anchors = list(dict.fromkeys(b.anchors))[:6]
    if "Commander Spellbook" in b.text:
        b.card_names.add("Spellbook")       # also a real card's name, which the gate would flag
    b.not_owned = [n for n in dict.fromkeys(b.not_owned) if n in b.text]
    return b
