"""Strength API (suite contract C2) — offline via injected synthetic stores."""

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from mythgauntlet.data.scryfall import CardDb  # noqa: E402
from mythgauntlet.semantics.store import SemanticsStore  # noqa: E402
from mythgauntlet.server import create_app  # noqa: E402

DECK = """
Commander:
1 Test Commander

Deck:
30 Forest
20 Grizzly Bears
1 Not A Real Card
"""


@pytest.fixture
def client(tmp_path, make_card, forest, bear, monkeypatch):
    # Hermetic: never let tests read the machine's real Myth Suite collection.
    monkeypatch.setenv("MYTHSUITE_DIR", str(tmp_path / "suite"))
    commander = make_card(
        "Test Commander", mana_cost="{2}{G}", type_line="Legendary Creature — Beast",
        color_identity=("G",),
    )
    commander.power = "4"
    commander.toughness = "4"
    bear.power = "2"
    bear.toughness = "2"
    rhystic = make_card("Rhystic Study", mana_cost="{2}{U}", type_line="Enchantment")
    rhystic.game_changer = True
    db = CardDb([forest, bear, commander, rhystic])
    store = SemanticsStore(authored=tmp_path / "a", compiled=tmp_path / "c")
    return TestClient(create_app(db=db, store=store))


def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["cards_in_store"] == 4
    assert "engine_version" in body


