from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gramharbor.config import Config
from gramharbor.core import App, GENERATED
from gramharbor.db import Database


def message(text, *, sender=1, chat=1, out=True, private=True, number=1):
    return SimpleNamespace(raw_text=text, out=out, sender_id=sender, chat_id=chat,
                           fwd_from=None, via_bot_id=None, is_private=private, is_group=not private,
                           id=number, reply=AsyncMock())


@pytest.mark.asyncio
async def test_router_blocks_generated_replays_and_cross_permission(tmp_path):
    db = Database(tmp_path / "db.sqlite")
    app = App(Config({}), db, None, 1)
    admin, game = AsyncMock(), AsyncMock()
    app.registry.add("admin", "core", "", "", admin)
    app.registry.add("play", "games", "", "", game, permission="player")
    await app.route(message(GENERATED + ".admin"))
    await app.route(message(".admin", sender=2, out=False))
    await app.route(message(".admin", chat=2))
    silent = message(".play", sender=2, chat=-99, out=False, private=False)
    await app.route(silent)
    assert not admin.called and not game.called
    owner = message(".admin", number=7)
    await app.route(owner)
    await app.route(owner)
    assert admin.await_count == 1
    await app.route(message(".play", sender=2, out=False, chat=2, number=8))
    assert game.await_count == 1
    db.connection.close()
