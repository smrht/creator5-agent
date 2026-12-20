import json
from dataclasses import replace

import pytest
from conftest import picture

from creator5 import Printer, PrinterError
from creator5.backends import notify, obico
from creator5.watch import Monitor, grayscale, visual_scores


@pytest.mark.parametrize(
    ("before", "after", "signal"),
    [
        ("left", "right", "detached"),
        ("blank", "strands", "spaghetti"),
        ("blank", "blob", "nozzle_blob"),
    ],
)
def test_synthetic_failures(device, before, after, signal):
    d = device
    d.detail["status"] = "printing"
    alerts = []
    m = Monitor(d.printer, sink=alerts.append)
    d.frame = picture(before)
    m.poll()
    d.frame = picture(after)
    for _ in range(2):
        assert m.poll()[signal] >= 0.75
    assert alerts == []
    m.poll()
    m.poll()
    assert len(alerts) == 1 and signal in alerts[0]["signals"]
    assert all(c[0] == "/detail" for c in d.calls)
    d.detail["status"] = "paused"
    assert m.poll() == {}
    d.detail["status"] = "printing"
    assert signal not in m.poll()


def test_exposure():
    base = grayscale(picture("left"))
    assert not any(visual_scores(base, base + 60).values())


def test_stall_and_camera_loss(device):
    d = device
    d.detail["status"] = "printing"
    now = [0]
    alerts = []
    m = Monitor(d.printer, sink=alerts.append, clock=lambda: now[0])
    m.poll()
    now[0] = 599
    assert m.poll()["stall"] < 1 and not alerts
    now[0] = 601
    d.frame = b""
    assert m.poll()["stall"] == 1
    assert set(alerts[0]["signals"]) == {"stall", "camera_unavailable"}
    d.detail["printLayer"] += 1
    assert m.poll()["stall"] == 0
    d.detail.update(printLayer=None, printProgress=None)
    now[0] = 1500
    assert m.poll()["stall"] == 0
    assert all(c[0] == "/detail" for c in d.calls)


def test_model_contract_and_privacy(device):
    d = device
    cfg = replace(d.config, obico_port=d.config.api_port)
    d.boxes = [["failure", 0.97, [1, 2, 3, 4]]]
    assert obico(cfg, d.frame) == 0.97 and d.received == d.frame
    d.boxes = [["failure", 2, []]]
    with pytest.raises(PrinterError):
        obico(cfg, d.frame)


@pytest.mark.parametrize(("opt_in", "fail"), [(False, False), (True, False), (True, True)])
def test_pause_only_with_three_model_hits(device, opt_in, fail):
    d = device
    d.detail["status"] = "printing"
    d.boxes = [["failure", 0.95, [1, 2, 3, 4]]]
    if fail:
        d.fail = "/control"
    alerts = []
    m = Monitor(
        Printer(replace(d.config, obico_port=d.config.api_port, auto_pause=opt_in)),
        sink=alerts.append,
    )
    m.poll()
    m.poll()
    d.detail["printFileName"] = "different.gcode"
    m.poll()
    m.poll()
    assert not alerts
    for _ in range(4):
        m.poll()
    assert sum(c[0] == "/control" for c in d.calls) == int(opt_in)
    assert alerts[0]["action"] == (
        "pause_unconfirmed" if fail else "pause_confirmed" if opt_in else "notify"
    )


def test_stale_job_cannot_pause(device):
    device.detail["status"] = "printing"
    with pytest.raises(PrinterError):
        device.printer.control("pause", confirm=True, expected_job="other.gcode")
    assert len(device.calls) == 1


def test_delivery(device, capsys):
    url = f"http://127.0.0.1:{device.config.api_port}"
    cfg = replace(device.config, webhook_url=url + "/hook", ha_url=url, ha_token="fixture-token")
    event = {"event": "inspect_print", "action": "notify"}
    notify(cfg, event)
    hook, ha = device.calls
    assert hook[1] == event and not hook[2].get("Authorization")
    assert ha[0] == "/api/services/persistent_notification/create"
    assert ha[2]["Authorization"] == "Bearer fixture-token"
    assert json.loads(ha[1]["message"]) == event
    assert json.loads(capsys.readouterr().out) == event


def test_unavailable_service_redacted(device, capsys):
    notify(replace(device.config, webhook_url="bad://private-path"), {"event": "test"})
    out = capsys.readouterr().out
    assert "delivery_failed" in out and "private-path" not in out


def test_no_repeat_on_offline_and_no_stale_streak(device):
    d = device
    d.detail["status"] = "printing"
    alerts = []
    monitor = Monitor(d.printer, sink=alerts.append)
    d.fail = "/detail"
    monitor.poll()
    monitor.poll()
    assert alerts == [{"event": "status_unavailable"}]
    d.fail = ""
    monitor.poll()
    for kind in ("blob", "strands", "blob", "strands", "blob"):
        d.frame = picture(kind)
        monitor.poll()
    assert len(alerts) == 1
