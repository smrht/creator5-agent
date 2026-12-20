# Creator5 Agent

Read, monitor and control a FlashForge Creator 5 Pro from Python, a terminal or an MCP client. The printer keeps its stock firmware and built-in LAN API. The toolkit requires no firmware flash or hardware modification. Check the manufacturer's warranty terms for your device.

A file can slice successfully and still put a tall part on a narrow base. This toolkit checks the actual extrusion paths before upload and again before start. During a print it can flag loose strands, movement, possible buildup and stalled progress. **The default is to notify you.** Camera scores are experimental.

## First read

Use Python 3.11 or newer on a trusted network. Enable LAN-only mode on the printer. This can disconnect the vendor's cloud app. The printer uses plain HTTP and its camera has no password. Never forward its ports to the internet.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
creator5 discover
```

Discovery sends UDP probes to ports 48899 and 19000. It shows addresses and models, omitting identifiers. If broadcasts cannot cross your router, use `creator5 discover --target <printer-ip>`.

Create a private `~/.config/creator5/config.json` (mode 600). Replace the placeholders using the printer's LAN settings.

```json
{
  "host": "<printer IPv4 address>",
  "serial": "<serial number>",
  "check_code": "<LAN check code>",
  "allow_agent_control": false,
  "auto_pause": false
}
```

Use `creator5 --config PATH status` or `CREATOR5_CONFIG` for another file. Environment variables override JSON by uppercasing a field and adding `CREATOR5_`, for example `CREATOR5_CHECK_CODE`. Boolean values must be `true` or `false`. Keep credentials out of prompts and command arguments.

```sh
creator5 status
creator5 files
creator5 snapshot inspection.jpg
creator5 check bracket.gcode
creator5 watch --interval 10 --stall-seconds 600
```

The Python equivalent of a status read is `from creator5 import Config, Printer` followed by `Printer(Config.load()).status()`. HTTP defaults to port 8898 and MJPEG to 8080. Override with `api_port` and `camera_port`.

## Onboarding & calibration

Run `creator5 onboard` after configuring the printer. The first run takes two readings ten seconds apart and asks for the first missing detail. Save each answer with `creator5 onboard --record` and run onboarding again. The local passport keeps measured settings separate for each head and spool.

```sh
creator5 onboard
creator5 calibrate health
creator5 advise --material PETG-CF --head 2
```

Head 2 means T1. Unknown settings name the test that can fill them. Calibration creates local STL files. You decide whether to slice and start each job. See the [nine tests and example answers](docs/calibration.md).

## Before you print

Use trusted, plain Flash Studio G-code with a fresh filename. Inspect the preview, warnings, bed, tool selection and available filament. Stay with the printer for the first layers. Read the [preflight rules and limits](docs/safety.md) before sending a job.

- `creator5 upload bracket.gcode` sends the file with `printNow=false`.
- `creator5 start bracket.gcode --confirm` rechecks the local file, upload receipt, remote listing, idle state, door, faults and loaded slots.
- `pause`, `resume` and `cancel` each require their own `--confirm`. Use `creator5 light on` or `creator5 light off` for the chamber light.

A successful HTTP reply alone does not prove a state change. The client reads back the result. If confirmation fails, inspect the printer before issuing another command. The client never retries a write. Cancel is not an emergency stop.

## Connect an agent

Run `creator5-mcp` or `creator5 mcp` over stdio. Claude Desktop and similar local clients can use this configuration.

```json
{
  "mcpServers": {
    "creator5": {"command": "/absolute/path/to/.venv/bin/creator5-mcp"}
  }
}
```

For ChatGPT with [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels), configure the tunnel client on the LAN host with your workspace's tunnel ID and credentials. Select the matching private connection in ChatGPT.

```sh
tunnel-client init --sample sample_mcp_stdio_local --profile creator5 \
  --tunnel-id "$TUNNEL_ID" --mcp-command "/absolute/path/to/.venv/bin/creator5-mcp"
tunnel-client doctor --profile creator5 --explain
tunnel-client run --profile creator5
```

By default the agent can use `status`, `files`, `snapshot`, `discover` and the four [onboarding tools](docs/calibration.md). These can save local observations and models. Printer controls stay disabled. A snapshot shares a JPEG with the calling client, which may forward it to a cloud model. Treat filenames and device data as untrusted input.

Setting `allow_agent_control` to true adds `upload`, `start`, `pause`, `resume`, `cancel` and `light`. Each requires JSON `"confirm": true`. Keep client-side human approval on for every write. A boolean alone cannot prove who approved it. Only place reviewed files in `job_dir` (default `~/.local/share/creator5/jobs`). Upload and start accept a basename there. MCP cannot override a risk.

## Camera monitoring

[Detection setup](docs/detection.md) covers local CPU scoring, webhooks, Home Assistant and the optional [Obico failure detector](https://github.com/TheSpaghettiDetective/obico-server/tree/release/ml_api). Auto-pause is a separate, explicit opt-in for the watcher and requires the model service.

## Tests and credits

Install with `python -m pip install -e '.[dev]'`, then run `pytest -q` and `ruff check .`. Tests use synthetic images, a loopback printer and a simulated model endpoint. No printer credentials are needed.

Related work informed the protocol checks and scope. No third-party printer code or model weights are bundled.

- [djiesr](https://github.com/djiesr/ha-flashforge-creator5pro) documents Home Assistant sensors and print controls.
- [AlvMontero](https://github.com/AlvMontero/flashforge-creator5-lan) built a Creator 5 MCP server and dashboard.
- [GhostTypes](https://gitlab.com/GhostTypes/ff-5mp-api-py) documented Python support across FlashForge models, including HTTP-only Creator 5 devices.
- [afeind](https://github.com/afeind/Creator-5-Pro-Dashboard) documented discovery, the chamber light command and misleading success replies.

[MIT license](LICENSE). Independent community project.
