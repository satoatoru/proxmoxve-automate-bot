"""The whole button flow, driven through Handlers with stand-ins for Telegram's objects."""

import asyncio
from types import SimpleNamespace

import pytest
from telegram.ext import Application

from proxmox_bot.access import Access
from proxmox_bot.confirm import ConfirmStore
from proxmox_bot.handlers import Handlers, register
from proxmox_bot.labels import Labels
from proxmox_bot.proxmox import ProxmoxClient
from proxmox_bot.service import Fleet
from tests.conftest import FakeProxmox, HttpError, vm_rows
from proxmox_bot.config import load_settings

OPERATOR, ADMIN, STRANGER = 1, 9, 666


class Screen:
    """What the user currently sees in one chat message."""
    text = ""
    buttons: list = []
    alerts: list


class FakeQuery:
    def __init__(self, screen, data):
        self.data, self.screen = data, screen

    async def answer(self, text=None, show_alert=False):
        self.screen.alerts.append(text)

    async def edit_message_text(self, text, reply_markup=None):
        self.screen.text = text
        self.screen.buttons = [b.callback_data for row in (reply_markup.inline_keyboard if reply_markup else []) for b in row]
        self.screen.labels = [b.text for row in (reply_markup.inline_keyboard if reply_markup else []) for b in row]
        self.screen.history.append(text)


class Chat:
    def __init__(self, user_id, chat_type="private"):
        self.user_id, self.chat_type = user_id, chat_type
        self.screen = Screen()
        self.screen.alerts, self.screen.history, self.screen.buttons = [], [], []
        self.user_data = {}
        self.replies = []

    def _update(self, query=None):
        message = SimpleNamespace(reply_text=self._reply)
        return SimpleNamespace(effective_user=SimpleNamespace(id=self.user_id),
                               effective_chat=SimpleNamespace(type=self.chat_type),
                               effective_message=message, callback_query=query)

    async def _reply(self, text, reply_markup=None):
        self.screen.text = text
        self.replies.append(text)
        self.screen.buttons = [b.callback_data for row in (reply_markup.inline_keyboard if reply_markup else []) for b in row]

    @property
    def ctx(self):
        return SimpleNamespace(user_data=self.user_data)

    def command(self, handler):
        asyncio.run(handler(self._update(), self.ctx))

    def press(self, handlers, data):
        assert data in self.screen.buttons, f"button {data!r} is not on screen: {self.screen.buttons}"
        asyncio.run(handlers.button(self._update(FakeQuery(self.screen, data)), self.ctx))

    def press_raw(self, handlers, data):
        asyncio.run(handlers.button(self._update(FakeQuery(self.screen, data)), self.ctx))


@pytest.fixture
def world(alpha, beta):
    fa = FakeProxmox({("GET", "nodes/pve-alpha/qemu"): vm_rows(
        (1001, "win-1", "running", 9 * 86400), (1002, "win-2", "stopped", 0), (1003, "win-3", "running", 3600))})
    fb = FakeProxmox({("GET", "nodes/pve-beta/qemu"): vm_rows((2001, "b-1", "running", 100))})
    labels = Labels({"192.0.2.10:50001": "Anna Kovalenko"})
    fleet = Fleet([ProxmoxClient(alpha, lambda s: fa), ProxmoxClient(beta, lambda s: fb)], labels, 60, pause=0)
    settings = load_settings({"BOT_TOKEN": "1:x", "ALLOWED_USER_IDS": f"{OPERATOR}", "ADMIN_USER_IDS": f"{ADMIN}"})
    handlers = Handlers(settings, fleet, Access(settings.allowed_user_ids, settings.admin_user_ids),
                        ConfirmStore(60), reload_labels=lambda: Labels({"192.0.2.10:50002": "Ivan"}))
    return SimpleNamespace(handlers=handlers, fa=fa, fb=fb, fleet=fleet)


def posts(fake):
    return [c[1].split("/", 2)[2] for c in fake.calls if c[0] == "POST"]


def test_stranger_is_refused_everywhere(world):
    chat = Chat(STRANGER)
    chat.command(world.handlers.menu)
    assert "Нет доступа" in chat.screen.text and str(STRANGER) in chat.screen.text
    chat.press_raw(world.handlers, "ask:node_reboot:0")
    assert not posts(world.fa) and not posts(world.fb)
    assert chat.screen.alerts[-1] == "Нет доступа"


def test_stranger_in_a_group_gets_no_answer(world):
    chat = Chat(STRANGER, chat_type="supergroup")
    chat.command(world.handlers.menu)
    chat.command(world.handlers.vms)
    assert chat.replies == []


def test_myid_works_for_anyone(world):
    chat = Chat(STRANGER)
    chat.command(world.handlers.myid)
    assert str(STRANGER) in chat.screen.text


def test_browse_and_labels(world):
    chat = Chat(OPERATOR)
    chat.command(world.handlers.menu)
    assert "Alpha" in chat.screen.text
    chat.press(world.handlers, "vms:0")
    assert any("Anna Kovalenko" in label for label in chat.screen.labels)   # the list shows the person, not "win-1"
    assert not any("win-1" in label for label in chat.screen.labels)
    chat.press(world.handlers, "vm:1001")
    assert "Anna Kovalenko" in chat.screen.text and "9 д" in chat.screen.text and "win-1" in chat.screen.text


def test_operator_cannot_see_or_use_admin_buttons(world):
    chat = Chat(OPERATOR)
    chat.command(world.handlers.menu)
    assert "mass" not in chat.screen.buttons
    chat.press_raw(world.handlers, "mass")                      # forged
    assert "Массовые" not in chat.screen.text
    chat.press_raw(world.handlers, "ask:mass_shutdown:0")       # forged
    assert chat.screen.alerts[-1] == "Недостаточно прав"
    chat.press_raw(world.handlers, "ask:node_reboot:0")
    assert not posts(world.fa)


