from datetime import datetime, time
from zoneinfo import ZoneInfo

from proxmox_bot.access import Access
from proxmox_bot.confirm import ConfirmStore, Pending
from proxmox_bot.labels import Labels, load_labels_csv
from proxmox_bot.scheduler import next_weekly_run
from proxmox_bot.service import AlertTracker, VmView
from proxmox_bot.proxmox import Vm
from proxmox_bot.ui import format_uptime


def test_access_levels():
    a = Access(frozenset({1, 9}), frozenset({9}))
    assert a.can_use(1) and not a.is_admin(1) and a.is_admin(9)
    assert not a.can_use(2) and not a.can_use(None)
    assert not Access(frozenset(), frozenset()).can_use(1)  # empty lists mean nobody


def test_confirmation_is_single_use_user_bound_and_expires():
    now = [0.0]
    store = ConfirmStore(60, clock=lambda: now[0])
    p = Pending("vm_reboot", "alpha", 1, "x")
    t = store.create(5, p)
    assert store.take(t, 6) is None          # someone else cannot use it
    assert store.take(t, 5) == p
    assert store.take(t, 5) is None          # used once
    t2 = store.create(5, p)
    now[0] = 61
    assert store.take(t2, 5) is None         # expired
    t3 = store.create(5, p)
    store.discard(t3, 5)
    assert store.take(t3, 5) is None


def test_callback_data_fits_telegram_limit():
    token = ConfirmStore(60).create(1, Pending("k", "s", None, ""))
    assert len(f"ok:{token}".encode()) <= 64


def test_labels_skip_free_and_junk():
    labels = Labels.from_rows([["1.2.3.4:50001", "Anna"], ["1.2.3.4:50002", "free"], ["1.2.3.4:50003", "#N/A"],
                               ["endpoint", "name"], ["1.2.3.4:x", "Bad"], ["lonely"], ["1.2.3.4:50004", " "]])
    assert labels.by_endpoint == {"1.2.3.4:50001": "Anna"}
    assert labels.get(None) is None and len(labels) == 1


def test_labels_csv_with_bom(tmp_path):
    f = tmp_path / "l.csv"
    f.write_bytes("\ufeffendpoint,name\n192.0.2.10:50001,Ліна\n".encode("utf-8"))
    assert load_labels_csv(f).get("192.0.2.10:50001") == "Ліна"


def test_next_weekly_run():
    tz = ZoneInfo("Europe/Kyiv")
    sunday_3 = time(3, 0)
    # Wednesday -> the coming Sunday
    assert next_weekly_run(datetime(2026, 12, 16, 12, 0, tzinfo=tz), "sunday", sunday_3) == datetime(2026, 12, 20, 3, 0, tzinfo=tz)
    # Sunday before the time -> the same day
    assert next_weekly_run(datetime(2026, 12, 20, 1, 0, tzinfo=tz), "sunday", sunday_3) == datetime(2026, 12, 20, 3, 0, tzinfo=tz)
    # Sunday at the exact time or later -> a week on
    assert next_weekly_run(datetime(2026, 12, 20, 3, 0, tzinfo=tz), "sunday", sunday_3) == datetime(2026, 12, 27, 3, 0, tzinfo=tz)
    assert next_weekly_run(datetime(2026, 12, 20, 9, 0, tzinfo=tz), "sunday", sunday_3) == datetime(2026, 12, 27, 3, 0, tzinfo=tz)


def test_alert_cooldown(alpha):
    now = [0.0]
    tracker = AlertTracker(60, clock=lambda: now[0])
    v = VmView(alpha, Vm(1, "a", "running", 10**6), "Anna")
    assert tracker.fresh([v]) == [v]
    now[0] = 600
    assert tracker.fresh([v]) == []          # still cooling down
    now[0] = 3601
    assert tracker.fresh([v]) == [v]


def test_format_uptime():
    assert format_uptime(8 * 86400 + 5 * 3600) == "8 д 5 ч"
    assert format_uptime(3 * 3600) == "3 ч"
    assert format_uptime(90) == "1 мин"
