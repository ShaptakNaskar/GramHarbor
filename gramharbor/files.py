import asyncio
import contextlib
import hashlib
import os
import shlex
import shutil
import stat
import time
import zipfile
from pathlib import Path
from uuid import uuid4

from .config import UserError
from .core import arguments
from .downloads import space
from .paths import files_at, safe_component, safe_path
from .progress import size
from .transfer import approved, identity, unchanged, zip_files
from .ui import code, italic, join, lines, paragraphs, shorten


def extract_zip(source, target, budget):
    with zipfile.ZipFile(source) as archive:
        members = archive.infolist()
        if len(members) > 5000 or sum(info.file_size for info in members) > budget:
            raise UserError("Archive exceeds entry or extraction size limits.")
        planned = {}
        for info in members:
            mode = stat.S_IFMT(info.external_attr >> 16)
            if mode not in {0, stat.S_IFREG, stat.S_IFDIR} or info.flag_bits & 1:
                raise UserError("Archive contains a linked, special or encrypted entry.")
            parts = info.orig_filename.rstrip("/").split("/")
            for part in parts:
                safe_component(part)
            location = safe_path(target, target.joinpath(*parts))
            key = "/".join(parts).casefold()
            if key in planned or info.file_size > 1024**2 + 200 * info.compress_size:
                raise UserError("Archive contains duplicate paths or an excessive expansion ratio.")
            planned[key] = info.is_dir(), location, info
        for key in planned:
            parts = key.split("/")
            for index in range(1, len(parts)):
                parent = planned.get("/".join(parts[:index]))
                if parent is not None and not parent[0]:
                    raise UserError("Archive contains conflicting file and directory names.")
        target.mkdir(exist_ok=False)
        for directory, location, info in planned.values():
            if directory:
                location.mkdir(parents=True, exist_ok=True)
            else:
                location.parent.mkdir(parents=True, exist_ok=True)
                remaining = info.file_size
                with archive.open(info) as reader, location.open("xb") as writer:
                    while chunk := reader.read(1024**2):
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise UserError("An archive entry exceeded its declared size.")
                        writer.write(chunk)
                    if remaining:
                        raise UserError("An archive entry ended before its declared size.")


def disallow_active(app, path):
    for task in app.db.tasks(active=True, limit=-1):
        data = task["data"]
        for field in ("download_root", "owned_root", "media_root", "path"):
            if data.get(field):
                other = Path(data[field])
                if other.is_relative_to(path) or path.is_relative_to(other):
                    raise UserError("The path overlaps a live task.")
        if data.get("engine") in app.downloads.mounts:
            from .downloads import task_root
            other = task_root(app.downloads.mounts[data["engine"]], task)
            if other.is_relative_to(path) or path.is_relative_to(other):
                raise UserError("The path overlaps a live download.")
    for mount in app.downloads.mounts.values():
        managed = mount.local / "gramharbor" / "jobs"
        if managed.is_relative_to(path) or path.is_relative_to(managed):
            raise UserError("Task staging is managed through task controls.")
    if app.transfer.staging("reserved").parent.is_relative_to(path) or path.is_relative_to(
        app.transfer.staging("reserved").parent
    ):
        raise UserError("Temporary files are managed through cleanup.")


