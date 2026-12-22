"""Small HTTP endpoint so Render keeps the service awake and health-checks pass.

Render's free web services spin down after ~15 minutes without inbound HTTP
traffic. This process also pings its own public URL on that interval so the
service (and the bot inside it) stays up.
"""
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"ok")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def self_ping():
    url = os.getenv("RENDER_EXTERNAL_URL") or os.getenv("KEEPALIVE_URL")
    if not url:
        return
    target = url.rstrip("/") + "/"
    while True:
        try:
            urllib.request.urlopen(target, timeout=30).read(64)
        except Exception:
            pass
        time.sleep(600)


if __name__ == "__main__":
    threading.Thread(target=self_ping, daemon=True).start()
    HTTPServer(("0.0.0.0", int(os.getenv("PORT", "8080"))), Handler).serve_forever()
