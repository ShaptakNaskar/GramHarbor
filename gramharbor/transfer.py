import asyncio
import hashlib
import os
import re
import shutil
import time
import zipfile
from contextlib import closing, nullcontext
from pathlib import Path

from telethon import functions, helpers, types
from telethon.errors import FloodWaitError

from .config import UserError
from .core import arguments
from .downloads import reservation
from .engines import MissingJob
from .paths import files_at, safe_component, safe_path
from .process import run_tool
from .volumes import VolumeReader, plan_volumes


MIB = 1024**2
DELIVERY_USAGE = "[--keep] [--local-only | --to DEST]"
KEEP_DETAIL = ("--keep", "Keep the local files after verified delivery.")
LOCAL_DETAIL = ("--local-only", "Keep the files on disk without sending them.")
DEST_DETAIL = ("--to DEST", "Send to saved (the default), drive if configured, or an approved alias.")
DELIVERY_DETAILS = (KEEP_DETAIL, LOCAL_DETAIL, DEST_DETAIL)


def telegram_upload_concurrency(app):
    override = app.db.get("telegram_upload_concurrency")
    return app.config.integer("TELEGRAM_UPLOAD_CONCURRENCY", 1, 1, 4) if override is None else override


async def upload_chunks(app, path, size, concurrency, progress, reader=None):
    chunk_size = 512 * 1024
    count = (size + chunk_size - 1) // chunk_size
    file_id = helpers.generate_random_long()
    sent = 0

    async def save(index, chunk):
        nonlocal sent
        request = functions.upload.SaveBigFilePartRequest(file_id, index, count, chunk)
        if not await app.telegram(app.client, request):
            raise OSError("Telegram rejected an upload chunk")
        sent += len(chunk)
        progress(sent, size)

    with (path.open("rb") if reader is None else nullcontext(reader)) as source:
        for start in range(0, count, concurrency):
            async with asyncio.TaskGroup() as group:
                for index in range(start, min(start + concurrency, count)):
                    chunk = source.read(chunk_size)
                    if len(chunk) != min(chunk_size, size - index * chunk_size):
                        raise UserError("Source size changed during upload.")
                    group.create_task(save(index, chunk))
    return types.InputFileBig(file_id, count, path.name)


def transfer_options(app, query, workflow):
    values, options = [], {}
    tokens = iter(arguments(query))
    for token in tokens:
        if token in {"--keep", "--local-only", "--delete"}:
            options[token[2:].replace("-", "_")] = True
        elif token == "--to":
            options["destination"] = next(tokens, None)
            if options["destination"] is None:
                raise UserError("Provide an approved destination name after --to.")
        elif token.startswith("--"):
            raise UserError("Unknown transfer option.")
        else:
            values.append(token)
    if options.get("delete"):
        raise UserError("Use the reviewed cleanup command for eligible task files.")
    if options.get("local_only") and options.get("destination"):
        raise UserError("--local-only cannot be combined with --to.")
    options["retain"] = bool(options.pop("keep", False) or options.get("local_only")
                             or not app.db.get(f"cleanup.{workflow}",
                                               app.config.flag(workflow.upper() + "_CLEANUP", True)))
    options["destination"] = options.get("destination", "saved")
    if not options.get("local_only"):
        app.transfer.destination(options["destination"])
    return values, options


def approved(app, value, allowed=None):
    roots = allowed if allowed is not None else [
        Path(item).expanduser().absolute() for item in app.config.get("FILE_ROOTS").split(os.pathsep)
        if item
    ]
    if not roots:
        raise UserError("Configure a file root before using this command.")
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = roots[0] / candidate
    for root in roots:
        private = (app.config.state, app.config.session.parent)
        if any(candidate.is_relative_to(path) or path.is_relative_to(root) for path in private):
            raise UserError("Private state and sessions must be outside approved file roots.")
        if candidate.is_relative_to(root):
            return safe_path(root, candidate)
    raise UserError("Path is outside approved storage.")


def identity(path):
    meta = path.stat()
    if not path.is_file() or path.is_symlink() or meta.st_nlink != 1:
        raise UserError("A transfer file is missing, linked, or unsupported.")
    return [meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns]


