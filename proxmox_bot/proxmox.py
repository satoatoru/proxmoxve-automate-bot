"""One Proxmox server, read and driven through its API (blocking; the service uses threads)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .config import Server

log = logging.getLogger(__name__)

SHUTDOWN_TIMEOUT = 60  # seconds the guest gets to shut down before the VM is stopped
WINDOWS_UPDATE_COMMAND = ["powershell.exe", "-NoProfile", "-Command",
                          "Get-WindowsUpdate -Install -AcceptAll -AutoReboot"]


class ProxmoxError(Exception):
    """The operation failed. The text is safe to show in the chat (no address, no secrets)."""


@dataclass(frozen=True)
class Vm:
    vmid: int
    name: str
    status: str
    uptime_s: int

    @property
    def running(self) -> bool:
        return self.status == "running"


@dataclass(frozen=True)
class Package:
    name: str
    new_version: str
    old_version: str


def default_api_factory(server: Server) -> Any:
    from proxmoxer import ProxmoxAPI

    common = dict(port=server.port, verify_ssl=server.verify_ssl)
    if server.token_name:
        return ProxmoxAPI(server.host, user=server.user, token_name=server.token_name,
                          token_value=server.token_value, **common)
    return ProxmoxAPI(server.host, user=server.user, password=server.password, **common)


def _is_auth_error(exc: Exception) -> bool:
    """A login ticket is valid for two hours; after that the API answers 401."""
    return getattr(exc, "status_code", None) == 401 or type(exc).__name__ == "AuthenticationError"


class ProxmoxClient:
    def __init__(self, server: Server, api_factory: Callable[[Server], Any] = default_api_factory,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.server = server
        self._factory = api_factory
        self._api: Any = None
        self._sleep = sleep

    def _call(self, fn: Callable[[Any], Any]) -> Any:
        """Run fn(api). Reconnects once if the login has expired, and only then: any other
        failure is not retried, so an action that may already have happened is not repeated."""
        for attempt in (1, 2):
            try:
                if self._api is None:
                    self._api = self._factory(self.server)
                return fn(self._api)
            except Exception as exc:
                if attempt == 1 and _is_auth_error(exc):
                    self._api = None
                    continue
                if _is_auth_error(exc) or self._api is None:
                    self._api = None
                log.error("%s: %s: %s", self.server.name, type(exc).__name__, exc)
                raise ProxmoxError("Сервер недоступен или отклонил запрос") from exc
        raise ProxmoxError("Сервер недоступен")  # unreachable

    def _node(self, api: Any) -> Any:
        return api.nodes(self.server.node)

    # ---- virtual machines

    def list_vms(self) -> list[Vm]:
        rows = self._call(lambda api: self._node(api).qemu.get()) or []
        return sorted(
            (Vm(int(r["vmid"]), str(r.get("name") or f"VM-{r['vmid']}"), str(r.get("status", "unknown")),
                int(r.get("uptime") or 0)) for r in rows),
            key=lambda vm: vm.vmid,
        )

    def vm_action(self, vmid: int, action: str) -> None:
        """start | shutdown | reboot. Shutdown and reboot go through the guest (ACPI) and fall back
        to a hard stop after SHUTDOWN_TIMEOUT; the old 'reset' was a hard reset with no warning."""
        def run(api: Any) -> None:
            status = self._node(api).qemu(vmid).status
            if action == "start":
                status.start.post()
            elif action == "shutdown":
                status.shutdown.post(timeout=SHUTDOWN_TIMEOUT, forceStop=1)
            elif action == "reboot":
                status.reboot.post(timeout=SHUTDOWN_TIMEOUT)
            else:
                raise ValueError(f"Unknown action {action!r}")

        if action not in ("start", "shutdown", "reboot"):
            raise ProxmoxError("Неизвестное действие")
        self._call(run)

    def windows_update(self, vmid: int) -> None:
        """Runs PSWindowsUpdate inside the guest through the QEMU guest agent. The guest needs the
        agent installed and the PSWindowsUpdate module."""
        try:
            self._call(lambda api: self._node(api).qemu(vmid).agent.exec.post(command=WINDOWS_UPDATE_COMMAND))
        except ProxmoxError:
            raise ProxmoxError("Не удалось запустить обновление (нужен QEMU Guest Agent в машине)")

    # ---- the node itself

    def _wait_task(self, upid: str, timeout: int = 90) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self._call(lambda api: self._node(api).tasks(upid).status.get())
            if status.get("status") == "stopped":
                if status.get("exitstatus") not in (None, "OK"):
                    raise ProxmoxError("Не удалось обновить список пакетов")
                return
            self._sleep(2)
        raise ProxmoxError("Сервер слишком долго обновляет список пакетов")

    def available_updates(self) -> list[Package]:
        """Refreshes the package index, then lists what can be upgraded.

        Proxmox has no API call that installs the updates: that is done on the server itself
        (`apt full-upgrade`, or the Updates panel of the web interface)."""
        upid = self._call(lambda api: self._node(api).apt.update.post())
        if isinstance(upid, str) and upid.startswith("UPID"):
            self._wait_task(upid)
        rows = self._call(lambda api: self._node(api).apt.update.get()) or []
        return [Package(str(r.get("Package", "?")), str(r.get("Version", "?")), str(r.get("OldVersion", "?")))
                for r in rows if r.get("Package")]

    def reboot_node(self) -> None:
        self._call(lambda api: self._node(api).status.post(command="reboot"))
