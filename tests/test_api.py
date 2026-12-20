import json
from unittest.mock import patch

import pytest
from conftest import GCODE

from creator5 import PrinterError, discover


def test_discovery_deduplicates_and_drops_identifiers():
    with patch("creator5.client.socket.socket") as cls:
        sock = cls.return_value.__enter__.return_value
        addr = ("127.0.0.1", 48899)
        reply = (b"Creator 5 Pro\0hidden-serial", addr)
        sock.recvfrom.side_effect = [(b"unknown", addr), reply, reply, TimeoutError()]
        assert discover() == [{"host": "127.0.0.1", "model": "Creator 5 Pro"}]
        assert [c.args[1][1] for c in sock.sendto.call_args_list] == [48899, 19000]


def test_read_and_redact(device):
    d = device
    d.names = ["fixture-id-fixture-code.gcode"]
    d.detail.update(
        checkCode=d.config.check_code,
        serialNumber=d.config.serial,
        printFileName=d.names[0],
        password="hidden",
    )
    d.detail["matlStationInfo"]["slotInfos"][0]["materialColor"] = d.config.check_code
    text = json.dumps([d.printer.status(), d.printer.files()]) + repr(d.config)
    for value in (d.config.check_code, d.config.serial, "hidden"):
        assert value not in text
    assert d.calls[0][1] == {"serialNumber": d.config.serial, "checkCode": d.config.check_code}
    assert d.printer.snapshot() == d.frame
    d.frame = b"\xff\xd8garbage\xff\xd9"
    with pytest.raises(PrinterError):
        d.printer.snapshot()
    d.code = 1
    with pytest.raises(PrinterError, match="access code") as exc:
        d.printer.status()
    assert d.config.check_code not in str(exc.value)


def test_upload_start_and_all_controls(device):
    d = device
    p = d.printer
    assert p.upload(d.path)["started"] is False
    _, body, h = next(c for c in d.calls if c[0] == "/uploadGcode")
    assert (
        h["printNow"] == "false"
        and h["fileSize"] == str(len(GCODE))
        and h["checkCode"] == d.config.check_code
    )
    assert GCODE in body and b'name="gcodeFile"' in body
    assert d.detail["status"] == "ready"
    with pytest.raises(PrinterError, match="exists"):
        p.upload(d.path)
    assert p.start(d.path, confirm=True)["confirmed"]
    for action in ("pause", "resume", "cancel"):
        assert p.control(action, confirm=True)["confirmed"]
    assert d.detail["status"] == "ready"
    assert p.light(True)["confirmed"]
    assert [b["payload"]["args"].get("action") for path, b, _ in d.calls if path == "/control"] == [
        "pause",
        "continue",
        "cancel",
        None,
    ]


@pytest.mark.parametrize("confirm", [False, None, 1, "true"])
def test_confirmation_is_strict(device, confirm):
    with pytest.raises(PrinterError):
        device.printer.start(device.path, confirm=confirm)
    for action in ("pause", "resume", "cancel"):
        with pytest.raises(PrinterError):
            device.printer.control(action, confirm=confirm)
    assert not device.calls


@pytest.mark.parametrize(
    "bad",
    [
        {"doorStatus": "open"},
        {"errorCode": "E0163"},
        {"status": "printing"},
        {"matlStationInfo": {}},
        {"errorCode": None},
        {"errorMsg": "fault"},
    ],
)
def test_preflight(device, bad):
    device.printer.upload(device.path)
    device.detail.update(bad)
    with pytest.raises(PrinterError):
        device.printer.start(device.path, confirm=True)
    assert "/printGcode" not in [c[0] for c in device.calls]


def test_name_alone_cannot_authorize_start(device):
    d = device
    with pytest.raises(PrinterError, match="receipt"):
        d.printer.start(d.path, confirm=True)
    d.printer.upload(d.path)
    d.path.write_bytes(GCODE + b"; changed\n")
    with pytest.raises(PrinterError, match="receipt"):
        d.printer.start(d.path, confirm=True)
    d.path.write_bytes(GCODE)
    d.records = [{"gcodeFileName": d.path.name, "gcodeToolDatas": [{"toolId": 2}]}]
    with pytest.raises(PrinterError, match="tool selection"):
        d.printer.start(d.path, confirm=True)


@pytest.mark.parametrize("failure", ["/uploadGcode", "/printGcode", "/control"])
def test_ambiguous_write_never_replayed(device, failure):
    d = device
    p = d.printer
    if failure == "/printGcode":
        p.upload(d.path)
    d.fail = failure
    with pytest.raises(PrinterError, match="unknown"):
        if failure == "/printGcode":
            p.start(d.path, confirm=True)
        elif failure == "/uploadGcode":
            p.upload(d.path)
        else:
            p.light(True)
    assert sum(c[0] == failure for c in d.calls) == 1


def test_zero_code_is_not_confirmation(device, monkeypatch):
    monkeypatch.setattr("creator5.client.time.sleep", lambda delay: None)
    device.ignore = True
    with pytest.raises(PrinterError, match="unknown"):
        device.printer.light(True)
    assert sum(c[0] == "/control" for c in device.calls) == 1
