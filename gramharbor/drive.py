import asyncio
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from .config import UserError, private_path
from .core import arguments
from .downloads import reservation, space
from .paths import files_at, safe_component, safe_path
from .process import run_tool
from .progress import size
from .transfer import transfer_options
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

    def available(self):
        return bool(self.binary and re.fullmatch(r"[A-Za-z0-9_-]+", self.name)
                    and self.config.is_file())

    def target(self, path=""):
        return self.name + ":" + remote_path(path)

    async def call(self, *args, line=None):
        if not self.available():
            raise UserError("Drive is unavailable. Set up Rclone OAuth first.")
        private_path(self.config)
        private_path(self.config.absolute().parent)
        return await run_tool(self.binary, "--config", self.config, "--retries", "2",
                              "--low-level-retries", "3", "--transfers", "1", "--checkers", "2",
                              "--drive-stop-on-upload-limit", *args, line=line)

    def telemetry(self, task_id):
        def line(value):
            try:
                stats = json.loads(value).get("stats", {})
                if stats:
                    self.app.db.update(task_id, metrics={
                        "current": stats.get("bytes", 0), "total": stats.get("totalBytes", 0),
                        "rate": int(stats.get("speed", 0)),
                    })
            except (ValueError, TypeError):
                pass
        return line

    async def copy(self, task_id, *args):
        await self.call("--use-json-log", "--stats", "2s", "--stats-log-level", "NOTICE",
                        *args, line=self.telemetry(task_id))

    async def listing(self, target, *options):
        return json.loads(await self.call("lsjson", *options, "--", target))

    async def upload(self, task_id, paths, root):
        app = self.app
        base = remote_path(app.config.get("DRIVE_DESTINATION", "GramHarbor"))
        parent = root or (paths[0].parent if len(paths) == 1 else Path(
            os.path.commonpath([str(path.parent) for path in paths])))
        remote_root = "/".join(part for part in (base, task_id) if part)
        receipt = []
        for path in paths:
            key = remote_root + "/" + path.relative_to(parent).as_posix()
            target = self.target(key)
            await self.copy(task_id, "copyto", "--immutable", "--checksum", "--", path, target)
            info = await self.listing(target, "--stat", "--hash", "--hash-type", "MD5")
            digest = remote_md5(info)
            if info.get("Size") != path.stat().st_size or not info.get("ID"):
                raise UserError("Drive size or object ID could not be verified.")
            if digest and digest != await asyncio.to_thread(md5, path):
                raise UserError("Drive checksum did not match the source.")
            receipt.append({"id": info["ID"], "path": key, "size": info["Size"], "md5": digest})
            app.db.update(task_id, drive_objects=receipt)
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

    commands = (
        ("gdownload", "LINK [--keep | --local-only] [--to DEST]", "Download from Drive and deliver.", download, ("gleech",)),
        ("mirror", "URL_OR_MAGNET [--keep]", "Download and send to Drive.", mirror, ()),
        ("gupload", "PATH", "Send an existing file or folder to Drive.", upload, ()),
        ("gls", "[DIR]", "List the configured Drive remote.", list_files, ()),
        ("gsearch", "QUERY", "Search Drive paths.", search, ()),
        ("gquota", "", "Show Drive quota in bytes.", quota, ()),
        ("ginfo", "PATH | ID", "Show Drive object information.", info, ()),
        ("gmkdir", "DIR", "Create a Drive directory.", mkdir, ()),
        ("gcopy", "SRC DST", "Copy within the configured Drive remote.", copy, ()),
    )
    for name, usage, description, handler, aliases in commands:
        add(name, "drive", usage, description, handler, aliases, available=drive.available)
