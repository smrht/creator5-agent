import hashlib
import http.client as http
import io
import json
import os
import re
import secrets
import socket
import time
from ipaddress import IPv4Address
from pathlib import Path

from PIL import Image

from .config import Config, PrinterError
from .risk import check_file

ACTIVE = {"printing", "heating"}
PAUSED = {"pause", "paused"}
IDLE = {"ready", "idle"}
ACTIONS = {
    "pause": ("pause", ACTIVE, PAUSED),
    "resume": ("continue", PAUSED, ACTIVE),
    "cancel": ("cancel", ACTIVE | PAUSED | {"pausing"}, IDLE | {"cancel", "cancelled", "canceled"}),
}
UNKNOWN = "Outcome unknown. Check the printer before issuing another command."
STATUS_FIELDS = (
    "model",
    "firmwareVersion",
    "nozzleCnt",
    "nozzleModel",
    "camera",
    "chamberFanSpeed",
    "coolingFanSpeed",
    "internalFanStatus",
    "externalFanStatus",
    "leftTemp",
    "leftTargetTemp",
    "rightTemp",
    "rightTargetTemp",
    "status",
    "doorStatus",
    "lightStatus",
    "printProgress",
    "printLayer",
    "targetPrintLayer",
    "printFileName",
    "errorCode",
    "nozzleTemps",
    "nozzleTargetTemps",
    "platTemp",
    "platTargetTemp",
    "chamberTemp",
    "chamberTargetTemp",
)


def discover(target="255.255.255.255", timeout=2.0):
    """One limited broadcast per port, or a directed probe across a routed LAN."""
    found = {}
    try:
        address = str(IPv4Address(target))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for port in (48899, 19000):
                sock.sendto(b"x", (address, port))
            end = time.monotonic() + timeout
            while (remaining := end - time.monotonic()) > 0:
                sock.settimeout(remaining)
                try:
                    data, (host, _) = sock.recvfrom(2048)
                except TimeoutError:
                    break
                if re.search(rb"creator[ _-]*5[ _-]*pro", data[:128], re.IGNORECASE):
                    found[host] = {"host": host, "model": "Creator 5 Pro"}
    except (ValueError, OSError):
        raise PrinterError("UDP discovery failed.") from None
    return list(found.values())


def require_confirmation(confirm):
    if confirm is not True:
        raise PrinterError("Explicit confirmation required for this action.")


def validate_frame(frame):
    try:
        with Image.open(io.BytesIO(frame), formats=["JPEG"]) as image:
            if image.width * image.height > 16_000_000:
                raise ValueError
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise PrinterError("Invalid camera frame.") from None
    return frame


def _healthy(d):
    if (
        d.get("errorCode") not in (0, "0", "")
        or d.get("errorMessage")
        or d.get("errorMsg")
        or "error" in str(d.get("message", "")).lower()
    ):
        raise PrinterError("Printer reports a fault or missing error state. Check its screen.")


