import json
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

import pytest

from creator5 import PrinterError
from creator5.calibration import SUITE
from creator5.cli import main
from creator5.onboarding import collect, humidity, onboard
from creator5.passport import HEADS, advice, folder, load, record
from creator5.server import execute, tools


def spool(h=2, material="PETG-CF"):
    return {
        "section": "materials",
        "head": h,
        "values": {
            "loaded": True,
            "type": material,
            "brand": "Example",
            "colour": "black",
            "diameter_mm": 1.75,
            "opened": "2026-03-15",
            "dried": None,
            "remaining_g": 500,
            "abrasive": True,
        },
    }


def result(section="temperature", head=2, material="PETG-CF", **values):
    return {
        "section": section,
        "head": head,
        "material": material,
        "evidence": "coupon B, clean",
        "values": values or {"nozzle_c": 242},
    }


def test_read_only_samples(device):
    cfg = device.config
    device.detail.update(
        model="Creator 5 Pro",
        firmwareVersion="test",
        camera=1,
        chamberTemp=24,
        platTemp=21,
        nozzleTemps=[22, 23, 22, 22],
        nozzleTargetTemps=[0] * 4,
        chamberFanSpeed=40,
        coolingFanSpeed=35,
        externalFanStatus="open",
        internalFanStatus="close",
        serialNumber=cfg.serial,
        cameraStreamUrl="private",
        name="private",
    )
    assert execute(cfg, "onboarding_status", {})["next"]["kind"] == "sample"
    device.detail.update(status="printing", chamberTemp=32, platTemp=60)
    with patch("creator5.onboarding.time.sleep") as wait:
        step = execute(cfg, "onboarding_next_step", {})["next"]
        assert 9 < wait.call_args.args[0] <= 10
    assert step["kind"] == "question" and "plate" in step["fields"]
    assert [call[0] for call in device.calls] == ["/detail"] * 2
    p = execute(cfg, "get_profile", {})
    assert p["hardware"]["firmware"]["source"] == "device"
    assert p["environment"]["chamber_idle_c"]["value"]["min"] == 24
    assert p["environment"]["chamber_printing_c"]["value"]["max"] == 32
    assert p["environment"]["chamber_printing_c"]["source"] == "inferred"
    assert p["telemetry"][1]["value"]["coolingFanSpeed"] == 35
    assert p["telemetry"][0]["value"]["nozzleTemps"] == [22, 23, 22, 22]
    assert not p["measurements"]
    for ext in ("json", "md"):
        file = folder(cfg) / ("profile." + ext)
        assert file.stat().st_mode & 0o777 == 0o600
        for secret in (cfg.serial, cfg.check_code, cfg.host, "private", "test.gcode"):
            assert secret not in file.read_text()
    assert load(replace(cfg, serial="other"))["telemetry"] == []


def test_cli_advice_offline(device, tmp_path, capsys):
    config = tmp_path / "cfg.json"
    config.write_text(json.dumps(asdict(device.config)))

    def cli(*args):
        assert main(["--config", str(config), *args]) == 0
        return json.loads(capsys.readouterr().out)

    for obs in (spool(), result(), result("cooling", fan_pct=0, bridge_fan_pct=50)):
        assert cli("onboard", "--record", json.dumps(obs))["recorded"] == obs["section"]
    assert cli("onboard", "--show")["version"] == 1
    r = cli("advise", "--material", "petg-cf", "--head", "2")
    assert r["tool"] == "T1" and r["cautions"]
    s = r["settings"]
    assert s["nozzle_c"]["value"] == 242 and s["nozzle_c"]["at"]
    assert s["nozzle_c"]["evidence"] == "coupon B, clean"
    assert s["fan_pct"]["value"] == 0 and s["bridge_fan_pct"]["value"] == 50
    assert s["flow_ratio"] == {"value": None, "source": "unknown", "test": "flow"}
    assert not device.calls
    assert cli("onboard", "--samples", "1")["samples"] == 1


