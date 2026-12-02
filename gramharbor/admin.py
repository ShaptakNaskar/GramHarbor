from importlib.metadata import version

from .config import UserError
from .health import snapshot
from .ui import THEMES, code, italic, join, lines, paragraphs


SECTIONS = {
    "downloads": ("Downloads", "Queue jobs and control the download engines."),
    "transfers": ("Transfers", "Move files to and from Telegram."),
    "media": ("Media", "Download media, subtitles and artwork."),
    "drive": ("Google Drive", "Browse Drive and mirror files."),
    "storage": ("Storage", "Browse, inspect and manage local files."),
    "automation": ("Automation", "Set away replies and reminders."),
    "entertainment": ("Entertainment", "Use creative tools and quick utilities."),
    "games": ("Games", "Challenge a friend in Telegram."),
    "system": ("System", "Check status, service health and host usage."),
    "settings": ("Settings", "Customize the instance and its plugins."),
}
ALIASES = {"google drive": "drive", "google-drive": "drive", "files": "storage",
           "utilities": "entertainment"}
SECTION_OVERRIDE = {
    "status": "system", "speed": "system", "help": "system", "start": "system",
    "about": "system", "ping": "system", "sysinfo": "system", "uptime": "system",
    "version": "system", "branding": "settings", "brand": "settings",
}
QUICK_ACCESS = {
    "dl": "Download & deliver",
    "store": "Save to local storage",
    "mirror": "Send to Google Drive",
    "video": "Download video",
    "games": "Play with friends",
    "help": "Explore commands",
}


def command_groups(app):
    groups = {key: [] for key in SECTIONS}
    for command in app.registry.commands.values():
        if app.available(command):
            default = {"files": "storage", "utilities": "entertainment", "admin": "settings",
                       "core": "settings"}.get(command.category, command.category)
            key = SECTION_OVERRIDE.get(command.name, default)
            if key in groups:
                groups[key].append(command)
    return {key: entries for key, entries in groups.items() if entries}


def lookup(app, query):
    name = " ".join(query.casefold().split())
    if name.startswith(app.prefix):
        return None, app.registry.index.get(name.removeprefix(app.prefix))
    key = ALIASES.get(name, name)
    return (key, None) if key in SECTIONS else (None, app.registry.index.get(name))


def install(app):
    async def help_command(event, query):
        ui = app.ui
        groups = command_groups(app)
        directory = ui.command("help")

        def entries(key):
            return lines(*(ui.command_row(command.name, command.description, command.usage)
                           for command in groups[key]))

        if not query:
            sections = [
                ui.section(title, ui.command("help", key), description)
                for key, (title, description) in SECTIONS.items() if key in groups
            ]
            view = paragraphs(
                ui.header("Command directory"),
                lines(ui.command_row("help", "Show syntax for every available command.", "all"),
                      ui.command_row("help", "Show switches and aliases for one command.", "COMMAND")),
                *sections,
            )
        elif query.casefold() == "all":
            view = paragraphs(ui.header("All commands"),
                              *(ui.section(SECTIONS[key][0], entries(key)) for key in groups),
                              directory)
        else:
            key, command = lookup(app, query)
            if key:
                if key not in groups:
                    raise UserError("No commands in this category are currently available.")
                title, description = SECTIONS[key]
                view = paragraphs(ui.header(title), italic(description), entries(key), directory)
            else:
                if not command or not app.available(command):
                    raise UserError("That command is not available. See the command directory.")
                aliases = join(*(ui.command(alias) for alias in command.aliases), sep="  ")
                details = lines(*(join(code(option), "  ", description)
                                  for option, description in command.details))
                view = paragraphs(
                    ui.header("Command reference"),
                    lines(ui.command(command.name, command.usage), italic(command.description)),
                    details,
                    ui.row("Aliases", aliases) if aliases.plain else None,
                    directory,
                )
        first, *remaining = view.pages()
        await app.branding.present(event, "help", first)
        for page in remaining:
            await app.reply(event, page)

    async def about(event, _):
        ui = app.ui
        view = paragraphs(
            ui.header(tagline=True),
            lines(ui.heading("About"), "Your self-hosted assistant for Telegram."),
            ui.footer(version("gramharbor")),
        )
        await app.branding.present(event, "about", view)

    async def start(event, _):
        services = await snapshot(app)
        ui = app.ui
        online = sum(item.state == "Online" for item in services)
        unreachable = sum(item.state == "Unreachable" for item in services)
        service_summary = f"{online} service{'s' if online != 1 else ''} online"
        if unreachable:
            service_summary += f" · {unreachable} unreachable"
        quick = [
            ui.command_row(name, detail) for name, detail in QUICK_ACCESS.items()
            if (command := app.registry.index.get(name)) and app.available(command)
        ]
        view = paragraphs(
            ui.header(tagline=True),
            lines(ui.status("warning" if unreachable else "success", service_summary),
                  "Welcome back."),
            ui.section("Quick access", lines(*quick)) if quick else None,
            ui.footer(version("gramharbor")),
        )
        await app.branding.present(event, "start", view)

    async def branding(event, _):
        ui = app.ui
        state = ("Disabled" if not app.branding.enabled()
                 else "Configured" if app.branding.image() else "No image set")
        view = paragraphs(
            ui.header("Appearance", tagline=True),
            lines(ui.row("Theme", ui.theme), ui.row("Cover", state)),
            lines(ui.command("theme"), ui.command("help", app.prefix + "brand")),
        )
        await app.branding.present(event, "branding", view)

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

    async def theme(event, query):
        name = query.casefold()
        if name:
            if name not in THEMES:
                raise UserError("Choose modern, minimal or terminal.")
            app.db.set("ui.theme", name)
        ui = app.ui
        choices = [ui.command_row("theme", description, key) for key, description in THEMES.items()]
        view = paragraphs(
            ui.header("Theme"), ui.status("success" if name else "active", f"{ui.theme} is active"),
            lines(*choices),
        )
        await app.reply(event, view)

    add = app.registry.add
    add("help", "core", "[all | CATEGORY | COMMAND]", "Explore categories or look up a command.",
        help_command, details=(
            ("all", "List every available command with its syntax."),
            ("CATEGORY", "List commands in the named section."),
            ("COMMAND", "Look up a command or alias. Include the command prefix when a section shares its name."),
        ))
    async def drain(event, query):
        if query in {"on", "off"}:
            app.db.set("drain", query == "on")
        elif query:
            raise UserError("Use .drain on, .drain off or .drain.")
        active = [key for key, worker in app.running.items() if not worker.done()]
        mode = "on" if app.db.get("drain", False) else "off"
        await app.reply(event, f"Drain {mode}. Running jobs ({len(active)}): " + ", ".join(active))

    add("drain", "core", "[on|off]", "Control queue admission and list running jobs.", drain)
    add("about", "core", "", "Show instance information.", about)
    add("start", "core", "", "Open the welcome dashboard.", start)
    add("branding", "core", "", "Show the current branding and theme.", branding)
    add("brand", "core", "name TEXT | tagline TEXT | cover [--enable | --disable | --remove] | reset --confirm",
        "Change instance branding.", brand, details=(
            ("name TEXT / tagline TEXT", "Set the name (1–60 characters) or tagline (1–160)."),
            ("cover", "Reply to a JPEG, PNG or WebP image up to 8 MiB to set the cover."),
            ("--enable / --disable", "Show or hide the configured cover."),
            ("--remove", "Remove the current cover."),
            ("reset --confirm", "Restore environment defaults for branding."),
        ))
    add("theme", "core", "[modern | minimal | terminal]", "Show or change the presentation theme.", theme)
