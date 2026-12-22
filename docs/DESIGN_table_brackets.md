# Table brackets: a bracket that predicts whether the game will be fun

Status: design proposal, 2026-11-08; section 6 is the build order. D1-D5 are done and D6 has been run (see the table).

> **2026-12-21:** the rules changed on December 14, 2026 (see `STATUS.md` 0a). Bracket names and
> percentages below are from the older ladder. The dials are unchanged.

## 1. The problem, in our own data

The official system (Exhibition, Core, Upgraded, Optimized, cEDH) is a card-list contract: the
Game Changer list, plus bans on mass land denial, chained extra turns and two-card
infinite combos at the low end. It is a good **floor** ("this deck can't be lower than X") and a
weak **predictor** of how a game will feel. What we measured while building this app:

| Finding | Number |
|---|---|
| Our strength model, fitted to 2,116 player-labelled decks, puts its weight on the Game Changer count | weight 0.70 for Game Changers vs 0.06 interaction, 0.00 kill speed |
| Players' own labels break the official rules often | 11% of 624 audited labels; 24% of Bracket 1 labels |
| The saltiest cards are mostly not Game Changers | 25 of the 40 saltiest (EDHREC survey): Stasis 3.05, Armageddon 2.98, Winter Orb 2.93, Static Orb 2.71, Smokestack, Blood Moon |
| Lock pieces fall between the rules | the official mass-land-denial text covers "keep lands tapped / change what mana is produced", but our gate (and most players) catch only "destroy lands": Winter Orb, Static Orb, Stasis, Blood Moon, Back to Basics all pass |
| Salt alone misses some feel-bad cards | Solitary Confinement scores 1.0 / 4 in the survey: it rarely shows up, so few people rate it, but when it lands one player stops playing the game |
| Low-bracket clocks are slow | the typical Bracket 1-3 deck's average unopposed kill is about T10 (corpus reference); a slow clock is exactly where card-for-card answers compound |

So the bracket mostly tells you **how many famous cards** a deck has. It does not tell you the
four things that decide whether a pod has fun:

1. **Does everyone get to play?** Counterspell walls, stax, locks and theft remove other
   players' turns. A deck with 12 counters and zero Game Changers is "Bracket 2" and still takes
   the game away from three people.
2. **Does the game end when people expect?** A T6 combo and a T14 grind at one table are both
   unfun for someone.
3. **Is the outcome still open in the middle of the game?** Tutors + deterministic combos make
   results predictable. That is the point of competitive play and the opposite of casual play.
4. **Are the four decks on the same level?** Fun is a property of the POD, not of one deck.

Your observation ("at low bracket, tons of interaction and counters just wins") fits the
mechanism: at Bracket 1-2 the threats are fair and the clock is slow, the other decks pack few
answers, and nothing punishes a durdling control deck. Every 1-for-1 plus card draw compounds.
We have not yet measured it in the pod simulator, and we can't yet: the 4-player sim's reactions
are 1-on-1 only (section 6, D5).

## 2. Design principles

- **Rules set the floor; play patterns set the label.** Keep the official gates as the minimum.
  Decide the placement from what the deck DOES to a game, measured, not from what it contains.
- **Measure outcomes, not card names, wherever we can simulate them;** fall back to a card list
  only for effects the simulator can't play (locks), and keep that list short and explicit like
  the Game Changer list.
- **Predict the pod, not the deck.** The output is "will these four decks have a good game",
  with the deck's own number as an input to that.
- **Say why in table language.** Every flag reads like a pre-game talk line: "runs 11
  counterspells", "has two lock pieces", "usually wins T7-T8".

## 3. The proposal: Bracket + Table Contract

Each deck gets a **power bracket** (1-5, as now, but placed by measured power) and **four
dials**, each Low / Medium / High. Together they are the deck's table contract.

### 3.1 Power bracket (keep, re-based)

Placed from measured outcomes: the kill clock (B32), combo clock (B33), consistency, and win
share against a field of bracket peers (B35). Game Changers stay a floor, as the official rules
use them, but stop being most of the score.

