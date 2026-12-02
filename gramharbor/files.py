import asyncio
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import time
import zipfile
from pathlib import Path
from uuid import uuid4

from .config import UserError
from .core import arguments
from .downloads import held, reservation
from .paths import files_at, safe_component, safe_path
from .process import run_tool
from .progress import size
from .transfer import approved, identity, unchanged, zip_files
from .ui import code, italic, join, lines, paragraphs, shorten


async def disk_worker(function, *args):
    worker = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        await worker
        raise


def zip_plan(archive, target, budget):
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
    return planned


def extract_zip(source, target, budget):
    with zipfile.ZipFile(source) as archive:
        planned = zip_plan(archive, target, budget)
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


def allocated(path):
    meta = path.stat()
    if hasattr(meta, "st_blocks"):
        return meta.st_blocks * 512
    if os.name == "nt":
        import ctypes
        high = ctypes.c_ulong()
        low = ctypes.windll.kernel32.GetCompressedFileSizeW(str(path), ctypes.byref(high))
        return (high.value << 32) | (low & 0xffffffff)
    raise UserError("Allocated file sizes are unavailable on this filesystem.")


def disallow_active(app, path):
    for task in app.db.tasks(active=True, limit=-1):
        data = task["data"]
        referenced = [Path(item["path"]) for item in data.get("sources", [])]
        referenced.extend(map(Path, data.get("files", [])))
        if any(path.is_relative_to(other) or other.is_relative_to(path) for other in referenced):
            raise UserError("The path overlaps a live transfer.")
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

    async def storage(event, query):
        if query:
            task = app.db.task(query.strip())
            if not task:
                raise UserError("Unknown task.")
            data = task["data"]
            roots = [app.transfer.staging(task["id"])]
            if data.get("engine") in app.downloads.mounts:
                from .downloads import task_root
                roots.append(task_root(app.downloads.mounts[data["engine"]], task))
            for key in ("owned_root", "download_root", "media_root"):
                if data.get(key):
                    roots.append(Path(data[key]))
            paths = {Path(item["path"]) for item in data.get("sources", [])}
            paths.update(map(Path, data.get("files", [])))
            def measure():
                for root in roots:
                    if root.is_dir() and not root.is_symlink():
                        paths.update(files_at(root))
                return sum(allocated(path) for path in paths if path.is_file() and not path.is_symlink())
            usage = await asyncio.to_thread(measure)
            reclaimable = sum(allocated(Path(i["path"])) for i in disposable(task["id"]))
            await app.reply(event, paragraphs(app.ui.heading("Task disk usage"),
                            app.ui.row("Allocated files", size(usage)),
                            app.ui.row("Reviewed cleanup eligible", size(reclaimable)),
                            app.ui.row("Estimated extra staging", size(data["peak_staging"]))
                            if "peak_staging" in data else "Peak estimate unavailable"))
            return
        roots = {config.local for config in app.downloads.mounts.values()}
        roots.add(app.config.state)
        ui = app.ui
        volumes = []
        for root in sorted(roots):
            if root.exists():
                usage = shutil.disk_usage(root)
                volumes.append(lines(code(root), ui.bar(usage.used / usage.total if usage.total
                                                        else None),
                                     ui.row("Free", f"{size(usage.free)} / {size(usage.total)}"),
                                     ui.row("Reserved by jobs", size(held(app, root)))))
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
                required = sum(item.stat().st_size for item in entries)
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
                with reservation(app, dest.parent, required):
                    await disk_worker(copy_tree)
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
        required = sum(path.stat().st_size for path in paths) + 1024**2
        async with lock:
            with reservation(app, dest.parent, required):
                await disk_worker(zip_files, paths, source.parent, dest)
        await app.reply(event, app.ui.notice("success", "Archive created", code(dest)))

    async def extract(event, query):
        values = arguments(query)
        inplace = values[:1] == ["--in-place"]
        confirmation = None
        if inplace:
            values = values[1:]
            if len(values) == 4 and values[2] == "--confirm":
                confirmation = values.pop()
                values.pop()
        if len(values) != 2:
            raise UserError("Use .unzip [--in-place] ZIP NEW_DIR.")
        source, dest = (approved(app, value) for value in values)
        async with lock:
            disallow_active(app, dest)
            stamp = identity(source)
            if not dest.parent.is_dir() or dest.exists():
                raise UserError("Extraction needs a new directory with an existing parent.")
            limit = app.config.integer("EXTRACT_MAX_MIB", 0, 0, 2**43) * 1024**2
            with zipfile.ZipFile(source) as archive:
                planned = zip_plan(archive, dest, limit or 2**63)
                required = sum(info.file_size for _, _, info in planned.values())
            if inplace:
                disallow_active(app, source)
                binary = app.config.get("HATCHZIP_BIN")
                if not binary:
                    raise UserError("Configure HATCHZIP_BIN to enable in-place extraction.")
                if source.suffix.lower() != ".zip" or source.stat().st_dev != dest.parent.stat().st_dev:
                    raise UserError("In-place extraction needs a single ZIP on the destination filesystem.")
                floor = app.db.get("min_free_mib", app.config.integer("MIN_FREE_MIB", 1024, 64, 10**6))
                margin = str(floor * 1024**2 + held(app, dest.parent))
                options = ["-o", dest, "--keep-free", margin]
                report = json.loads(await run_tool(binary, "check", source, *options, "--json"))
                entry, = report["archives"]
                plan = entry["space_plan"]
                if (entry["state"] != "fresh" or entry["format"] != "zip"
                        or Path(entry["archive_path"]) != source or entry["archive_size_bytes"] != stamp[2]
                        or plan["fits_in_place"] is not True):
                    raise UserError("HatchZip could not verify a fresh, single ZIP that fits.")
                required = plan["needed_bytes"]
                review = [str(source), stamp, str(dest), required]
                if confirmation is None:
                    token = uuid4().hex[:12]
                    app.db.set("unzip.review", dict(token=token, review=review, until=time.time()+180))
                    args = shlex.join(["--in-place", str(source), str(dest), "--confirm", token])
                    await app.reply(event, paragraphs(app.ui.status("warning", "This consumes the original ZIP"),
                                    app.ui.row("Peak extra space", size(required)), app.ui.command("unzip", args)))
                    return
                saved = app.db.get("unzip.review", {})
                if (saved.get("token") != confirmation or saved.get("review") != review
                        or saved.get("until", 0) < time.time()):
                    raise UserError("The review changed or expired. Request another estimate.")
                unchanged(source, stamp)
                with reservation(app, dest.parent, required):
                    app.db.delete("unzip.review")
                    await run_tool(binary, "extract", source, *options, "--yes", "--verify-first", "--quiet")
            else:
                with reservation(app, dest.parent, required):
                    await disk_worker(extract_zip, source, dest, required)
        await app.reply(event, app.ui.notice("success", "Extraction complete", code(dest)))

    async def split(event, query):
        from .transfer import split_file
        source, = targets(query, 1)
        stamp = identity(source)
        directory = approved(app, str(source) + ".parts")
        disallow_active(app, directory)
        limit = app.db.get("split_mib", app.config.integer("SPLIT_SIZE_MB", 1900, 1, 1900)) * 1024**2
        async with lock:
            with reservation(app, source.parent, stamp[2]):
                directory.mkdir(exist_ok=False)
                parts, digest = await disk_worker(split_file, source, directory, limit)
        ui = app.ui
        await app.reply(event, ui.notice("success", "Split complete", lines(
            ui.row("Parts", len(parts)), code(directory), ui.row("SHA-256", digest, mono=True),
        )))

    def disposable(task_id=None):
        candidates = []
        tasks = app.db.tasks(limit=-1)
        references = {}
        for record in tasks:
            data = record["data"]
            paths = {Path(item["path"]) for item in data.get("sources", [])}
            paths.update(map(Path, data.get("files", [])))
            for key in ("path", "download_root", "owned_root", "media_root"):
                if data.get(key):
                    paths.add(Path(data[key]))
            if record["status"] not in {"completed", "failed", "cancelled"}:
                paths.add(app.transfer.staging(record["id"]))
            references[record["id"]] = paths
        protected = set().union(*references.values())
        for task in tasks:
            if task_id and task["id"] != task_id:
                continue
            data = task["data"]
            completed = task["status"] == "completed" and data.get("receipt")
            abandoned = task_id and task["status"] in {"failed", "cancelled"}
            if not (completed or abandoned):
                continue
            root = app.transfer.staging(task["id"])
            records = {Path(item["path"]): item["stamp"] for item in data.get("parts", [])
                       if "path" in item and Path(item["path"]).parent == root}
            if abandoned and data.get("staging_started") and root.is_dir():
                # Interrupted preparation may precede the physical part manifest.
                names = {task["id"] + ".zip", task["id"] + ".7z", "archive-input.txt"}
                for path in root.iterdir():
                    if (path.name in names or re.fullmatch(re.escape(task["id"]) +
                            r"(?:\.7z\.\d+|\.zip\.part\d{4,})", path.name)):
                        records.setdefault(path, None)
            attachment_dir = root.with_name(task["id"] + "-attachment")
            if (abandoned and not data.get("retain") and data.get("attachment")
                    and data.get("download_root") == str(attachment_dir)):
                partial = attachment_dir / ".incomplete"
                other_refs = set().union(*(paths for key, paths in references.items()
                                           if key != task["id"]))
                if not any(partial.is_relative_to(p) or p.is_relative_to(partial) for p in other_refs):
                    with contextlib.suppress(OSError, UserError):
                        if str(partial) not in data.get("files", []) and all(
                                i["path"] != str(partial) for i in data.get("sources", [])):
                            candidates.append(dict(path=str(partial), stamp=identity(safe_path(attachment_dir, partial))))
            for path, stamp in records.items():
                if any(path.is_relative_to(other) or other.is_relative_to(path) for other in protected):
                    continue
                with contextlib.suppress(OSError, UserError):
                    current = identity(safe_path(root, path))
                    if stamp is None or stamp == current:
                        candidates.append(dict(path=str(path), stamp=current))
        return candidates

    async def cleanup(event, query):
        values = arguments(query)
        ui = app.ui
        async with lock:
            if values[:1] == ["--dry-run"] and len(values) <= 2:
                task_id = values[1] if len(values) == 2 else None
                candidates = disposable(task_id)[:20]
                if not task_id:
                    temp = app.transfer.staging("reserved").parent
                    known = {record["id"] for record in app.db.tasks(limit=-1)}
                    if temp.is_dir():
                        unknown = [p.name for p in temp.iterdir() if re.fullmatch(
                            r"[a-f0-9]{12}(?:-(?:drive|media|attachment))?", p.name)
                            and p.name[:12] not in known and p.is_dir() and not p.is_symlink()]
                        if unknown:
                            await app.reply(event, paragraphs(ui.heading("Staging without task records"),
                                            *[code(name) for name in sorted(unknown)[:20]],
                                            "Ownership requires manual review."))
                if not candidates:
                    await app.reply(event, ui.status("idle", "No eligible temporary files"))
                    return
                total = sum(allocated(Path(item["path"])) for item in candidates)
                token = uuid4().hex[:10]
                app.db.set("cleanup.review", dict(token=token, candidates=candidates, task_id=task_id,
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
                eligible = disposable(plan.get("task_id"))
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

    details = {
        "ls": (("DIR", "Defaults to the first approved root. Quote paths with spaces."),
               ("PAGE", "Show 24 results per page. Default is page 1.")),
        "find": (("NAME", "Search by file or folder name. Quote names with spaces."),
                 ("PAGE", "Show 24 results per page. Default is page 1.")),
        "rm": (("--confirm TOKEN", "Delete the exact file shown in the review within three minutes."),),
        "unzip": (
            ("ZIP NEW_DIR", "Extract to a new directory and keep the ZIP."),
            ("--in-place", "Review a low-space extraction that consumes the original ZIP. Requires HatchZip."),
            ("--confirm TOKEN", "Run the reviewed in-place extraction with the same paths within three minutes."),
        ),
        "cleanup": (
            ("--dry-run [TASK]", "Review eligible files for one task or scan for delivered temporary artifacts."),
            ("--confirm TOKEN", "Remove only the files covered by that review."),
        ),
    }
    for name, usage, description, handler, aliases in (
        ("ls", "[DIR] [PAGE]", "List approved storage files.", listing, ()),
        ("find", "NAME [PAGE]", "Search the primary file root.", find, ()),
        ("info", "PATH", "Show path size and file count.", info, ()),
        ("storage", "[TASK]", "Show free space by root.", storage, ("disk",)),
        ("mkdir", "DIR", "Create an approved directory.", mkdir, ()),
        ("mv", "SRC DST", "Move a file within a filesystem.", move_copy, ()),
        ("cp", "SRC DST", "Copy a file or directory.", copy, ()),
        ("rm", "FILE | --confirm TOKEN", "Review and confirm deletion of one file.", remove, ()),
        ("zip", "PATH", "Create an uncompressed ZIP archive.", archive, ()),
        ("unzip", "ZIP NEW_DIR | --in-place ZIP NEW_DIR [--confirm TOKEN]",
         "Safely extract an archive to a fresh directory.", extract, ()),
        ("split", "FILE", "Split a file and report its SHA-256.", split, ()),
        ("checksum", "FILE", "Read SHA-256.", checksum, ()),
        ("cleanup", "--dry-run [TASK] | --confirm TOKEN", "Review verified temporary cleanup.", cleanup, ()),
    ):
        add(name, "files", usage, description, handler, aliases, details=details.get(name, ()))
