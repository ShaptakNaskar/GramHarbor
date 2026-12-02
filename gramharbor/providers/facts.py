import re

from .base import Content, ProviderError, clean


async def facts(http, safety):
    row = await http.get("uselessfacts", "https://uselessfacts.jsph.pl/api/v2/facts/random",
                         params={"language": "en"})
    if not isinstance(row, dict) or row.get("language") != "en":
        raise ProviderError("Invalid fact response.")
    text = clean(row.get("text"), 600)
    source = clean(row.get("source"), 100)
    if not text or not safety.permits(text):
        return []
    credit = "Random Useless Facts"
    if re.fullmatch(r"[\w.-]+(?:\.[A-Za-z]{2,})", source):
        credit += f" · cites {source}"
    return [Content("fact", "uselessfacts", text, credit=credit, cacheable=False)]
