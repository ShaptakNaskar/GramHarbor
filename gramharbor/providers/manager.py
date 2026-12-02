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
from .trivia import CATEGORIES, OpenTrivia, optional_trivia
from .words import FILTER_SHA, WORDNET_SHA, load_word_categories, random_words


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
        self.repeat_after = config.integer("CONTENT_REPEAT_HOURS", 168, 0, 8760) * 3600
        self.prefetch_target = config.integer("CONTENT_TRIVIA_PREFETCH_TARGET", 12, 0, 100)
        self.prefetch_interval = config.integer("CONTENT_TRIVIA_PREFETCH_INTERVAL", 60, 15, 3600)
        self.filter_retry_at = 0.0
        self.prefetch_cursor = 0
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

    async def ensure_filter(self):
        if self.offline or self.http.session is None or time.monotonic() < self.filter_retry_at:
            return
        try:
            await self.prepare_filter()
        except ProviderError:
            # Use the same built-in fallback for every provider; retry later.
            self.filter_retry_at = time.monotonic() + 300

    async def word_categories(self):
        if self.cache.meta("words.categories.version") == WORDNET_SHA:
            return
        labels = await load_word_categories(self.http)
        self.cache.label_words(labels)
        self.cache.set_meta("words.categories.version", WORDNET_SHA)

    async def dataset(self, name):
        if self.cache.meta(f"asset.{name}") == REVISIONS[name] and self.cache.count(name):
            return
        await self.ensure_filter()
        items = await load_dataset(name, self.http, self.safety)
        if not items:
            raise ProviderError("Dataset contained no matching entries.")
        self.cache.put(items)
        self.cache.set_meta(f"asset.{name}", REVISIONS[name])
        if name == "scowl":
            self.cache.set_meta("words.categories.version", "")

    async def refill(self, name, category, difficulty):
        safety = self.safety
        if name in DATASETS:
            await self.dataset(name)
            if name == "scowl" and category:
                await self.word_categories()
            return []
        if name == "opentdb":
            return await self.opentdb.fetch(category, difficulty, safety)
        if name == "thetriviaapi":
            return await optional_trivia(self.http, category, difficulty, safety)
        if name == "randomword":
            if category:
                return []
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
        await self.ensure_filter()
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
        # Only recycle after every enabled provider has had a chance to supply fresh content.
        for name in self.allowed(kind):
            async with self.locks[name]:
                for _ in range(24):
                    item = self.cache.take(name, kind, category, difficulty,
                                           repeat_after=self.repeat_after)
                    if item is None:
                        break
                    if self.safety.permits(item.text, *item.values):
                        return item
        return None

    async def prefetch_once(self):
        if self.offline or not self.prefetch_target or "opentdb" not in self.allowed("trivia"):
            return
        await self.ensure_filter()
        if self.locks["opentdb"].locked() or self.cache.delay("opentdb") > 0:
            return
        # Rotate through unfiltered and category/difficulty pools, one batch per tick.
        pools = [("", "")] + [(category, difficulty) for category in CATEGORIES
                                for difficulty in ("easy", "medium", "hard")]
        for _ in pools:
            category, difficulty = pools[self.prefetch_cursor % len(pools)]
            self.prefetch_cursor += 1
            if self.cache.remaining("opentdb", "trivia", category, difficulty) >= self.prefetch_target:
                continue
            async with self.locks["opentdb"]:
                try:
                    rows = await self.opentdb.fetch(category, difficulty, self.safety,
                                                    amount=min(50, self.prefetch_target))
                    self.cache.put(rows)
                    self.last["opentdb"] = "Available" if rows else "No fresh matches"
                except ProviderError as error:
                    self.last["opentdb"] = str(error)
            return

    async def background(self):
        while True:
            try:
                await self.prefetch_once()
            except Exception:
                # A provider failure must not terminate the main application.
                self.last["opentdb"] = "Background replenishment failed"
            await asyncio.sleep(self.prefetch_interval)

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
                if name == "scowl":
                    try:
                        await self.word_categories()
                        results["word categories"] = "Ready"
                    except ProviderError as error:
                        results["word categories"] = str(error)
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
        await self.ensure_filter()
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
        await self.ensure_filter()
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