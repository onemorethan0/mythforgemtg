"""Gold-set tests for collection_pool's local role classification.

Strict "build only from cards I own" has no Scryfall search, so these classifications ARE
the deck. Every fixture below carries VERBATIM Scryfall oracle text — retyping it from
memory is how a classifier ends up tuned to text that does not exist.

Deliberately self-contained: no data/ directory, no network. CI runs with neither.

Each case here pins a regression that actually shipped and was caught in review:
  * "Draw two cards" — oracle text spells card counts as WORDS; a \\d+ pattern
    silently dropped Seize the Spoils, Laughing Mad and Dangerous Wager.
  * "{1}, {T}: Add {B}" — nets ZERO mana. A broad "{T}: Add {" pattern matched the
    substring inside it and returned ramp before the net-mana gate could reject it.
  * Blasphemous Act says "each creature" — SINGULAR, twice. A "creatures" plural gate
    blocked the very wipe patterns it wrapped.
  * Lightning Bolt deals damage "to any target", not "to target".
  * Smaug HAS indestructible; that protects only itself, and is not a protection slot.
  * Painful Truths draws "X cards"; X is unknown but positive, not zero.
"""
import collection_pool as cp


def card(name, text, type_line="Sorcery", **kw):
    c = {"name": name, "oracle_text": text, "type_line": type_line,
         "color_identity": kw.pop("ci", []), "legalities": {"commander": "legal"}}
    c.update(kw)
    return c


# (fixture, roles that MUST be present, roles that MUST NOT be present)
GOLD = [
    (card("Sol Ring", "{T}: Add {C}{C}.", "Artifact"), {"ramp"}, {"draw", "wipe"}),
    (card("Arcane Signet",
          "{T}: Add one mana of any color in your commander's color identity.",
          "Artifact"), {"ramp"}, set()),
    (card("Springleaf Drum",
          "{T}, Tap an untapped creature you control: Add one mana of any color.",
          "Artifact"), {"ramp"}, set()),
    (card("Mind Stone",
          "{T}: Add {C}.\n{1}, {T}, Sacrifice this artifact: Draw a card.",
          "Artifact"), {"ramp", "draw"}, {"wipe"}),
    (card("Blasphemous Act",
          "This spell costs {1} less to cast for each creature on the battlefield.\n"
          "Blasphemous Act deals 13 damage to each creature."),
     {"wipe"}, {"removal", "ramp"}),
    (card("Vandalblast",
          "Destroy target artifact you don't control.\n"
          "Overload {4}{R} (You may cast this spell for its overload cost. If you do, "
          "change \"target\" in its text to \"each.\")"), {"removal"}, {"wipe"}),
    (card("Rest in Peace",
          "When this enchantment enters, exile all graveyards.\n"
          "If a card or token would be put into a graveyard from anywhere, exile it "
          "instead.", "Enchantment"), set(), {"wipe", "removal"}),
    (card("Toxic Deluge",
          "As an additional cost to cast this spell, pay X life.\n"
          "All creatures get -X/-X until end of turn."), {"wipe"}, set()),
    (card("Lightning Bolt", "Lightning Bolt deals 3 damage to any target.", "Instant"),
     {"removal"}, {"wipe"}),
    (card("Chaos Warp",
          "The owner of target permanent shuffles it into their library, then reveals "
          "the top card of their library. If it's a permanent card, they put it onto "
          "the battlefield.", "Instant"), {"removal"}, {"wipe"}),
    (card("Phyrexian Arena",
          "At the beginning of your upkeep, you draw a card and you lose 1 life.",
          "Enchantment"), {"draw"}, set()),
    (card("Painful Truths",
          "Converge — You draw X cards and lose X life, where X is the number of colors "
          "of mana spent to cast this spell."), {"draw"}, set()),
    (card("Seize the Spoils",
          "As an additional cost to cast this spell, discard a card.\n"
          "Draw two cards and create a Treasure token."), {"draw", "ramp"}, set()),
    (card("Laughing Mad",
          "As an additional cost to cast this spell, discard a card.\n"
          "Draw two cards.", "Instant"), {"draw"}, set()),
    (card("Dangerous Wager", "Discard your hand, then draw two cards.", "Instant"),
     {"draw"}, set()),
    (card("Darksteel Plate",
          "Indestructible\nEquipped creature has indestructible.\nEquip {2}",
          "Artifact — Equipment"), {"protection"}, set()),
    (card("Lightning Greaves",
          "Equipped creature has haste and shroud.\nEquip {0}",
          "Artifact — Equipment"), {"protection"}, set()),
    (card("Smaug the Impenetrable",
          "Flying, indestructible, haste\n"
          "Whenever Smaug is dealt noncombat damage, create that many Treasure tokens.",
          "Legendary Creature — Dragon"), {"ramp"}, {"protection"}),
    (card("Berserkers' Onslaught",
          "Attacking creatures you control have double strike.", "Enchantment"),
     {"finisher"}, set()),
    (card("Hellkite Tyrant",
          "Flying, trample\nWhenever this creature deals combat damage to a player, gain "
          "control of all artifacts that player controls.\nAt the beginning of your "
          "upkeep, if you control twenty or more artifacts, you win the game.",
          "Creature — Dragon"), {"finisher"}, set()),
    (card("Mana Geyser", "Add {R} for each tapped land your opponents control."),
     {"ramp"}, set()),
    (card("Wayfarer's Bauble",
          "{2}, {T}, Sacrifice this artifact: Search your library for a basic land card, "
          "put that card onto the battlefield tapped, then shuffle.", "Artifact"),
     {"ramp"}, {"draw"}),
    (card("Solemn Simulacrum",
          "When this creature enters, you may search your library for a basic land card, "
          "put that card onto the battlefield tapped, then shuffle.\n"
          "When this creature dies, you may draw a card.",
          "Artifact Creature — Golem"), {"ramp", "draw"}, set()),
    (card("Command Tower",
          "{T}: Add one mana of any color in your commander's color identity.", "Land"),
     {"ramp"}, set()),
]


