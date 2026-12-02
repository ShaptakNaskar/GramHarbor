from .base import Content, ProviderError, clean


CATEGORIES = {"programming": "Programming", "misc": "Misc", "pun": "Pun",
              "spooky": "Spooky", "christmas": "Christmas"}
FLAGS = {"nsfw", "religious", "political", "racist", "sexist", "explicit"}


def category_for(query):
    value = query.strip().casefold()
    if value in {"", "any"}:
        return ""
    if value == "general":
        return "misc"
    if value not in CATEGORIES:
        raise ValueError("Choose programming, misc, pun, spooky or christmas.")
    return value


async def jokes(http, category, safety):
    selected = CATEGORIES[category] if category else ",".join(CATEGORIES.values())
    data = await http.get("jokeapi", "https://v2.jokeapi.dev/joke/" + selected,
                          params={"safe-mode": "", "lang": "en", "amount": 5,
                                  "blacklistFlags": ",".join(sorted(FLAGS))})
    if not isinstance(data, dict) or data.get("error") is not False:
        raise ProviderError("No suitable jokes returned.")
    rows = data.get("jokes", [data])
    if not isinstance(rows, list):
        raise ProviderError("Invalid joke list.")
    results = []
    for row in rows[:5]:
        if not isinstance(row, dict) or row.get("safe") is not True or row.get("lang") != "en":
            continue
        flags = row.get("flags")
        if not isinstance(flags, dict) or any(flags.get(flag) is not False for flag in FLAGS):
            continue
        actual = clean(row.get("category"), 30).casefold()
        if actual not in CATEGORIES or (category and category != actual):
            continue
        if row.get("type") == "single":
            setup = clean(row.get("joke"), 600)
            punchline = ""
        elif row.get("type") == "twopart":
            setup, punchline = clean(row.get("setup"), 400), clean(row.get("delivery"), 400)
            if not punchline:
                continue
        else:
            continue
        if setup and safety.permits(setup, punchline):
            text = f"{setup}\n{punchline}" if punchline else setup
            results.append(Content("joke", "jokeapi", text, category=actual, credit="JokeAPI",
                                   cacheable=False))
    return results
