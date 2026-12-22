"""Audit a corpus deck's bracket LABEL against the official card rules.

The labelled corpus is the reference every bracket measurement is scored against
(`scripts/bracket_accuracy.py`, `ratings/reference.py`, the strength fit). Its labels are the
deck builder's own claim, so a label the official rules forbid is noise the whole pipeline then
learns from: a "Bracket 2" deck holding four Game Changers is not a Bracket 2 deck by the rules'
own text, whatever its builder called it.

The rules themselves live in the repo root's `bracket.py` (`mythgauntlet.bracket_rules`), the same
copy the builder and the estimator read. What the audit adds is the label bookkeeping. Extra turns
and two-card combos are read as the rules' own rule of thumb and list check; intent is something no
list can show, so two pieces that win together are taken at their word.

OLD LABELS. The rules of 2026-12-14 renumbered the ladder: the old Brackets 4 and 5 became the new
5, and the new 4 was carved out of the upper end of the old 3. A label written before that date is
translated once (`translate`) and keeps its original number in a `# bracket_legacy:` line. What a
translation cannot know: an old Bracket 3 deck whose cards are all still legal at 3 may well belong
at the new 4, but nothing in the file says so, and it stays 3.

A failing deck keeps its claim: `mark` rewrites `# bracket: N` to `# bracket_claimed: N` and
adds a `# label_audit:` line, so every `# bracket:` reader drops it from the labelled set and
the deck stays in the corpus. `unmark` restores it, so a re-audit under changed rules is clean.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from mythgauntlet.bracket_rules import RULES_DATE, DeckFacts, deck_facts, rules_floor, violations
from mythgauntlet.data.spellbook import two_card_rule_combos

# `[ \t]*`, not `\s*`: a trailing `\s*$` also eats the newline, and `mark` would join the
# header to the blank line under it
LABEL_RE = re.compile(r"^#[ \t]*bracket:[ \t]*([1-5])[ \t]*$", re.MULTILINE)
CLAIMED_RE = re.compile(r"^#[ \t]*bracket_claimed:[ \t]*([1-5])[ \t]*\n#[ \t]*label_audit:[^\n]*$",
                        re.MULTILINE)
LEGACY_RE = re.compile(r"^#[ \t]*bracket_legacy:[ \t]*([1-5])[ \t]*$", re.MULTILINE)
# when the label was set: the source's own date if we have it, else the day we fetched it
FETCHED_RE = re.compile(r"^#[ \t]*fetched:[ \t]*(\d{4}-\d\d-\d\d)", re.MULTILINE)
LABELLED_RE = re.compile(r"^#[ \t]*labelled:[ \t]*(\d{4}-\d\d-\d\d)", re.MULTILINE)


@dataclass
class LabelAudit:
    label: int
    ok: bool
    reasons: list[str] = field(default_factory=list)


def audit(label: int, facts: DeckFacts) -> LabelAudit:
    """Whether the official card rules allow `label` for a deck with these facts."""
    reasons = violations(label, facts)
    return LabelAudit(label, not reasons, reasons)


def facts_of(resolved, combo_report) -> DeckFacts:
    """`DeckFacts` for a resolved deck. `combo_report` None (a failed lookup) skips the combo
    rule: never assumed clean OR dirty."""
    return deck_facts(resolved.cards, resolved.commanders,
                      None if combo_report is None else two_card_rule_combos(combo_report))


def audit_resolved(resolved, label: int, combo_report) -> LabelAudit:
    return audit(label, facts_of(resolved, combo_report))


def translate(old_label: int, facts: DeckFacts) -> int:
    """A pre-2026-12-14 label on today's ladder. Old 4 and 5 are the new 5 (Wizards' own recap).
    An old 3 holding what is now allowed from 4 up (a two-card combo, fast mana, a fourth Game
    Changer, a second extra turn) is a 4: that is the part of 3 the new bracket was made from."""
    if old_label >= 4:
        return 5
    if old_label == 3 and rules_floor(facts) == 4:
        return 4
    return old_label


def is_old_label(text: str) -> bool:
    """A labelled deck file still on the pre-2026-12-14 ladder."""
    dated = LABELLED_RE.search(text) or FETCHED_RE.search(text)
    return (LEGACY_RE.search(text) is None
            and (LABEL_RE.search(text) or CLAIMED_RE.search(text)) is not None
            and (dated is None or dated.group(1) < RULES_DATE))


def translate_text(text: str, facts: DeckFacts) -> str:
    """A deck file moved to today's ladder, original number kept; unchanged if already there.
    A label the OLD rules had already refused is only renumbered, never promoted to fit."""
    if not is_old_label(text):
        return text
    refused = CLAIMED_RE.search(text)
    old = int((refused or LABEL_RE.search(text)).group(1))
    new = (5 if old >= 4 else old) if refused else translate(old, facts)
    header = f"# bracket: {new}\n# bracket_legacy: {old}"
    return LABEL_RE.sub(header, unmark(text), count=1)


def unmark(text: str) -> str:
    """A deck file's text with an earlier audit undone (its claimed label restored)."""
    return CLAIMED_RE.sub(lambda m: f"# bracket: {m.group(1)}", text, count=1)


def mark(text: str, result: LabelAudit) -> str:
    """A failing deck's text with its label demoted; unchanged if it passed or has no label."""
    if result.ok or not LABEL_RE.search(text):
        return text
    line = "# label_audit: fails the official Bracket {} rules: {}".format(
        result.label, "; ".join(result.reasons))
    return LABEL_RE.sub(lambda _m: f"# bracket_claimed: {result.label}\n{line}", text, count=1)
