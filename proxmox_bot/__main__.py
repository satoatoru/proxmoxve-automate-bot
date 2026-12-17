import logging
import sys

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application

from .access import Access
from .config import load_servers, load_settings
from .confirm import ConfirmStore
from .handlers import Handlers, register
from .labels import Labels, load_labels
from .proxmox import ProxmoxClient
from .scheduler import start_background
from .service import Fleet

log = logging.getLogger("proxmox_bot")


def main() -> None:
    load_dotenv()
    settings = load_settings()
    handlers_out = [logging.StreamHandler(sys.stdout)]
    if settings.log_file:
        handlers_out.append(logging.FileHandler(settings.log_file, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, handlers=handlers_out,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx logs every request URL, and a Telegram URL contains the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    servers = load_servers(settings.servers_file)
    try:
        labels = load_labels(settings)
        log.info("Loaded %d labels", len(labels))
    except Exception as exc:
        log.error("Could not load labels (%s); machines show their own names", type(exc).__name__)
        labels = Labels()

    fleet = Fleet([ProxmoxClient(s) for s in servers], labels, settings.cache_ttl,
                  uptime_days=settings.uptime_alert_days)
    access = Access(settings.allowed_user_ids, settings.admin_user_ids)
    if not settings.allowed_user_ids:
        log.warning("ALLOWED_USER_IDS and ADMIN_USER_IDS are empty: the bot refuses everyone. "
                    "Send /myid to it and put your id in .env.")
    handlers = Handlers(settings, fleet, access, ConfirmStore(settings.confirm_ttl),
                        reload_labels=lambda: load_labels(settings))

    async def post_init(application: Application) -> None:
        start_background(application, fleet, settings)

    application = (Application.builder().token(settings.bot_token).concurrent_updates(True)
                   .post_init(post_init).build())
    register(application, handlers)
    log.info("Started: %d servers, %d operators, %d admins", len(servers),
             len(settings.allowed_user_ids), len(settings.admin_user_ids))
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
