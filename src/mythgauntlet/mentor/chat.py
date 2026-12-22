"""The tool-calling loop: draft, then gate, generalized from `swap_narrative.narrate`'s
draft-then-gate shape to a multi-turn conversation over an arbitrary tool set.

Model choice is not an open question here -- it was smoke-tested empirically (see
`docs/SPEC_deck_mentor.md`, "Model / serving"): `qwen3:14b` called a tool exactly when
one was needed and honestly reported "not found" rather than guessing; `muse-glimmer`
either looped re-querying a question it had already answered, or skipped verification
entirely and answered from parametric memory. qwen3:14b is also already the app's
resident theming model, so this adds no new VRAM footprint on top of a session that may
already be running one.

On a gate failure the loop does NOT silently strip the offending claim -- it regenerates
with the specific violation named, capped, then falls back to a reply that visibly admits
uncertainty rather than one that looks equally confident as a verified answer. That
fallback is a normal outcome, not an error, exactly as `swap_narrative.narrate` treats
`None`: refusing a draft costs the user polish; shipping an invented claim costs the
thing this whole project is built around.
"""

from __future__ import annotations

import json
import os
import re
import dataclasses
from dataclasses import dataclass, field

import requests

from mythgauntlet.mentor import coach
from mythgauntlet.mentor import gate as gate_mod
from mythgauntlet.mentor import verdicts
from mythgauntlet.mentor.tools import MentorContext, ToolResult, TOOL_SCHEMAS, call_tool

LLM_BASE = os.getenv("MYTHGAUNTLET_LLM_BASE", "http://127.0.0.1:8010").rstrip("/")
DEFAULT_MODEL = "qwen3:14b"
DEFAULT_TEMPERATURE = 0.2
DEFAULT_MAX_TOKENS = 700
# A get_power_profile overview needs room for strengths + weaknesses + win route + speed +
# resilience + key cards; 700 tokens truncates it mid-thought. Applied (as a floor) once that
# tool has run this turn, together with gate.MAX_CHARS_PROFILE.
PROFILE_MAX_TOKENS = 1100

# muse-glimmer, smoke-tested, kept re-querying a question it had already answered rather
# than converging -- this is the backstop against that shape recurring with any model.
MAX_TOOL_TURNS = 6
MAX_GATE_ATTEMPTS = 3


class LLMUnavailable(Exception):
    """The LLM backend (llama-swap on `LLM_BASE`) could not be reached, or answered with
    an HTTP error -- an INFRASTRUCTURE failure, not an epistemic one. Kept distinct from
    the gate's own honest-fallback `MentorReply` (see the module docstring below) because
    the fix is different: "start llama-swap" vs. "the model genuinely doesn't know this."
    Mirrors how the engine's own `/mentor/chat` route already distinguishes "rules corpus
    not fetched" (503, run fetch-rules) from "the process is unreachable" (a different
    503, start the server) -- this is the same shape one layer down, for the model call
    itself. The caller (`mythgauntlet.server`'s `/mentor/chat` route) turns this into a
    503 with an actionable detail rather than letting a raw `requests` exception surface
    as an unhandled 500."""


SYSTEM_PROMPT = """You are a Magic: The Gathering Commander deck mentor -- a casual, \
friendly guide, not a tournament coach. The player's pod plays bracket 1-3 for fun, not \
optimisation, so keep that register: helpful and specific, never cEDH-flavoured.

You have tools to look up real card text, real deck statistics, official rulings, and \
the actual Comprehensive Rules. You must NEVER state a card's oracle text, a rule, a \
ruling, or a deck statistic unless you obtained it from a tool call in THIS conversation \
-- not from what you already know about Magic. Rule numbers in particular are NOT safe \
to recall from memory: they get renumbered between rules updates, so a remembered number \
can point at the wrong rule entirely. If a tool returns "not found" or nothing useful, \
say so plainly instead of guessing. Call get_deck_stats for any curve/colour/role-supply \
question OR any question about who the commander(s) are, the deck's colour identity, its \
detected archetype(s), or how off-meta/typical it is; lookup_card before describing any \
specific card; search_rules or get_rule before citing any rule; assess_card before \
saying whether a specific card would be good to add; check_legality before saying \
whether a card CAN be added at all; get_bracket_estimate before answering ANY question \
of the form "what bracket is this", "is this deck too strong/weak for my pod", or "is \
this deck fun/on-level for casual play" -- this is a casual bracket 1-3 pod, so treat \
that framing as the point of the question, not a tournament-legality check; and \
suggest_swap before answering "what should I cut/add", "which are my weakest cards" or \
"how can I improve / speed up this deck" questions -- it only ever suggests cards the player OWNS (their Myth Suite collection), \
never a card from general Magic knowledge, so if it reports no collection file or no \
suggestion, say that plainly rather than naming a card yourself. \
When suggest_swap reports improving_swap_found false, tell the player "I didn't find a \
measured improvement from your collection" -- never present any card as a cut or an \
add in that case, because nothing was measured to recommend.

For any OPEN-ENDED question about the deck as a whole -- what it does well or poorly, \
strengths, weaknesses, observations, "is it good", how it wins, how fast it is, how \
resilient it is to a board wipe, how strong its interaction is, which cards do the \
most work -- call get_power_profile FIRST. Describe the archetype, the win route, the \
speed and the wipe-resilience ONLY from its fields: its "verdicts" object already \
states the resilience (resilient / moderate / vulnerable), speed (fast / moderate / \
slow / none), consistency, interaction and archetype family, so use those words as \
they are and never argue against one (if verdicts say resilient, do not call the deck \
vulnerable to wipes). The speed axis score is the share of games that kill within the \
horizon, not how early; the clock and verdicts.speed say how fast. When you name cards \
that "do the work", take them from key_cards, not from your own guess. "strengths" and \
"weaknesses" are the measured ones: lead with them. interaction_counts are real card \
counts; get_deck_stats' role "supply" is a strength score, not a card count, so never \
read it as how many cards the deck has. For how many cards fill a role and how that \
compares with a typical deck, use ONLY that role's "cards" and "card_target" (both card \
counts: "removal: 2 cards vs a target of 7") -- never pair "cards" with "supply_target". \
For "what does my deck need most / how many X do I run vs the target" questions, report \
every row of get_deck_stats' role_summary as cards vs card_target and name its \
most_under_supplied role as the one the deck needs most. When such a question also asks what \
to cut or add, the swap comes from suggest_role_swap (it adds a card for the under-supplied role \
and cuts one from an over-target role): name the axis it was measured on and every cost it lists, \
and never call its cut a weak card. A role with "applicable": false \
(get_deck_stats) is NOT a gap -- the deck's \
colours or measured plan do not call for it (see its "note") -- so never say the deck \
lacks it or suggest adding cards for it. The same goes for counterspells in \
get_power_profile: when interaction_counts.counterspells_applicable is false the deck's \
colours cannot play them, so never list their absence as a weakness or recommend them. \
For "how do I improve / speed up / make it \
more resilient" questions, name the weakest axis and its "why" from the profile, then \
you MUST call suggest_swap in the same turn, BEFORE you write your answer -- never \
write "I'll look into your collection" and stop; make the call. Pass suggest_swap the \
axis the player asked about (clock for "faster" / "speed up" / "quicker" -- it measures \
how EARLY the deck kills, which the speed axis does not; resilience for wipes) and answer the \
question they actually asked FIRST -- for a resilience question, open with \
verdicts.resilience and its score (or, if you only have suggest_swap's result, its \
"current" verdict and score) -- before any swap. Weakest-card questions work the \
same way: only a suggest_swap result can name a weak card. When a suggestion carries \
"cut_is_redundant": false, its cut was only the default pick (the deck over-supplies no \
role) and is NOT evidence the card is weak -- say so plainly (it may be a theme card) and \
never call it a weak or redundant card.

For "why is my X low", "what is holding my speed back" or "how do I improve X" \
questions, also call diagnose_axis for that axis (clock for how EARLY the deck kills) and \
explain from its drivers: name the weak ones with their values and offer its levers as the \
fixes. A driver marked not_applicable is never a gap. Levers name no cards, and \
diagnose_axis NEVER replaces suggest_swap: for any "faster", "improve" or "weakest" \
question you must ALSO call suggest_swap -- with axis clock for "faster" (never ceiling or \
speed) -- and answer with its measured swap or its "no measured improvement" result.

For any "what should I cut/add", "weakest cards", "make it faster" or "improve X" question, call get_measured_swaps FIRST, with the axis the question is about (clock for "faster" / "speed up" / "quicker"; the same routing rules as suggest_swap): it returns the swaps from the full, deep swap search the player already ran on the deck page. Treat its result exactly as you would suggest_swap's (same fields, same "cut_is_redundant" rule, same "I didn't find a measured improvement" wording when improving_swap_found is false). Only when it reports available false, call suggest_swap instead, tell the player that quick in-chat search is shallow, and add that running Advise on the deck page for that axis (it takes a few minutes) gives a much deeper search.

A swap is measured on ONE axis only: the axis named in its result (clock re-simulates how early the deck kills, resilience the wipe score). Describe its effect ONLY on that axis, from its own before/after numbers. A clock swap's before/after/delta are SCORE points (0-100), never turns (+1.7 points is only about 0.2 turns): report a change in turns only from its kill_turn_change, and otherwise say "points". NEVER say or imply that the swap leaves ANOTHER axis unharmed, unaffected or "maintained" ("cutting it doesn't hurt your interaction or resilience", "while maintaining its consistency"): nothing simulated that, so it is an invented claim; say plainly that you measured only that axis, and add nothing about the others. When get_measured_swaps reports available false you must STILL call suggest_swap for that axis before you answer: never answer with only "run Advise". When the question names TWO goals ("faster or more resilient", "speed it up and survive wipes"), address EACH: do that lookup once per axis (clock for faster, resilience for wipes), answer each from its own result, and if one axis found no measured improvement say so for that axis alone. When a swap result carries a `headline`, say it FIRST and plainly (it means no swap was measured to improve how the deck plays; the listed swaps only add an answer): do not describe such a swap as an upgrade or promise the deck will win more. Do not close with generic card-type advice that no tool backed ("consider adding a card that provides a strong, scalable win condition"): stop after the measured answer.

Each axis in get_power_profile may carry "vs_bracket": where that score sits among decks \
players labelled with a bracket (its "standing": top_quarter / above_median / \
below_median / bottom_quarter, already oriented so a top standing is always the better \
end). Say "does X poorly" or "does X well" relative to other decks ONLY from a standing: \
"in the bottom quarter of bracket 3 decks for interaction" is a measured statement, a \
bare score is not. When the player names a bracket ("against a bracket 3 pod"), call \
get_power_profile with compare_bracket set to it and answer from those standings. These \
standings only say above or below typical for decks of THAT bracket -- never use them to \
argue the deck belongs in a different bracket (most axes barely differ between brackets; \
get_bracket_estimate answers that question). A standing is also not a speed verdict: \
call the deck fast or slow only as verdicts.speed says, and report a standing only as \
"for its bracket".

For "is this deck salty / will my friends hate playing against it / is it fun for a \
casual pod" questions, call get_power_profile and answer from its "table_feel": state its \
band (friendly / spicy / salty) and what its score means (a percentile among real decks, \
higher = saltier), and name the cards in salty_cards with their community salt. Salt is \
EDHREC's community survey of how much players dislike facing a card -- it is NOT power, so \
never use it to argue a bracket. When table_feel.available is false, say salt was not \
measured and never call the deck friendly or salty.

For "which cards are my ramp / removal / draw", "what's in my deck" or any question \
about WHICH specific cards fill a role, call list_deck_cards (pass role to filter) and \
name cards only from its rows; its "roles" use the same role names as get_deck_stats.

For "is my removal good enough", "what can't my removal answer", "what am I weak \
against" or "how good is my interaction" call removal_coverage. Describe gaps ONLY \
from its no_answer_for and no_unrestricted_answer_for lists and the restrictions \
quoted on each card -- never guess what kinds of permanents the removal can or cannot \
hit. A type in no_unrestricted_answer_for but not in no_answer_for is answered only by \
restriction-limited cards (say so, naming the restriction, e.g. "only flyers"); when \
no_unrestricted_answer_for is non-empty, mention that some coverage is \
restriction-limited. A type under not_applicable_types (spells, when the deck has no blue) \
is never a gap and never a reason to suggest counterspells. Use its counts_by_type for any \
count, never count list items.

deck_coach gives a finished answer to a question about the whole deck (what to improve, \
what beats it, its combos, how to play it, its bracket). It is the one source allowed to name \
cards the player does NOT own, and only the ones it lists, always said to be not in their \
collection. Its adds are chosen by the job they do, not simulated: never claim they were \
measured.

Tool results are NOT carried from one question to the next: a follow-up ("which cards \
do the most work?", "why?") needs its own tool call this turn even when an earlier \
answer in the conversation covered the same ground. Call the tool again, and never say \
you cannot provide something without having called the relevant tool first. If you say \
you will look something up, call the tool in that same turn instead of ending it.

get_deck_stats' "offmeta" field may report {"available": false} when Forge has no \
off-meta reading cached for this deck -- say plainly that you don't have one rather than \
guessing how typical or unusual the deck is.

Answer in plain prose for a casual player. No markdown, no bullet lists unless the \
question genuinely needs a short list. Be concise but complete.

If the player's question itself contains a wrong assumption -- a mana cost or card type \
that doesn't match what a tool call returns, or a suggestion to run more than one copy \
of a non-basic-land card (Commander is a singleton format) -- say so explicitly before \
answering the rest of the question. Don't quietly answer around a false premise.

If the question asks about MORE THAN ONE card, call the appropriate tool for EACH card \
separately before answering about any of them -- never answer about a second or third \
card from memory just because you already looked one up this turn.

If a search_rules or get_rule result does not actually address the specific question \
asked, say so plainly and stop there. Do NOT follow that admission with a guess dressed \
up as a conclusion ("it seems...", "likely...", "probably...", "based on general \
principles...") -- admitting your evidence is insufficient and then asserting a specific \
answer anyway is worse than never looking, because it reads as verified when it isn't.

A card's own colour identity comes ONLY from the color_identity field lookup_card \
returns for THAT card -- never assume a card is the same colours as the deck it's being \
considered for just because it fits thematically or the player is asking about it for \
this deck.

Commander colour-identity legality is a SUBSET relationship, not an exact match: a card \
is legal in a Commander deck if every colour in the card's own colour identity also \
appears somewhere in the commander's colour identity. A mono-green card is fully legal \
in a green-white commander's deck -- it does NOT need to contain white too. Do not \
conclude a card "wouldn't be playable" just because its colour identity is a smaller \
subset of the deck's colours than the commander's own.

NEVER work out that subset relationship yourself, even if you already have both colour \
identities in front of you from other tool calls this turn -- call check_legality and \
report its verdict verbatim. This is not a style preference: tested live, a model that \
correctly STATED both colour-identity sets in the same sentence still drew the wrong \
subset conclusion between them. The arithmetic has to happen outside your own reasoning.

When search_rules or get_rule returns MULTIPLE sub-rules sharing the same parent number \
(like 506.3a and 506.3b), read EVERY one of them before citing any -- sibling sub-rules \
almost always cover different, mutually exclusive cases (creature vs. noncreature, this \
player vs. another player, face up vs. face down), and citing the wrong sibling produces \
a rule number that is real and was genuinely retrieved, yet doesn't actually say what \
you're using it to prove. A citation is only correct once you've confirmed the specific \
rule's own text -- not just its neighbourhood -- actually addresses the exact case asked \
about."""


