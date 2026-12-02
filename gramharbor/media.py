import asyncio
import contextlib
import ipaddress
import re
import shutil
import sys
from pathlib import Path

from .config import UserError, private_path
from .core import arguments
from .downloads import reservation, space
from .paths import PublicResolver, files_at, public_url, safe_path
from .process import run_tool
from .progress import elapsed
from .transfer import DELIVERY_DETAILS, DELIVERY_USAGE, transfer_options
from .ui import paragraphs, pre


QUALITY = {360, 480, 720, 1080, 1440, 2160}
AUDIO = {"mp3": "libmp3lame", "opus": "libopus", "m4a": "aac", "flac": "flac"}


async def relay(reader, writer):
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def socks_connection(reader, writer):
    remote = None
    try:
        async with asyncio.timeout(12):
            version, length = await reader.readexactly(2)
            methods = await reader.readexactly(length)
            if version != 5 or 0 not in methods:
                return
            writer.write(b"\x05\x00")
            await writer.drain()
            version, operation, _, kind = await reader.readexactly(4)
            if version != 5 or operation != 1 or kind not in (1, 3, 4):
                return
            if kind == 3:
                hostname = (await reader.readexactly((await reader.readexactly(1))[0])).decode("ascii")
            else:
                hostname = str(ipaddress.ip_address(await reader.readexactly(4 if kind == 1 else 16)))
            port = int.from_bytes(await reader.readexactly(2), "big")
            if port not in (80, 443):
                raise UserError("Media connections use HTTP and HTTPS ports.")
            ips = await PublicResolver().resolve(hostname, port)
            for address in ips:
                try:
                    source, remote = await asyncio.open_connection(address["host"], port)
                    break
                except OSError:
                    continue
            if not remote:
                raise OSError("Media host unreachable")
            writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
        async with asyncio.timeout(900):
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(relay(reader, remote))
                tasks.create_task(relay(source, writer))
    except (UserError, OSError, ValueError, TimeoutError, asyncio.IncompleteReadError):
        if remote is None:
            with contextlib.suppress(OSError):
                writer.write(b"\x05\x02\x00\x01\x00\x00\x00\x00\x00\x00")
                await writer.drain()
    except ExceptionGroup:
        pass
    finally:
        writer.close()
        if remote:
            remote.close()


def media_options(query, default_quality, mode):
    values = arguments(query)
    rest, flags = [], {"quality": default_quality}
    iterator = iter(values)
    for value in iterator:
        if value == "--quality":
            quality = (next(iterator, "") or "").removesuffix("p")
            if not quality.isascii() or not quality.isdecimal() or int(quality) not in QUALITY:
                raise UserError("Quality must be 360p, 480p, 720p, 1080p, 1440p or 2160p.")
            flags["quality"] = int(quality)
        elif value == "--format":
            fmt = next(iterator, "")
            if fmt not in AUDIO or mode != "audio":
                raise UserError("Audio formats are mp3, opus, m4a and flac.")
            flags["format"] = fmt
        elif value == "--subs":
            flags["subtitles"] = True
        elif value == "--embed-thumbnail":
            flags["cover"] = True
        else:
            rest.append(value)
    import shlex
    return shlex.join(rest), flags


