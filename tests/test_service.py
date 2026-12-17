import asyncio

import pytest

from proxmox_bot.confirm import Pending
from proxmox_bot.labels import Labels
from proxmox_bot.proxmox import ProxmoxClient
from proxmox_bot.service import ACTIONS, Fleet
from tests.conftest import FakeProxmox, HttpError, vm_rows

DAY = 86400


def run(coro):
    return asyncio.run(coro)


def make(alpha, beta, a_vms, b_vms=(), labels=None, ttl=60, clock=None, a_errors=None):
    fa = FakeProxmox({("GET", "nodes/pve-alpha/qemu"): vm_rows(*a_vms)}, errors=a_errors)
    fb = FakeProxmox({("GET", "nodes/pve-beta/qemu"): vm_rows(*b_vms)})
    clients = [ProxmoxClient(alpha, lambda s: fa), ProxmoxClient(beta, lambda s: fb)]
    kwargs = {"clock": clock} if clock else {}
    fleet = Fleet(clients, labels or Labels(), ttl, uptime_days=7, pause=0, **kwargs)
    return fleet, fa, fb


def test_labels_replace_vm_names(alpha, beta):
    fleet, *_ = make(alpha, beta, [(1001, "win-1", "running", 5), (1002, "win-2", "running", 5)],
                     labels=Labels({"192.0.2.10:50001": "Anna"}))
    views = run(fleet.vms("alpha"))
    assert [v.label for v in views] == ["Anna", "win-2"]


def test_vm_list_is_cached_then_expires(alpha, beta):
    now = [0.0]
    fleet, fa, _ = make(alpha, beta, [(1001, "a", "running", 5)], clock=lambda: now[0])
    run(fleet.vms("alpha")); run(fleet.vms("alpha"))
    assert len(fa.calls) == 1
    now[0] = 61
    run(fleet.vms("alpha"))
    assert len(fa.calls) == 2
    run(fleet.vms("alpha", force=True))
    assert len(fa.calls) == 3


def test_action_invalidates_cache(alpha, beta):
    fleet, fa, _ = make(alpha, beta, [(1001, "a", "running", 5)])
    run(fleet.vms("alpha"))
    run(fleet.execute(Pending("vm_reboot", "alpha", 1001, "")))
    run(fleet.vms("alpha"))
    assert [c[0] for c in fa.calls].count("GET") == 2


def test_mass_shutdown_touches_only_running(alpha, beta):
    fleet, fa, _ = make(alpha, beta, [(1001, "a", "running", 5), (1002, "b", "stopped", 0), (1003, "c", "running", 9)])
    text = run(fleet.execute(Pending("mass_shutdown", "alpha", None, "")))
    posts = [c[1] for c in fa.calls if c[0] == "POST"]
    assert posts == ["nodes/pve-alpha/qemu/1001/status/shutdown", "nodes/pve-alpha/qemu/1003/status/shutdown"]
    assert "2" in text


def test_mass_start_touches_only_stopped(alpha, beta):
    fleet, fa, _ = make(alpha, beta, [(1001, "a", "running", 5), (1002, "b", "stopped", 0)])
    run(fleet.execute(Pending("mass_start", "alpha", None, "")))
    assert [c[1] for c in fa.calls if c[0] == "POST"] == ["nodes/pve-alpha/qemu/1002/status/start"]


def test_mass_action_reports_failures_and_continues(alpha, beta):
    fleet, fa, _ = make(alpha, beta, [(1001, "a", "running", 5), (1002, "b", "running", 5)], labels=Labels({"192.0.2.10:50001": "Anna"}),
                        a_errors={"nodes/pve-alpha/qemu/1001/status/reboot": [HttpError(500, "internal host details")]})
    text = run(fleet.execute(Pending("mass_reboot", "alpha", None, "")))
    assert "Anna" in text and "internal host details" not in text
    assert "nodes/pve-alpha/qemu/1002/status/reboot" in [c[1] for c in fa.calls]


def test_high_uptime_spans_servers_and_skips_unreachable(alpha, beta):
    fleet, fa, fb = make(alpha, beta, [(1001, "a", "running", 8 * DAY), (1002, "b", "running", 2 * DAY), (1003, "c", "stopped", 0)],
                         b_vms=[(2001, "d", "running", 30 * DAY)])
    found = run(fleet.high_uptime(7))
    assert sorted(v.vm.vmid for v in found) == [1001, 2001]
    fa.errors["nodes/pve-alpha/qemu"] = [HttpError(500)] * 3
    assert [v.vm.vmid for v in run(fleet.high_uptime(7))] == [2001]  # alpha down, beta still reported


def test_reboot_high_reboots_only_long_running(alpha, beta):
    fleet, fa, fb = make(alpha, beta, [(1001, "a", "running", 8 * DAY), (1002, "b", "running", DAY)], b_vms=[(2001, "d", "running", 9 * DAY)])
    text = run(fleet.execute(Pending("reboot_high", "alpha", None, "")))
    assert [c[1] for c in fa.calls if c[0] == "POST"] == ["nodes/pve-alpha/qemu/1001/status/reboot"]
    assert [c[1] for c in fb.calls if c[0] == "POST"] == ["nodes/pve-beta/qemu/2001/status/reboot"]
    assert "2" in text


def test_reboot_high_with_nothing_to_do(alpha, beta):
    fleet, fa, fb = make(alpha, beta, [(1001, "a", "running", DAY)])
    assert "Нет машин" in run(fleet.execute(Pending("reboot_high", "alpha", None, "")))
    assert not [c for c in fa.calls + fb.calls if c[0] == "POST"]


def test_windows_update_all_only_running(alpha, beta):
    fleet, fa, fb = make(alpha, beta, [(1001, "a", "running", 5), (1002, "b", "stopped", 0)], b_vms=[(2001, "d", "running", 5)])
    report = run(fleet.windows_update_all())
    assert report.done == 2 and not report.failed
    execs = [c[1] for c in fa.calls + fb.calls if c[1].endswith("agent/exec")]
    assert sorted(execs) == ["nodes/pve-alpha/qemu/1001/agent/exec", "nodes/pve-beta/qemu/2001/agent/exec"]


def test_failure_message_never_leaks_details(alpha, beta):
    fleet, *_ = make(alpha, beta, [(1001, "a", "running", 5)],
                     a_errors={"nodes/pve-alpha/qemu/1001/status/shutdown": [HttpError(500, "token=abc")]})
    text = run(fleet.execute(Pending("vm_shutdown", "alpha", 1001, "")))
    assert text.startswith("Ошибка") and "abc" not in text


def test_every_destructive_action_is_registered():
    for kind in ("vm_shutdown", "vm_reboot", "node_reboot", "mass_shutdown", "mass_reboot", "mass_start", "reboot_high"):
        assert kind in ACTIONS
    # whole-server and mass actions are admin-only; single-VM ones are not
    assert all(ACTIONS[k].admin_only for k in ("node_reboot", "mass_shutdown", "mass_reboot", "mass_start", "reboot_high"))
    assert not any(ACTIONS[k].admin_only for k in ("vm_shutdown", "vm_reboot", "vm_winupdate"))
