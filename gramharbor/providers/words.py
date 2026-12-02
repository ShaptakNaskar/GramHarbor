import asyncio
import hashlib
import io
import re
import zipfile

from .base import Content, ProviderError


SCOWL_URL = (
    "https://github.com/en-wl/wordlist/releases/download/rel-2026.02.25/"
    "hunspell-en_US-large-2026.02.25.zip"
)
SCOWL_SHA = "06ab5a2a12c29033f100988d3b0a5e53dcad40bf2473ccb78270619d1da99321"
FREQUENCY_URL = (
    "https://raw.githubusercontent.com/hermitdave/FrequencyWords/"
    "525f9b560de45753a5ea01069454e72e9aa541c6/content/2018/en/en_50k.txt"
)
FREQUENCY_SHA = "5351ff405b1126ef555791dd4d9798a48e3e9a501a9fc481a9da957752cfb458"
FILTER_URL = (
    "https://raw.githubusercontent.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words/"
    "5faf2ba42d7b1c0977169ec3611df25a3c08eb13/en"
)
FILTER_SHA = "af851ecef1d5f212caba17339b12ac39cc2fef7d78c74876f67237644fcee8bd"
WORD_CREDIT = "SCOWL / English Speller Database · ranks by FrequencyWords (CC BY-SA 4.0)"
RANGES = {"easy": (4, 6), "medium": (5, 9), "hard": (7, 14)}


def word(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-z]{4,14}", value) else ""


async def asset(http, name, url, digest):
    data = await http.get(name, url, as_json=False, redirect=name == "scowl")
    if not data or hashlib.sha256(data).hexdigest() != digest:
        raise ProviderError("Dataset checksum did not match.")
    return data


def ranked_words(archive, frequency, safety):
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        dictionary = zipped.read("en_US-large.dic").decode("utf-8-sig").splitlines()[1:]
    entries = {word(line.partition("/")[0].strip()) for line in dictionary}
    ranks = {}
    for position, line in enumerate(frequency.decode("utf-8").splitlines(), 1):
        term, _, count = line.partition(" ")
        if term in entries and count.isdecimal():
            ranks.setdefault(term, position)
    contents = []
    for term, rank in ranks.items():
        length = len(term)
        if not term or not safety.permits(term):
            continue
        if rank <= 5500 and 4 <= length <= 6:
            difficulty = "easy"
        elif rank <= 21000 and 5 <= length <= 9:
            difficulty = "medium"
        elif 7 <= length <= 14:
            difficulty = "hard"
        else:
            continue
        contents.append(Content("word", "scowl", term, difficulty=difficulty, credit=WORD_CREDIT))
    return contents


async def random_words(http, difficulty, safety):
    level = {"easy": 1, "medium": 3, "hard": 5}[difficulty]
    rows = await http.get("randomword", "https://random-word-api.herokuapp.com/word",
                          params={"number": 5, "diff": level})
    if not isinstance(rows, list):
        raise ProviderError("Invalid word list.")
    low, high = RANGES[difficulty]
    return [Content("word", "randomword", entry, difficulty=difficulty,
                    credit="Random Word API · RazorSh4rk", cacheable=False)
            for value in rows[:5] if (entry := word(value))
            and low <= len(entry) <= high and safety.permits(entry)]


# WordNet noun lexicographer categories, downloaded separately from the word pool.
WORDNET_URL = "https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/packages/corpora/wordnet.zip"
WORDNET_SHA = "cbda5ea6eef7f36a97a43d4a75f85e07fccbb4f23657d27b4ccbc93e2646ab59"
WORD_CATEGORIES = {
    "animals": {"05"}, "food": {"13"}, "nature": {"17", "20"},
    "geography": {"15"}, "objects": {"06"}, "people": {"18"},
    "science": {"09", "27"}, "body": {"08"},
}


def wordnet_categories(data):
    labels = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for line in archive.read("wordnet/data.noun").decode("utf-8").splitlines():
            if not line or line[0].isspace():
                continue
            fields = line.split("|", 1)[0].split()
            if len(fields) < 5:
                continue
            category = next((name for name, codes in WORD_CATEGORIES.items()
                             if fields[1] in codes), None)
            if not category:
                continue
            count = int(fields[3], 16)
            if len(fields) < 4 + 2 * count:
                continue
            for index in range(count):
                term = word(fields[4 + index * 2].lower())
                if term:
                    labels.setdefault(term, category)
    return labels


async def load_word_categories(http):
    data = await http.get("wordnet", WORDNET_URL, as_json=False, maximum=12 * 1024**2)
    if not data or hashlib.sha256(data).hexdigest() != WORDNET_SHA:
        raise ProviderError("WordNet checksum did not match.")
    return await asyncio.to_thread(wordnet_categories, data)
