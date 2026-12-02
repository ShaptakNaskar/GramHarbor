import asyncio
import re
import shutil
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .config import UserError
from .db import FINAL
from .ui import code, italic, join, lines, paragraphs, quote, shorten, wire


OPERATIONS = {
    "download": "Download", "upload": "File transfer", "tgdl": "Telegram attachment",
    "drive_download": "Google Drive download", "media": "Media",
}
STAGES = {
    "queued": ("queued", "Queued"),
    "submitting": ("queued", "Starting download"),
    "downloading": ("active", "Downloading"),
    "processing": ("active", "Preparing files"),
    "uploading": ("active", "Uploading"),
    "verifying": ("active", "Verifying delivery"),
    "cleanup_pending": ("active", "Delivery verified"),
    "cleaning": ("active", "Cleaning up"),
    "controlling": ("active", "Updating task"),
    "paused": ("paused", "Paused"),
    "cooldown": ("paused", "Waiting for remote service"),
    "cancelled": ("cancelled", "Cancelled"),
    "failed": ("error", "Task failed"),
    "completed": ("success", "Complete"),
}
ENGINE_STATES = {
    "metaDL": "Fetching torrent metadata",
    "checkingDL": "Checking download data",
    "checkingUP": "Checking torrent data",
    "stalledDL": "Waiting for peers",
    "queuedDL": "Waiting for engine capacity",
    "uploading": "Seeding",
    "stalledUP": "Seeding",
}


def size(count):
    value = float(count)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(value) < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024


def elapsed(seconds):
    seconds = max(0, int(seconds))
    minutes, then = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    return (f"{days}d " if days else "") + (f"{hours}h " if hours else "") + (
        f"{minutes}m " if minutes else ""
    ) + f"{then}s"


def task_category(task):
    data = task["data"]
    if task["kind"] == "media":
        return {"video": "Media · Video", "audio": "Media · Audio",
                "playlist": "Media · Playlist", "thumbnail": "Media · Thumbnail"}.get(
            data.get("mode"), "Media"
        )
    return OPERATIONS.get(task["kind"], "Transfer")


def task_stage(task):
    data, status = task["data"], task["status"]
    kind, heading = STAGES.get(status, ("idle", "Task status unavailable"))
    if status == "queued" and data.get("stage_seconds") and data.get("error") is None:
        if any(value in data["stage_seconds"] for value in ("downloading", "uploading", "processing")):
            heading = "Queued to continue"
    if status == "downloading":
        heading = ENGINE_STATES.get(data.get("metrics", {}).get("state"), heading)
        if task["kind"] == "tgdl":
            heading = "Receiving from Telegram"
        elif task["kind"] == "drive_download":
            heading = "Downloading from Google Drive"
    if status == "processing":
        if data.get("staging_started"):
            heading = {"archive": "Archiving files", "split": "Splitting file"}.get(
                data.get("preparation"), "Archiving or splitting"
            )
        elif task["kind"] == "media" and data.get("mode") == "audio":
            heading = "Processing audio"
    if status == "cooldown" and data.get("destination") == "drive":
        heading = "Google Drive cooldown"
    if status == "uploading":
        heading = "Uploading to Google Drive" if data.get("destination") == "drive" else "Uploading to Telegram"
    return kind, heading


def source_label(data, metrics):
    files = data.get("files", ())
    if files:
        return " · ".join(shorten(Path(path).name, 78) for path in files[:3])
    if metrics.get("name"):
        return shorten(metrics["name"], 120)
    url = data.get("source", data.get("url", ""))
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme in {"http", "https", "ftp"} and parsed.path:
        filename = unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1])
        return shorten(" ".join(filename.split()), 120)
    return ""


def controls(app, status, task_id):
    keys = {
        "failed": ("retry",), "paused": ("resume", "cancel"),
        "completed": (), "cancelled": (), "controlling": (),
        "cleanup_pending": (), "cleaning": (),
    }.get(status, ("pause", "cancel"))
    return join(*(app.ui.command(name, task_id) for name in keys
                  if (command := app.registry.index.get(name)) and app.available(command)), sep="  ")


