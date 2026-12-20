"""Small calibration solids. Only a slicer can encode a parameter sweep."""

import math
import os
import struct
import tempfile
from itertools import product
from pathlib import Path

from .config import PrinterError

# Order is intentional. Check adhesion and extrusion before interpreting a sweep.
SUITE = {
    "first-layer": (
        (
            "Check adhesion on the fitted plate. Slice one 0.20 mm layer. Look for joined "
            "lines without gaps, ridges or scraping. Record the verified bed and Z settings."
        ),
        ("bed_c", "z_offset_mm"),
    ),
    "health": (
        (
            "Check extrusion and motion. Inspect the steps for skips, shifts and lifted edges. "
            "Measure the cooled 24 mm base on both axes. Investigate failures before continuing."
        ),
        ("health_ok",),
    ),
    "temperature": (
        (
            "Compare bonding, strings and bridge sag. Use a slicer temperature tower or set five "
            "6 mm bands above the 2 mm base within the spool range. Record the best bonded band."
        ),
        ("nozzle_c",),
    ),
    "pressure": (
        (
            "Compare corner bulges and gaps. Prefer a supported pressure advance pattern. "
            "Confirm firmware support and record the cleanest setting with its dialect."
        ),
        ("pressure_advance", "advance_mode"),
    ),
    "flow": (
        (
            "Compare top surfaces at different flow ratios. Use the slicer flow test or repeat "
            "this tile. Choose closed lines without ridges. Record the final multiplier."
        ),
        ("flow_ratio",),
    ),
    "retraction": (
        (
            "Compare strings between posts and restart gaps. Use the slicer retraction test "
            "or repeat at fixed speed. Record the shortest clean distance and tested speed."
        ),
        ("retraction_mm", "retraction_mm_s"),
    ),
    "volumetric": (
        (
            "Check sustained extrusion. Prefer a slicer volumetric sweep. Inspect long walls for "
            "thinning and weak bonds. Record a repeatable clean limit. Respect PR-7."
        ),
        ("max_flow_mm3_s",),
    ),
    "cooling": (
        (
            "Compare the 45 degree slope and 20 mm bridge at fixed speed. Record part and bridge "
            "fan percentages that prevent sag and curling while retaining layer strength."
        ),
        ("fan_pct", "bridge_fan_pct"),
    ),
    "alignment": (
        (
            "Import all four parts as one assembly with a prime tower. Compare each insert with "
            "its T0 frame. Record signed X/Y residuals and inspect every restart for gaps or ooze."
        ),
        ("x_error_mm", "y_error_mm", "prime_ok"),
    ),
}


def models(test):
    """Boxes in shared millimetre coordinates."""
    if test == "alignment":
        frames, inserts = [], []
        for x in (0, 40, 80):
            frames.extend([(x, y, 0, x + 32, y + 3, 1.2) for y in (0, 29)])
            frames.extend([(a, 3, 0, a + 3, 29, 1.2) for a in (x, x + 29)])
            inserts.append([(x + 6, 6, 0, x + 26, 26, 1.2)])
        return [frames, *inserts]
    if test == "temperature":
        boxes = [(0, 0, 0, 40, 18, 2), (4, 3, 2, 10, 15, 32), (30, 3, 2, 36, 15, 32)]
        boxes.extend((10, 3, z - 1, 30, 15, z) for z in range(8, 33, 6))
        return [boxes]
    if test == "cooling":
        return [
            [
                (0, 0, 0, 34, 14, 2),
                (2, 2, 2, 8, 12, 14),
                (28, 2, 2, 34, 12, 14),
                (8, 2, 12, 28, 12, 14),
            ]
        ]
    if test == "retraction":
        return [[(0, 0, 0, 44, 16, 2), (4, 5, 2, 10, 11, 26), (34, 5, 2, 40, 11, 26)]]
    if test == "health":
        return [[(i, i, i, 24 - i, 24 - i, i + 4) for i in (0, 4, 8)]]
    size = {
        "first-layer": (60, 60, 0.2),
        "pressure": (32, 32, 18),
        "flow": (30, 30, 2),
        "volumetric": (120, 16, 24),
    }
    return [[(0, 0, 0, *size[test])]]


def triangles(boxes, slope=False):
    """Mesh the union on a shared grid. Omit internal faces and avoid T junctions."""
    axes = [sorted({b[i] for b in boxes for i in (n, n + 3)}) for n in range(3)]
    cells = set()
    for box in boxes:
        spans = [range(axis.index(box[i]), axis.index(box[i + 3])) for i, axis in enumerate(axes)]
        cells.update(product(*spans))

    def point(index):
        x, y, z = (axis[i] for axis, i in zip(axes, index, strict=True))
        if slope and x == 34:
            x += max(0, z - 2)
        return x, y, z

    for cell in sorted(cells):
        for axis, direction in product(range(3), (-1, 1)):
            neighbour = list(cell)
            neighbour[axis] += direction
            if tuple(neighbour) in cells:
                continue
            corners = []
            for u, v in ((0, 0), (1, 0), (1, 1), (0, 1)):
                index = list(cell)
                index[axis] += int(direction == 1)
                index[(axis + 1) % 3] += u
                index[(axis + 2) % 3] += v
                corners.append(point(index))
            a, b, c, d = corners[::direction]
            yield a, b, c
            yield a, c, d


def generate(config, test):
    if test not in SUITE:
        raise PrinterError("Unknown calibration test.")
    folder = Path(config.state_dir).expanduser() / "calibration"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink():
        raise PrinterError("Use a private calibration directory.")
    paths = []
    for i, boxes in enumerate(models(test)):
        filename = f"{test}-T{i}.stl" if test == "alignment" else f"{test}.stl"
        path = folder / filename
        faces = list(triangles(boxes, test == "cooling"))
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as out:
            out.write(struct.pack("<80sI", b"Creator 5 Pro calibration mm", len(faces)))
            for a, b, c in faces:
                ux, uy, uz = (b[j] - a[j] for j in range(3))
                vx, vy, vz = (c[j] - a[j] for j in range(3))
                normal = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
                length = math.hypot(*normal)
                out.write(struct.pack("<12fH", *(v / length for v in normal), *a, *b, *c, 0))
        os.replace(out.name, path)
        paths.append(str(path))
    purpose, fields = SUITE[test]
    return {
        "test": test,
        "models": paths,
        "instructions": purpose,
        "record": fields,
        "safety": "Geometry only. Verify sweep, tools and warnings in preview. Run creator5 "
        "check on plain Flash Studio G-code. Each start needs human approval.",
    }
