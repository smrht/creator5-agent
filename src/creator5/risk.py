"""Preflight plain Flash Studio G-code before any network access."""

import hashlib
import io
import json
import math
import re
from pathlib import Path

from .config import PrinterError
from .motion import AREA, LAYER, MIN_MARGIN, Bounds, Motion

HAZARD = re.compile(
    r"\b(?:warn(?:ing)?s?|waarschuwing(?:en)?|let op|caution|alert|danger|error|fatal|"
    r"unstable|instability|floating|empty layers?|collisions?|clash|tipping|tip over|"
    r"out of (?:bounds|range|plate|bed|printable area)|outside|unsupported|non.manifold|"
    r"cantilever|overhangs? detected|no contact|risk|too tall|exceeds?.{0,30}(?:height|volume)|"
    r"onstabiel|zwevend\w*|lege la(?:ag|gen)|buiten (?:de |het )?(?:plaat|bed|bouwvolume)|"
    r"kantel\w*|botsing|risico)\b|⚠|警告|悬空|空层|不稳定",
    re.IGNORECASE,
)


MODEL = {
    "Inner wall",
    "Outer wall",
    "Bottom surface",
    "Gap infill",
    "Internal solid infill",
    "Sparse infill",
}


def check(data: bytes):
    """Report overridable warnings separately from unverifiable input."""
    try:
        report = _scan(io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig"))
    except (ValueError, ArithmeticError):
        raise PrinterError(
            "Unverifiable G-code. Re-slice with relative extrusion and layer metadata."
        ) from None
    return {**report, "sha256": hashlib.sha256(data).hexdigest()}


def _result_warning(value):
    """Scan every plate, including successful slices with nonempty warnings."""
    warned = False
    if isinstance(value, list):
        for item in value:
            warned |= _result_warning(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key.lower() == "return_code" and item not in (0, "0"):
                raise PrinterError("Flash Studio reported a failed slice.")
            if item in (None, False, "", "0", [], {}) or (
                isinstance(item, str) and item.strip().lower() in {"", "ok", "success", "success."}
            ):
                continue
            warned |= bool(
                re.search("warn|error|message|alert|danger|risk|caution", key, re.IGNORECASE)
            )
            warned |= _result_warning(item)
    elif isinstance(value, str):
        warned = bool(HAZARD.search(value.replace("_", " ")))
    return warned


def check_file(path):
    """Read once, so upload and validation use identical bytes."""
    path = Path(path)
    sidecar = path.with_name(path.name + ".result.json")
    try:
        data = path.read_bytes()
        report = check(data)
        if sidecar.is_symlink():
            raise ValueError
        if sidecar.exists():
            raw = sidecar.read_bytes()
            payload = json.loads(raw)
            if not isinstance(payload, dict) or not payload:
                raise ValueError
            report["result_sha256"] = hashlib.sha256(raw).hexdigest()
            if _result_warning(payload):
                report["warnings"].append("PR-2 Inspect warnings in the Flash Studio result file.")
        return data, report
    except (OSError, ValueError, RecursionError):
        raise PrinterError("Cannot verify the local G-code or slicer result file.") from None


def _scan(lines):
    motion = Motion()
    foot = Bounds()
    layers = 0
    declared = height = first = None
    kind = ""
    filament = 0
    pla = material = tower = False
    tower_slots = set()
    model_slots = set()
    primed = True
    switches = 0
    expected_slots = expected_changes = None
    tower_enabled = None
    block_started = block_ended = False
    heated = set()
    warnings = []
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        comment = line.partition(";")[2].strip()
        if HAZARD.search(comment.replace("_", " ").replace("-", " ")):
            warnings.append(f"PR-2 Slicer warning at line {number}. Inspect the source.")
        if block_ended and line and not line.startswith(";"):
            raise ValueError
        if line == "; EXECUTABLE_BLOCK_START":
            if block_started or motion.started:
                raise ValueError
            block_started = True
        elif line == "; EXECUTABLE_BLOCK_END":
            if not block_started or block_ended:
                raise ValueError
            block_ended = True
        elif line.startswith("; filament:"):
            expected_slots = sorted(int(slot) for slot in line.split(":")[1].split(","))
        elif line.startswith("; total filament change ="):
            expected_changes = int(line.split("=")[1])
        elif line.startswith("; enable_prime_tower ="):
            tower_enabled = line.split("=")[1].strip() == "1"
        elif line.startswith("; filament_diameter ="):
            if any(float(v) != 1.75 for v in line.split("=")[1].split(",")):
                raise ValueError
        elif line.startswith("; printer_model ="):
            if line.split("=")[1].strip().lower() != "flashforge creator 5 pro":
                raise ValueError
        elif line.startswith("; layer_height ="):
            if height is not None:
                raise ValueError
            height = float(line.split("=", 1)[1])
        elif line.startswith("; total layer number:"):
            if declared is not None:
                raise ValueError
            declared = int(line.split(":", 1)[1])
        elif re.match(
            r"^;\s*(filament_type\s*=|filament_settings_id\s*=|<filament\s)", line, re.IGNORECASE
        ):
            material |= bool(
                re.search(r"\b(PLA|PETG|ABS|ASA|TPU|PC|PVA|PA|PET)\b", line, re.IGNORECASE)
            )
            pla |= bool(re.search(r"\bPLA\b", line, re.IGNORECASE))
        elif LAYER.fullmatch(line):
            layers += 1
            kind = ""
        elif line.startswith(";HEIGHT:") and layers == 1:
            first = float(line[8:])
        elif line.startswith(";TYPE:"):
            kind = line[6:].strip()
        elif line == "; WIPE_TOWER_START":
            if tower or not layers:
                raise ValueError
            tower = True
        elif line == "; WIPE_TOWER_END":
            if not tower:
                raise ValueError
            tower = False
        prior = motion.tool
        motion.read(line)
        if match := re.fullmatch(
            r"M109\s+S(\d+)(?:\s+T([0-3]))?", line.partition(";")[0].strip(), re.IGNORECASE
        ):
            slot = int(match[2]) + 1 if match[2] else motion.tool
            if slot != motion.tool or not 0 < int(match[1]) <= 320:
                raise ValueError
            heated.add(slot)
        if prior and prior != motion.tool:
            if not tower:
                raise ValueError
            primed = False
            heated.discard(motion.tool)
            switches += 1
        if not motion.segment:
            continue
        if block_started and motion.tool not in heated:
            raise ValueError
        if kind == "Prime tower" and tower:
            tower_slots.add(motion.tool)
            primed = True
        if kind in MODEL:
            if not primed:
                raise ValueError
            model_slots.add(motion.tool)
            if layers == 1:
                x, y, u, v, e = motion.segment
                foot.add(x, y)
                foot.add(u, v)
                filament += e
    if block_started != block_ended or (
        expected_slots is not None and expected_slots != sorted(motion.slots)
    ):
        raise ValueError
    if expected_changes is not None and expected_changes != switches:
        raise ValueError
    if tower or (
        len(motion.slots) > 1
        and (
            tower_enabled is False
            or not switches
            or tower_slots != motion.slots
            or model_slots != motion.slots
        )
    ):
        raise PrinterError("Incomplete multi-tool priming or model paths.")
    if (
        not layers
        or (declared is not None and declared != layers)
        or not height
        or not 0 < height <= 1
        or not first
        or not 0 < first <= 1
    ):
        raise ValueError
    width, depth = foot.xmax - foot.xmin, foot.ymax - foot.ymin
    z = first + (layers - 1) * height
    margin = min(motion.margins())
    if not (width > 0 and depth > 0 and 0 < z <= 256 and margin >= 0 and 0 < filament < math.inf):
        raise ValueError
    if (pla or not material) and motion.unknown_flow:
        raise PrinterError("Cannot verify flow. Check feed rate and start position.")
    if z >= 50 and (z >= 4 * min(width, depth) or filament * AREA / first < 0.15 * width * depth):
        warnings.append("PR-1 Tall part with a narrow or sparse base.")
    if margin < MIN_MARGIN:
        warnings.append(f"PR-3 Bed margin {margin:.3f} mm is below {MIN_MARGIN} mm.")
    if (pla or not material) and motion.max_flow > 12.5:
        warnings.append(f"PR-7 PLA or unknown material above 12.5 mm³/s ({motion.max_flow:.3f}).")
    return {
        "warnings": warnings,
        "slots": sorted(motion.slots),
        "layers": layers,
        "margin_mm": margin,
        "max_flow_mm3_s": None if motion.unknown_flow else motion.max_flow,
        "pla": pla,
    }
