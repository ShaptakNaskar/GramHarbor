import asyncio
import re
import shutil
import time
from pathlib import Path

from .config import UserError
from .db import FINAL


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
    return (f"{hours}h " if hours else "") + (f"{minutes}m " if minutes else "") + f"{then}s"


def render(app, task):
    data = task["data"]
    status = task["status"]
    metrics = data.get("metrics", {})
    source = ", ".join(Path(path).name for path in data.get("files", [])[:6])
    engine = {"aria": "Aria2", "qbit": "qBittorrent"}.get(data.get("engine"), task["kind"])
    lines = [f"{app.name} · {engine}", f"{task['id']} · {status.replace('_', ' ').title()}"]
    if source:
        lines.append(source)
    file_sizes = data.get("file_sizes") or [item["stamp"][2] for item in data.get("sources", [])]
    if file_sizes:
        lines.append(f"{len(file_sizes)} output file(s) · {size(sum(file_sizes))}")
    if status not in FINAL:
        current, total, rate = (metrics.get(key, 0) for key in ("current", "total", "rate"))
        if total:
            fraction = min(1, current / total)
            done = int(16 * fraction)
            lines.append("[" + "█" * done + "░" * (16 - done) + f"] {fraction:.1%}")
        if current or total:
            lines.append(f"{size(current)} / {size(total) if total else 'unknown'}")
        if metrics.get("part"):
            lines.append(f"Part {metrics['part']}/{metrics['parts']} · "
                         f"{size(metrics.get('part_current', 0))} / {size(metrics.get('part_total', 0))}")
        if rate:
            lines.append(f"{size(rate)}/s" + (f" · ETA {elapsed((total-current)/rate)}" if total else ""))
        if "seeds" in metrics:
            lines.append(f"Seeders {metrics['seeds']} · Peers {metrics['peers']}")
        if metrics.get("state"):
            lines.append(metrics["state"])
    lines.append("Elapsed " + elapsed((task["updated"] if status in FINAL else time.time()) - task["created"]))
    if data.get("error"):
        lines.append(data["error"])
    if data.get("receipt"):
        lines.append(data["receipt"] + " · " + data["destination"])
    if data.get("join_sha256"):
        lines.append(f"Concatenate the numbered parts in order into {data['join_name']}.\n"
                     f"SHA-256: {data['join_sha256']}")
    if any(Path(part["path"]).suffix[1:].isdigit() for part in data.get("parts", [])):
        lines.append("Place all 7-Zip volumes together and open the first volume.")
    if data.get("kept"):
        lines.extend(["Local files retained.", *data.get("files", [])[:8]])
    if data.get("retention_note"):
        lines.append(data["retention_note"])
    if data.get("reclaimed"):
        lines.append("Reclaimed " + size(data["reclaimed"]))
    for key, label in (("downloading", "Download"), ("uploading", "Upload")):
        seconds = data.get("stage_seconds", {}).get(key, 0)
        if seconds >= 1:
            mean = ""
            if file_sizes:
                delivered = sum(part["stamp"][2] for part in data.get("parts", []))
                count = delivered if key == "uploading" and delivered else sum(file_sizes)
                mean = f" · average {size(count / seconds)}/s"
            lines.append(f"{label} stage {elapsed(seconds)}{mean}")
    try:
        lines.append("Storage free " + size(shutil.disk_usage(app.config.state).free))
    except OSError:
        pass
    if status not in FINAL:
        lines.append(f"{app.prefix}cancel {task['id']}")
    return "\n".join(lines)[:3900]


async def monitor(app):
    while True:
        tasks = app.db.tasks(limit=100)
        for task in tasks:
            data = task["data"]
            if data.get("progress_done") or time.time() - data.get("reported", 0) < 6:
                continue
            rendered = render(app, task)
            if rendered == data.get("last_report"):
                continue
            try:
                if message_id := data.get("report_id"):
                    await app.telegram(app.client.edit_message, "me", message_id, rendered,
                                       parse_mode=None)
                else:
                    message = await app.telegram(app.client.send_message, "me", rendered,
                                                 parse_mode=None)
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
        tasks = app.db.tasks(limit=12, offset=12 * (page - 1))
        rows = [f"{task['id']} · {task['kind']} · {task['status']}" for task in tasks]
        await app.reply(event, f"{app.name} · Tasks · page {page}\n" + ("\n".join(rows) or "Empty."))

    async def speed(event, _):
        metrics = [task["data"].get("metrics", {}) for task in app.db.tasks(active=True, limit=-1)]
        await app.reply(event, f"Reported active throughput: {size(sum(m.get('rate', 0) for m in metrics))}/s")

    add = app.registry.add
    add("status", "downloads", "[ID | PAGE]", "Show task details or history.", status, ("tasks", "history"))
    add("speed", "downloads", "", "Show active task throughput.", speed)
    app.background.append(lambda: monitor(app))