def install(app):
    lock = asyncio.Lock()
    add = app.registry.add

    def targets(query, count):
        values = arguments(query)
        if len(values) != count:
            raise UserError("Check the expected number of paths. Quote paths with spaces.")
        return [approved(app, path) for path in values]

    async def listing(event, query, search=False):
        values = arguments(query)
        if search and (not values or len(values) > 2):
            raise UserError("Use a name and optional page number.")
        location = "." if search else (values.pop(0) if values else ".")
        path = approved(app, location)
        term = values.pop(0) if search else None
        needle = term.casefold() if term else None
        page = values[0] if len(values) == 1 else "1"
        if len(values) > 1 or not page.isascii() or not page.isdecimal() or not 1 <= int(page) <= 10000:
            raise UserError("Page must be between 1 and 10000.")
        if not path.is_dir():
            raise UserError("Expected an approved directory.")
        def scan():
            items = []
            candidates = path.rglob("*") if search else path.iterdir()
            for count, item in enumerate(candidates):
                if count >= 20000:
                    break
                if not item.is_symlink() and (needle is None or needle in item.name.casefold()):
                    with contextlib.suppress(UserError, OSError):
                        items.append(safe_path(path, item))
            return sorted(items)
        entries = await asyncio.to_thread(scan)
        offset = (int(page) - 1) * 24
        ui = app.ui
        rows = [join(code(shorten(str(item.relative_to(path)), 120)), "  ",
                     italic("Folder" if item.is_dir() else size(item.stat().st_size)))
                for item in entries[offset:offset + 24]]
        base = shlex.quote(term if search else location)
        paging = ui.pagination(
            "find" if search else "ls", page,
            f"{base} {int(page) - 1}" if int(page) > 1 else "",
            f"{base} {int(page) + 1}" if len(entries) > offset + 24 and int(page) < 10000 else "",
        )
        await app.reply(event, paragraphs(
            ui.header("File search" if search else "Files"), ui.row("Matches", len(entries)),
            lines(*rows) if rows else "No files on this page.", paging,
        ))

    async def find(event, query):
        await listing(event, query, True)

    async def storage(event, _):
        roots = {config.local for config in app.downloads.mounts.values()}
        roots.add(app.config.state)
        ui = app.ui
        volumes = []
        for root in sorted(roots):
            if root.exists():
                usage = shutil.disk_usage(root)
                volumes.append(lines(code(root), ui.bar(usage.used / usage.total if usage.total
                                                        else None),
                                     ui.row("Free", f"{size(usage.free)} / {size(usage.total)}")))
        await app.reply(event, paragraphs(ui.header("Storage"), *volumes))

    async def info(event, query):
        path, = targets(query, 1)
        content = await asyncio.to_thread(files_at, path)
        ui = app.ui
        await app.reply(event, paragraphs(ui.heading("File information"), code(path), lines(
            ui.row("Files", len(content)),
            ui.row("Size", size(sum(item.stat().st_size for item in content))),
        )))

    async def checksum(event, query):
        path, = targets(query, 1)
        identity(path)
        def hash_file():
            with path.open("rb") as reader:
                return hashlib.file_digest(reader, "sha256").hexdigest()
        await app.reply(event, app.ui.row("SHA-256", await asyncio.to_thread(hash_file), mono=True))

    async def mkdir(event, query):
        path, = targets(query, 1)
        disallow_active(app, path)
        path.mkdir(parents=True, exist_ok=False)
        await app.reply(event, app.ui.notice("success", "Folder created", code(path)))

    async def move_copy(event, query, copy=False):
        source, dest = targets(query, 2)
        if copy and dest.is_relative_to(source):
            raise UserError("Destination cannot be inside the source.")
        async with lock:
            for path in (source, dest):
                disallow_active(app, path)
            entries = await asyncio.to_thread(files_at, source)
            if dest.exists() or not dest.parent.is_dir():
                raise UserError("Destination must be new with an existing parent.")
            if copy:
                for item in entries:
                    identity(item)
                space(app, dest.parent, sum(item.stat().st_size for item in entries))
                def copy_file(origin, target):
                    with origin.open("rb") as reader, target.open("xb") as writer:
                        shutil.copyfileobj(reader, writer)
                def copy_tree():
                    if source.is_file():
                        return copy_file(source, dest)
                    dest.mkdir()
                    for item in entries:
                        target = safe_path(dest, item.relative_to(source))
                        target.parent.mkdir(parents=True, exist_ok=True)
                        copy_file(item, target)
                await asyncio.to_thread(copy_tree)
            else:
                if source.stat().st_dev != dest.parent.stat().st_dev:
                    raise UserError("Moving across filesystems requires an explicit copy first.")
                if source.is_file():
                    os.link(source, dest, follow_symlinks=False)
                    source.unlink()
                else:
                    dest.mkdir()
                    try:
                        source.rename(dest)
                    except OSError:
                        dest.rmdir()
                        raise
        await app.reply(event, app.ui.notice("success", "Copy complete" if copy else "Move complete",
                                             code(dest)))

    async def copy(event, query):
        await move_copy(event, query, True)

    async def remove(event, query):
        values = arguments(query)
        async with lock:
            if len(values) == 2 and values[0] == "--confirm":
                plan = app.db.get("file.remove")
                if not plan or plan["token"] != values[1] or time.time() > plan["until"]:
                    raise UserError("Deletion confirmation expired. Review the requested path again.")
                path = approved(app, plan["path"])
                disallow_active(app, path)
                unchanged(path, plan["stamp"])
                path.unlink()
                app.db.delete("file.remove")
                await app.reply(event, app.ui.notice("success", "File deleted", code(path)))
                return
            path, = targets(query, 1)
            disallow_active(app, path)
            stamp = identity(path)
            token = uuid4().hex[:10]
            app.db.set("file.remove", dict(path=str(path), stamp=stamp, token=token,
                                          until=time.time() + 180))
            ui = app.ui
            heading = ui.status("warning", "Review file deletion")
            review = lines(code(path), ui.row("Size", size(stamp[2])))
            confirm = ui.command("rm", f"--confirm {token}")
            for part in paragraphs(heading, review, confirm).pages():
                await app.reply(event, part)

    async def archive(event, query):
        source, = targets(query, 1)
        dest = approved(app, str(source) + ".zip")
        disallow_active(app, source)
        disallow_active(app, dest)
        paths = await asyncio.to_thread(files_at, source)
        for path in paths:
            identity(path)
        space(app, dest.parent, sum(path.stat().st_size for path in paths) + 1024**2)
        async with lock:
            await asyncio.to_thread(zip_files, paths, source.parent, dest)
        await app.reply(event, app.ui.notice("success", "Archive created", code(dest)))

    async def extract(event, query):
        source, dest = targets(query, 2)
        disallow_active(app, dest)
        identity(source)
        limit = app.config.integer("EXTRACT_MAX_MIB", 2048, 1, 8192) * 1024**2
        if not dest.parent.is_dir() or dest.exists():
            raise UserError("Extraction needs a new directory with an existing parent.")
        async with lock:
            free = shutil.disk_usage(dest.parent).free
            reserve = app.db.get("min_free_mib", app.config.integer("MIN_FREE_MIB", 1024, 64, 10**6))
            limit = min(limit, max(0, free - reserve * 1024**2))
            await asyncio.to_thread(extract_zip, source, dest, limit)
        await app.reply(event, app.ui.notice("success", "Extraction complete", code(dest)))

    async def split(event, query):
        from .transfer import split_file
        source, = targets(query, 1)
        stamp = identity(source)
        directory = approved(app, str(source) + ".parts")
        disallow_active(app, directory)
        space(app, source.parent, stamp[2])
        limit = app.db.get("split_mib", app.config.integer("SPLIT_SIZE_MB", 1900, 1, 1900)) * 1024**2
        async with lock:
            directory.mkdir(exist_ok=False)
            parts, digest = await asyncio.to_thread(split_file, source, directory, limit)
        ui = app.ui
        await app.reply(event, ui.notice("success", "Split complete", lines(
            ui.row("Parts", len(parts)), code(directory), ui.row("SHA-256", digest, mono=True),
        )))

    def disposable():
        candidates = []
        for task in app.db.tasks(limit=-1):
            data = task["data"]
            if task["status"] != "completed" or not data.get("receipt"):
                continue
            root = app.transfer.staging(task["id"])
            for item in data.get("parts", []):
                path = Path(item["path"])
                if path.is_relative_to(root):
                    with contextlib.suppress(OSError, UserError):
                        unchanged(safe_path(root, path), item["stamp"])
                        candidates.append(item)
        return candidates

    async def cleanup(event, query):
        values = arguments(query)
        ui = app.ui
        async with lock:
            if values == ["--dry-run"]:
                candidates = disposable()[:20]
                if not candidates:
                    await app.reply(event, ui.status("idle", "No eligible temporary files"))
                    return
                total = sum(item["stamp"][2] for item in candidates)
                token = uuid4().hex[:10]
                app.db.set("cleanup.review", dict(token=token, candidates=candidates,
                                                 until=time.time() + 180))
                heading = ui.status("warning", "Review temporary files")
                summary = lines(ui.row("Total", size(total)), ui.command("cleanup", f"--confirm {token}"))
                rows = [join(code(item["path"]), "  ", italic(size(item["stamp"][2])))
                        for item in candidates]
                for part in paragraphs(heading, lines(*rows), summary).pages():
                    await app.reply(event, part)
            elif len(values) == 2 and values[0] == "--confirm":
                plan = app.db.get("cleanup.review")
                if not plan or plan["token"] != values[1] or time.time() > plan["until"]:
                    raise UserError("Confirmation expired. Review cleanup again.")
                eligible = disposable()
                if any(item not in eligible for item in plan["candidates"]):
                    raise UserError("The reviewed candidates changed. Review cleanup again.")
                for item in plan["candidates"]:
                    path = Path(item["path"])
                    unchanged(path, item["stamp"])
                    path.unlink()
                    with contextlib.suppress(OSError):
                        path.parent.rmdir()
                app.db.delete("cleanup.review")
                await app.reply(event, ui.notice("success", "Temporary files removed",
                                                 ui.row("Files", len(plan["candidates"]))))
            else:
                raise UserError(f"Use {app.prefix}cleanup --dry-run to review eligible artifacts.")

    for name, usage, description, handler, aliases in (
        ("ls", "[DIR] [PAGE]", "List approved storage files.", listing, ()),
        ("find", "NAME [PAGE]", "Search the primary file root.", find, ()),
        ("info", "PATH", "Show path size and file count.", info, ()),
        ("storage", "", "Show free space by root.", storage, ("disk",)),
        ("mkdir", "DIR", "Create an approved directory.", mkdir, ()),
        ("mv", "SRC DST", "Move a file within a filesystem.", move_copy, ()),
        ("cp", "SRC DST", "Copy a file or directory.", copy, ()),
        ("rm", "FILE | --confirm TOKEN", "Review and confirm deletion of one file.", remove, ()),
        ("zip", "PATH", "Create an uncompressed ZIP archive.", archive, ()),
        ("unzip", "ZIP NEW_DIR", "Safely extract an archive to a fresh directory.", extract, ()),
        ("split", "FILE", "Split a file and report its SHA-256.", split, ()),
        ("checksum", "FILE", "Read SHA-256.", checksum, ()),
        ("cleanup", "--dry-run | --confirm TOKEN", "Review verified temporary cleanup.", cleanup, ()),
    ):
        add(name, "files", usage, description, handler, aliases)
