import json
import os
from unittest.mock import patch

import main
from main import (
    AI_REQUEST_TIMESTAMPS,
    ASK_CACHE,
    DATA_DIR,
    MATCH_CACHE,
    MATCH_CATALOG,
    RECAP_CACHE,
    AskRequest,
    RecapRequest,
    ask_match,
    clean_cricket_terminology,
    compute_ask_context,
    compute_window_stats,
    create_recap,
    get_loaded_match,
    get_match,
    health,
    index,
    list_matches,
)


def reset_runtime_state():
    RECAP_CACHE.clear()
    ASK_CACHE.clear()
    AI_REQUEST_TIMESTAMPS.clear()


def test_match_library_and_on_demand_loading():
    assert len(MATCH_CATALOG) >= 50
    MATCH_CACHE.clear()
    assert len(MATCH_CACHE) == 0

    m = get_loaded_match("1426269")
    assert len(MATCH_CACHE) == 1
    assert m["id"] == "1426269"

    filtered = list_matches(q="", season="2024", team="Rajasthan Royals")
    assert filtered["total_count"] >= 50
    assert any(item["id"] == "1426269" for item in filtered["matches"])
    for item in filtered["matches"]:
        assert "winner" not in item
        assert "outcome" not in item


def test_match_calculations_against_cricsheet():
    expected = {
        "1426269": {"runs": 224, "w": 8, "b": 120, "overs": "20.0", "target": 224, "wides": 9, "noballs": 1},
        "1426274": {"runs": 221, "w": 10, "b": 120, "overs": "20.0", "target": 223, "wides": 4, "noballs": 0},
        "1359489": {"runs": 213, "w": 9, "b": 120, "overs": "20.0", "target": 213, "wides": 9, "noballs": 0},
    }
    for match_id, exp in expected.items():
        m = get_loaded_match(match_id)
        raw = json.loads((DATA_DIR / f"{match_id}.json").read_text(encoding="utf-8"))
        ing2 = raw["innings"][1]
        final_state = m["states"][-1]

        assert m["target"] == ing2["target"]["runs"] == exp["target"]
        assert final_state["runs"] == exp["runs"]
        assert final_state["w"] == exp["w"]
        assert final_state["b"] == exp["b"]
        assert final_state["overs"] == exp["overs"]
        assert final_state["wides"] == exp["wides"]
        assert final_state["noballs"] == exp["noballs"]
        assert any(s["turning_point"] for s in m["states"])
        for s in m["states"]:
            assert 0.0 <= s["pressure"] <= 100.0


def test_wides_and_noballs_do_not_increment_legal_balls():
    for match_id in ("1426269", "1426274", "1359489"):
        states = get_loaded_match(match_id)["states"]
        for idx in range(1, len(states)):
            prev, curr = states[idx - 1], states[idx]
            if curr["is_wide"] or curr["is_noball"]:
                assert curr["b"] == prev["b"]
                assert not curr["is_legal"]
            else:
                assert curr["b"] == prev["b"] + 1
                assert curr["is_legal"]


def test_clean_cricket_terminology():
    assert clean_cricket_terminology("Wicket in the 3.1rd over.") == "Wicket in the 3.1 overs."
    assert clean_cricket_terminology("Six at 12.2nd over.") == "Six at 12.2 overs."
    assert clean_cricket_terminology("At 19.4th, pressure peaked.") == "At 19.4, pressure peaked."


def test_no_future_spoilers_in_window_and_ask_context():
    m = get_loaded_match("1426269")
    stats = compute_window_stats(m, 0, 30)
    assert stats["finished"] is False
    assert stats["end_score"] == f"{m['states'][30]['runs']}/{m['states'][30]['w']}"
    assert stats["end_overs"] == m["states"][30]["overs"]

    ctx = compute_ask_context(m, 30)
    assert ctx["finished"] is False
    assert ctx["current_score"] == f"{m['states'][30]['runs']}/{m['states'][30]['w']}"
    assert ctx["current_overs"] == m["states"][30]["overs"]