def test_reboot_needs_confirmation_and_runs_once(world):
    chat = Chat(OPERATOR)
    chat.command(world.handlers.menu)
    chat.press(world.handlers, "vms:0")
    chat.press(world.handlers, "vm:1001")
    chat.press(world.handlers, "ask:vm_reboot:1001")
    assert "Подтвердите" in chat.screen.text and not posts(world.fa)   # nothing happened yet
    ok = next(b for b in chat.screen.buttons if b.startswith("ok:"))
    chat.press(world.handlers, ok)
    assert posts(world.fa) == ["qemu/1001/status/reboot"]
    chat.press_raw(world.handlers, ok)                                  # pressing again does nothing
    assert posts(world.fa) == ["qemu/1001/status/reboot"]
    assert "устарело" in chat.screen.text


def test_cancel_discards_the_confirmation(world):
    chat = Chat(OPERATOR)
    chat.command(world.handlers.menu)
    chat.press(world.handlers, "vms:0"); chat.press(world.handlers, "vm:1001")
    chat.press(world.handlers, "ask:vm_shutdown:1001")
    ok = next(b for b in chat.screen.buttons if b.startswith("ok:"))
    chat.press_raw(world.handlers, "no:" + ok[3:])
    chat.press_raw(world.handlers, ok)
    assert not posts(world.fa)


def test_someone_elses_confirmation_does_not_work(world):
    mine, other = Chat(OPERATOR), Chat(ADMIN)
    mine.command(world.handlers.menu); mine.press(world.handlers, "vms:0"); mine.press(world.handlers, "vm:1001")
    mine.press(world.handlers, "ask:vm_shutdown:1001")
    ok = next(b for b in mine.screen.buttons if b.startswith("ok:"))
    other.press_raw(world.handlers, ok)
    assert not posts(world.fa)


def test_start_needs_no_confirmation(world):
    chat = Chat(OPERATOR)
    chat.command(world.handlers.menu); chat.press(world.handlers, "vms:0"); chat.press(world.handlers, "vm:1002")
    chat.press(world.handlers, "start:1002")
    assert posts(world.fa) == ["qemu/1002/status/start"]


def test_unknown_vm_is_handled(world):
    chat = Chat(OPERATOR)
    chat.press_raw(world.handlers, "ask:vm_reboot:4242")
    assert "не найдена" in chat.screen.text and not posts(world.fa)


def test_server_choice_is_per_user(world):
    a, b = Chat(OPERATOR), Chat(ADMIN)
    a.command(world.handlers.menu); b.command(world.handlers.menu)
    a.press(world.handlers, "servers"); a.press(world.handlers, "sel:beta")
    assert "Beta" in a.screen.text
    b.press(world.handlers, "vms:0")
    assert "Alpha" in b.screen.text                                   # unaffected by a's choice
    a.press(world.handlers, "vms:0")
    assert "Beta" in a.screen.text


def test_admin_mass_flow_and_all_servers_reboot(world):
    chat = Chat(ADMIN)
    chat.command(world.handlers.menu)
    chat.press(world.handlers, "mass")
    chat.press(world.handlers, "ask:mass_shutdown:0")
    chat.press(world.handlers, next(b for b in chat.screen.buttons if b.startswith("ok:")))
    assert posts(world.fa) == ["qemu/1001/status/shutdown", "qemu/1003/status/shutdown"]
    assert not posts(world.fb)                                         # only the selected server
    chat.press(world.handlers, "menu")
    chat.press(world.handlers, "uptime")
    chat.press(world.handlers, "ask:reboot_high:0")
    assert "Все серверы" in chat.screen.text


def test_server_failure_shows_a_safe_message(world):
    world.fa.errors["nodes/pve-alpha/qemu"] = [HttpError(500, "192.0.2.10 melted")] * 5
    chat = Chat(OPERATOR)
    chat.command(world.handlers.vms)
    assert "192.0.2.10" not in chat.screen.text and "Alpha" in chat.screen.text


def test_node_updates_view_explains_the_limit(world):
    world.fa.answers[("POST", "nodes/pve-alpha/apt/update")] = None
    world.fa.answers[("GET", "nodes/pve-alpha/apt/update")] = [{"Package": "pve-manager", "Version": "9.1", "OldVersion": "9.0"}]
    chat = Chat(OPERATOR)
    chat.command(world.handlers.updates)
    assert "pve-manager" in chat.screen.text and "не умеет устанавливать" in chat.screen.text


def test_labels_reload(world):
    chat = Chat(OPERATOR)
    chat.command(world.handlers.menu)
    chat.press(world.handlers, "map")
    assert "Anna" in chat.screen.text
    chat.press(world.handlers, "maprl")
    assert "Ivan" in chat.screen.text and "Anna" not in chat.screen.text


def test_stale_button_is_handled(world):
    chat = Chat(OPERATOR)
    chat.press_raw(world.handlers, "garbage:1:2")
    assert "больше не работает" in chat.screen.text


def test_callback_data_never_exceeds_64_bytes(world):
    chat = Chat(ADMIN)
    chat.command(world.handlers.menu)
    seen = set()
    for data in ("vms:0", "vm:1001", "ask:vm_reboot:1001", "servers", "mass", "uptime", "node", "map", "info"):
        chat.press_raw(world.handlers, data)
        seen.update(chat.screen.buttons)
    assert seen and all(len(b.encode()) <= 64 for b in seen)


def test_handlers_register_on_a_real_application(world):
    app = Application.builder().token("123456:TEST").build()
    register(app, world.handlers)
    assert sum(len(group) for group in app.handlers.values()) == 9   # 8 commands + the button handler
