# Myth Forge — status and gameplan (updated 2026-12-21)

One page. **Detail for every open item is in [`BACKLOG.md`](BACKLOG.md)** (evidence, acceptance test,
first command, owner). `HANDOFF.md` is the August record; `CLAUDE.md` is now an 8 KB index into
`docs/engineering/` (local only; the repo is public).

**Goal the work is judged against:** casual Bracket 1-3 gauging — "is this deck fun and on-level
for my pod" — not cEDH optimisation. A wrong card model is a defect, not an approximation.

**Direction and ordered next work: [`DEVELOPMENT_PLAN.md`](DEVELOPMENT_PLAN.md)** (B19-B29, from the 2026-11-07 review).

## 00. 2026-12-21: the Deck Mentor gives real advice (second review)

Replaying ten ordinary questions on real decks showed the Mentor could check a claim but had no advice
to give. "Weak against?" listed the weakest cards, "strongest combos?" gave Sol Ring, and "how do I
improve / play this?" got no evidence at all and often ended in "I couldn't put together an answer".

`src/mythgauntlet/mentor/coach.py` now builds a complete answer without the LLM for seven kinds of
question: improve, weak against, combos, how to play, bracket fit, overview, and a complaint in the
player's own words (board wipes, out of gas, mana, commander killed, flyers, graveyard hate). A plain
question gets that answer as written. One with an extra condition ("without buying anything") goes to the
model, and the app's answer is sent if the rewrite loses the substance or fails the gate.

- Cards to add come from the collection first, by the job the deck is short on; cuts come from the
  shared ranking, with the reason.
- Fixed: X drains (Exsanguinate) count as finishers; flexible answers (Vindicate) cover artifacts and
  enchantments; the "no synergy found" note could never fire; signature cards were offered as cuts.
- **Checked:** briefs read on ten real decks; the app with the LLM off; 25 questions on three decks with
  `qwen3:14b`. Rewording added errors ("Smaug or Wicked Worm" for one card), hence "as written" above.
- "Faster or more resilient?" still searches for swaps (20-145 s), but now ends with cards to try.
- **Not checked:** the holistic bench since these changes.
- `scripts/role_targets.py --check` reports drift for counterspell (3 -> 6) and tutor (2 -> 4). Not
  changed: neither role was touched here, and new targets move every cut suggestion.

