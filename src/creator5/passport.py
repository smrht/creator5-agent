"""Private per-device observations. Only scored calibration results supply settings."""

import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from .calibration import SUITE
from .config import PrinterError


def number(low, high):
    return {"type": "number", "minimum": low, "maximum": high}


TEXT = {"type": "string", "minLength": 1, "maxLength": 256, "pattern": r"^\S[^\x00-\x1f]*$"}
BOOL = {"type": "boolean"}
DATE = {"type": ["string", "null"], "format": "date"}
PERCENT = number(0, 100)
MATERIAL = {**TEXT, "maxLength": 64, "pattern": r"^[A-Za-z0-9][A-Za-z0-9 .+/()_-]*$"}
FIELDS = {
    "hardware": {
        "model": TEXT,
        "firmware": TEXT,
        "plate": TEXT,
        "enclosure": TEXT,
        "door": TEXT,
        "lid": TEXT,
        "camera": BOOL,
    },
    "nozzles": {"size_mm": number(0.1, 2), "metal": TEXT},
    "environment": {
        "room_c": number(-40, 80),
        "humidity_pct": {**PERCENT, "type": ["number", "null"]},
        "location": TEXT,
        "draft": TEXT,
        "pla_ventilation": TEXT,
        "petg_enclosure": TEXT,
        "asa_enclosure": TEXT,
    },
    "materials": {
        "loaded": BOOL,
        "brand": TEXT,
        "type": MATERIAL,
        "colour": TEXT,
        "diameter_mm": number(1, 3),
        "opened": DATE,
        "dried": DATE,
        "remaining_g": {**number(0, 50000), "type": ["number", "null"]},
        "abrasive": BOOL,
    },
    "history": {
        "job": TEXT,
        "settings": {
            "type": "object",
            "maxProperties": 40,
            "propertyNames": TEXT,
            "additionalProperties": {"anyOf": [TEXT, BOOL, number(-1e6, 1e6)]},
        },
        "outcome": TEXT,
        "defects": {"type": "array", "items": TEXT, "maxItems": 32},
        "photos": {
            "type": "array",
            "maxItems": 16,
            "items": {**TEXT, "pattern": r"^[^\x00-\x1f:]+\.(?:jpeg|jpg|png|webp)$"},
        },
    },
}
RESULTS = {
    "nozzle_c": number(1, 320),
    "bed_c": number(0, 120),
    "flow_ratio": number(0.1, 2),
    "pressure_advance": number(0, 10),
    "advance_mode": {"enum": ["pressure", "linear"]},
    "retraction_mm": number(0, 20),
    "retraction_mm_s": number(0.1, 200),
    "max_flow_mm3_s": number(0.01, 200),
    "fan_pct": PERCENT,
    "bridge_fan_pct": PERCENT,
    "z_offset_mm": number(-5, 5),
    "x_error_mm": number(-10, 10),
    "y_error_mm": number(-10, 10),
    "prime_ok": BOOL,
    "health_ok": BOOL,
}
HEADS = ("1", "2", "3", "4")


def result_field(key):
    if key in {"prime_ok", "health_ok"}:
        return BOOL
    return {"anyOf": [RESULTS[key], {"type": "null"}]}


def schema(section):
    props = {"section": {"const": section}}
    fields = FIELDS.get(section)
    required = []
    if section in SUITE:
        fields = {k: result_field(k) for k in SUITE[section][1]}
        props.update(material=MATERIAL, evidence=TEXT)
    if section in SUITE or section in ("nozzles", "materials"):
        props["head"] = {"type": "integer", "minimum": 1, "maximum": 4}
    if section == "history":
        required = ["job", "settings", "outcome", "defects"]
    props["values"] = {
        "type": "object",
        "properties": fields,
        "additionalProperties": False,
        "minProperties": 1,
        "required": required,
    }
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


OBSERVATION = {"oneOf": [schema(s) for s in (*FIELDS, *SUITE)]}
VALIDATOR = Draft202012Validator(OBSERVATION, format_checker=FormatChecker())


def fact(value, source, **details):
    return {"value": value, "source": source, "at": datetime.now(UTC).isoformat(), **details}


def value(section, key):
    return section.get(key, {}).get("value")


