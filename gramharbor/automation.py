import asyncio
import re
import time
from uuid import uuid4

from telethon.tl.types import User

from .config import UserError
from .progress import elapsed


def duration(value):
    match = re.fullmatch(r"([1-9][0-9]{0,7})([smhd])", value or "")
    if not match:
        raise UserError("Use a duration like 30s, 15m, 2h or 1d.")
    seconds = int(match[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[match[2]]
    if seconds > 31 * 86400:
        raise UserError("Maximum reminder duration is 31 days.")
    return seconds


def eligible_afk(event, sender, owner, groups, excluded_senders, excluded_chats):
    return (isinstance(sender, User) and not sender.bot and not sender.deleted and sender.id != owner
            and sender.id not in excluded_senders and event.chat_id not in excluded_chats
            and not event.out and not event.fwd_from and not event.via_bot_id
            and (event.is_private or (event.is_group and event.mentioned and event.chat_id in groups)))


async def reminders(app):
    while True:
        if app.enabled("automation"):
            records = app.db.get("reminders", {})
            for key in records:
                current = app.db.get("reminders", {})
                entry = current.get(key)
                if not entry or entry["at"] > time.time():
                    continue
                marker = f"Reminder {key}"
                if entry["status"] == "sending":
                    try:
                        async for message in app.client.iter_messages("me", limit=60):
                            if message.out and (message.raw_text or "").startswith(marker + "\n"):
                                current = app.db.get("reminders", {})
                                current.pop(key, None)
                                app.db.set("reminders", current)
                                break
                        else:
                            current = app.db.get("reminders", {})
                            if key in current:
                                current[key]["status"] = "uncertain"
                                app.db.set("reminders", current)
                    except Exception:
                        continue
                if entry["status"] != "pending":
                    continue
                entry["status"] = "sending"
                app.db.set("reminders", current)
                try:
                    await app.telegram(app.client.send_message, "me", marker + "\n" + entry["text"],
                                       parse_mode=None)
                except Exception:
                    continue
                current = app.db.get("reminders", {})
                current.pop(key, None)
                app.db.set("reminders", current)
        await asyncio.sleep(3)


def install(app):
    async def afk(event, message):
        if len(message) > 200 or any(not char.isprintable() for char in message):
            raise UserError("AFK reasons can have up to 200 printable characters.")
        current = app.db.get("afk")
        if current:
            current["reason"] = message
        else:
            current = dict(since=time.time(), reason=message, senders={}, count=0, last=0)
        app.db.set("afk", current)
        await app.reply(event, "AFK replies enabled." + (f" Reason: {message}" if message else ""))

    async def back(event, _):
        state = app.db.get("afk")
        app.db.delete("afk")
        if state:
            await app.reply(event, f"Away {elapsed(time.time() - state['since'])}. "
                            f"{state['count']} eligible message(s), "
                            f"{len(state['senders'])} recorded sender(s).")
        else:
            await app.reply(event, "AFK is off.")

    async def afkstatus(event, _):
        state = app.db.get("afk")
        await app.reply(event, (f"Away {elapsed(time.time() - state['since'])}\n"
                                f"{state['count']} eligible message(s)\n{state['reason']}"
                                if state else "AFK is off."))

    async def afksettings(event, query):
        if query == "clear":
            if state := app.db.get("afk"):
                state.update(senders={}, count=0)
                app.db.set("afk", state)
            await app.reply(event, "AFK metadata cleared.")
            return
        cooldown = app.db.get("afk_cooldown", app.config.integer("AFK_COOLDOWN", 900, 60, 86400))
        await app.reply(event, f"Cooldown {elapsed(cooldown)}\n"
                        f"Approved group replies {'on' if app.db.get('afk.groups', False) else 'off'}")

    async def incoming(event):
        if not app.enabled("automation"):
            return
        state = app.db.get("afk")
        if not state or not (event.is_private or (event.is_group and event.mentioned)):
            return
        groups = app.config.ids("AFK_GROUPS") if app.db.get("afk.groups", False) else set()
        if not (event.is_private or event.chat_id in groups):
            return
        sender = await event.get_sender()
        if not eligible_afk(event, sender, app.owner, groups, app.config.ids("AFK_EXCLUDED_USERS"),
                            app.config.ids("AFK_EXCLUDED_CHATS")):
            return
        state = app.db.get("afk")
        if not state or not app.db.claim(event.chat_id, event.id):
            return
        now = time.time()
        key = str(sender.id)
        retention = app.config.integer("AFK_METADATA_DAYS", 7, 1, 31) * 86400
        state["senders"] = {key: value for key, value in state["senders"].items()
                            if now - value["seen"] < retention}
        row = state["senders"].get(key, {"replied": 0})
        state["count"] += 1
        row["seen"] = now
        if len(state["senders"]) < 500 or key in state["senders"]:
            state["senders"][key] = row
        cooldown = app.db.get("afk_cooldown", app.config.integer("AFK_COOLDOWN", 900, 60, 86400))
        should_reply = now - row["replied"] >= cooldown and now - state["last"] >= 45
        if should_reply:
            state["last"] = now
            row["replied"] = now
        app.db.set("afk", state)
        if should_reply:
            note = "Away for " + elapsed(now - state["since"])
            await app.reply(event, note + (f" · {state['reason']}" if state["reason"] else "."))

    async def remind(event, query):
        interval, _, message = query.partition(" ")
        delta = duration(interval)
        if not message or len(message) > 500:
            raise UserError("Enter a reminder message of up to 500 characters.")
        scheduled = app.db.get("reminders", {})
        if len(scheduled) >= 40:
            raise UserError("Cancel or clear a reminder before adding another.")
        key = uuid4().hex[:8]
        scheduled[key] = {"at": time.time() + delta, "text": message, "status": "pending"}
        app.db.set("reminders", scheduled)
        await app.reply(event, f"Reminder {key} will arrive in Saved Messages in {elapsed(delta)}.")

    async def show_reminders(event, query):
        scheduled = app.db.get("reminders", {})
        if query.startswith("--cancel "):
            key = query.split(maxsplit=1)[1]
            if key not in scheduled or scheduled[key]["status"] == "sending":
                raise UserError("The reminder is missing or delivery is in progress.")
            scheduled.pop(key)
            app.db.set("reminders", scheduled)
            await app.reply(event, f"Removed reminder {key}.")
            return
        rows = [f"{key} · {entry['status']} · {elapsed(entry['at'] - time.time())} · {entry['text'][:90]}"
                for key, entry in sorted(scheduled.items(), key=lambda item: item[1]["at"])]
        await app.reply(event, "\n".join(rows[:24]) or "No saved reminders.")

    for name, usage, desc, handler, aliases in (
        ("afk", "[REASON]", "Enable replies while away.", afk, ()),
        ("back", "", "Stop AFK and summarize missed messages.", back, ()),
        ("afkstatus", "", "Show current AFK status.", afkstatus, ()),
        ("afksettings", "[clear]", "Show settings or clear missed-message metadata.", afksettings, ()),
        ("remind", "DURATION MESSAGE", "Schedule a persistent Saved Messages reminder.", remind, ("countdown",)),
        ("reminders", "[--cancel ID]", "List or cancel reminders.", show_reminders, ()),
    ):
        app.registry.add(name, "automation", usage, desc, handler, aliases)
    app.automation.append(incoming)
    app.background.append(lambda: reminders(app))
