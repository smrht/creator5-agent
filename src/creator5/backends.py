"""Small, independent HTTP adapters. Never follow redirects or log URLs."""

import http.client as http
import json
import math
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode, urlsplit

from .config import PrinterError


def _request(url, token="", payload=None):
    try:
        parts = urlsplit(url)
        transport = {"https": http.HTTPSConnection, "http": http.HTTPConnection}[parts.scheme]
        if not parts.hostname or parts.username or parts.fragment:
            raise ValueError
        conn = transport(parts.hostname, parts.port, timeout=10)
        try:
            headers = {"Authorization": "Bearer " + token} if token else {}
            body = None
            if payload is not None:
                body = json.dumps(payload).encode()
                headers["Content-Type"] = "application/json"
            conn.request(
                "GET" if body is None else "POST",
                (parts.path or "/") + ("?" + parts.query if parts.query else ""),
                body,
                headers,
            )
            res = conn.getresponse()
            if not 200 <= res.status < 300:
                raise ValueError
            return res.read(1024 * 1024)
        finally:
            conn.close()
    except (OSError, ValueError, KeyError, http.HTTPException):
        raise PrinterError("External service failed.") from None


def notify(config, event):
    """Emit scores and action outcome only. No job name, URL or image."""
    print(json.dumps(event), flush=True)
    for service, url, token, body in (
        ("webhook", config.webhook_url, "", event),
        (
            "home_assistant",
            config.ha_url.rstrip("/") + "/api/services/persistent_notification/create"
            if config.ha_url
            else "",
            config.ha_token,
            {"title": "Creator 5 print monitor", "message": json.dumps(event)},
        ),
    ):
        if url:
            try:
                _request(url, token, body)
            except PrinterError:
                print(json.dumps({"delivery_failed": service}), flush=True)


def obico(config, jpeg):
    """Serve one frame on loopback only for the lifetime of a local /p/ request."""
    path = "/" + secrets.token_urlsafe(24) + ".jpg"

    class Frame(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != path:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpeg)))
            self.end_headers()
            self.wfile.write(jpeg)

    class Server(ThreadingHTTPServer):
        def handle_error(self, *args):
            pass

        def get_request(self):
            conn, address = super().get_request()
            conn.settimeout(4)
            return conn, address

    try:
        with Server(("127.0.0.1", 0), Frame) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                query = urlencode({"img": f"http://127.0.0.1:{server.server_port}{path}"})
                raw = _request(
                    f"http://127.0.0.1:{config.obico_port}/p/?{query}", config.obico_token
                )
            finally:
                server.shutdown()
                thread.join()
        boxes = json.loads(raw)["detections"]
        if not isinstance(boxes, list):
            raise TypeError
        scores = []
        for label, score, box in boxes:
            if (
                label != "failure"
                or type(score) not in (int, float)
                or not 0 <= score <= 1
                or not isinstance(box, list)
                or len(box) != 4
                or not all(type(v) in (float, int) and math.isfinite(v) for v in box)
                or min(box[2:]) <= 0
            ):
                raise ValueError
            scores.append(score)
        return max(scores, default=0.0)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        raise PrinterError("Invalid detection response.") from None
