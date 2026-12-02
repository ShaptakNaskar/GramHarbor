import ast
import asyncio
import io
import math
import operator
import random
import re
import secrets
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import qrcode
from PIL import Image
from telethon.tl.types import DocumentAttributeImageSize, DocumentAttributeSticker, InputStickerSetEmpty

from .branding import MAX_IMAGE, cover_bytes
from .config import UserError
from .process import run_tool
from .ui import code, lines, pre, wire


BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
          ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
JOKES = (
    "Why did the archive apply for a smaller apartment? It was getting compressed.",
    "The calendar took a day off. It had too many dates.",
    "The network cable went to a party. It made a connection.",
)
FACTS = (
    "A sidereal day on Earth lasts roughly 23 hours and 56 minutes.",
    "A heptagon has seven sides.",
    "An octopus has three hearts.",
)


def calculate(query):
    if len(query) > 120:
        raise UserError("Arithmetic expressions can have at most 120 characters.")
    try:
        tree = ast.parse(query, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 70:
            raise ValueError

        def visit(node):
            if isinstance(node, ast.Constant) and type(node.value) in {int, float}:
                result = node.value
            elif isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub):
                value = visit(node.operand)
                result = value if isinstance(node.op, ast.UAdd) else -value
            elif isinstance(node, ast.BinOp) and type(node.op) in BINARY:
                left, right = visit(node.left), visit(node.right)
                if isinstance(node.op, ast.Pow) and abs(right) > 20:
                    raise ValueError
                result = BINARY[type(node.op)](left, right)
            else:
                raise ValueError
            if type(result) not in (int, float) or not math.isfinite(result) or abs(result) > 10**30:
                raise ValueError
            return result

        return visit(tree.body)
    except (ArithmeticError, SyntaxError, ValueError):
        raise UserError("Use basic finite arithmetic and small exponents.") from None