def test_gold_set():
    failures = []
    for c, must, must_not in GOLD:
        got = cp.classify(c)
        if (must - got) or (must_not & got):
            failures.append(f"{c['name']}: got {sorted(got)}, "
                            f"missing {sorted(must - got)}, "
                            f"wrongly tagged {sorted(must_not & got)}")
    assert not failures, "\n".join(failures)


def test_net_mana_gate_rejects_mana_neutral_ability():
    """{1}, {T}: Add {B} nets zero. This is the bug the gate exists for."""
    neutral = card("Neutral Rock", "{1}, {T}: Add {B}.", "Artifact")
    assert "ramp" not in cp.classify(neutral)


def test_net_mana_gate_accepts_positive_filter():
    """{1}, {T}: Add {W}{W} nets +1 and IS ramp — the gate must not blanket-reject."""
    filt = card("Filter Rock", "{1}, {T}: Add {W}{W}.", "Artifact")
    assert "ramp" in cp.classify(filt)


def test_multi_face_text_and_type_are_read():
    dfc = {"name": "Split", "card_faces": [
        {"type_line": "Instant", "oracle_text": "Destroy target creature."},
        {"type_line": "Sorcery", "oracle_text": "Draw two cards."},
    ], "legalities": {"commander": "legal"}, "color_identity": []}
    assert "removal" in cp.classify(dfc)
    assert "draw" in cp.classify(dfc)
    assert "Instant" in cp.type_line(dfc)


def test_land_tier_is_conservative():
    """None means 'not confidently classifiable' and the caller ALLOWS it. Mislabelling
    an ordinary owned dual as a restricted tier would gut a strict manabase."""
    tower = card("Command Tower", "{T}: Add one mana of any color.", "Land")
    shock = card("Blood Crypt", "({T}: Add {B} or {R}.)\nAs this land enters, you may "
                                "pay 2 life. If you don't, it enters tapped.",
                 "Land — Swamp Mountain")
    fetch = card("Bloodstained Mire", "{T}, Pay 1 life, Sacrifice this land: Search your "
                                      "library for a Swamp or Mountain card, put it onto "
                                      "the battlefield, then shuffle.", "Land")
    plain = card("Smoldering Marsh", "({T}: Add {B} or {R}.)\nThis land enters tapped "
                                     "unless you control two or more basic lands.",
                 "Land — Swamp Mountain")
    assert cp.land_tier(tower) == "Command Tower"
    assert cp.land_tier(shock) == "shock"
    assert cp.land_tier(fetch) == "fetch"
    assert cp.land_tier(plain) is None          # unknown -> allowed
    # Not a land: never tiered, even though its text sacs-to-search like a fetch.
    bauble = card("Wayfarer's Bauble",
                  "{2}, {T}, Sacrifice this artifact: Search your library for a basic "
                  "land card, put that card onto the battlefield tapped, then shuffle.",
                  "Artifact")
    assert cp.land_tier(bauble) is None