def storage_row(app, data):
    paths = data.get("files", ())
    location = Path(paths[0]).parent if paths else app.config.state
    while not location.exists() and location != location.parent:
        location = location.parent
    try:
        return app.ui.row("Free storage", size(shutil.disk_usage(location).free))
    except OSError:
        return None


def render(app, task):
    data, status = task["data"], task["status"]
    metrics = data.get("metrics", {})
    ui = app.ui
    category = task_category(task)
    engine = {"aria": "Aria2", "qbit": "qBittorrent"}.get(data.get("engine"))
    engine_note = f" · {engine}" if engine else ""
    kind, heading = task_stage(task)
    filename = source_label(data, metrics)
    file_sizes = data.get("file_sizes") or [item["stamp"][2] for item in data.get("sources", [])]
    current, total, rate = (metrics.get(key, 0) for key in ("current", "total", "rate"))
    now = time.time()
    end = data.get("stage_started", task["updated"]) if status in FINAL else now
    timing = [ui.row("Elapsed", elapsed(end - task["created"]))]
    if "active_seconds" in data or data.get("active_since"):
        active = data.get("active_seconds", 0)
        if data.get("active_since"):
            active += max(0, now - data["active_since"])
        timing.append(ui.row("Active", elapsed(active)))
    statistics = []
    if status == "cooldown" and data.get("retry_at"):
        statistics.append(ui.row("Next retry", elapsed(data["retry_at"] - now)))
        if data.get("drive_failures"):
            statistics.append(ui.row("Failed attempts", data["drive_failures"]))
    if status in {"downloading", "uploading", "processing", "paused"}:
        if total > 0:
            statistics.extend([ui.bar(current / total), ui.row("Transferred", f"{size(current)} / {size(total)}")])
        elif status in {"downloading", "uploading"}:
            statistics.append(ui.bar(None, indeterminate="Total size unknown"))
            if current:
                statistics.append(ui.row("Transferred", size(current)))
        if rate and status != "paused":
            statistics.append(ui.row("Speed", size(rate) + "/s"))
            if total:
                statistics.append(ui.row("ETA", elapsed((total - current) / rate)))
        if metrics.get("part"):
            statistics.append(ui.row("Part", f"{metrics['part']} of {metrics['parts']} · "
                                     f"{size(metrics.get('part_current', 0))} / "
                                     f"{size(metrics.get('part_total', 0))}"))
        if "seeds" in metrics:
            statistics.append(ui.row("Torrent", f"{metrics['seeds']} seeders · {metrics['peers']} peers"))
        elif metrics.get("peers"):
            statistics.append(ui.row("Connections", metrics["peers"]))
        if status == "processing" and metrics.get("state"):
            statistics.append(italic(metrics["state"]))

    retention = []
    if data.get("kept"):
        retention.append(ui.row("Local files", "Retained"))
        retention.extend(code(shorten(path, 240)) for path in data.get("files", [])[:5])
    elif status in {"failed", "cancelled"}:
        note = ("Cleanup incomplete · remaining files left in place"
                if data.get("cleaned") or data.get("delete_intent")
                else "Any local files left in place")
        retention.append(ui.row("Local files", note))
    elif status == "completed" and "kept" in data and data.get("receipt"):
        retention.append(ui.row("Local files", "Task source cleaned up"))
    if data.get("reclaimed"):
        retention.append(ui.row("Space reclaimed", size(data["reclaimed"])))
    if data.get("retention_note"):
        retention.append(italic(data["retention_note"]))

    output = []
    if file_sizes:
        output.append(ui.row("Output", f"{len(file_sizes)} file(s) · {size(sum(file_sizes))}"))
    if data.get("receipt"):
        dest = data.get("destination", "")
        destination = {"saved": "Saved Messages", "drive": "Google Drive"}.get(dest, dest)
        if destination:
            output.append(ui.row("Destination", destination))
        output.append(italic(data["receipt"]))
    if data.get("join_sha256"):
        output.extend([
            italic(f"Join the numbered parts in order into {shorten(data['join_name'], 140)}."),
            ui.row("SHA-256", data["join_sha256"], mono=True),
        ])
    if any(re.search(r"\.7z\.[0-9]+$", item.get("path", "")) for item in data.get("parts", [])):
        output.append(italic("Place the volumes together and open the first with 7-Zip."))

    if status in FINAL:
        for key, label in (("downloading", "Download"), ("uploading", "Upload")):
            seconds = data.get("stage_seconds", {}).get(key, 0)
            if seconds >= 1:
                value = elapsed(seconds)
                if file_sizes and status == "completed":
                    delivered = sum(part["stamp"][2] for part in data.get("parts", []))
                    count = delivered if key == "uploading" and delivered else sum(file_sizes)
                    value += f" · avg {size(count / seconds)}/s"
                timing.append(ui.row(label, value))

    return paragraphs(
        lines(ui.header(), italic(category + engine_note)),
        lines(ui.status(kind, heading), code(filename) if filename else None),
        quote(shorten(data["error"], 800)) if data.get("error") else None,
        lines(*statistics),
        lines(*output),
        lines(*timing, storage_row(app, data)),
        lines(*retention),
        lines(ui.row("Task", task["id"], mono=True), controls(app, status, task["id"])),
    )


