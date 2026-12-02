# Content providers

GramHarbor fetches trivia, game words, jokes, facts and English word lookups from configurable providers. Open Trivia DB and the downloaded word pool support play without paid API access.

## Play and look up words

| Command | What it does |
| --- | --- |
| `.trivia science hard`, `.trivia gaming` | Reply to a player's message to start a filtered quiz. |
| `.move ID 2`, `.move ID ANSWER` | Select a numbered choice or type an answer. Use `.move ID text 3` when the literal answer is 3. |
| `.hangman medium`, `.wordguess hard` | Start a word game using the selected difficulty. |
| `.joke programming`, `.fact` | Get fresh, attributed entertainment content. Other joke categories are `misc`, `pun`, `spooky` and `christmas`. |
| `.define harbor`, `.synonym happy`, `.antonym hot`, `.rhyme tree` | Look up definitions and word relationships. |
| `.providers`, `.providerstatus` | Show selection order, cache counts and recent provider availability. |

Trivia categories are `general`, `books`, `film`, `music`, `gaming`, `science`, `computers`, `math`, `sports`, `geography`, `history`, `art` and `animals`. Use `easy`, `medium` or `hard` independently of the category. The optional provider is queried only for supported equivalents. `gaming` uses Open Trivia DB's video game category.

## Prepare local data

Use the app's Python and runtime environment as the service account. The command downloads and checks source assets, imports filtered entries into private `STATE_DIR/content.sqlite`, and attempts to seed an initial Open Trivia DB batch.

```sh
python -m gramharbor.main --prepare-content
```

For Docker, run `docker compose run --rm --no-deps gramharbor --prepare-content` using the same mounted state and environment. Dataset import also runs on demand while online. The word pool combines lowercase SCOWL/ESDB entries with English FrequencyWords ranks. Easy words have 4–6 letters and a high frequency rank. Medium uses 5–9 letters and the next range of common words. Hard uses 7–14 letters with a lower frequency or greater length. By default, a game with no explicit word difficulty uses `medium`.

Set `CONTENT_OFFLINE=true` to use only locally available content. Offline play includes unused SCOWL words and trivia matching the exact requested filters in the cache. Collected jokes and country facts have independent downloaded fallback pools. Previously cached, source-licensed definitions and their synonyms or antonyms remain available until expiry. New definitions and rhymes require an available online provider. If no fresh content is available, cached items become eligible again after the configurable repeat cooldown (default 168 hours). The least recently used eligible item is selected. If nothing qualifies, try another filter.

The cache stores fingerprints across providers and restarts so equivalent content can be skipped. Open Trivia DB calls allow at least 5.2 seconds after each completed request, including token requests and resets, and fetch at most 50 questions at once. Treat installations behind the same public IP as sharing the upstream limit. The provider's rate limit triggers a cooldown. Other providers use bounded requests and honor retry delays. The app validates response shape, decodes entities, rejects unexpected markup, and applies a lexical content filter. JokeAPI also receives safe mode and all documented content flags. External items can still contain inaccurate or questionable material.

## Configure provider order and access

`CONTENT_PROVIDERS` is an allowlist of source keys. Remove a key to disable that source, including its cached content. The defaults below exclude The Trivia API. An empty list disables its capability.

| Variable | Default order |
| --- | --- |
| `CONTENT_TRIVIA_PROVIDERS` | `opentdb,thetriviaapi` |
| `CONTENT_WORD_PROVIDERS` | `scowl,randomword` |
| `CONTENT_JOKE_PROVIDERS` | `jokeapi,offline_jokes` |
| `CONTENT_FACT_PROVIDERS` | `uselessfacts,worldbank` |
| `CONTENT_DEFINE_PROVIDERS` | `dictionary` |
| `CONTENT_RELATION_PROVIDERS` | `datamuse,dictionary` |

