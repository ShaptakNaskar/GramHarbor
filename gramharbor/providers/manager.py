import asyncio
import time

import aiohttp

from ..config import UserError
from .base import Filter, HTTP, ProviderError
from .cache import Cache
from .datasets import DATASETS, REVISIONS, load_dataset, load_filter
from .dictionary import datamuse, dictionary
from .facts import facts
from .jokes import jokes
from .trivia import OpenTrivia, optional_trivia
from .words import FILTER_SHA, random_words


SOURCES = {
    "opentdb": ("Open Trivia DB", "trivia"),
    "thetriviaapi": ("The Trivia API", "trivia"),
    "scowl": ("SCOWL / FrequencyWords", "word"),
    "randomword": ("Random Word API", "word"),
    "jokeapi": ("JokeAPI", "joke"),
    "offline_jokes": ("Official Joke API dataset", "joke"),
    "uselessfacts": ("Random Useless Facts", "fact"),
    "worldbank": ("World Bank Open Data", "fact"),
    "dictionary": ("Free Dictionary API", "define"),
    "datamuse": ("Datamuse", "relation"),
}
ORDER = {
    "trivia": ("opentdb", "thetriviaapi"),
    "word": ("scowl", "randomword"),
    "joke": ("jokeapi", "offline_jokes"),
    "fact": ("uselessfacts", "worldbank"),
    "define": ("dictionary",),
    "relation": ("datamuse", "dictionary"),
}


def http_session():
    return aiohttp.ClientSession(
        cookie_jar=aiohttp.DummyCookieJar(),
        headers={"User-Agent": "GramHarbor content/0.1", "Accept": "application/json"},
    )


