import asyncio
import json
import os
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from conftest import GCODE
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from creator5 import Config, PrinterError
from creator5.cli import main
from creator5.server import READS, WRITES, execute, tools


@pytest.mark.parametrize("name", ["start", "pause", "resume", "cancel"])
@pytest.mark.parametrize("flags", [[], ["--conf"]])
def test_cli_confirmation(name, flags, device):
    with pytest.raises(SystemExit) as exc:
        main([name, *([str(device.path)] if name == "start" else []), *flags])
    assert exc.value.code == 2 and device.calls == []


def test_cli_and_env(device, tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(asdict(device.config)))
    monkeypatch.setenv("CREATOR5_CONFIG", str(cfg))
    monkeypatch.setenv("CREATOR5_ALLOW_AGENT_CONTROL", "false")
    assert not Config.load().allow_agent_control
    assert main(["status"]) == 0
    assert main(["snapshot", str(tmp_path / "shot.jpg")]) == 0
    assert main(["snapshot", str(tmp_path / "shot.jpg")]) == 2
    assert (tmp_path / "shot.jpg").stat().st_mode & 0o777 == 0o600
    assert main(["check", str(device.path)]) == 0
    assert main(["upload", str(device.path)]) == 0
    assert main(["start", str(device.path), "--confirm"]) == 0
    assert main(["pause", "--confirm"]) == 0
    monkeypatch.setenv("CREATOR5_ALLOW_AGENT_CONTROL", "maybe")
    assert main(["status"]) == 2
    output = "".join(capsys.readouterr())
    assert device.config.check_code not in output and device.config.serial not in output


def test_false_string_cannot_enable_control():
    with pytest.raises(PrinterError):
        Config(allow_agent_control="false")
    with pytest.raises(PrinterError):
        Config(auto_pause="true")


def test_disabled_and_invalid_writes(device):
    cfg = device.config
    enabled = replace(cfg, allow_agent_control=True)
    assert {t.name for t in tools(cfg)} == set(READS)
    assert {t.name for t in tools(enabled)} == set(READS) | set(WRITES)
    for name in WRITES:
        args = {"confirm": True}
        if name in {"start", "upload"}:
            args["filename"] = device.path.name
        if name == "light":
            args["on"] = True
        with pytest.raises(PrinterError):
            execute(cfg, name, args)
        for value in (1, "true", False, None):
            with pytest.raises(PrinterError):
                execute(enabled, name, {**args, "confirm": value})
    assert not device.calls


def test_mcp_job_directory_and_no_override(device, tmp_path):
    cfg = replace(device.config, allow_agent_control=True)
    (tmp_path / "link.gcode").symlink_to(device.path)
    for name in ("link.gcode", "../test.gcode", str(device.path)):
        with pytest.raises(PrinterError):
            execute(cfg, "upload", {"confirm": True, "filename": name})
    args = {"confirm": True, "filename": device.path.name}
    device.path.write_bytes(GCODE + b"; unstable")
    with pytest.raises(PrinterError):
        execute(cfg, "upload", args)
    with pytest.raises(PrinterError):
        execute(cfg, "upload", {**args, "override": "PR-2 inspected"})
    assert not device.calls


def test_stdio_roundtrip(device, tmp_path):
    async def session():
        cfg = tmp_path / "config.json"
        cfg.write_text(json.dumps(asdict(device.config)))
        params = StdioServerParameters(
            command=str(Path(sys.executable).with_name("creator5-mcp")),
            env={**os.environ, "CREATOR5_CONFIG": str(cfg)},
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
            info = await client.initialize()
            assert "onboarding_status first" in info.instructions
            status = await client.call_tool("onboarding_status", {})
            assert json.loads(status.content[0].text)["next"]["kind"] == "sample"
            saved = await client.call_tool(
                "record_observation",
                {"observation": {"section": "hardware", "values": {"plate": "smooth"}}},
            )
            assert not saved.isError
            passport = await client.call_tool("get_profile", {})
            assert json.loads(passport.content[0].text)["hardware"]["plate"]["value"] == "smooth"
            invalid = await client.call_tool(
                "record_observation",
                {
                    "observation": {
                        "section": "hardware",
                        "values": {"plate": device.config.check_code},
                    }
                },
            )
            assert invalid.isError and device.config.check_code not in str(invalid)
            assert [r[0] for r in device.calls] == ["/detail"]
            names = [t.name for t in (await client.list_tools()).tools]
            print(info.serverInfo.name, names)
            assert set(names) == set(READS)
            assert (await client.call_tool("pause", {"confirm": True})).isError
            result = await client.call_tool("status", {"bad": device.config.check_code})
            assert result.isError and device.config.check_code not in str(result)
            assert (await client.call_tool("snapshot", {})).content[0].mimeType == "image/jpeg"
            result = await client.call_tool("status", {})
            assert json.loads(result.content[0].text)["status"] == "ready"

    asyncio.run(session())


def test_installed_help():
    res = subprocess.run(
        [str(Path(sys.executable).with_name("creator5")), "--help"], capture_output=True, check=True
    )
    assert b"watch" in res.stdout and b"mcp" in res.stdout


def test_enabled_mcp_write_roundtrip(device):
    cfg = replace(device.config, allow_agent_control=True)
    args = {"filename": device.path.name, "confirm": True}
    assert execute(cfg, "upload", args)["uploaded"]
    assert execute(cfg, "start", args)["confirmed"]
    for name in ("pause", "resume", "cancel"):
        assert execute(cfg, name, {"confirm": True})["confirmed"]
    assert execute(cfg, "light", {"confirm": True, "on": False})["confirmed"]


def test_malformed_envelope_never_logged():
    protocol = [
        {
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        {"method": "notifications/initialized"},
        {
            "id": 2,
            "method": "tools/call",
            "params": {"name": "status", "arguments": "private-test-string"},
        },
    ]
    data = "".join(json.dumps({"jsonrpc": "2.0", **p}) + "\n" for p in protocol)
    result = subprocess.run(
        [str(Path(sys.executable).with_name("creator5-mcp"))],
        capture_output=True,
        check=True,
        input=data,
        text=True,
    )
    assert "private-test-string" not in result.stderr + result.stdout
    assert any(
        json.loads(line).get("error", {}).get("code") == -32602
        for line in result.stdout.splitlines()
    )