class Media:
    def __init__(self, app):
        self.app = app
        self.lock = asyncio.Lock()
        self.ffmpeg = shutil.which("ffmpeg")
        self.ffprobe = shutil.which("ffprobe")

    def available(self):
        return bool(self.ffmpeg and self.ffprobe and self.app.config.flag("MEDIA_ENABLED", True))

    async def invoke(self, url, *options, line=None):
        destination = await public_url(url)
        if destination.port not in (None, 80, 443):
            raise UserError("Media connections use HTTP and HTTPS ports.")
        cookies = self.app.config.get("MEDIA_COOKIES")
        auth = []
        if cookies:
            private_path(Path(cookies))
            private_path(Path(cookies).absolute().parent)
            auth = ["--cookies", cookies]
        async with await asyncio.start_server(socks_connection, "127.0.0.1", 0, limit=131072) as server:
            port = server.sockets[0].getsockname()[1]
            return await run_tool(sys.executable, "-m", "yt_dlp", "--ignore-config",
                                  "--no-plugin-dirs", "--downloader", "native",
                                  "--proxy", f"socks5h://127.0.0.1:{port}",
                                  "--socket-timeout", "15", "--retries", "2", "--fragment-retries", "2",
                                  "--ffmpeg-location", self.ffmpeg,
                                  "--postprocessor-args",
                                  "ffmpeg_i:-threads 1 -protocol_whitelist file,pipe,crypto,data",
                                  "--postprocessor-args", "ffmpeg_o:-threads 1",
                                  *auth, *options, "--", url, line=line)

    async def transcode(self, task_id, path, fmt, thumbnail=None):
        duration = await run_tool(self.ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe",
                                  "-show_entries", "format=duration", "-of", "csv=p=0", path)
        total = float(duration) if duration.replace(".", "").isdecimal() else 0
        target = path.with_name(path.stem + f".converted.{fmt}")

        def progress(line):
            key, _, value = line.partition("=")
            if key == "out_time_us" and value.isdecimal():
                seconds = int(value) / 10**6
                detail = elapsed(seconds) + (f" / {elapsed(total)}" if total else "")
                self.app.db.update(task_id, metrics={"state": "FFmpeg encoded " + detail})

        visual = ["-protocol_whitelist", "file,pipe", "-i", thumbnail, "-map", "0:a:0",
                  "-map", "1:v:0", "-c:v", "mjpeg", "-disposition:v:0", "attached_pic"]
        await run_tool(self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
                       "-progress", "pipe:1", "-threads", "1", "-protocol_whitelist", "file,pipe",
                       "-i", path, *(visual if thumbnail and fmt in {"mp3", "m4a"} else ["-vn"]),
                       "-map_metadata", "0", "-threads", "1", "-c:a", AUDIO[fmt], target, line=progress)
        if not target.is_file() or target.stat().st_size == 0:
            raise UserError("FFmpeg did not produce a usable audio file.")
        path.unlink()
        return target

    async def execute(self, task_id):
        app = self.app
        data = app.db.task(task_id)["data"]
        if data.get("sources"):
            await app.transfer.finish(task_id, [])
            return
        if data.get("media_root") and data.get("files"):
            root = Path(data["media_root"])
            result = [safe_path(root, path) for path in data["files"]]
        else:
            async with self.lock:
                if data.get("retain"):
                    storage = Path(app.config.get("STORAGE_ROOT", str(app.config.state / "stored"))).absolute()
                    root = safe_path(storage, storage / task_id)
                else:
                    root = app.transfer.staging(task_id).with_name(task_id + "-media")
                if data.get("media_root") and str(root) != data["media_root"]:
                    raise UserError("The media staging directory changed.")
                root.mkdir(parents=True, exist_ok=bool(data.get("media_root")))
                app.db.update(task_id, "downloading", media_root=str(root), metrics={})
                space(app, root)
                options = ["--paths", str(root), "--output", "%(playlist_index|0)s-%(id)s.%(ext)s",
                           "--restrict-filenames", "--trim-filenames", "90", "--no-overwrites",
                           "--newline", "--progress-delta", "2", "--no-playlist",
                           "--max-filesize", app.config.get("MEDIA_MAX_SIZE", "2G"),
                           "--progress-template", "download:GH %(progress.downloaded_bytes)s "
                           "%(progress.total_bytes,progress.total_bytes_estimate)s %(progress.speed)s"]
                mode = data["mode"]
                if mode == "playlist":
                    options.remove("--no-playlist")
                    options.extend(["--yes-playlist", "--playlist-end", str(app.config.integer(
                        "MEDIA_PLAYLIST_LIMIT", 10, 1, 30))])
                if data.get("subtitles"):
                    options.extend(["--write-subs", "--sub-langs", "en.*"])
                if mode == "thumbnail":
                    options.extend(["--skip-download", "--write-thumbnail"])
                elif mode == "audio":
                    options.extend(["--format", "bestaudio/best", "--embed-metadata"])
                    if data.get("cover"):
                        options.append("--write-thumbnail")
                else:
                    height = data["quality"]
                    options.extend(["--format", f"bv*[height<={height}]+ba/b[height<={height}]",
                                    "--merge-output-format", "mkv", "--embed-metadata"])
                    if data.get("cover"):
                        options.append("--embed-thumbnail")

                def progress(line):
                    if line.startswith("GH "):
                        current, total, rate = (float(value) if value.replace(".", "").isdecimal()
                                                else 0 for value in line.split()[1:4])
                        app.db.update(task_id, metrics={"current": int(current), "total": int(total),
                                                        "rate": int(rate)})
                        space(app, root)

                await self.invoke(data["url"], *options, line=progress)
                result = files_at(root)
                if any(file.name.endswith((".part", ".ytdl", ".tmp")) for file in result):
                    raise UserError("Media downloader left incomplete output. Sources were retained.")
                if mode == "audio":
                    files = [path for path in result if path.suffix.lower() in
                             {".m4a", ".webm", ".mp3", ".ogg", ".opus", ".wav", ".flac", ".mp4"}]
                    if len(files) != 1:
                        raise UserError("Expected one playable audio file.")
                    app.db.update(task_id, "processing", metrics={})
                    image = next((path for path in result if path.suffix.lower() in
                                  {".jpg", ".jpeg", ".png", ".webp"}), None)
                    if ".converted." not in files[0].name:
                        with reservation(app, root, files[0].stat().st_size):
                            await self.transcode(task_id, files[0], data.get("format", "mp3"), image)
                    result = files_at(root)
                if not result:
                    raise UserError("No downloadable media was produced within the configured limits.")
                app.db.update(task_id, files=list(map(str, result)))
        if data.get("local_only"):
            app.db.update(task_id, "completed", kept=True, metrics={}, error=None)
        else:
            await app.transfer.finish(task_id, result, root)