def test_build_pool_filters_and_orders():
    commander = {"name": "Cmdr", "color_identity": ["B", "R"]}
    pool = [
        card("Off Colour", "Draw a card.", ci=["G"]),
        card("Basic", "({T}: Add {R}.)", "Basic Land — Mountain"),
        card("Banned", "Draw a card.", ci=["B"], legalities={"commander": "banned"}),
        card("Good", "Draw two cards.", ci=["B"], edhrec_rank=10),
        card("Better", "Draw two cards.", ci=["R"], edhrec_rank=2),
        card("Unranked", "Draw two cards.", ci=["R"]),
        commander,
    ]
    p = cp.build_pool(commander, pool)
    names = [c["name"] for c in p.flex]
    assert "Off Colour" not in names          # outside colour identity
    assert "Basic" not in names               # basics are never "collection" cards
    assert "Banned" not in names              # not commander-legal
    assert "Cmdr" not in names                # the commander itself
    assert names == ["Better", "Good", "Unranked"]   # EDHREC first, unranked last
    assert p.stats.eligible == 3


def test_roles_never_contain_lands():
    """classify() legitimately tags Command Tower as ramp — it IS a mana source — but
    the role lists must stay nonland. deck_builder drafts role slots straight out of
    this dict, and every ROLE_QUERY it mirrors carries `-type:land`. When lands leaked
    in, a strict build pulled them into its ramp slots: that bypassed the bracket
    land-tier gate, pushed the deck two lands past its planned 38, and starved real
    ramp. Bracket 1 ended up with MORE lands than Bracket 3."""
    commander = {"name": "Cmdr", "color_identity": ["B", "R"]}
    tower = card("Command Tower", "{T}: Add one mana of any color.", "Land")
    rock = card("Signet", "{1}, {T}: Add {B}{R}.", "Artifact")
    assert "ramp" in cp.classify(tower)              # the classification is correct...
    p = cp.build_pool(commander, [tower, rock])
    assert [c["name"] for c in p.roles["ramp"]] == ["Signet"]   # ...the ROLE list is not
    assert [c["name"] for c in p.lands] == ["Command Tower"]
    for role in cp.ROLES:
        assert not any(cp.is_land(c) for c in p.roles[role]), role


def test_build_pool_is_deterministic():
    commander = {"name": "Cmdr", "color_identity": ["B"]}
    pool = [card(f"C{i}", "Draw two cards.", ci=["B"]) for i in range(20)]
    a = [c["name"] for c in cp.build_pool(commander, pool).flex]
    b = [c["name"] for c in cp.build_pool(commander, pool).flex]
    assert a == b


def test_shortfall_omits_covered_roles():
    commander = {"name": "Cmdr", "color_identity": ["B"]}
    pool = [card(f"D{i}", "Draw two cards.", ci=["B"]) for i in range(3)]
    p = cp.build_pool(commander, pool)
    assert cp.shortfall(p, {"draw": 2}) == {}            # covered -> omitted
    assert cp.shortfall(p, {"draw": 5}) == {"draw": 2}
    assert cp.shortfall(p, {"nonsense": 9}) == {}        # unknown keys ignored


def test_colourless_commander_takes_only_colourless_cards():
    commander = {"name": "Kozilek", "color_identity": []}
    pool = [card("Colourless", "Draw two cards.", "Artifact", ci=[]),
            card("Black", "Draw two cards.", ci=["B"])]
    names = [c["name"] for c in cp.build_pool(commander, pool).flex]
    assert names == ["Colourless"]


