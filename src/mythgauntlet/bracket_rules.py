"""The official bracket rules, from the repo root's `bracket.py` (the one copy).

`manage.bat` starts the engine with the repo root as its working directory, which used to be the
only reason `import bracket` worked; anywhere else the engine fell back to EMPTY rule lists. The
root is found from this file instead, so there is no fallback and no second copy to drift.
"""

from __future__ import annotations

import sys
from pathlib import Path

from mythgauntlet.config import PROJECT_ROOT

if str(PROJECT_ROOT) not in sys.path:
    sys.path.append(str(PROJECT_ROOT))

import bracket as _root  # noqa: E402
from bracket import (  # noqa: E402
    BRACKET_DESCRIPTIONS,
    BRACKET_LABELS,
    BRACKET_RULES,
    FAST_MANA_GAME_CHANGERS,
    GAME_CHANGERS,
    RULES_DATE,
    UNBANNED,
    DeckFacts,
    _gate_text as gate_text,
    extra_turns_of,
    fast_mana_of,
    front_name,
    is_mass_land_denial,
    rules_floor,
    violations,
)

RULES_FILE = Path(_root.__file__)

__all__ = [
    "RULES_FILE",
    "BRACKET_DESCRIPTIONS", "BRACKET_LABELS", "BRACKET_RULES", "FAST_MANA_GAME_CHANGERS", "GAME_CHANGERS", "RULES_DATE",
    "UNBANNED", "DeckFacts", "extra_turns_of", "fast_mana_of", "front_name", "gate_text", "is_mass_land_denial",
    "rules_floor", "violations", "deck_facts",
]


def deck_facts(cards, commanders, two_card_combos=()) -> DeckFacts:
    """`DeckFacts` for engine cards: `cards` is [(Card, count)], `commanders` is [Card].
    `two_card_combos` None means the combo lookup did not run."""
    entries = list(cards) + [(c, 1) for c in commanders]
    return DeckFacts(
        game_changers=tuple(sorted({c.name for c, _n in entries if c.game_changer})),
        extra_turns=sum(n * extra_turns_of(c.name, c.oracle_text) for c, n in entries),
        mass_land_denial=tuple(sorted({c.name for c, _n in entries
                                       if is_mass_land_denial(c.name, c.oracle_text)})),
        two_card_combos=two_card_combos,
    )
