# Proxmox Bot

A Telegram bot for operating a few Proxmox VE servers that host many Windows virtual machines (for example remote desktops for a team). It lists the machines, shows who works on each one, warns about machines that have been running for too long, and starts, shuts down or reboots them from a chat.

> Written against the documented Proxmox VE API, but **not yet run against a real Proxmox server**. The unit and flow tests use a fake API. Try it on a test server first. See [What is verified](#what-is-verified).

## Features

- Several servers, one selected per user (one person's choice never changes another person's buttons)
- Machine list with pages, status and real uptime read from the API
- Optional names of the people behind the machines, from a CSV file or a Google Sheet
- Single machine: start, shut down (guest shutdown, forced after 60 s), reboot, run Windows Update
- Admins only: start / shut down / reboot all machines of a server, reboot machines with a long uptime on every server, reboot a whole server
- Every dangerous action asks for confirmation; the confirmation button works once, only for the person who asked, and expires
- Alerts to a chat when machines run longer than N days (with a cooldown, so the same machine is not reported every check)
- Optional weekly Windows Update of all running machines (off by default)
- Shows the available package updates of a server (see the limit below)

## Access

Nobody can use the bot until their Telegram id is listed. Send `/myid` to the bot to learn yours.

| Role | `.env` | May |
|---|---|---|
| Operator | `ALLOWED_USER_IDS` | browse, start, shut down, reboot one machine, Windows Update of one machine |
| Admin | `ADMIN_USER_IDS` | everything above, plus mass actions and whole-server reboot |

In a group chat the bot stays silent for strangers.

## Install

Python 3.11 or newer.

```bash
pip install -r requirements.txt
cp .env.example .env              # fill in BOT_TOKEN, user ids and the secrets
cp servers.example.toml servers.toml   # describe your servers
python -m proxmox_bot
```

Or with Docker, see the comment in the `Dockerfile`.

## Configuration

`servers.toml` has one `[[server]]` table per Proxmox host. Secrets are not stored there: `token_value_env` or `password_env` name an environment variable that lives in `.env`. See `servers.example.toml`.

All other settings are environment variables, documented in `.env.example`.

### A restricted API token (recommended)

Do not give the bot `root@pam`. In Proxmox create a user, for instance `botuser@pve`, and an API token for it (Datacenter > Permissions > API Tokens). Give the user a role that can do what the bot does:

- `VM.Audit`, `VM.PowerMgmt` on `/vms` (list, start, shut down, reboot)
- `VM.Monitor` / guest agent permission on `/vms`, only if you use Windows Update
- `Sys.Audit` and `Sys.Modify` on `/nodes/<node>`, only if you use the package-updates screen (refreshing the package index needs `Sys.Modify`)
- `Sys.PowerMgmt` on `/nodes/<node>`, only if admins should reboot a whole server

Permission names differ a little between Proxmox versions: check the "Permissions" documentation of your version.

### Who works on which machine

If the machines are reached on RDP ports (one port per machine), set `vmid_start`, `rdp_port_start` and `vm_count` for the server. The bot builds `host:port` for each machine and looks it up in the table.

```csv
endpoint,name
192.0.2.10:50001,Anna Kovalenko
```

`LABELS_SOURCE=csv` reads `labels.csv`. `LABELS_SOURCE=sheets` reads a Google Sheet (columns: endpoint, name) through a service account, optionally acting as a delegated user. Rows named `free` are ignored. Without a table the machines show their Proxmox names.

## What is verified

Checked in tests (61 of them, no network, no real Proxmox):

- configuration parsing and its error messages
- the Proxmox client against a fake API: which endpoints are called with which parameters, one reconnect on an expired login, no repeat of an action that may have happened
- the service layer: cache, mass actions touch only machines in the right state, an unreachable server does not hide the others, alert cooldown
- the whole button flow through the Telegram handlers: access checks, admin-only actions forged by hand, confirmation single-use / per-user / expiry, per-user server choice, callback data under Telegram's 64-byte limit

Not verified against a real server. These come from the Proxmox documentation or from memory and may need adjusting:

- the `uptime` field in the VM list (`GET /nodes/{node}/qemu`)
- running a program in the guest: `POST .../agent/exec` with `command` as a list, and the PSWindowsUpdate module being present in the guest
- the field names of the package list (`Package`, `Version`, `OldVersion`)
- the task status path used to wait for the package-index refresh

Known limit: **Proxmox has no API call that installs host updates.** The bot refreshes the index and shows what is available; install with `apt full-upgrade` on the server or in the web interface.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

## Security notes

- Secrets live only in `.env` / environment variables. `.env`, `servers.toml` and `labels.csv` are in `.gitignore`.
- Certificate checks are on by default; turn them off per server (`verify_ssl = false`) only for a self-signed certificate on a trusted network.
- The log never contains tokens: the HTTP libraries that print request URLs are silenced, and error details from Proxmox go to the log only, never to the chat.
- If a bot token or password ever appears in a chat, a screenshot or a repository, revoke it (`/revoke` in @BotFather, new Proxmox token).

## Layout

```
proxmox_bot/
  config.py     settings and servers.toml
  proxmox.py    one server's API (blocking)
  service.py    the fleet: cache, actions, alert tracker
  labels.py     names of the people behind the machines
  access.py     operators and admins
  confirm.py    single-use confirmations
  ui.py         screens and buttons (no Telegram imports)
  handlers.py   commands and buttons
  scheduler.py  uptime alerts and weekly update
tests/
```

