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


def _probe_once():
    """One-off check that yt-dlp can actually download from this host."""
    time.sleep(45)
    try:
        import yt_dlp
        opts = {
            "quiet": True,
            "noplaylist": True,
            "retries": 3,
            "socket_timeout": 30,
            "format": "bestaudio[ext=m4a]/bestaudio/best",
            "outtmpl": "/tmp/probe.%(ext)s",
            "extractor_args": {"youtube": {"player_client": ["android", "web"]}},
        }
        if os.path.isfile("/app/cookies.txt"):
            opts["cookiefile"] = "/app/cookies.txt"
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=True)
        import glob
        files = glob.glob("/tmp/probe.*")
        size = os.path.getsize(files[0]) if files else 0
        print("PROBE OK:", (info or {}).get("title"), size, "bytes", flush=True)
    except Exception as e:
        print("PROBE FAIL:", type(e).__name__, str(e)[:400], flush=True)


if __name__ == "__main__":
    threading.Thread(target=self_ping, daemon=True).start()
    threading.Thread(target=_probe_once, daemon=True).start()
    HTTPServer(("0.0.0.0", int(os.getenv("PORT", "8080"))), Handler).serve_forever()
