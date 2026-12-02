import asyncio
import io
import warnings
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import UserError
from .ui import CAPTION_LIMIT, fits, wire


MAX_IMAGE = 8 * 1024**2
FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_PIXELS = 24_000_000


def cover_bytes(payload):
    if len(payload) > MAX_IMAGE:
        raise UserError("Cover images must be at most 8 MiB.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(payload), formats=sorted(FORMATS)) as source:
                if (source.format not in FORMATS or source.width * source.height > MAX_PIXELS
                        or getattr(source, "is_animated", False)):
                    raise UserError("Use a still JPEG, PNG or WebP with at most 24 megapixels.")
                source.load()
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.thumbnail((1600, 1600))
                result = io.BytesIO()
                image.save(result, "JPEG", quality=87)
                return result.getvalue()
    except (DecompressionBombError, Image.DecompressionBombWarning, UnidentifiedImageError, OSError):
        raise UserError("Could not decode a valid JPEG, PNG or WebP cover.") from None


DecompressionBombError = Image.DecompressionBombError


class Branding:
    def __init__(self, app):
        self.app = app
        self.cover = app.config.state / "cover.jpg"

    def enabled(self):
        return self.app.db.get("brand.cover.enabled", self.app.config.flag("COVER_ENABLED", True))

    def image(self):
        if self.app.db.get("brand.cover.removed"):
            return None
        if self.cover.is_file() and not self.cover.is_symlink():
            return self.cover
        path = self.app.config.get("COVER_IMAGE_PATH")
        return Path(path) if path else None

    def read(self, path):
        if path.is_symlink():
            raise UserError("Cover paths cannot be symbolic links.")
        with path.open("rb") as source:
            return cover_bytes(source.read(MAX_IMAGE + 1))

    async def present(self, event, context, text):
        contexts = self.app.config.get("COVER_CONTEXTS", "help,start,about,branding").split(",")
        if context in {name.strip() for name in contexts} and self.enabled() and (path := self.image()):
            try:
                data = await asyncio.to_thread(self.read, path)
                attachment = io.BytesIO(data)
                attachment.name = "cover.jpg"
                complete = fits(text, CAPTION_LIMIT)
                caption, mode = wire(text if complete else self.app.ui.header(tagline=True),
                                     CAPTION_LIMIT)
                await self.app.telegram(self.app.client.send_file, event.chat_id, attachment,
                                        caption=caption, parse_mode=mode, reply_to=event.id)
                if complete:
                    return
            except Exception:
                pass
        await self.app.reply(event, text)

    async def change(self, event, value):
        db = self.app.db
        if value in {"--enable", "--disable"}:
            db.set("brand.cover.enabled", value == "--enable")
        elif value == "--remove":
            db.set("brand.cover.removed", True)
            self.cover.unlink(missing_ok=True)
        elif not value and event.is_reply:
            reply = await event.get_reply_message()
            file = reply.file if reply else None
            if (not file or file.mime_type not in {"image/jpeg", "image/png", "image/webp"}
                    or not file.size or file.size > MAX_IMAGE):
                raise UserError("Reply to a JPEG, PNG or WebP image of at most 8 MiB.")
            payload = await self.app.telegram(self.app.client.download_media, reply, file=bytes)
            if not payload:
                raise UserError("Telegram did not return an image.")
            data = await asyncio.to_thread(cover_bytes, payload)
            with NamedTemporaryFile(dir=self.cover.parent, delete=False) as temporary:
                temporary.write(data)
            try:
                Path(temporary.name).replace(self.cover)
            finally:
                Path(temporary.name).unlink(missing_ok=True)
            db.delete("brand.cover.removed")
            db.set("brand.cover.enabled", True)
        else:
            raise UserError("Reply to an image or use --enable, --disable or --remove.")

    def reset(self):
        for key in ("name", "tagline", "cover.enabled", "cover.removed"):
            self.app.db.delete("brand." + key)
        self.cover.unlink(missing_ok=True)