def install(app):
    animations = asyncio.Lock()
    animation_at = 0.0
    espeak, zbar = shutil.which("espeak-ng"), shutil.which("zbarimg")

    def value(query, limit=500):
        if not query or len(query) > limit:
            raise UserError(f"Enter text up to {limit} characters.")
        return query

    async def animate(event, query):
        nonlocal animation_at
        text = value(query, 120)
        if animations.locked() or time.monotonic() - animation_at < 15:
            raise UserError("Wait for the animation cooldown.")
        async with animations:
            animation_at = time.monotonic()
            response = await app.reply(event, "…")
            for step in range(1, min(5, len(text)) + 1):
                await asyncio.sleep(1.5)
                length = math.ceil(len(text) * step / min(5, len(text)))
                content, mode = wire(text[:length])
                await app.telegram(response.edit, content, parse_mode=mode)

    async def choose(event, query):
        options = [option.strip() for option in value(query).split("|") if option.strip()]
        if not 2 <= len(options) <= 30:
            raise UserError("Separate 2–30 choices with |.")
        await app.reply(event, secrets.choice(options))

    async def dice(event, query):
        if query and (not query.isascii() or not query.isdecimal() or len(query) > 5):
            raise UserError("Enter a number of sides from 2 to 10000.")
        sides = int(query or 6)
        if not 2 <= sides <= 10000:
            raise UserError("Enter a number of sides from 2 to 10000.")
        await app.reply(event, code(secrets.randbelow(sides) + 1))

    async def qr(event, query):
        image = qrcode.make(value(query, 400))
        stream = io.BytesIO()
        stream.name = "qr.png"
        image.save(stream)
        stream.seek(0)
        await app.telegram(app.client.send_file, event.chat_id, stream, reply_to=event.id)

    async def image_reply(event):
        reply = await event.get_reply_message() if event.is_reply else None
        if not reply or not reply.file or not reply.file.size or reply.file.size > MAX_IMAGE:
            raise UserError("Reply to a still image of at most 8 MiB.")
        result = await app.telegram(app.client.download_media, reply, file=bytes)
        if not result:
            raise UserError("Telegram did not return an image.")
        return await asyncio.to_thread(cover_bytes, result)

    async def qrread(event, _):
        image = await image_reply(event)
        with TemporaryDirectory(dir=app.config.state) as temp:
            input_path = Path(temp) / "input.jpg"
            input_path.write_bytes(image)
            text = await run_tool(zbar, "--quiet", "--raw", "--", input_path, timeout=15)
        await app.reply(event, text or "No QR code decoded.")

    async def sticker(event, _):
        data = await image_reply(event)
        stream = io.BytesIO()
        stream.name = "sticker.webp"
        with Image.open(io.BytesIO(data)) as image:
            image.thumbnail((512, 512))
            image.save(stream, "WEBP", quality=85)
            width, height = image.size
        stream.seek(0)
        await app.telegram(app.client.send_file, event.chat_id, stream, reply_to=event.id,
                           force_document=True, mime_type="image/webp", attributes=[
                               DocumentAttributeImageSize(width, height),
                               DocumentAttributeSticker("", InputStickerSetEmpty()),
                           ])

    async def tts(event, query):
        with TemporaryDirectory(dir=app.config.state) as temp:
            path = Path(temp) / "speech.wav"
            await run_tool(espeak, "-w", path, "--", value(query), timeout=15)
            await app.telegram(app.client.send_file, event.chat_id, str(path), reply_to=event.id)

    async def template(event, query):
        name, separator, text = query.partition(" ")
        templates = app.db.get("templates", {})
        if not name:
            await app.reply(event, lines(app.ui.heading("Templates"),
                                         *(code(name) for name in sorted(templates)))
                            if templates else "No saved templates.")
        elif re.fullmatch(r"[A-Za-z0-9_-]{1,24}", name):
            if not separator:
                await app.reply(event, templates.get(name, "Unknown template."))
            elif text == "--remove":
                templates.pop(name, None)
                app.db.set("templates", templates)
                await app.reply(event, app.ui.status("success", "Template removed"))
            elif len(templates) < 40 or name in templates:
                templates[name] = value(text)
                app.db.set("templates", templates)
                await app.reply(event, app.ui.status("success", "Template saved"))
            else:
                raise UserError("Remove a template before adding another.")
        else:
            raise UserError("Use a template name of up to 24 letters, digits, hyphens or underscores.")

    def text_command(transform):
        async def handler(event, text):
            await app.reply(event, transform(text))
        return handler

    for name, pattern, description, handler, availability in (
        ("type", "TEXT", "Animate text with up to five edits.", animate, None),
        ("reverse", "TEXT", "Reverse text.", text_command(lambda q: value(q)[::-1]), None),
        ("mock", "TEXT", "Alternate letter case.", text_command(
            lambda q: "".join(c.upper() if i % 2 else c.lower() for i, c in enumerate(value(q)))), None),
        ("ascii", "", "Show a small original ASCII drawing.",
         text_command(lambda _: pre("  /\\_/\\\n ( o.o )\n  > ^ <")), None),
        ("coin", "", "Flip a coin.", text_command(lambda _: secrets.choice(("Heads", "Tails"))), None),
        ("dice", "[SIDES]", "Roll a die with configurable sides.", dice, None),
        ("choose", "A | B", "Choose one of the supplied options.", choose, None),
        ("joke", "", "Tell a short joke.", text_command(lambda _: random.choice(JOKES)), None),
        ("fact", "", "Show a short fact.", text_command(lambda _: random.choice(FACTS)), None),
        ("qr", "TEXT", "Create a QR code.", qr, None),
        ("qrread", "", "Read a QR code from a replied image.", qrread, lambda: bool(zbar)),
        ("sticker", "", "Convert a replied image to WebP sticker media.", sticker, None),
        ("calc", "EXPRESSION", "Calculate a basic arithmetic expression.",
         text_command(lambda q: code(calculate(q))), None),
        ("tts", "TEXT", "Generate spoken audio locally.", tts, lambda: bool(espeak)),
        ("template", "[NAME [TEXT | --remove]]", "Save or read a text template.", template, None),
    ):
        app.registry.add(name, "utilities", pattern, description, handler, available=availability)
