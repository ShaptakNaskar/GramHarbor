import asyncio
import hashlib
import json
import os
import random
import re
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit

from .config import UserError, private_path
from .core import arguments
from .downloads import reservation, space
from .paths import files_at, safe_component, safe_path
from .process import ExternalError, RetryLater, run_tool
from .progress import size
from .transfer import DELIVERY_DETAILS, DELIVERY_USAGE, KEEP_DETAIL, transfer_options
from .ui import code, italic, join, lines, paragraphs


def remote_path(value):
    if not value:
        return ""
    if value.startswith("/") or value.endswith("/"):
        raise UserError("Drive paths must be relative to the configured remote.")
    return "/".join(safe_component(part) for part in value.split("/"))


def drive_link(value):
    if re.fullmatch(r"[A-Za-z0-9_-]{10,160}", value):
        return value, False
    parsed = urlsplit(value)
    if parsed.scheme != "https" or parsed.netloc != "drive.google.com":
        raise UserError("Use a Google Drive file or folder link, or a file ID.")
    if "resourcekey=" in parsed.query.lower():
        raise UserError("Open the link with the authorized Drive account, then use its approved remote path.")
    match = re.search(r"/(file/d|folders)/([A-Za-z0-9_-]{10,160})(?:/|$)", parsed.path)
    if not match:
        raise UserError("Expected a Drive file or folder URL.")
    return match[2], match[1] == "folders"


def remote_md5(info):
    return next((value.lower() for key, value in (info.get("Hashes") or {}).items()
                 if key.lower() == "md5" and value), None)


def md5(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, lambda: hashlib.md5(usedforsecurity=False)).hexdigest()


