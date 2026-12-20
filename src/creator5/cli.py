"""One operation per invocation. Credentials belong in config, never argv."""

import argparse
import json
import os
import sys
from pathlib import Path

from . import Config, Printer, PrinterError, discover
from .calibration import SUITE, generate
from .client import ACTIONS
from .risk import check_file


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. See creator5 --help.\n")


def positive(value):
    if int(value) < 1:
        raise ValueError
    return int(value)


def parser():
    p = Parser(
        prog="creator5",
        description="FlashForge Creator 5 Pro on stock LAN firmware.",
        allow_abbrev=False,
    )
    p.add_argument("--config", type=Path, help="Private JSON configuration path")
    sub = p.add_subparsers(dest="command", required=True)
    for name, description in {
        "discover": "Find Creator 5 Pro printers on the LAN",
        "status": "Read printer state, temperatures and material slots",
        "onboard": "Sample the printer and show the next question or calibration job",
        "calibrate": "Prepare calibration STL files offline without starting a print",
        "advise": "Look up measured settings for a loaded spool and head",
        "files": "List printer files",
        "snapshot": "Save a new private JPEG from the MJPEG stream",
        "check": "Inspect a local Flash Studio .gcode file offline",
        "upload": "Check and upload a file without starting it",
        "start": "Recheck a locally uploaded file and start it",
        "pause": "Pause the current print",
        "resume": "Resume the paused print",
        "cancel": "Cancel the current print",
        "light": "Switch the chamber light on or off",
        "watch": "Monitor running prints and report problems",
        "mcp": "Serve MCP on standard input and output",
    }.items():
        cmd = sub.add_parser(name, help=description, allow_abbrev=False)
        if name == "onboard":
            group = cmd.add_mutually_exclusive_group()
            group.add_argument(
                "--record", metavar="JSON", help="Save an observation, or - for stdin"
            )
            group.add_argument("--show", action="store_true", help="Read the local passport")
            group.add_argument(
                "--samples",
                type=int,
                choices=range(1, 7),
                help="Read at 10 second intervals (default 2 initially, then 1)",
            )
        if name == "calibrate":
            cmd.add_argument("test", choices=SUITE)
        if name == "advise":
            cmd.add_argument("--material", required=True)
            cmd.add_argument("--head", type=int, choices=range(1, 5), required=True)
        if name in {"check", "upload", "start", "snapshot"}:
            cmd.add_argument("path", type=Path)
        if name in {"upload", "start"}:
            cmd.add_argument(
                "--override-risk", metavar="REASON", help="Include every warning ID and your reason"
            )
        if name in ACTIONS or name == "start":
            cmd.add_argument(
                "--confirm",
                action="store_true",
                required=True,
                help="Authorize this single operation",
            )
        if name == "discover":
            cmd.add_argument(
                "--target", default="255.255.255.255", help="Directed IPv4 probe or broadcast"
            )
        if name == "light":
            cmd.add_argument("state", choices=["on", "off"])
        if name == "watch":
            cmd.add_argument("--interval", type=positive, default=10)
            cmd.add_argument("--stall-seconds", type=positive, default=600)
    return p


def run(args, cfg):
    name = args.command
    if name == "discover":
        return discover(args.target)
    if name == "check":
        return check_file(args.path)[1]
    if name == "calibrate":
        return generate(cfg, args.test)
    if name in {"onboard", "advise"}:
        from .onboarding import onboard
        from .passport import advice, load, record

        if name == "advise":
            return advice(load(cfg), args.head, args.material)
        if args.show:
            return load(cfg)
        if args.record is not None:
            try:
                obs = json.loads(sys.stdin.read(16001) if args.record == "-" else args.record)
            except ValueError:
                raise PrinterError("Supply one JSON observation.") from None
            return record(cfg, obs)
        return onboard(
            cfg, prepare=True, samples=args.samples or (2 if len(load(cfg)["telemetry"]) < 2 else 1)
        )
    if name == "mcp":
        from .server import serve

        return serve(cfg)
    p = Printer(cfg)
    if name == "watch":
        from .watch import watch

        return watch(p, args.interval, args.stall_seconds)
    if name == "snapshot":
        data = p.snapshot()
        with open(args.path, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
            f.write(data)
        return {"bytes": len(data)}
    if name == "upload":
        return p.upload(args.path, override=args.override_risk)
    if name == "start":
        return p.start(args.path, confirm=args.confirm, override=args.override_risk)
    if name in ACTIONS:
        return p.control(name, confirm=args.confirm)
    if name == "light":
        return p.light(args.state == "on")
    return p.status() if name == "status" else p.files()


def main(argv=None):
    args = parser().parse_args(argv)
    cfg = Config()
    try:
        cfg = Config.load(args.config)
        result = run(args, cfg)
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
            if args.command == "check" and result["warnings"]:
                return 2
        return 0
    except KeyboardInterrupt:
        return 130
    except PrinterError as exc:
        print(cfg.redact(str(exc)), file=sys.stderr)
    except Exception:  # noqa: BLE001 - prevent raw errors crossing the trust boundary
        print("Operation failed. Check local files and printer state.", file=sys.stderr)
    return 2
