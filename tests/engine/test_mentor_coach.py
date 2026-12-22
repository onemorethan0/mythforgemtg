"""mentor/coach.py: whole-deck questions get a complete, checked answer, with or without the LLM
(second mentor review, 2026-12-21). Phrasing corpus with hard negatives, the card pickers, each
brief against the real gate, and the chat loop's fallbacks."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mythgauntlet.data import spellbook
from mythgauntlet.data.scryfall import CardDb
from mythgauntlet.mentor import chat, coach, gate, tools
from mythgauntlet.model.deck import Deck, ResolvedDeck
from mythgauntlet.ratings import redundancy
from mythgauntlet.sim.tier0 import SimConfig

# --- routing -----------------------------------------------------------------------------------

TOPIC_QUESTIONS = {
    "weakness": ["What is my deck weak against?", "What are this deck's biggest weakness?",
                 "what beats this deck", "Which matchups are bad for me?",
                 "what should I watch out for"],
    "combos": ["What are my strongest card combos?", "Does this deck have any infinite combos?",
               "what are the best synergies here"],
    "howto": ["How do I play this deck?", "What's the game plan?", "How does this deck win?",
              "What opening hands should I keep?", "what are my win conditions"],
    "bracket": ["What bracket is this deck?", "Is this deck right for a bracket 2 table?",
                "Is it too strong for my pod?", "How do I bring it down to bracket 2?"],
    "improve": ["How can I improve this deck?", "What should I cut or add?",
                "What kinda cards should I look to add and what would you suggest I cut?",
                "What is my deck missing?", "any advice for this deck"],
    "overview": ["What does this deck do well and poorly?", "What do you think of it?",
                 "Give me a scouting report", "Is my deck any good?"],
    "trouble": ["I keep losing to board wipes, what do I do?",
                "My deck keeps running out of gas. What should I change?",
                "I always get mana screwed", "My commander keeps getting killed",
                "I can't deal with flyers", "Why is my deck weak against flyers?",
                "How do I play this deck if my commander gets removed a lot?", "I'm always flooding out"],
}


@pytest.mark.parametrize("topic,q", [(t, q) for t, qs in TOPIC_QUESTIONS.items() for q in qs])
def test_whole_deck_questions_reach_their_topic(topic, q):
    assert coach.topic_for(q) == topic


@pytest.mark.parametrize("q", [
    "What are the three weakest cards in the deck?",      # the verdict list
    "What are my best cards?",
    "How could I make it faster or more resilient?",      # a measured axis swap
    "What does this deck need the most of?",
    "How many board wipes do I run?",                     # the role table
    "Which board wipes do I run?",
    "Why does my curve feel bad?",
    "What does ward do?", "Does the rule about flying apply here?",
    "Is this deck salty?", "Which cards are my ramp?",
    "Can I run Black Lotus?", "",
])
def test_questions_other_paths_answer_are_left_alone(q):
    assert coach.topic_for(q) is None


def test_a_question_about_a_named_card_is_not_the_coachs():
    assert coach.topic_for("Does it combo with my commander?", names_card=True) is None


# --- card pickers ------------------------------------------------------------------------------

def test_protects_one_reads_the_grant_not_the_word(make_card):
    boots = make_card("Boots", type_line="Artifact — Equipment",
                      oracle_text="Equipped creature has hexproof and haste.\nEquip {1}")
    aura = make_card("Ward Aura", type_line="Enchantment — Aura",
                     oracle_text="Enchant permanent\nEnchanted permanent has hexproof.")
    selfish = make_card("Hexproof Bear", oracle_text="Hexproof")
    assert coach.protects_one(boots) and coach.protects_one(aura)
    assert not coach.protects_one(selfish)


def test_survives_wipe_needs_your_whole_board(make_card):
    team = make_card("Team", type_line="Instant",
                     oracle_text="Permanents you control gain hexproof and indestructible until end of turn.")
    one = make_card("One", type_line="Instant",
                    oracle_text="Target creature you control gains indestructible until end of turn.")
    boss_only = make_card("Boss Only", oracle_text=(
        "Commander creatures you control get +2/+2 and have indestructible."))
    assert coach.survives_wipe(team) and not coach.survives_wipe(one)
    assert not coach.survives_wipe(boss_only)       # Bastion Protector, offered as wipe cover


def test_answers_needs_every_named_type(make_card):
    shatter = make_card("Shatter", type_line="Instant", oracle_text="Destroy target artifact.")
    disenchant = make_card("Disenchant", type_line="Instant",
                           oracle_text="Destroy target artifact or enchantment.")
    assert not coach.answers(shatter, "enchantment")
    assert coach.answers(disenchant, "enchantment")


def test_a_flying_blocker_needs_a_body(make_card):
    bird = make_card("Bird", oracle_text="Flying", power="0", toughness="1")
    drake = make_card("Drake", oracle_text="Flying", power="2", toughness="2")
    assert coach._blocks_well(drake) and not coach._blocks_well(bird)


def test_lists_of_names_that_hold_commas_stay_readable():
    assert coach._join(["A", "B", "C"]) == "A, B and C"
    assert coach._join(["Mikey, Chaos", "B", "C"]) == "Mikey, Chaos; B; and C"
    assert coach._some(["A", "B", "C"], 2) == "such as A and B"


def test_x_drain_is_a_finisher_and_a_fixed_drain_is_not(make_card):
    x = make_card("X Drain", type_line="Sorcery", mana_cost="{X}{B}{B}",
                  oracle_text="Each opponent loses X life. You gain life equal to the life lost this way.")
    ping = make_card("Ping Drain", type_line="Sorcery", mana_cost="{1}{B}",
                     oracle_text="Each opponent loses 2 life and you gain 2 life.")
    assert "finisher" in redundancy.roles_for(x)
    assert "finisher" not in redundancy.roles_for(ping)


# --- briefs ------------------------------------------------------------------------------------

@pytest.fixture
def ctx(make_card, empty_store, monkeypatch, tmp_path):
    """A small mono-green deck short on nearly everything, a collection with one answer in it and
    one Game Changer, and no network."""
    tools._analysis_cache_clear()
    tools._COMBO_CACHE.clear()
    G = dict(colors=("G",), color_identity=("G",))
    boss = make_card("Test Boss", type_line="Legendary Creature — Elf", mana_cost="{2}{G}", **G)
    forest = make_card("Forest", type_line="Basic Land — Forest", produced_mana=("G",),
                       color_identity=("G",))
    bears = [(make_card(f"Bear {i}", mana_cost="{1}{G}", **G), 1) for i in range(62)]
    fix = make_card("Owned Fix", type_line="Instant", mana_cost="{1}{G}",
                    oracle_text="Destroy target artifact or enchantment.", **G)
    changer = replace(make_card("Owned Changer", type_line="Instant", mana_cost="{G}",
                                oracle_text="Destroy target artifact or enchantment.", **G),
                      game_changer=True)
    resolved = ResolvedDeck(deck=Deck(name="t"), commanders=[boss],
                            cards=[(forest, 37)] + bears, missing=[])
    csv = tmp_path / "collection.csv"
    csv.write_text("Name,Quantity\nOwned Fix,1\nOwned Changer,1\n", encoding="utf-8")
    monkeypatch.setattr(coach, "suite_collection_path", lambda: csv)
    monkeypatch.setattr(tools, "combo_report", lambda ctx: None)
    yield tools.MentorContext(
        card_db=CardDb([boss, forest, fix, changer] + [c for c, _ in bears]),
        cr=SimpleNamespace(search=lambda *a, **k: [], get_rule=lambda *a, **k: None), rulings_db={},
        resolved=resolved, cfg=SimConfig(turns=8, runs=20, seed=1), store=empty_store)
    tools._analysis_cache_clear()


QUESTION = {"trouble": "I keep losing to board wipes"}


@pytest.mark.parametrize("topic", coach.TOPICS)
def test_every_brief_passes_the_gate_it_will_be_judged_by(ctx, topic):
    r = tools.call_tool(ctx, "deck_coach", {"topic": topic, "question": QUESTION.get(topic, "")})
    budget = gate.ClaimBudget.from_tool_results([r], ctx.all_card_names)
    assert gate.check(r.data["brief"], budget, max_chars=gate.MAX_CHARS_PROFILE) == []


def test_improve_names_an_owned_answer_and_never_a_game_changer(ctx):
    b = coach.brief(ctx, "improve")
    weak = coach.brief(ctx, "weakness")
    assert "Owned Fix" in b.text + weak.text
    assert "Owned Changer" not in b.text + weak.text


def test_no_combo_lookup_is_not_reported_as_no_combo(ctx):
    assert "couldn't reach Commander Spellbook" in coach.brief(ctx, "combos").text


def test_unknown_topics_and_a_complaint_without_one_are_errors(ctx):
    with pytest.raises(ValueError):
        tools.tool_deck_coach(ctx, "nonsense")
    with pytest.raises(ValueError):
        tools.tool_deck_coach(ctx, "trouble", "hello")


def test_covers_wants_the_substance_and_the_ownership_label():
    b = coach.Brief("improve", "x", anchors=["Path to Exile", "Swiftfoot Boots"],
                    not_owned=["Swiftfoot Boots"])
    assert not coach.covers("Add more removal.", b)
    assert not coach.covers("Add Path to Exile and Swiftfoot Boots.", b)
    assert coach.covers("Add Path to Exile; you don't own Swiftfoot Boots but it is popular.", b)


# --- chat --------------------------------------------------------------------------------------

def _model(monkeypatch, text):
    monkeypatch.setattr(chat, "_post_chat", lambda *a, **k: {"role": "assistant", "content": text})


def test_an_empty_handed_model_ships_the_brief_not_the_fallback(ctx, monkeypatch):
    _model(monkeypatch, "No idea.")
    r = chat.ask(ctx, "What is my deck weak against?")
    assert r.gated and r.text == coach.brief(ctx, "weakness").text
    assert "get_card_verdicts" not in [t.name for t in r.tool_trace]


def test_a_plain_question_ships_the_brief_and_a_condition_goes_to_the_model(ctx, monkeypatch):
    asked = []
    monkeypatch.setattr(chat, "_post_chat", lambda *a, **k: asked.append(1) or {
        "role": "assistant", "content": "No idea."})
    assert chat.ask(ctx, "How do I play this deck?").text.startswith("Opening hand:")
    assert asked == []
    chat.ask(ctx, "How can I improve this deck on a $20 budget?")
    assert asked


@pytest.mark.parametrize("q,plain", [
    ("What is my deck weak against?", True), ("Is this deck right for a bracket 2 table?", True),
    ("What should I cut or add?", True), ("I keep losing to board wipes, what do I do?", True),
    ("What is it weak against and how do I play it?", True),      # both briefs, in order
    ("How can I improve it without buying anything?", False),
    ("Why is my deck weak against flyers?", True)])
def test_which_questions_the_brief_answers_alone(q, plain):
    assert chat._ships_as_written(q, {"topic": coach.topic_for(q)}) is plain


def test_two_questions_in_one_get_both_briefs_in_order(ctx, monkeypatch):
    _model(monkeypatch, "No idea.")
    text = chat.ask(ctx, "How do I play this deck and what are my strongest combos?").text
    assert -1 < text.index("Opening hand:") < text.index("Commander Spellbook")


def test_an_empty_swap_search_still_names_something_to_try(ctx):
    trace = [chat.ToolCallRecord("suggest_swap", {"axis": "resilience"},
                                 {"axis": "resilience", "improving_swap_found": False})]
    results = []
    q = "How could I make it faster or more resilient?"
    text = chat._goal_help(ctx, q, trace, results)
    assert "For speed, the usual fix" in text and "For board wipes, the usual fix" in text
    assert len(results) == 1
    trace[0].result_data["improving_swap_found"] = True
    assert "board wipes" not in chat._goal_help(ctx, q, trace, results)


def test_a_rewrite_that_splits_a_card_name_is_refused():
    b = coach.Brief("howto", "x", anchors=["Sol Ring"], whole_names=["Smaug, Wicked Worm"])
    assert not coach.covers("Play Sol Ring, then Smaug or Wicked Worm.", b)
    assert coach.covers("Play Sol Ring, then Smaug, Wicked Worm.", b)


def test_strip_drops_bold_marks_and_role_keys():
    assert chat._strip("Add **Chaos Warp** for noncreature_removal.") == (
        "Add Chaos Warp for noncreature removal.")


def test_a_whole_deck_question_is_answered_with_the_model_down(ctx, monkeypatch):
    def down(*a, **k):
        raise chat.LLMUnavailable("down")
    monkeypatch.setattr(chat, "_post_chat", down)
    assert chat.ask(ctx, "How do I play this deck?").text.startswith("Opening hand:")
    with pytest.raises(chat.LLMUnavailable):
        chat.ask(ctx, "What does trample do?")


def test_improve_still_offers_the_full_swap_search(ctx, monkeypatch):
    _model(monkeypatch, "No idea.")
    trace = chat.ask(ctx, "How can I improve this deck?").tool_trace
    assert any(t.name == "get_measured_swaps" and not t.result_data.get("available") for t in trace)


def test_a_rejected_synergy_answer_falls_back_to_the_lens_finding():
    trace = [chat.ToolCallRecord("lookup_card", {}, {
        "name": "Lightning Bolt", "oracle_text": "Lightning Bolt deals 3 damage to any target.",
        "commanders": [{"name": "Smaug"}], "commander_synergy": {"reason": "Smaug is dealt this damage"}})]
    text = chat._synergy_present_answer("Does Lightning Bolt synergise with my commander?", trace)
    assert text.startswith("Yes, Lightning Bolt works directly with Smaug")
    assert chat._synergy_present_answer("What does Lightning Bolt cost?", trace) == ""


def test_combo_report_failure_is_not_cached(ctx, monkeypatch):
    monkeypatch.undo()
    import requests
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise requests.ConnectionError()
    monkeypatch.setattr(spellbook, "find_combos", boom)
    assert tools.combo_report(ctx) is None and tools.combo_report(ctx) is None
    assert len(calls) == 2
