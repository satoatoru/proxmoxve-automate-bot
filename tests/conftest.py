import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from proxmox_bot.config import Server


class FakeProxmox:
    """Stands in for a proxmoxer ProxmoxAPI: `api.nodes("pve").qemu(101).status.start.post()`
    is recorded as ("POST", "nodes/pve/qemu/101/status/start", {}) and answered from `answers`."""

    class Path:
        def __init__(self, root, parts):
            self._root, self._parts = root, parts

        def __getattr__(self, name):
            return FakeProxmox.Path(self._root, self._parts + [name])

        def __call__(self, ident):
            return FakeProxmox.Path(self._root, self._parts + [str(ident)])

        def get(self, **kw):
            return self._root.handle("GET", "/".join(self._parts), kw)

        def post(self, **kw):
            return self._root.handle("POST", "/".join(self._parts), kw)

    def __init__(self, answers=None, errors=None):
        self.answers = answers or {}
        self.errors = errors or {}  # path -> exception, or a list of exceptions used one per call
        self.calls = []

    def handle(self, method, path, kw):
        self.calls.append((method, path, kw))
        error = self.errors.get(path)
        if isinstance(error, list):
            error = error.pop(0) if error else None
        if error:
            raise error
        answer = self.answers.get((method, path))
        return answer(kw) if callable(answer) else answer

    def __getattr__(self, name):
        return FakeProxmox.Path(self, [name])


class HttpError(Exception):
    def __init__(self, status_code, text="boom"):
        super().__init__(text)
        self.status_code = status_code


@pytest.fixture
def alpha():
    return Server("alpha", "Alpha", "192.0.2.10", 8006, "pve-alpha", "bot@pve", password="pw-1",
                  vmid_start=1001, rdp_port_start=50001, vm_count=3)


@pytest.fixture
def beta():
    return Server("beta", "Beta", "198.51.100.20", 8006, "pve-beta", "bot@pve",
                  token_name="tg", token_value="tok-2")


def vm_rows(*items):
    """items: (vmid, name, status, uptime_seconds)"""
    return [{"vmid": v, "name": n, "status": s, "uptime": u} for v, n, s, u in items]
