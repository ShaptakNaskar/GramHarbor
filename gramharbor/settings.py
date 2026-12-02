import asyncio
import time
from importlib.metadata import version

import psutil

from .config import UserError
from .core import arguments
from .health import service_list, snapshot
from .media import QUALITY
from .progress import elapsed, size
from .transfer import telegram_upload_concurrency
from .ui import code, lines, paragraphs


BOUNDS = {
    "concurrency": (1, 8), "progress_seconds": (5, 120), "split_mib": (1, 1900),
    "min_free_mib": (64, 10**6), "media_quality": (360, 2160), "game_timeout": (1, 1440),
    "afk_cooldown": (60, 86400), "telegram_upload_concurrency": (1, 4),
}
FLAGS = {"seed", "cleanup.leech", "cleanup.mirror", "cleanup.media", "afk.groups"}


def install(app):
    async def settings(event, query):
        ui = app.ui
        tokens = arguments(query)
        if not tokens:
            rows = [ui.row(key, telegram_upload_concurrency(app) if key == "telegram_upload_concurrency"
                           else app.db.get(key, "Environment default"))
                    for key in sorted(set(BOUNDS) | FLAGS | {"prefix"})]
            await app.reply(event, paragraphs(ui.header("Settings"), lines(*rows),
                                              ui.command("theme")))
            return
        key, *values = tokens
        if key not in set(BOUNDS) | FLAGS | {"prefix"} or len(values) != 1:
            raise UserError("Use a listed setting and one value, or --reset.")
        value = values[0]
        if value == "--reset":
            app.db.delete(key)
        elif key in BOUNDS:
            low, high = BOUNDS[key]
            if not value.isascii() or not value.isdecimal() or not low <= int(value) <= high:
                raise UserError(f"Enter an integer from {low} to {high}.")
            if key == "media_quality" and int(value) not in QUALITY:
                raise UserError("Choose a supported media quality.")
            app.db.set(key, int(value))
        elif key in FLAGS:
            if value not in {"true", "false"}:
                raise UserError("Enter true or false.")
            app.db.set(key, value == "true")
        else:
            if not value.isascii() or not 1 <= len(value) <= 3 or any(
                char.isalnum() or char.isspace() or not char.isprintable() for char in value
            ):
                raise UserError("Prefix must be 1–3 ASCII punctuation characters.")
            app.db.set(key, value)
        await app.reply(event, app.ui.notice("success", "Setting updated", code(key)))

    async def plugins(event, _):
        ui = app.ui
        categories = sorted({c.category for c in app.registry.commands.values()})
        rows = []
        for category in categories:
            registered = [c for c in app.registry.commands.values() if c.category == category]
            state = ("disabled" if not app.enabled(category) else
                     "available" if any(not c.available or c.available() for c in registered)
                     else "setup required")
            style = {"available": "success", "disabled": "idle", "setup required": "warning"}
            rows.append(ui.row(category.title(), ui.status(style[state], state.capitalize())))
        await app.reply(event, paragraphs(ui.header("Plugins"), lines(*rows)))

    async def toggle(event, name, enabled):
        if name in {"core", "admin"} or name not in {c.category for c in app.registry.commands.values()}:
            raise UserError("Choose a configurable category from plugins.")
        app.db.set("plugin." + name, enabled)
        await plugins(event, "")

    async def enable(event, name):
        await toggle(event, name, True)

    async def disable(event, name):
        await toggle(event, name, False)

    async def uptime(event, _):
        ui = app.ui
        await app.reply(event, paragraphs(ui.header("Uptime"), lines(
            ui.row("GramHarbor", elapsed(asyncio.get_running_loop().time() - app.started)),
            ui.row("Host", elapsed(time.time() - psutil.boot_time())),
        )))

    async def sysinfo(event, _):
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(app.config.state)
        net = psutil.net_io_counters()
        cpu, services = await asyncio.gather(
            asyncio.to_thread(psutil.cpu_percent, 0.25), snapshot(app),
        )
        ui = app.ui
        utilization = lines(
            ui.row("CPU", ui.bar(cpu / 100)),
            ui.row("Memory", ui.bar(memory.percent / 100)),
            ui.row("Storage", ui.bar(disk.percent / 100)),
        )
        host = lines(
            ui.row("Host uptime", elapsed(time.time() - psutil.boot_time())),
            ui.row("Service uptime", elapsed(asyncio.get_running_loop().time() - app.started)),
            ui.row("Active tasks", len(app.db.tasks(active=True, limit=-1))),
            ui.row("Memory in use", f"{size(memory.total - memory.available)} / {size(memory.total)}"),
            ui.row("Storage free", size(disk.free)),
            ui.row("Network total", f"{size(net.bytes_recv)} in · {size(net.bytes_sent)} out")
            if net else None,
        )
        await app.reply(event, paragraphs(ui.header("System overview"), utilization, host,
                                          ui.section("Services", service_list(ui, services))))

    async def ping(event, _):
        await app.reply(event, "Pong")

    async def app_version(event, _):
        await app.reply(event, "GramHarbor " + version("gramharbor"))

    for name, usage, description, handler in (
        ("settings", "[KEY (VALUE | --reset)]", "Inspect or change non-secret settings.", settings),
        ("plugins", "", "List plugin states.", plugins),
        ("enable", "CATEGORY", "Enable a plugin category.", enable),
        ("disable", "CATEGORY", "Disable a plugin category.", disable),
        ("uptime", "", "Show service and host uptime.", uptime),
        ("sysinfo", "", "Show host metrics and active queue count.", sysinfo),
        ("ping", "", "Check that GramHarbor responds.", ping),
        ("version", "", "Show the installed version.", app_version),
    ):
        details = (
            ("KEY VALUE", "Run settings without any arguments to list the available keys."),
            ("telegram_upload_concurrency 1–4", "Set how many chunks can be in flight for Telegram "
             "documents over 10 MiB. Applies to the next upload."),
            ("KEY --reset", "Return the setting to its environment default."),
        ) if name == "settings" else ()
        app.registry.add(name, "admin", usage, description, handler, details=details)