**My calls (not the owner's)**
- Plain whole-deck questions skip the LLM. It is faster (seconds) and made fewer mistakes.
- The Mentor may name popular cards the player does not own, always labelled, only when the collection
  has fewer than two for the job.
- It never suggests Game Changers, extra turns, mass land denial, very salty cards or anything over 6 mana.
- It never offers a tutor or Game Changer as an easy cut: test games cannot show what they are worth.
- Being short on counterspells or tutors is not reported as a problem.
- Suggested adds are not simulated, and the answer says so.
- Cards players run with this commander far more than elsewhere (EDHREC +15 points) are protected from cuts.
- Written by Claude directly: the local model was busy with OpenCode.

## 0. 2026-12-21: FLUX 3 Klein is the image model

`klein.py` holds it all: finding or starting its ComfyUI (:8189), the graph, the RAM guard, the LoRA
family check and the style table. The main ComfyUI (:8188) still does FLUX.1, SDXL, animation and 3D.

- **Styles:** same keys and flavors as before, plus six new ones (Heroic Paperback, 80s Fantasy Film, Dark
  Fairytale, Golden Age Illustration, Clear-Line Comic, Sketchbook). All work from the prompt alone; 14
  optional LoRAs are linked in the picker. Four are installed and rendered (Monet, Hammershøi, Tintin,
  Pastel; one or two pictures each). The first round showed two faults, both fixed: "classical Renaissance"
  in the Oil Painting prompt beat the Monet and Hammershøi LoRAs (those flavors now replace it), and Tintin
  at 0.9 put his quiff on the knight (now 0.6). Ragnarok styles stay on SDXL.
- **Faces:** the photo is passed as a reference image. It can carry some clothing over from the photo.
- **Measured (RTX 3090):** about 6 s a picture, 12 s with a face, about 17 s for the first; 14.4 GB VRAM peak.
  Loading took free RAM from 19.6 to 10.6 GB. One card through the app, engine start included: 40 s.
- **Not tested:** the ten LoRAs that are not installed; a full 100-card deck; the custom mana-pip path on Klein.

Bugs fixed on the way: custom styles rendered as MTG Fantasy; Turbo and Fast ran at 28 steps, not 8; the
ComfyUI repair step could kill the owner's other ComfyUI; pages waited 4-10 s with ComfyUI off.

**My calls (not the owner's)**
- Klein is the default for new decks. Saved decks keep the model they were made with.
- Klein will not load with under 18 GB of RAM free (`MYTHFORGE_KLEIN_MIN_RAM_GB`), the same as `guard.ps1`.
- `server.py` starts Klein's ComfyUI instead of the main one; the main one starts when something needs it.
- If Klein cannot start, art falls back to FLUX.1 dev with a warning.
- BFL's suggested prompt upsampler is not used: it needs another 9B model.
- Written by Claude directly: the local model was busy with an OpenCode job when the work started.

## 0a. 2026-12-21: the December 14, 2026 bracket rules

Source: [Wizards' update](https://magic.wizards.com/en/news/announcements/commander-brackets-beta-update-december-14-2026).
Brackets are now Exhibition, Battlecruiser, Clash, High-Power, Unlimited. The old 4 and 5 are both 5;
the new 4 is the upper end of the old 3.

| Rule | 1-2 | 3 | 4 | 5 |
|---|---|---|---|---|
| Game Changers (fast mana among them) | 0 | 3 (0) | 6 (3) | any |
| Two-card combos | no | no | yes | yes |
| More than one extra-turn card | no | no | yes | yes |
| Mass land denial | no | no | no | yes |

**One copy of the rules:** root `bracket.py`. The builder, engine, label audit and combo repair all
read it (the engine through `src/mythgauntlet/bracket_rules.py`); they used to hold separate copies.

Defects found and fixed on the way:
- Thassa's Oracle + Demonic Consultation passed the two-card check (it only looked for loops).
- The builder did not count the commander's own Game Changer, nor give a cut card's slot back.
- Card, bulk and import caches outlive a rules change: they called Griselbrand banned and missed
  the ten new Game Changers. `current_card` corrects the 14 changed names on read.
- A declared combo count overrode a Spellbook report that found nothing.
- Combos of three or more cards were reported as breaking an official rule. None bars them.
- Bracket 3 builds are now repaired too, for two-card combos.

Saved decks: numbers are translated on load (`translate_saved_deck`), the file keeps the original
until something else saves it, and a measurement from the old rules shows as "measure again".

**Calibration** (2,069 usable decks, labels translated): exact 65.6%, within one 95.7%, 5-fold
cross-validated. The card rules alone reach 64.8% exact, so simulated strength adds little to exact
placement. Bracket 4 recall (99%) is true by construction: its labels were derived from the rules.
Needs decks labelled after December 14 to test honestly.

**My calls (not the owner's)**
- Old 4 and 5 become 5. An old 3 becomes 4 only if its cards are legal at 4 and not at 3.
- "No intent for multiple extra turns" is read as: at most one extra-turn card below Bracket 4.
- Left out of mass land denial: hosers of one land type, one-at-a-time land effects, planeswalker
  ultimates, Planetary Annihilation. Two-card locks that end no game are not counted as combos.
- Combos of three or more cards still put a deck at 3 or higher, worded as an expectation (4 when it
  goes off before turn 6 on average).
- The old "combo means cEDH" jump is gone: it changed exact accuracy by 0.1 points.
- Matchup reference decks cover Brackets 1-4 only.
- Written by Claude directly: the local model was in use by another job and Node 2 did not answer.

## 0. 2026-11-07 full review (local report: `docs/REVIEW_2026-11-07_full.md`, gitignored)

Fixed: partner handling end to end (builder could draft the partner into the 99; engine got it
twice; History said 101; import-save and export dropped it), apply-swap now enforces identity /
ban list / singleton and recomputes stats, imports skip tokens. Rules: `Partner—<group>` cards
pair only within their group; commander eligibility reads the front face only (29 back-face
legends were offered as commanders); the protection query no longer drafts Thassa's Oracle /
Gray Merchant via "toward". New: Commander **legality check** (`deck_legality.py`, every path +
backfilled on load), **sample hand + land odds**, **manual edit** panel. Role-query audit done
the same day: ramp clause dropped 162 "additional"-substring hits, protection gates 198 self-only
creatures, finisher skips "can't win"; classifier now reads Go for the Throat / Doom Blade (+211
removal), Craterhoof (+9 finishers), land-aura ramp (+20). Open, ranked: per-deck price,
Arena/MTGO export, maybeboard; builder bench not re-run.

## 1. Where we are

| Area | State | Evidence |
|---|---|---|
| Deck build / import / analyze | Stable. Builder bench 20/20 valid, every verdict unchanged vs August | B2, closed |
| Strength engine | Mature. Blink no longer simulated as removal (64 abilities fixed) | commit 7753451 |
| Compiler gates | New gate rejects a blink compiled as bare exile or with `gain_control` (41 cards flagged) | commit 3744f5c |
| Calibration | `ARCHETYPE_ROLE_TARGETS` regenerated: 4 -> 11 archetypes; own-role cut suggestions down 18% | commit 2fb68bd |
| Deck Mentor | **87/90 (97%)** on the holistic bench, zero fallbacks; three gate bugs found and fixed on the way (84 -> 81 -> 84 -> 87) | B1, closed |
| Bracket estimate (OLD ladder, see 0a) | within-one 92.1% raw, **96.3% excluding 62 labels impossible under the rules** (exact 66.0%): bars met. B5 recall 85%. Only B4 is weak (34%), a labelled-data limit | B5, diagnosed |
| Static abilities | **Anthems live in both sims** (tier2 duels + tier0 goldfish), derived from card text, no schema change. 107 cards, 25% of corpus decks. Static cost reducers live in the duel sim only (tier0 reverted: it dropped bracket accuracy). The heterogeneous 'other' bucket is long-tail, closed | B3, done |
| Tests | 4,049 on 2026-12-21, all green, CI green. 280+ added across ~17 modules | `pytest tests -q` |
| Docs / repo | CLAUDE.md 275 KB -> 8 KB; root cleared; corpus committed; this file + BACKLOG.md | |

## 2. What changed today, in one list

1. Multi-node dispatcher (`scripts/dispatch.py`, `--spread`, `--verify`) and the finding that the
   nodes should do **compute**, not author code (section 4).
2. Archetype role targets regenerated and measured (`scripts/archetype_cut_diff.py`).
3. **A real simulation defect fixed:** flicker/blink abilities executed as permanent exile of the
   opponent's best creature. New tests; `scripts/blink_scan.py` sizes it.
4. **A real compiler-quality gate** for the remaining wrong blink shapes; recompile of 41 cards.
5. **A real renderer bug fixed:** an "inferno" art theme got a *vine* border (substring match on
   "fern"). Found by writing a test, not by looking.
6. Static-ability gap re-sized honestly (the clean core is ~1,300 cards, not 7,000) and the first
   safe piece built.
7. Benchmarks re-run that had not been re-run since 10-23 (mentor, builder).

## 3. Open work, ranked (see BACKLOG.md for each)

Every backlog item is closed, decided or deferred. Nothing waits on you except the sibling-repo item below.

| ID | Item | Status | Owner |
|---|---|---|---|
| B1 | Mentor bench | **closed: 87/90** | C |
| B3 | Static abilities | **done**: anthems in both sims, cost reducers in the duel sim | C |
| B4 | Blink recompile review | **closed** (26 accepted, 15 quarantined, 4 authored) | C |
| B5 | Bracket recall | **done: diagnosed, no tuning** | C |
| B6 | Mentor gate moderate band | left as is (your call) | - |
| B7 | Test gaps | **covered**: strength mentor/breakdown/card-impact/feedback routes, `routes_misc`, `model3d`, pure helpers. Untested remainder is ComfyUI-bound runtime code | C |
| B8 | Public CCM snapshot | **done: published 2026-11-04** | C |
| B9 | Role-strength granularity | **decided: keep strength unit** | - |
| B10 | `--gold` mode in dispatch.py | deferred: no consumer | C |

Optional, not started: an attacking / your-turn self-pump parser (~100 cards; low goldfish impact).

## 4. What the offload experiment taught us

12 test files were drafted on qwen3 across both nodes; **every one needed a hand rewrite**, and the
two 8b drafts that went through the new `--verify` repair loop still failed it.

1. **8b writes nothing you land.** Extraction, classification and sweeps only.
2. Writing tests directly is faster than reviewing a bad draft when the module is small.
3. **Use the nodes for compute.** Today that was a 30-minute mentor benchmark and a 41-card CCM
   recompile on node 1, which is what actually saved effort.
4. A green pytest proves the file runs, not that it tests anything. Read every draft.

## 5. Decisions

All settled: B3 phase 2 went ahead without a schema change, B6 stays as is, B9 keeps the strength
unit, the CCM snapshot is published. The one thing only you can do: the sibling `mythgauntlet` repo
has an uncommitted store (26 blink rewrites plus nightly state); commit it when you are ready.

## 6. Keeping this digestible

This file is the entry point; BACKLOG.md holds the detail. Update both at the end of any session
that changes status, and move finished items to BACKLOG.md's Done table.
