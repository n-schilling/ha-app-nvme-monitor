"""A stand-in for the Supervisor's API, for tests/apparmor.sh: the MQTT service
and the app's options, as bashio asks for them. Every request goes to stdout.

Usage: python3 fake_supervisor.py <options.json> <MQTT host>
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys

OPTIONS = json.loads(Path(sys.argv[1]).read_text())
MQTT = {
    "host": sys.argv[2],
    "port": 1883,
    "ssl": False,
    "protocol": "3.1.1",
    "username": "",
    "password": "",
}
ROUTES = {"/services/mqtt": MQTT, "/addons/self/options/config": OPTIONS}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        data = ROUTES.get(self.path)
        body = json.dumps(
            {"result": "ok", "data": data} if data is not None else {"result": "error"}
        ).encode()
        self.send_response(200 if data is not None else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        print(fmt % args, flush=True)


HTTPServer(("0.0.0.0", 80), Handler).serve_forever()
