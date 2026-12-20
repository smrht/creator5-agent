import io
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

import pytest
from PIL import Image, ImageDraw

from creator5 import Config, Printer

GCODE = b"""; filament_type = PLA
; layer_height = 0.2
; total layer number: 1
M83
T0
G0 X256 Y0 F600
G1 X216 E1
;LAYER_CHANGE
;HEIGHT:0.2
;TYPE:Outer wall
G0 X20 Y20
G1 X40 E1
G1 Y40 E1
G1 X20 E1
G1 Y20 E1
"""


def picture(kind="blank"):
    image = Image.new("L", (160, 120), 30)
    draw = ImageDraw.Draw(image)
    if kind == "strands":
        for y in range(10, 110, 6):
            draw.line((10, y, 148, y + 7), fill=240)
    if kind == "blob":
        draw.ellipse((66, 34, 94, 62), fill=240)
    if kind in ("left", "right"):
        x = 25 if kind == "left" else 115
        draw.rectangle((x, 85, x + 23, 109), fill=200)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=95)
    return out.getvalue()


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    import os

    for key in list(os.environ):
        if key.startswith("CREATOR5_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))


@pytest.fixture
def device(tmp_path):
    d = SimpleNamespace(
        detail={
            "status": "ready",
            "doorStatus": "close",
            "lightStatus": "close",
            "errorCode": "0",
            "printProgress": 0.25,
            "printLayer": 2,
            "printFileName": "test.gcode",
            "matlStationInfo": {"slotInfos": [{"slotId": 1, "hasFilament": True}]},
        },
        names=[],
        records=[],
        calls=[],
        fail="",
        code=0,
        ignore=False,
        frame=picture(),
        boxes=[],
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, data):
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.startswith("/p/?"):
                url = parse_qs(urlsplit(self.path).query)["img"][0]
                assert url.startswith("http://127.0.0.1:")
                with urlopen(url, timeout=2) as res:
                    d.received = res.read()
                self.respond(json.dumps({"detections": d.boxes}).encode())
            else:
                assert self.path == "/?action=stream"
                self.respond(
                    b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + d.frame + b"\r\n--frame"
                )

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            body = raw if self.path == "/uploadGcode" else json.loads(raw)
            d.calls.append((self.path, body, self.headers))
            if self.path == d.fail:
                self.close_connection = True
                return
            result = {"code": d.code, "message": d.config.check_code}
            if self.path == "/detail":
                result["detail"] = d.detail
            elif self.path == "/gcodeList":
                result.update(gcodeList=d.names, gcodeListDetail=d.records)
            elif self.path == "/uploadGcode":
                d.names.append(re.search(rb'filename="([^"]+)"', raw)[1].decode())
            elif self.path == "/printGcode" and not d.ignore:
                d.detail.update(status="printing", printFileName=body["fileName"])
            elif self.path == "/control" and not d.ignore:
                args = body["payload"]["args"]
                if "action" in args:
                    d.detail["status"] = {
                        "pause": "paused",
                        "continue": "printing",
                        "cancel": "ready",
                    }[args["action"]]
                else:
                    d.detail["lightStatus"] = args["status"]
            self.respond(json.dumps(result).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        port = server.server_port
        d.config = Config(
            host="127.0.0.1",
            api_port=port,
            camera_port=port,
            serial="fixture-id",
            check_code="fixture-code",
            state_dir=str(tmp_path / "state"),
            job_dir=str(tmp_path),
        )
        d.printer = Printer(d.config)
        d.path = tmp_path / "test.gcode"
        d.path.write_bytes(GCODE)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield d
        finally:
            server.shutdown()
            thread.join()
