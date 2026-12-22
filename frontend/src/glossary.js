// Term definitions for the deck-power UI (Power Profile panel, bracket badges).
// ONE place so a term's wording can't drift between the panel, the compact badges, and
// wherever else it gets reused — the same "two structures must agree" discipline the
// engine side already applies to its own taxonomies (theme patterns, role targets).
//
// Kept short (one sentence, plain language) and honest about WHAT is measured and HOW —
// no marketing copy, matching the engine's own "measures and reports, decides nothing"
// tone. The bracket picker, History and the measured badge all read BRACKET_TERMS. The limits are
// Wizards' rules of December 14, 2026; the engine's copy of them is the repo root's bracket.py.

export const BRACKET_TERMS = {
  1: { label: 'Exhibition', desc: 'Theme over power, around nine turns. No Game Changers, no two-card combos, no mass land denial, and at most one extra-turn card.' },
  2: { label: 'Battlecruiser', desc: 'Longer games won step by step, around eight turns. The same card limits as Bracket 1: no Game Changers, two-card combos or mass land denial.' },
  3: { label: 'Clash', desc: 'Stronger synergy and more disruption, around seven turns. Up to 3 Game Changers, none of them fast mana. No two-card combos or mass land denial.' },
  4: { label: 'High-Power', desc: 'Explosive, well-tuned decks, around five turns. Up to 6 Game Changers, 3 of them fast mana. Combos and extra turns are allowed; mass land denial is not.' },
  5: { label: 'Unlimited', desc: 'No restrictions. Includes cEDH, but not every Bracket 5 deck is cEDH.' },
}

// The five simulated Power Profile axes, plus the badges/chips that sit around them.
export const TERMS = {
  consistency: 'The share of simulated games that go smoothly: mana on track by turn 4, most of the mana used on turns 2-6, and the commander cast on time. Not raw power; a deck can be very consistent and still slow.',
  resilience: "How much of the deck's pressure survives a board wipe: damage dealt over the wipe turn and the 3 turns after it, wiped vs. clean. Measured by simulating the SAME seed clean and wiped, so only the wipe's effect shows up in the difference.",
  interaction: "Removal, counterspells, board wipes and artifact/enchantment answers the deck actually holds — weighted by how cheap and castable they are, not just counted. Breadth only counts answer types the deck's colours can play, so a deck without blue isn't marked down for having no counterspells.",
  table_feel: "How salty this deck will feel to the people across the table, from EDHREC's yearly community survey (each card rated 0-4 for how much players dislike facing it). Shown as a percentile among real decks: 80 means saltier than four in five. It is not a power measure — a weak deck can be salty and a strong one friendly.",
  ceiling: "The deck's best-case draw: a top-percentile lucky hand, including any detected storm go-off or alpha-strike finish. Reads low if a real finisher isn't one the engine can detect yet.",
  pod: 'Can this deck close a real ~4-player table, not just a 1-on-1 duel? A deck can read fast and consistent above and still barely dent a full pod — this axis is what actually answers that.',
  speed: 'How many turns until an unopposed goldfish kill, and how often the deck actually lands one inside the simulated horizon.',
  semantics_coverage: "The share of this deck's cards the engine can execute at full fidelity in simulation, rather than falling back to a simplified read of the oracle text.",
  game_changers: "Cards on Wizards' official list of the most powerful, format-defining cards in Commander. Brackets 1-2 allow none, Bracket 3 up to three (no fast mana), Bracket 4 up to six (three fast mana), Bracket 5 any number.",
  bracket_plays_up: "This deck sits on a bracket boundary the engine can't resolve from the card list alone (see the note below) — read the axes rather than trusting the badge alone.",
  storm_go_off: 'A detected spellslinger/storm engine that can close the game off the combat clock entirely, on a good draw.',
  overrun_alpha: 'A wide board plus a one-shot team pump that can end the game in a single combat step, on a good draw.',
  wincon_redundancy: "How many of a role's cards would need to be answered to fully stop that fast, non-combat kill — a lower number means the plan is more fragile to targeted interaction.",
  kill_clock: "When the deck kills ONE opponent who never interacts, across all the simulated games: the middle half of its kill turns, and the share of games dead by turns 6, 8 and 10. A real table interacts, so treat it as the deck's own pace, not a promise.",
  combo_clock: "How often each combo is fully assembled by each turn, from the same simulated draws and mana: tutors count only for cards their text can actually find, and Commander Spellbook's prerequisites are checked where they can be. 'With combos' is the kill clock when the deck may win by damage OR by assembling a game-ending combo, whichever comes first.",
}

// wincon_redundancy role keys (sim/wincon_redundancy.py — a small, fixed vocabulary).
export const WINCON_ROLE_TERMS = {
  storm_granter: 'Grants extra spell casts or copies, powering a storm-style kill.',
  burn_payoff: "Deals direct damage for each spell cast — the storm engine's actual kill condition.",
  overrun_finisher: 'A one-shot team pump that turns a wide board into lethal combat damage.',
  scaling_burn_finisher: 'A burn spell whose damage scales with mana spent — an X-spell style kill.',
}