### 3.2 Dial A: Denial (does everyone get to play?)

The share of opponents' game actions the deck stops. It has two sources:

- **Measured:** the pod simulator counts opponents' spells countered, permanents stolen or
  locked, turns skipped or taken, and attacks prevented. The output is "opponent actions denied
  per game", relative to bracket peers.
- **Listed:** a short **Lock list** for effects the simulator can't play, kept like the Game
  Changer list. Examples: Stasis, Winter Orb, Static Orb, Smokestack, Rising Waters, Hokori,
  Solitary Confinement, Ensnaring Bridge, Blood Moon, Back to Basics, Drannith Magistrate,
  Grand Arbiter Augustin IV, Humility.

Proposed rule: **Bracket 1-2 allow no Lock list cards, Bracket 3 allows one, Bracket 4+ any.**
A Bracket 1-2 deck with High measured Denial **plays up one bracket** unless the pod opts in to
a control game. This is the change that catches the 12-counterspell "Bracket 2" deck.

### 3.3 Dial B: Pace (when does the game end?)

The deck's kill window, the middle half of its kill turns from B32/B33, read as Fast (before T7),
Typical (T7-T11) or Long (after T11). A pod is happiest when its windows overlap.

### 3.4 Dial C: Inevitability (is the outcome still open?)

How predictable the deck's win is. Inputs:

