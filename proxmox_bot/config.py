"""Settings from environment variables; the servers from a TOML file."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from typing import Mapping, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ID_PATTERN = re.compile(r"^[A-Za-z0-9_\-]{1,24}$")  # goes into callback data, which is limited
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class ConfigError(SystemExit):
    """Anything wrong in the configuration; ends the program with a readable message."""


@dataclass(frozen=True)
class Server:
    id: str
    name: str
    host: str
    port: int
    node: str
    user: str
    password: Optional[str] = field(default=None, repr=False)
    token_name: Optional[str] = None
    token_value: Optional[str] = field(default=None, repr=False)
    verify_ssl: bool = True
    # Optional: VM number N of the server is reachable on RDP port rdp_port_start + (vmid - vmid_start)
    vmid_start: Optional[int] = None
    rdp_port_start: Optional[int] = None
    vm_count: int = 22

    def endpoint(self, vmid: int) -> Optional[str]:
        """'host:port' of the VM's RDP port, used to look up who works on it."""
        if self.vmid_start is None or self.rdp_port_start is None:
            return None
        offset = vmid - self.vmid_start
        if 0 <= offset < self.vm_count:
            return f"{self.host}:{self.rdp_port_start + offset}"
        return None


@dataclass(frozen=True)
class Settings:
    bot_token: str
    allowed_user_ids: frozenset[int]
    admin_user_ids: frozenset[int]
    alert_chat_id: Optional[str]
    servers_file: Path
    labels_source: str  # none | csv | sheets
    labels_csv: Path
    spreadsheet_id: Optional[str]
    labels_range: str
    service_account_file: str
    delegated_user: Optional[str]
    uptime_alert_days: int
    uptime_check_minutes: int
    alert_cooldown_minutes: int
    auto_update_enabled: bool
    auto_update_weekday: str
    auto_update_time: time
    timezone: ZoneInfo
    vms_per_page: int
    cache_ttl: int
    confirm_ttl: int
    log_file: Optional[Path]


def _int(env: Mapping[str, str], name: str, default: int, minimum: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}.")
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}.")
    return value


def _ids(env: Mapping[str, str], name: str) -> frozenset[int]:
    parts = [p.strip() for p in env.get(name, "").split(",") if p.strip()]
    try:
        return frozenset(int(p) for p in parts)
    except ValueError:
        raise ConfigError(f"{name} must be a comma-separated list of numeric Telegram ids.")


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    token = env.get("BOT_TOKEN", "").strip()
    if not token:
        raise ConfigError("BOT_TOKEN is not set. Copy .env.example to .env and fill it in.")

    source = env.get("LABELS_SOURCE", "none").strip().lower()
    if source not in ("none", "csv", "sheets"):
        raise ConfigError("LABELS_SOURCE must be none, csv or sheets.")
    spreadsheet_id = env.get("SPREADSHEET_ID", "").strip() or None
    if source == "sheets" and not spreadsheet_id:
        raise ConfigError("SPREADSHEET_ID is required when LABELS_SOURCE=sheets.")

    weekday = env.get("AUTO_UPDATE_WEEKDAY", "sunday").strip().lower()
    if weekday not in WEEKDAYS:
        raise ConfigError(f"AUTO_UPDATE_WEEKDAY must be one of: {', '.join(WEEKDAYS)}.")
    raw_time = env.get("AUTO_UPDATE_TIME", "03:00").strip()
    try:
        hour, minute = raw_time.split(":")
        at = time(int(hour), int(minute))
    except ValueError:
        raise ConfigError("AUTO_UPDATE_TIME must look like 03:00.")
    try:
        zone = ZoneInfo(env.get("TIMEZONE", "UTC").strip() or "UTC")
    except ZoneInfoNotFoundError:
        raise ConfigError("TIMEZONE is not a known time zone name, e.g. Europe/Kyiv.")

    admins = _ids(env, "ADMIN_USER_IDS")
    log_file = env.get("LOG_FILE", "proxmox_bot.log").strip()
    return Settings(
        bot_token=token,
        allowed_user_ids=_ids(env, "ALLOWED_USER_IDS") | admins,  # an admin can always operate
        admin_user_ids=admins,
        alert_chat_id=env.get("ALERT_CHAT_ID", "").strip() or None,
        servers_file=Path(env.get("SERVERS_FILE", "servers.toml")),
        labels_source=source,
        labels_csv=Path(env.get("LABELS_CSV", "labels.csv")),
        spreadsheet_id=spreadsheet_id,
        labels_range=env.get("LABELS_RANGE", "Labels!A:B"),
        service_account_file=env.get("GOOGLE_SERVICE_ACCOUNT_FILE", "credentials/service_account.json"),
        delegated_user=env.get("GOOGLE_DELEGATED_USER", "").strip() or None,
        uptime_alert_days=_int(env, "UPTIME_ALERT_DAYS", 7, 1),
        uptime_check_minutes=_int(env, "UPTIME_CHECK_MINUTES", 30, 1),
        alert_cooldown_minutes=_int(env, "ALERT_COOLDOWN_MINUTES", 60, 1),
        auto_update_enabled=env.get("AUTO_UPDATE_ENABLED", "false").strip().lower() in ("1", "true", "yes"),
        auto_update_weekday=weekday,
        auto_update_time=at,
        timezone=zone,
        vms_per_page=_int(env, "VMS_PER_PAGE", 20, 5),
        cache_ttl=_int(env, "CACHE_TTL_SECONDS", 60, 0),
        confirm_ttl=_int(env, "CONFIRM_TTL_SECONDS", 60, 10),
        log_file=Path(log_file) if log_file else None,
    )


