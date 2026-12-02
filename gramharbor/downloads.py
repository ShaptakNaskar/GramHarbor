import asyncio
from contextlib import ExitStack, contextmanager
from pathlib import Path
import re
import shutil
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

from .config import UserError
from .core import arguments
from .engines import Aria, MissingJob, Qbit
from .health import service_list, snapshot
from .paths import Mount, public_client, public_url, safe_path
from .torrent import magnet, torrent
from .ui import code, italic, join, lines, paragraphs


TORRENT_LIMIT = 4 * 1024**2


def held(app, directory):
    device = Path(directory).stat().st_dev
    return sum(amount for volume, amount in getattr(app, "disk_claims", {}).values()
               if volume == device)


@contextmanager
def reservation(app, directory, extra):
    space(app, directory, extra)
    if not hasattr(app, "disk_claims"):
        app.disk_claims = {}
    token = object()
    app.disk_claims[token] = (Path(directory).stat().st_dev, extra)
    try:
        yield
    finally:
        del app.disk_claims[token]


def space(app, directory, extra=0):
    floor = app.db.get("min_free_mib", app.config.integer("MIN_FREE_MIB", 1024, 64, 10**6))
    if shutil.disk_usage(directory).free < floor * 1024**2 + extra + held(app, directory):
        raise UserError("Insufficient disk space above the configured reserve.")


async def probe(url, fetch):
    if urlsplit(url).scheme == "ftp":
        await public_url(url, ("ftp",))
        return url, None
    async with public_client() as http:
        for _ in range(6):
            await public_url(url)
            async with http.get(url, allow_redirects=False, headers={"Range": "bytes=0-0"}
                                if not fetch else {}) as response:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        break
                    url = urljoin(url, location)
                    continue
                response.raise_for_status()
                if fetch or response.content_type in {"application/x-bittorrent",
                                                       "application/bittorrent"}:
                    if not fetch:
                        return await probe(url, True)
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        data.extend(chunk)
                        if len(data) > TORRENT_LIMIT:
                            raise UserError("Torrent metadata exceeds 4 MiB.")
                    return url, bytes(data)
                return url, None
    raise UserError("The source redirected too many times or returned an invalid redirect.")


def task_root(mount, task):
    return safe_path(mount.local, mount.local / "gramharbor" /
                     ("stored" if task["data"]["retain"] else "jobs") / task["id"])


def owns(info, path, task_id, engine):
    return (info["directory"].rstrip("/") == path.rstrip("/")
            and (engine != "qbit" or f"gh-{task_id}" in
                 {tag.strip() for tag in info["tags"].split(",")}))