def test_quick_catchup_and_recap_caching():
    reset_runtime_state()
    with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
        quick_res = create_recap(RecapRequest(match_id="1426269", start_index=0, end_index=30, mode="casual", quick=True))
        assert quick_res["is_rule_based"] is True
        assert "QUICK CATCH-UP (30s)" in quick_res["recap"]
        assert quick_res["recap"].count("• ") == 3

    with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "GEMINI_MODEL": "gemini-2.5-flash"}, clear=False):
        with patch.object(main, "generate_gemini_recap", return_value="WHAT YOU MISSED\nSolid start.") as mock_gen:
            req_full = RecapRequest(match_id="1426269", start_index=0, end_index=30, mode="expert", quick=False)
            req_quick = RecapRequest(match_id="1426269", start_index=0, end_index=30, mode="expert", quick=True)
            r1 = create_recap(req_full)
            r2 = create_recap(req_full)
            r3 = create_recap(req_quick)
            assert r1["cached"] is False
            assert r2["cached"] is True
            assert r3["cached"] is False
            assert mock_gen.call_count == 2


def test_ask_the_match_ai_caching_and_fallback():
    reset_runtime_state()
    with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
        fb = ask_match(AskRequest(match_id="1426269", current_index=30, question="Who is scoring fastest?", mode="casual"))
        assert fb["is_rule_based"] is True
        assert fb["fallback_reason"] == "api_key_not_configured"
        assert "runs" in fb["answer"]

    with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "GEMINI_MODEL": "gemini-2.5-flash"}, clear=False):
        with patch.object(main, "generate_gemini_answer", return_value="Yashasvi Jaiswal is scoring fastest.") as mock_ask:
            req = AskRequest(match_id="1426269", current_index=30, question="Who is scoring fastest?", mode="casual")
            a1 = ask_match(req)
            a2 = ask_match(req)
            assert a1["is_ai_generated"] is True
            assert a1["cached"] is False
            assert a2["cached"] is True
            assert mock_ask.call_count == 1

    reset_runtime_state()
    with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False):
        with patch.object(main, "generate_gemini_answer", side_effect=TimeoutError("timeout")):
            err_fb = ask_match(AskRequest(match_id="1426269", current_index=30, question="Chase pressure?", mode="expert"))
            assert err_fb["is_rule_based"] is True
            assert err_fb["fallback_reason"] == "ai_unavailable"


def test_rate_limiting_shared_across_recap_and_ask():
    reset_runtime_state()
    with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False):
        with patch.object(main, "generate_gemini_answer", return_value="Grounded answer") as mock_ask:
            for k in range(main.RATE_LIMIT_MAX):
                r = ask_match(AskRequest(match_id="1359489", current_index=10 + k, question="What is the score?", mode="casual"))
                assert r["is_ai_generated"] is True
            assert mock_ask.call_count == main.RATE_LIMIT_MAX

            limited = create_recap(RecapRequest(match_id="1359489", start_index=0, end_index=20, mode="casual"))
            assert limited["is_rule_based"] is True
            assert limited["fallback_reason"] == "rate_limited"


def test_route_handlers_directly():
    reset_runtime_state()
    assert str(index().path).endswith("index.html")
    assert health()["matches_loaded"] >= 50
    assert len(list_matches(q="", season="", team="")["matches"]) >= 50
    assert get_match(match_id="1426269")["historical_replay"] is True

    with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
        r_recap = create_recap(RecapRequest(match_id="1426269", start_index=0, end_index=30, mode="casual", quick=True))
        assert r_recap["is_rule_based"] is True

        r_ask = ask_match(AskRequest(match_id="1426269", current_index=30, question="Who is scoring fastest?", mode="casual"))
        assert r_ask["is_rule_based"] is True


if __name__ == "__main__":
    tests = [
        test_match_library_and_on_demand_loading,
        test_match_calculations_against_cricsheet,
        test_wides_and_noballs_do_not_increment_legal_balls,
        test_clean_cricket_terminology,
        test_no_future_spoilers_in_window_and_ask_context,
        test_quick_catchup_and_recap_caching,
        test_ask_the_match_ai_caching_and_fallback,
        test_rate_limiting_shared_across_recap_and_ask,
        test_route_handlers_directly,
    ]
    for fn in tests:
        print(f"RUN {fn.__name__}", flush=True)
        fn()
        print(f"PASS {fn.__name__}", flush=True)
    print("ALL TESTS PASSED", flush=True)
