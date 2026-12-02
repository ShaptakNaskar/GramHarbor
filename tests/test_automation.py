from types import SimpleNamespace

import pytest
from telethon.tl.types import User

from gramharbor.automation import duration, eligible_afk
from gramharbor.config import UserError
from gramharbor.fun import calculate


def test_safe_calculator_and_duration():
    assert duration("2h") == 7200
    assert calculate("3*(2+4)**2") == 108
    for value in ("(1).__class__", "2**2000000", "1/0", "__import__('os')"):
        with pytest.raises(UserError):
            calculate(value)


def test_afk_sender_guards():
    event = SimpleNamespace(chat_id=-1001, out=False, fwd_from=None, via_bot_id=None,
                            is_private=False, is_group=True, mentioned=True)
    sender = User(id=3)
    assert not eligible_afk(event, sender, 1, set(), set(), set())
    assert eligible_afk(event, sender, 1, {-1001}, set(), set())
    assert not eligible_afk(event, sender, 1, {-1001}, {3}, set())
    assert not eligible_afk(event, User(id=3, bot=True), 1, {-1001}, set(), set())
    event.via_bot_id = 7
    assert not eligible_afk(event, sender, 1, {-1001}, set(), set())