def folder(cfg):
    if not cfg.serial:
        raise PrinterError("Configure the printer serial to select a passport.")
    key = hashlib.sha256(cfg.serial.encode()).hexdigest()[:24]
    return Path(cfg.state_dir).expanduser() / ("passport-" + key)


def blank():
    return {
        "version": 1,
        "hardware": {},
        "environment": {},
        "measurements": {},
        "materials": {h: {} for h in HEADS},
        "nozzles": {h: {} for h in HEADS},
        "telemetry": [],
        "history": [],
        "station": {},
    }


def load(cfg):
    path = folder(cfg) / "profile.json"
    if path.parent.is_symlink() or path.is_symlink():
        raise PrinterError("Use a private passport directory.")
    if not path.exists():
        return blank()
    try:
        p = json.loads(path.read_bytes())
        if (
            not isinstance(p, dict)
            or p.get("version") != 1
            or any(type(p.get(k)) is not type(v) for k, v in blank().items())
        ):
            raise ValueError
        return p
    except (ValueError, OSError, RecursionError):
        raise PrinterError(
            "Unreadable or unsupported passport. Preserve it for recovery."
        ) from None


def markdown(p):
    lines = ["# Printer passport", "", f"Format {p['version']} · UTC", ""]

    def show(items, prefix=""):
        for key, item in items.items():
            name = prefix + key
            if "source" not in item:
                show(item, name + " / ")
                continue
            details = json.dumps(item["value"], ensure_ascii=False)
            if "evidence" in item:
                details += " — " + item["evidence"]
            # Indented literals keep filenames, notes and device labels inert.
            lines.append(f"    {name} = {details} ({item['source']}, {item['at']})")

    for group in (
        "hardware",
        "nozzles",
        "environment",
        "station",
        "materials",
        "measurements",
        "history",
        "telemetry",
    ):
        lines.extend(["", "## " + group.capitalize(), ""])
        entries = p[group]
        if isinstance(entries, list):
            entries = {str(i): row for i, row in enumerate(entries, 1)}
        show(entries)
    return "\n".join(lines) + "\n"


@contextmanager
def edit(cfg):
    root = folder(cfg)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink():
        raise PrinterError("Use a private passport directory.")
    lock = root / ".writing"
    try:
        lock.touch(exist_ok=False, mode=0o600)
    except FileExistsError:
        raise PrinterError("Passport busy. Check for an interrupted local writer.") from None
    try:
        p = load(cfg)
        yield p
        for filename, content in (
            ("profile.json", json.dumps(p, indent=2, allow_nan=False)),
            ("profile.md", markdown(p)),
        ):
            with tempfile.NamedTemporaryFile(
                dir=root, delete=False, mode="w", encoding="utf-8"
            ) as f:
                f.write(content)
            os.replace(f.name, root / filename)
    finally:
        lock.unlink()


def context(p, head, material, *, alignment=False):
    slot = p["materials"][head]
    # Do not transfer a result across spools, nozzle changes, plates or firmware.
    keys = {k: value(p["hardware"], k) for k in ("model", "firmware", "plate")}
    keys.update({k: value(p["nozzles"][head], k) for k in FIELDS["nozzles"]})
    keys.update(
        {k: value(slot, k) for k in ("brand", "colour", "diameter_mm", "abrasive", "opened")}
    )
    if alignment:
        keys["assembly"] = [
            [value(p["nozzles"][h], k) for k in FIELDS["nozzles"]]
            + [value(p["materials"][h], k) for k in ("type", "brand", "colour", "loaded")]
            for h in HEADS
        ]
    return f"T{int(head) - 1} / {material} / " + json.dumps(keys, ensure_ascii=False)


def private_value(cfg, data):
    """Check decoded strings too, including credentials with JSON escapes."""
    if isinstance(data, dict):
        return any(private_value(cfg, k) or private_value(cfg, v) for k, v in data.items())
    if isinstance(data, list):
        return any(private_value(cfg, v) for v in data)
    if not isinstance(data, str):
        return False
    return cfg.redact(data) != data or bool(cfg.host and cfg.host in data)


