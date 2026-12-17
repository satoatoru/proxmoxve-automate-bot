"""Background jobs, as plain asyncio tasks on the bot's own event loop (no extra threads)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from typing import Awaitable, Callable, Sequence

from .config import WEEKDAYS, Settings
from .service import AlertTracker, Fleet, VmView
from .ui import format_uptime

log = logging.getLogger(__name__)
Send = Callable[[str], Awaitable[None]]


def next_weekly_run(now: datetime, weekday: str, at: time) -> datetime:
    """The next moment that is `weekday` at `at` in now's time zone; strictly after `now`."""
    target = WEEKDAYS.index(weekday)
    days_ahead = (target - now.weekday()) % 7
    candidate = datetime.combine((now + timedelta(days=days_ahead)).date(), at, tzinfo=now.tzinfo)
    if candidate <= now:
        candidate = datetime.combine((now + timedelta(days=days_ahead + 7)).date(), at, tzinfo=now.tzinfo)
    return candidate


def uptime_alert_text(views: Sequence[VmView], days: int) -> str:
    lines = [f"Машины, которые работают дольше {days} дн.:", ""]
    for view in sorted(views, key=lambda v: -v.vm.uptime_s)[:15]:
        lines.append(f"⏰ {view.server.name}: {view.label} - {format_uptime(view.vm.uptime_s)}")
    if len(views) > 15:
        lines.append(f"... и ещё {len(views) - 15}")
    return "\n".join(lines)


async def uptime_alert_loop(fleet: Fleet, tracker: AlertTracker, send: Send, settings: Settings) -> None:
    while True:
        try:
            fresh = tracker.fresh(await fleet.high_uptime(settings.uptime_alert_days))
            if fresh:
                await send(uptime_alert_text(fresh, settings.uptime_alert_days))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("The uptime check failed")  # keep going: the next round may work
        await asyncio.sleep(settings.uptime_check_minutes * 60)


async def weekly_update_loop(fleet: Fleet, send: Send, settings: Settings) -> None:
    while True:
        now = datetime.now(settings.timezone)
        run_at = next_weekly_run(now, settings.auto_update_weekday, settings.auto_update_time)
        await asyncio.sleep((run_at - now).total_seconds())
        try:
            report = await fleet.windows_update_all()
            await send("Еженедельное обновление Windows\n\n" + report.text("Запущено на машинах"))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("The weekly update failed")


def start_background(application, fleet: Fleet, settings: Settings) -> None:
    """Called from post_init. Without an alert chat there is nobody to tell, so no jobs start."""
    chat_id = settings.alert_chat_id
    if not chat_id:
        log.warning("ALERT_CHAT_ID is not set: uptime alerts and weekly updates are off")
        return

    async def send(text: str) -> None:
        try:
            await application.bot.send_message(chat_id, text)
        except Exception as exc:
            log.error("Could not send to the alert chat (%s)", type(exc).__name__)

    tracker = AlertTracker(settings.alert_cooldown_minutes)
    application.create_task(uptime_alert_loop(fleet, tracker, send, settings))
    if settings.auto_update_enabled:
        application.create_task(weekly_update_loop(fleet, send, settings))
        log.info("Weekly Windows update: %s %s", settings.auto_update_weekday, settings.auto_update_time)
