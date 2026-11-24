"""Entry point: `plan(text, mode)` turns a request into a planner result.

It picks a path:
- "rules": regular expressions + a fixed order of tool calls (no AI, no cost)
- "ai":    Claude reads the text and decides which tool to call next
- "auto":  "ai" when an ANTHROPIC_API_KEY is set, otherwise "rules"

Both paths use the same tools in agent/tools.py, and both return the same
result shape (see docs/architecture.md):

    {"status", "mode", "message", "request", "freight_order", "trace", "assumptions"}
"""

from __future__ import annotations

import os
from datetime import date

from agent.data import CITIES, DEFAULT_PALLET_WEIGHT_KG
from agent.parser_rules import missing_fields, parse_request
from agent.tools import (
    DEADLINE_TOO_SOON_MESSAGE,
    check_dangerous_goods,
    create_freight_order,
    hazard_words_in_text,
    lookup_route,
    plan_vehicles,
    select_carrier,
    unmatched_hazard_words,
)

EXAMPLE_REQUEST = "Ship 12 pallets of paint from Saarbrücken to Lyon by Friday"

# How each missing field is described to the customer.
MISSING_FIELD_TEXT = {
    "origin": "the pickup city (where from)",
    "destination": "the delivery city (where to)",
    "cargo": "the cargo (how many pallets of what)",
}

NO_DEADLINE_NOTE = "No deadline given: chose the best balance of price and reliability."


def ai_available() -> bool:
    """True when an Anthropic API key is configured, so the AI path can run."""
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def plan(text: str, mode: str = "auto", today: date | None = None) -> dict:
    """Plan a shipment from plain-English text. Never raises for bad input."""
    if today is None:
        today = date.today()
    text = "" if text is None else str(text)
    mode = str(mode or "auto").strip().lower()

    if mode == "auto":
        mode = "ai" if ai_available() else "rules"

    if mode != "ai":
        return _plan_with_rules(text, today)

    if not ai_available():
        result = _plan_with_rules(text, today)
        result["assumptions"].insert(
            0, "AI mode is not configured (no ANTHROPIC_API_KEY); used the rules path instead.")
        return result

    try:
        # Imported here, not at the top, so the rules path works even when the
        # AI module or its `anthropic` dependency is missing or broken.
        from agent.agent_ai import run_agent
        return run_agent(text, today)
    except Exception as error:  # any AI failure -> the classic path still answers
        result = _plan_with_rules(text, today)
        result["assumptions"].insert(
            0, f"AI path failed ({type(error).__name__}); used the rules path instead.")
        return result


# --------------------------------------------------------------------------
# The rules path
# --------------------------------------------------------------------------

def _result(status: str, message: str, request: dict, trace: list[dict],
            assumptions: list[str], freight_order: dict | None = None) -> dict:
    """Build the planner result shape for the rules path."""
    return {
        "status": status,
        "mode": "rules",
        "message": message,
        "request": request,
        "freight_order": freight_order,
        "trace": trace,
        "assumptions": assumptions,
    }


def _needs_info_message(missing: list[str]) -> str:
    """A friendly question that names exactly what is missing."""
    parts = [MISSING_FIELD_TEXT[field] for field in missing]
    if len(parts) == 1:
        wanted = parts[0]
    else:
        wanted = ", ".join(parts[:-1]) + " and " + parts[-1]
    message = f"I need a bit more information: {wanted}."
    if "origin" in missing or "destination" in missing:
        message += " Cities I know: " + ", ".join(sorted(CITIES)) + "."
    return message + f' Example: "{EXAMPLE_REQUEST}".'


def _safety_net_message(words: list[str]) -> str:
    """Explain which words could not be tied to a cargo line."""
    quoted = [f"'{word}'" for word in words]
    if len(quoted) == 1:
        listed = quoted[0]
    else:
        listed = ", ".join(quoted[:-1]) + " and " + quoted[-1]
    return (f"Your request mentions {listed}, but I could not tie it to a cargo line. "
            "Please write it as 'N pallets of <goods>' or ask a dangerous-goods specialist.")


def _call(trace: list[dict], tool_name: str, tool, **arguments) -> dict:
    """Call one tool and record the call in the trace."""
    output = tool(**arguments)
    trace.append({"tool": tool_name, "input": arguments, "output": output})
    return output


def _plan_with_rules(text: str, today: date) -> dict:
    """Parse with regex, then call the five tools in a fixed order.

    Stops at the first step that does not pass, with the matching status.
    The last step, create_freight_order, re-checks everything and decides
    the final status (planned or no_carrier).
    """
    request = parse_request(text, today=today)
    request_dict = request.to_dict()
    trace = [{"tool": "understand_request", "input": {"text": text}, "output": request_dict}]
    assumptions: list[str] = []

    def stop(status: str, message: str) -> dict:
        return _result(status, message, request_dict, trace, assumptions)

    missing = missing_fields(request)
    if missing:
        return stop("needs_info", _needs_info_message(missing))

    items = [item.to_dict() for item in request.items]

    # Safety net: the regex parser can miss words. Every dangerous-goods word,
    # UN number (and, next to those, food word) in the WHOLE text must belong
    # to a parsed cargo line, or a human has to look at it.
    unmatched = unmatched_hazard_words(text, items)
    trace.append({"tool": "safety_net", "input": {"text": text},
                  "output": {"found": hazard_words_in_text(text), "unmatched": unmatched}})
    if unmatched:
        return stop("needs_review", _safety_net_message(unmatched))

    deadline = request.deadline_days
    if deadline is not None and deadline <= 0:
        return stop("needs_info", DEADLINE_TOO_SOON_MESSAGE)
    weight = request.total_weight_kg

    # Step 1: route
    route = _call(trace, "lookup_route", lookup_route,
                  origin=request.origin, destination=request.destination)
    if not route["ok"]:
        return stop("needs_info", route["error"])

    # Step 2: dangerous goods
    dg = _call(trace, "check_dangerous_goods", check_dangerous_goods, items=items)
    if dg["verdict"] != "ok":
        return stop(dg["verdict"], " ".join(dg["reasons"]))

    # Step 3: vehicles
    vehicles = _call(trace, "plan_vehicles", plan_vehicles, items=items, total_weight_kg=weight)
    if not vehicles["ok"]:
        return stop("needs_info", vehicles["error"])
    if vehicles["weight_assumed"]:
        assumptions.append(
            f"No weight given: assumed {DEFAULT_PALLET_WEIGHT_KG} kg per pallet "
            f"({vehicles['total_weight_kg']:,.0f} kg total).")
    if deadline is None:
        assumptions.append(NO_DEADLINE_NOTE)

    # Step 4: carriers (shown in the trace so people can see every candidate).
    # Steps 1-3 passed and the deadline is valid, so this cannot fail; if no
    # carrier is left, step 5 reports "no_carrier" with the reasons.
    carriers = _call(trace, "select_carrier", select_carrier,
                     origin=route["origin"], destination=route["destination"],
                     items=items, total_weight_kg=weight, deadline_days=deadline)
    selected = carriers.get("selected")

    # Step 5: the guardrail re-checks everything and books the order.
    order = _call(trace, "create_freight_order", create_freight_order,
                  origin=route["origin"], destination=route["destination"],
                  items=items, total_weight_kg=weight, deadline_days=deadline,
                  carrier_name=selected["name"] if selected else None)
    return _result(order["status"], order["message"], request_dict, trace, assumptions,
                   order["freight_order"])
