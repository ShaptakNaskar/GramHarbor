from types import SimpleNamespace

import pytest

from gramharbor.config import Config, UserError
from gramharbor.core import Registry, arguments, owner_message, parse
from gramharbor.db import Database


def test_registry_and_parsing():
    registry = Registry()
    registry.add("help", "core", "", "Help", None, ("h",))
    assert registry.index["h"] is registry.index["help"]
    assert parse("!HeLp task", "!") == ("help", "task")
    assert parse(".help", "!") is None
    assert arguments('"my file" --keep') == ["my file", "--keep"]
    with pytest.raises(UserError):
        arguments('"unclosed')


def test_owner_requires_authored_outgoing_message():
    event = SimpleNamespace(out=True, sender_id=1, chat_id=2, fwd_from=None, via_bot_id=None)
    assert owner_message(event, 1, {2})
    assert not owner_message(event, 1, set())
    event.fwd_from = object()
    assert not owner_message(event, 1, {2})
    event.fwd_from = None
    event.out = False
    assert not owner_message(event, 1, {2})


def test_persistence_and_deduplication(tmp_path):
    file = tmp_path / "test.sqlite"
    db = Database(file)
    task = db.create("download", retain=False)
    db.update(task["id"], "downloading", engine="aria")
    assert db.claim(1, 7)
    assert not db.claim(1, 7)
    db.set("brand.name", "Harbor _ *")
    db.connection.close()
    db = Database(file)
    data = db.tasks(active=True)[0]["data"]
    assert data["retain"] is False and data["engine"] == "aria"
    assert data["stage_seconds"]["queued"] >= 0
    assert db.get("brand.name") == "Harbor _ *"
    db.update(task["id"], "completed")
    assert db.tasks(active=True) == []
    db.connection.close()


def test_config_validates_bounds():
    with pytest.raises(UserError):
        Config({"CONCURRENCY": "-1"}).integer("CONCURRENCY", 2, 1, 8)
