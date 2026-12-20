"""Resumable onboarding. Device interaction is limited to the status endpoint."""

import json
import math
import re
import time
from datetime import UTC, datetime

from .backends import _request
from .calibration import SUITE, generate
from .client import IDLE, Printer
from .config import PrinterError
from .passport import (
    FIELDS,
    HEADS,
    advice,
    edit,
    fact,
    folder,
    load,
    private_value,
    result_field,
    value,
)

NUMERIC = (
    "platTemp",
    "platTargetTemp",
    "chamberTemp",
    "chamberTargetTemp",
    "coolingFanSpeed",
    "chamberFanSpeed",
    "leftTemp",
    "leftTargetTemp",
    "rightTemp",
    "rightTargetTemp",
)
ARRAYS = ("nozzleTemps", "nozzleTargetTemps")
LABELS = ("status", "doorStatus", "internalFanStatus", "externalFanStatus")


def humidity(cfg):
    entity = cfg.ha_humidity_entity
    if not entity:
        return None
    if not cfg.ha_token or not cfg.ha_url or not re.fullmatch(r"sensor\.[a-z0-9_]+", entity):
        raise PrinterError("Configure a Home Assistant humidity sensor, base URL and token.")
    try:
        data = json.loads(_request(cfg.ha_url.rstrip("/") + "/api/states/" + entity, cfg.ha_token))
        if data["entity_id"] == entity and data["attributes"]["unit_of_measurement"] == "%":
            reading = float(data["state"])
            if 0 <= reading <= 100:
                return reading
    except (ValueError, TypeError, KeyError, PrinterError):
        pass
    return None


def collect(cfg):
    status = Printer(cfg).status()
    if private_value(cfg, status.get("slots", [])):
        status["slots"] = []

    def numeric(v):
        return type(v) in (float, int) and math.isfinite(v)

    sample = {k: status[k] for k in NUMERIC if numeric(status.get(k))}
    for k in ARRAYS:
        v = status.get(k)
        if isinstance(v, list) and len(v) == 4 and all(map(numeric, v)):
            sample[k] = v
    for k in LABELS:
        v = status.get(k)
        if isinstance(v, str) and re.fullmatch(r"[a-zA-Z _0-9-]{1,32}", v):
            sample[k] = v
    rh = humidity(cfg)
    with edit(cfg) as p:
        p["telemetry"] = (p["telemetry"] + [fact(sample, "device")])[-120:]
        for field, key in (
            ("model", "model"),
            ("firmwareVersion", "firmware"),
            ("nozzleModel", "reported_nozzle"),
            ("nozzleCnt", "nozzle_count"),
            ("camera", "camera_flag"),
        ):
            v = status.get(field)
            if private_value(cfg, v):
                continue
            if type(v) in (bool, int) or (isinstance(v, str) and v.isprintable() and len(v) <= 80):
                p["hardware"][key] = fact(v, "device")
        p["station"] = {
            str(s["slotId"]): fact(s, "device")
            for s in status["slots"]
            if type(s["slotId"]) is int and str(s["slotId"]) in HEADS
        }
        for phase, states in (("idle", IDLE), ("printing", {"printing"})):
            temps = [
                r["value"]["chamberTemp"]
                for r in p["telemetry"]
                if r["value"].get("status", "").lower() in states and "chamberTemp" in r["value"]
            ]
            if temps and sample.get("status", "").lower() in states and "chamberTemp" in sample:
                p["environment"]["chamber_" + phase + "_c"] = fact(
                    {"min": min(temps), "max": max(temps), "samples": len(temps)},
                    "inferred",
                    evidence="Range from /detail history in this state",
                )
        if rh is not None:
            p["environment"]["humidity_pct"] = fact(rh, "device", evidence="Home Assistant")
    return p


def question(section, target, prompt, head=None):
    missing = [k for k in FIELDS[section] if k not in target]
    if not missing:
        return None
    example = {"section": section}
    if head:
        example["head"] = int(head)
    return {
        "kind": "question",
        "question": prompt,
        "observation": example,
        "fields": {k: FIELDS[section][k] for k in missing},
    }