def test_analyze_returns_report_and_coverage(client):
    resp = client.post("/analyze", json={"deck": DECK, "runs": 100, "name": "green"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["deck"]["commander"] == "Test Commander"
    assert body["deck"]["cards"] == 51  # unresolved card excluded
    assert body["deck"]["unresolved"] == ["Not A Real Card"]
    assert 0 <= body["report"]["consistency_score"] <= 100
    assert body["semantics_coverage"]["rung1"] == 51
    assert body["bracket_hint"] == "0 Game Changers: allowed in every bracket"
    assert body["tier"] == "T0"
    # Power Profile summary + Tier-1 resilience (default on)
    pp = body["power_profile"]
    assert 0 <= pp["consistency"] <= 100
    assert 0 <= pp["interaction"] <= 100
    assert 0 <= pp["ceiling"] <= 100
    assert pp["bracket_hint"] == "0 Game Changers: allowed in every bracket"
    assert pp["bracket_rules_floor"] == 1 and pp["bracket_rules_date"] == "2026-12-14"
    assert 0.0 <= body["resilience"]["score"] <= 100.0
    assert body["resilience"]["wipe_turn"] >= 2


def test_analyze_can_skip_resilience(client):
    body = client.post(
        "/analyze", json={"deck": DECK, "runs": 40, "resilience": False}
    ).json()
    assert body["resilience"] is None
    assert body["power_profile"]["resilience"] is None


def test_analyze_flags_game_changers(client):
    deck = "30 Forest\n1 Rhystic Study\n"
    body = client.post("/analyze", json={"deck": deck, "runs": 50}).json()
    assert body["game_changers"] == ["Rhystic Study"]
    assert "Bracket 3 or higher" in body["bracket_hint"]


def test_analyze_ownership(client):
    resp = client.post(
        "/analyze",
        json={"deck": DECK, "runs": 50, "collection": "Count,Name\n10,Forest\n"},
    )
    body = resp.json()
    assert body["engine_version"]
    ownership = body.get("ownership") or {}
    # route builds ownership only when collection given; missing list includes bears
    assert any(m["name"] == "Grizzly Bears" for m in ownership.get("missing", []))
    assert ownership.get("owned") == 10
    assert ownership.get("source") == "request"


def test_analyze_defaults_to_suite_collection(client, tmp_path):
    """Contract C1: the canonical suite export is used when no collection is given."""
    suite = tmp_path / "suite"
    suite.mkdir(parents=True, exist_ok=True)
    (suite / "collection.csv").write_text("Count,Name\n5,Forest\n", encoding="utf-8")
    body = client.post("/analyze", json={"deck": DECK, "runs": 40}).json()
    assert body["ownership"] is not None
    assert body["ownership"]["source"] == "suite"
    assert body["ownership"]["owned"] == 5
    # explicit opt-out wins
    body2 = client.post(
        "/analyze", json={"deck": DECK, "runs": 40, "use_suite_collection": False}
    ).json()
    assert body2["ownership"] is None


def test_analyze_no_suite_file_means_no_ownership(client):
    body = client.post("/analyze", json={"deck": DECK, "runs": 40}).json()
    assert body["ownership"] is None


def test_analyze_rejects_empty_deck(client):
    assert client.post("/analyze", json={"deck": "1 Not A Real Card\n"}).status_code == 400


def test_advise_structural(client):
    """Advise runs the ablation over owned candidates and returns measured fields."""
    resp = client.post(
        "/advise",
        json={
            "deck": DECK, "runs": 60, "max_eval": 3,
            # Alpha Bear isn't in the db -> skipped; bears already in deck -> skipped;
            # fixture Rhystic has an EMPTY color identity -> fits any deck, gets tested.
            "collection": "Count,Name\n1,Rhystic Study\n1,Alpha Bear\n4,Grizzly Bears\n",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["axis"] in ("consistency", "speed", "interaction", "ceiling", "resilience")
    assert body["axis_label"]
    assert body["collection_source"] == "request"
    assert body["candidates_that_fit"] == 1  # Rhystic only
    assert body["evaluated"] == 1            # the ablation actually ran
    assert body["cut_pool"] >= 1            # per-swap cut selection surfaced
    assert body["analyses"] >= body["evaluated"]  # >=1 re-sim per candidate
    assert isinstance(body["suggestions"], list)
    for s in body["suggestions"]:            # measured fields, positive deltas only
        assert s["add"] == "Rhystic Study"
        assert s["after"] > s["before"]


def test_advise_evaluates_fitting_candidate(client):
    """A green owned card that isn't in the deck gets ablation-tested."""
    resp = client.post(
        "/advise",
        json={
            "deck": "Commander:\n1 Test Commander\n\nDeck:\n30 Forest\n20 Grizzly Bears\n",
            "runs": 60, "max_eval": 3, "axis": "consistency",
            "collection": "Count,Name\n1,Test Commander\n",  # commander is in-deck -> filtered
        },
    )
    assert resp.status_code == 200
    assert resp.json()["candidates_that_fit"] == 0  # in-deck names never suggested


def test_advise_accepts_and_tolerates_themes(client):
    """`themes` is the archetype handoff, and an unknown name must not 400.

    The detector lives in Forge and the engine is a separate release, so Forge can learn a
    new archetype at any time. The engine must degrade to the population baseline rather
    than reject the request — an advisor that 500s on an unrecognised string is worse than
    one that judges the deck a little bluntly.
    """
    body = {"deck": DECK, "runs": 40, "max_eval": 2,
            "collection": "Count,Name\n1,Rhystic Study\n"}
    for themes in ([], ["spellslinger"], ["not_a_real_theme"], ["spellslinger", "landfall"]):
        resp = client.post("/advise", json={**body, "themes": themes})
        assert resp.status_code == 200, f"themes={themes} -> {resp.status_code}"


def test_advise_rejects_unknown_axis(client):
    resp = client.post(
        "/advise",
        json={"deck": DECK, "axis": "vibes", "collection": "Count,Name\n1,Forest\n"},
    )
    assert resp.status_code == 400
    assert "unknown axis" in resp.json()["detail"]


def test_advise_requires_a_collection(client):
    # fixture points MYTHSUITE_DIR at an empty tmp dir -> no suite export either
    resp = client.post("/advise", json={"deck": DECK, "runs": 40})
    assert resp.status_code == 400
    assert "OWN" in resp.json()["detail"]


def test_advise_uses_suite_collection(client, tmp_path, make_card):
    suite = tmp_path / "suite"
    suite.mkdir(parents=True, exist_ok=True)
    (suite / "collection.csv").write_text("Count,Name\n2,Forest\n", encoding="utf-8")
    body = client.post("/advise", json={"deck": DECK, "runs": 40}).json()
    assert body["collection_source"] == "suite"
    assert body["candidates_that_fit"] == 0  # lands never suggested


def test_analyze_combos_off_by_default_is_network_free(client, monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("find_combos must not be called when combos is off")
    monkeypatch.setattr("mythgauntlet.data.spellbook.find_combos", _boom)
    body = client.post("/analyze", json={"deck": DECK, "runs": 50}).json()
    assert body["power_profile"]["combos_checked"] is False
    assert body["combos"] == {"checked": False, "total": 0, "items": []}


def test_analyze_combos_grades_and_gates(client, monkeypatch):
    from mythgauntlet.data.spellbook import parse_response
    fake = parse_response({"results": {"included": [{
        "id": "1",
        "uses": [{"card": {"name": "Grizzly Bears"}}, {"card": {"name": "Forest"}}],
        "produces": [{"feature": {"name": "Win the game"}}],
        "manaValueNeeded": 2,
    }], "almostIncluded": []}})
    monkeypatch.setattr("mythgauntlet.data.spellbook.find_combos", lambda *a, **k: fake)
    body = client.post("/analyze", json={"deck": DECK, "runs": 50, "combos": True}).json()
    assert body["power_profile"]["combos_checked"] is True
    combos = body["combos"]
    assert combos["checked"] and combos["total"] == 1
    item = combos["items"][0]
    assert item["reliability"] == "fast-win" and item["terminal"] is True
    assert item["deterministic"] is True and "CR 732" in item["determinism_rule"]
    # the combo gate lifted the bracket off Brackets 1-2
    assert body["power_profile"]["bracket_estimate"] >= 3


def test_analyze_combos_survives_spellbook_outage(client, monkeypatch):
    import requests
    monkeypatch.setattr(
        "mythgauntlet.data.spellbook.find_combos",
        lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError("down")),
    )
    body = client.post("/analyze", json={"deck": DECK, "runs": 50, "combos": True}).json()
    assert body["power_profile"]["combos_checked"] is False  # degraded, not a 500
    assert body["combos"]["checked"] is False


def test_duel(client):
    aggro = "20 Forest\n40 Grizzly Bears\n"
    lands = "60 Forest\n"
    resp = client.post(
        "/duel", json={"deck_a": aggro, "deck_b": lands, "games": 20, "turns": 20}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["result"]["wins_a"] + body["result"]["wins_b"] + body["result"]["draws"] == 20
    assert body["winrate_a"] > 0.8
    assert body["tier"] == "T2-mvp"


def test_analyze_card_stats_are_opt_in(client, monkeypatch):
    """B30: per-card evidence only when asked (it needs its own 2,000-game pass)."""
    import mythgauntlet.server as server_mod
    from mythgauntlet.ratings import analysis
    monkeypatch.setattr(server_mod, "CARD_STATS_RUNS", 120)   # keep the test fast
    assert client.post("/analyze", json={"deck": DECK, "runs": 40}).json()["card_stats"] is None
    body = client.post("/analyze", json={"deck": DECK, "runs": 40, "card_stats": True}).json()
    block = body["card_stats"]
    assert block["runs"] == 120 and "goldfish" in block["note"]
    first = block["cards"][0]
    assert {"name", "drawn", "cast_rate", "stranded_rate", "early_uplift", "uplift_ci",
            "significant", "is_land"} <= first.keys()
    assert analysis.CARD_STATS_RUNS == 2000


def _labelled_corpus(tmp_path, monkeypatch):
    import mythgauntlet.server as server_mod
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "b3.txt").write_text("# bracket: 3\n\n40 Forest\n59 Grizzly Bears\n", encoding="utf-8")
    (corpus / "b1.txt").write_text("# bracket: 1\n99 Forest\n", encoding="utf-8")
    (corpus / "none.txt").write_text("99 Forest\n", encoding="utf-8")
    monkeypatch.setattr(server_mod, "corpus_dir", lambda: corpus)


def test_analyze_reports_kill_speed_and_table_speed_is_opt_in(client, tmp_path, monkeypatch):
    """B32: the one-player range always; the measured pod only when asked, naming its field."""
    _labelled_corpus(tmp_path, monkeypatch)
    body = client.post("/analyze", json={"deck": DECK, "runs": 40}).json()
    ks = body["kill_speed"]
    assert ks["games"] == 40 and ks["text"].startswith("Unopposed")
    if ks["killing_games"]:
        assert ks["mean"] == pytest.approx(body["report"]["avg_kill_turn"])
    assert body["table_speed"] is None
    body = client.post("/analyze", json={"deck": DECK, "runs": 40, "table_speed": True,
                                         "table_bracket": 3, "table_games": 8}).json()
    ts = body["table_speed"]
    assert ts["games"] == 8 and ts["field_bracket"] == 3
    assert ts["field"] == "a field of 1 Bracket 3 corpus decks"
    assert ts["text"].startswith("Against a field of 1 Bracket 3 corpus decks")
    assert ts["kill_wins"] + ts["adjudicated_wins"] == ts["wins"]


def test_analyze_reports_which_brackets_the_rules_allow(client):
    """The stated-bracket check reads this; without the combo lookup it must say so."""
    rules = client.post("/analyze", json={"deck": DECK, "runs": 20}).json()["bracket_rules"]
    assert set(rules["by_bracket"]) == {"1", "2", "3", "4", "5"}
    assert rules["combos_checked"] is False
    assert rules["by_bracket"]["4"] == {"allowed": True, "reasons": []}
    assert rules["by_bracket"]["5"]["allowed"]


def test_pod_fit_measures_each_seat_and_checks_the_pod(client):
    body = client.post("/pod-fit", json={"decks": [{"deck": DECK, "name": "Mine"},
                                                   {"deck": DECK, "name": "Friend"}],
                                         "runs": 20, "combos": False}).json()
    assert [s["name"] for s in body["seats"]] == ["Mine", "Friend"]
    assert set(body["seats"][0]["dials"]) == {"denial", "pace", "inevitability"}
    fit = body["fit"]
    assert [c["key"] for c in fit["checks"]] == ["power", "pace", "denial", "inevitability"]
    assert fit["fun"] is True               # two copies of one deck cannot mismatch
    assert "not a simulated pod game" in body["note"]
    assert client.post("/pod-fit", json={"decks": [{"deck": DECK}]}).status_code == 422


def test_analyze_reports_the_dials(client):
    body = client.post("/analyze", json={"deck": DECK, "runs": 20}).json()
    dl = body["dials"]
    assert set(dl) == {"denial", "pace", "inevitability"}
    assert dl["denial"]["band"] in ("Low", "Medium", "High")
    assert dl["pace"]["band"] in ("Fast", "Typical", "Long")
    assert "combos not checked" in dl["inevitability"]["reasons"]


def test_analyze_reports_denial(client):
    d = client.post("/analyze", json={"deck": DECK, "runs": 20}).json()["denial"]
    assert set(d) == {"locks", "counterspells", "theft", "extra_turn_cards", "mass_land_denial"}
    assert isinstance(d["locks"], list) and d["counterspells"] >= 0


def test_pod_field_bracket_filters_by_label(client, tmp_path, monkeypatch):
    _labelled_corpus(tmp_path, monkeypatch)
    every = client.post("/pod", json={"deck": DECK, "games": 4}).json()
    assert every["opponents"] == 3 and every["field"] == "a field of 3 corpus decks"
    b1 = client.post("/pod", json={"deck": DECK, "games": 4, "field_bracket": 1}).json()
    assert b1["opponents"] == 1 and "win_rounds" in b1["rating"]
    assert client.post("/pod", json={"deck": DECK, "games": 4, "field_bracket": 5}).status_code == 422


def test_scout_assembles_the_measured_report(client):
    """B38: /scout = the /analyze measurement (card stats on) rendered by ratings/scout."""
    resp = client.post("/scout", json={"deck": DECK, "runs": 40, "combos": False,
                                       "table_speed": False})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["report"]["bracket"]["bracket"] in (1, 2, 3, 4, 5)
    assert "**How fast**" in body["text"]
    assert any("not checked" in c for c in body["report"]["caveats"])
