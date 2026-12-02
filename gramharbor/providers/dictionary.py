import re
from urllib.parse import quote, urlsplit

from .base import ProviderError, clean, normalize


RELATIONS = {"synonym": "rel_syn", "antonym": "rel_ant", "rhyme": "rel_rhy"}
ENTRY_LICENSE = "https://creativecommons.org/licenses/by-sa/3.0"


def word_query(query):
    word = query.strip().casefold().replace("’", "'")
    if not re.fullmatch(r"[a-z]+(?:[-'][a-z]+)*", word) or len(word) > 45:
        raise ValueError("Enter one English word.")
    return word


def relations(rows, word, safety, limit=10):
    if not isinstance(rows, list):
        return []
    results = []
    known = {normalize(word)}
    for row in rows:
        text = clean(row, 65)
        key = normalize(text)
        if text and key not in known and safety.permits(text):
            known.add(key)
            results.append(text)
            if len(results) == limit:
                break
    return results


def entry_sources(entry):
    license_data = entry.get("license")
    license_url = license_data.get("url") if isinstance(license_data, dict) else None
    if not isinstance(license_url, str) or license_url.rstrip("/") != ENTRY_LICENSE:
        return None
    urls = entry.get("sourceUrls")
    if not isinstance(urls, list):
        return None
    for url in urls[:10]:
        if not isinstance(url, str) or not 0 < len(url) <= 240:
            continue
        try:
            link = urlsplit(url)
        except ValueError:
            continue
        if link.scheme == "https" and link.netloc == "en.wiktionary.org" and link.path.startswith("/wiki/"):
            return url
    return None


async def dictionary(http, word, safety):
    url = "https://api.dictionaryapi.dev/api/v2/entries/en/" + quote(word, safe="")
    data = await http.get("dictionary", url)
    if data is None:
        return None
    if not isinstance(data, list):
        raise ProviderError("Invalid dictionary response.")
    definitions, synonyms, antonyms = [], [], []
    source_labels = set()
    reusable = True
    seen = set()
    for entry in data[:5]:
        if not isinstance(entry, dict) or not isinstance(entry.get("meanings"), list):
            continue
        source = entry_sources(entry)
        if source:
            source_labels.add(source)
        else:
            reusable = False
        for meaning in entry["meanings"][:12]:
            if not isinstance(meaning, dict):
                continue
            synonyms.extend(relations(meaning.get("synonyms"), word, safety))
            antonyms.extend(relations(meaning.get("antonyms"), word, safety))
            speech = clean(meaning.get("partOfSpeech"), 30)
            rows = meaning.get("definitions", ())
            if not isinstance(rows, list):
                continue
            for row in rows[:10]:
                if not isinstance(row, dict):
                    continue
                synonyms.extend(relations(row.get("synonyms"), word, safety))
                antonyms.extend(relations(row.get("antonyms"), word, safety))
                text = clean(row.get("definition"), 340)
                if text and text not in seen and safety.permits(speech, text) and len(definitions) < 5:
                    seen.add(text)
                    definitions.append([speech, text])
    results = {
        "definitions": definitions,
        "synonym": relations(synonyms, word, safety),
        "antonym": relations(antonyms, word, safety),
    }
    if not any(results.values()):
        return None
    results["credit"] = "Free Dictionary API"
    if reusable and source_labels:
        results["credit"] += " · Wiktionary · CC BY-SA 3.0 · adapted"
        results["sources"] = sorted(source_labels)
        results["cacheable"] = True
    return results


async def datamuse(http, kind, word, safety):
    rows = await http.get("datamuse", "https://api.datamuse.com/words",
                          params={RELATIONS[kind]: word, "max": 16})
    if not isinstance(rows, list):
        raise ProviderError("Invalid Datamuse response.")
    return relations([row.get("word") for row in rows[:16] if isinstance(row, dict)], word, safety)
