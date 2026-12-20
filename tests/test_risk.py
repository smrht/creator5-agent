import pytest
from conftest import GCODE

from creator5 import PrinterError, check


def warnings(raw):
    return {msg.split()[0] for msg in check(raw)["warnings"]}


def test_purge_and_real_path():
    assert check(GCODE)["margin_mm"] == 20
    assert not warnings(GCODE)
    assert warnings(GCODE + b"G0 X9 Y20\nG1 X30 E.1\n") == {"PR-3"}
    assert not warnings(GCODE + b"G0 X9 Y20\nG1 X30 E-1\n")
    assert warnings(GCODE + b"G0 X10 Y15\nG3 X30 Y15 R10 E.2\n") == {"PR-3"}
    assert warnings(GCODE + b"G0 X15 Y25\nG2 I0 J-10 E1\n") == {"PR-3"}
    assert warnings(GCODE + b"G0 X9 Y30\nG92 X100\nG1 X110 E.2\n") == {"PR-3"}


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"\xff",
        GCODE.replace(b"M83", b"M82"),
        GCODE.replace(b"M83", b""),
        GCODE.replace(b"T0", b"T4"),
        GCODE.replace(b";HEIGHT:", b";other:"),
        GCODE.replace(b"F600", b""),
        GCODE + b";LAYER_CHANGE\n",
        GCODE + b"G1 X300 E1",
        GCODE + b"T1\n",
        GCODE + b"G2 R1 X100 E1",
    ],
)
def test_unverifiable_never_overridden(device, bad):
    device.path.write_bytes(bad)
    with pytest.raises(PrinterError):
        device.printer.start(device.path, confirm=True, override="PR-3 PR-7 accepted")
    assert not device.calls


def test_tall_narrow_and_flow():
    tall = GCODE.replace(b"number: 1", b"number: 400") + b";LAYER_CHANGE\n" * 399
    assert "PR-1" in warnings(tall)
    assert "PR-7" in warnings(GCODE.replace(b"F600", b"F9000"))
    assert not warnings(GCODE.replace(b"PLA", b"PETG").replace(b"F600", b"F9000"))
    assert not warnings(GCODE + b"G1 X20.4 E10")
    assert "PR-7" in warnings(GCODE + b"G1 X20.5 E10")


def test_multi_tool_requires_priming():
    path = (
        GCODE
        + b"""; WIPE_TOWER_START
;TYPE:Prime tower
G1 X30 E.1
T1
G1 X40 E.1
; WIPE_TOWER_END
;TYPE:Outer wall
G1 Y30 E.1
"""
    )
    assert check(path)["slots"] == [1, 2]
    with pytest.raises(PrinterError):
        check(path.replace(b"G1 X40 E.1", b""))


def test_override_per_operation(device):
    d = device
    d.path.write_bytes(GCODE + b"; warning: floating fixture-code\nG0 X5 Y30\nG1 X40 E1")
    reason = "PR-2 PR-3 reviewed the slice"
    for override in (None, "accepted", "PR-2 checked", "PR-2 PR-3"):
        with pytest.raises(PrinterError, match="PR-3") as exc:
            d.printer.upload(d.path, override=override)
        assert d.config.check_code not in str(exc.value)
    assert not d.calls
    d.printer.upload(d.path, override=reason)
    with pytest.raises(PrinterError, match="PR-2"):
        d.printer.start(d.path, confirm=True)
    assert d.printer.start(d.path, confirm=True, override=reason)["confirmed"]


def test_slicer_warnings_bind_to_upload_receipt(device):
    path = device.path.with_suffix(".gcode.result.json")
    path.write_text('{"return_code":0,"plates":[{"warning_message":"fixture-code"}]}')
    with pytest.raises(PrinterError, match="PR-2") as exc:
        device.printer.upload(device.path)
    assert device.config.check_code not in str(exc.value)
    device.printer.upload(device.path, override="PR-2 inspected result")
    path.write_text('{"return_code":0,"error_string":"Success."}')
    with pytest.raises(PrinterError, match="receipt"):
        device.printer.start(device.path, confirm=True)
    path.write_text('{"warning":"one","plates":[{"return_code":2}]}')
    with pytest.raises(PrinterError, match="failed slice"):
        device.printer.start(device.path, confirm=True, override="PR-2 inspected")
    assert not any(c[0] == "/printGcode" for c in device.calls)


@pytest.mark.parametrize(
    "line",
    [
        b"G1 X3 X25 E1",
        b"G1 Xnan E1",
        b"G0 Z300",
        b"; filament: 2",
        b"; filament_diameter = 3.0",
        b"; printer_model = unknown",
    ],
)
def test_malformed_and_mismatched_metadata(line):
    with pytest.raises(PrinterError):
        check(GCODE + line)


def test_flash_studio_blocks():
    raw = (
        GCODE.replace(b"M83", b"; EXECUTABLE_BLOCK_START\nM83").replace(b"T0", b"T0\nM109 S220 T0")
        + b"; EXECUTABLE_BLOCK_END\n"
    )
    assert check(raw)["slots"] == [1]
    for bad in (
        raw.replace(b"S220", b"S400"),
        raw.replace(b"M109", b"M104"),
        raw.replace(b"BLOCK_END", b"MISSING"),
    ):
        with pytest.raises(PrinterError):
            check(bad)
