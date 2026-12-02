import asyncio
import hashlib
import io
import json
import os
import zipfile
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gramharbor.config import Config, UserError
from gramharbor.core import App
from gramharbor.db import Database
from gramharbor.downloads import held, reservation, space
from gramharbor.transfer import Transfer
from gramharbor.volumes import VolumeReader, plan_volumes


@pytest.mark.parametrize("count", [1, 3])
def test_recreate_volume_from_checkpoint(tmp_path, count):
    paths = []
    for index in range(count):
        path = tmp_path / str(index)
        path.write_bytes(os.urandom(8193))
        paths.append(path)
    parts, digest = plan_volumes(paths, tmp_path, "upload", 3071)
    original = sorted(tmp_path.iterdir())
    result = bytearray()
    for part in json.loads(json.dumps(parts)):
        with closing(VolumeReader(part, paths)) as interrupted:
            interrupted.read(101)
        with closing(VolumeReader(part, paths)) as reader:
            while block := reader.read(137):
                result.extend(block)
            reader.verify()
    assert sorted(tmp_path.iterdir()) == original
    assert hashlib.sha256(result).hexdigest() == digest
    if count == 1:
        assert result == paths[0].read_bytes()
    else:
        with zipfile.ZipFile(io.BytesIO(result)) as archive:
            assert archive.testzip() is None
            for path in paths:
                assert archive.read(path.name) == path.read_bytes()
    paths[0].write_bytes(b"x" * 8193)
    with closing(VolumeReader(parts[0], paths)) as reader:
        while reader.read(200):
            pass
        with pytest.raises(UserError, match="checksum"):
            reader.verify()


def test_cancel_releases_shared_claim(tmp_path, monkeypatch):
    app = SimpleNamespace(config=Config({}), db={})
    monkeypatch.setattr("gramharbor.downloads.shutil.disk_usage",
                        lambda _: SimpleNamespace(free=1024**3 + 4096))
    with pytest.raises(asyncio.CancelledError):
        with reservation(app, tmp_path, 3072):
            with pytest.raises(UserError, match="space"):
                space(app, tmp_path.parent, 1025)
            raise asyncio.CancelledError
    assert held(app, tmp_path) == 0


@pytest.mark.asyncio
async def test_restart_upload_skips_accepted_volume(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(os.urandom(2**20 + 17))
    db_path = tmp_path / "tasks.sqlite"
    config = Config({"SPLIT_SIZE_MB": "1", "TEMP_ROOT": str(tmp_path / "temp")})
    db = Database(db_path)
    names = []
    async def upload(reader, *, file_size, file_name, progress_callback):
        if names and len(names) == 1:
            names.append("interrupted")
            raise asyncio.CancelledError()
        payload = reader.read(file_size)
        names.append(file_name)
        return SimpleNamespace(size=len(payload), id=7)
    async def send(entity, handle, **kwargs):
        return SimpleNamespace(document=handle, id=7)
    client = SimpleNamespace(upload_file=upload, send_file=AsyncMock(side_effect=send))
    task_id = db.create("upload", destination="saved", retain=True)["id"]
    with pytest.raises(asyncio.CancelledError):
        await Transfer(App(config, db, client, 1)).finish(task_id, [source])
    db.connection.close()
    db = Database(db_path)
    await Transfer(App(config, db, client, 1)).finish(task_id, [])
    assert names == ["source.part0001", "interrupted", "source.part0002"]
    assert db.task(task_id)["status"] == "completed"
    assert source.exists() and not (tmp_path / "temp").exists()
    db.connection.close()
@pytest.mark.asyncio
async def test_task_cleanup_review(tmp_path):
    from gramharbor import files

    db = Database(tmp_path / "tasks.sqlite")
    app = App(Config({"TEMP_ROOT": str(tmp_path / "temp")}), db, None, 1)
    app.downloads = SimpleNamespace(mounts={})
    app.transfer = Transfer(app)
    app.reply = AsyncMock()
    files.install(app)
    handler = app.registry.commands["cleanup"].handler
    key = db.create("upload", staging_started=True)["id"]
    directory = app.transfer.staging(key)
    directory.mkdir(parents=True)
    abandoned = directory / (key + ".zip")
    abandoned.write_bytes(b"scratch")
    unknown = directory / "manual"
    unknown.write_bytes(b"keep")
    db.update(key, "failed")
    await handler(None, "--dry-run " + key)
    token = db.get("cleanup.review")["token"]
    db.update(key, "queued")
    with pytest.raises(UserError, match="changed"):
        await handler(None, "--confirm " + token)
    db.update(key, "cancelled")
    await handler(None, "--dry-run " + key)
    await handler(None, "--confirm " + db.get("cleanup.review")["token"])
    assert unknown.exists() and not abandoned.exists()
    db.connection.close()


@pytest.mark.skipif(not os.getenv("HATCHZIP_TEST_BIN"), reason="optional HatchZip integration")
@pytest.mark.asyncio
async def test_inplace_confirmation(tmp_path):
    from gramharbor import files

    root = tmp_path / "approved"
    root.mkdir()
    private = tmp_path / "state"
    private.mkdir()
    db = Database(private / "tasks.sqlite")
    app = App(Config({"STATE_DIR": str(private), "FILE_ROOTS": str(root),
                      "TEMP_ROOT": str(tmp_path / "stage"),
                      "HATCHZIP_BIN": os.environ["HATCHZIP_TEST_BIN"]}), db, None, 1)
    app.transfer = Transfer(app)
    app.downloads = SimpleNamespace(mounts={})
    app.reply = AsyncMock()
    files.install(app)
    source = root / "sample.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("entry", b"example")
    handler = app.registry.commands["unzip"].handler
    await handler(None, "--in-place sample.zip output")
    assert source.exists()
    with pytest.raises(UserError, match="review"):
        await handler(None, "--in-place sample.zip output --confirm wrong")
    token = db.get("unzip.review")["token"]
    await handler(None, "--in-place sample.zip output --confirm " + token)
    assert not source.exists() and (root / "output/entry").read_bytes() == b"example"
    db.connection.close()