class Manager:
    def __init__(self, config, session):
        self.offline = config.flag("CONTENT_OFFLINE", False)
        enabled = tuple(name for name in SOURCES if name != "thetriviaapi")
        self.enabled = set(self.config_list(config, "CONTENT_PROVIDERS", enabled, SOURCES))
        if not config.flag("CONTENT_THE_TRIVIA_NONCOMMERCIAL", False):
            self.enabled.discard("thetriviaapi")
        self.order = {kind: self.config_list(config, f"CONTENT_{kind.upper()}_PROVIDERS", names, names)
                      for kind, names in ORDER.items()}
        self.cache = Cache(config.state / "content.sqlite")
        self.http = HTTP(session, self.cache)
        self.safety = Filter(self.cache.meta("filter.terms", ()))
        self.filter_lock = asyncio.Lock()
        self.opentdb = OpenTrivia(self.http, self.cache)
        self.locks = {name: asyncio.Lock() for name in SOURCES}
        self.last = {}
        # Restricted or unclear licenses allow no persistent payload cache here.
        # A small session buffer lets batch endpoints serve several picks per request.
        self.buffer = {}

    @staticmethod
    def config_list(config, key, defaults, allowed):
        value = config.get(key, ",".join(defaults))
        names = tuple(dict.fromkeys(token.strip().casefold() for token in value.split(",") if token.strip()))
        if any(name not in allowed for name in names):
            raise UserError(f"{key} contains an unknown or unsupported provider.")
        return names

    def allowed(self, kind):
        return tuple(name for name in self.order[kind] if name in self.enabled)

    async def prepare_filter(self):
        async with self.filter_lock:
            if self.cache.meta("filter.version") == FILTER_SHA:
                if self.cache.meta("filter.terms"):
                    self.safety = Filter(self.cache.meta("filter.terms"))
                return
            terms = await load_filter(self.http)
            if not terms:
                raise ProviderError("Content filter file was empty.")
            self.cache.set_meta("filter.terms", terms)
            self.cache.set_meta("filter.version", FILTER_SHA)
            self.safety = Filter(terms)

    async def dataset(self, name):
        if self.cache.meta(f"asset.{name}") == REVISIONS[name] and self.cache.count(name):
            return
        try:
            await self.prepare_filter()
        except ProviderError:
            if name == "offline_jokes":
                raise
        items = await load_dataset(name, self.http, self.safety)
        if not items:
            raise ProviderError("Dataset contained no matching entries.")
        self.cache.put(items)
        self.cache.set_meta(f"asset.{name}", REVISIONS[name])

    async def refill(self, name, category, difficulty):
        safety = self.safety
        if name in DATASETS:
            await self.dataset(name)
            return []
        if name == "opentdb":
            return await self.opentdb.fetch(category, difficulty, safety)
        if name == "thetriviaapi":
            return await optional_trivia(self.http, category, difficulty, safety)
        if name == "randomword":
            return await random_words(self.http, difficulty or "medium", safety)
        if name == "jokeapi":
            return await jokes(self.http, category, safety)
        return await facts(self.http, safety)

    def unseen(self, source, kind, category, difficulty):
        for _ in range(24):
            item = self.cache.take(source, kind, category, difficulty)
            if item is None or self.safety.permits(item.text, *item.values):
                if item:
                    return item
                break
        expiry, pool = self.buffer.get(source, (0, []))
        if expiry <= time.monotonic():
            self.buffer.pop(source, None)
            return None
        for index, item in enumerate(pool):
            if (item.kind == kind and (not category or item.category == category)
                    and (not difficulty or item.difficulty == difficulty)
                    and self.safety.permits(item.text, *item.values) and self.cache.mark(item)):
                return pool.pop(index)
        return None

    async def pick(self, kind, category="", difficulty=""):
        for name in self.allowed(kind):
            async with self.locks[name]:
                if item := self.unseen(name, kind, category, difficulty):
                    return item
                if self.offline:
                    continue
                try:
                    # Random-fact responses are singletons. Try a second if filtered or seen.
                    for _ in range(2 if name == "uselessfacts" else 1):
                        rows = await self.refill(name, category, difficulty)
                        self.cache.put(rows)
                        ephemeral = [item for item in rows if not item.cacheable]
                        if ephemeral:
                            expires, pool = self.buffer.get(name, (0, []))
                            kept = pool if expires > time.monotonic() else []
                            self.buffer[name] = (time.monotonic() + 300, (kept + ephemeral)[-24:])
                        if item := self.unseen(name, kind, category, difficulty):
                            self.last[name] = "Available"
                            return item
                    self.last[name] = "No fresh matches"
                except ProviderError as error:
                    self.last[name] = str(error)
        return None

    async def prepare(self):
        if self.offline:
            raise UserError("Turn off CONTENT_OFFLINE to download fallback datasets.")
        results = {}
        try:
            await self.prepare_filter()
            results["filter"] = "Ready"
        except ProviderError as error:
            results["filter"] = str(error)
        for name in ("scowl", "offline_jokes", "worldbank"):
            if name not in self.enabled:
                continue
            try:
                async with self.locks[name]:
                    await self.dataset(name)
                results[name] = f"{self.cache.count(name):,} entries"
            except ProviderError as error:
                results[name] = str(error)
        if "opentdb" in self.enabled:
            try:
                async with self.locks["opentdb"]:
                    if not self.cache.count("opentdb"):
                        self.cache.put(await self.opentdb.fetch("", "", self.safety))
                count = self.cache.count("opentdb")
                results["opentdb"] = f"{count:,} entries" if count else "No safe starter questions returned"
            except ProviderError as error:
                results["opentdb"] = str(error)
        return results

    async def entry(self, word):
        async with self.locks["dictionary"]:
            if data := self.cache.lookup("dictionary", word):
                return data
            if self.offline:
                return None
            try:
                data = await dictionary(self.http, word, self.safety)
                if data and data.get("cacheable"):
                    self.cache.save_lookup("dictionary", word, data, ttl=30 * 86400)
                self.last["dictionary"] = "Available" if data else "No matching entry"
                return data
            except ProviderError as error:
                self.last["dictionary"] = str(error)
                return None

    async def lookup(self, kind, word):
        if kind == "define":
            return await self.entry(word) if "dictionary" in self.allowed("define") else None
        for name in self.allowed("relation"):
            if name == "dictionary" and kind in {"synonym", "antonym"}:
                data = await self.entry(word)
                if data and data.get(kind):
                    return {"values": data[kind], "credit": data["credit"],
                            "sources": data.get("sources", [])}
            if name == "datamuse" and not self.offline:
                try:
                    async with self.locks[name]:
                        rows = await datamuse(self.http, kind, word, self.safety)
                    self.last[name] = "Available" if rows else "No matching entries"
                    if rows:
                        return {"values": rows, "credit": "Datamuse"}
                except ProviderError as error:
                    self.last[name] = str(error)
        return None
