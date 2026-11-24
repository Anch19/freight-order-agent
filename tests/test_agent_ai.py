"""Tests for the AI path with a FAKE Claude client.

No real API call is ever made. The fake client returns scripted responses,
one per round, so we can check exactly how the tool-use loop behaves.
"""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest

from agent import agent_ai

TODAY = date(2026, 11, 24)  # a Tuesday
ITEMS = [{"description": "furniture", "pallets": 12, "un_number": None, "is_food": False}]
ORDER_INPUT = {"origin": "Saarbrücken", "destination": "Lyon", "items": ITEMS,
               "total_weight_kg": None, "deadline_days": 5, "carrier_name": None}


# ----------------------------------------------------------------------------
# Helpers that build fake API responses
# ----------------------------------------------------------------------------

def text_block(text):
    return SimpleNamespace(type="text", text=text)


def tool_block(block_id, name, tool_input):
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=tool_input)


def response(stop_reason, *blocks):
    return SimpleNamespace(stop_reason=stop_reason, content=list(blocks))


class FakeClient:
    """Looks like anthropic.Anthropic() for the one call path agent_ai uses."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []  # every kwargs dict sent to create(), for inspection
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        # Copy the message list: the agent keeps appending to the same list object.
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


@pytest.fixture
def fake_tools(monkeypatch):
    """Replace the real tools with simple fakes so these tests do not depend on tools.py."""
    fakes = {
        "lookup_route": lambda origin, destination: {"ok": True, "distance_km": 520.0},
        "check_dangerous_goods": lambda items: {"verdict": "ok", "reasons": [], "adr_required": False},
        "plan_vehicles": lambda items, total_weight_kg=None: {"ok": True},
        "select_carrier": lambda **kwargs: {"ok": True, "best": "Saar Logistik"},
        "create_freight_order": lambda **kwargs: {
            "status": "planned",
            "message": "Planned with Saar Logistik.",
            "freight_order": {"id": "FO-12345678", "carrier": "Saar Logistik", "weight_assumed": True},
        },
    }
    for name, function in fakes.items():
        monkeypatch.setitem(agent_ai.TOOL_FUNCTIONS, name, function)
    return fakes


# ----------------------------------------------------------------------------
# Tests
# ----------------------------------------------------------------------------

def test_full_run_is_planned_and_trace_is_in_order(fake_tools):
    client = FakeClient([
        response("tool_use", tool_block("t1", "check_dangerous_goods", {"items": ITEMS})),
        response("tool_use", tool_block("t2", "create_freight_order", ORDER_INPUT)),
        response("end_turn", text_block("Booked 12 pallets with Saar Logistik.")),
    ])
    result = agent_ai.run_agent("12 pallets furniture Saarbrücken to Lyon in 5 days", TODAY, client=client)

    assert result["status"] == "planned"
    assert result["mode"] == "ai"
    assert result["message"] == "Booked 12 pallets with Saar Logistik."
    assert result["freight_order"]["id"] == "FO-12345678"
    # The safety net always runs last on a planned order.
    assert [step["tool"] for step in result["trace"]] == ["check_dangerous_goods", "create_freight_order", "safety_net"]
    assert result["trace"][1]["input"] == ORDER_INPUT
    assert result["request"] == {"origin": "Saarbrücken", "destination": "Lyon", "items": ITEMS,
                                 "total_weight_kg": None, "deadline_days": 5}
    assert result["assumptions"] == ["Weight not given: assumed 400 kg per pallet."]

    # Round 2 must contain: user, assistant (tool_use), user (tool_result).
    second_call_messages = client.calls[1]["messages"]
    assert [m["role"] for m in second_call_messages] == ["user", "assistant", "user"]
    tool_result = second_call_messages[2]["content"][0]
    assert tool_result["type"] == "tool_result" and tool_result["tool_use_id"] == "t1"
    assert json.loads(tool_result["content"])["verdict"] == "ok"
    # The date is in the first user message, not in the (cacheable) system prompt.
    assert "2026-11-24 (Tuesday)" in second_call_messages[0]["content"]
    assert "2026" not in client.calls[0]["system"]


def test_question_only_gives_needs_info(fake_tools):
    client = FakeClient([response("end_turn", text_block("Where should the goods be picked up?"))])
    result = agent_ai.run_agent("Ship 10 pallets to Lyon", TODAY, client=client)

    assert result["status"] == "needs_info"
    assert result["message"] == "Where should the goods be picked up?"
    assert result["freight_order"] is None
    assert result["trace"] == []


def test_rejected_dangerous_goods_without_order(fake_tools, monkeypatch):
    monkeypatch.setitem(agent_ai.TOOL_FUNCTIONS, "check_dangerous_goods",
                        lambda items: {"verdict": "rejected", "reasons": ["Toxic next to food."]})
    client = FakeClient([
        response("tool_use", tool_block("t1", "check_dangerous_goods", {"items": ITEMS})),
        response("end_turn", text_block("I cannot ship pesticide with food.")),
    ])
    result = agent_ai.run_agent("pesticide and bread", TODAY, client=client)
    assert result["status"] == "rejected"
    assert result["message"] == "I cannot ship pesticide with food."


def test_tool_exception_becomes_error_result_and_loop_continues(fake_tools, monkeypatch):
    def broken_route(origin, destination):
        raise ValueError("database down")

    monkeypatch.setitem(agent_ai.TOOL_FUNCTIONS, "lookup_route", broken_route)
    client = FakeClient([
        response("tool_use",
                 tool_block("t1", "lookup_route", {"origin": "Saarbrücken", "destination": "Lyon"}),
                 tool_block("t2", "check_dangerous_goods", {"items": ITEMS})),
        response("end_turn", text_block("The route service failed, please try later.")),
    ])
    result = agent_ai.run_agent("12 pallets Saarbrücken to Lyon", TODAY, client=client)

    # Both results (one error, one ok) go back together in ONE user message.
    tool_results = client.calls[1]["messages"][2]["content"]
    assert [r["tool_use_id"] for r in tool_results] == ["t1", "t2"]
    assert tool_results[0]["is_error"] is True
    assert "database down" in tool_results[0]["content"]
    assert tool_results[1]["is_error"] is False
    assert result["trace"][0]["output"] == {"error": "ValueError: database down"}
    assert result["status"] == "needs_info"
    assert len(client.calls) == 2


def test_refused_order_becomes_needs_info(fake_tools, monkeypatch):
    monkeypatch.setitem(agent_ai.TOOL_FUNCTIONS, "create_freight_order", lambda **kwargs: {
        "status": "refused", "message": "Carrier 'X' is not feasible.", "freight_order": None})
    client = FakeClient([
        response("tool_use", tool_block("t1", "create_freight_order", {**ORDER_INPUT, "carrier_name": "X"})),
        response("end_turn", text_block("Carrier X cannot do this lane. Shall I use the best one?")),
    ])
    result = agent_ai.run_agent("use carrier X", TODAY, client=client)
    assert result["status"] == "needs_info"
    assert result["freight_order"] is None
    assert result["message"] == "Carrier X cannot do this lane. Shall I use the best one?"
    assert "carrier_name" not in result["request"]


def test_model_refusal_gives_needs_info_with_polite_message(fake_tools):
    client = FakeClient([response("refusal")])
    result = agent_ai.run_agent("something odd", TODAY, client=client)
    assert result["status"] == "needs_info"
    assert result["message"] == agent_ai.REFUSAL_MESSAGE


def test_max_tokens_falls_back_to_tool_message(fake_tools):
    client = FakeClient([
        response("tool_use", tool_block("t1", "create_freight_order", ORDER_INPUT)),
        response("max_tokens", text_block("Booked with Saar Lo")),
    ])
    result = agent_ai.run_agent("12 pallets Saarbrücken to Lyon", TODAY, client=client)
    assert result["status"] == "planned"
    assert result["message"] == "Planned with Saar Logistik."


def test_loop_stops_after_max_rounds(fake_tools):
    endless = [response("tool_use", tool_block(f"t{i}", "lookup_route",
                                               {"origin": "Paris", "destination": "Lyon"}))
               for i in range(20)]
    client = FakeClient(endless)
    result = agent_ai.run_agent("loop forever", TODAY, client=client)
    assert len(client.calls) == agent_ai.MAX_ROUNDS == 8
    assert len(result["trace"]) == 8
    assert result["status"] == "needs_info"
    assert result["message"] == agent_ai.TOO_MANY_ROUNDS_MESSAGE
    assert result["request"]["origin"] == "Paris"


def test_request_parameters(fake_tools, monkeypatch):
    monkeypatch.delenv("FREIGHT_AGENT_MODEL", raising=False)
    monkeypatch.delenv("FREIGHT_AGENT_EFFORT", raising=False)
    client = FakeClient([response("end_turn", text_block("Which city?"))])
    agent_ai.run_agent("10 pallets", TODAY, client=client)
    kwargs = client.calls[0]

    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["output_config"] == {"effort": "medium"}
    assert kwargs["fallbacks"] == "default"
    assert kwargs["betas"] == ["server-side-fallback-2026-07-01"]
    # Parameters that return a 400 on this model must never be sent.
    for forbidden in ("temperature", "thinking", "tool_choice", "top_p", "top_k"):
        assert forbidden not in kwargs
    names = [t["name"] for t in kwargs["tools"]]
    assert names == list(agent_ai.TOOL_FUNCTIONS)
    for t in kwargs["tools"]:
        schema = t["input_schema"]
        assert t["strict"] is True
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])


def test_model_and_effort_come_from_environment(fake_tools, monkeypatch):
    monkeypatch.setenv("FREIGHT_AGENT_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("FREIGHT_AGENT_EFFORT", "low")
    client = FakeClient([response("end_turn", text_block("Which city?"))])
    agent_ai.run_agent("10 pallets", TODAY, client=client)
    assert client.calls[0]["model"] == "claude-sonnet-5-5"
    assert client.calls[0]["output_config"] == {"effort": "low"}


def test_with_real_tools():
    """Same scripted conversation, but the REAL tools from agent/tools.py do the work."""
    real_tools = pytest.importorskip("agent.tools")
    assert agent_ai.TOOL_FUNCTIONS["create_freight_order"] is real_tools.create_freight_order
    client = FakeClient([
        response("tool_use", tool_block("t1", "check_dangerous_goods", {"items": ITEMS})),
        response("tool_use", tool_block("t2", "create_freight_order", ORDER_INPUT)),
        response("end_turn", text_block("Done.")),
    ])
    result = agent_ai.run_agent("12 pallets furniture Saarbrücken to Lyon in 5 days", TODAY, client=client)
    assert result["status"] == "planned"
    assert result["trace"][0]["output"]["verdict"] == "ok"
    assert result["freight_order"]["id"].startswith("FO-")


def test_any_safety_rejection_beats_an_earlier_booking(fake_tools, monkeypatch):
    """Claude books bread first, then a check of bread + pesticide says no.
    The final answer must be the rejection, with no freight order."""
    verdicts = iter([
        {"verdict": "rejected", "reasons": ["Toxic goods may not travel with food."], "adr_required": True},
    ])
    monkeypatch.setitem(agent_ai.TOOL_FUNCTIONS, "check_dangerous_goods", lambda items: next(verdicts))
    client = FakeClient([
        response("tool_use", tool_block("t1", "create_freight_order", ORDER_INPUT)),
        response("tool_use", tool_block("t2", "check_dangerous_goods", {"items": ITEMS})),
        response("end_turn", text_block("I cannot book this.")),
    ])
    result = agent_ai.run_agent("bread and pesticide", TODAY, client=client)
    assert result["status"] == "rejected"
    assert result["freight_order"] is None


def test_time_budget_raises_so_the_planner_can_fall_back(fake_tools, monkeypatch):
    """When the time budget is used up, run_agent raises instead of calling the API again."""
    clock = iter([0.0, 100.0])  # start time, then "100 seconds later" at the first check
    monkeypatch.setattr(agent_ai.time, "monotonic", lambda: next(clock))
    client = FakeClient([])
    with pytest.raises(TimeoutError):
        agent_ai.run_agent("anything", TODAY, client=client)
    assert client.calls == []


def test_each_call_gets_the_remaining_time_as_timeout(fake_tools):
    client = FakeClient([response("end_turn", text_block("Where should it go?"))])
    agent_ai.run_agent("12 pallets from Hamburg", TODAY, client=client)
    assert 0 < client.calls[0]["timeout"] <= agent_ai.TIME_BUDGET_SECONDS


def test_safety_net_catches_dangerous_goods_claude_left_out(fake_tools, monkeypatch):
    """The customer wrote 'paint' but Claude booked the cargo as 'furniture'.
    The real safety-net function must stop the booking."""
    from agent import tools as real_tools
    monkeypatch.setattr(agent_ai, "tools", real_tools)
    client = FakeClient([
        response("tool_use", tool_block("t1", "check_dangerous_goods", {"items": ITEMS})),
        response("tool_use", tool_block("t2", "create_freight_order", ORDER_INPUT)),
        response("end_turn", text_block("Booked.")),
    ])
    result = agent_ai.run_agent("Ship 12 pallets of paint from Saarbrücken to Lyon", TODAY, client=client)
    assert result["status"] == "needs_review"
    assert result["freight_order"] is None
    assert result["trace"][-1]["tool"] == "safety_net"