def steps(p):
    if len(p["telemetry"]) < 2:
        yield {"kind": "sample", "instructions": "Read /detail twice at least 10 seconds apart."}
    yield question(
        "hardware",
        p["hardware"],
        "Which plate and enclosure are fitted? How do you use the door and lid? "
        "Is the chamber camera usable? Confirm any missing device information.",
    )
    for h in HEADS:
        yield question(
            "nozzles", p["nozzles"][h], f"Which nozzle size and metal are on head {h}?", h
        )
    yield question(
        "environment",
        p["environment"],
        "Where is the printer? Describe drafts, room readings and how you ventilate "
        "PLA and manage the enclosure for PETG and ASA.",
    )
    loaded = []
    for h, slot in p["materials"].items():
        detected = value(p["station"], h) or {}
        if (
            value(slot, "loaded") is not None
            and detected.get("hasFilament") is not None
            and (value(slot, "loaded") != detected["hasFilament"])
        ):
            yield {
                "kind": "question",
                "question": f"Head {h} presence differs. Check the spool and sensor.",
                "observation": {"section": "materials", "head": int(h)},
                "fields": {"loaded": {"type": "boolean"}},
            }
        if value(slot, "loaded") is False:
            continue
        step = question(
            "materials",
            slot,
            f"What is in slot {h}? For an empty slot send only loaded=false. "
            "Check the actual spool, including remaining weight.",
            h,
        )
        if step:
            yield {**step, "device_hint": detected}
        else:
            loaded.append((int(h), value(slot, "type")))
    if not loaded:
        yield {"kind": "waiting", "instructions": "Confirm a loaded spool before calibration."}
        return
    reports = [advice(p, head, material) for head, material in loaded]
    for test in SUITE:
        if test == "alignment" and (len(loaded) != 4 or len({m for _, m in loaded}) != 1):
            yield {
                "kind": "waiting",
                "test": test,
                "instructions": "Four compatible spools of the "
                "same type are required for the alignment job. Leave alignment unknown.",
            }
            continue
        for report in reports:
            head, material = report["head"], report["material"]
            settings = report["settings"]
            missing = [
                k for k, r in settings.items() if r["test"] == test and r["source"] == "unknown"
            ]
            if test in ("health", "alignment") and any(
                r["test"] == test and r["value"] is False for r in settings.values()
            ):
                yield {
                    "kind": "inspect",
                    "test": test,
                    "head": head,
                    "instructions": "Failed test. Inspect before repeating. Record a new result.",
                }
            if missing:
                yield {
                    "kind": "calibration",
                    "test": test,
                    "head": head,
                    "material": material,
                    "observation": {"section": test, "head": head, "material": material},
                    "fields": {k: result_field(k) for k in missing},
                    "instructions": SUITE[test][0]
                    + " Supply values and evidence from a real test. For unavailable settings "
                    "record null with the reason. Never invent a pass.",
                    "cautions": report["cautions"],
                }


def onboard(cfg, *, prepare=False, samples=1):
    p = load(cfg)
    for i in range(samples):
        if p["telemetry"]:
            elapsed = (
                datetime.now(UTC) - datetime.fromisoformat(p["telemetry"][-1]["at"])
            ).total_seconds()
            if 0 <= elapsed < 10:
                if not i:
                    continue
                time.sleep(10 - elapsed)
        p = collect(cfg)
    pending = [s for s in steps(p) if s]
    step = pending[0] if pending else None
    if prepare and step and step["kind"] == "calibration":
        step["job"] = generate(cfg, step["test"])
    deferred = [
        {"head": int(h), "field": k, "test": r["test"], "reason": r["evidence"]}
        for h, slot in p["materials"].items()
        if value(slot, "loaded") and value(slot, "type")
        for k, r in advice(p, int(h), value(slot, "type"))["settings"].items()
        if r["source"] == "human" and r["value"] is None
    ]
    result = {
        "complete": not pending and not deferred,
        "deferred": deferred,
        "pending": len(pending),
        "next": step,
        "samples": len(p["telemetry"]),
        "unobserved_chamber_states": [
            phase
            for phase in ("idle", "printing")
            if "chamber_" + phase + "_c" not in p["environment"]
        ],
        "profile": str(folder(cfg) / "profile.md"),
    }
    if (
        cfg.ha_humidity_entity
        and p["environment"].get("humidity_pct", {}).get("source") != "device"
    ):
        result["humidity_warning"] = "No valid Home Assistant reading. Ask for humidity."
    return result