- tutors that can find a win piece (B33's tutor reach);
- deterministic combos and their assembly rate;
- how narrow the kill window is (the spread from B32).

High Inevitability is the core of Bracket 4-5 and a warning sign at 1-3: "assembles the same
win most games, around T8".

### 3.5 Dial D: Table feel (how will it feel to face?)

EDHREC salt percentile, which we already have, **plus** the Lock list. Lock cards count as salty
even when the survey under-rates them (Solitary Confinement). Shown as information, never as a
power input.

### 3.6 Pod fit (the prediction)

Given four decks, predict a fun game when all of these hold:

- power brackets are within one of each other;
- pace windows overlap;
- no deck's Denial is two steps above the pod's median;
- at most one deck has High Inevitability, unless the pod is a Bracket 4-5 pod.

Each failed check produces a sentence for the pre-game talk.

## 4. What changes for a player

- The badge reads **"Bracket 2 · Denial High · Pace Long"** instead of "Bracket 2". The extra
  words are exactly what the pod needs to hear before shuffling.
- A counter-heavy precon-power deck no longer hides at Bracket 2: it plays up, or carries
  "Denial High" so the pod can choose.
- Lock pieces get the attention Game Changers get, with a list and a rule.
- The bracket you say and the bracket we measure sit side by side (shipped 2026-11-08), so a
  mismatch is visible before the game.

## 5. What it deliberately does not do

- It does not judge whether control decks are good or bad. Denial is a dial, not a penalty; a
  pod that wants a control mirror can opt in.
- It does not put salt into the power bracket. A deck can be weak and salty, or strong and
  friendly.
- It does not invent labels for fun. Section 6 says how we would get them.

## 6. Build order in this app

| Item | What | Depends on |
|---|---|---|
| D1 (**done** 2026-11-08) | Fix the mass-land-denial gate both ways: add tap-down and mana-change effects (Winter Orb, Static Orb, Stasis, Blood Moon, Back to Basics); drop the false positives (Pox, Tectonic Hellion, Magosi, planeswalker ultimates) | none; rerun the bracket accuracy check |
| D2 (**done** 2026-11-08) | Lock list plus a card tagger for denial roles (counter, stax, lock, theft, extra turn, tap-down), checked against a hand-labelled gold set | none |
| D3 (**done** 2026-11-08) | Denial and Inevitability dials from what the engine already measures (D2 tags, B32 spread, B33 tutors and combos) | D2 |
| D4 (**done** 2026-11-08) | Pod fit check over four decks, shown in the strength panel and before `/pod` | D3, B35 |
| D5 (**done** 2026-11-08) | Multiplayer reactions in the pod simulator (counter whichever spell threatens most, not only the 1-on-1 opponent's) so measured Denial and the "counters win low brackets" claim can be tested | none; the largest item |
| D6 (**run** twice; see below) | Validate: in a Bracket 2 field, does a High-Denial deck win far more than its seat share (25%)? If so, the plays-up rule is right. | D5, B35 |
| D7 | Real fun labels: an optional one-tap after-game note in the app ("fun? who ran away with it?"), stored locally, to fit the pod-fit check against real games | D4 |

D1 and D2 are small and independent; D5 is what turns this from a card-list proposal into a
measured one.

**D1 result (2026-11-08).** Rebuilt on Wizards' own wording ("regularly destroy, exile, and bounce
other lands, keep lands tapped, or change what mana is produced by four or more lands per player
without replacing them"; examples Armageddon, Ruination, Sunder, Winter Orb, Blood Moon). Over all
34,733 cards: mass land denial +13 (Winter Orb, Static Orb, Winter Moon, Stasis, Rising Waters,
Hokori, Back to Basics, Blood Moon, Magus of the Moon, Harbinger of the Seas, Contamination,
Infernal Darkness, Ritual of Subdual) and -2 (Pox, a share of lands; Ajani Vengeant's -7). Extra
turns -6 (planeswalker ultimates; Magosi and Wormfang Manta, which skip a turn to take one).
Tectonic Hellion stays: it takes lands on every attack. On the 76 labelled decks whose gate
changed, exact agreement with the label went 36 -> 50 and within-one 64 -> 73; five casual decks
lost a false Bracket 4 floor. The corpus label audit now includes mass land denial (10 more labels
demoted, 2,112 kept), and so does the stated-bracket check in the UI.

**D2 result (2026-11-08).** `ratings/denial.py`. A lock is a permanent's continuous effect that
stops opponents (or every player) from doing a core thing with no way to pay around it, in six
kinds read from the card's own text: untap, spell_limit, draw_limit, attack, cant_lose, ability.
The subject must open the sentence and be generic, so colour hosers ("Blue creatures"), targeted
locks ("those creatures"), narrow subsets ("creatures with flying") and taxes ("unless ... pays":
Ghostly Prison, Propaganda) are not locks; planeswalker ultimates are stripped as in D1. A
three-card `LOCK_LIST` (Tabernacle, Smokestack, Opposition) and a one-card `NOT_LOCKS` (Intruder
Alarm, a combo piece) cover what text can't. Every hit in the Commander-legal pool was reviewed:
58 locks. The deck block also counts counterspells, lasting theft (incl. "You control enchanted
creature"), extra turns and mass land denial; `/analyze` returns it as `denial` and the strength
panel shows it beside Table feel. It does not move the bracket.

Corpus readout (labelled, audited): decks with a lock piece B1 8%, B2 5%, B3 8%, B4 23%, B5 36%;
median counterspells B1-2 0, B3 1, B5 7; decks with 8+ counterspells B1-2 2%, B3 4%, B5 47%. At
casual brackets the typical deck holds no counterspell at all, so one counter-heavy deck at the
table faces none back -- consistent with the observation behind this design, not yet a measured
win rate (D5/D6). Solitary Confinement appears in three Bracket 2 and two Bracket 3 decks; the
EDHREC survey scores it 1.0 of 4, so Table feel alone read one of them "Friendly".

**D3 result (2026-11-08).** `ratings/dials.py`; `/analyze` returns `dials`, shown as three chips
under the bracket badge ("Denial Medium - Pace Typical - Inevitability Low"), each tooltip
carrying its reasons. Never moves the bracket.

- **Denial**: lock or land-denial card 3 points, each counterspell / theft / extra-turn card 1;
  Medium from 4, High from 8 (eight counterspells alone is High). Full labelled corpus: High for
  5% of B1, 2% of B2, 7% of B3, 25% of B4, 61% of B5.
- **Pace**: Fast when a quarter of games or more end by T6 (Bracket 3's six-turn promise), Long
  when under half end by T10, by damage or combo, unopposed. A median was tried first and read
  almost nothing Fast: even a deck whose combo comes first in 75% of games has a combined median
  near T8.
- **Inevitability**: High when a combo wins before damage in half the games, or a quarter with 3+
  tutors, or a game-ending combo with 6+ tutors; Medium for a combo or 4+ tutors.

Sample, 40 labelled decks per bracket: Inevitability High B1 0%, B2 0%, B3 10%, B4 12%, B5 52%;
Pace Long B1-4 22-35%. **Known limit:** Pace reads Fast for only 20% of Bracket 5 decks because
the goldfish under-times cEDH (median B5 deck ends 7% of games by T6; its combo comes first in a
median 0% -- no mana colour, no fast-mana sequencing, assumption-carrying combos not counted). The
thresholds stay tied to the game, not fitted to the labels; a faster clock will move the dial.

**D4 result (2026-11-08).** `ratings/pod_fit.py`, engine `POST /pod-fit` (2-6 seats, each analyzed
like /analyze without resilience, then checked), Forge `POST /api/deck/{id}/pod-fit` (seat 1 is
the deck on screen; others are library decks or pasted lists) and a "Pod check" panel next to the
head-to-head test. Four checks, each ok / warn / fail with a pre-game-talk sentence: power (a gap
of two brackets fails), pace (Fast with Long fails; a lone Fast deck warns), denial (two steps
above the pod median fails, one warns; an all-High table is a control mirror, not a mismatch),
inevitability (two High decks at a Bracket 1-3 table fail, one warns; fine at a Bracket 4-5 table).
Live: three Bracket 3 library decks (Doran, Smaug, Lathril) plus a pasted Oloro Thassa's Oracle
list read "Likely a lopsided game: 2 mismatches and 2 things to mention" -- power and denial fail,
pace and predictability warn, each naming Oloro and why. A prediction, not a played game: D5/D6
test it against the pod simulator.

**D5 result (2026-11-08).** Until now a pod game resolved every spell at once and skipped the
pre-combat instant window: counterspells and instant removal did nothing at a table. `sim/game.py`
now gives a pod the stack: after a cast, priority goes around the table in seat order (CR 117.4),
and a seat is asked only when it wants the stack to flip (the caster's opponents while the spell
would resolve, the caster while it would be countered); a counter resets everyone's pass, and the
spell resolves when every seat with a reason and a payable counter has passed. Before combat each
opponent, in seat order, may answer the active player's biggest threat. 1v1 is byte-identical
(golden master). Six state-machine tests pin it.

**D6 result (2026-11-08): inconclusive -- the pilot, not the rules, is now the bottleneck.**
`scripts/denial_pod_study.py`: 12 Bracket 1-3 decks with Denial High and 4+ counterspells, 12
Denial-Low controls, 60 four-player games each against a 60-deck Bracket 2 field, seeds fixed.
High-Denial decks won 18.6% after D5 (18.3% before), Denial-Low 28.5% (28.2%); seat share 25%.
Instrumented, the reason is plain: when an opponent cast a spell worth countering, a seat holding a
counterspell could pay for it in roughly 1-5% of those moments -- colour screw (the greedy pilot
plays lands without regard to colour: Psychic Barrier held with only red sources up), too few
lands early, and mana spent on its own turn. A pod-only "keep the answer's colours open" rule was
tried and dropped: 18.3% / 29.6%, no gain. So the simulator neither confirms nor refutes "counters
win low-bracket games"; it says our greedy control player can't hold up a counter. Next: a
colour-aware land/mana pilot, or run D6 with the search (ISMCTS) agents, before reading D6 again.
The 1v1 pilot has the same tap-out rule (reserve only after the first cast); changing it needs the
golden master re-captured on purpose.

**Mana pilot fix and D6 re-run (2026-11-08).** Three pilot defects, each measured first:
1. The greedy main phase CAST counterspells on its own turn with an empty stack (a counter's card
   value is above zero) -- illegal (a counterspell needs a spell to target) and it threw the
   counter away, in 1v1 too. Counters are now never main-phase casts, for greedy and for the
   search agents' legal moves.
2. Mana held for an answer counted lands, not colours, and only after the first cast of the
   turn. `sim.game.pay_keeping` now matches BOTH the spell's and the held answer's coloured pips
   in one augmenting-path pass and pays the spell's generic from sources neither needs; greedy
   keeps the answer castable from the first cast (near-lethal plays still tap out), and the
   engine pays casts that way whenever the caster holds an instant answer.
3. Land drops took the first untapped land; now the land that leaves the most spells in hand
   castable, colours counted (ties: untapped, then more colours).

Golden master re-captured on purpose: 2 of 16 scenarios moved, both holding instant answers (the
counter-control mirror 18-22 over 9.2 turns -> 25-15 over 12.9; instant-removal control vs aggro
17.6 -> 17.25 turns). `test_ismcts`'s "greedy taps out, search holds mana" now has greedy holding
mana too.

Effect: counters actually cast in 30 pod games by four High-Denial decks went 1 / 3 / 0 / 4 ->
103 / 82 / 119 / 124; a holder can pay in ~40% of counter-worthy moments (the rest is real colour
screw or too few lands). **D6 re-run: High-Denial Bracket 1-3 decks win 19.4% of Bracket 2 pods,
Denial-Low decks 30.3%** (seat share 25%). With counters now working, counter density alone does
not win casual pods in the simulator -- consistent with the multiplayer rule of thumb that a
1-for-1 answer helps the two players who didn't spend a card. Caveats: the greedy pilot counters
any spell above a value bar regardless of whom it threatens, plays no draw-go card advantage, and
each deck played 60 games. So the observation behind this design may come from something else --
card advantage, opponents not playing around counters, or the control deck being stronger in
other ways -- and Denial stays a FUN dial (agency), not a power input.

**Smarter counter targeting and the counters ablation (2026-11-08).** In a pod a greedy seat now
spends a counter only when the spell is its problem: it is the caster's primary opponent, the
spell hits the whole table (a wipe, an each-opponent effect), the caster is the archenemy, or the
spell is near-lethal; otherwise it passes and priority reaches the seat the spell is aimed at
(1v1 unchanged). Decks now pass 260-414 times per 30 games and still counter 79-109 times.

The group comparison was confounded: the High-Denial decks are much weaker closers (median pod
score 3.7 vs 20.4; kill unopposed in 75% vs 95% of goldfish games), and goldfish closing power
does not predict pod win rate well enough to adjust for it (R^2 0.03). So `denial_pod_study.py`
now also runs each High-Denial deck with its counterspells dead -- same cards, same seeds, same
field. **Over 1,440 games, working counterspells raise those decks' win share from 17.1% to
18.3% (+1.2 points); they help 8 of 12 decks and hurt 3** (mana held up costs tempo). In the
simulator, then, counterspells are a small edge for the deck holding them, not what decides
casual pods. What the user has seen at real tables may come from what the sim doesn't model
(draw-go card advantage, players not playing around counters, the control player's skill) --
and it doesn't need to win to sour a game: Denial measures how much a deck stops OTHERS from
playing, which is the fun question, whatever the win rate.

**Draw-go and the ablation re-run (2026-11-08).** `sim/game.py` gives the next seat in turn order
an end-of-turn window for instant-speed spells that aren't counterspells (Instants and Flash
cards, read from the card's own text); greedy holds such spells for it and spends held mana
there, while rituals still cast in the main phase. The window fires 4-8 times a pod game. Re-run
with it (12 High-Denial Bracket 1-3 decks, 120 pods each, same seeds and field): 17.9% with
counters working, 18.1% with them dead -- **-0.2 points**, against +1.2 before draw-go; both
within noise of zero. Denial-Low decks 27.4%. Across every pilot version, then, counterspells do
not decide casual four-player games in the simulator.

