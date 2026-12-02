"""Opt-in ARM64/host smoke checks using a stopped service and Saved Messages only."""

import argparse
import asyncio
import hashlib
import os
import tempfile
from pathlib import Path

import aiohttp
from telethon import TelegramClient

from gramharbor.config import Config
from gramharbor.core import App
from gramharbor.db import Database
from gramharbor.downloads import install, task_root
from gramharbor.engines import MissingJob
from gramharbor.main import session_lock
from gramharbor.media import Media
from gramharbor.torrent import torrent
from gramharbor.transfer import Transfer, split_file


SOURCE = "https://raw.githubusercontent.com/python/cpython/main/LICENSE"
MEDIA = "https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4"


def encoded(value):
    if isinstance(value, dict):
        return b"d" + b"".join(encoded(key) + encoded(value[key]) for key in sorted(value)) + b"e"
    if isinstance(value, int):
        return f"i{value}e".encode()
    return str(len(value)).encode() + b":" + value


async def aria(app):
    for retain in (True, False):
        job = app.db.create("download", source=SOURCE, destination="saved",
                            retain=retain, local_only=retain)
        await asyncio.wait_for(app.downloads.execute(job["id"]), 45)
        task = app.db.task(job["id"])
        assert task["status"] == "completed", task["status"]
        data = task["data"]
        path = Path(data["files"][0])
        if retain:
            assert path.is_file() and path.stat().st_size > 100
        else:
            assert not path.exists() and data["receipt"] and data["reclaimed"] > 100
        print("PASS Aria2 store" if retain else "PASS Aria2 to Saved Messages with cleanup", flush=True)


async def qbit(app):
    task = app.db.create("download", retain=True, local_only=True)
    key = task["id"]
    result = app.downloads.engines["qbit"]
    mount = app.downloads.mounts["qbit"]
    root = task_root(mount, task)
    root.mkdir(parents=True)
    name, data = f"test-{key}.txt", f"GramHarbor fixture {key}\n".encode()
    path = root / name
    path.write_bytes(data)
    blob = encoded({b"info": {b"length": len(data), b"name": name.encode(),
                              b"piece length": 16384, b"private": 1,
                              b"pieces": hashlib.sha1(data, usedforsecurity=False).digest()}})
    digest, blob = await torrent(blob)
    qbit = mount.to_container(root)
    tag = f"gh-{key}"
    app.db.update(key, "submitting", engine="qbit", engine_id=digest)
    try:
        await result.add(blob, qbit, tag, False)
        for _ in range(25):
            try:
                _, _, info = await app.downloads.inspect(app.db.task(key))
                if info["done"]:
                    break
            except MissingJob:
                pass
            await asyncio.sleep(1)
        else:
            raise RuntimeError("qBittorrent did not verify the generated fixture.")
        await app.downloads.execute(key)
        assert app.db.task(key)["status"] == "completed" and path.read_bytes() == data
        await result.control("pause", digest)
        await result.control("resume", digest)
        print("PASS qBittorrent API, real add/recheck, ownership, pause/resume", flush=True)
    finally:
        try:
            await app.downloads.inspect(app.db.task(key))
        except MissingJob:
            pass
        else:
            await result.delete(digest)
        if path.is_file() and path.read_bytes() == data:
            path.unlink()
            root.rmdir()


async def multipart(app, scratch):
    app.db.set("split_mib", 1)
    directory = scratch / "multipart"
    directory.mkdir()
    path = directory / "gramharbor-smoke.bin"
    payload = b"GramHarbor integration fixture\n" * 39000
    path.write_bytes(payload)
    app.config.values["SPLIT_MODE"] = "raw"
    scratch_parts = scratch / "local-test"
    scratch_parts.mkdir()
    paths, digest = split_file(path, scratch_parts, 1024**2)
    assert hashlib.sha256(b"".join(part.read_bytes() for part in paths)).hexdigest() == digest
    task = app.db.create("upload", destination="saved", retain=False)
    await app.transfer.finish(task["id"], [path], directory)
    data = app.db.task(task["id"])["data"]
    assert len(data["parts"]) == 2 and all(p.get("message") for p in data["parts"])
    assert not path.exists() and data["join_sha256"] == digest
    received = hashlib.sha256()
    for part in data["parts"]:
        message = await app.client.get_messages("me", ids=part["message"])
        assert message.file.name == part["name"]
        async for chunk in app.client.iter_download(message.media):
            received.update(chunk)
    assert received.hexdigest() == digest
    print("PASS multipart filenames, downloaded SHA-256, receipts and cleanup", flush=True)


async def media(app):
    processor = Media(app)
    if not processor.available():
        raise RuntimeError("Missing FFmpeg")
    task = app.db.create("media", mode="audio", url=MEDIA, format="mp3", retain=False,
                         destination="saved", quality=720)
    await asyncio.wait_for(processor.execute(task["id"]), 60)
    assert app.db.task(task["id"])["status"] == "completed"
    print("PASS yt-dlp, FFprobe, FFmpeg and Telegram delivery", flush=True)


async def run(checks):
    config = Config.load()
    os.umask(0o077)
    config.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with session_lock(config.session), tempfile.TemporaryDirectory(dir=config.state) as temp:
        client = TelegramClient(str(config.session), config.integer("TELEGRAM_API_ID", 0, 1, 2**31-1),
                                config.get("TELEGRAM_API_HASH"), flood_sleep_threshold=0)
        scratch = Path(temp)
        db = Database(scratch / "smoke.sqlite")
        try:
            await client.connect()
            account = await client.get_me()
            assert account and not account.bot
            print(f"PASS existing personal session, Premium={bool(account.premium)}", flush=True)
            app = App(config, db, client, account.id)
            app.transfer = Transfer(app)
            async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True),
                                             timeout=aiohttp.ClientTimeout(total=20)) as http:
                install(app, http)
                for key in checks:
                    await {"aria": aria, "qbit": qbit, "media": media,
                           "multipart": lambda app: multipart(app, scratch)}[key](app)
        finally:
            await client.disconnect()
            db.connection.close()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--saved-messages", action="store_true", required=True)
    cli.add_argument("check", choices=("aria", "qbit", "multipart", "media"), nargs="+")
    args = cli.parse_args()
    asyncio.run(run(args.check))