def parse_servers(text: str, env: Mapping[str, str] = os.environ) -> list[Server]:
    """Read the [[server]] tables. Secrets are never in the file: `password_env` and
    `token_value_env` name the environment variables that hold them."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"The servers file is not valid TOML: {exc}")
    entries = data.get("server")
    if not isinstance(entries, list) or not entries:
        raise ConfigError("The servers file must contain at least one [[server]] table.")

    servers: list[Server] = []
    seen: set[str] = set()
    for number, entry in enumerate(entries, 1):
        sid = str(entry.get("id", "")).strip()
        where = f"[[server]] #{number} ({sid or '?'})"
        if not ID_PATTERN.match(sid):
            raise ConfigError(f"{where}: id must be 1-24 letters, digits, '_' or '-'.")
        if sid in seen:
            raise ConfigError(f"{where}: the id is used twice.")
        seen.add(sid)

        for key in ("host", "node", "user"):
            if not str(entry.get(key, "")).strip():
                raise ConfigError(f"{where}: {key} is missing.")
        port = entry.get("port", 8006)
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ConfigError(f"{where}: port must be a number from 1 to 65535.")

        password = token_name = token_value = None
        if entry.get("token_name"):
            token_name = str(entry["token_name"])
            variable = str(entry.get("token_value_env", "")).strip()
            token_value = env.get(variable, "") if variable else ""
            if not token_value:
                raise ConfigError(f"{where}: token_value_env must name a set environment variable"
                                  f" (got {variable or 'nothing'!r}; is it in .env?).")
        else:
            variable = str(entry.get("password_env", "")).strip()
            password = env.get(variable, "") if variable else ""
            if not password:
                raise ConfigError(f"{where}: give either token_name + token_value_env (preferred) "
                                  "or password_env, and set that environment variable "
                                  f"(got {variable or 'nothing'!r}).")

        mapping = [entry.get("vmid_start"), entry.get("rdp_port_start")]
        if any(v is not None for v in mapping) and not all(isinstance(v, int) for v in mapping):
            raise ConfigError(f"{where}: vmid_start and rdp_port_start must both be numbers, or both absent.")

        servers.append(Server(
            id=sid, name=str(entry.get("name", sid)), host=str(entry["host"]).strip(), port=port,
            node=str(entry["node"]).strip(), user=str(entry["user"]).strip(), password=password,
            token_name=token_name, token_value=token_value,
            verify_ssl=bool(entry.get("verify_ssl", True)),
            vmid_start=entry.get("vmid_start"), rdp_port_start=entry.get("rdp_port_start"),
            vm_count=int(entry.get("vm_count", 22)),
        ))
    return servers


def load_servers(path: Path, env: Mapping[str, str] = os.environ) -> list[Server]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"{path} not found. Copy servers.example.toml to {path.name} and edit it.")
    return parse_servers(text, env)
