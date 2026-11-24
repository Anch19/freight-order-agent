"""Tiny local server for trying the project without Vercel.

    python scripts/dev_server.py            # http://localhost:8000
    python scripts/dev_server.py --port 8765

- Files in public/ are served as they are (so "/" shows public/index.html).
- /api/plan goes through the same functions Vercel uses (api/plan.py).

Standard library only. Not meant for production.
"""

from __future__ import annotations

import argparse
import json
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
PUBLIC_DIR = ROOT / "public"
sys.path.insert(0, str(ROOT))

from api.plan import handle_get, handle_request  # noqa: E402

API_PATH = "/api/plan"


class DevHandler(SimpleHTTPRequestHandler):
    """Static files from public/, plus the /api/plan endpoint."""

    def do_GET(self):
        if urlsplit(self.path).path == API_PATH:
            self._send_json(*handle_get())
        else:
            super().do_GET()  # serve a file from public/

    def do_POST(self):
        if urlsplit(self.path).path != API_PATH:
            self._send_json(404, {"error": "Not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b""
        self._send_json(*handle_request(body))

    def _send_json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve public/ and /api/plan locally.")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    handler = partial(DevHandler, directory=str(PUBLIC_DIR))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    print(f"Freight Order Agent running at http://localhost:{args.port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
