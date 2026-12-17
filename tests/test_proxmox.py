import pytest

from proxmox_bot.proxmox import ProxmoxClient, ProxmoxError
from tests.conftest import FakeProxmox, HttpError, vm_rows


def client(server, fake, made=None):
    def factory(_server):
        if made is not None:
            made.append(1)
        return fake
    return ProxmoxClient(server, factory, sleep=lambda s: None)


def test_list_vms_uses_api_uptime_and_sorts(alpha):
    fake = FakeProxmox({("GET", "nodes/pve-alpha/qemu"): vm_rows((1002, "b", "stopped", 0), (1001, "a", "running", 90000))})
    vms = client(alpha, fake).list_vms()
    assert [v.vmid for v in vms] == [1001, 1002]
    assert vms[0].uptime_s == 90000 and vms[0].running and not vms[1].running


def test_unnamed_vm_gets_a_name(alpha):
    fake = FakeProxmox({("GET", "nodes/pve-alpha/qemu"): [{"vmid": 7, "status": "running"}]})
    assert client(alpha, fake).list_vms()[0].name == "VM-7"


def test_actions_use_graceful_endpoints(alpha):
    fake = FakeProxmox()
    c = client(alpha, fake)
    c.vm_action(1001, "start")
    c.vm_action(1001, "shutdown")
    c.vm_action(1001, "reboot")
    assert fake.calls == [
        ("POST", "nodes/pve-alpha/qemu/1001/status/start", {}),
        ("POST", "nodes/pve-alpha/qemu/1001/status/shutdown", {"timeout": 60, "forceStop": 1}),
        ("POST", "nodes/pve-alpha/qemu/1001/status/reboot", {"timeout": 60}),
    ]
    assert not any("reset" in call[1] for call in fake.calls)


def test_unknown_action_is_refused(alpha):
    with pytest.raises(ProxmoxError):
        client(alpha, FakeProxmox()).vm_action(1, "format")


def test_reconnects_once_after_expired_login(alpha):
    made = []
    fake = FakeProxmox({("GET", "nodes/pve-alpha/qemu"): []},
                       errors={"nodes/pve-alpha/qemu": [HttpError(401)]})
    assert client(alpha, fake, made).list_vms() == []
    assert len(made) == 2


def test_other_failures_are_not_retried_and_hide_details(alpha):
    fake = FakeProxmox(errors={"nodes/pve-alpha/qemu/1/status/shutdown": [HttpError(500, "secret-host exploded")]})
    made = []
    with pytest.raises(ProxmoxError) as info:
        client(alpha, fake, made).vm_action(1, "shutdown")
    assert "secret-host" not in str(info.value)
    assert len(fake.calls) == 1  # the action is never repeated


def test_connection_failure_in_factory_becomes_proxmox_error(alpha):
    def broken(_s):
        raise ConnectionError("192.0.2.10 refused")
    with pytest.raises(ProxmoxError) as info:
        ProxmoxClient(alpha, broken).list_vms()
    assert "192.0.2.10" not in str(info.value)


def test_windows_update_sends_a_command_list(alpha):
    fake = FakeProxmox()
    client(alpha, fake).windows_update(1001)
    method, path, kw = fake.calls[0]
    assert path == "nodes/pve-alpha/qemu/1001/agent/exec"
    assert kw["command"][0] == "powershell.exe" and "-AutoReboot" in kw["command"][-1]


def test_windows_update_failure_mentions_the_agent(alpha):
    fake = FakeProxmox(errors={"nodes/pve-alpha/qemu/1/agent/exec": [HttpError(500)]})
    with pytest.raises(ProxmoxError, match="Guest Agent"):
        client(alpha, fake).windows_update(1)


def test_available_updates_refreshes_waits_and_lists(alpha):
    fake = FakeProxmox({
        ("POST", "nodes/pve-alpha/apt/update"): "UPID:pve-alpha:1:2:3:aptupdate::root@pam:",
        ("GET", "nodes/pve-alpha/tasks/UPID:pve-alpha:1:2:3:aptupdate::root@pam:/status"): {"status": "stopped", "exitstatus": "OK"},
        ("GET", "nodes/pve-alpha/apt/update"): [
            {"Package": "pve-manager", "Version": "9.1", "OldVersion": "9.0"}, {"Title": "no package field"}],
    })
    pkgs = client(alpha, fake).available_updates()
    assert [(p.name, p.old_version, p.new_version) for p in pkgs] == [("pve-manager", "9.0", "9.1")]
    assert not any("upgrade" in c[1] for c in fake.calls)


def test_failed_refresh_task_is_an_error(alpha):
    fake = FakeProxmox({
        ("POST", "nodes/pve-alpha/apt/update"): "UPID:x",
        ("GET", "nodes/pve-alpha/tasks/UPID:x/status"): {"status": "stopped", "exitstatus": "ERROR"},
    })
    with pytest.raises(ProxmoxError):
        client(alpha, fake).available_updates()


def test_reboot_node(alpha):
    fake = FakeProxmox()
    client(alpha, fake).reboot_node()
    assert fake.calls == [("POST", "nodes/pve-alpha/status", {"command": "reboot"})]