To opt into The Trivia API for non-commercial use, add `thetriviaapi` to the allowlist, set `CONTENT_THE_TRIVIA_NONCOMMERCIAL=true`, and place it first in the trivia order if desired. No paid provider credentials are required for basic gameplay. Datamuse has announced API-key access effective February 1, 2027. Under that policy, use Free Dictionary as the synonym/antonym fallback when Datamuse requests are unavailable. The documented keyless access is the interface used by this version. [Datamuse usage limits](https://www.datamuse.com/api/#usage)

## Sources and data rights

GramHarbor's MIT license covers its software. Runtime content keeps its source license or provider terms. Preserve the original notices and links when exporting permitted content, including ShareAlike where applicable. The default repository and Docker image contain no downloaded datasets or provider payload archives. Credits are displayed with returned content.

| Source | Terms and treatment |
| --- | --- |
| Open Trivia DB | **CC BY-SA 4.0**. Eligible questions are cached locally, decoded and displayed with shuffled answers and attribution. [API terms](https://opentdb.com/api_config.php) · [License](https://creativecommons.org/licenses/by-sa/4.0/) |
| The Trivia API | **CC BY-NC 4.0** for the API and returned questions. Opt-in for non-commercial use. Cached questions retain credit and their data license. [API license](https://the-trivia-api.com/docs/#license) · [License](https://creativecommons.org/licenses/by-nc/4.0/) |
| Random Word API | The upstream repository publishes **WTFPL v2**. Results are used in memory, with only fingerprints persisted. The integration sends small batches using the documented frequency-level parameter. [API](https://random-word-api.herokuapp.com/home) · [Repository license](https://github.com/RazorSh4rk/random-word-api/blob/master/LICENSE.md) |
| SCOWL / English Speller Database | The combined dictionary has MIT-like terms and additional upstream notices. The pinned Hunspell artifact is downloaded at setup and filtered locally. Filtering modifies the selection. [Upstream copyright](https://github.com/en-wl/wordlist/blob/rel-2026.02.25/Copyright) · [Release](https://github.com/en-wl/wordlist/releases/tag/rel-2026.02.25) |
| FrequencyWords | Data **CC BY-SA 4.0**, code MIT. English OpenSubtitles frequency ranks are used to classify imported words. [Data license](https://github.com/hermitdave/FrequencyWords#license) |
| JokeAPI | The upstream software documentation lists MIT and describes anonymized request collection. JokeAPI results are used in memory because the documentation discusses the source-code license without a separate blanket license for individual submissions. [Legal section](https://v2.jokeapi.dev/#legal-stuff) · [Privacy](https://sv443.net/privacy) |
| Official Joke API offline dataset | The pinned joke JSON is distributed with its repository's MIT notice. The local copy is filtered to general and programming categories and includes contributor attribution. [Source and license](https://github.com/15Dkatz/official_joke_api/tree/98bf95d5bc769cd43bebafb3eb0aea7c02069397) |
| Random Useless Facts | The public API documents usage and credits upstream sources per response. Its docs do not publish a blanket payload license. Only fingerprints persist, and originating source names appear where provided. [API](https://uselessfacts.jsph.pl/) |
| World Bank country metadata | The offline facts use capital-city metadata under **CC BY 4.0** with the World Bank's additional terms and metadata exceptions. Statements are adapted from the API response. [Terms](https://data.worldbank.org/summary-terms-of-use) · [Country API](https://datahelpdesk.worldbank.org/knowledgebase/articles/898590-country-api-queries) |
| Datamuse | The usage docs request public-app credit and describe limits and temporary query logging. Results are displayed without persistent payload caching. Contact the provider before customer-facing use as described in its docs. [Usage, data sources and attribution](https://www.datamuse.com/api/) |
| Free Dictionary API | The service implementation is **GPL-3.0**. API records can carry an independent content license. GramHarbor caches records with an explicit **CC BY-SA 3.0** notice and a matching English Wiktionary source URL for 30 days. Other results are displayed without persistent payload caching. [API](https://dictionaryapi.dev/) · [Source license](https://github.com/meetDeveloper/freeDictionaryAPI/blob/master/LICENSE) · [Data license](https://creativecommons.org/licenses/by-sa/3.0/) |
| LDNOOBW English filter | The pinned list is **CC BY 4.0**. It is downloaded to improve lexical filtering of words and other returned content. [Filter and license](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words) |

Lookups send the requested word to selected services. Trivia, joke and word-game providers receive only the requested topic or difficulty. Game chat IDs, participant details and Telegram credentials stay in GramHarbor.

## Categories and replenishment

Use `.hangman animals hard`, `.wordguess food`, or `.gamecategories`. The word pool is enriched using a checksum-verified WordNet 3.0 archive downloaded on demand or by `--prepare-content`. Categories are animals, food, nature, geography, objects, people, science and body. Categories are based on WordNet noun senses; ambiguous words use the first matching sense.

- `CONTENT_REPEAT_HOURS=168`: minimum interval before exhausted cached content may repeat.
- `CONTENT_TRIVIA_PREFETCH_TARGET=12`: desired unseen question count per pool; zero disables prefetch.
- `CONTENT_TRIVIA_PREFETCH_INTERVAL=60`: seconds between background replenishment checks.

The background worker rotates through trivia categories and difficulties without marking prefetched questions as seen. It respects the existing provider rate limiter and offline mode. The provider dashboard reports unseen cached entries.

WordNet 3.0 Copyright 2006 by Princeton University. The dataset is downloaded at runtime; see the full [WordNet license](https://wordnet.princeton.edu/license-and-commercial-use). The original dataset license and notices apply to derived category data.

For rock-paper-scissors, the host sends `.rpspick ID rock` privately in Saved Messages after the invitation is accepted. The opponent can then use `.move ID paper` in the game chat. The host's commitment and reveal allow verification using SHA-256 of `ID:choice:salt`. Existing commit/reveal games remain supported. This does not protect against a malicious host modifying the application itself.
