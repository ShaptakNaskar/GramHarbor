from ..config import UserError
from ..ui import italic, lines, paragraphs, quote
from .dictionary import word_query
from .jokes import category_for
from .manager import SOURCES
from .trivia import CATEGORIES, DIFFICULTIES, filters
from .words import WORD_CATEGORIES


async def game_content(manager, kind, query):
    if kind == "trivia":
        try:
            category, difficulty = filters(query)
        except ValueError as error:
            raise UserError(f"{error} Categories: {', '.join(CATEGORIES)}.") from None
        item = await manager.pick("trivia", category, difficulty)
        if not item:
            raise UserError("No fresh trivia matches these filters. Try another category or difficulty.")
        return {"prompt": item.text, "choices": item.values, "category": item.category,
                "difficulty": item.difficulty, "credit": item.credit}
    category = difficulty = ""
    for token in query.casefold().split():
        if token in DIFFICULTIES and not difficulty:
            difficulty = token
        elif token in WORD_CATEGORIES and not category:
            category = token
        else:
            raise UserError("Choose a category and/or easy, medium or hard. Categories: "
                            + ", ".join(WORD_CATEGORIES))
    item = await manager.pick("word", category, difficulty or "medium")
    if not item:
        raise UserError("No fresh game words available. Check provider status or prepare the offline datasets.")
    return {"word": item.text, "difficulty": item.difficulty, "category": item.category,
            "credit": item.credit}


def install(app):
    manager = app.content
    add = app.registry.add

    async def joke(event, query):
        try:
            category = category_for(query)
        except ValueError as error:
            raise UserError(str(error)) from None
        item = await manager.pick("joke", category)
        if not item:
            raise UserError("No fresh jokes for that category. Try programming or leave the category blank.")
        text = item.text.split("\n", 1)
        await app.reply(event, paragraphs(quote(text[0]), text[1] if len(text) == 2 else None,
                                          italic(item.credit)))

    async def fact(event, query):
        if query:
            raise UserError("Use this command without arguments.")
        item = await manager.pick("fact")
        if not item:
            raise UserError("No fresh facts available. Check provider status and the offline dataset.")
        await app.reply(event, paragraphs(quote(item.text), italic(item.credit)))

    async def lookup(event, query, kind):
        try:
            word = word_query(query)
        except ValueError as error:
            raise UserError(str(error)) from None
        if not manager.safety.permits(word):
            raise UserError("This word is unavailable with the content filter enabled.")
        entry = await manager.lookup(kind, word)
        if not entry:
            raise UserError("No matching entries available. Check spelling or provider status.")
        ui = app.ui
        if kind == "define" and not entry["definitions"]:
            raise UserError("No definitions available for this word.")
        if kind == "define":
            body = lines(*(ui.row(part or "Definition", text) for part, text in entry["definitions"]))
        else:
            body = " · ".join(entry["values"])
        await app.reply(event, paragraphs(
            ui.heading(word), body, lines(italic(entry["credit"]), *entry.get("sources", ())[:2]),
        ))

    async def providers(event, _):
        ui = app.ui
        rows = []
        for kind, names in manager.order.items():
            labels = [SOURCES[name][0] for name in names if name in manager.enabled]
            rows.append(ui.row(kind.title(), " → ".join(labels) if labels else "Disabled"))
        await app.reply(event, paragraphs(ui.header("Content providers"), lines(*rows),
                                          ui.command("providerstatus")))

    async def status(event, _):
        ui = app.ui
        rows = []
        for name, (label, _) in SOURCES.items():
            if name not in manager.enabled:
                detail = "Disabled"
            else:
                detail = manager.last.get(name, "Enabled")
                if count := manager.cache.count(name):
                    detail += (f" · {count:,} cached · "
                               f"{manager.cache.remaining(name, SOURCES[name][1]):,} unseen")
                if (wait := manager.cache.delay(name)) > 1:
                    detail += f" · wait {wait:.0f}s"
            rows.append(ui.row(label, detail))
        await app.reply(event, paragraphs(ui.header("Provider status"),
                                          ui.row("Network", "Offline mode" if manager.offline else "Enabled"),
                                          lines(*rows)))

    add("joke", "utilities", "[CATEGORY]", "Get a filtered joke from a content provider.", joke)
    add("fact", "utilities", "", "Get a new attributed fact.", fact)
    for kind, description in (("define", "Look up an English definition."),
                              ("synonym", "Find words with a similar meaning."),
                              ("antonym", "Find words with the opposite meaning."),
                              ("rhyme", "Find English rhymes.")):
        async def handler(event, query, kind=kind):
            await lookup(event, query, kind)
        add(kind, "utilities", "WORD", description, handler)
    async def categories(event, _):
        await app.reply(event, paragraphs(app.ui.heading("Game categories"),
            app.ui.row("Trivia", ", ".join(CATEGORIES)),
            app.ui.row("Word games", ", ".join(WORD_CATEGORIES)),
            app.ui.row("Difficulty", "easy, medium, hard")))

    add("gamecategories", "games", "", "Show game categories and difficulties.", categories,
        permission="game_owner")
    add("providers", "utilities", "", "List enabled content providers in selection order.", providers)
    add("providerstatus", "utilities", "", "Show recent content provider status and cache counts.", status)