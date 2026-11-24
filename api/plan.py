"""Vercel serverless endpoint: /api/plan

GET  /api/plan  -> {"ai_available": bool, "modes": ["auto", "rules", "ai"]}
POST /api/plan  with JSON {"text": "...", "mode": "auto" | "rules" | "ai"}
                -> the planner result (see docs/architecture.md)

Vercel turns every .py file in api/ into one function and calls the class
named `handler`. The handler below only moves bytes in and out; all checks
live in the plain functions `handle_get` and `handle_request`, so they can be
unit-tested without a web server (tests/test_api.py) and reused by the local
dev server (scripts/dev_server.py).
"""

from __future__ import annotations

import json
import sys
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path

# Put the repository root on the import path so `import agent.planner` works,
# both on Vercel and when this file is imported from tests or scripts.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import planner  # noqa: E402  (must come after the sys.path line)

MODES = ["auto", "rules", "ai"]
MAX_TEXT_CHARS = 2000
MAX_BODY_BYTES = 10_000  # a valid request is far smaller; refuse anything bigger unread


def handle_get() -> tuple[int, dict]:
    """Tell the web page which modes it can offer."""
    try:
        return 200, {"ai_available": bool(planner.ai_available()), "modes": MODES}
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 500, {"error": "Internal error"}


def handle_request(body_bytes: bytes) -> tuple[int, dict]:
    """Check a POST body and run the planner. Returns (HTTP status, JSON dict)."""
    # 1. The body must be a JSON object.
    try:
        body = json.loads(body_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return 400, {"error": "The request body must be valid JSON."}
    if not isinstance(body, dict):
        return 400, {"error": "The request body must be a JSON object."}

    # 2. "text" is required, not empty, and not too long.
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return 400, {"error": "Please type a shipping request in 'text'."}
    text = text.strip()
    if len(text) > MAX_TEXT_CHARS:
        return 400, {"error": f"The request is too long (max {MAX_TEXT_CHARS} characters)."}

    # 3. "mode" is optional and must be one we know.
    mode = body.get("mode", "auto")
    if mode not in MODES:
        return 400, {"error": "Unknown mode. Use one of: auto, rules, ai."}

    # 4. Run the planner. Never send a stack trace to the browser.
    try:
        return 200, planner.plan(text, mode=mode)
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 500, {"error": "Internal error"}


class handler(BaseHTTPRequestHandler):
    """The class Vercel calls. It only reads the request and writes the reply."""

    def do_GET(self):
        status, payload = handle_get()
        self._send_json(status, payload)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._send_json(400, {"error": "Invalid Content-Length header."})
        if length > MAX_BODY_BYTES:  # refuse before reading, so a huge body costs nothing
            return self._send_json(413, {"error": "Request body is too large."})
        body = self.rfile.read(length) if length > 0 else b""
        status, payload = handle_request(body)
        self._send_json(status, payload)

    def _send_json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
