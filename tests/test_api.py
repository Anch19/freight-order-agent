"""Tests for the API layer (api/plan.py).

The planner is replaced by a fake, so these tests only check the HTTP rules:
validation, status codes and error bodies. The planner has its own tests.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import api.plan as api_plan  # noqa: E402


def body(data) -> bytes:
    """Turn a Python value into request-body bytes."""
    return json.dumps(data).encode("utf-8")


@pytest.fixture
def fake_planner(monkeypatch):
    """Replace planner.plan with a fake that records how it was called."""
    calls = []

    def fake_plan(text, mode="auto", today=None):
        calls.append({"text": text, "mode": mode})
        return {
            "status": "planned",
            "mode": "rules",
            "message": "Planned.",
            "request": {},
            "freight_order": None,
            "trace": [],
            "assumptions": [],
        }

    monkeypatch.setattr(api_plan.planner, "plan", fake_plan)
    return calls


def test_valid_post_returns_200_and_status(fake_planner):
    status, payload = api_plan.handle_request(
        body({"text": "Ship 12 pallets of paint from Saarbrücken to Lyon", "mode": "rules"})
    )
    assert status == 200
    assert payload["status"] == "planned"
    assert fake_planner == [{"text": "Ship 12 pallets of paint from Saarbrücken to Lyon", "mode": "rules"}]


def test_mode_defaults_to_auto(fake_planner):
    status, _ = api_plan.handle_request(body({"text": "Ship 2 pallets from Berlin to Paris"}))
    assert status == 200
    assert fake_planner[0]["mode"] == "auto"


def test_invalid_json_returns_400(fake_planner):
    status, payload = api_plan.handle_request(b"{not json")
    assert status == 400
    assert "error" in payload
    assert fake_planner == []


def test_json_that_is_not_an_object_returns_400(fake_planner):
    status, payload = api_plan.handle_request(body(["text"]))
    assert status == 400
    assert "error" in payload


@pytest.mark.parametrize("data", [{}, {"text": ""}, {"text": "   \n "}, {"text": 42}])
def test_missing_or_empty_text_returns_400(fake_planner, data):
    status, payload = api_plan.handle_request(body(data))
    assert status == 400
    assert "error" in payload
    assert fake_planner == []


def test_too_long_text_returns_400(fake_planner):
    status, payload = api_plan.handle_request(body({"text": "x" * 2001}))
    assert status == 400
    assert "2000" in payload["error"]
    assert fake_planner == []


def test_text_of_exactly_2000_chars_is_accepted(fake_planner):
    status, _ = api_plan.handle_request(body({"text": "x" * 2000}))
    assert status == 200


def test_unknown_mode_returns_400(fake_planner):
    status, payload = api_plan.handle_request(body({"text": "Ship 1 pallet", "mode": "magic"}))
    assert status == 400
    assert "mode" in payload["error"].lower()
    assert fake_planner == []


def test_planner_exception_returns_500_without_traceback(monkeypatch, capsys):
    def broken_plan(text, mode="auto", today=None):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(api_plan.planner, "plan", broken_plan)
    status, payload = api_plan.handle_request(body({"text": "Ship 1 pallet"}))

    assert status == 500
    assert payload == {"error": "Internal error"}
    assert "secret internal detail" not in json.dumps(payload)
    # The traceback goes to the server log (stderr) instead.
    assert "secret internal detail" in capsys.readouterr().err


def test_get_reports_ai_availability_and_modes(monkeypatch):
    monkeypatch.setattr(api_plan.planner, "ai_available", lambda: False)
    status, payload = api_plan.handle_get()
    assert status == 200
    assert payload == {"ai_available": False, "modes": ["auto", "rules", "ai"]}


class FakeRequest:
    """Just enough of BaseHTTPRequestHandler to call do_POST directly."""

    def __init__(self, headers, body=b""):
        import io
        self.headers = headers
        self.rfile = io.BytesIO(body)
        self.sent = None

    def _send_json(self, status, payload):
        self.sent = (status, payload)


def test_bad_content_length_returns_400():
    request = FakeRequest({"Content-Length": "abc"})
    api_plan.handler.do_POST(request)
    assert request.sent[0] == 400


def test_huge_body_is_refused_unread_with_413():
    request = FakeRequest({"Content-Length": str(api_plan.MAX_BODY_BYTES + 1)})
    api_plan.handler.do_POST(request)
    assert request.sent[0] == 413
