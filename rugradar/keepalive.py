"""Free-tier hosting helpers.

Render's free web services need an open HTTP port and go to sleep after
~15 minutes without inbound traffic. We open a tiny health endpoint on $PORT
and ping our own public URL every 10 minutes so the bot (and its scanner)
stays awake around the clock. Both are no-ops when the env vars are absent.
"""
from __future__ import annotations

import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

log = logging.getLogger(__name__)


class _Health(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b"Rug Radar is running"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):  # noqa: N802
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):  # keep logs quiet
        pass


def start_health_server() -> None:
    port = os.getenv("PORT")
    if not port:
        return
    server = ThreadingHTTPServer(("0.0.0.0", int(port)), _Health)
    threading.Thread(target=server.serve_forever, daemon=True, name="health").start()
    log.info("Health endpoint listening on :%s", port)


def self_ping_url() -> str:
    return os.getenv("KEEPALIVE_URL") or os.getenv("RENDER_EXTERNAL_URL", "")


async def job_self_ping(ctx) -> None:
    url = self_ping_url()
    if not url:
        return
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            await client.get(url)
    except Exception as exc:  # never let a ping failure hurt the bot
        log.warning("keepalive ping failed: %s", exc)