# 2026-11-15 (B25): the role coverage report showed every build at "0 wipes" while holding
# four, and the follow-up read of "exile target" found graveyard hate counted as removal.
# Measured over the 35,284-card oracle store before landing: wipes +93 / -3 (the three are
# temporary or self-only exile), removal +49 / -224 (graveyard hate and own-permanent
# flicker); every changed card read by hand. Oracle text below is verbatim from the store.
WIPE_AND_EXILE_CASES = [
    (card('Cyclonic Rift', 'Return target nonland permanent you don\'t control to its owner\'s hand.\nOverload {6}{U} (You may cast this spell for its overload cost. If you do, change "target" in its text to "each.")',
          'Instant'),
     ['removal', 'wipe'], []),
    (card('Mizzium Mortars', 'Mizzium Mortars deals 4 damage to target creature you don\'t control.\nOverload {3}{R}{R}{R} (You may cast this spell for its overload cost. If you do, change "target" in its text to "each.")',
          'Sorcery'),
     ['removal', 'wipe'], []),
    (card('Evacuation', "Return all creatures to their owners' hands.",
          'Instant'),
     ['wipe'], []),
    (card("River's Rebuke", "Return all nonland permanents target player controls to their owner's hand.",
          'Sorcery'),
     ['wipe'], []),
    (card('All Is Dust', 'Each player sacrifices all permanents they control that are one or more colors.',
          'Kindred Sorcery — Eldrazi'),
     ['wipe'], []),
    (card('Living Death', 'Each player exiles all creature cards from their graveyard, then sacrifices all creatures they control, then puts all cards they exiled this way onto the battlefield.',
          'Sorcery'),
     ['wipe'], []),
    (card('Delayed Blast Fireball', 'Delayed Blast Fireball deals 2 damage to each opponent and each creature they control. If this spell was cast from exile, it deals 5 damage to each opponent and each creature they control instead.\nForetell {4}{R}{R} (During your turn, you may pay {2} and exile this card from your hand face down. Cast it on a later turn for its foretell cost.)',
          'Instant'),
     ['wipe'], []),
    (card('Massacre Wurm', 'When this creature enters, creatures your opponents control get -2/-2 until end of turn.\nWhenever a creature an opponent controls dies, that player loses 2 life.',
          'Creature — Phyrexian Wurm'),
     ['wipe'], []),
    (card('Zealous Persecution', 'Until end of turn, creatures you control get +1/+1 and creatures your opponents control get -1/-1.',
          'Instant'),
     ['wipe'], []),
    (card('Desolation Giant', 'Kicker {W}{W} (You may pay an additional {W}{W} as you cast this spell.)\nWhen this creature enters, destroy all other creatures you control. If it was kicked, destroy all other creatures instead.',
          'Creature — Giant'),
     ['wipe'], []),
    (card('Liliana of the Veil', '+1: Each player discards a card.\n−2: Target player sacrifices a creature.\n−6: Separate all permanents target player controls into two piles. That player sacrifices all permanents in the pile of their choice.',
          'Legendary Planeswalker — Liliana'),
     [], ['wipe']),
    (card('Break the Ice', 'Destroy target land that is snow or could produce {C}.\nOverload {4}{B}{B} (You may cast this spell for its overload cost. If you do, change "target" in its text to "each.")',
          'Sorcery'),
     [], ['wipe']),
    (card("Mizzix's Mastery", 'Exile target card that\'s an instant or sorcery from your graveyard. For each card exiled this way, copy it, and you may cast the copy without paying its mana cost. Exile Mizzix\'s Mastery.\nOverload {5}{R}{R}{R} (You may cast this spell for its overload cost. If you do, change "target" in its text to "each.")',
          'Sorcery'),
     [], ['removal', 'wipe']),
    (card('Counterflux', 'This spell can\'t be countered.\nCounter target spell you don\'t control.\nOverload {1}{U}{U}{R} (You may cast this spell for its overload cost. If you do, change "target" in its text to "each.")',
          'Instant'),
     [], ['wipe']),
    (card('Sudden Disappearance', "Exile all nonland permanents target player controls. Return the exiled cards to the battlefield under their owner's control at the beginning of the next end step.",
          'Sorcery'),
     [], ['wipe']),
    (card('Planar Guide', "{3}{W}, Exile this creature: Exile all creatures. At the beginning of the next end step, return those cards to the battlefield under their owners' control.",
          'Creature — Human Cleric'),
     [], ['wipe']),
    (card('Aetherize', "Return all attacking creatures to their owner's hand.",
          'Instant'),
     [], ['wipe']),
    (card('Swords to Plowshares', 'Exile target creature. Its controller gains life equal to its power.',
          'Instant'),
     ['removal'], []),
    (card('Oblivion Ring', "When this enchantment enters, exile another target nonland permanent.\nWhen this enchantment leaves the battlefield, return the exiled card to the battlefield under its owner's control.",
          'Enchantment'),
     ['removal'], []),
    (card('Lay Down Arms', 'Exile target creature with mana value less than or equal to the number of Plains you control. Its controller gains 3 life.',
          'Sorcery'),
     ['removal'], []),
    (card('Soul Snare', "{W}, Sacrifice this enchantment: Exile target creature that's attacking you or a planeswalker you control.",
          'Enchantment'),
     ['removal'], []),
    (card('Settle Beyond Reality', "Choose one or both —\n• Exile target creature you don't control.\n• Exile target creature you control, then return it to the battlefield under its owner's control.",
          'Sorcery'),
     ['removal'], []),
    (card('Spell Queller', "Flash\nFlying\nWhen this creature enters, exile target spell with mana value 4 or less.\nWhen this creature leaves the battlefield, the exiled card's owner may cast that card without paying its mana cost.",
          'Creature — Spirit'),
     ['removal'], []),
    (card('Scavenging Ooze', '{G}: Exile target card from a graveyard. If it was a creature card, put a +1/+1 counter on this creature and you gain 1 life.',
          'Creature — Ooze'),
     [], ['removal']),
    (card('Cloudshift', 'Exile target creature you control, then return that card to the battlefield under your control.',
          'Instant'),
     [], ['removal']),
    (card('Otherworldly Journey', "Exile target creature. At the beginning of the next end step, return that card to the battlefield under its owner's control with a +1/+1 counter on it.",
          'Instant — Arcane'),
     [], ['removal']),
    (card('Astral Slide', "Whenever a player cycles a card, you may exile target creature. If you do, return that card to the battlefield under its owner's control at the beginning of the next end step.",
          'Enchantment'),
     [], ['removal']),
]


