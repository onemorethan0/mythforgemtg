"""`GET /api/decks` — the History/RecentDecks list endpoint.

PLAN_CLOCK Phase 4 (UI honesty audit): a deck's cached MythGauntlet measurement carries
`bracket_plays_up` (the engine's own flag that a bracket estimate sits on a boundary it
can't resolve from the card list alone — see `SimStrengthPanel.jsx`'s amber banner), and
this route already reads that same cached `power_profile` to build `measured_bracket` /
`measured_label` — but silently dropped `bracket_plays_up`, so a compact "⚡ B2" badge on a
History or RecentDecks tile could claim more precision than the engine itself claims for
that deck. This pins the fix: `measured_plays_up` on the response.

Offline: writes a real `deck.json` to a monkeypatched `RENDER_DIR`, no network/engine call.
"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

import server
from api import state
from bracket import RULES_DATE

client = TestClient(server.app)

_JOB_ID = "0123456789abcdef"


def _write_deck(render_dir, *, plays_up, job_id=_JOB_ID, bracket_estimate=2, rules=RULES_DATE):
    job_dir = render_dir / job_id
    job_dir.mkdir(parents=True)
    deck = {
        "status": "done",
        "commander": {"original_name": "Test Commander"},
        "deck": [],
        "bracket": 4,
        "bracket_label": "Optimized",
        "built_at": "2026-08-26T00:00:00",
        "last_measure": {
            "simulation": {
                "power_profile": {
                    "bracket_estimate": bracket_estimate,
                    "bracket_label": "Battlecruiser",
                    "bracket_plays_up": plays_up,
                    "bracket_rules_date": rules,
                }
            }
        },
    }
    (job_dir / "deck.json").write_text(json.dumps(deck), encoding="utf-8")
    return job_dir


def test_measured_plays_up_true_is_surfaced(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "RENDER_DIR", tmp_path)
    _write_deck(tmp_path, plays_up=True)
    entry = client.get("/api/decks").json()[0]
    assert entry["measured_bracket"] == 2
    assert entry["measured_plays_up"] is True


def test_measured_plays_up_false_is_surfaced_not_omitted(tmp_path, monkeypatch):
    """False must reach the client explicitly — a badge checking `entry.measured_plays_up`
    truthily needs the key to actually be False, not simply absent-and-falsy-by-luck."""
    monkeypatch.setattr(state, "RENDER_DIR", tmp_path)
    _write_deck(tmp_path, plays_up=False)
    entry = client.get("/api/decks").json()[0]
    assert entry["measured_plays_up"] is False


def test_no_measurement_yet_defaults_to_false(tmp_path, monkeypatch):
    """A deck never measured has no `last_measure` at all — must degrade cleanly, not raise."""
    monkeypatch.setattr(state, "RENDER_DIR", tmp_path)
    job_dir = tmp_path / _JOB_ID
    job_dir.mkdir()
    deck = {
        "status": "done", "commander": {"original_name": "X"}, "deck": [],
        "bracket": 2, "bracket_label": "Core", "built_at": "2026-08-26T00:00:00",
    }
    (job_dir / "deck.json").write_text(json.dumps(deck), encoding="utf-8")
    entry = client.get("/api/decks").json()[0]
    assert entry["measured_bracket"] is None
    assert entry["measured_plays_up"] is False


def test_a_measurement_under_the_old_rules_is_withheld_not_shown_as_current(tmp_path, monkeypatch):
    """Bracket 4 before 2026-12-14 is Bracket 5 now; the badge asks for a new measurement."""
    monkeypatch.setattr(state, "RENDER_DIR", tmp_path)
    _write_deck(tmp_path, plays_up=True, rules=None)
    entry = client.get("/api/decks").json()[0]
    assert entry["measured_bracket"] is None and entry["measured_plays_up"] is False
    assert entry["measured_outdated"] is True


def test_an_old_deck_lists_its_target_on_todays_ladder(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "RENDER_DIR", tmp_path)
    path = _write_deck(tmp_path, plays_up=False) / "deck.json"
    entry = client.get("/api/decks").json()[0]
    assert (entry["bracket"], entry["bracket_label"]) == (5, "Unlimited")
    assert entry["measured_outdated"] is False
    assert json.loads(path.read_text(encoding="utf-8"))["bracket"] == 4      # listing writes nothing


def test_translating_a_saved_deck_runs_once_and_leaves_imports_alone():
    from bracket import translate_saved_deck
    deck = translate_saved_deck({"bracket": 4, "bracket_label": "Optimized", "stated_bracket": 3})
    assert (deck["bracket"], deck["bracket_label"], deck["stated_bracket"]) == (5, "Unlimited", 3)
    assert deck["bracket_was"] == {"bracket": 4, "label": "Optimized"}
    new = {"bracket": 4, "bracket_label": "High-Power", "bracket_rules": RULES_DATE}
    assert translate_saved_deck(dict(new)) == new
    assert translate_saved_deck({"bracket": 0, "bracket_label": ""})["bracket"] == 0


def test_setting_your_bracket_on_an_old_deck_keeps_the_number_you_picked(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "RENDER_DIR", tmp_path)
    path = _write_deck(tmp_path, plays_up=False) / "deck.json"
    assert client.post(f"/api/deck/{_JOB_ID}/stated-bracket", json={"stated_bracket": 4}).status_code == 200
    saved = state._load_deck_from_disk(_JOB_ID)
    assert (saved["stated_bracket"], saved["bracket"]) == (4, 5)
    assert json.loads(path.read_text(encoding="utf-8"))["bracket_rules"] == RULES_DATE
