import io
import json
import sqlite3
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from gramharbor.config import Config
from gramharbor.core import App
from gramharbor.db import Database
from gramharbor.games import install as install_games
from gramharbor.games import new_game, play, render
from gramharbor.providers.base import Content, Filter, HTTP, ProviderError, clean
from gramharbor.providers.cache import Cache
from gramharbor.providers.commands import game_content
from gramharbor.providers.dictionary import dictionary, word_query
from gramharbor.providers.jokes import FLAGS, jokes
from gramharbor.providers.manager import Manager
from gramharbor.providers.trivia import OPEN_CREDIT, OpenTrivia, filters
from gramharbor.providers.words import random_words, ranked_words
from gramharbor.ui import Presentation
from telethon.tl.types import User


@pytest.fixture
def cache(tmp_path):
    store = Cache(tmp_path / "test.sqlite")
    yield store
    store.close()


def fixture_question(text="Which sample is shown?"):
    return {
        "question": text, "correct_answer": "Rock &amp; ice",
        "incorrect_answers": ["Sand", "Dust", "Salt"], "category": "Science &amp; Nature",
        "type": "multiple", "difficulty": "hard",
    }


@pytest.mark.parametrize("broken,expected_command", [(3, "request"), (4, "reset")])
@pytest.mark.asyncio
async def test_opentdb_session_recovery_requests_use_same_pace(cache, broken, expected_command):
    current = "a" * 64
    updated = "b" * 64
    http = AsyncMock()
    http.get.side_effect = [
        {"response_code": 0, "token": current}, {"response_code": broken},
        {"response_code": 0, "token": updated},
        {"response_code": 0, "results": [fixture_question(), fixture_question("<b>Injected</b>")]},
    ]
    result = await OpenTrivia(http, cache).fetch("science", "hard", Filter(), amount=200)
    assert len(result) == 1 and result[0].credit == OPEN_CREDIT
    assert result[0].values[0] == "Rock & ice"
    operations = [call.kwargs for call in http.get.call_args_list]
    assert all(item["interval"] >= 5 for item in operations)
    assert operations[1]["params"]["amount"] == 50 and operations[1]["params"]["category"] == 17
    assert operations[2]["params"]["command"] == expected_command
    assert operations[3]["params"]["token"] == updated


@pytest.mark.asyncio
async def test_opentdb_smaller_batch_and_rate_code(cache):
    http = AsyncMock()
    http.get.side_effect = [
        {"response_code": 0, "token": "b" * 64}, {"response_code": 1},
        {"response_code": 0, "results": [fixture_question()]}, {"response_code": 5},
    ]
    adapter = OpenTrivia(http, cache)
    assert await adapter.fetch("science", "hard", Filter())
    assert http.get.call_args.kwargs["params"]["amount"] == 1
    with pytest.raises(ProviderError, match="rate limit"):
        await adapter.fetch("", "", Filter())
    assert cache.delay("opentdb") >= 9
    assert http.get.await_count == 4


def test_cache_pacing_survives_connections_and_content_dedupes_across_providers(cache, tmp_path):
    cache.put([Content("trivia", "a", "A question?"), Content("trivia", "b", "A QUESTION!")])
    assert cache.take("a", "trivia")
    assert cache.reserve("opentdb", 100, 5.2) == 0
    second = Cache(tmp_path / "test.sqlite")
    try:
        assert second.reserve("opentdb", 103, 5.2) == pytest.approx(2.2)
        assert second.take("b", "trivia") is None
        assert second.reserve("opentdb", 106, 5.2) == 0
    finally:
        second.close()


class Response:
    def __init__(self, status, value=(), headers=None):
        self.status, self.headers = status, headers or {}
        self.content = self
        self.raw = json.dumps(value).encode()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def iter_chunked(self, _):
        yield self.raw