class Downloads:
    def __init__(self, app, http):
        self.app = app
        self.engines = {}
        self.mounts = {}
        self.submission = asyncio.Lock()
        config = app.config
        for key, factory, settings in (
            ("aria", Aria, ("ARIA_SECRET",)),
            ("qbit", Qbit, ("QBIT_USERNAME", "QBIT_PASSWORD")),
        ):
            endpoint = config.get(key.upper() + "_URL")
            host = config.get(key.upper() + "_ROOT")
            if endpoint and host:
                self.engines[key] = factory(http, endpoint, *(config.get(k) for k in settings))
                self.mounts[key] = Mount(host, config.get(key.upper() + "_CONTAINER", "/downloads"))

    async def source(self, value, attachment=False):
        if attachment:
            digest, blob = await torrent(value)
            return "qbit", digest, blob
        if value.startswith("magnet:"):
            digest, value = await magnet(value)
            return "qbit", digest, value
        value, blob = await probe(value, urlsplit(value).path.lower().endswith(".torrent"))
        if blob is not None:
            digest, blob = await torrent(blob)
            return "qbit", digest, blob
        return "aria", uuid4().hex[:16], value

    async def inspect(self, task):
        data = task["data"]
        mount = self.mounts[data["engine"]]
        engine = self.engines[data["engine"]]
        root = task_root(mount, task)
        info = await engine.inspect(data["engine_id"])
        if not owns(info, mount.to_container(root), task["id"], data["engine"]):
            raise UserError("Engine job belongs to another download or its location changed.")
        return root, engine, info

    async def execute(self, task_id):
        app, task = self.app, self.app.db.task(task_id)
        data = task["data"]
        if data.get("sources") and not data.get("local_only"):
            await app.transfer.finish(task_id, [])
            return
        engine_key, engine_id = data.get("engine"), data.get("engine_id")
        source = None
        fresh = not engine_id
        if fresh:
            attachment = "attachment" in data
            if attachment:
                chat, message = data["attachment"]
                item = await app.client.get_messages("me" if chat == app.owner else chat, ids=message)
                if not item or not item.file or (item.file.size or 0) > TORRENT_LIMIT:
                    raise UserError("Torrent attachment is missing or exceeds 4 MiB.")
                source = await app.telegram(app.client.download_media, item, file=bytes)
            engine_key, engine_id, source = await self.source(source if attachment else data["source"],
                                                              attachment)
        if engine_key not in self.engines:
            raise UserError("Configure the selected download engine and its host path.")
        engine, mount = self.engines[engine_key], self.mounts[engine_key]
        root = task_root(mount, task)
        if fresh:
            async with self.submission:
                space(app, mount.local)
                if engine_key == "qbit":
                    try:
                        await engine.entry(engine_id)
                    except MissingJob:
                        pass
                    else:
                        raise UserError("This torrent already exists. Its files were left alone.")
                root.mkdir(parents=True, exist_ok=False)
                seed = app.db.get("seed", app.config.flag("QBIT_SEED"))
                task = app.db.update(task_id, "submitting", engine=engine_key,
                                     engine_id=engine_id, seed=seed)
                if engine_key == "qbit":
                    await engine.add(source, mount.to_container(root), f"gh-{task_id}", seed)
                else:
                    await engine.add(source, engine_id, mount.to_container(root))
            for attempt in range(5):
                try:
                    await self.inspect(task)
                    break
                except MissingJob:
                    if attempt == 4:
                        raise
                    await asyncio.sleep(1)
        with ExitStack() as claim:
            while True:
                _, _, info = await self.inspect(task)
                claim.close()
                metrics = {k: info[k] for k in ("state", "name", "current", "total", "rate", "seeds", "peers")
                           if k in info}
                app.db.update(task_id, "downloading", metrics=metrics)
                if info["failed"]:
                    raise UserError(f"{engine.label} reported a failed or removed download.")
                if info["done"]:
                    files = [mount.to_host(name, root) for name in info["paths"]]
                    if not files or any(not path.is_file() for path in files):
                        raise UserError("Downloaded files could not be verified in the configured mount.")
                    if data.get("local_only"):
                        app.db.update(task_id, "completed", files=[str(path) for path in files],
                                      file_sizes=[path.stat().st_size for path in files],
                                      kept=True, error=None)
                    else:
                        await app.transfer.finish(task_id, files, root)
                    return
                if info["state"] == "paused" or info["state"].startswith(("stopped", "paused")):
                    app.db.update(task_id, "paused")
                    return
                try:
                    claim.enter_context(reservation(app, root, max(info["total"] - info["current"], 0)))
                except UserError:
                    await engine.control("pause", engine_id)
                    app.db.update(task_id, "paused", error="Disk reserve reached; free space before resuming.")
                    return
                await asyncio.sleep(3)

    async def submit(self, event, query, mode):
        from .transfer import transfer_options

        sources, options = transfer_options(self.app, query, "mirror" if mode == "mirror" else "leech")
        if mode == "store":
            if "--to" in arguments(query):
                raise UserError("Use a transfer command to specify a destination.")
            options.update(local_only=True, retain=True)
        attachment = None
        if not sources and event.is_reply:
            reply = await event.get_reply_message()
            if reply and reply.file and (reply.file.name or "").lower().endswith(".torrent"):
                attachment = [event.chat_id, reply.id]
            elif reply:
                sources = re.findall(r"(?:https?://|ftp://|magnet:\?)[^\s<>]+", reply.raw_text or "")
        if len(sources) > 10 or (not sources and not attachment):
            raise UserError("Provide 1–10 URLs or magnets, or reply to a torrent attachment.")
        if any(urlsplit(source).scheme not in {"https", "http", "ftp", "magnet"} for source in sources):
            raise UserError("Provide HTTP(S), FTP or magnet links.")
        ids = []
        for payload in ([dict(attachment=attachment)] if attachment else
                        [dict(source=source) for source in sources]):
            task = self.app.db.create("download", **options, **payload)
            ids.append(task["id"])
        await self.app.reply(event, self.app.ui.queued(ids, "Download queued"))

    async def control(self, event, task_id, action):
        app = self.app
        resend = action == "retry" and task_id.split()[1:] == ["--resend-unconfirmed"]
        if resend:
            task_id = task_id.split()[0]
        task = app.db.task(task_id)
        status, data = task["status"], task["data"]
        if action == "retry":
            if status != "failed":
                raise UserError("Only failed tasks can be retried.")
            if resend:
                parts = data.get("parts", [])
                pending = [part for part in parts if part["state"] == "sending"]
                if not pending:
                    raise UserError("No unconfirmed Telegram parts. Use ordinary retry.")
                await app.reply(event, "Resending an unconfirmed part may create a duplicate.")
                if app.db.task(task_id) != task:
                    raise UserError("Task changed. Check its status.")
                for part in pending:
                    part["resend_unconfirmed"] = True
                app.db.update(task_id, "queued", parts=parts, error=None, progress_done=False,
                              retry_at=None, drive_failures=0)
            else:
                app.db.update(task_id, "queued", error=None, progress_done=False,
                              retry_at=None, drive_failures=0)
        elif action == "resume":
            if status != "paused":
                raise UserError("Only paused tasks can be resumed.")
            if data.get("engine_id") and not data.get("sources"):
                _, engine, info = await self.inspect(task)
                if not info["done"]:
                    await engine.control("resume", data["engine_id"])
            app.db.update(task_id, "queued", error=None, progress_done=False,
                              retry_at=None, drive_failures=0)
        elif status in {"completed", "failed", "cancelled", "controlling"}:
            raise UserError("This task is already closed.")
        else:
            if status in {"cleanup_pending", "cleaning"}:
                raise UserError("Verified cleanup is already in progress.")
            app.db.update(task_id, "controlling")
            try:
                if running := app.running.get(task_id):
                    running.cancel()
                    await asyncio.gather(running, return_exceptions=True)
                if data.get("engine_id") and not data.get("sources"):
                    _, engine, info = await self.inspect(task)
                    if not info["done"]:
                        await engine.control(action, data["engine_id"])
            except BaseException:
                app.db.update(task_id, status)
                raise
            app.db.update(task_id, "paused" if action == "pause" else "cancelled")
        from .progress import task_stage

        kind, label = task_stage(app.db.task(task_id))
        await app.reply(event, app.ui.notice(kind, label, code(task_id),
                                             reference=app.ui.command("status", task_id)))


