import asyncio
import hashlib
import html
import json
import random
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import aiohttp


class ProviderError(Exception):
    """A short failure description safe for provider status and Telegram."""


class Retryable(ProviderError):
    pass


@dataclass(frozen=True, slots=True)
class Content:
    kind: str
    source: str
    text: str
    values: tuple[str, ...] = ()
    category: str = ""
    difficulty: str = ""
    credit: str = ""
    cacheable: bool = True

    @property
    def fingerprint(self):
        return hashlib.sha256(normalize(self.text).encode()).hexdigest()


def normalize(text):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold()))


def clean(value, maximum=850):
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKC", html.unescape(value))
    if re.search(r"<\s*/?\s*[a-zA-Z][^>]*>", value) or re.search(r"https?://|tg://", value, re.I):
        return ""
    value = " ".join("".join(
        "" if unicodedata.category(char) in {"Cf", "Cs"} else
        " " if unicodedata.category(char) == "Cc" else char for char in value
    ).split())
    return value if 0 < len(value) <= maximum and normalize(value) else ""


# This small safety guard also applies before the downloadable filter is available.
BASE_FILTER = frozenset({
    "porn", "pornography", "nsfw", "condom", "condoms", "masturbation", "pedophile",
    "bestiality", "incest", "suicide", "self harm", "rape", "rapist", "sexual assault",
    "sexually", "nazi", "nazis", "kkk", "fuck", "fucking", "motherfucker", "shit",
    "cunt", "dick", "bitch", "slut", "whore", "faggot", "nigger", "nigga",
})


class Filter:
    def __init__(self, terms=()):
        words = set(BASE_FILTER)
        words.update(normalize(term) for term in terms)
        self.words = frozenset(word for word in words if word and " " not in word)
        self.phrases = tuple(f" {word} " for word in words if " " in word)

    def permits(self, *values):
        for value in values:
            text = normalize(value)
            if self.words.intersection(text.split()) or any(
                phrase in f" {text} " for phrase in self.phrases
            ):
                return False
        return True


def retry_after(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        return int(value)
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(0, (date - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 0


class HTTP:
    """Provider-aware pacing and bounded HTTP for fixed adapter endpoints."""

    def __init__(self, session, cache):
        self.session, self.cache = session, cache
        self.locks = {}

    async def get(self, source, url, *, params=None, headers=None, interval=0.6,
                  maximum=2 * 1024**2, as_json=True, redirect=False):
        lock = self.locks.setdefault(source, asyncio.Lock())
        async with lock:
            for attempt in range(3):
                while delay := self.cache.reserve(source, time.time(), interval):
                    if delay > 8:
                        raise ProviderError("Provider is cooling down.")
                    await asyncio.sleep(delay)
                try:
                    async with asyncio.timeout(8):
                        async with self.session.get(url, params=params, headers=headers,
                                                    allow_redirects=redirect) as response:
                            if response.status == 404:
                                return None
                            if response.status in {408, 425, 429} or response.status >= 500:
                                wait = retry_after(response.headers.get("Retry-After"))
                                if response.status == 429 and not wait:
                                    wait = max(5, interval * 2)
                                self.cache.cooldown(source, time.time() + wait)
                                raise Retryable(f"HTTP {response.status}.")
                            if response.status != 200:
                                raise ProviderError(f"HTTP {response.status}.")
                            data = bytearray()
                            async for chunk in response.content.iter_chunked(65536):
                                data.extend(chunk)
                                if len(data) > maximum:
                                    raise ProviderError("Response too large.")
                except (TimeoutError, aiohttp.ClientError):
                    failure = ProviderError("Connection failed or timed out.")
                except Retryable as error:
                    failure = error
                else:
                    if not as_json:
                        return bytes(data)
                    try:
                        return json.loads(data)
                    except (ValueError, UnicodeError):
                        raise ProviderError("Invalid JSON response.") from None
                finally:
                    # DNS, TLS and response time can vary between consecutive requests.
                    # Pace from completion as well as reserving the initial request slot.
                    self.cache.cooldown(source, time.time() + interval)
                if attempt == 2:
                    raise failure
                await asyncio.sleep(0.5 * 2**attempt + random.uniform(0, 0.15))