def unchanged(path, stamp):
    if identity(path) != stamp:
        raise UserError("A transfer file changed after preparation. Sources were retained.")


def split_file(source, directory, limit):
    digest = hashlib.sha256()
    parts = []
    with source.open("rb") as reader:
        remaining = source.stat().st_size
        while remaining:
            part = directory / f"{source.name}.part{len(parts) + 1:04}"
            with part.open("xb") as writer:
                size = min(remaining, limit)
                remaining -= size
                while size:
                    chunk = reader.read(min(size, MIB))
                    if not chunk:
                        raise UserError("The source changed during splitting.")
                    size -= len(chunk)
                    digest.update(chunk)
                    writer.write(chunk)
            parts.append(part)
    return parts, digest.hexdigest()


def zip_files(paths, parent, target):
    with zipfile.ZipFile(target, "x", allowZip64=True, compression=zipfile.ZIP_STORED) as archive:
        for path in paths:
            archive.write(path, path.relative_to(parent).as_posix())


class Transfer:
    def __init__(self, app):
        self.app = app
        self.upload_lock = asyncio.Lock()
        self.prepare_lock = asyncio.Lock()

    def destination(self, alias):
        if alias == "saved":
            return "me"
        if alias == "drive" and getattr(self.app, "drive", None) and self.app.drive.available():
            return "drive"
        if re.fullmatch(r"[a-zA-Z0-9_]+", alias or ""):
            value = self.app.config.get("DEST_" + alias.upper())
            if re.fullmatch(r"-100[0-9]+", value):
                return int(value)
        raise UserError("Destination is unavailable. Use saved or a configured destination alias.")

    def staging(self, task_id):
        root = Path(self.app.config.get("TEMP_ROOT", str(self.app.config.state / "temp"))).absolute()
        return safe_path(root, root / task_id)

    async def prepare(self, task, paths, parent):
        app = self.app
        task_id = task["id"]
        data = task["data"]
        if data.get("parts"):
            return data["parts"]
        if data.get("staging_started"):
            raise UserError("Preparation was interrupted. Its staging and sources were preserved.")
        limit = app.db.get("split_mib", app.config.integer("SPLIT_SIZE_MB", 1900, 1, 1900)) * MIB
        total = sum(path.stat().st_size for path in paths)
        for path in paths:
            for component in path.relative_to(parent).parts:
                safe_component(component)
        if not paths or total == 0:
            raise UserError("Telegram cannot deliver an empty file set.")
        if len(paths) == 1 and paths[0].stat().st_size <= limit:
            prepared = paths
        elif app.config.get("SPLIT_MODE", "raw") == "raw":
            stamps = [identity(path) for path in paths]
            name = paths[0].name if len(paths) == 1 else f"{task_id}.zip"
            parts, digest = await asyncio.to_thread(plan_volumes, paths, parent, name, limit)
            for path, stamp in zip(paths, stamps):
                unchanged(path, stamp)
            app.db.update(task_id, "uploading", parts=parts, peak_staging=0, join_sha256=digest, join_name=name)
            return parts
        else:
            async with self.prepare_lock:
                if app.config.get("SPLIT_MODE") != "7z":
                    raise UserError("Use raw or 7z for SPLIT_MODE.")
                binary = shutil.which("7zz") or shutil.which("7z")
                if not binary:
                    raise UserError("Install 7-Zip or configure raw splitting.")
                directory = self.staging(task_id)
                directory.mkdir(parents=True, exist_ok=False)
                peak = total + 16 * MIB
                app.db.update(task_id, "processing", staging_started=True,
                              peak_staging=peak, preparation="archive")
                with reservation(app, directory, peak):
                    listing = directory / "archive-input.txt"
                    listing.write_text("\n".join(str(path) for path in paths), encoding="utf-8")
                    target = directory / f"{task_id}.7z"
                    try:
                        await run_tool(binary, "a", "-mx=0", "-mmt=1", "-scsUTF-8",
                                       f"-v{limit}b", target, f"@{listing}", line=lambda _: None)
                    finally:
                        listing.unlink()
                    prepared = sorted(directory.glob("*.7z.*"))
                    if not prepared:
                        raise UserError("7-Zip produced no volumes.")
        parts = [{"path": str(path), "stamp": identity(path), "state": "ready"} for path in prepared]
        app.db.update(task_id, "uploading", parts=parts)
        return parts

    async def deliver_telegram(self, task_id, entity, parts):
        app = self.app
        aggregate = sum(part["length"] if "segments" in part else part["stamp"][2] for part in parts)
        complete = 0
        async with self.upload_lock:
            concurrency = telegram_upload_concurrency(app)
            for index, part in enumerate(parts, 1):
                marker = f"GramHarbor {task_id} {index}/{len(parts)}"
                logical = "segments" in part
                if logical:
                    length, name = part["length"], part["name"]
                else:
                    path = Path(part["path"])
                    length, name = part["stamp"][2], path.name
                    unchanged(path, part["stamp"])
                if part["state"] == "sending":
                    history = (app.client.iter_messages(entity, ids=[part["message"]])
                               if part.get("message") else
                               app.client.iter_messages(entity, search=marker, limit=None))
                    async for message in history:
                        if (message and message.out and message.raw_text == marker and message.document
                                and message.document.size == length
                                and getattr(getattr(message, "file", None), "name", None)
                                in (None, name)):
                            part.update(state="accepted", message=message.id,
                                        media=message.document.id)
                            app.db.update(task_id, parts=parts)
                            break
                    else:
                        if not part.pop("resend_unconfirmed", False):
                            raise UserError(f"Part {index}/{len(parts)} has no verified receipt. "
                                            f"Check the destination before using .retry {task_id} "
                                            "--resend-unconfirmed. A duplicate is possible.")
                if part["state"] == "accepted":
                    complete += length
                    continue
                part.pop("resend_unconfirmed", None)
                part["state"] = "ready"
                app.db.update(task_id, "uploading", parts=parts, metrics={})
                timestamp = time.monotonic()
                last = timestamp

                def progress(sent, total):
                    nonlocal last
                    now = time.monotonic()
                    if now - last >= 1 or sent == total:
                        last = now
                        app.db.update(task_id, metrics=dict(current=complete + sent,
                            total=aggregate, rate=int(sent / max(now - timestamp, 0.05)),
                            part=index, parts=len(parts), part_current=sent, part_total=total))

                if logical:
                    sources = app.db.task(task_id)["data"]["sources"]
                    paths = [Path(item["path"]) for item in sources]

                    async def stage_volume(parallel):
                        with closing(VolumeReader(part, paths)) as reader:
                            if parallel:
                                handle = await upload_chunks(app, Path(name), length, concurrency,
                                                             progress, reader=reader)
                            else:
                                handle = await app.client.upload_file(reader, file_size=length,
                                                                      file_name=name, progress_callback=progress)
                            reader.verify()
                            return handle

                    if concurrency > 1 and length > 10 * MIB:
                        try:
                            upload = await stage_volume(True)
                        except* (ConnectionError, OSError):
                            upload = await app.telegram(stage_volume, False)
                    else:
                        upload = await app.telegram(stage_volume, False)
                else:
                    upload = str(path)
                if not logical and concurrency > 1 and length > 10 * MIB:
                    try:
                        upload = await upload_chunks(app, path, length, concurrency, progress)
                    except* (ConnectionError, OSError):
                        # Chunk staging cannot publish a message. Sequential retry is safe.
                        upload = str(path)
                    unchanged(path, part["stamp"])
                part["state"] = "sending"
                app.db.update(task_id, parts=parts)
                try:
                    message = await app.telegram(app.client.send_file, entity, upload,
                                                 caption=marker, force_document=True,
                                                 parse_mode=None, progress_callback=progress)
                except FloodWaitError as error:
                    part["state"] = "ready"
                    app.db.update(task_id, parts=parts)
                    raise UserError(f"Telegram requested a {error.seconds}s wait. Retry after it.") from None
                document = getattr(message, "document", None)
                if not document or document.size != length or not message.id:
                    raise UserError("Telegram did not return a matching delivery receipt.")
                part.update(state="accepted", message=message.id, media=document.id)
                complete += length
                app.db.update(task_id, parts=parts)
        return f"Telegram accepted {len(parts)} document(s) and reported matching sizes"

    async def finish(self, task_id, paths, root=None):
        app = self.app
        task = app.db.task(task_id)
        data = task["data"]
        if not data.get("sources"):
            sources = [{"path": str(path), "stamp": identity(path)} for path in paths]
            data = app.db.update(task_id, "processing", sources=sources, owned_root=str(root) if root else None,
                                 files=[str(path) for path in paths], metrics={})["data"]
        if not data.get("receipt"):
            paths = [Path(source["path"]) for source in data["sources"]]
            for path, source in zip(paths, data["sources"]):
                unchanged(path, source["stamp"])
            root = Path(data["owned_root"]) if data.get("owned_root") else root
            entity = self.destination(data["destination"])
            if entity == "drive":
                app.db.update(task_id, "uploading", metrics={})
                receipt = await app.drive.upload(task_id, paths, root)
            else:
                parts = await self.prepare(app.db.task(task_id), paths, root or paths[0].parent)
                receipt = await self.deliver_telegram(task_id, entity, parts)
            data = app.db.update(task_id, "cleanup_pending", receipt=receipt)["data"]
        await self.cleanup(task_id, data)

    async def cleanup(self, task_id, data):
        app = self.app
        root = Path(data["owned_root"]) if data.get("owned_root") else None
        keep = data["retain"] or not root
        reason = ""
        if not keep:
            for task in app.db.tasks(active=True, limit=-1):
                if task["id"] == task_id:
                    continue
                other = task["data"]
                if paths := ([other["path"]] if other.get("path") else other.get("files", [])):
                    if any(Path(path).is_relative_to(root) or root.is_relative_to(Path(path))
                           for path in paths):
                        keep, reason = True, "Another active task also references these files."
                        break
        if not keep and data.get("engine") == "qbit":
            if data.get("seed") or app.db.get("seed", app.config.flag("QBIT_SEED")):
                keep, reason = True, "Seeding policy retained the source."
            elif not data.get("unlink_engine"):
                task = app.db.task(task_id)
                try:
                    _, engine, info = await app.downloads.inspect(task)
                except MissingJob:
                    if not data.get("detach_intent"):
                        raise UserError("The engine job vanished. Sources were retained.") from None
                else:
                    if not info["done"]:
                        raise UserError("The torrent is no longer complete. Sources were retained.")
                    app.db.update(task_id, detach_intent=True)
                    await engine.control("pause", data["engine_id"])
                    await engine.delete(data["engine_id"])
                    try:
                        await engine.entry(data["engine_id"])
                    except MissingJob:
                        pass
                    else:
                        raise UserError("qBittorrent still has this torrent. Sources were retained.")
                app.db.update(task_id, unlink_engine=True)
        sources = [] if keep else data["sources"]
        staged = []
        if not app.config.flag("KEEP_TEMP_FILES"):
            directory = self.staging(task_id)
            staged = [part for part in data.get("parts", [])
                      if "path" in part and Path(part["path"]).is_relative_to(directory)]
        cleaned = set(data.get("cleaned", []))
        pending = []
        for item in sources + staged:
            path = Path(item["path"])
            boundary = self.staging(task_id) if item in staged else root
            path = safe_path(boundary, path)
            if str(path) in cleaned:
                continue
            if not path.exists() and data.get("delete_intent") == str(path):
                cleaned.add(str(path))
                continue
            unchanged(path, item["stamp"])
            pending.append((path, boundary))
        app.db.update(task_id, "cleaning", cleaned=sorted(cleaned))
        for path, boundary in pending:
            item = next(item for item in sources + staged if item["path"] == str(path))
            unchanged(safe_path(boundary, path), item["stamp"])
            app.db.update(task_id, delete_intent=str(path))
            path.unlink()
            cleaned.add(str(path))
            app.db.update(task_id, delete_intent=None, cleaned=sorted(cleaned))
            parent = path.parent
            while parent.is_relative_to(boundary):
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
        reclaimed = sum(item["stamp"][2] for item in sources + staged
                        if item["path"] in cleaned)
        app.db.update(task_id, "completed", kept=keep, retention_note=reason,
                      reclaimed=reclaimed, metrics={}, error=None)

    async def upload(self, task_id):
        data = self.app.db.task(task_id)["data"]
        if data.get("sources"):
            await self.finish(task_id, [])
            return
        path = approved(self.app, data["path"])
        if path.is_symlink() or not path.exists():
            raise UserError("The requested file or directory does not exist.")
        await self.finish(task_id, files_at(path))

    async def tgdl(self, task_id):
        app = self.app
        task = app.db.task(task_id)
        data = task["data"]
        if data.get("sources"):
            await self.finish(task_id, [])
            return
        if "files" in data:
            paths = list(map(Path, data["files"]))
            root = Path(data["download_root"])
        else:
            chat, msg = data["attachment"]
            item = await app.client.get_messages("me" if chat == app.owner else chat, ids=msg)
            if not item or not item.file:
                raise UserError("The Telegram attachment is no longer available.")
            name = safe_component(item.file.name or f"attachment{item.file.ext or '.bin'}")
            base = Path(app.config.get("STORAGE_ROOT", str(app.config.state / "stored"))).absolute()
            root = (safe_path(base, base / task_id) if data["retain"]
                    else self.staging(task_id).with_name(task_id + "-attachment"))
            root.mkdir(parents=True, exist_ok=bool(data.get("download_root")))
            if data.get("download_root") and str(root) != data["download_root"]:
                raise UserError("The attachment directory changed.")
            app.db.update(task_id, "downloading", download_root=str(root))
            path = safe_path(root, root / name)
            partial = safe_path(root, root / ".incomplete")
            if partial.exists():
                identity(partial)
            with reservation(app, root, item.file.size or 0), partial.open("wb" if partial.exists() else "xb") as stream:
                result = await app.telegram(app.client.download_media, item, file=stream)
                received = stream.tell()
            if (result is not stream or received <= 0
                    or (item.file.size is not None and received != item.file.size)):
                raise UserError("Telegram attachment size could not be verified.")
            partial.replace(path)
            paths = [path]
            app.db.update(task_id, files=[str(path)])
        if data.get("local_only"):
            app.db.update(task_id, "completed", kept=True, error=None,
                          file_sizes=[path.stat().st_size for path in paths])
        else:
            await self.finish(task_id, paths, root)


