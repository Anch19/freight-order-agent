"""Unit tests for agent/planner.py: path choice, early stops and AI fallback."""

import json
import sys
import types
from datetime import date

import pytest

from agent import planner
from agent.planner import ai_available, plan

TODAY = date(2026, 11, 24)  # a Tuesday


@pytest.fixture(autouse=True)
def no_api_key(monkeypatch):
    """Every test starts without an API key, so the rules path runs."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def tools_called(result):
    return [step["tool"] for step in result["trace"]]


def fake_ai_module(monkeypatch, run_agent):
    """Install a fake `agent.agent_ai` module with the given run_agent."""
    module = types.ModuleType("agent.agent_ai")
    module.run_agent = run_agent
    monkeypatch.setitem(sys.modules, "agent.agent_ai", module)


class TestRulesPath:
    def test_planned_example(self):
        result = plan("Ship 12 pallets of paint from Saarbrücken to Lyon by Friday", mode="rules", today=TODAY)
        assert result["status"] == "planned"
        assert result["mode"] == "rules"
        assert result["message"] == ("Planned: 12 pallets Saarbrücken → Lyon with Saar Logistik, "
                                     "1,102.16 EUR, arrives in 2 days.")
        assert result["request"]["deadline_days"] == 3
        assert result["freight_order"]["carrier"] == "Saar Logistik"
        assert tools_called(result) == [
            "understand_request", "safety_net", "lookup_route", "check_dangerous_goods",
            "plan_vehicles", "select_carrier", "create_freight_order",
        ]
        assert result["assumptions"] == [
            "No weight given: assumed 400 kg per pallet (4,800 kg total).",
        ]
        json.dumps(result)  # everything must be JSON-serialisable

    def test_result_shape(self):
        result = plan("Ship 12 pallets of paint from Saarbrücken to Lyon", mode="rules", today=TODAY)
        assert set(result) == {"status", "mode", "message", "request", "freight_order",
                               "trace", "assumptions"}
        first = result["trace"][0]
        assert first["input"] == {"text": "Ship 12 pallets of paint from Saarbrücken to Lyon"}
        assert first["output"]["origin"] == "Saarbrücken"
        for step in result["trace"]:
            assert set(step) == {"tool", "input", "output"}

    def test_no_deadline_assumption(self):
        result = plan("3 pallets of steel from Hamburg to Berlin, 900 kg", mode="rules", today=TODAY)
        assert result["status"] == "planned"
        assert result["assumptions"] == [
            "No deadline given: chose the best balance of price and reliability.",
        ]

    def test_missing_fields_need_info(self):
        result = plan("Ship 12 pallets of paint to Lyon", mode="rules", today=TODAY)
        assert result["status"] == "needs_info"
        assert "pickup city" in result["message"]
        assert "Example" in result["message"]
        assert result["freight_order"] is None
        assert tools_called(result) == ["understand_request"]

    def test_missing_cargo_needs_info(self):
        result = plan("from Hamburg to Berlin", mode="rules", today=TODAY)
        assert result["status"] == "needs_info"
        assert "cargo" in result["message"]

    def test_same_city_stops_at_route(self):
        result = plan("3 pallets of bread from Lyon to Lyon", mode="rules", today=TODAY)
        assert result["status"] == "needs_info"
        assert tools_called(result)[-1] == "lookup_route"

    def test_rejected_stops_at_dangerous_goods(self):
        result = plan("2 pallets of pesticide and 3 pallets of bread from Hamburg to Berlin",
                      mode="rules", today=TODAY)
        assert result["status"] == "rejected"
        assert "Toxic" in result["message"]
        assert tools_called(result)[-1] == "check_dangerous_goods"

    def test_needs_review_stops_at_dangerous_goods(self):
        result = plan("1 pallet of radioactive samples from Hamburg to Berlin", mode="rules", today=TODAY)
        assert result["status"] == "needs_review"
        assert tools_called(result)[-1] == "check_dangerous_goods"

    def test_no_carrier_comes_from_the_guardrail(self):
        result = plan("Köln → Wien 40 pallets of rice tomorrow", mode="rules", today=TODAY)
        assert result["status"] == "no_carrier"
        assert "too slow" in result["message"]
        assert "Saar Logistik: does not serve AT" in result["message"]
        # select_carrier shows every exclusion; create_freight_order gives the verdict.
        assert tools_called(result)[-2:] == ["select_carrier", "create_freight_order"]
        assert result["trace"][-2]["output"]["selected"] is None
        assert result["trace"][-1]["input"]["carrier_name"] is None
        assert result["freight_order"] is None


class TestModes:
    def test_ai_available(self, monkeypatch):
        assert ai_available() is False
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        assert ai_available() is True

    def test_auto_without_key_uses_rules(self):
        result = plan("3 pallets of steel from Hamburg to Berlin", today=TODAY)
        assert result["mode"] == "rules"

    def test_ai_without_key_falls_back_with_note(self):
        result = plan("3 pallets of steel from Hamburg to Berlin", mode="ai", today=TODAY)
        assert result["mode"] == "rules"
        assert "not configured" in result["assumptions"][0]

    def test_auto_with_key_uses_ai(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        calls = []

        def run_agent(text, today):
            calls.append((text, today))
            return {"status": "planned", "mode": "ai", "message": "ok", "request": {},
                    "freight_order": None, "trace": [], "assumptions": []}

        fake_ai_module(monkeypatch, run_agent)
        result = plan("anything", today=TODAY)
        assert result["mode"] == "ai"
        assert calls == [("anything", TODAY)]

    def test_ai_failure_falls_back_to_rules(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

        def run_agent(text, today):
            raise TimeoutError("the model took too long")

        fake_ai_module(monkeypatch, run_agent)
        result = plan("Ship 12 pallets of paint from Saarbrücken to Lyon by Friday", mode="ai", today=TODAY)
        assert result["mode"] == "rules"
        assert result["status"] == "planned"
        assert result["assumptions"][0] == "AI path failed (TimeoutError); used the rules path instead."

    def test_rules_mode_ignores_key(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

        def run_agent(text, today):
            raise AssertionError("must not be called")

        fake_ai_module(monkeypatch, run_agent)
        assert plan("3 pallets of steel from Hamburg to Berlin", mode="rules", today=TODAY)["mode"] == "rules"

    def test_default_today(self):
        # Without `today`, the real date is used; the rules path still works.
        assert planner.plan("3 pallets of steel from Hamburg to Berlin", mode="rules")["status"] == "planned"


class TestSafetyNet:
    """C: words the parser could not tie to a cargo line go to a human."""

    @pytest.mark.parametrize("text, word", [
        ("Ship paint (12 pallets) from Saarbrücken to Lyon", "paint"),
        ("6 pallets of pesticide and cheese from Frankfurt to Paris", "cheese"),
    ])
    def test_unmatched_words_need_review(self, text, word):
        result = plan(text, mode="rules", today=TODAY)
        assert result["status"] == "needs_review"
        assert f"'{word}'" in result["message"]
        assert "could not tie it to a cargo line" in result["message"]
        assert tools_called(result) == ["understand_request", "safety_net"]
        assert result["trace"][1]["output"]["unmatched"] == [word]
        assert result["freight_order"] is None

    def test_second_un_number_needs_review(self):
        result = plan("12 pallets of paint UN1263 UN1203 from Hamburg to Berlin", mode="rules", today=TODAY)
        assert result["status"] == "needs_review"
        assert "'UN1203'" in result["message"]

    @pytest.mark.parametrize("text", [
        "Ship 12 pallets with paint from Saarbrücken to Lyon",
        "12 pallets (paint) from Saarbrücken to Lyon",
        "12 pallets of 20-litre paint tins from Saarbrücken to Lyon",
    ])
    def test_parsed_paint_is_booked_with_an_adr_carrier(self, text):
        result = plan(text, mode="rules", today=TODAY)
        assert result["status"] == "planned"
        assert result["freight_order"]["adr_required"] is True
        assert result["freight_order"]["carrier"] == "Saar Logistik"

    def test_safety_net_step_is_always_in_the_trace(self):
        result = plan("3 pallets of steel from Hamburg to Berlin", mode="rules", today=TODAY)
        assert tools_called(result)[1] == "safety_net"
        assert result["trace"][1]["output"]["unmatched"] == []

    def test_un_number_contradicting_description(self):
        # Review case A: must never be planned.
        result = plan("2 pallets of pesticide UN1263 and 3 pallets of bread from Frankfurt to Paris",
                      mode="rules", today=TODAY)
        assert result["status"] == "needs_review"
        assert "does not match the description 'pesticide'" in result["message"]
        assert tools_called(result)[-1] == "check_dangerous_goods"


class TestDeadlineAndLimits:
    @pytest.mark.parametrize("phrase", ["by 2026-11-24", "by 2026-11-01", "in 0 days"])
    def test_deadline_today_or_past_needs_info(self, phrase):
        result = plan(f"3 pallets of steel from Hamburg to Berlin {phrase}", mode="rules", today=TODAY)
        assert result["status"] == "needs_info"
        assert result["message"] == ("That deadline is today or in the past. "
                                     "Please give a deadline at least 1 day from today.")
        assert "lookup_route" not in tools_called(result)

    def test_too_many_pallets_needs_info(self):
        result = plan("20,000 pallets of steel from Hamburg to Berlin", mode="rules", today=TODAY)
        assert result["status"] == "needs_info"
        assert tools_called(result)[-1] == "plan_vehicles"

    def test_huge_weight_needs_info(self):
        result = plan("3 pallets of steel from Hamburg to Berlin " + "9" * 400 + " kg",
                      mode="rules", today=TODAY)
        assert result["status"] == "needs_info"
        assert "not plausible" in result["message"]

    @pytest.mark.parametrize("text", [
        None,
        "",
        "   ",
        12345,
        "9" * 400 + " pallets of steel from Hamburg to Berlin",
        "3 pallets of steel from Hamburg to Berlin " + "9" * 5000 + " kg",
        "in " + "9" * 5000 + " days, 3 pallets of steel from Hamburg to Berlin",
        "1e400 pallets, 1e400 kg, from Hamburg to Berlin",
        "📦📦 12 pallets of 🍞 from Hamburg to Berlin → → →",
        "from from to to -> → ( ) ((( 0 pallets",
        "Hamburg " * 2000 + "3 pallets of paint",
        "by 2026-02-30 3 pallets of steel from Hamburg to Berlin",
    ])
    def test_plan_never_raises_and_is_strict_json(self, text):
        result = plan(text, mode="rules", today=TODAY)
        assert result["status"] in {"planned", "needs_info", "rejected", "needs_review", "no_carrier"}
        json.dumps(result, allow_nan=False)  # no Infinity / NaN in the API answer