class Printer:
    def __init__(self, config: Config):
        self.config = config
        if not config.host:
            raise PrinterError("Set host in the configuration.")

    def _post(self, endpoint, *, upload=None, **extra):
        c = self.config
        if not c.serial or not c.check_code:
            raise PrinterError("Set serial and check_code in the configuration.")
        auth = {"serialNumber": c.serial, "checkCode": c.check_code}
        if upload:
            name, data = upload
            boundary = secrets.token_hex(16)
            headers = {
                **auth,
                "fileSize": str(len(data)),
                "printNow": "false",
                "levelingBeforePrint": "false",
                "flowCalibration": "false",
                "firstLayerInspection": "false",
                "timeLapseVideo": "false",
                "useMatlStation": "false",
                "gcodeToolCnt": "0",
                "materialMappings": "",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            }
            body = (
                (
                    f'--{boundary}\r\nContent-Disposition: form-data; name="gcodeFile"; filename="{name}"\r\n'
                    "Content-Type: application/octet-stream\r\n\r\n"
                ).encode()
                + data
                + f"\r\n--{boundary}--\r\n".encode()
            )
        else:
            body = json.dumps({**auth, **extra}).encode()
            headers = {"Content-Type": "application/json"}
        conn = http.HTTPConnection(c.host, c.api_port, timeout=300 if upload else 12)
        try:
            conn.request("POST", "/" + endpoint, body, headers)
            res = conn.getresponse()
            if res.status != 200:
                raise ValueError
            reply = json.loads(res.read(4_194_305))
            if not isinstance(reply, dict) or type(reply.get("code")) is not int:
                raise ValueError
        except (OSError, http.HTTPException, ValueError, RecursionError):
            raise PrinterError("Printer request failed. " + UNKNOWN) from None
        finally:
            conn.close()
        if reply["code"] != 0:
            raise PrinterError(
                {1: "Check the access code.", -2: "Enable LAN-only mode."}.get(
                    reply["code"], "Printer rejected the request."
                )
            )
        return reply

    def _detail(self):
        d = self._post("detail").get("detail")
        if not isinstance(d, dict) or not isinstance(d.get("status"), str):
            raise PrinterError("Missing printer status.")
        return d

    def status(self):
        d = self._detail()

        def safe(v):
            if isinstance(v, str):
                return self.config.redact(v)
            if type(v) in (float, int, bool):
                return v if self.config.redact(str(v)) == str(v) else None
            if isinstance(v, list):
                return [safe(n) for n in v if type(n) in (float, int)]
            return None

        result = {k: safe(d[k]) for k in STATUS_FIELDS if k in d}
        result["slots"] = [
            {k: safe(s.get(k)) for k in ("slotId", "hasFilament", "materialName", "materialColor")}
            for s in _slots(d)
        ]
        return result

    def _listing(self):
        reply = self._post("gcodeList")
        names = reply.get("gcodeList")
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise PrinterError("Invalid file list.")
        return reply

    def files(self):
        return [self.config.redact(n) for n in self._listing()["gcodeList"]]

    def snapshot(self):
        conn = http.HTTPConnection(self.config.host, self.config.camera_port, timeout=8)
        try:
            conn.request("GET", "/?action=stream")
            res = conn.getresponse()
            buf = bytearray()
            end = time.monotonic() + 12
            while res.status == 200 and len(buf) < 8 * 1024**2 and time.monotonic() < end:
                chunk = res.read1(16384)
                if not chunk:
                    break
                buf.extend(chunk)
                a = buf.find(b"\xff\xd8")
                b = buf.find(b"\xff\xd9", a + 2)
                if a >= 0 and b > a:
                    return validate_frame(bytes(buf[a : b + 2]))
        except (OSError, http.HTTPException):
            pass
        finally:
            conn.close()
        raise PrinterError("Camera busy or no complete frame.")

    def _wait(self, predicate):
        for _ in range(10):
            try:
                if predicate():
                    return {"confirmed": True}
            except PrinterError:
                raise PrinterError(UNKNOWN) from None
            time.sleep(1)
        raise PrinterError(UNKNOWN)

    def control(self, action, *, confirm=False, expected_job=None):
        require_confirmation(confirm)
        command, allowed, wanted = ACTIONS[action]
        before = self._detail()
        job = before.get("printFileName")
        if before["status"].lower() not in allowed or (
            expected_job is not None
            and (job != expected_job or before["status"].lower() != "printing" or not job)
        ):
            raise PrinterError("Action refused for this printer state or job.")
        if action == "resume":
            _healthy(before)
        self._post(
            "control", payload={"cmd": "jobCtl_cmd", "args": {"jobID": "", "action": command}}
        )

        def confirmed():
            d = self._detail()
            if action == "resume":
                _healthy(d)
            return d["status"].lower() in wanted and (
                action == "cancel" or not job or job == d.get("printFileName")
            )

        return self._wait(confirmed)

    def light(self, on: bool):
        if type(on) is not bool:
            raise PrinterError("Expected a boolean.")
        state = "open" if on else "close"
        self._post("control", payload={"cmd": "lightControl_cmd", "args": {"status": state}})
        return self._wait(lambda: self._detail().get("lightStatus") == state)

    def _receipt(self, name):
        key = json.dumps(
            [self.config.host, self.config.api_port, self.config.serial, name]
        ).encode()
        return Path(self.config.state_dir).expanduser() / hashlib.sha256(key).hexdigest()

    def upload(self, path, *, override=None):
        name, data, report = _prepare(path, override)
        if name in self._listing()["gcodeList"]:
            raise PrinterError("File already exists. Use a unique name.")
        receipt = self._receipt(name)
        try:
            receipt.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # A timeout on a new upload must not leave an older receipt usable.
            with receipt.open("x") as f:
                f.write("pending")
        except FileExistsError:
            raise PrinterError("This name was already used. Pick a fresh name.") from None
        except OSError:
            raise PrinterError("Cannot create the local upload receipt.") from None
        self._post("uploadGcode", upload=(name, data))

        def present():
            if name not in self._listing()["gcodeList"]:
                return False
            d = self._detail()
            _healthy(d)
            if d["status"].lower() in ACTIVE and d.get("printFileName") == name:
                raise PrinterError(UNKNOWN)
            return d["status"].lower() != "downloading"

        self._wait(present)
        tmp = receipt.with_suffix("." + secrets.token_hex(8))
        try:
            with tmp.open("x") as f:
                f.write(_fingerprint(report))
            os.replace(tmp, receipt)
        except OSError:
            raise PrinterError(
                "Upload confirmed but local receipt failed. Start blocked."
            ) from None
        return {"uploaded": True, "started": False, "warnings": report["warnings"]}

    def start(self, path, *, confirm=False, override=None):
        require_confirmation(confirm)
        name, _, report = _prepare(path, override)
        try:
            if self._receipt(name).read_text() != _fingerprint(report):
                raise ValueError
        except (ValueError, OSError):
            raise PrinterError(
                "No matching upload receipt. Upload with a fresh name first."
            ) from None
        listing = self._listing()
        d = self._detail()
        _healthy(d)
        if d["status"].lower() not in IDLE or d.get("doorStatus") != "close":
            raise PrinterError("Check idle state and door. Never bypass enclosure sensors.")
        if listing["gcodeList"].count(name) != 1:
            raise PrinterError("Missing or ambiguous printer file.")
        _check_slots(d, listing, name, report["slots"])
        self._post(
            "printGcode",
            fileName=name,
            levelingBeforePrint=False,
            flowCalibration=False,
            timeLapseVideo=False,
        )

        def accepted():
            current = self._detail()
            _healthy(current)
            return current["status"].lower() in ACTIVE and current.get("printFileName") == name

        return {**self._wait(accepted), "warnings": report["warnings"]}


