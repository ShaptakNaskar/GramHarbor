import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gramharbor.config import Config, UserError
from gramharbor.core import App
from gramharbor.db import Database
from gramharbor.transfer import Transfer, split_file, upload_chunks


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

    db.connection.close()
    db = app.db = Database(tmp_path / "state.sqlite")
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


@pytest.mark.asyncio
async def test_bounded_chunks(tmp_path):
    source = tmp_path / "payload"
    source.write_bytes(b"x" * (3 * 512 * 1024 + 7))
    active = peak = 0
    chunks = {}

    async def telegram(_, request):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0)
        chunks[request.file_part] = request.bytes
        active -= 1
        return True

    sent = []
    handle = await upload_chunks(SimpleNamespace(telegram=telegram, client=None), source,
                                 source.stat().st_size, 2, lambda value, _: sent.append(value))
    assert peak == 2 and handle.parts == 4
    assert b"".join(chunks[i] for i in range(4)) == source.read_bytes()
    assert sent == sorted(sent) and sent[-1] == source.stat().st_size

@pytest.mark.asyncio
async def test_explicit_resend_after_empty_history(tmp_path):
    from gramharbor.downloads import Downloads
    from gramharbor.transfer import identity

    async def empty_history(*args, **kwargs):
        for message in []:
            yield message

    path = tmp_path / "document"
    path.write_bytes(b"saved")
    db = Database(tmp_path / "state.sqlite")
    client = SimpleNamespace(iter_messages=empty_history, send_file=AsyncMock(
        return_value=SimpleNamespace(id=7, document=SimpleNamespace(id=8, size=5))))
    app = App(Config({}), db, client, 1)
    app.reply = AsyncMock()
    transfer = Transfer(app)
    parts = [{"path": str(path), "state": "sending", "stamp": identity(path)}]
    key = db.create("upload", destination="saved", parts=parts)["id"]
    with pytest.raises(UserError, match="duplicate"):
        await transfer.deliver_telegram(key, "me", parts)
    client.send_file.assert_not_called()
    db.update(key, "failed")
    await Downloads(app, None).control(None, key + " --resend-unconfirmed", "retry")
    await transfer.deliver_telegram(key, "me", db.task(key)["data"]["parts"])
    client.send_file.assert_awaited_once()
    assert db.task(key)["data"]["parts"][0]["message"] == 7
    db.connection.close()