def test_wipe_and_exile_gold_set():
    for c, must, mustnot in WIPE_AND_EXILE_CASES:
        got = cp.classify(c)
        assert set(must) <= got, (c["name"], got)
        assert not (set(mustnot) & got), (c["name"], got)


# 2026-11-15, second pass after the owner's review: a removal spell aimed at a creature TYPE
# is still removal, one-sided and conditional sweepers (Chandra's Ignition, Balefire Dragon,
# Steel Hellkite) are wipes, and fight / damage-equal-to-power / "X target" are removal.
# Measured against the first pass over the 35,284-card store: removal +509 / -49 (the 49 are
# damage to a player only, or your own permanent), wipes +59 / -0; every change read.
REVIEW_CASES = [
    (card('Aim for the Head', 'Choose one —\n• Exile target Zombie.\n• Target opponent exiles two cards from their hand.',
          'Sorcery'),
     ['removal'], []),
    (card('Undead Slayer', '{W}, {T}: Exile target Skeleton, Vampire, or Zombie.',
          'Creature — Human Cleric'),
     ['removal'], []),
    (card("Chandra's Ignition", 'Target creature you control deals damage equal to its power to each other creature and each opponent.',
          'Sorcery'),
     ['wipe'], []),
    (card('Balefire Dragon', 'Flying\nWhenever this creature deals combat damage to a player, it deals that much damage to each creature that player controls.',
          'Creature — Dragon'),
     ['wipe'], []),
    (card('Steel Hellkite', 'Flying\n{2}: This creature gets +1/+0 until end of turn.\n{X}: Destroy each nonland permanent with mana value X whose controller was dealt combat damage by this creature this turn. Activate only once each turn.',
          'Artifact Creature — Dragon'),
     ['wipe'], []),
    (card("Chandra's Flame Wave", "Chandra's Flame Wave deals 2 damage to target player and each creature that player controls. Search your library and/or graveyard for a card named Chandra, Flame's Fury, reveal it, and put it into your hand. If you search your library this way, shuffle.",
          'Sorcery'),
     ['wipe'], []),
    (card('Nicol Bolas, God-Pharaoh', '+2: Target opponent exiles cards from the top of their library until they exile a nonland card. Until end of turn, you may cast that card without paying its mana cost.\n+1: Each opponent exiles two cards from their hand.\n−4: Nicol Bolas deals 7 damage to target opponent, creature an opponent controls, or planeswalker an opponent controls.\n−12: Exile each nonland permanent your opponents control.',
          'Legendary Planeswalker — Bolas'),
     ['removal', 'wipe'], []),
    (card('Brash Taunter', 'Indestructible\nWhenever this creature is dealt damage, it deals that much damage to target opponent.\n{2}{R}, {T}: This creature fights another target creature.',
          'Creature — Goblin'),
     ['removal'], []),
    (card('Prey Upon', "Target creature you control fights target creature you don't control. (Each deals damage equal to its power to the other.)",
          'Sorcery'),
     ['removal'], []),
    (card('Terror of the Peaks', "Flying\nSpells your opponents cast that target this creature cost an additional 3 life to cast.\nWhenever another creature you control enters, this creature deals damage equal to that creature's power to any target.",
          'Creature — Dragon'),
     ['removal'], []),
    (card('Curse of the Swine', 'Exile X target creatures. For each creature exiled this way, its controller creates a 2/2 green Boar creature token.',
          'Sorcery'),
     ['removal'], []),
    (card('Aetherize', "Return all attacking creatures to their owner's hand.",
          'Instant'),
     ['removal'], ['wipe']),
    (card('Rakdos Firewheeler', 'When this creature enters, it deals 2 damage to target opponent and 2 damage to up to one target creature or planeswalker.',
          'Creature — Human Rogue'),
     ['removal'], []),
    (card('Vengeful Pharaoh', 'Deathtouch (Any amount of damage this deals to a creature is enough to destroy it.)\nWhenever combat damage is dealt to you or a planeswalker you control, if this card is in your graveyard, destroy target attacking creature, then put this card on top of your library.',
          'Creature — Zombie'),
     ['removal'], []),
    (card('Ragnarok, Divine Deliverance', 'Reach, vigilance, menace, trample, haste\nWhen Ragnarok dies, destroy target permanent and return target nonlegendary permanent card from your graveyard to the battlefield.',
          'Legendary Creature — Beast Avatar'),
     ['removal'], []),
    (card('Suspend Aggression', 'Exile target nonland permanent and the top card of your library. For each of those cards, its owner may play it until the end of their next turn.',
          'Instant'),
     ['removal'], []),
    (card('Loran of the Third Path', 'Vigilance\nWhen Loran enters, destroy up to one target artifact or enchantment.\n{T}: You and target opponent each draw a card.',
          'Legendary Creature — Human Artificer'),
     ['removal'], []),
    (card('Kindlespark Duo', '{T}: This creature deals 1 damage to target opponent.\nWhenever you cast a noncreature spell, untap this creature.',
          'Creature — Lizard Otter'),
     [], ['removal']),
    (card('Staff of Compleation', '{T}, Pay 1 life: Destroy target permanent you own.\n{T}, Pay 2 life: Add one mana of any color.\n{T}, Pay 3 life: Proliferate.\n{T}, Pay 4 life: Draw a card.\n{5}: Untap this artifact.',
          'Artifact'),
     [], ['removal']),
    (card('Hide on the Ceiling', "Exile X target artifacts and/or creatures. Return the exiled cards to the battlefield under their owners' control at the beginning of the next end step.",
          'Instant'),
     [], ['removal']),
    (card("Conjurer's Closet", 'At the beginning of your end step, you may exile target creature you control, then return that card to the battlefield under your control.',
          'Artifact'),
     [], ['removal']),
]


def test_owner_review_gold_set():
    for c, must, mustnot in REVIEW_CASES:
        got = cp.classify(c)
        assert set(must) <= got, (c["name"], got)
        assert not (set(mustnot) & got), (c["name"], got)