def _slots(d):
    station = d.get("matlStationInfo")
    slots = station.get("slotInfos") if isinstance(station, dict) else None
    return [s for s in slots if isinstance(s, dict)] if isinstance(slots, list) else []


def _check_slots(d, listing, name, slots):
    records = listing.get("gcodeListDetail") or []
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise PrinterError("Invalid tool records.")
    matches = [r for r in records if r.get("gcodeFileName") == name]
    if len(matches) > 1:
        raise PrinterError("Ambiguous tool records.")
    if matches:
        tools = matches[0].get("gcodeToolDatas") or []
        if (
            not isinstance(tools, list)
            or matches[0].get("gcodeToolCnt", len(tools)) != len(tools)
            or any(not isinstance(t, dict) or type(t.get("toolId")) is not int for t in tools)
            or (tools and sorted(t["toolId"] + 1 for t in tools) != slots)
        ):
            raise PrinterError("Remote tool selection differs from local G-code.")
    for slot in slots:
        matches = [s for s in _slots(d) if type(s.get("slotId")) is int and s["slotId"] == slot]
        if len(matches) != 1 or matches[0].get("hasFilament") is not True:
            raise PrinterError("Cannot verify loaded filament for every tool.")


def _fingerprint(report):
    return report["sha256"] + report.get("result_sha256", "")


def _prepare(path, override):
    path = Path(path)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,119}\.gcode", path.name, re.IGNORECASE):
        raise PrinterError("Use a plain .gcode file with a simple ASCII name.")
    data, report = check_file(path)
    if report["warnings"]:
        required = {w.split()[0] for w in report["warnings"]}
        if (
            not isinstance(override, str)
            or not required.issubset(override.split())
            or len(override.split()) <= len(required)
        ):
            raise PrinterError(
                "Blocked. " + " ".join(report["warnings"]) + " Supply each rule ID and a reason."
            )
    return path.name, data, report
