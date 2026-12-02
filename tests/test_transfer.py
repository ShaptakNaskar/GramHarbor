from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gramharbor.config import Config, UserError
from gramharbor.core import App
from gramharbor.db import Database
from gramharbor.transfer import Transfer, split_file


def test_split_reassembles(tmp_path):
    source = tmp_path / "original"
    source.write_bytes(bytes(range(32)))
    parts, digest = split_file(source, tmp_path, 5)
    assert b"".join(path.read_bytes() for path in parts) == source.read_bytes()
    assert len(parts) == 7 and len(digest) == 64


@pytest.mark.asyncio
async def test_cleanup_requires_success_and_preserves_user_files(tmp_path):
    task_root = tmp_path / "job"
    task_root.mkdir()
    source = task_root / "owned"
    user_file = tmp_path / "manual"
    user_file.write_bytes(b"manual")
    source.write_bytes(b"owned")
    db = Database(tmp_path / "state.sqlite")
    client = SimpleNamespace(send_file=AsyncMock(side_effect=OSError))
    app = App(Config({}), db, client, 1)
    transfer = Transfer(app)
    task = db.create("download", destination="saved", retain=False)
    with pytest.raises(OSError):
        await transfer.finish(task["id"], [source], task_root)
    assert source.exists()
    assert user_file.exists()
    assert not db.task(task["id"])["data"].get("receipt")
    client.send_file = AsyncMock(return_value=SimpleNamespace(
        id=3, document=SimpleNamespace(id=99, size=5)))

    async def messages(*_args, **_kwargs):
        yield SimpleNamespace(out=True, raw_text=f"GramHarbor {task['id']} 1/1", id=3,
                              document=SimpleNamespace(id=99, size=5))

    client.iter_messages = messages
    await transfer.finish(task["id"], [source], task_root)
    assert not source.exists()
    assert user_file.read_bytes() == b"manual"
    assert not client.send_file.called
    assert db.task(task["id"])["status"] == "completed"
    db.connection.close()


def test_invalid_destination():
    with pytest.raises(UserError):
        Transfer(SimpleNamespace(config=Config({}))).destination("arbitrary-chat")
