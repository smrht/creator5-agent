import json
import struct
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
from conftest import GCODE

from creator5 import PrinterError, check
from creator5.calibration import SUITE, generate
from creator5.cli import main


def mesh(path):
    raw = Path(path).read_bytes()
    count = struct.unpack_from("<I", raw, 80)[0]
    assert len(raw) == 84 + 50 * count
    records = np.array(list(struct.iter_unpack("<12fH", raw[84:])))
    faces = records[:, 3:12].reshape(-1, 3, 3)
    normals = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
    assert np.allclose(normals / np.linalg.norm(normals, axis=1)[:, None], records[:, :3])
    assert np.linalg.det(faces).sum() > 0
    edges = Counter(
        (tuple(a), tuple(b))
        for tri in faces
        for a, b in zip(tri, np.roll(tri, 1, axis=0), strict=True)
    )
    assert all(n == 1 and edges[b, a] == 1 for (a, b), n in edges.items())
    points = faces.reshape(-1, 3)
    assert points.min(axis=0)[2] == 0 and points.max(axis=0)[2] < 50
    return points


@pytest.mark.parametrize("test", SUITE)
def test_models(test, device, capsys):
    assert main(["calibrate", test]) == 0
    job = json.loads(capsys.readouterr().out)
    assert job["instructions"] and job["record"] and job["safety"]
    parts = [mesh(path) for path in job["models"]]
    total = np.vstack(parts)
    assert all(np.ptp(total, axis=0)[:2] <= 236)
    assert len(parts) == (4 if test == "alignment" else 1)
    if test == "alignment":
        for i, insert in enumerate(parts[1:]):
            assert np.allclose(insert.min(axis=0), [40 * i + 6, 6, 0])
            assert np.allclose(insert.max(axis=0), [40 * i + 26, 26, 1.2])
            frame = parts[0][(parts[0][:, 0] >= 40 * i) & (parts[0][:, 0] <= 40 * i + 32)]
            assert set(frame[:, 0] - 40 * i) == {0, 3, 29, 32}
            assert set(frame[:, 1]) == {0, 3, 29, 32}
    assert device.calls == []


def test_output_paths(device, tmp_path):
    with pytest.raises(PrinterError):
        generate(device.config, "../health")
    root = Path(device.config.state_dir)
    root.mkdir()
    (root / "calibration").symlink_to(tmp_path)
    with pytest.raises(PrinterError):
        generate(device.config, "health")


@pytest.mark.parametrize(
    "line",
    [
        b"SET_VELOCITY_LIMIT ACCEL=10001",
        b"SET_VELOCITY_LIMIT ACCEL=0",
        b"SET_PRESSURE_ADVANCE ADVANCE=0.035 G1 X1",
        b"SET_PRESSURE_ADVANCE ADVANCE=nan",
        b"SET_VELOCITY_LIMIT VELOCITY=100",
    ],
)
def test_unknown_macros_block(line):
    with pytest.raises(PrinterError):
        check(GCODE + line + b"\n")


def test_flash_studio_commands_preserve_gate():
    extra = b"SET_PRESSURE_ADVANCE ADVANCE=0.035; Override pressure advance value\nSET_VELOCITY_LIMIT ACCEL=10000\n"
    report = check(GCODE + extra)
    assert report["warnings"] == [] and report["margin_mm"] == 20
    dangerous = check(GCODE + extra + b"G1 X2 F6000 E4\n")
    assert {w.split()[0] for w in dangerous["warnings"]} == {"PR-3", "PR-7"}
