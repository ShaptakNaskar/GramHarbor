from .config import UserError


def install(app):
    async def help_command(event, query):
        if query:
            name = query.removeprefix(app.prefix).lower()
            command = app.registry.index.get(name)
            if not command:
                raise UserError("Unknown command.")
            aliases = ", ".join(app.prefix + alias for alias in command.aliases)
            text = f"{app.prefix}{command.name} {command.usage}\n{command.description}"
            if aliases:
                text += f"\nAliases: {aliases}"
            await app.reply(event, text)
            return
        sections = {}
        for command in app.registry.commands.values():
            if app.enabled(command.category) and (not command.available or command.available()):
                sections.setdefault(command.category, []).append(app.prefix + command.name)
        text = f"{app.name}\n{app.tagline}\n"
        for category, commands in sections.items():
            text += f"\n{category.title()}\n" + "  ".join(commands) + "\n"
        await app.reply(event, text + f"\n{app.prefix}help COMMAND for usage.")

    async def about(event, _):
        await app.reply(event, f"{app.name}\n{app.tagline}\nSelf-hosted Telegram assistant · GramHarbor")

    async def branding(event, _):
        await app.reply(event, f"{app.name}\n{app.tagline}")

    async def brand(event, query):
        key, _, value = query.partition(" ")
        value = value.strip()
        if key == "reset" and value == "--confirm":
            for setting in ("name", "tagline"):
                app.db.delete("brand." + setting)
        elif key in ("name", "tagline") and 1 <= len(value) <= (60 if key == "name" else 160):
            if any(not char.isprintable() for char in value):
                raise UserError("Use printable text.")
            app.db.set("brand." + key, value)
        else:
            raise UserError(f"Use {app.prefix}brand name TEXT, tagline TEXT, or reset --confirm.")
        await branding(event, "")

    add = app.registry.add
    add("help", "core", "[COMMAND]", "List available commands or look up usage.", help_command)
    add("about", "core", "", "Show instance information.", about, ("start",))
    add("branding", "core", "", "Show the current branding.", branding)
    add("brand", "core", "name|tagline|reset VALUE", "Change instance branding.", brand)
