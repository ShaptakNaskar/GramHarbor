from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gramharbor.config import Config, UserError
from gramharbor.core import App
from gramharbor.db import Database
from gramharbor.games import commitment, install, new_game, play, render, scoped
from gramharbor.ui import Presentation


def active(kind):
    puzzle = {"word": "abba", "difficulty": "medium", "credit": "Test fixture"} if kind == "hangman" else None
    game = new_game(kind, -100, 1, 2, 999, puzzle)
    game["status"] = "active"
    return game


@pytest.mark.parametrize("kind,moves", [
    ("ttt", "1 4 2 5 3"), ("connect4", "1 2 1 2 1 2 1"),
    ("connect4", "1 1 2 2 3 3 4"),
])
def test_board_win(kind, moves):
    game = active(kind)
    for index, position in enumerate(moves.split()):
        play(game, index % 2 + 1, position)
    assert game["winner"] == 1 and game["status"] == "done"
    assert "First player wins" in render(game, Presentation()).plain


def test_player_permission_and_turn():
    game = active("ttt")
    assert not scoped(game, SimpleNamespace(chat_id=-101, sender_id=2))
    assert not scoped(game, SimpleNamespace(chat_id=-100, sender_id=3))
    assert scoped(game, SimpleNamespace(chat_id=-100, sender_id=2))
    with pytest.raises(UserError):
        play(game, 2, "1")
    with pytest.raises(UserError):
        play(game, 3, "1")
    assert game["board"] == "." * 9


def test_rps_requires_two_commitments():
    game = active("rps")
    salt1, salt2 = "abcdefghijklmnop", "0123456789012345"
    play(game, 1, "commit " + commitment(game["id"], "rock", salt1))
    with pytest.raises(UserError):
        play(game, 1, "reveal rock " + salt1)
    play(game, 2, "commit " + commitment(game["id"], "scissors", salt2))
    with pytest.raises(UserError):
        play(game, 1, "reveal paper " + salt1)
    play(game, 1, "reveal rock " + salt1)
    play(game, 2, "reveal scissors " + salt2)
    assert game["winner"] == 1


def test_guessing_games():
    game = active("hangman")
    game["answer"] = "abba"
    play(game, 1, "a")
    with pytest.raises(UserError):
        play(game, 2, "a")
    play(game, 2, "b")
    assert game["winner"] == 2
    game = active("numberguess")
    game["answer"] = 15
    assert play(game, 1, "12") == "Higher."
    assert game["low"] == 13
    play(game, 2, "15")
    assert game["winner"] == 2

def test_simple_rps_only_guest_can_play_after_host_commit():
    game = active("rps")
    with pytest.raises(UserError):
        play(game, 2, "scissors")
    salt = "abcdefghijklmnop"
    game.update(owner_choice="rock", owner_salt=salt)
    game["commits"]["1"] = commitment(game["id"], "rock", salt)
    with pytest.raises(UserError):
        play(game, 1, "paper")
    play(game, 2, "scissors")
    assert game["winner"] == 1
    assert salt in render(game, Presentation()).plain


@pytest.mark.asyncio
async def test_rps_retries_the_same_public_commitment_after_send_failure(tmp_path):
    db = Database(tmp_path / "games.sqlite")
    try:
        send = AsyncMock(side_effect=[OSError("interrupted"), None])
        app = App(Config({}), db, SimpleNamespace(send_message=send), 1)
        install(app)
        game = active("rps")
        key = "game." + game["id"]
        db.set(key, game)
        event = SimpleNamespace(chat_id=1, reply=AsyncMock())
        command = app.registry.commands["rpspick"].handler
        with pytest.raises(OSError):
            await command(event, game["id"] + " rock")
        pending = db.get(key)
        assert pending["rps_pending"]
        with pytest.raises(UserError):
            play(pending, 2, "scissors")
        with pytest.raises(UserError):
            await command(event, game["id"] + " paper")
        await command(event, game["id"] + " rock")
        locked = db.get(key)
        assert not locked["rps_pending"] and locked["commits"] == pending["commits"]
        assert send.await_args_list[0].args == send.await_args_list[1].args
        assert pending["owner_salt"] not in send.await_args.args[1]
    finally:
        db.connection.close()
