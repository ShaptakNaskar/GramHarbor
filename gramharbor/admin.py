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
        await app.branding.present(event, "help", text + f"\n{app.prefix}help COMMAND for usage.")

    async def about(event, _):
        await app.branding.present(event, "about",
            f"{app.name}\n{app.tagline}\nSelf-hosted Telegram assistant · GramHarbor")

    async def start(event, _):
        await app.branding.present(event, "start", f"{app.name}\n{app.tagline}\n{app.prefix}help")

    async def branding(event, _):
        state = "ready" if app.branding.image() and app.branding.enabled() else "off or missing"
        await app.reply(event, f"{app.name}\n{app.tagline}\nCover · {state}")

    async def brand(event, query):
        key, _, value = query.partition(" ")
        value = value.strip()
        if key == "reset" and value == "--confirm":
            app.branding.reset()
        elif key == "cover":
            await app.branding.change(event, value)
        elif key in ("name", "tagline") and 1 <= len(value) <= (60 if key == "name" else 160):
            if any(not char.isprintable() for char in value):
                raise UserError("Use printable text.")
            app.db.set("brand." + key, value)
        else:
            raise UserError(f"Use {app.prefix}brand name TEXT, tagline TEXT, cover, or reset --confirm.")
        await branding(event, "")

    add = app.registry.add
    add("help", "core", "[COMMAND]", "List available commands or look up usage.", help_command)
    add("about", "core", "", "Show instance information.", about)
    add("start", "core", "", "Show the welcome message.", start)
    add("branding", "core", "", "Show the current branding.", branding)
    add("brand", "core", "name|tagline|cover|reset VALUE", "Change instance branding.", brand)
