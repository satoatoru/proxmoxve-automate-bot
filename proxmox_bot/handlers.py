"""Telegram side: commands, buttons, access checks."""

from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from . import ui
from .access import Access
from .config import Server, Settings
from .confirm import ConfirmStore, Pending
from .labels import Labels
from .proxmox import ProxmoxError
from .service import ACTIONS, Fleet

log = logging.getLogger(__name__)
VM_ACTIONS = {"vm_shutdown", "vm_reboot", "vm_winupdate"}


def markup(view: ui.View) -> Optional[InlineKeyboardMarkup]:
    if not view.rows:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(text, callback_data=data) for text, data in row]
                                 for row in view.rows])


class Handlers:
    def __init__(self, settings: Settings, fleet: Fleet, access: Access, confirm: ConfirmStore,
                 reload_labels: Callable[[], Labels]) -> None:
        self.settings = settings
        self.fleet = fleet
        self.access = access
        self.confirm = confirm
        self.reload_labels = reload_labels

    # ---- helpers

    def _server(self, context: ContextTypes.DEFAULT_TYPE) -> Server:
        """The server this user has selected. It is per user: one person's choice must not move
        another person's buttons."""
        server = self.fleet.server(context.user_data.get("server", ""))
        return server or self.fleet.servers[0]

    async def _allowed(self, update: Update) -> bool:
        user = update.effective_user
        if self.access.can_use(user.id if user else None):
            return True
        log.warning("Refused user %s", user.id if user else None)
        if update.callback_query:
            await update.callback_query.answer("Нет доступа", show_alert=True)
        elif update.effective_chat and update.effective_chat.type == "private":
            await update.effective_message.reply_text(
                f"Нет доступа. Ваш id: {user.id if user else '?'}")
        return False  # in a group a stranger gets no answer at all

    async def _show(self, update: Update, view: ui.View) -> None:
        query = update.callback_query
        try:
            if query:
                await query.edit_message_text(view.text, reply_markup=markup(view))
            else:
                await update.effective_message.reply_text(view.text, reply_markup=markup(view))
        except BadRequest as exc:
            if "not modified" not in str(exc).lower():  # pressing "refresh" on an unchanged screen
                raise

    def _back(self, text: str) -> ui.View:
        return ui.View(text, ui.rows([("В меню", "menu")]))

    # ---- commands

    async def myid(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(f"Ваш id: {update.effective_user.id}")

    async def menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._show_menu(update, context)

    async def vms(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._show_vms(update, context, 0)

    async def uptime(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._show_uptime(update, context)

    async def servers(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._show(update, ui.servers_menu(self.fleet.servers, self._server(context).id))

    async def updates(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._show_node(update, context)

    async def info(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._show_info(update)

    # ---- screens that need data

    async def _show_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._show(update, ui.main_menu(self._server(context), self.access.is_admin(update.effective_user.id)))

    async def _show_vms(self, update: Update, context: ContextTypes.DEFAULT_TYPE, page: int,
                        force: bool = False) -> None:
        server = self._server(context)
        try:
            views = await self.fleet.vms(server.id, force)
        except ProxmoxError as exc:
            await self._show(update, self._back(f"{server.name}: {exc}"))
            return
        await self._show(update, ui.vm_list(server, views, page, self.settings.vms_per_page,
                                            self.settings.uptime_alert_days))

    async def _show_uptime(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        server = self._server(context)
        try:
            views = await self.fleet.vms(server.id)
        except ProxmoxError as exc:
            await self._show(update, self._back(f"{server.name}: {exc}"))
            return
        await self._show(update, ui.uptime_view(server, views, self.settings.uptime_alert_days,
                                                self.access.is_admin(update.effective_user.id)))

    async def _show_node(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        server = self._server(context)
        await self._show(update, ui.View(f"Проверяю обновления на {server.name}..."))
        packages, error = None, None
        try:
            packages = await self.fleet.updates(server.id)
        except ProxmoxError as exc:
            error = str(exc)
        await self._show(update, ui.node_view(server, packages, error, self.access.is_admin(update.effective_user.id)))

    async def _show_info(self, update: Update) -> None:
        s = self.settings
        auto = f"{s.auto_update_weekday} {s.auto_update_time:%H:%M} ({s.timezone.key})" if s.auto_update_enabled else None
        await self._show(update, ui.info_view(len(self.fleet.servers), s.uptime_alert_days, auto))

    async def _show_labels(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        server = self._server(context)
        entries = []
        for key, label in self.fleet.labels.by_endpoint.items():
            host, _, port = key.rpartition(":")
            if host == server.host:
                entries.append((int(port), label))
        await self._show(update, ui.labels_view(server, sorted(entries), len(self.fleet.labels)))

    # ---- buttons

    async def button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not await self._allowed(update):
            return
        await query.answer()
        parts = (query.data or "").split(":")
        action, args = parts[0], parts[1:]
        is_admin = self.access.is_admin(update.effective_user.id)
        server = self._server(context)

        if action == "menu":
            await self._show_menu(update, context)
        elif action == "servers":
            await self._show(update, ui.servers_menu(self.fleet.servers, server.id))
        elif action == "sel" and args and self.fleet.server(args[0]):
            context.user_data["server"] = args[0]
            await self._show_menu(update, context)
        elif action == "vms":
            await self._show_vms(update, context, int(args[0]) if args and args[0].isdigit() else 0)
        elif action == "vmr":
            await self._show_vms(update, context, 0, force=True)
        elif action == "vm" and args and args[0].isdigit():
            await self._vm(update, server, int(args[0]))
        elif action == "start" and args and args[0].isdigit():
            await self._start(update, server, int(args[0]))
        elif action == "uptime":
            await self._show_uptime(update, context)
        elif action == "mass" and is_admin:
            await self._show(update, ui.mass_menu(server))
        elif action == "node":
            await self._show_node(update, context)
        elif action == "map":
            await self._show_labels(update, context)
        elif action == "maprl":
            await self._reload_labels(update, context)
        elif action == "info":
            await self._show_info(update)
        elif action == "ask" and len(args) == 2 and args[1].isdigit():
            await self._ask(update, server, args[0], int(args[1]), is_admin)
        elif action == "ok" and args:
            await self._confirmed(update, args[0], is_admin)
        elif action == "no":
            if args:
                self.confirm.discard(args[0], update.effective_user.id)
            await self._show_menu(update, context)
        else:
            await self._show(update, self._back("Эта кнопка больше не работает"))

    async def _vm(self, update: Update, server: Server, vmid: int) -> None:
        try:
            view = await self.fleet.find_vm(server.id, vmid, force=True)
        except ProxmoxError as exc:
            await self._show(update, self._back(f"{server.name}: {exc}"))
            return
        if view is None:
            await self._show(update, ui.View("Машина не найдена", ui.rows([("К списку", "vms:0")])))
            return
        await self._show(update, ui.vm_detail(view, self.settings.uptime_alert_days))

    async def _start(self, update: Update, server: Server, vmid: int) -> None:
        try:
            await self.fleet.start_vm(server.id, vmid)
            text = "Включение запущено"
        except ProxmoxError as exc:
            text = f"Ошибка: {exc}"
        await self._show(update, ui.View(text, ui.rows([("К машине", f"vm:{vmid}")], [("К списку", "vms:0")])))

    async def _ask(self, update: Update, server: Server, kind: str, vmid: int, is_admin: bool) -> None:
        spec = ACTIONS.get(kind)
        if spec is None or (spec.admin_only and not is_admin):
            await update.callback_query.answer("Недостаточно прав", show_alert=True)
            return
        label = None
        if kind in VM_ACTIONS:
            try:
                view = await self.fleet.find_vm(server.id, vmid)
            except ProxmoxError as exc:
                await self._show(update, self._back(str(exc)))
                return
            if view is None:
                await self._show(update, self._back("Машина не найдена"))
                return
            label = f"{view.label} (VMID {vmid})"
        pending = Pending(kind, server.id, vmid if kind in VM_ACTIONS else None,
                          ui.describe_action(kind, server, label))
        token = self.confirm.create(update.effective_user.id, pending)
        await self._show(update, ui.confirm_view(pending.description, token))

    async def _confirmed(self, update: Update, token: str, is_admin: bool) -> None:
        pending = self.confirm.take(token, update.effective_user.id)
        if pending is None:
            await self._show(update, self._back("Подтверждение устарело. Начните заново."))
            return
        spec = ACTIONS.get(pending.kind)
        if spec is None or (spec.admin_only and not is_admin):
            await self._show(update, self._back("Недостаточно прав"))
            return
        log.info("User %s runs %s on %s/%s", update.effective_user.id, pending.kind,
                 pending.server_id, pending.vmid)
        await self._show(update, ui.View("Выполняю..."))
        result = await self.fleet.execute(pending)
        back = ui.rows([("К списку", "vms:0")], [("В меню", "menu")]) if pending.vmid else ui.rows([("В меню", "menu")])
        await self._show(update, ui.View(result, back))

    async def _reload_labels(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            self.fleet.labels = await asyncio.to_thread(self.reload_labels)
        except Exception as exc:
            log.error("Could not reload labels: %s", type(exc).__name__)
            await self._show(update, self._back("Не удалось перечитать таблицу"))
            return
        await self._show_labels(update, context)


def register(application: Application, handlers: Handlers) -> None:
    for command, callback in (("start", handlers.menu), ("menu", handlers.menu), ("vms", handlers.vms),
                              ("uptime", handlers.uptime), ("servers", handlers.servers),
                              ("updates", handlers.updates), ("info", handlers.info),
                              ("myid", handlers.myid)):
        application.add_handler(CommandHandler(command, callback))
    application.add_handler(CallbackQueryHandler(handlers.button))