async def monitor(app):
    while True:
        tasks = app.db.tasks(limit=100)
        for task in tasks:
            data = task["data"]
            if data.get("progress_done") or time.time() - data.get("reported", 0) < 6:
                continue
            rendered, mode = wire(render(app, task))
            if rendered == data.get("last_report"):
                continue
            try:
                if message_id := data.get("report_id"):
                    await app.telegram(app.client.edit_message, "me", message_id, rendered,
                                       parse_mode=mode, link_preview=False)
                else:
                    message = await app.telegram(app.client.send_message, "me", rendered,
                                                 parse_mode=mode, link_preview=False)
                    message_id = message.id
                app.db.update(task["id"], report_id=message_id, reported=time.time(),
                              last_report=rendered, progress_done=task["status"] in FINAL)
            except Exception:
                app.db.update(task["id"], reported=time.time() + 30)
            await asyncio.sleep(0.5)
        await asyncio.sleep(app.db.get("progress_seconds",
                                       app.config.integer("PROGRESS_SECONDS", 7, 5, 120)))


def install(app):
    async def status(event, query):
        if re.fullmatch("[a-f0-9]{12}", query):
            await app.reply(event, render(app, app.db.task(query)))
            return
        if query and (not query.isascii() or not query.isdecimal() or len(query) > 5):
            raise UserError("Enter a task ID or page number.")
        page = int(query or "1")
        if not 1 <= page <= 10000:
            raise UserError("Page must be between 1 and 10000.")
        tasks = app.db.tasks(limit=13, offset=12 * (page - 1))
        ui = app.ui
        rows = [lines(ui.status(*task_stage(task)), join(
            ui.command("status", task["id"]), "  ", italic(task_category(task)),
        )) for task in tasks[:12]]
        await app.reply(event, paragraphs(
            ui.header("Task activity"),
            ui.row("Active now", len(app.db.tasks(active=True, limit=-1))),
            *rows,
            "No tasks on this page." if not rows else None,
            ui.pagination("status", page, str(page - 1) if page > 1 else "",
                          str(page + 1) if len(tasks) > 12 and page < 10000 else ""),
        ))

    async def speed(event, _):
        metrics = [task["data"].get("metrics", {}) for task in app.db.tasks(active=True, limit=-1)]
        ui = app.ui
        await app.reply(event, ui.row("Reported throughput",
                                     size(sum(m.get("rate", 0) for m in metrics)) + "/s"))

    add = app.registry.add
    add("status", "downloads", "[ID | PAGE]", "Show task details or history.", status, ("tasks", "history"))
    add("speed", "downloads", "", "Show active task throughput.", speed)
    app.background.append(lambda: monitor(app))