class Drive:
    def __init__(self, app):
        self.app = app
        self.binary = shutil.which("rclone")
        self.name = app.config.get("DRIVE_REMOTE").removesuffix(":")
        self.config = Path(app.config.get("RCLONE_CONFIG", str(app.config.state / "rclone.conf")))
        self.call_lock = asyncio.Lock()
        self.upload_lock = asyncio.Lock()

    def available(self):
        return bool(self.binary and re.fullmatch(r"[A-Za-z0-9_-]+", self.name)
                    and self.config.is_file())

    def target(self, path=""):
        return self.name + ":" + remote_path(path)

    def cooldown(self):
        return self.app.db.get("drive.cooldown_until", 0)

    def retry_delay(self, failures):
        cfg = self.app.config
        base = cfg.integer("DRIVE_RETRY_BASE_SECONDS", 120, 30, 3600)
        ceiling = cfg.integer("DRIVE_RETRY_MAX_SECONDS", 1800, base, 86400)
        delay = min(ceiling, base * 2 ** min(max(failures - 1, 0), 16))
        return min(ceiling, delay * random.uniform(1, 1.25))

    def flags(self):
        cfg = self.app.config
        chunk = cfg.integer("DRIVE_CHUNK_MIB", 128, 1, 512)
        if chunk & (chunk - 1):
            raise UserError("DRIVE_CHUNK_MIB must be a power of two.")
        cutoff = cfg.get("DRIVE_UPLOAD_CUTOFF", "1000T")
        if not re.fullmatch(r"[0-9]+(?:[KMGTP])?", cutoff, re.IGNORECASE):
            raise UserError("DRIVE_UPLOAD_CUTOFF must be a size such as 8M or 1000T.")
        return ("--drive-chunk-size", f"{chunk}M", "--drive-upload-cutoff", cutoff,
                "--tpslimit", str(cfg.integer("DRIVE_TPS_LIMIT", 2, 1, 10)),
                "--tpslimit-burst", str(cfg.integer("DRIVE_TPS_BURST", 2, 1, 10)),
                "--transfers", "1", "--checkers", "2",
                "--retries", "1", "--low-level-retries", "3", "--drive-stop-on-upload-limit")

    async def call(self, *args, line=None, timeout=3600):
        if not self.available():
            raise UserError("Drive is unavailable. Set up Rclone OAuth first.")
        private_path(self.config)
        private_path(self.config.absolute().parent)
        async with self.call_lock:
            until = self.cooldown()
            if until > time.time():
                raise RetryLater(until, "Google Drive is cooling down after rate limiting.")
            try:
                result = await run_tool(self.binary, "--config", self.config, *self.flags(),
                                        *args, line=line, timeout=timeout)
            except ExternalError as error:
                if error.category == "rate_limit":
                    failures = self.app.db.get("drive.rate_failures", 0) + 1
                    self.app.db.set("drive.rate_failures", failures)
                    self.app.db.set("drive.cooldown_until", time.time() + self.retry_delay(failures))
                raise
            return result

    def telemetry(self, task_id, *, complete=0, file_size=None, aggregate=None):
        def line(value):
            try:
                stats = json.loads(value).get("stats", {})
                if not stats:
                    return
                rate = max(0, int(stats.get("speed") or 0))
                if file_size is None:
                    current = max(0, int(stats.get("bytes") or 0))
                    total = max(current, int(stats.get("totalBytes") or 0))
                else:
                    active = stats.get("transferring") or []
                    # Rclone's cumulative bytes can include failed attempts. For
                    # a single upload, use the active object's own byte counter.
                    current = max(0, min(file_size, int(active[0].get("bytes") or 0))) if active else 0
                    if not active:
                        rate = 0
                    total = aggregate
                    current += complete
                self.app.db.update(task_id, metrics={"current": current, "total": total, "rate": rate})
            except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
                pass
        return line

    async def copy(self, task_id, *args, telemetry=None):
        await self.call("--use-json-log", "--stats", "2s", "--stats-log-level", "NOTICE",
                        *args, line=telemetry or self.telemetry(task_id),
                        timeout=self.app.config.integer("DRIVE_TRANSFER_TIMEOUT_SECONDS", 86400, 60, 604800))

    async def listing(self, target, *options):
        return json.loads(await self.call("lsjson", *options, "--", target))

    async def remote_object(self, target):
        try:
            return await self.listing(target, "--stat", "--hash", "--hash-type", "MD5")
        except ExternalError as error:
            if error.category == "missing" and error.exit_code in (3, 4):
                return None
            raise

    async def verified_object(self, path, info, *, require_hash=False):
        if not isinstance(info, dict) or info.get("IsDir") or not info.get("ID") or info.get("Size") != path.stat().st_size:
            raise UserError("Drive size or object ID could not be verified.")
        digest = remote_md5(info)
        if not digest and require_hash:
            raise UserError("Existing Drive object has no MD5; cannot safely reconcile it.")
        if digest and digest != await asyncio.to_thread(md5, path):
            raise UserError("Drive checksum did not match the source.")
        return digest

    async def upload(self, task_id, paths, root):
        async with self.upload_lock:
            try:
                result = await self.upload_files(task_id, paths, root)
            except ExternalError as error:
                db = self.app.db
                failures = db.task(task_id)["data"].get("drive_failures", 0) + 1
                db.update(task_id, drive_failures=failures, metrics={})
                limit = self.app.config.integer("DRIVE_RETRY_LIMIT", 4, 0, 12)
                if not error.retryable or failures > limit:
                    raise
                retry_at = max(self.cooldown(), time.time() + self.retry_delay(failures))
                raise RetryLater(retry_at, str(error)) from None
            self.app.db.update(task_id, drive_failures=0, retry_at=None)
            return result

    async def upload_files(self, task_id, paths, root):
        app = self.app
        base = remote_path(app.config.get("DRIVE_DESTINATION", "GramHarbor"))
        parent = root or (paths[0].parent if len(paths) == 1 else Path(
            os.path.commonpath([str(path.parent) for path in paths])))
        remote_root = "/".join(part for part in (base, task_id) if part)
        data = app.db.task(task_id)["data"]
        # Persist the destination so a restart or config edit cannot redirect a retry.
        if data.get("drive_upload_remote", self.name) != self.name:
            raise UserError("The configured Drive remote changed since this task started.")
        remote_root = data.get("drive_upload_root") or remote_root
        app.db.update(task_id, drive_upload_root=remote_root, drive_upload_remote=self.name)
        receipt = []
        complete = 0
        aggregate = sum(path.stat().st_size for path in paths)
        reconcile = bool(data.get("drive_attempted") or data.get("drive_objects")
                         or data.get("stage_seconds", {}).get("uploading"))
        for path in paths:
            key = remote_root + "/" + path.relative_to(parent).as_posix()
            target = self.target(key)
            file_size = path.stat().st_size
            info = await self.remote_object(target) if reconcile else None
            if info is not None:
                digest = await self.verified_object(path, info, require_hash=True)
            else:
                app.db.update(task_id, "uploading", drive_attempted=True,
                              metrics={"current": complete, "total": aggregate, "rate": 0})
                await self.copy(task_id, "copyto", "--immutable", "--checksum", "--", path, target,
                                telemetry=self.telemetry(task_id, complete=complete,
                                                         file_size=file_size, aggregate=aggregate))
                app.db.update(task_id, "verifying", metrics={"current": complete, "total": aggregate, "rate": 0})
                info = await self.listing(target, "--stat", "--hash", "--hash-type", "MD5")
                digest = await self.verified_object(path, info)
            receipt.append({"id": info["ID"], "path": key, "size": info["Size"], "md5": digest})
            complete += file_size
            app.db.update(task_id, drive_objects=receipt,
                          metrics={"current": complete, "total": aggregate, "rate": 0})
        app.db.set("drive.rate_failures", 0)
        hashes = sum(bool(item["md5"]) for item in receipt)
        return f"Drive verified {len(receipt)} object size(s) and {hashes} MD5 checksum(s)"

    async def download(self, task_id):
        app = self.app
        data = app.db.task(task_id)["data"]
        if data.get("sources"):
            await app.transfer.finish(task_id, [])
            return
        identity, folder = drive_link(data["link"])
        if data["retain"]:
            storage = Path(app.config.get("STORAGE_ROOT", str(app.config.state / "stored"))).absolute()
            root = safe_path(storage, storage / task_id)
        else:
            root = app.transfer.staging(task_id).with_name(task_id + "-drive")
        if data.get("download_root") and str(root) != data["download_root"]:
            raise UserError("The Drive staging root changed.")
        root.mkdir(parents=True, exist_ok=bool(data.get("download_root")))
        app.db.update(task_id, "downloading", download_root=str(root))
        if folder:
            flag = "--drive-root-folder-id"
            rows = await self.listing(self.target(), flag, identity, "--recursive", "--files-only",
                                      "--hash", "--hash-type", "MD5")
            targets = []
            for row in rows:
                relative = remote_path(row["Path"])
                targets.append((safe_path(root, relative), row))
            with reservation(app, root, sum(max(0, row["Size"]) for _, row in targets)):
                await self.copy(task_id, flag, identity, "copy", "--checksum", "--", self.target(), root)
            for path, row in targets:
                digest = remote_md5(row)
                if not path.is_file() or (row["Size"] >= 0 and path.stat().st_size != row["Size"]):
                    raise UserError("A downloaded Drive file did not match its expected size.")
                if digest and digest != await asyncio.to_thread(md5, path):
                    raise UserError("A downloaded Drive checksum did not match.")
            paths = [path for path, _ in targets]
            if set(paths) != set(files_at(root)):
                raise UserError("Drive folder contents changed during download.")
        else:
            space(app, root)
            await self.copy(task_id, "backend", "copyid", "--", self.target(), identity,
                            root.as_posix() + "/")
            paths = files_at(root)
            if len(paths) != 1:
                raise UserError("Expected one Drive file. Staged files were retained.")
            app.db.update(task_id, drive_download_check="Rclone reported a successful copy by ID")
        if not paths or any(not path.is_file() for path in paths):
            raise UserError("Drive did not produce a downloadable file.")
        if data.get("local_only"):
            app.db.update(task_id, "completed", files=list(map(str, paths)), kept=True, error=None)
        else:
            await app.transfer.finish(task_id, paths, root)


