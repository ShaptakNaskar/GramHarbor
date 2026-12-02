import asyncio
import logging
import shlex
import time
from dataclasses import dataclass

from telethon.errors import FloodWaitError

from .config import UserError
from .process import RetryLater
from .ui import GENERATED, Presentation, wire


log = logging.getLogger(__name__)


@dataclass
class Command:
    name: str
    category: str
    usage: str
    description: str
    handler: object
    aliases: tuple = ()
    available: object = None
    permission: str = "owner"
    details: tuple = ()


def parse(text, prefix):
    if text.startswith(GENERATED) or not text.startswith(prefix):
        return None
    tokens = text[len(prefix):].split(maxsplit=1)
    if not tokens or not tokens[0].isascii():
        return None
    return tokens[0].lower(), tokens[1].strip() if len(tokens) > 1 else ""


def arguments(text):
    try:
        return shlex.split(text)
    except ValueError:
        raise UserError("Check the command's quotation marks.") from None


def owner_message(event, owner, allowed):
    return (event.out and event.sender_id == owner and not event.fwd_from
            and not event.via_bot_id and event.chat_id in {owner, *allowed})


class Registry:
    def __init__(self):
        self.commands = {}
        self.index = {}

    def add(self, name, category, usage, description, handler, aliases=(), available=None,
            permission="owner", *, details=()):
        command = Command(name, category, usage, description, handler, aliases, available,
                          permission, details)
        for key in (name, *aliases):
            if key in self.index:
                raise ValueError(f"Duplicate command: {key}")
            self.index[key] = command
        self.commands[name] = command


class App:
    def __init__(self, config, db, client, owner):
        self.config, self.db, self.client, self.owner = config, db, client, owner
        self.owner_name = "Host"
        self.registry = Registry()
        self.workflows = {}
        self.running = {}
        self.automation = []
        self.background = []
        self.transport_lock = asyncio.Lock()
        self.blocked_until = 0.0
        self.owner_activity = []
        self.started = asyncio.get_running_loop().time()

    @property
    def prefix(self):
        return self.db.get("prefix", self.config.get("COMMAND_PREFIX", "."))

    def enabled(self, category):
        return self.db.get(f"plugin.{category}", True)

    def available(self, command):
        return self.enabled(command.category) and (not command.available or command.available())

    @property
    def name(self):
        return self.db.get("brand.name", self.config.get("INSTANCE_NAME", "GramHarbor"))

    @property
    def tagline(self):
        return self.db.get("brand.tagline", self.config.get(
            "INSTANCE_TAGLINE", "Your Telegram. Your cloud. Your rules."
        ))

    @property
    def ui(self):
        return Presentation(self.db.get("ui.theme", "modern"), self.name, self.tagline, self.prefix)

    async def telegram(self, operation, *args, **kwargs):
        loop = asyncio.get_running_loop()
        while True:
            delay = self.blocked_until - loop.time()
            if delay <= 0:
                try:
                    return await operation(*args, **kwargs)
                except FloodWaitError as error:
                    async with self.transport_lock:
                        self.blocked_until = max(self.blocked_until, loop.time() + error.seconds + 1)
                    if error.seconds > 60:
                        raise
                delay = self.blocked_until - loop.time()
            await asyncio.sleep(delay)

    async def reply(self, event, text):
        content, mode = wire(text)
        return await self.telegram(event.reply, content, parse_mode=mode, link_preview=False)

    async def route(self, event):
        if (event.raw_text or "").startswith(GENERATED):
            return
        text = event.raw_text or ""
        rows = [row for row in text.splitlines() if row.strip()]
        if len(rows) > 1 and all(parse(row, self.prefix) for row in rows):
            if not self.db.claim(event.chat_id, event.id):
                return
            for row in rows:
                await self.route_command(event, parse(row, self.prefix), claimed=True)
            return
        await self.route_command(event, parse(text, self.prefix))

    async def route_command(self, event, parsed, claimed=False):
        owner = owner_message(event, self.owner, self.config.ids("OWNER_CHATS"))
        try:
            if parsed and (command := self.registry.index.get(parsed[0])):
                if command.permission in {"player", "game_owner"}:
                    game_chat = event.is_private or (event.is_group
                                                     and event.chat_id in self.config.ids("GAME_GROUPS"))
                    if not game_chat or event.fwd_from or event.via_bot_id or not event.sender_id:
                        return
                    game_owner = event.out and event.sender_id == self.owner
                    participant = not event.out and command.permission == "player"
                    if not game_owner and not participant:
                        return
                elif not owner:
                    return
                if not claimed and not self.db.claim(event.chat_id, event.id):
                    return
                if owner:
                    await self.owner_action(event)
                if not self.available(command):
                    if owner:
                        await self.reply(event, self.ui.notice(
                            "warning", "Command unavailable",
                            "Check plugin settings or setup.",
                            reference=self.ui.command("plugins"),
                        ))
                    return
                await command.handler(event, parsed[1])
                return
            if owner:
                await self.owner_action(event)
            elif not event.out and not event.fwd_from and not event.via_bot_id:
                for handler in self.automation:
                    await handler(event)
        except UserError as error:
            await self.reply(event, self.ui.notice("error", "Couldn’t complete command", str(error)))
        except Exception as error:
            log.warning("event_error kind=%s", type(error).__name__)
            if owner:
                await self.reply(event, self.ui.notice(
                    "error", "Command failed", "Check the service logs for the error category.",
                ))

    async def owner_action(self, event):
        for handler in self.owner_activity:
            await handler(event)

    async def work(self, task_id):
        task = self.db.task(task_id)
        started = time.monotonic()
        self.db.update(task_id, active_since=time.time(), retry_at=None, error=None,
                       progress_done=False)
        try:
            await self.workflows[task["kind"]](task_id)
        except RetryLater as error:
            self.db.update(task_id, "cooldown", error=str(error), retry_at=error.retry_at,
                           metrics={}, progress_done=False)
        except UserError as error:
            self.db.update(task_id, "failed", error=str(error), retry_at=None)
        except Exception as error:
            self.db.update(task_id, "failed", error=f"Operation failed ({type(error).__name__}).")
            log.warning("task_error task=%s kind=%s", task_id, type(error).__name__)

        finally:
            self.db.update(task_id, active_since=None,
                           active_seconds=task["data"].get("active_seconds", 0)
                           + time.monotonic() - started)

    async def queue(self):
        while True:
            for task_id, worker in list(self.running.items()):
                if worker.done():
                    self.running.pop(task_id)
                    if not worker.cancelled():
                        worker.result()
            if self.db.get("drain", False):
                await asyncio.sleep(1)
                continue
            slots = self.db.get("concurrency", self.config.integer("CONCURRENCY", 2, 1, 8))
            for task in self.db.tasks(active=True, limit=-1):
                if len(self.running) >= slots:
                    break
                if task["status"] in {"paused", "controlling"} or task["id"] in self.running:
                    continue
                if task["status"] == "cooldown" and (task["data"].get("retry_at") or 0) > time.time():
                    continue
                if task["kind"] in self.workflows:
                    self.running[task["id"]] = asyncio.create_task(self.work(task["id"]))
            await asyncio.sleep(1)
