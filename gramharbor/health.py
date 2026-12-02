"""Read-only service indicators for the Telegram dashboards."""

import asyncio
import re
from dataclasses import dataclass

from .ui import lines


@dataclass(frozen=True)
class Service:
    name: str
    state: str
    detail: str = ""

    def view(self, ui):
        kind = {"Online": "success", "Unreachable": "warning"}.get(self.state, "idle")
        value = f"{self.state} · {self.detail}" if self.detail else self.state
        return ui.row(self.name, ui.status(kind, value))


async def snapshot(app):
    engines = getattr(getattr(app, "downloads", None), "engines", {})

    async def check(key, label):
        engine = engines.get(key)
        if engine is None:
            return Service(label, "Not configured")
        try:
            async with asyncio.timeout(4):
                detail = str(await engine.health())
                version = detail if re.fullmatch(r"v?[0-9]+(?:\.[0-9]+){1,3}", detail) else ""
                return Service(label, "Online", version)
        except Exception:
            return Service(label, "Unreachable")

    qbit, aria = await asyncio.gather(check("qbit", "qBittorrent"), check("aria", "Aria2"))
    telegram = Service("Telegram", "Online" if app.client.is_connected() else "Unreachable")
    drive = getattr(app, "drive", None)
    google = Service("Google Drive", "Configured" if drive and drive.available() else "Not configured")
    return [qbit, aria, telegram, google]


def service_list(ui, services):
    return lines(*(service.view(ui) for service in services))