@pytest.mark.parametrize(
    "change",
    [
        {"section": "nozzles", "head": 2, "values": {"size_mm": 0.6}},
        {"section": "hardware", "values": {"plate": "smooth"}},
        {"section": "hardware", "values": {"firmware": "updated"}},
        {"section": "materials", "head": 2, "values": {"loaded": False}},
        {"section": "materials", "head": 2, "values": {"colour": "blue"}},
    ],
)
def test_isolation(device, change):
    cfg = device.config
    record(cfg, spool())
    record(cfg, spool(1))
    record(cfg, result())

    def temp(head=2, material="PETG-CF"):
        return advice(load(cfg), head, material)["settings"]["nozzle_c"]["value"]

    assert temp() == 242 and temp(1) is None and temp(2, "PETG") is None
    record(cfg, change)
    assert temp() is None


@pytest.mark.parametrize(
    "invalid",
    [
        {"section": "hardware", "values": {"host": "private"}},
        {"section": "hardware", "values": {"plate": "fixture-code"}},
        {"section": "hardware", "values": {"model": "fixture-id"}},
        {
            "section": "history",
            "values": {
                "job": "test",
                "outcome": "ok",
                "settings": {},
                "defects": [],
                "photos": ["https://invalid/test.jpg"],
            },
        },
        {"section": "environment", "values": {"humidity_pct": 101}},
        {"section": "materials", "head": 3, "values": {"dried": "2026-02-31"}},
        {"section": "materials", "head": 3, "values": {"loaded": False, "brand": "X"}},
        {"section": "nozzles", "head": True, "values": {"size_mm": 0.4}},
        result(head=0),
        result(head=5),
        result(head=1),
        result(material="PLA"),
        result(nozzle_c=321),
        result(nozzle_c=float("nan")),
        result(nozzle_c=True),
        result("pressure", pressure_advance=0.05),
        result("temperature", fan_pct=12),
        {**result(), "evidence": ""},
        {**result(), "source": "device"},
    ],
)
def test_invalid_observations(device, invalid):
    cfg = device.config
    record(cfg, spool())
    before = load(cfg)
    with pytest.raises(PrinterError):
        execute(cfg, "record_observation", {"observation": invalid})
    assert load(cfg) == before and not device.calls


def test_full_flow(device):
    cfg = device.config
    device.detail.update(model="Creator 5 Pro", firmwareVersion="test")
    with patch("creator5.onboarding.time.sleep"):
        assert onboard(cfg, samples=2)["next"]["observation"]["section"] == "hardware"

    def save(obs):
        return execute(cfg, "record_observation", {"observation": obs})

    save(
        {
            "section": "hardware",
            "values": {
                "plate": "textured",
                "enclosure": "stock",
                "door": "open",
                "lid": "off",
                "camera": True,
            },
        }
    )
    for h in HEADS:
        save({"section": "nozzles", "head": int(h), "values": {"size_mm": 0.4, "metal": "steel"}})
        save(spool(int(h)))
    save(
        {
            "section": "environment",
            "values": {
                "room_c": 21,
                "humidity_pct": 45,
                "location": "bench",
                "draft": "low",
                "pla_ventilation": "open",
                "petg_enclosure": "open",
                "asa_enclosure": "closed",
            },
        }
    )
    scores = {
        "nozzle_c": 240,
        "bed_c": 75,
        "z_offset_mm": 0,
        "health_ok": True,
        "advance_mode": "pressure",
        "pressure_advance": 0.04,
        "flow_ratio": 1,
        "retraction_mm": 0.4,
        "retraction_mm_s": 30,
        "max_flow_mm3_s": 11,
        "fan_pct": 35,
        "bridge_fan_pct": 70,
        "prime_ok": True,
        "x_error_mm": 0.1,
        "y_error_mm": -0.1,
    }
    for test in SUITE:
        for h in range(1, 5):
            step = execute(cfg, "onboarding_next_step", {})["next"]
            assert step["head"] == h and step["test"] == test
            assert all(Path(path).exists() for path in step["job"]["models"])
            save(result(test, h, **{k: scores[k] for k in step["fields"]}))
    assert onboard(cfg)["complete"]
    save(result("health", health_ok=False))
    assert onboard(cfg)["next"]["kind"] == "inspect"
    save(result("health", health_ok=True))
    save({"section": "nozzles", "head": 1, "values": {"size_mm": 0.6}})
    settings = advice(load(cfg), 2, "PETG-CF")["settings"]
    assert settings["x_error_mm"]["value"] is None and settings["nozzle_c"]["value"] == 240
    assert {c[0] for c in device.calls} == {"/detail"}


