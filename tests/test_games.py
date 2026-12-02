from types import SimpleNamespace

import pytest

from gramharbor.config import UserError
from gramharbor.games import commitment, new_game, play, render, scoped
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
