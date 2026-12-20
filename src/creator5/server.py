"""MCP stdio server with a closed tool list and one serialized device session."""

import asyncio
import base64
import json
import logging
import sys
from importlib.metadata import version
from pathlib import Path

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from . import Config, Printer, PrinterError, discover

READS = {
    "status": "Read printer state and temperatures.",
    "files": "List uploaded filenames.",
    "snapshot": "Return a private camera JPEG to this client.",
    "discover": "Find Creator 5 Pro devices on the local network.",
}
WRITES = {
    "upload": "Check and upload a local job. Never starts it.",
    "start": "Recheck and start a locally uploaded job.",
    "pause": "Pause the current print.",
    "resume": "Resume the paused print.",
    "cancel": "Cancel the current print.",
    "light": "Switch the chamber light.",
}


def tools(config):
    for name, description in (READS | (WRITES if config.allow_agent_control else {})).items():
        props = {}
        if name in WRITES:
            props["confirm"] = {
                "type": "boolean",
                "const": True,
                "description": "Obtain human authorization for this call.",
            }
        if name in ("upload", "start"):
            props["filename"] = {
                "type": "string",
                "description": "Plain .gcode basename in the configured job directory.",
            }
        if name == "light":
            props["on"] = {"type": "boolean"}
        yield types.Tool(
            name=name,
            description=description,
            annotations=types.ToolAnnotations(
                readOnlyHint=name in READS, destructiveHint=name in WRITES, openWorldHint=False
            ),
            inputSchema={
                "type": "object",
                "properties": props,
                "required": list(props),
                "additionalProperties": False,
            },
        )


def execute(config, name, args):
    spec = next((t for t in tools(config) if t.name == name), None)
    if not spec:
        raise PrinterError("Unknown or disabled tool.")
    required = spec.inputSchema["properties"]
    if set(args) != set(required) or any(
        type(args[key]) is not (bool if v["type"] == "boolean" else str)
        for key, v in required.items()
    ):
        raise PrinterError("Invalid arguments or missing confirmation.")
    if name in WRITES and args["confirm"] is not True:
        raise PrinterError("Explicit confirmation required.")
    if name == "discover":
        return discover()
    printer = Printer(config)
    if name in READS:
        return getattr(printer, name)()
    if name in ("upload", "start"):
        filename = args["filename"]
        path = Path(config.job_dir).expanduser() / filename
        if path.name != filename or path.is_symlink() or not path.is_file():
            raise PrinterError("Select an existing file in the job directory.")
        if name == "start":
            return printer.start(path, confirm=True)
        return printer.upload(path)
    if name == "light":
        return printer.light(args["on"])
    return printer.control(name, confirm=True)


async def _run(config):
    server = Server("creator5-agent", version=version("creator5-agent"))
    lock = asyncio.Lock()

    @server.list_tools()
    async def list_tools():
        return list(tools(config))

    # Validate ourselves so the SDK never echoes rejected arguments into errors.
    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        try:
            async with lock:
                result = await asyncio.to_thread(execute, config, name, arguments)
            if isinstance(result, bytes):
                return [
                    types.ImageContent(
                        type="image", mimeType="image/jpeg", data=base64.b64encode(result).decode()
                    )
                ]
            return [types.TextContent(type="text", text=json.dumps(result, allow_nan=False))]
        except PrinterError as exc:
            error = config.redact(str(exc))
        except Exception:  # noqa: BLE001 - prevent raw errors crossing the trust boundary
            error = "Operation failed. Check the printer before trying again."
        return types.CallToolResult(
            isError=True, content=[types.TextContent(type="text", text=error)]
        )

    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def serve(config):
    # The SDK uses the root logger for malformed envelopes, including raw input.
    # Only the dedicated stdio process runs here. Protocol errors still go to the client.
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(_run(config))
    finally:
        logging.disable(previous)


def main():
    try:
        serve(Config.load())
    except KeyboardInterrupt:
        return 130
    except Exception:  # noqa: BLE001 - prevent raw errors crossing the trust boundary
        print("MCP startup or transport failed. Check configuration.", file=sys.stderr)
        return 2