def test_log_only_paths_and_lock(device):
    cfg = device.config
    entry = {
        "job": "test",
        "settings": {"head": 2, "layer": 0.2},
        "outcome": "failed",
        "defects": ["lift"],
        "photos": ["./missing.jpg"],
    }
    record(cfg, {"section": "history", "values": entry})
    assert load(cfg)["history"][0]["value"] == entry
    lock = folder(cfg) / ".writing"
    lock.touch()
    with pytest.raises(PrinterError, match="busy"):
        record(cfg, spool())
    lock.unlink()
    path = folder(cfg) / "profile.json"
    path.write_text('{"version":2}')
    with pytest.raises(PrinterError, match="unsupported"):
        record(cfg, spool())
    assert path.read_text() == '{"version":2}'


def test_humidity(device):
    cfg = replace(
        device.config,
        ha_url="https://ha.invalid",
        ha_token="local-token",
        ha_humidity_entity="sensor.workshop",
    )
    with patch("creator5.onboarding._request") as get:
        get.return_value = (
            b'{"entity_id":"sensor.workshop","state":"46","attributes":{"unit_of_measurement":"%"}}'
        )
        p = collect(cfg)
        assert p["environment"]["humidity_pct"]["value"] == 46
        get.assert_called_once_with("https://ha.invalid/api/states/sensor.workshop", cfg.ha_token)
        get.return_value = b'{"state":"unavailable"}'
        assert humidity(cfg) is None
        with pytest.raises(PrinterError):
            humidity(replace(cfg, ha_humidity_entity="../sensor"))
    assert cfg.ha_token not in json.dumps(p)


def test_local_mcp_permissions_and_pla(device):
    cfg = device.config
    hints = {t.name: t.annotations.readOnlyHint for t in tools(cfg)}
    assert hints["get_profile"] and not hints["record_observation"] and "start" not in hints
    record(cfg, spool(material="PLA"))
    with pytest.raises(PrinterError, match="PR-7"):
        record(cfg, result("volumetric", material="PLA", max_flow_mm3_s=13))
    with pytest.raises(PrinterError):
        execute(cfg, "record_observation", {"observation": spool(), "confirm": True})


def test_unknown_or_deferred_and_station_conflict(device):
    cfg = device.config
    record(cfg, spool())
    record(cfg, result())
    record(cfg, result("pressure", pressure_advance=None, advance_mode=None))
    r = onboard(cfg)
    assert not r["complete"] and {row["field"] for row in r["deferred"]} == {
        "pressure_advance",
        "advance_mode",
    }
    assert advice(load(cfg), 2, "PETG-CF")["unknown"]["pressure_advance"] == "pressure"
    record(cfg, result("pressure", pressure_advance=0.05, advance_mode="pressure"))
    assert not onboard(cfg)["deferred"]
    device.detail["matlStationInfo"]["slotInfos"] = [{"slotId": 2, "hasFilament": False}]
    collect(cfg)
    profile = execute(cfg, "get_profile", {})
    assert profile["current_settings"]["2"]["nozzle_c"]["value"] is None
    assert "current_settings" not in load(cfg)


def test_empty_slot_and_invalid_assembly(device):
    cfg = device.config
    record(cfg, spool())
    with pytest.raises(PrinterError):
        record(cfg, result("alignment", prime_ok=True))
    record(cfg, {"section": "materials", "head": 2, "values": {"loaded": False}})
    assert set(load(cfg)["materials"]["2"]) == {"loaded"}
    assert not device.calls


def test_stale_data_and_escaped_secret(device):
    cfg = replace(device.config, check_code='fixture"quoted')
    with pytest.raises(PrinterError):
        record(cfg, {"section": "hardware", "values": {"plate": cfg.check_code}})
    device.detail.update(chamberTemp=20, model=cfg.host)
    status = onboard(cfg)
    assert status["unobserved_chamber_states"] == ["printing"]
    assert cfg.host not in json.dumps(load(cfg))


def test_unavailable_pressure_requires_both(device):
    record(device.config, spool())
    with pytest.raises(PrinterError):
        record(device.config, result("pressure", pressure_advance=None, advance_mode="pressure"))
