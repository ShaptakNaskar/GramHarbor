import asyncio
import time
from importlib.metadata import version

import psutil

from .config import UserError
from .core import arguments
from .media import QUALITY
from .progress import elapsed, size


BOUNDS = {
    "concurrency": (1, 8), "progress_seconds": (5, 120), "split_mib": (1, 1900),
    "min_free_mib": (64, 10**6), "media_quality": (360, 2160), "game_timeout": (1, 1440),
    "afk_cooldown": (60, 86400),
}
FLAGS = {"seed", "cleanup.leech", "cleanup.mirror", "cleanup.media", "afk.groups"}


def install(app):
    async def settings(event, query):
        tokens = arguments(query)
        if not tokens:
            rows = [f"{key} = {app.db.get(key, 'environment/default')}"
                    for key in sorted(set(BOUNDS) | FLAGS | {"prefix"})]
            await app.reply(event, "\n".join(rows))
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
        await app.reply(event, f"Updated {key}.")

    async def plugins(event, _):
        categories = sorted({c.category for c in app.registry.commands.values()})
        rows = []
        for category in categories:
            registered = [c for c in app.registry.commands.values() if c.category == category]
            state = ("disabled" if not app.enabled(category) else
                     "available" if any(not c.available or c.available() for c in registered)
                     else "setup required")
            rows.append(f"{category} · {state}")
        await app.reply(event, "\n".join(rows))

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
        await app.reply(event, f"GramHarbor service · {elapsed(asyncio.get_running_loop().time() - app.started)}\n"
                        f"Host · {elapsed(time.time() - psutil.boot_time())}")

    async def sysinfo(event, _):
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(app.config.state)
        net = psutil.net_io_counters()
        cpu = await asyncio.to_thread(psutil.cpu_percent, 0.25)
        await app.reply(event, f"{app.name}\nCPU {cpu}% · {psutil.cpu_count()} logical cores\n"
                        f"Memory {size(memory.used)} / {size(memory.total)}\n"
                        f"State disk {size(disk.free)} free\n"
                        f"Traffic {size(net.bytes_recv)} in · {size(net.bytes_sent)} out\n"
                        f"{len(app.db.tasks(active=True, limit=-1))} active task(s)")

    async def ping(event, _):
        await app.reply(event, "Pong")

    async def app_version(event, _):
        await app.reply(event, "GramHarbor " + version("gramharbor"))

    for name, usage, description, handler in (
        ("settings", "[KEY VALUE]", "Inspect or change non-secret settings.", settings),
        ("plugins", "", "List plugin states.", plugins),
        ("enable", "CATEGORY", "Enable a plugin category.", enable),
        ("disable", "CATEGORY", "Disable a plugin category.", disable),
        ("uptime", "", "Show service and host uptime.", uptime),
        ("sysinfo", "", "Show host metrics and active queue count.", sysinfo),
        ("ping", "", "Check that GramHarbor responds.", ping),
        ("version", "", "Show the installed version.", app_version),
    ):
        app.registry.add(name, "admin", usage, description, handler)
