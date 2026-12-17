"""The fleet of servers: cached VM lists, actions, alerts. No Telegram code in here."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Callable, Optional, Sequence

from .config import Server
from .confirm import Pending
from .labels import Labels
from .proxmox import Package, ProxmoxClient, ProxmoxError, Vm


@dataclass(frozen=True)
class ActionSpec:
    label: str
    admin_only: bool


# Every action that asks for a confirmation. `vm_start` is not here: starting is harmless.
ACTIONS = {
    "vm_shutdown":  ActionSpec("Выключить", False),
    "vm_reboot":    ActionSpec("Перезагрузить", False),
    "vm_winupdate": ActionSpec("Обновить Windows", False),
    "mass_start":   ActionSpec("Включить все остановленные", True),
    "mass_shutdown": ActionSpec("Выключить все работающие", True),
    "mass_reboot":  ActionSpec("Перезагрузить все работающие", True),
    "reboot_high":  ActionSpec("Перезагрузить машины с долгим аптаймом (все серверы)", True),
    "node_reboot":  ActionSpec("Перезагрузить сервер целиком", True),
}


@dataclass(frozen=True)
class VmView:
    server: Server
    vm: Vm
    label: str  # who works on it, or the VM's own name


@dataclass(frozen=True)
class Report:
    done: int
    failed: tuple[str, ...]

    def text(self, verb: str) -> str:
        lines = [f"{verb}: {self.done}"]
        if self.failed:
            lines.append(f"Не удалось ({len(self.failed)}):")
            lines += [f"  {item}" for item in self.failed[:15]]
        return "\n".join(lines)


class Fleet:
    def __init__(self, clients: Sequence[ProxmoxClient], labels: Labels, cache_ttl: int,
                 uptime_days: int = 7, clock: Callable[[], float] = time.monotonic,
                 pause: float = 0.5) -> None:
        self.uptime_days = uptime_days
        self.clients = {c.server.id: c for c in clients}
        self.servers = [c.server for c in clients]
        self.labels = labels
        self._ttl = cache_ttl
        self._clock = clock
        self._pause = pause  # between operations of a mass action, so the host is not flooded
        self._cache: dict[str, tuple[float, list[Vm]]] = {}

    def server(self, server_id: str) -> Optional[Server]:
        client = self.clients.get(server_id)
        return client.server if client else None

    # ---- reading

    async def vms(self, server_id: str, force: bool = False) -> list[VmView]:
        client = self.clients[server_id]
        cached = self._cache.get(server_id)
        if force or not cached or self._clock() - cached[0] >= self._ttl:
            vms = await asyncio.to_thread(client.list_vms)  # raises ProxmoxError
            self._cache[server_id] = (self._clock(), vms)
        else:
            vms = cached[1]
        server = client.server
        return [VmView(server, vm, self.labels.get(server.endpoint(vm.vmid)) or vm.name) for vm in vms]

    async def find_vm(self, server_id: str, vmid: int, force: bool = False) -> Optional[VmView]:
        return next((v for v in await self.vms(server_id, force) if v.vm.vmid == vmid), None)

    async def high_uptime(self, days: int, server_id: Optional[str] = None) -> list[VmView]:
        """Running machines that have been up for `days` or more, on one server or all of them."""
        ids = [server_id] if server_id else list(self.clients)
        found: list[VmView] = []
        for sid in ids:
            try:
                views = await self.vms(sid, force=True)
            except ProxmoxError:
                continue  # an unreachable server must not hide the others
            found += [v for v in views if v.vm.running and v.vm.uptime_s >= days * 86400]
        return found

    # ---- acting

    def _forget(self, server_id: str) -> None:
        self._cache.pop(server_id, None)

    async def start_vm(self, server_id: str, vmid: int) -> None:
        await asyncio.to_thread(self.clients[server_id].vm_action, vmid, "start")
        self._forget(server_id)

    async def execute(self, pending: Pending) -> str:
        """Run a confirmed action and describe the outcome. Never raises for a Proxmox failure."""
        kind, sid, vmid = pending.kind, pending.server_id, pending.vmid
        try:
            if kind in ("vm_shutdown", "vm_reboot"):
                action = kind.removeprefix("vm_")
                await asyncio.to_thread(self.clients[sid].vm_action, vmid, action)
                self._forget(sid)
                return "Выключение запущено" if action == "shutdown" else "Перезагрузка запущена"
            if kind == "vm_winupdate":
                await asyncio.to_thread(self.clients[sid].windows_update, vmid)
                return "Обновление Windows запущено"
            if kind == "node_reboot":
                await asyncio.to_thread(self.clients[sid].reboot_node)
                self._forget(sid)
                return "Перезагрузка сервера запущена. Все его машины будут недоступны."
            if kind.startswith("mass_"):
                return await self._mass(sid, kind.removeprefix("mass_"))
            if kind == "reboot_high":
                return await self._reboot_high()
        except ProxmoxError as exc:
            return f"Ошибка: {exc}"
        return "Неизвестное действие"

    async def _mass(self, server_id: str, action: str) -> str:
        views = await self.vms(server_id, force=True)
        wanted = [v for v in views if (not v.vm.running if action == "start" else v.vm.running)]
        report = await self._apply(wanted, action)
        self._forget(server_id)
        verb = {"start": "Включение запущено", "shutdown": "Выключение запущено",
                "reboot": "Перезагрузка запущена"}[action]
        return report.text(verb)

    async def _reboot_high(self) -> str:
        views = await self.high_uptime(self.uptime_days)
        report = await self._apply(views, "reboot")
        for server in self.servers:
            self._forget(server.id)
        return report.text("Перезагрузка запущена") if views else "Нет машин с долгим аптаймом"

    async def _apply(self, views: Sequence[VmView], action: str) -> Report:
        done, failed = 0, []
        client_for = self.clients
        for view in views:
            try:
                await asyncio.to_thread(client_for[view.server.id].vm_action, view.vm.vmid, action)
                done += 1
            except ProxmoxError:
                failed.append(f"{view.server.name}: {view.label}")
            if self._pause:
                await asyncio.sleep(self._pause)
        return Report(done, tuple(failed))

    async def windows_update_all(self) -> Report:
        """The weekly job: update every running machine. Windows reboots by itself if it must."""
        done, failed = 0, []
        for server in self.servers:
            try:
                views = await self.vms(server.id, force=True)
            except ProxmoxError:
                failed.append(f"{server.name}: недоступен")
                continue
            for view in views:
                if not view.vm.running:
                    continue
                try:
                    await asyncio.to_thread(self.clients[server.id].windows_update, view.vm.vmid)
                    done += 1
                except ProxmoxError:
                    failed.append(f"{server.name}: {view.label}")
        return Report(done, tuple(failed))

    async def updates(self, server_id: str) -> list[Package]:
        return await asyncio.to_thread(self.clients[server_id].available_updates)


class AlertTracker:
    """Remembers when a machine was last reported, so one long uptime is not repeated every check."""

    def __init__(self, cooldown_minutes: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._cooldown = cooldown_minutes * 60
        self._clock = clock
        self._sent: dict[tuple[str, int], float] = {}

    def fresh(self, views: Sequence[VmView]) -> list[VmView]:
        now = self._clock()
        out = []
        for view in views:
            key = (view.server.id, view.vm.vmid)
            if now - self._sent.get(key, -self._cooldown - 1) > self._cooldown:
                out.append(view)
                self._sent[key] = now
        return out