def install(app):
    drive = app.drive = Drive(app)
    add = app.registry.add
    app.workflows["drive_download"] = drive.download

    async def download(event, query):
        values, options = transfer_options(app, query, "leech")
        if len(values) != 1:
            raise UserError("Provide one Drive file or folder link.")
        drive_link(values[0])
        task = app.db.create("drive_download", link=values[0], **options)
        await app.reply(event, app.ui.queued([task["id"]], "Drive download queued"))

    async def mirror(event, query):
        if "--to" in arguments(query):
            raise UserError("Mirror uses the configured Drive destination.")
        await app.downloads.submit(event, query + " --to drive", "mirror")

    async def upload(event, query):
        if "--to" in arguments(query):
            raise UserError("Drive upload uses the configured Drive destination.")
        await app.transfer.queue_upload(event, query, True)

    async def list_files(event, query, search=False):
        prefix = query.strip()
        page = 1
        if match := re.search(r"(?:^|\s)--page\s+(\d+)$", prefix):
            page = max(1, int(match[1]))
            prefix = prefix[:match.start()].strip()
        rows = await drive.listing(drive.target("" if search else prefix),
                                   *(["--recursive"] if search else []))
        if search:
            rows = [row for row in rows if prefix.casefold() in row["Path"].casefold()]
        ui = app.ui
        entries = [join(code(row["Path"]), "  ", italic(
            "Folder" if row["IsDir"] else size(row["Size"]) if row["Size"] >= 0 else "Size unknown"
        )) for row in sorted(rows, key=lambda row: row["Path"])[30*(page-1):30*page]]
        await app.reply(event, paragraphs(
            ui.header("Drive search" if search else "Google Drive"),
            ui.row("Matches", len(rows)), ui.row("Page", f"{page}/{max(1, (len(rows)+29)//30)}"),
            lines(*entries) if entries else "No matching Drive objects.",
        ))

    async def search(event, query):
        if not query.strip():
            raise UserError("Enter a Drive search term.")
        await list_files(event, query, True)

    async def quota(event, _):
        report = json.loads(await drive.call("about", "--json", "--", drive.target()))
        ui = app.ui
        utilization = ui.bar(report["used"] / report["total"]) if report.get("total", 0) > 0 else None
        await app.reply(event, paragraphs(ui.header("Drive quota"), utilization,
                                          lines(*(ui.row(key.title(), size(value))
                                                  for key, value in report.items()))))

    async def info(event, path):
        if re.fullmatch(r"[A-Za-z0-9_-]{10,160}", path):
            rows = await drive.listing(drive.target(), "--recursive")
            matches = [row for row in rows if row.get("ID") == path]
            if not matches:
                raise UserError("No matching object in the configured remote.")
            data = matches[0]
        else:
            data = await drive.listing(drive.target(path), "--stat", "--hash")
        ui = app.ui
        await app.reply(event, paragraphs(ui.header("Drive object"), lines(*(
            ui.row(key, data[key], mono=key in {"Path", "ID"})
            for key in ("Path", "Name", "Size", "ID", "MimeType", "Hashes") if key in data
        ))))

    async def mkdir(event, path):
        if not path:
            raise UserError("Enter a Drive directory path.")
        await drive.call("mkdir", "--", drive.target(path))
        await app.reply(event, app.ui.notice("success", "Drive folder ready", code(path)))

    async def copy(event, query):
        paths = arguments(query)
        if len(paths) != 2:
            raise UserError("Provide source and destination paths in the configured remote.")
        source, destination = map(drive.target, paths)
        item = await drive.listing(source, "--stat")
        await drive.call("copy" if item["IsDir"] else "copyto", "--immutable",
                         "--checksum", "--", source, destination)
        await app.reply(event, app.ui.notice("success", "Drive copy complete", code(paths[1])))

    page_detail = ("--page N", "Show 30 results per page. Put this option last. Default is page 1.")
    commands = (
        ("gdownload", f"LINK {DELIVERY_USAGE}", "Download from Drive and deliver.", download, ("gleech",)),
        ("mirror", "[URL_OR_MAGNET ...] [--keep]", "Download and send to Drive.", mirror, ()),
        ("gupload", "PATH [--keep]", "Send an existing file or folder to Drive.", upload, ()),
        ("gls", "[DIR] [--page N]", "List the configured Drive remote.", list_files, ()),
        ("gsearch", "QUERY [--page N]", "Search Drive paths.", search, ()),
        ("gquota", "", "Show Drive quota in bytes.", quota, ()),
        ("ginfo", "PATH | ID", "Show Drive object information.", info, ()),
        ("gmkdir", "DIR", "Create a Drive directory.", mkdir, ()),
        ("gcopy", "SRC DST", "Copy within the configured Drive remote.", copy, ()),
    )
    details = {
        "gdownload": DELIVERY_DETAILS,
        "mirror": (("[URL_OR_MAGNET ...]", "Supply up to 10 sources or reply to a link or .torrent."),
                   KEEP_DETAIL),
        "gupload": (("PATH", "Quote paths with spaces. The existing source is always kept."),
                    ("--keep", "Optional because the source is already preserved.")),
        "gls": (page_detail,),
        "gsearch": (page_detail,),
    }
    for name, usage, description, handler, aliases in commands:
        add(name, "drive", usage, description, handler, aliases, available=drive.available,
            details=details.get(name, ()))