class Session:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = 0

    def get(self, *args, **kwargs):
        self.calls += 1
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.mark.asyncio
async def test_http_retries_transient_failures_with_backoff(cache, monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("gramharbor.providers.base.asyncio.sleep", sleep)
    session = Session([aiohttp.ClientConnectionError(), Response(503), Response(200, [1, 2])])
    assert await HTTP(session, cache).get("test", "https://example.org", interval=0) == [1, 2]
    pauses = [call.args[0] for call in sleep.call_args_list]
    assert session.calls == 3 and len(pauses) == 2 and pauses[1] > pauses[0]


@pytest.mark.asyncio
async def test_retry_after_avoids_requests_until_allowed(cache):
    session = Session([Response(429, headers={"Retry-After": "120"})])
    with pytest.raises(ProviderError, match="cooling down"):
        await HTTP(session, cache).get("test", "https://example.org", interval=0)
    assert session.calls == 1 and cache.delay("test") > 110


@pytest.mark.asyncio
async def test_pacing_includes_connection_and_response_time(cache, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("gramharbor.providers.base.time.time", lambda: clock[0])

    class SlowResponse(Response):
        async def __aexit__(self, *_):
            clock[0] += 2

    assert await HTTP(Session([SlowResponse(200, [1])]), cache).get(
        "opentdb", "https://example.org", interval=5.2
    ) == [1]
    assert cache.reserve("opentdb", 105.2, 5.2) == pytest.approx(2)


@pytest.mark.asyncio
async def test_joke_filters_use_safe_mode_and_reject_payload_flags():
    base = {"safe": True, "lang": "en", "flags": dict.fromkeys(FLAGS, False),
            "category": "Programming", "type": "twopart", "setup": "The setup", "delivery": "The answer"}
    http = AsyncMock()
    http.get.return_value = {"error": False, "jokes": [
        base, base | {"safe": False},
        base | {"flags": base["flags"] | {"explicit": True}},
        base | {"setup": "An offensive sample"},
        base | {"setup": "https://example.org"},
    ]}
    result = await jokes(http, "programming", Filter(["offensive sample"]))
    assert len(result) == 1 and not result[0].cacheable and result[0].credit == "JokeAPI"
    params = http.get.call_args.kwargs["params"]
    assert "safe-mode" in params and set(params["blacklistFlags"].split(",")) == FLAGS


@pytest.mark.asyncio
async def test_licensed_definitions_and_unlicensed_entries():
    data = {"meanings": [{"partOfSpeech": "noun", "definitions": [
        {"definition": "A &amp; B", "synonyms": ["similar"], "antonyms": ["opposite"]},
        {"definition": "<b>Blocked</b>"},
    ]}]}
    http = AsyncMock()
    http.get.return_value = [data | {"license": {"url": 42}}, None]
    ephemeral = await dictionary(http, "term", Filter())
    assert not ephemeral.get("cacheable") and ephemeral["definitions"] == [["noun", "A & B"]]
    http.get.return_value = [data | {
        "license": {"url": "https://creativecommons.org/licenses/by-sa/3.0/"},
        "sourceUrls": ["https://[illegal", "https://en.wiktionary.org/wiki/term"],
    }]
    persistent = await dictionary(http, "term", Filter())
    assert persistent["cacheable"] and persistent["sources"] == ["https://en.wiktionary.org/wiki/term"]
    assert persistent["synonym"] == ["similar"] and persistent["antonym"] == ["opposite"]


def test_scowl_intersection_ranks_lengths_and_filter():
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("en_US-large.dic", "7\nbeacon/AB\nlantern/S\nBadname\nmini\nplaceholder\nblocked\nquartz\n")
    rows = ["beacon 99", "missing 97", "lantern 90", "blocked 87", "quartz 85"]
    corpus = "\n".join(rows + ["outside 4"] * 22000 + ["placeholder 3", "mini 2"]).encode()
    results = ranked_words(archive.getvalue(), corpus, Filter(["blocked"]))
    assert {item.text: item.difficulty for item in results} == {
        "beacon": "easy", "lantern": "medium", "quartz": "easy", "placeholder": "hard",
    }


@pytest.mark.asyncio
async def test_random_words_obey_provider_difficulty_batch_limit():
    http = AsyncMock()
    http.get.return_value = ["beacon", "blocked", "no", "verylongindeed", 42]
    rows = await random_words(http, "medium", Filter(["blocked"]))
    assert [item.text for item in rows] == ["beacon"]
    assert http.get.call_args.kwargs["params"] == {"number": 5, "diff": 3}


@pytest.mark.asyncio
async def test_offline_fallback_caches_and_optional_trivia_opt_in(tmp_path):
    local = str(tmp_path)
    config = Config({"STATE_DIR": local, "CONTENT_OFFLINE": "true",
                     "CONTENT_PROVIDERS": "scowl,opentdb,thetriviaapi,offline_jokes,worldbank,dictionary"})
    manager = Manager(config, None)
    try:
        assert "thetriviaapi" not in manager.allowed("trivia")
        manager.cache.put([
            Content("word", "scowl", "beacon", difficulty="medium"),
            Content("word", "scowl", "lantern", difficulty="medium"),
            Content("joke", "offline_jokes", "Offline joke", category="programming"),
            Content("fact", "worldbank", "Offline fact"),
            Content("trivia", "opentdb", "Cached?", ("Yes", "No", "A", "B"), "science", "hard"),
        ])
        assert (await manager.pick("word", difficulty="medium")).text in {"beacon", "lantern"}
    finally:
        manager.cache.close()
    reopened = Manager(Config(config.values | {"CONTENT_THE_TRIVIA_NONCOMMERCIAL": "true",
                                               "CONTENT_TRIVIA_PROVIDERS": "thetriviaapi,opentdb"}), None)
    try:
        assert reopened.allowed("trivia") == ("thetriviaapi", "opentdb")
        assert await reopened.pick("word", difficulty="medium")
        assert await reopened.pick("word", difficulty="medium") is None
        assert (await reopened.pick("joke", "programming")).source == "offline_jokes"
        assert (await reopened.pick("fact")).source == "worldbank"
        puzzle = await game_content(reopened, "trivia", "science hard")
        game = new_game("trivia", -3, 1, 2, 55, puzzle)
        game["status"] = "active"
        assert "Cached?" in render(game, Presentation()).plain
        assert "Answer" not in render(game, Presentation()).plain
        play(game, 1, str(game["options"].index("Yes") + 1))
        assert game["winner"] == 1
    finally:
        reopened.cache.close()


def test_legacy_trivia_and_explicit_text_number_are_preserved():
    legacy = {"kind": "trivia", "status": "active", "players": [1, 2], "turn": 0,
              "question": "Number?", "answer": ["eight", "8"], "guesses": 0}
    play(legacy, 1, "8")
    assert legacy["winner"] == 1
    puzzle = {"prompt": "Number?", "choices": ("3", "6", "4", "9"), "credit": "", "difficulty": "easy"}
    game = new_game("trivia", -3, 1, 2, 55, puzzle)
    game["status"] = "active"
    play(game, 1, "text 3")
    assert game["winner"] == 1


def test_queries_and_plain_text_cleanup():
    assert filters("gaming") == ("gaming", "")
    with pytest.raises(ValueError):
        filters("gaming science")
    with pytest.raises(ValueError):
        word_query("a/b")
    assert clean("A\u2060 &amp; B") == "A & B"
    assert not clean("&lt;i&gt;unsafe&lt;/i&gt;")


@pytest.mark.asyncio
async def test_transient_provider_failure_uses_next_content_source(tmp_path):
    manager = Manager(Config({"STATE_DIR": str(tmp_path)}), None)
    try:
        manager.cache.put([Content("joke", "offline_jokes", "Offline joke", category="programming")])
        manager.refill = AsyncMock(side_effect=ProviderError("Connection failed or timed out."))
        item = await manager.pick("joke", "programming")
        assert item.source == "offline_jokes"
        manager.refill.assert_awaited_once_with("jokeapi", "programming", "")
        assert manager.last["jokeapi"] == "Connection failed or timed out."
    finally:
        manager.cache.close()


@pytest.mark.asyncio
async def test_content_is_fetched_only_for_valid_multiplayer_invites(tmp_path):
    db = Database(tmp_path / "games.sqlite")
    try:
        app = App(Config({}), db, None, 1)
        puzzle = AsyncMock(return_value={"prompt": "Choose one?", "choices": ("A", "B", "C", "D"),
                                        "credit": "Fixture", "difficulty": "hard", "category": "science"})
        install_games(app, puzzle)
        guest = User(id=2, first_name="Guest")
        reply = SimpleNamespace(fwd_from=None, via_bot_id=None, sender_id=2,
                                get_sender=AsyncMock(return_value=guest))
        event = SimpleNamespace(raw_text=".trivia science hard", out=False, sender_id=2,
                                is_private=True, is_group=False, fwd_from=None, via_bot_id=None,
                                id=7, chat_id=2, is_reply=True, reply=AsyncMock(),
                                get_reply_message=AsyncMock(return_value=reply))
        await app.route(event)
        puzzle.assert_not_awaited()
        event.out, event.sender_id = True, 1
        await app.route(event)
        puzzle.assert_awaited_once_with("trivia", "science hard")
        game = db.get(f"game.{db.get('game.chat.2')[0]}")
        assert game["status"] == "invited" and game["answer"] == ["A"]
        assert "Choose one?" not in event.reply.await_args.args[0]
    finally:
        db.connection.close()

def test_recycle_oldest_only_after_cooldown(cache, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("gramharbor.providers.cache.time.time", lambda: clock[0])
    cache.put([Content("word", "scowl", "beacon"), Content("word", "scowl", "lantern")])
    first = cache.take("scowl", "word")
    clock[0] = 110
    second = cache.take("scowl", "word")
    assert first != second
    assert cache.remaining("scowl", "word") == 0
    assert cache.take("scowl", "word", repeat_after=20) is None
    clock[0] = 130
    assert cache.take("scowl", "word", repeat_after=20) == first


def test_content_cache_v1_migrates_seen_rows(tmp_path):
    path = tmp_path / "old.sqlite"
    fixture = Content("word", "scowl", "beacon")
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE content_seen (kind TEXT, fingerprint TEXT, "
                      "PRIMARY KEY(kind, fingerprint)); PRAGMA user_version=1;")
    with old:
        old.execute("INSERT INTO content_seen VALUES (?,?)", (fixture.kind, fixture.fingerprint))
    old.close()
    store = Cache(path)
    try:
        store.put([fixture])
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert store.take("scowl", "word") is None
        assert store.take("scowl", "word", repeat_after=3600) is None
    finally:
        store.close()


def test_wordnet_labels_cached_words(cache):
    from gramharbor.providers.words import wordnet_categories

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zipped:
        zipped.writestr("wordnet/data.noun",
                         "00000001 05 n 01 sparrow 0 000 | bird\n"
                         "00000002 13 n 01 apple 0 000 | fruit\n")
    labels = wordnet_categories(data.getvalue())
    cache.put([Content("word", "scowl", "sparrow", difficulty="medium"),
               Content("word", "scowl", "apple", difficulty="medium")])
    cache.label_words(labels)
    assert cache.remaining("scowl", "word", "animals", "medium") == 1
    assert cache.take("scowl", "word", "food").text == "apple"


@pytest.mark.asyncio
async def test_prefetch_preserves_unseen_questions(tmp_path):
    manager = Manager(Config({"STATE_DIR": str(tmp_path)}), None)
    try:
        manager.opentdb.fetch = AsyncMock(return_value=[
            Content("trivia", "opentdb", "Question?", ("A", "B", "C", "D")),
        ])
        await manager.prefetch_once()
        assert manager.cache.remaining("opentdb", "trivia") == 1
        manager.opentdb.fetch.assert_awaited_once()
    finally:
        manager.cache.close()