def install(app):
    transfer = app.transfer = Transfer(app)
    app.workflows.update(upload=transfer.upload, tgdl=transfer.tgdl)
    add = app.registry.add

    async def upload(event, query, drive=False):
        values, options = transfer_options(app, query + (" --to drive" if drive else ""), "leech")
        if len(values) != 1 or options.get("local_only"):
            raise UserError("Provide one approved upload path. Quote paths with spaces.")
        path = approved(app, values[0])
        task = app.db.create("upload", path=str(path), **(options | {"retain": True}))
        await app.reply(event, app.ui.queued([task["id"]], "Upload queued"))

    async def tgdl(event, query):
        values, options = transfer_options(app, query, "leech")
        if values or not event.is_reply or (item := await event.get_reply_message()) is None or not item.file:
            raise UserError("Reply to a Telegram attachment with --keep, --local-only or --to DEST.")
        if "--to" not in arguments(query):
            if not options["retain"]:
                raise UserError("Choose --keep, --local-only or an onward --to destination.")
            options["local_only"] = True
        elif ((options["destination"] == "saved" and event.chat_id == app.owner)
              or transfer.destination(options["destination"]) == event.chat_id):
            raise UserError("Choose a destination other than the attachment's source chat.")
        task = app.db.create("tgdl", attachment=[event.chat_id, item.id], **options)
        await app.reply(event, app.ui.queued([task["id"]], "Attachment queued"))

    transfer.queue_upload = upload
    add("upload", "transfers", "PATH [--keep] [--to DEST]", "Upload an existing file or folder.",
        upload, details=(("PATH", "Quote paths with spaces. The existing source is always kept."),
                         ("--keep", "Optional because the source is already preserved."), DEST_DETAIL))
    add("tgdl", "transfers", "--keep [--to DEST] | --local-only | --to DEST",
        "Download a replied-to attachment.", tgdl, details=(
            ("--keep", "Save locally. With --to, also keep a copy after delivery."),
            LOCAL_DETAIL,
            ("--to DEST", "Forward to an approved destination other than the source chat."),
        ))