def record(cfg, obs):
    try:
        raw = json.dumps(obs, ensure_ascii=False, allow_nan=False)
        valid = len(raw) <= 16000 and VALIDATOR.is_valid(obs) and not private_value(cfg, obs)
    except (TypeError, ValueError, RecursionError, OverflowError):
        valid = False
    if not valid or ("head" in obs and type(obs["head"]) is not int):
        raise PrinterError("Invalid observation. Check section, fields, units and evidence.")
    section, values = obs["section"], obs["values"]
    h = str(obs.get("head", ""))
    with edit(cfg) as p:
        if section == "history":
            p["history"].append(fact(values, "human"))
        elif section in SUITE:
            material = obs["material"].strip().upper()
            slot = p["materials"][h]
            if value(slot, "type") != material or not value(slot, "loaded"):
                raise PrinterError("Confirm the loaded material for this head first.")
            if section == "alignment" and h == "1" and set(values) != {"prime_ok"}:
                raise PrinterError("Head 1 is the reference. Record only its priming.")
            if "PLA" in material and (values.get("max_flow_mm3_s") or 0) > 12.5:
                raise PrinterError("PR-7 blocks this PLA flow. Repeat below the gate.")
            if section == "alignment" and any(
                not value(s, "loaded") or value(s, "type") != material
                for s in p["materials"].values()
            ):
                raise PrinterError("Confirm all four matching spools before scoring alignment.")
            if section == "pressure" and (
                len(values) != 2
                or (values["advance_mode"] is None) != (values["pressure_advance"] is None)
            ):
                raise PrinterError("Record the advance mode and value together.")
            key = context(p, h, material, alignment=section == "alignment")
            readings = p["measurements"].setdefault(key, {})
            for k, v in values.items():
                readings[k] = fact(
                    v,
                    "calibration" if v is not None else "human",
                    test=section,
                    evidence=obs["evidence"],
                )
        else:
            target = p[section][h] if h else p[section]
            if section == "materials":
                if values.get("loaded") is False and len(values) > 1:
                    raise PrinterError("Record an empty slot with loaded=false alone.")
                if "type" in values:
                    values = {**values, "type": values["type"].strip().upper()}
                if values.get("loaded") is False or any(
                    k in target and k in values and value(target, k) != values[k]
                    for k in ("type", "brand", "colour")
                ):
                    target.clear()
            for k, v in values.items():
                target[k] = fact(v, "human")
    return {"recorded": section}


def advice(p, head, material):
    if (
        type(head) is not int
        or str(head) not in HEADS
        or not re.fullmatch(MATERIAL["pattern"], material)
    ):
        raise PrinterError("Use a material label and head 1 to 4.")
    h = str(head)
    material = material.strip().upper()
    slot = p["materials"][h]
    detected = value(p["station"], h) or {}
    matched = (
        value(slot, "loaded")
        and value(slot, "type") == material
        and detected.get("hasFilament") is not False
    )
    measured = {}
    if matched:
        for alignment in (False, True):
            key = context(p, h, material, alignment=alignment)
            measured.update(p["measurements"].get(key, {}))
    settings = {}
    for test, (_, keys) in SUITE.items():
        for key in keys:
            if head == 1 and key in ("x_error_mm", "y_error_mm"):
                continue
            settings[key] = measured.get(key, {"value": None, "source": "unknown", "test": test})
    cautions = []
    if not matched:
        cautions.append("Confirm this material in the slot. No matching active spool.")
    if value(slot, "remaining_g") in (None, 0):
        cautions.append("Weigh the spool and compare with the sliced job including purge.")
    if value(slot, "diameter_mm") not in (None, 1.75):
        cautions.append("Stop. The preflight parser assumes 1.75 mm filament.")
    if "CF" in material or value(slot, "abrasive"):
        cautions.append(
            "Verify nozzle wear resistance, bore and feed path for this abrasive spool."
        )
    if "PLA" in material:
        cautions.append("Ventilate before starting. Check door and lid requirements. Observe PR-7.")
    if "ASA" in material:
        cautions.append("Confirm enclosure and safe exhaust before starting.")
    if "PETG" in material:
        cautions.append("Check dryness and enclosure conditions against the spool instructions.")
    if any(value(measured, k) is False for k in ("health_ok", "prime_ok")):
        cautions.append("Failed test. Inspect and repeat before printing.")
    return {
        "head": head,
        "tool": f"T{head - 1}",
        "material": material,
        "settings": settings,
        "unknown": {k: r["test"] for k, r in settings.items() if r["value"] is None},
        "cautions": cautions,
        "nozzle": p["nozzles"][h],
        "slot": slot,
        "hardware": p["hardware"],
        "environment": p["environment"],
    }