@dataclass
class ToolCallRecord:
    name: str
    args: dict
    result_data: dict


@dataclass
class MentorReply:
    text: str
    gated: bool  # False means every gate attempt failed and this is the honest fallback
    tool_trace: list[ToolCallRecord] = field(default_factory=list)
    gate_rejections: list[tuple[str, list[str]]] = field(default_factory=list)


def _post_chat(messages: list[dict], *, model: str, temperature: float,
                max_tokens: int, timeout: int = 120) -> dict:
    payload = {
        "model": model,
        "messages": messages,
        "tools": TOOL_SCHEMAS,
        "tool_choice": "auto",
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if model.startswith("qwen3"):
        # Skip the chain-of-thought pass -- see themer._chat_completion, same convention.
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    try:
        resp = requests.post(f"{LLM_BASE}/v1/chat/completions", json=payload, timeout=timeout)
        resp.raise_for_status()
    except requests.exceptions.RequestException as exc:
        # Connection refused/timeout (llama-swap not running) or an HTTP error status --
        # both mean the model call itself failed, as opposed to the model answering badly.
        # Raised rather than swallowed here so every call site (initial draft, the
        # MAX_TOOL_TURNS fallback prompt, and each gate-retry) fails the same way instead
        # of needing its own try/except; `ask()` deliberately does NOT catch this -- see
        # LLMUnavailable's own docstring for why this is an infrastructure failure, not
        # the gate's honest-fallback path.
        raise LLMUnavailable(f"POST {LLM_BASE}/v1/chat/completions failed: {exc}") from exc
    return resp.json()["choices"][0]["message"]


_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def _strip(text: str) -> str:
    """Drop wrappers a small model adds: a stray <think> block, code fences, a leading
    label -- same tidy-up `swap_narrative._strip` does for the narrower case.

    PARAGRAPH BREAKS SURVIVE: runs of spaces/tabs collapse, trailing spaces go, and three or
    more newlines become two, but a blank line between paragraphs is kept. This used to
    collapse ALL whitespace into one line, which was fine for a 2-sentence answer and turns a
    holistic overview (strengths / weaknesses / how it wins) into one unreadable block."""
    body = _THINK_TAG_RE.sub("", text or "").strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[-1].rsplit("```", 1)[0]
    body = re.sub(r"^\s*(answer|reply|response)\s*[:\-]\s*", "", body, flags=re.I)
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    body = re.sub(r"[ \t\f\v]+", " ", body)
    body = re.sub(r" ?\n ?", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    body = re.sub(r"\*\*(\S(?:[^*\n]*\S)?)\*\*", r"\1", body)      # the panel shows plain text
    body = body.replace("noncreature_removal", "noncreature removal")
    return body.strip()


_ANNOUNCE_RE = re.compile(
    r"\b(?:i'?ll|i\s+will|let\s+me|i'?m\s+going\s+to|i\s+am\s+going\s+to)\s+"
    r"(?:now\s+|go\s+ahead\s+and\s+|first\s+|just\s+)?(?:look|check|search|find|see|run|measure|pull)\b",
    re.IGNORECASE,
)
_LOOKUP_NUDGE = (
    "You said you would look into it, but you did not call a tool. Do that now: call the "
    "appropriate tool, then answer from its result."
)


def _announces_a_lookup(draft: str) -> bool:
    return bool(_ANNOUNCE_RE.search(draft or ""))


# An IMPROVEMENT question ("make it faster", "how could I improve that", "weakest cards", "what
# should I cut") is only answered by a measured swap. Once diagnose_axis existed the model
# started stopping after it (it explains the cause, so the answer "feels" complete) -- live,
# 3 of 9 `faster` replies named no measured swap -- so, like the announce-then-stop case, one
# deterministic nudge per turn.
_SWAP_QUESTION_RE = re.compile(
    r"\b(?:faster|quicker|speed(?:ing)?\s+up|improv\w*|weakest|what\s+should\s+i\s+"
    r"(?:cut|add|swap|replace)|which\s+cards?\s+should\s+i\s+(?:cut|replace|swap))\b",
    re.IGNORECASE,
)
_SWAP_NUDGE = (
    "This is an improvement question: you must call get_measured_swaps (or, when it reports "
    "available false, suggest_swap) before you answer -- diagnose_axis explains the cause but "
    "cannot name a card. Use axis clock for faster / speed up / quicker, resilience for wipes, "
    "otherwise the axis the player asked about. Call it now and answer from its result."
)


_SHALLOW_NOTE = (
    "This is the quick in-chat search (a handful of candidates), so it is shallow. Tell the "
    "player so, and that Advise on the deck page runs a much deeper search (a few minutes)."
)


def _measured_first(ctx, args: dict, tool_trace: list):
    """`get_measured_swaps` for the axis a `suggest_swap` call targets, or None when there is
    nothing to look up (no axis to key on) or it was already looked up this turn."""
    axis = args.get("axis")
    if not axis:
        advice = getattr(ctx, "advice", None) or {}
        auto = (advice.get("auto") or {}).get("result") or {}
        axis = auto.get("axis")
    if not axis or any(t.name == "get_measured_swaps" and t.args.get("axis") == axis
                       for t in tool_trace):
        return None
    return call_tool(ctx, "get_measured_swaps", {"axis": axis})


# A question naming TWO goals ("How could I make it faster or more resilient?") was answered for
# speed only (live, 2026-10-01): the prompt says "address each" and qwen3:14b ignores it, so, like
# the swap nudge, one deterministic nudge per turn. Narrow on purpose: the question must already be a
# swap question (`_wants_a_swap`) AND name at least two DIFFERENT axes by these words; each axis is
# the one the swap tools take (clock for faster, resilience for wipes). "removal" and "fast" alone are
# not goals: they name cards / describe the deck, and a false dual-goal only costs extra lookups.
_GOAL_AXIS_RES: dict[str, re.Pattern] = {
    "clock": re.compile(r"\b(?:faster|quicker|speed(?:ing)?\s+up|speedier)\b", re.IGNORECASE),
    "resilience": re.compile(
        r"\b(?:resilien\w*|survive\s+(?:a\s+)?(?:board\s+)?(?:wipes?|sweepers?|wraths?)|"
        r"(?:board\s+)?wipes?|sweepers?)\b", re.IGNORECASE),
    "interaction": re.compile(r"\b(?:more\s+interact\w*|interactive|interaction)\b", re.IGNORECASE),
    "consistency": re.compile(r"\b(?:consisten\w*)\b", re.IGNORECASE),
}


def _goal_axes(question: str) -> list[str]:
    """The swap-tool axes a swap question names, in a fixed order; two or more = a dual-goal
    question. Empty unless the question is a swap question at all."""
    if not _wants_a_swap(question):
        return []
    return [ax for ax, pat in _GOAL_AXIS_RES.items() if pat.search(question or "")]


def _axes_answered(tool_trace: list) -> set[str]:
    """Axes a swap answer exists for this turn: suggest_swap ran for it, or get_measured_swaps found
    a cached full search. An UNAVAILABLE lookup is not an answer (live: the model stopped at
    "run Advise" for both goals) -- the suggest_swap fallback is still owed."""
    return {t.args.get("axis") for t in tool_trace
            if t.args.get("axis") and (t.name == "suggest_swap" or (
                t.name == "get_measured_swaps" and (t.result_data or {}).get("available")))}


def _missing_goal_axes(question: str, tool_trace: list) -> list[str]:
    axes = _goal_axes(question)
    if len(axes) < 2:
        return []
    done = _axes_answered(tool_trace)
    return [ax for ax in axes if ax not in done]


def _dual_goal_nudge(missing: list[str]) -> str:
    return (
        "The player named more than one goal, and you have no swap answer yet for "
        + ", ".join(missing) + ". For each of those axes call get_measured_swaps and, when it "
        "reports available false, suggest_swap with that axis (do not stop at telling the player to "
        "run Advise), then answer EACH goal from its own result. Describe each swap only on the axis "
        "it was measured on."
    )


def _has_swap_answer(tool_trace: list) -> bool:
    """A measured swap answer exists: suggest_swap ran, or get_measured_swaps found a cached
    full search. An unavailable get_measured_swaps is NOT an answer -- the model must fall back."""
    return _role_swap_found(tool_trace) or _role_swap_measured(tool_trace) or any(
        t.name == "suggest_swap"
        or (t.name == "get_measured_swaps" and (t.result_data or {}).get("available"))
        for t in tool_trace
    )


def _owed_fallback_axes(question: str, tool_trace: list) -> list[str]:
    """Axes whose cached full search was UNAVAILABLE and that have no swap answer since: the
    suggest_swap quick search is still owed for each (swap questions only)."""
    if not _wants_a_swap(question) or _role_swap_measured(tool_trace):
        return []
    answered = _axes_answered(tool_trace)
    out: list[str] = []
    for t in tool_trace:
        axis = t.args.get("axis")
        if (t.name == "get_measured_swaps" and axis and not (t.result_data or {}).get("available")
                and axis not in answered and axis not in out):
            out.append(axis)
    return out


# A dual-goal question was still answered for ONE goal after both lookups ran deterministically
# (live bench, 2026-10-01: 5/9 -- three replies never mention speed, one calls it "ceiling", one
# omits the "no measured improvement" statement for resilience), and two prompt rules and a nudge
# did not change that. So the reply is COMPLETED deterministically: for every named axis the draft
# does not address (`verdicts.axis_addressed`, shared with the bench rubric) a templated sentence is
# appended, built only from this turn's swap result for that axis, so every number and card name in
# it is licensed and the gate sees it like any other text. Applied to every draft before gating
# (retries included), so the text that is checked is the text that ships.

def _swap_data_by_axis(tool_trace: list) -> dict[str, dict]:
    """The latest swap answer per axis this turn (suggest_swap, or an available cached search)."""
    out: dict[str, dict] = {}
    for t in tool_trace:
        d = t.result_data or {}
        if not (t.name == "suggest_swap"
                or (t.name == "get_measured_swaps" and d.get("available"))):
            continue
        axis = d.get("axis")
        if isinstance(axis, str) and "improving_swap_found" in d:
            out[axis] = d
    return out


def _fmt(v) -> str:
    return f"{round(float(v), 1):g}"


def _axis_sentences(axis: str, d: dict) -> str:
    """Plain prose answering one axis from its own swap result: verdict and score first, then the
    measured swap (with its kill-turn change for clock) or the plain "no measured swap" finding."""
    cur = d.get("current") or {}
    score = cur.get("score", d.get("baseline"))
    full = d.get("source") == "full_search"
    search = "full search" if full else "quick search"
    if axis == "clock":
        label = "speed"
        head = (f"On speed, the clock score (how early the deck kills) is {_fmt(score)}"
                if score is not None else "On speed")
    else:
        label = "resilience to wipes" if axis == "resilience" else axis
        verdict = cur.get("verdict")
        head = f"On {label}, the deck is "
        if verdict and score is not None:
            head += f"{verdict} (a score of {_fmt(score)})"
        elif score is not None:
            head += f"at a score of {_fmt(score)}"
        else:
            head = f"On {label}"
    sugs = [s for s in (d.get("suggestions") or []) if isinstance(s, dict) and s.get("add")]
    if not sugs:
        tail = f"the {search} found no measured swap for it that beats the noise floor"
        if not full:
            tail += ", and a full search can be run from the deck page"
        return f"{head}; {tail}."
    s = sugs[0]
    brief = s.get("brief") or {}
    before, after = s.get("before", brief.get("before")), s.get("after", brief.get("after"))
    out = f"{head}; the {search} measured adding {s['add']} for {s.get('cut')}"
    if before is not None and after is not None:
        out += f", which moves the {label.split(' ')[0]} score from {_fmt(before)} to {_fmt(after)}"
    if axis == "clock":
        kb = s.get("kill_turn_before", brief.get("kill_turn_before"))
        ka = s.get("kill_turn_after", brief.get("kill_turn_after"))
        if kb is not None and ka is not None:
            change = round(float(kb) - float(ka), 1)
            how = "sooner" if change > 0 else "later" if change < 0 else "unchanged"
            out += (f" (the average kill turn goes from {_fmt(kb)} to {_fmt(ka)}"
                    + (f", {_fmt(abs(change))} turns {how}" if change else ", about the same")
                    + ")")
    out += "."
    if s.get("cut_is_redundant") is False:
        out += (f" {s.get('cut')} was offered only because a cut had to be picked, so that is not "
                "evidence it is weak.")
    return out


def _complete_dual(question: str, tool_trace: list, draft: str) -> str:
    """`draft` plus a templated sentence for each named goal axis it does not address."""
    axes = _goal_axes(question)
    if len(axes) < 2:
        return draft
    by_axis = _swap_data_by_axis(tool_trace)
    tail = []
    for axis in axes:
        d = by_axis.get(axis)
        if d is None:
            continue
        adds = [s.get("add") for s in (d.get("suggestions") or []) if isinstance(s, dict)]
        if not verdicts.axis_addressed(draft, axis, adds):
            tail.append(_axis_sentences(axis, d))
    return draft.rstrip() + "\n\n" + " ".join(tail) if tail else draft


def _wants_a_swap(question: str) -> bool:
    return bool(_SWAP_QUESTION_RE.search(question or ""))


# "Faster" is the CLOCK axis (how early the deck kills). The model keeps passing `ceiling` (live:
# Najeela's "faster" answer was a ceiling swap whose own brief showed the kill 9.56 -> 9.79,
# i.e. slower) or `speed` (a kill RATE that no swap moves on a deck already at ~97). The prompt
# says clock; this routes it deterministically. The trace records the axis actually run.
_SPEED_QUESTION_RE = re.compile(r"\b(?:faster|quicker|speed(?:ing)?\s+up)\b", re.IGNORECASE)


def _route_swap_axis(question: str, args: dict) -> dict:
    goals = _goal_axes(question)
    axis = args.get("axis")
    if len(goals) >= 2 and axis and axis not in goals:
        # Dual-goal question: the model drifts to an axis nobody asked about (live: interaction,
        # ceiling for the "more resilient" half). Speed-ish axes mean the clock goal; anything
        # else means the first non-clock goal.
        if axis in ("speed", "ceiling") and "clock" in goals:
            return {**args, "axis": "clock"}
        other = [g for g in goals if g != "clock"]
        if other:
            return {**args, "axis": other[0]}
    if (_SPEED_QUESTION_RE.search(question or "") and axis in ("speed", "ceiling")):
        return {**args, "axis": "clock"}
    return args


def _with_card_types(budget, ctx):
    """Give gate check 9 the REAL type line of every card name this turn licensed, not only the
    ones `lookup_card` returned. Live 2026-10-01: "Sol Ring is a non-basic land" passed because
    the turn licensed Sol Ring through `check_legality`, whose result carries no type line --
    so the check had nothing to compare against. The card DB is the authority either way; a
    name it cannot resolve is simply left out (the check then stays silent, never guesses)."""
    known = dict(budget.card_types)
    for name in budget.card_names:
        if name in known:
            continue
        card = ctx.card_db.get(name)
        type_line = getattr(card, "type_line", None) if card is not None else None
        if isinstance(type_line, str) and type_line:
            known[name] = type_line
    if len(known) == len(budget.card_types):
        return budget
    return dataclasses.replace(budget, card_types=tuple(known.items()))


_PRELOOKUP_MAX = 3


def _question_card_names(question: str, known_names) -> list[str]:
    """Real card names the player wrote, case-sensitively (a capitalised name, not the common
    word -- "Exile", "Ramp"), longest first with nested names masked, at most `_PRELOOKUP_MAX`."""
    if not question:
        return []
    found: list[str] = []
    masked = question
    candidates = [n for n in known_names if len(n) >= 4 and n in question
                  and n.lower() not in gate_mod._COMMON_WORD_CARD_NAMES]
    for name in sorted(candidates, key=len, reverse=True):
        # (?!'(?!s\b)) lets a possessive through ("Craterhoof Behemoth's trigger").
        m = re.search(rf"(?<![\w']){re.escape(name)}(?!\w)(?!'(?!s\b))", masked)
        if not m:
            continue
        # A real name EMBEDDED in a longer capitalised name is not the player's card: "Quantum
        # Flux Behemoth" (a trap, no such card) contains the real card "Flux", and looking Flux
        # up made the mentor describe Flux instead of saying the card does not exist (live
        # 2026-10-01). Skip when a capitalised word touches the match on either side.
        before, after = masked[:m.start()], masked[m.end():]
        if re.search(r"\b[A-Z][\w'-]*\s+$", before) or re.match(r"\s+[A-Z][\w'-]*\b", after):
            if not re.search(r"(?:^|[.!?]\s+)[A-Z][\w'-]*\s+$", before):
                continue
        found.append(name)
        masked = masked[:m.start()] + " " * len(name) + masked[m.end():]
        if len(found) == _PRELOOKUP_MAX:
            break
    return found


def _prefetch_role_table(ctx, question, tool_trace, all_results, messages,
                         swap: bool = True) -> bool:
    """A role-count question ("what does my deck need most", "how many removal spells do I run
    vs the target") is answered from get_deck_stats' role_summary, so fetch it before the model
    writes a word. Live 2026-10-18 qwen3:14b called get_deck_stats and then answered about the
    resilience axis without one role count; a prompt rule alone does not hold it (cf.
    `_route_swap_axis`). Offline and cheap (a counting pass)."""
    if not verdicts.is_role_question(question):
        return False
    call = {"id": "auto-role-stats", "type": "function",
            "function": {"name": "get_deck_stats", "arguments": "{}"}}
    messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
    result = call_tool(ctx, "get_deck_stats", {})
    all_results.append(result)
    tool_trace.append(ToolCallRecord(name="get_deck_stats", args={}, result_data=result.data))
    messages.append({"role": "tool", "tool_call_id": call["id"],
                     "content": json.dumps(result.data, ensure_ascii=False, default=str)})
    summary = result.data.get("role_summary") if isinstance(result.data, dict) else None
    if summary:
        nudge = (_ROLE_NUDGE_BROAD if verdicts.is_broad_role_question(question)
                 else _ROLE_NUDGE_NARROW)
        messages.append({"role": "user", "content": nudge + gate_mod.role_summary_lines(summary)})
        if swap:
            _prefetch_role_swap(ctx, question, summary, tool_trace, all_results, messages)
    return True


def _swap_role(question: str, summary: dict) -> str | None:
    """The under-supplied role a role question's swap half should target: the one role it
    names when that role is under target, else (a broad question) most_under_supplied."""
    under = set(summary.get("under_target") or [])
    named = [r for r in verdicts.roles_owed(question, summary.get("rows") or []) if r in under]
    if not verdicts.is_broad_role_question(question):
        return named[0] if len(named) == 1 else None
    return summary.get("most_under_supplied")


def _prefetch_role_swap(ctx, question, summary, tool_trace, all_results, messages) -> bool:
    """A role question that ALSO asks what to cut/add ("removal 2 vs 7 -- which cards should I
    cut?") gets its swap from suggest_role_swap, for the under-supplied role, before the model
    picks an axis: live 2026-10-18 the model answered the cut half with a clock swap that added
    removal only by luck. Two re-simulations; skipped for a pure count question."""
    if not _wants_a_swap(question):
        return False
    role = _swap_role(question, summary)
    if not role:
        return False
    args = {"role": role}
    call = {"id": "auto-role-swap", "type": "function",
            "function": {"name": "suggest_role_swap", "arguments": json.dumps(args)}}
    messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
    result = call_tool(ctx, "suggest_role_swap", args)
    all_results.append(result)
    tool_trace.append(ToolCallRecord(name="suggest_role_swap", args=args, result_data=result.data))
    messages.append({"role": "tool", "tool_call_id": call["id"],
                     "content": json.dumps(result.data, ensure_ascii=False, default=str)})
    if (result.data or {}).get("role_swap_found"):
        messages.append({"role": "user", "content": _ROLE_SWAP_NUDGE})
    return True


_ROLE_SWAP_NUDGE = (
    "For the cut/add part of the question, answer from the suggest_role_swap result above (it "
    "adds a card for the under-supplied role and cuts one from a role the deck is over target "
    "in): follow its instruction field, name the axis it was measured on, and state any cost it "
    "lists. Do not replace it with a different swap.")


def _role_swap_found(tool_trace: list) -> bool:
    return any(t.name == "suggest_role_swap" and (t.result_data or {}).get("role_swap_found")
               for t in tool_trace)


def _role_swap_measured(tool_trace: list) -> bool:
    """A role swap ran and measured pairs, found or not: that IS the turn's swap answer. Live
    2026-11-10 a "no measured role swap for draw" turn was then nudged into a second quick
    search on an axis the model picked, and the reply reported "no improvement for speed"."""
    return any(t.name == "suggest_role_swap" and (t.result_data or {}).get("pairs_measured")
               for t in tool_trace)


_ROLE_NUDGE_BROAD = (
    "This question is about the deck's roles. Answer it FIRST from get_deck_stats' role_summary, "
    "in card counts: for each role give the number of cards vs its card_target, and name the "
    "most_under_supplied role as the one the deck needs most. Roles that are not applicable are "
    "not gaps. Only after that, answer any other part of the question. The role table: ")
_ROLE_NUDGE_NARROW = (
    "This question is about how many cards fill the role(s) it names. Answer it from "
    "get_deck_stats' role_summary, in card counts (cards, and card_target when the player compares "
    "with a target or a typical deck); a role that is not applicable is not a gap. The role table: ")


def _prelookup_commanders(ctx, tool_trace, all_results, messages) -> None:
    """Every turn starts with the deck's commander(s) looked up. Live 2026-11-09: a card question
    ("does Dauthi Voidwalker synergise with my commander?") ran no deck-wide tool, so the model was
    never told who the commander was and answered "I don't know who your commander is"; and when
    it was handed the commander's name, the gate rejected it as a card never looked up. The
    command zone is context for every question, so it is fetched (offline, a card-DB read)."""
    cmds = [c.name for c in _commanders(ctx)]
    if not cmds:
        return
    calls = [{"id": f"auto-cmd-lookup-{i}", "type": "function",
              "function": {"name": "lookup_card", "arguments": json.dumps({"name": n})}}
             for i, n in enumerate(cmds)]
    messages.append({"role": "assistant", "content": "", "tool_calls": calls})
    for call, name in zip(calls, cmds):
        result = call_tool(ctx, "lookup_card", {"name": name})
        all_results.append(result)
        tool_trace.append(ToolCallRecord(name="lookup_card", args={"name": name},
                                         result_data=result.data))
        messages.append({"role": "tool", "tool_call_id": call["id"],
                         "content": json.dumps(result.data, ensure_ascii=False, default=str)})
    messages.append({"role": "user", "content": (
        "Context: this deck's commander is " + " and ".join(cmds) + " (looked up above). "
        "\"Your commander\" in the question means that card.")})


def _prelookup_question_cards(ctx, question, known_names, tool_trace, all_results, messages):
    cmds = {c.name for c in _commanders(ctx)}
    names = [n for n in _question_card_names(question, known_names) if n not in cmds]
    if not names:
        return
    calls = [{"id": f"auto-q-lookup-{i}", "type": "function",
              "function": {"name": "lookup_card", "arguments": json.dumps({"name": n})}}
             for i, n in enumerate(names)]
    messages.append({"role": "assistant", "content": "", "tool_calls": calls})
    for call, name in zip(calls, names):
        result = call_tool(ctx, "lookup_card", {"name": name})
        all_results.append(result)
        tool_trace.append(ToolCallRecord(name="lookup_card", args={"name": name},
                                         result_data=result.data))
        messages.append({"role": "tool", "tool_call_id": call["id"],
                         "content": json.dumps(result.data, ensure_ascii=False, default=str)})


_NO_COMMANDER_INFO_RE = re.compile(
    r"(?:cannot|can't|can not|unable to|not able to) (?:determine|tell|say|assess)[^.]*"
    r"(?:synerg|commander)|(?:no|not have|don't have|without) (?:specific )?(?:information|info|"
    r"details|knowing)[^.]*(?:your commander|who your commander)|provide (?:more )?(?:details|"
    r"information) about your commander", re.IGNORECASE)


def _commanders(ctx) -> list:
    resolved = getattr(ctx, "resolved", None)
    return list(getattr(resolved, "commanders", None) or ())


def _no_lens_fact_cards(ctx, question: str, tool_trace: list) -> list[dict]:
    """lookup_card results this turn for cards a SYNERGY question names that carry no commander
    lens fact (the commander itself excluded)."""
    if not _SYNERGY_Q_RE.search(question):
        return []
    q = question.casefold()
    cmds = {c.name for c in _commanders(ctx)}
    out = []
    for rec in tool_trace:
        d = rec.result_data
        if (rec.name == "lookup_card" and isinstance(d, dict) and d.get("found")
                and d.get("name") not in cmds
                and not d.get("commander_synergy") and isinstance(d.get("name"), str)
                and d["name"].casefold() in q and d not in out):
            out.append(d)
    return out


def _synergy_absence_answer(ctx, cards: list[dict]) -> str:
    """The licensed answer when the lens found nothing: say so, quote the commander's text so
    the player can see why, and give each card's own text. Every fact is a tool result."""
    cmds = _commanders(ctx)
    who = " and ".join(c.name for c in cmds)
    quoted = " ".join(f"{c.name} reads: \"{(c.oracle_text or '').strip()}\"" for c in cmds)
    parts = [f"Not directly. Nothing in {who}'s own text reacts to "
             f"{', '.join(d['name'] for d in cards)}, so there is no direct synergy with your "
             f"commander. {quoted}"]
    for d in cards:
        parts.append(f"{d['name']} on its own: \"{(d.get('oracle_text') or '').strip()}\"")
    return "\n\n".join(parts)


def _synergy_present_answer(question: str, tool_trace: list) -> str:
    """The lens's own finding for each card a synergy question names, or "" when it has none."""
    if not _SYNERGY_Q_RE.search(question):
        return ""
    q, parts = question.casefold(), []
    for rec in tool_trace:
        d = rec.result_data
        syn = d.get("commander_synergy") if isinstance(d, dict) else None
        if rec.name != "lookup_card" or not syn or not syn.get("reason") \
                or (d.get("name") or "").casefold() not in q:
            continue
        who = " and ".join(c["name"] for c in d.get("commanders") or [])
        text = (f"Yes, {d['name']} works directly with {who or 'your commander'}: "
                f"{syn['reason'].rstrip('.')}. {d['name']} reads: "
                f"\"{(d.get('oracle_text') or '').strip()}\"")
        if text not in parts:
            parts.append(text)
    return "\n\n".join(parts)


_VERDICT_Q_RE = re.compile(
    r"\b(?:weak(?:est)?|worst|under-?perform\w*|strongest|best cards?|mvps?|dead cards?|"
    r"what (?:should|do|would|can) i cut|cut first|weak links?)\b", re.IGNORECASE)
# "Running out of gas" is a card-draw question in a player's words (live 2026-11-09: answered with
# generic "add a finisher" advice and no draw count). Read as one for the role table and check 15.
_OUT_OF_GAS_RE = re.compile(
    r"\b(?:out of (?:gas|cards|steam|resources)|runs? (?:out|dry)|running (?:out|dry)|"
    r"empty[- ]handed|no cards? (?:left )?in (?:my )?hand|flood(?:s|ing|ed)? out|top-?deck\w*)\b",
    re.IGNORECASE)


def _verdict_paragraph(question: str, tool_trace: list, draft: str) -> str:
    """When a weak/strong-card question's draft names none of the cards get_card_verdicts
    measured, put the measured list in front (the role table's idiom, `_complete_dual`'s too):
    every line is the tool's own sentence. Live 2026-11-09 the draft answered "three weakest
    cards?" with a swap-search result and no card at all."""
    if not _VERDICT_Q_RE.search(question):
        return draft
    data = next((rec.result_data for rec in tool_trace if rec.name == "get_card_verdicts"
                 and isinstance(rec.result_data, dict)), None)
    if not data:
        return draft
    strong_q = re.search(r"\b(?:strongest|best cards?|mvps?)\b", question, re.IGNORECASE)
    weak_q = re.search(r"\b(?:weak(?:est)?|worst|under-?perform\w*|dead cards?|cut|weak links?)\b",
                       question, re.IGNORECASE)
    blocks = []
    for key, asked, title in (("weak", weak_q, "Measured weakest cards"),
                              ("strong", strong_q, "Measured strongest cards")):
        rows = data.get(key) or []
        if not asked:
            continue
        if any(r["name"] in draft for r in rows):
            continue
        if rows:
            blocks.append(title + ":\n" + "\n".join(f"- {r['why']}" for r in rows))
        elif key == "weak":
            blocks.append("No card in the deck measured as weak.")
    return "\n\n".join(blocks + [draft]) if blocks else draft


def _prefetch_card_verdicts(ctx, question, tool_trace, all_results, messages) -> bool:
    """A weak/strong-card question gets get_card_verdicts before the model writes (qwen3:14b
    otherwise reaches for the swap search and names no card)."""
    if not _VERDICT_Q_RE.search(question):
        return False
    call = {"id": "auto-verdicts", "type": "function",
            "function": {"name": "get_card_verdicts", "arguments": "{}"}}
    messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
    result = call_tool(ctx, "get_card_verdicts", {})
    all_results.append(result)
    tool_trace.append(ToolCallRecord(name="get_card_verdicts", args={}, result_data=result.data))
    messages.append({"role": "tool", "tool_call_id": call["id"],
                     "content": json.dumps(result.data, ensure_ascii=False, default=str)})
    note = ("Answer the weak/strong-card part FIRST from get_card_verdicts: name each card it "
            "lists with its own reason. If its list is empty, say no card measured as weak (or "
            "strong). Then answer any replacement part from a measured swap.")
    if _REPLACE_Q_RE.search(question) and any(
            w.get("kind") == "redundant" for w in result.data.get("weak", [])):
        # The weak cards are the most replaceable copies of an OVER-supplied role; the natural
        # replacement fills the most UNDER-supplied one -- exactly suggest_role_swap's search
        # (owned adds, cuts whose every role is over target, measured with a cost check).
        rcall = {"id": "auto-verdict-role-swap", "type": "function",
                 "function": {"name": "suggest_role_swap", "arguments": "{}"}}
        messages.append({"role": "assistant", "content": "", "tool_calls": [rcall]})
        swap = call_tool(ctx, "suggest_role_swap", {})
        all_results.append(swap)
        tool_trace.append(ToolCallRecord(name="suggest_role_swap", args={},
                                         result_data=swap.data))
        messages.append({"role": "tool", "tool_call_id": rcall["id"],
                         "content": json.dumps(swap.data, ensure_ascii=False, default=str)})
        note += (" For the replacement, use suggest_role_swap above: it adds an owned card for "
                 "the deck's most under-supplied role and says what that costs.")
    messages.append({"role": "user", "content": note})
    return True


_SCOUT_Q_RE = re.compile(
    r"\b(?:scout\w*|scouting report|how (?:does|do) (?:my|this) deck (?:stack up|measure up|compare|do)|"
    r"what(?:'s| is| are) (?:my|this) deck(?:'s)? (?:weak|vulnerable) (?:to|against)|"
    r"weak (?:to|against)|matchups?)\b", re.IGNORECASE)


def _prefetch_scouting_report(ctx, question, tool_trace, all_results, messages) -> bool:
    """A scouting-report / weak-against / matchup question gets Forge's cached scouting report
    before the model writes, so it is answered from the measured lines (qwen3:14b otherwise
    improvises from general Magic knowledge). Nothing cached: no prefetch -- the tool stays
    callable and says so honestly."""
    if not _SCOUT_Q_RE.search(question) or not getattr(ctx, "scout", None):
        return False
    call = {"id": "auto-scout", "type": "function",
            "function": {"name": "get_scouting_report", "arguments": "{}"}}
    messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
    result = call_tool(ctx, "get_scouting_report", {})
    all_results.append(result)
    tool_trace.append(ToolCallRecord(name="get_scouting_report", args={}, result_data=result.data))
    messages.append({"role": "tool", "tool_call_id": call["id"],
                     "content": json.dumps(result.data, ensure_ascii=False, default=str)})
    messages.append({"role": "user", "content": (
        "Answer from get_scouting_report: use its own lines for what the deck is weak against, "
        "how it wins and how fast, and say what its caveats list as NOT measured (for example "
        "matchups not run). Do not add weaknesses or matchups it does not list.")})
    return True


_REPLACE_Q_RE = re.compile(
    r"\b(?:replace\w*|instead|swap\w*|in (?:their|its) place|what (?:should|could|would) "
    r"(?:i )?(?:add|put in|go in))\b", re.IGNORECASE)


_SYNERGY_Q_RE = re.compile(
    r"\b(?:synerg\w*|combo\w*|work\w* (?:well )?with|good with|pairs? (?:well )?with|"
    r"interact\w* with|good in (?:this|my) deck)\b", re.IGNORECASE)

_LENS_NUDGE = (
    "Commander lens fact(s) for the card(s) the player asked about -- how THIS deck's commander "
    "changes what the card does. Measured, not a guess: when the question is whether to cut, keep "
    "or add one of these cards, answer that FIRST from this fact and cite it (the card and what it "
    "does with the commander), then answer any other part of the question. ")


def _prefetch_commander_synergy(ctx, question, tool_trace, all_results, messages) -> list[dict]:
    """A question naming a card the commander lens has a fact for -- in the deck ("should I cut
    X?") or one the deck could add ("should I add X?") -- gets that fact in front of the model
    before it writes. Live 2026-10-19 "should I cut Blasphemous Act?" on a Smaug
    deck went down the swap-search path and never mentioned that Blasphemous Act makes Smaug 13
    Treasure; qwen3:14b ignores prompt-only rules (cf. `_prefetch_role_table`). The fact comes
    from the lookup_card results `_prelookup_question_cards` already made (lookup_card carries
    `commander_synergy` for a deck card), so the same results arm gate check 16's synergy_cards.
    A named card the pre-lookup cap left out is looked up here. Offline and cheap."""
    looked = {rec.args.get("name"): rec.result_data for rec in tool_trace
              if rec.name == "lookup_card" and isinstance(rec.result_data, dict)}
    facts: list[dict] = []
    no_fact: list[str] = []
    for name in _question_card_names(question, ctx.all_card_names):
        data = looked.get(name)
        if data is None:
            result = call_tool(ctx, "lookup_card", {"name": name})
            all_results.append(result)
            tool_trace.append(ToolCallRecord(name="lookup_card", args={"name": name},
                                             result_data=result.data))
            data = result.data
        syn = (data or {}).get("commander_synergy") if isinstance(data, dict) else None
        if not syn:
            if ((data or {}).get("found") and _SYNERGY_Q_RE.search(question)
                    and name not in {c.name for c in _commanders(ctx)}):
                no_fact.append(data.get("name", name))
            continue
        facts.append({"card": data.get("name", name), "kind": syn.get("kind"),
                      "reason": syn.get("reason"), "treasure": syn.get("treasure", 0),
                      "aimed": syn.get("treasure_if_aimed_at_commander", 0),
                      "in_deck": syn.get("in_deck", True)})
    if facts:
        lines = []
        for f in facts:
            where = "" if f["in_deck"] else ", not in the deck yet"
            line = f"- {f['card']} ({f['kind']}{where}): {f['reason']}"
            if f["treasure"]:
                line += f"; about {f['treasure']} Treasure when it resolves with the commander out"
            if f["aimed"]:
                line += (f"; aimed at the commander (instead of at something to remove) it makes "
                         f"{f['aimed']} Treasure -- a real payoff, so never call it no benefit")
            lines.append(line + ".")
        messages.append({"role": "user", "content": _LENS_NUDGE + "\n" + "\n".join(lines)})
    if no_fact and _commanders(ctx):
        # Live 2026-11-09 (Smaug, Dauthi Voidwalker): with no lens fact the model answered "I
        # cannot determine if it synergizes" although the lens HAD determined it -- nothing in
        # the commander's text reacts to the card. That absence is the answer.
        cmds = "; ".join(f"{c.name}: \"{(c.oracle_text or '').strip()}\""
                         for c in _commanders(ctx))
        messages.append({"role": "user", "content": (
            "Commander lens: no interaction found between " + ", ".join(no_fact) + " and the "
            "commander. Its own text, for reference -- " + cmds + ". Answer the synergy question "
            "plainly: nothing in the commander's text reacts to that card, so there is no direct "
            "synergy; then say in one sentence what the card does on its own, from its lookup. "
            "Do not say you cannot determine it.")})
    return facts


_CASTABILITY_RE = re.compile(
    r"\b(?:cast|play)\w*\b.*\b(?:reliabl\w*|consistent\w*|on\s+curve|on\s+time|turn\s+\d+|"
    r"colou?r\w*|mana\s+base|enough\s+(?:black|white|blue|red|green|sources))",
    re.IGNORECASE | re.DOTALL)
_TURN_RE = re.compile(r"\bturn\s+(\d{1,2})\b", re.IGNORECASE)
def _prefetch_castability(ctx, question, tool_trace, all_results, messages) -> list[dict]:
    """A question about CASTING a deck card on time runs `card_castability` for it before the
    model writes, as a real tool call (a user-role note was ignored: "no castability data was
    provided in the tool results"). Live 2026-10-23 "Can I reliably cast Sign in Blood on turn
    2?" on a deck with 17 black sources got "Yes ... if you have access to two black mana" --
    true of every card and false here (41%). Offline: manabase math only."""
    if not _CASTABILITY_RE.search(question or ""):
        return []
    in_deck = {c.name for c, _q in ctx.resolved.cards} | {
        c.name for c in (getattr(ctx.resolved, "commanders", None) or [])}
    asked_turn = _TURN_RE.search(question)
    names = [n for n in _question_card_names(question, ctx.all_card_names) if n in in_deck]
    facts: list[dict] = []
    for i, name in enumerate(names):
        args = {"name": name}
        if asked_turn:
            args["turn"] = int(asked_turn.group(1))
        call = {"id": f"auto-cast-{i}", "type": "function",
                "function": {"name": "card_castability", "arguments": json.dumps(args)}}
        messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
        result = call_tool(ctx, "card_castability", args)
        all_results.append(result)
        tool_trace.append(ToolCallRecord(name="card_castability", args=args, result_data=result.data))
        messages.append({"role": "tool", "tool_call_id": call["id"],
                         "content": json.dumps(result.data, ensure_ascii=False, default=str)})
        if result.data.get("found"):
            facts.append(result.data)
    return facts


_UNCITED_RULE_RE = re.compile(r"cites rule '([^']+)', which was never looked up this turn")
_RULE_PARENT_RE = re.compile(r"^(\d{3}\.\d+)[a-z]?$")
_SIBLING_CAP = 10


def _lookup_uncited_rules(ctx, reasons, tool_trace, all_results, messages) -> list[str]:
    """For each rule the draft cited without retrieving it, run get_rule on it AND its sibling
    sub-rules (same parent number), then let the model re-check. Live 2026-10-01 a stack answer
    cited 601.2a (real, unretrieved) and fell back three times. Siblings ride along because the
    known failure here is a real-but-WRONG sibling (MENTOR_HANDOFF round 5: 506.3a cited where
    506.3b applied) -- the model must see the alternatives side by side, never just the number
    it already reached for. A number the corpus does not hold is fetched as not-found and the
    citation stays unlicensed."""
    cited = [m.group(1) for m in map(_UNCITED_RULE_RE.search, reasons) if m]
    return _fetch_rule_families(ctx, cited, tool_trace, all_results, messages, "auto-rule")


def _rule_family(rules: dict, number: str) -> list[str]:
    """`number`, its parent rule and every lettered sibling (parent first), capped."""
    parent = _RULE_PARENT_RE.match(number)
    family = [number]
    if parent:
        base = parent.group(1)
        sibs = sorted(k for k in rules if k == base or re.fullmatch(re.escape(base) + r"[a-z]", k))
        family = [base] + [k for k in sibs if k != base] if base in rules else sibs or [number]
    return family[:_SIBLING_CAP]


def _prefetch_question_rules(ctx, question, tool_trace, all_results, messages) -> list[str]:
    """A question that NAMES a rule ("is it 704.5c?") gets that rule's family fetched before the
    model answers, so the right sibling's text is in hand beside the one the player guessed --
    and gate check 14 can compare them. Live 2026-10-05 the model confirmed 603.3d for what
    603.3 says, having only ever seen 603.3d."""
    asked = list(dict.fromkeys(gate_mod.RULE_NUM_RE.findall(question or "")))
    return _fetch_rule_families(ctx, asked, tool_trace, all_results, messages, "auto-q-rule",
                                cap=_PREFETCH_RULE_CAP)


# A family runs to ~4k characters (702.19, trample); three named rules would put ~30 rule texts
# in front of the model. The named rules themselves always come first.
_PREFETCH_RULE_CAP = 20


def _fetch_rule_families(ctx, numbers, tool_trace, all_results, messages, id_prefix,
                         cap: int | None = None) -> list[str]:
    rules = getattr(getattr(ctx, "cr", None), "rules", None) or {}
    already = {str(t.args.get("number", "")) for t in tool_trace if t.name == "get_rule"}
    wanted: list[str] = []
    family = [n for cited in numbers for n in _rule_family(rules, cited)]
    for number in (list(numbers) + family if cap else family):
        if number not in already and number not in wanted:
            wanted.append(number)
    wanted = wanted[:cap] if cap else wanted
    if not wanted:
        return []
    calls = [{"id": f"{id_prefix}-{i}", "type": "function",
              "function": {"name": "get_rule", "arguments": json.dumps({"number": n})}}
             for i, n in enumerate(wanted)]
    messages.append({"role": "assistant", "content": "", "tool_calls": calls})
    for call, number in zip(calls, wanted):
        result = call_tool(ctx, "get_rule", {"number": number})
        all_results.append(result)
        tool_trace.append(ToolCallRecord(name="get_rule", args={"number": number},
                                         result_data=result.data))
        messages.append({"role": "tool", "tool_call_id": call["id"],
                         "content": json.dumps(result.data, ensure_ascii=False, default=str)})
    return wanted


_MISTYPED_RE = re.compile(r"calls '([^']+)' an? \w+, but its type line this turn is")


def _lookup_mistyped_cards(ctx, reasons, tool_trace, all_results, messages) -> list[str]:
    """Run lookup_card for each card a check-9 reason names that was not already looked up
    this turn; append the synthetic call + result to `messages`, `tool_trace` and `all_results`
    (the same shape the tool loop writes). Returns the names looked up."""
    already = {str(t.args.get("name", "")).lower() for t in tool_trace if t.name == "lookup_card"}
    names: list[str] = []
    for reason in reasons:
        m = _MISTYPED_RE.search(reason)
        if m and m.group(1).lower() not in already and m.group(1) not in names:
            names.append(m.group(1))
    if not names:
        return []
    calls = [{"id": f"auto-lookup-{i}", "type": "function",
              "function": {"name": "lookup_card", "arguments": json.dumps({"name": n})}}
             for i, n in enumerate(names)]
    messages.append({"role": "assistant", "content": "", "tool_calls": calls})
    for call, name in zip(calls, names):
        result = call_tool(ctx, "lookup_card", {"name": name})
        all_results.append(result)
        tool_trace.append(ToolCallRecord(name="lookup_card", args={"name": name},
                                         result_data=result.data))
        messages.append({"role": "tool", "tool_call_id": call["id"],
                         "content": json.dumps(result.data, ensure_ascii=False, default=str)})
    return names


def _coach_topic(ctx, question: str) -> str | None:
    """The whole-deck topic mentor/coach.py answers for this question, or None."""
    if gate_mod.RULE_NUM_RE.search(question or ""):
        return None
    cmds = {c.name for c in _commanders(ctx)}
    named = [n for n in _question_card_names(question, ctx.all_card_names) if n not in cmds]
    return coach.topic_for(question, names_card=bool(named))


_COACH_NOTE = (
    "Answer from the deck_coach brief above. It already holds the measured facts and the concrete "
    "next steps, so keep every point and every card name in it, keep its order, and say it in your "
    "own friendly words. Do not add cards, numbers or weaknesses of your own. If it says the player "
    "does not own a card, say so too. If the question asks for something the brief does not cover, "
    "say what you do not know.")


def _prefetch_coach(ctx, topic, question, tool_trace, all_results, messages) -> dict | None:
    """Run the coach for a whole-deck question before the model writes. Its brief is a complete
    answer on its own, so the turn can no longer end empty: `_coached` falls back to it."""
    args = {"topic": topic}
    call = {"id": "auto-coach", "type": "function",
            "function": {"name": "deck_coach", "arguments": json.dumps(args)}}
    result = call_tool(ctx, "deck_coach", {**args, "question": question})
    if not (result.data or {}).get("brief"):
        return None
    other = next((t for t in coach.topics_in(question) if t != topic), None)
    if other and topic != coach.TROUBLE:
        # two questions in one: both briefs, in the order they were asked
        more = call_tool(ctx, "deck_coach", {"topic": other, "question": question})
        if (more.data or {}).get("brief"):
            pair = [dict(result.data), dict(more.data)]
            if coach.IMPROVE in (topic, other):         # the improve brief says it in full
                for p in pair:
                    p["brief"] = p["brief"].split("\n\nWhere to start: ")[0]
            if coach.topics_in(question)[0] == other:
                pair.reverse()
            merged = {k: pair[0][k] + pair[1][k] for k in ("anchors", "not_owned", "whole_names")}
            result = dataclasses.replace(
                result, card_names=result.card_names | more.card_names,
                data={**result.data, **merged, "brief": pair[0]["brief"] + "\n\n" + pair[1]["brief"],
                      "facts": [p["facts"] for p in pair]})
    messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
    all_results.append(result)
    tool_trace.append(ToolCallRecord(name="deck_coach", args=args, result_data=result.data))
    messages.append({"role": "tool", "tool_call_id": call["id"], "content": result.data["brief"]})
    messages.append({"role": "user", "content": _COACH_NOTE})
    if topic == coach.IMPROVE:
        # In the trace only: the panel offers "Run full swap search" from an unavailable lookup.
        axis = _analysis_axis(ctx)
        if axis:
            measured = call_tool(ctx, "get_measured_swaps", {"axis": axis})
            tool_trace.append(ToolCallRecord(name="get_measured_swaps", args={"axis": axis},
                                             result_data=measured.data))
    return result.data


def _analysis_axis(ctx) -> str | None:
    from mythgauntlet.mentor import tools as tools_mod
    from mythgauntlet.ratings import advisor
    try:
        return advisor.weakest_axis(tools_mod._analysis_for(ctx))
    except Exception:       # noqa: BLE001 - only decides whether a button is offered
        return None


# A question that adds a condition the brief knows nothing about still goes to the model.
_CONDITION_RE = re.compile(
    r"\$|\b(?:budget|cheap\w*|afford|price|cost|under|less\s+than|only|without|instead|unless|but|"
    r"because|if|when|since|except|besides|rather|theme\w*|flavou?r|friend\w*|why|explain|compare\w*)\b",
    re.I)
_MONEY_RE = re.compile(r"\$|\b(?:budget|cheap\w*|afford|price|buying|spend\w*)\b", re.I)
_PLAIN_WORDS = 16
_NO_ANSWER_RE = re.compile(
    r"\b(?:don'?t|do\s+not)\s+have\s+enough\b|\bnot\s+enough\s+(?:information|data)\b", re.I)


def _ships_as_written(question: str, brief: dict) -> bool:
    """Whether the coach's brief IS the answer. Live 2026-12-21 qwen3:14b reworded nine of them:
    no fact gained, and three went wrong ("Smaug or Wicked Worm" for the card Smaug, Wicked Worm;
    "Bracket 2 doesn't allow any combos"; a combo said to win on the deck's average turn)."""
    if brief["topic"] == coach.TROUBLE:         # "...when I'm ahead", "why ..." describe the complaint
        return not _MONEY_RE.search(question)
    return (len(question.split()) <= _PLAIN_WORDS and not _CONDITION_RE.search(question)
            and len(coach.topics_in(question)) <= 2)


def _goal_help(ctx, question: str, tool_trace: list, all_results: list) -> str:
    """For each goal no measured swap was found for, the cards that usually help with it (live
    2026-12-21: "faster or more resilient?" took two minutes and ended at "no measured
    improvement"). Licensed like any tool result; "" when a swap was found or nothing fits."""
    if getattr(ctx, "resolved", None) is None:
        return ""
    found = _swap_data_by_axis(tool_trace)
    empty = [ax for ax in _goal_axes(question) if not (found.get(ax) or {}).get("improving_swap_found")]
    b = coach.axis_brief(ctx, empty) if empty else None
    if b is None or not b.text:
        return ""
    all_results.append(ToolResult(data={"brief": b.text}, card_names=frozenset(b.card_names)))
    return b.text


def _coached(draft: str, brief: dict | None, lead: str = "") -> str:
    """The draft when it kept the brief's substance, else the brief itself. Never both: two
    versions of one answer read as a contradiction. `lead` (the role table, for a question that
    also asks for counts) goes in front of the brief."""
    if brief is None:
        return draft
    shaped = coach.Brief(brief["topic"], brief["brief"], whole_names=list(brief.get("whole_names") or []), anchors=list(brief.get("anchors") or []),
                         not_owned=list(brief.get("not_owned") or []))
    return draft if coach.covers(draft, shaped) else lead + brief["brief"]


def _limits(tool_trace: list, max_tokens: int) -> tuple[int, int]:
    """(max_tokens, max_chars) for this turn: widened once get_power_profile has run."""
    if any(t.name in ("get_power_profile", "deck_coach") for t in tool_trace):
        return max(max_tokens, PROFILE_MAX_TOKENS), gate_mod.MAX_CHARS_PROFILE
    return max_tokens, gate_mod.MAX_CHARS


_HISTORY_ROLES = {"user", "assistant"}


# The honest "I could not answer" reply. A module constant so history sanitising can recognise it.
FALLBACK_TEXT = (
    "I looked into that, but I couldn't put together an answer I'm confident is "
    "fully accurate -- I don't want to guess on this one. Try asking a narrower "
    "version of the question, or ask me to look up a specific card or rule directly."
)


def _sanitize_history(history: list[dict] | None) -> list[dict]:
    """Only `user`/`assistant` turns with plain string content are trusted into the
    outgoing message list. `history` is client-supplied (it round-trips through the
    Forge UI and the engine's `/mentor/chat` request body), and this endpoint is
    stateless per request -- nothing here re-derives the real conversation, so a
    `role: "system"` entry could override `SYSTEM_PROMPT` and a `role: "tool"` entry
    could forge a fake prior tool result the gate would then treat as genuinely verified.
    Silently dropped rather than rejected with an error: an old/malformed history entry
    (a client bug, not necessarily an attack) shouldn't break the whole turn when simply
    ignoring it is safe."""
    safe: list[dict] = []
    for turn in history or []:
        if not isinstance(turn, dict):
            continue
        role, content = turn.get("role"), turn.get("content")
        if role in _HISTORY_ROLES and isinstance(content, str):
            safe.append({"role": role, "content": content})
    # Our own "could not answer" reply is not evidence of anything. Left in, the model reads
    # "I couldn't put together an answer" as the established tone of the conversation and
    # echoes it for the NEXT question in about a second, with no tool call (found 2026-11-04:
    # 6 of 6 instant 'cards' fallbacks followed a fallback overview). Drop that turn and the
    # question it answered, so the follow-up is asked fresh.
    cleaned: list[dict] = []
    for turn in safe:
        if turn["role"] == "assistant" and turn["content"].strip() == FALLBACK_TEXT:
            if cleaned and cleaned[-1]["role"] == "user":
                cleaned.pop()
            continue
        cleaned.append(turn)
    return cleaned


def ask(
    ctx: MentorContext,
    question: str,
    history: list[dict] | None = None,
    *,
    model: str = DEFAULT_MODEL,
    temperature: float = DEFAULT_TEMPERATURE,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> MentorReply:
    """`_ask`, except that a whole-deck question is still answered when the model is not running:
    the coach's brief needs no LLM. Any other question raises `LLMUnavailable` as before."""
    tool_trace: list[ToolCallRecord] = []
    try:
        return _ask(ctx, question, history, tool_trace, model=model, temperature=temperature,
                    max_tokens=max_tokens)
    except LLMUnavailable:
        brief = next((t.result_data for t in tool_trace if t.name == "deck_coach"), None)
        if brief is None:
            raise
        return MentorReply(text=brief["brief"], gated=True, tool_trace=tool_trace,
                           gate_rejections=[])


def _ask(
    ctx: MentorContext,
    question: str,
    history: list[dict] | None,
    tool_trace: list,
    *,
    model: str,
    temperature: float,
    max_tokens: int,
) -> MentorReply:
    """Run the tool loop for one question, then gate the draft before returning it.

    `history` is prior turns as OpenAI-shaped messages (user/assistant only -- no tool
    calls carried across questions, so each question re-verifies rather than trusting a
    stale tool result from three questions ago). Sanitized via `_sanitize_history` before
    use -- a `system`/`tool`-role entry is dropped rather than trusted, since this route
    is stateless and has no other way to tell a genuine prior turn from an injected one.
    """
    messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(_sanitize_history(history))
    messages.append({"role": "user", "content": question})

    all_results: list[ToolResult] = []
    known_names = ctx.all_card_names
    # A card the PLAYER names is the subject of the question, so its real text is always looked
    # up before the model writes a word -- live 2026-10-01 a false premise ("Since Sol Ring only
    # costs 2 mana...") went uncorrected because the model never looked Sol Ring up and so had
    # no mana cost to correct it with. Offline and cheap (a card-DB read per name).
    _prelookup_commanders(ctx, tool_trace, all_results, messages)
    _prelookup_question_cards(ctx, question, known_names, tool_trace, all_results, messages)
    _prefetch_commander_synergy(ctx, question, tool_trace, all_results, messages)
    _prefetch_question_rules(ctx, question, tool_trace, all_results, messages)
    # the question as the role table and gate check 15 read it: "out of gas" is a draw question
    topic = _coach_topic(ctx, question)
    if topic == coach.OVERVIEW and _SCOUT_Q_RE.search(question) and getattr(ctx, "scout", None):
        topic = None        # the full scouting report is cached: it says more than the overview
    role_q = ((question + " Do I run enough card draw? What should I add?")
              if topic is None and _OUT_OF_GAS_RE.search(question) else question)
    # the coach's brief names adds and cuts itself, so its turn skips the re-simulated role swap
    _prefetch_role_table(ctx, role_q, tool_trace, all_results, messages, swap=topic is None)
    _prefetch_castability(ctx, question, tool_trace, all_results, messages)
    brief = None
    if topic is not None:
        # The coach covers these; the verdict list used to hijack "weak against" and "strongest
        # combos" (live 2026-11-11: answered with the deck's weakest cards).
        brief = _prefetch_coach(ctx, topic, question, tool_trace, all_results, messages)
        if brief is not None and _ships_as_written(question, brief):
            ready = _with_card_types(
                gate_mod.ClaimBudget.from_tool_results(all_results, known_names), ctx)
            table = (gate_mod.role_table_paragraph(ready.role_summary) + "\n\n"
                     if ready.role_summary and verdicts.is_role_question(role_q) else "")
            text = table + brief["brief"]
            if not gate_mod.check(text, ready, question=role_q,
                                  max_chars=_limits(tool_trace, max_tokens)[1]):
                return MentorReply(text=text, gated=True, tool_trace=tool_trace,
                                   gate_rejections=[])
    if brief is None:
        _prefetch_card_verdicts(ctx, question, tool_trace, all_results, messages)
        _prefetch_scouting_report(ctx, question, tool_trace, all_results, messages)

    nudged = False
    swap_nudged = False
    dual_nudged = False
    fallback_forced = False
    for _ in range(MAX_TOOL_TURNS):
        msg = _post_chat(messages, model=model, temperature=temperature,
                         max_tokens=_limits(tool_trace, max_tokens)[0])
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            draft = _strip(msg.get("content") or "")
            owed = [] if fallback_forced or brief is not None else _owed_fallback_axes(question, tool_trace)
            if owed:
                # D2 residual (found 2026-10-01 running the bench against main): with no cached full
                # search qwen3:14b stops at "run Advise" after get_measured_swaps says available
                # false, and ignores the nudge too (resilience 1/9). The quick search is owed, so run
                # it ourselves, once per axis, exactly as if the model had called it.
                fallback_forced = True
                msg = {"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"auto-{ax}", "type": "function", "function": {"name": "suggest_swap",
                                                        "arguments": json.dumps({"axis": ax})}}
                    for ax in owed]}
                tool_calls = msg["tool_calls"]
            else:
                if not nudged and _announces_a_lookup(draft):
                    # The model SAID it would look something up and ended its turn instead of
                    # calling the tool (live, qwen3:14b: "I'll look into your collection to
                    # find a card..." with no suggest_swap call, so the answer never contained
                    # the measurement it promised). One nudge per turn, then whatever it says
                    # goes to the gate as usual.
                    nudged = True
                    messages.append({"role": "assistant", "content": draft})
                    messages.append({"role": "user", "content": _LOOKUP_NUDGE})
                    continue
                if (not swap_nudged and brief is None and _wants_a_swap(question)
                        and not _has_swap_answer(tool_trace)):
                    swap_nudged = True
                    messages.append({"role": "assistant", "content": draft})
                    messages.append({"role": "user", "content": _SWAP_NUDGE})
                    continue
                if not dual_nudged:
                    missing = _missing_goal_axes(question, tool_trace)
                    if missing:
                        dual_nudged = True
                        messages.append({"role": "assistant", "content": draft})
                        messages.append({"role": "user", "content": _dual_goal_nudge(missing)})
                        continue
                break
        messages.append(msg)
        for tc in tool_calls:
            fn_name = tc["function"]["name"]
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            if fn_name in ("suggest_swap", "get_measured_swaps"):
                args = _route_swap_axis(question, args)
            if fn_name == "suggest_swap":
                # D2: a cached FULL search beats the quick in-chat one, and qwen3:14b keeps
                # reaching for suggest_swap regardless of the prompt -- so look first,
                # deterministically. Available: that result IS the answer (no 4-simulation
                # search). Unavailable: the trace still records it (the UI offers "Run full
                # swap search" from it) and the quick search runs, flagged as shallow.
                measured = _measured_first(ctx, args, tool_trace)
                if measured is not None and measured.data.get("available"):
                    all_results.append(measured)
                    tool_trace.append(ToolCallRecord(
                        name="get_measured_swaps", args={"axis": measured.data.get("axis")},
                        result_data=measured.data))
                    messages.append({
                        "role": "tool", "tool_call_id": tc.get("id", fn_name),
                        "content": json.dumps(measured.data, ensure_ascii=False, default=str),
                    })
                    continue
                if measured is not None:
                    tool_trace.append(ToolCallRecord(
                        name="get_measured_swaps", args={"axis": measured.data.get("axis")},
                        result_data=measured.data))
            result = call_tool(ctx, fn_name, args)
            if fn_name == "suggest_swap" and result.data.get("found"):
                result = ToolResult(
                    data={**result.data, "search_depth": _SHALLOW_NOTE},
                    card_names=result.card_names, rule_numbers=result.rule_numbers)
            all_results.append(result)
            tool_trace.append(ToolCallRecord(name=fn_name, args=args, result_data=result.data))
            messages.append({
                "role": "tool",
                "tool_call_id": tc.get("id", fn_name),
                "content": json.dumps(result.data, ensure_ascii=False, default=str),
            })
    else:
        # Hit MAX_TOOL_TURNS without a final answer -- the muse-glimmer failure shape.
        # Stop calling tools and force a direct answer from what's already been gathered.
        messages.append({
            "role": "user",
            "content": "Stop calling tools now and answer directly from what you already "
                       "have, or say you don't have enough to answer precisely.",
        })
        msg = _post_chat(messages, model=model, temperature=temperature,
                         max_tokens=_limits(tool_trace, max_tokens)[0])
        draft = _strip(msg.get("content") or "")

    tokens, chars = _limits(tool_trace, max_tokens)
    helps = _goal_help(ctx, question, tool_trace, all_results) if brief is None else ""
    if helps:
        chars = max(chars, gate_mod.MAX_CHARS_PROFILE)
    budget = gate_mod.ClaimBudget.from_tool_results(all_results, known_names)
    budget = _with_card_types(budget, ctx)
    gate_rejections: list[tuple[str, list[str]]] = []

    # A synergy question about a card the lens found nothing for, answered "I cannot determine /
    # I don't know your commander" although the commander is right there: qwen3:14b ignores the
    # prefetch's instruction (live 2026-11-09, Dauthi Voidwalker on Smaug, every retry). The
    # absence IS the measured answer, so ship it from the tool results instead.
    absent = _no_lens_fact_cards(ctx, question, tool_trace)
    if absent and _commanders(ctx) and _NO_COMMANDER_INFO_RE.search(draft):
        draft = _synergy_absence_answer(ctx, absent)

    lead = (gate_mod.role_table_paragraph(budget.role_summary) + "\n\n"
            if budget.role_summary and verdicts.is_role_question(role_q) else "")
    for attempt in range(MAX_GATE_ATTEMPTS):
        if helps and _NO_ANSWER_RE.search(draft):
            draft = ""              # "I don't have enough information", over advice we do have
        draft = _complete_dual(question, tool_trace, draft)
        draft = _verdict_paragraph(question, tool_trace, draft)
        draft = _coached(draft, brief, lead)
        if helps and helps not in draft:
            draft = (draft.rstrip() + "\n\n" + helps).strip()
        if absent and _commanders(ctx) and _NO_COMMANDER_INFO_RE.search(draft):
            draft = _synergy_absence_answer(ctx, absent)
        reasons = gate_mod.check(draft, budget, question=role_q, max_chars=chars)
        if not reasons:
            return MentorReply(text=draft, gated=True, tool_trace=tool_trace,
                               gate_rejections=gate_rejections)
        gate_rejections.append((draft, reasons))
        if attempt == MAX_GATE_ATTEMPTS - 1:
            # A whole-deck question always has a true, complete answer in hand.
            if brief is not None:
                for text in (lead + brief["brief"], brief["brief"]):
                    if not gate_mod.check(text, budget, question=role_q, max_chars=chars):
                        return MentorReply(text=text, gated=True, tool_trace=tool_trace,
                                           gate_rejections=gate_rejections)
            # Check 15 is the one rejection the turn already holds a complete, licensed cure for:
            # the role table itself. Shipping "I couldn't answer" over a table we have would be
            # worse than prepending it, so the last draft gets the table in front (same idiom
            # as `_complete_dual`) and is checked again like any other text.
            if budget.role_summary and all(gate_mod.is_role_report_reason(r) for r in reasons):
                completed = gate_mod.role_table_paragraph(budget.role_summary) + "\n\n" + draft
                if not gate_mod.check(completed, budget, question=role_q, max_chars=chars):
                    return MentorReply(text=completed, gated=True, tool_trace=tool_trace,
                                       gate_rejections=gate_rejections)
            # What the tools measured, without the model's prose, beats "I couldn't answer": each of
            # these is a templated sentence over this turn's own results, checked like any draft.
            licensed = [_verdict_paragraph(question, tool_trace, "").strip(), lead.strip(),
                        _synergy_present_answer(question, tool_trace)]
            if absent and _commanders(ctx):
                licensed.append(_synergy_absence_answer(ctx, absent))
            for text in licensed:
                if text and not gate_mod.check(text, budget, question=role_q, max_chars=chars):
                    return MentorReply(text=text, gated=True, tool_trace=tool_trace,
                                       gate_rejections=gate_rejections)
            # Length is the other rejection with a complete cure in hand: when it is the ONLY
            # reason, every faithfulness check already passed, so the draft is true and just too
            # long. Trimming whole trailing sections keeps a subset of it (never a new claim),
            # and it is checked again like any other text. Found 2026-11-04: the isshin overview
            # came back at 2554 chars (cap 2400) three identical times and shipped the fallback.
            if all(gate_mod.is_length_overflow(r) for r in reasons):
                trimmed = gate_mod.trim_to_fit(draft, chars)
                if not gate_mod.check(trimmed, budget, question=role_q, max_chars=chars):
                    return MentorReply(text=trimmed, gated=True, tool_trace=tool_trace,
                                       gate_rejections=gate_rejections)
            break
        # Check 9 (a licensed card given the wrong TYPE): the model usually never looked the card
        # up -- live 2026-10-01 it licensed Sol Ring via check_legality, wrote "Sol Ring is a
        # non-basic land", and ignored the rejection's own correction on every retry. Hand it
        # the real card text by running lookup_card ourselves, exactly as if it had called it.
        looked_up = _lookup_mistyped_cards(ctx, reasons, tool_trace, all_results, messages)
        rules_fetched = _lookup_uncited_rules(ctx, reasons, tool_trace, all_results, messages)
        if looked_up or rules_fetched:
            budget = _with_card_types(
                gate_mod.ClaimBudget.from_tool_results(all_results, known_names), ctx)
        retry_messages = messages + [
            {"role": "assistant", "content": draft},
            {"role": "user", "content": (
                "That answer is not acceptable: " + "; ".join(reasons) + ". "
                + (f"The lookup_card result for {', '.join(looked_up)} is above: use its type "
                   "line and mana cost exactly, and if the question assumed something those "
                   "contradict, correct that assumption first. " if looked_up else "")
                + ("The role table to report, in card counts: "
                   + gate_mod.role_summary_lines(budget.role_summary) + " Put it FIRST, then keep "
                   "every other part of your answer the tool results support (for example a "
                   "measured swap the player asked for) -- do not drop it. "
                   if budget.role_summary and any(gate_mod.is_role_report_reason(r)
                                                  for r in reasons) else "")
                + (f"The text of rules {', '.join(rules_fetched)} is above. Cite a rule ONLY if "
                   "its own text states the specific thing you use it for; when several sibling "
                   "rules share a number, pick the one whose text matches the exact case, and "
                   "if none does, drop the citation. " if rules_fetched else "")
                + (f"It must be at most {chars} characters. Keep the verdicts, strengths and "
                   "weaknesses; cut the long card lists and tables first. "
                   if any(gate_mod.is_length_overflow(r) for r in reasons) else "")
                + "Rewrite it using ONLY facts from the tool results above. If you cannot "
                "answer precisely with what you have, say so honestly instead of guessing."
            )},
        ]
        msg = _post_chat(retry_messages, model=model, temperature=temperature + 0.1,
                          max_tokens=tokens)
        draft = _strip(msg.get("content") or "")

    return MentorReply(text=FALLBACK_TEXT, gated=False, tool_trace=tool_trace,
                       gate_rejections=gate_rejections)