def install(app, http):
    from .transfer import DELIVERY_DETAILS, DELIVERY_USAGE

    downloads = app.downloads = Downloads(app, http)
    app.workflows["download"] = downloads.execute
    add = app.registry.add
    source = ("[URL_OR_MAGNET ...]", "Supply up to 10 sources or reply to a link or .torrent file.")
    for mode in ("store", "dl"):
        async def submit(event, query, mode=mode):
            await downloads.submit(event, query, mode)

        if mode == "store":
            usage = "[--keep] [--local-only]"
            details = (("--keep / --local-only", "Local retention is automatic with store."),)
        else:
            usage, details = DELIVERY_USAGE, DELIVERY_DETAILS
        add(mode, "downloads", f"{source[0]} {usage}",
            "Download to persistent storage." if mode == "store" else "Download and deliver files.",
            submit, ("leech", "torrent") if mode == "dl" else (),
            available=lambda: bool(downloads.engines), details=(source, *details))

    def handler(action):
        async def command(event, query):
            await downloads.control(event, query, action)
        return command

    for action in ("pause", "resume", "cancel", "retry"):
        usage = "ID [--resend-unconfirmed]" if action == "retry" else "ID"
        details = (
            ("--resend-unconfirmed", "Resend a Telegram part with no verified receipt. "
             "Check the destination first because resending can create a duplicate."),
        ) if action == "retry" else ()
        add(action, "downloads", usage, f"{action.capitalize()} a GramHarbor job.",
            handler(action), details=details)

    async def external(event, _):
        owned = {task["data"].get("engine_id") for task in app.db.tasks(limit=-1)}
        ui = app.ui
        health = await snapshot(app)
        online = {item.name for item in health if item.state == "Online"}
        jobs = []
        for engine in downloads.engines.values():
            if engine.label not in online:
                continue
            try:
                async with asyncio.timeout(4):
                    external_jobs = await engine.external()
                rows = [join(code(identity[:12]), "  ", italic(state))
                        for identity, state in external_jobs if identity not in owned]
                if rows:
                    jobs.append(ui.section(engine.label, lines(*rows)))
            except Exception:
                jobs.append(ui.status("warning", f"{engine.label} job list unavailable"))
        await app.reply(event, paragraphs(
            ui.header("Services"), service_list(ui, health),
            ui.section("External jobs", paragraphs(*jobs)) if jobs else None,
        ))

    add("downloads", "downloads", "", "List engine health and read-only external jobs.", external,
        ("services",))
