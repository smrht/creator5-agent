"""Private configuration. Never include a device reply or a credential in an error."""

import json
import os
import re
from dataclasses import dataclass, fields
from ipaddress import IPv4Address
from pathlib import Path


class PrinterError(Exception):
    """Safe to display at the CLI or MCP boundary."""


@dataclass(frozen=True, repr=False)
class Config:
    host: str = ""
    serial: str = ""
    check_code: str = ""
    api_port: int = 8898
    camera_port: int = 8080
    allow_agent_control: bool = False
    auto_pause: bool = False
    job_dir: str = "~/.local/share/creator5/jobs"
    state_dir: str = "~/.local/state/creator5"
    webhook_url: str = ""
    ha_url: str = ""
    ha_token: str = ""
    ha_humidity_entity: str = ""
    obico_port: int = 0
    obico_token: str = ""

    def __post_init__(self):
        for f in fields(self):
            value = getattr(self, f.name)
            if type(value) is not type(f.default):
                raise PrinterError(f"Invalid type for {f.name}.")
            if f.name.endswith("_port") and not (
                1 <= value <= 65535 or (f.name == "obico_port" and value == 0)
            ):
                raise PrinterError("Invalid port.")
        if self.host:
            try:
                IPv4Address(self.host)
            except ValueError:
                raise PrinterError("Expected the printer's IPv4 address.") from None
        if any(s and not re.fullmatch(r"[!-~]{1,128}", s) for s in (self.serial, self.check_code)):
            raise PrinterError("Invalid printer credentials.")

    @classmethod
    def load(cls, path=None):
        explicit = path or os.getenv("CREATOR5_CONFIG")
        path = Path(explicit or "~/.config/creator5/config.json").expanduser()
        try:
            raw = json.loads(path.read_bytes()) if explicit or path.exists() else {}
            if not isinstance(raw, dict):
                raise TypeError
            values = {}
            for f in fields(cls):
                env = os.getenv("CREATOR5_" + f.name.upper())
                if env is not None:
                    if isinstance(f.default, bool):
                        env = {"true": True, "false": False}[env.lower()]
                    elif isinstance(f.default, int):
                        env = int(env)
                    values[f.name] = env
                elif f.name in raw:
                    values[f.name] = raw[f.name]
            return cls(**values)
        except (ValueError, TypeError, KeyError, OSError):
            raise PrinterError(
                "Cannot load configuration. Check JSON and environment types."
            ) from None

    def redact(self, text):
        for secret in sorted(
            (
                self.serial,
                self.check_code,
                self.ha_token,
                self.webhook_url,
                self.obico_token,
                self.ha_url,
            ),
            key=len,
            reverse=True,
        ):
            if secret:
                text = text.replace(secret, "[redacted]")
        return text