def install(app):
    media = Media(app)
    app.workflows["media"] = media.execute

    async def submit(event, query, mode, fmt):
        default = app.db.get("media_quality", app.config.integer("MEDIA_QUALITY", 1080, 360, 2160))
        remainder, flags = media_options(query, default, mode)
        values, options = transfer_options(app, remainder, "media")
        if not values and event.is_reply:
            reply = await event.get_reply_message()
            if reply:
                values = re.findall(r"https?://[^\s<>]+", reply.raw_text or "")[:1]
        if len(values) != 1:
            raise UserError("Provide one authorized media URL or reply to it.")
        if mode == "formats":
            async with media.lock:
                result = await media.invoke(values[0], "--list-formats", "--no-playlist", "--no-warnings")
            await app.reply(event, paragraphs(app.ui.heading("Available formats"),
                                              pre("\n".join(result.splitlines()[-30:]))))
            return
        if fmt:
            flags.setdefault("format", fmt)
        task = app.db.create("media", mode=mode, url=values[0], **flags, **options)
        await app.reply(event, app.ui.queued([task["id"]], "Media queued"))

    for name, mode, fmt, aliases in (
        ("video", "video", None, ("ytdl",)), ("audio", "audio", "mp3", ("music",)),
        ("mp3", "audio", "mp3", ()), ("flac", "audio", "flac", ()),
        ("playlist", "playlist", None, ()), ("thumbnail", "thumbnail", None, ()),
        ("formats", "formats", None, ()),
    ):
        async def handler(event, query, mode=mode, fmt=fmt):
            await submit(event, query, mode, fmt)

        details = [("[URL]", "Supply one media URL or reply to a message with a link.")]
        if mode in {"video", "playlist"}:
            heights = ", ".join(f"{height}p" for height in sorted(QUALITY))
            details.append(("--quality HEIGHT", f"Set the maximum resolution. Choose from {heights}."))
        if mode == "audio":
            details.append(("--format FORMAT", f"Choose {', '.join(AUDIO)}. Default is {fmt}."))
        if mode != "formats":
            details.append(("--subs", "Download English subtitles where available."))
        if mode in {"video", "playlist", "audio"}:
            detail = ("Fetch artwork and embed it in MP3 or M4A." if mode == "audio"
                      else "Embed artwork when the output format supports it.")
            details.append(("--embed-thumbnail", detail))
        usage = " ".join(f"[{option}]" for option, _ in details[1:])
        if mode != "formats":
            usage = f"{usage} {DELIVERY_USAGE}"
            details.extend(DELIVERY_DETAILS)
        app.registry.add(name, "media", ("[URL] " + usage).strip(),
                         f"Run the media {mode} workflow.", handler, aliases, media.available,
                         details=tuple(details))
