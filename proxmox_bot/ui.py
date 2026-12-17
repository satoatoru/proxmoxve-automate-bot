"""Screens: a text and rows of (button label, callback data). Plain text, no markup to escape.

Callback data is at most 64 bytes, so it carries short codes and ids, never names."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from .proxmox import Package
from .service import ACTIONS, VmView
from .config import Server

Button = tuple[str, str]


@dataclass(frozen=True)
class View:
    text: str
    rows: tuple[tuple[Button, ...], ...] = ()


def rows(*items: Sequence[Button]) -> tuple[tuple[Button, ...], ...]:
    return tuple(tuple(r) for r in items)


def format_uptime(seconds: int) -> str:
    days, rest = divmod(max(seconds, 0), 86400)
    hours = rest // 3600
    if days:
        return f"{days} д {hours} ч"
    return f"{hours} ч" if hours else f"{rest // 60} мин"


def main_menu(server: Server, is_admin: bool) -> View:
    buttons = [
        [("Выбрать сервер", "servers")],
        [("Список машин", "vms:0")],
        [("Аптайм", "uptime")],
        [("Обновления сервера", "node")],
        [("Кто на каких машинах", "map")],
    ]
    if is_admin:
        buttons.insert(2, [("Массовые операции", "mass")])
    buttons.append([("Информация", "info")])
    return View(f"Proxmox Bot\n\nАктивный сервер: {server.name}", rows(*buttons))


def servers_menu(servers: Sequence[Server], active_id: str) -> View:
    buttons = [[(("✅ " if s.id == active_id else "") + s.name, f"sel:{s.id}")] for s in servers]
    buttons.append([("Назад", "menu")])
    return View("Выберите сервер", rows(*buttons))


def vm_list(server: Server, views: Sequence[VmView], page: int, per_page: int, alert_days: int) -> View:
    pages = max(1, -(-len(views) // per_page))
    page = min(max(page, 0), pages - 1)
    buttons: list[list[Button]] = []
    for view in views[page * per_page:(page + 1) * per_page]:
        vm = view.vm
        mark = "🟢" if vm.running else "🔴"
        long_up = " ⏰" if vm.running and vm.uptime_s >= alert_days * 86400 else ""
        buttons.append([(f"{mark} {view.label} ({vm.vmid}){long_up}", f"vm:{vm.vmid}")])
    nav = []
    if page > 0:
        nav.append(("◀️", f"vms:{page - 1}"))
    if page < pages - 1:
        nav.append(("▶️", f"vms:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([("Обновить", "vmr")])
    buttons.append([("Главное меню", "menu")])
    text = (f"Машины на {server.name} (стр. {page + 1}/{pages})\nВсего: {len(views)}\n\n"
            f"⏰ - работает дольше {alert_days} дн.")
    return View(text, rows(*buttons))


def vm_detail(view: VmView, alert_days: int) -> View:
    vm = view.vm
    lines = [view.label, f"Сервер: {view.server.name}", f"VMID: {vm.vmid}",
             f"Имя в Proxmox: {vm.name}" if view.label != vm.name else "",
             f"Статус: {'работает' if vm.running else 'остановлена'}"]
    if vm.running:
        lines.append(f"Аптайм: {format_uptime(vm.uptime_s)}")
        if vm.uptime_s >= alert_days * 86400:
            lines.append("Давно не перезагружалась, стоит перезагрузить")
    buttons: list[list[Button]] = []
    if vm.running:
        buttons.append([("Выключить", f"ask:vm_shutdown:{vm.vmid}")])
        buttons.append([("Перезагрузить", f"ask:vm_reboot:{vm.vmid}")])
        buttons.append([("Обновить Windows", f"ask:vm_winupdate:{vm.vmid}")])
    else:
        buttons.append([("Включить", f"start:{vm.vmid}")])
    buttons.append([("К списку", "vms:0")])
    return View("\n".join(line for line in lines if line), rows(*buttons))


def uptime_view(server: Server, views: Sequence[VmView], alert_days: int, is_admin: bool) -> View:
    running = [v for v in views if v.vm.running]
    long = sorted((v for v in running if v.vm.uptime_s >= alert_days * 86400),
                  key=lambda v: -v.vm.uptime_s)
    normal = [v for v in running if v.vm.uptime_s < alert_days * 86400]
    text = [f"Аптайм на {server.name}", ""]
    if long:
        text.append(f"Дольше {alert_days} дн.:")
        text += [f"⚠️ {v.label}: {format_uptime(v.vm.uptime_s)}" for v in long[:15]]
        text.append("")
    if normal:
        text.append("В норме:")
        text += [f"✅ {v.label}: {format_uptime(v.vm.uptime_s)}" for v in normal[:20]]
    if not running:
        text.append("Нет работающих машин")
    buttons: list[list[Button]] = []
    if is_admin:
        buttons.append([(f"Перезагрузить все дольше {alert_days} дн.", "ask:reboot_high:0")])
    buttons.append([("Назад", "menu")])
    return View("\n".join(text), rows(*buttons))


def mass_menu(server: Server) -> View:
    return View(f"Массовые операции на {server.name}", rows(
        [("Включить все остановленные", "ask:mass_start:0")],
        [("Выключить все работающие", "ask:mass_shutdown:0")],
        [("Перезагрузить все работающие", "ask:mass_reboot:0")],
        [("Назад", "menu")],
    ))


def node_view(server: Server, packages: Optional[Sequence[Package]], error: Optional[str],
              is_admin: bool) -> View:
    if error:
        text = f"Обновления на {server.name}\n\n{error}"
    elif not packages:
        text = f"На {server.name} нет доступных обновлений"
    else:
        lines = [f"Доступно обновлений на {server.name}: {len(packages)}", ""]
        lines += [f"• {p.name}: {p.old_version} -> {p.new_version}" for p in packages[:12]]
        if len(packages) > 12:
            lines.append(f"... и ещё {len(packages) - 12}")
        lines += ["", "Бот только показывает список: Proxmox не умеет устанавливать обновления через API.",
                  "Установите их на самом сервере (apt full-upgrade) или в веб-интерфейсе."]
        text = "\n".join(lines)
    buttons: list[list[Button]] = [[("Проверить снова", "node")]]
    if is_admin:
        buttons.append([("Перезагрузить сервер", "ask:node_reboot:0")])
    buttons.append([("Назад", "menu")])
    return View(text, rows(*buttons))


def confirm_view(description: str, token: str) -> View:
    return View(f"Подтвердите действие:\n\n{description}", rows(
        [("Да, выполнить", f"ok:{token}")], [("Отмена", "no")]))


def labels_view(server: Server, entries: Sequence[tuple[int, str]], total: int) -> View:
    if entries:
        text = f"Соответствие для {server.name} ({len(entries)} из {total} записей)\n\n"
        text += "\n".join(f"• порт {port}: {label}" for port, label in entries[:40])
    else:
        text = f"Для {server.name} нет записей о том, кто на каких машинах"
    return View(text, rows([("Перечитать", "maprl")], [("Назад", "menu")]))


def info_view(server_count: int, alert_days: int, auto_update: Optional[str]) -> View:
    update = f"Автообновление Windows: {auto_update}" if auto_update else "Автообновление Windows: выключено"
    return View(
        "Информация\n\n"
        f"Серверов: {server_count}\n"
        f"Предупреждение об аптайме: от {alert_days} дн.\n{update}\n\n"
        "Команды: /menu /vms /uptime /servers /updates /info",
        rows([("Назад", "menu")]),
    )


def describe_action(kind: str, server: Server, label: Optional[str] = None) -> str:
    spec = ACTIONS[kind]
    target = f"Машина: {label}\n" if label else ""
    scope = "Все серверы" if kind == "reboot_high" else f"Сервер: {server.name}"
    return f"{spec.label}\n{target}{scope}"
