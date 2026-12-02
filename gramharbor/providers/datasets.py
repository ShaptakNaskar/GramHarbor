import asyncio
import json

from .base import Content, ProviderError, clean
from .words import (
    FILTER_SHA, FILTER_URL, FREQUENCY_SHA, FREQUENCY_URL, SCOWL_SHA, SCOWL_URL, asset, ranked_words,
)


JOKES_URL = (
    "https://raw.githubusercontent.com/15Dkatz/official_joke_api/"
    "98bf95d5bc769cd43bebafb3eb0aea7c02069397/jokes/index.json"
)
JOKES_SHA = "54a996f5966e1bb92fdb2f7ff010762e69b4941a7d09921b385b63f2d2048e37"
WORLD_BANK_URL = "https://api.worldbank.org/v2/country"
DATASETS = {"scowl", "offline_jokes", "worldbank"}
REVISIONS = {"scowl": SCOWL_SHA + FREQUENCY_SHA + FILTER_SHA,
             "offline_jokes": JOKES_SHA + FILTER_SHA, "worldbank": "country-v2"}


async def load_filter(http):
    raw = await asset(http, "filter", FILTER_URL, FILTER_SHA)
    return [value for line in raw.decode("utf-8-sig").splitlines() if (value := clean(line, 80))]


async def load_dataset(name, http, safety):
    if name == "scowl":
        dictionary, frequency = await asyncio.gather(
            asset(http, "scowl", SCOWL_URL, SCOWL_SHA),
            asset(http, "frequency", FREQUENCY_URL, FREQUENCY_SHA),
        )
        return await asyncio.to_thread(ranked_words, dictionary, frequency, safety)
    if name == "offline_jokes":
        rows = json.loads(await asset(http, name, JOKES_URL, JOKES_SHA))
        results = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            category = {"general": "misc", "programming": "programming"}.get(item.get("type"))
            setup, punchline = clean(item.get("setup"), 400), clean(item.get("punchline"), 400)
            if category and setup and punchline and safety.permits(setup, punchline):
                results.append(Content("joke", name, f"{setup}\n{punchline}", category=category,
                                       credit="Official Joke API dataset · 15Dkatz and contributors · MIT"))
        return results
    rows = await http.get(name, WORLD_BANK_URL, params={"format": "json", "per_page": 400})
    if not isinstance(rows, list) or len(rows) != 2 or not isinstance(rows[1], list):
        raise ProviderError("Invalid World Bank metadata.")
    results = []
    for item in rows[1][:400]:
        if not isinstance(item, dict):
            continue
        region = item.get("region")
        place, capital = clean(item.get("name"), 80), clean(item.get("capitalCity"), 80)
        if (place and capital and isinstance(region, dict) and region.get("id") != "NA"
                and safety.permits(place, capital)):
            results.append(Content("fact", name, f"The World Bank lists {capital} as the capital of {place}.",
                                   category="geography", credit="World Bank Open Data · CC BY 4.0 · adapted"))
    return results
