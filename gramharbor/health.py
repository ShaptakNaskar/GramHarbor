"""Read-only service indicators for the Telegram dashboards."""

import asyncio
import re
import time
from dataclasses import dataclass

from .ui import lines


@dataclass(frozen=True)
class Service:
    name: str
    state: str
    detail: str = ""

    def view(self, ui):
        kind = {"Online": "success", "Unreachable": "warning", "Rate limited": "warning"}.get(self.state, "idle")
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
    google = Service("Google Drive", "Not configured")
    if drive and drive.available():
        expiry, google = getattr(drive, "_health", (0, google))
        if getattr(drive, "cooldown", lambda: 0)() > time.time():
            google = Service("Google Drive", "Rate limited", "Cooling down")
        elif getattr(drive, "upload_lock", None) and drive.upload_lock.locked():
            google = Service("Google Drive", "Busy", "Transfer in progress")
        elif time.monotonic() >= expiry:
            try:
                async with asyncio.timeout(5):
                    await drive.call("about", "--json", "--", drive.target())
                google = Service("Google Drive", "Online")
            except Exception:
                google = Service("Google Drive", "Unreachable")
            drive._health = time.monotonic() + 60, google
    return [qbit, aria, telegram, google]


def service_list(ui, services):
    return lines(*(service.view(ui) for service in services))