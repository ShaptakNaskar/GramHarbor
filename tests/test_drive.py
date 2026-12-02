import json
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gramharbor.config import Config, UserError
from gramharbor.core import App
from gramharbor.db import Database
from gramharbor.drive import Drive, drive_link, md5, remote_path
from gramharbor.process import ExternalError, RetryLater, diagnostic, run_tool


def test_drive_input_boundaries():
    assert drive_link("https://drive.google.com/drive/folders/abcABC12345") == ("abcABC12345", True)
    for value in ("../private", "other:folder", "/absolute"):
        with pytest.raises(UserError):
            remote_path(value)
    with pytest.raises(UserError):
        drive_link("https://drive.google.com.evil/file/d/abcABC12345")


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "state.sqlite")
    yield database
    database.connection.close()


def make_drive(tmp_path, db, **values):
    return Drive(SimpleNamespace(config=Config({"STATE_DIR": str(tmp_path),
                                                "DRIVE_REMOTE": "example", **values}), db=db))


@pytest.mark.asyncio
async def test_upload_verification(tmp_path, db):
    source = tmp_path / "item"
    source.write_bytes(b"test data")
    key = db.create("upload")["id"]
    drive = make_drive(tmp_path, db)
    drive.copy = AsyncMock()
    drive.listing = AsyncMock(return_value={"Size": 9, "ID": "abc", "Hashes": {"md5": md5(source)}})
    assert "1 MD5" in await drive.upload(key, [source], tmp_path)
    assert drive.copy.call_args.args[-1] == f"example:GramHarbor/{key}/item"
    drive.listing.return_value = {"Size": 3, "ID": "abc"}
    with pytest.raises(UserError, match="size"):
        await drive.upload(key, [source], tmp_path)


def test_drive_defaults_and_invalid_chunk(tmp_path, db):
    drive = make_drive(tmp_path, db)
    flags = drive.flags()
    assert flags[flags.index("--drive-chunk-size") + 1] == "128M"
    assert flags[flags.index("--tpslimit") + 1] == "2"
    assert flags[flags.index("--retries") + 1] == "1"
    assert flags[flags.index("--drive-upload-cutoff") + 1] == "1000T"
    drive.app.config.values["DRIVE_UPLOAD_CUTOFF"] = "8M"
    flags = drive.flags()
    assert flags[flags.index("--drive-upload-cutoff") + 1] == "8M"
    drive.app.config.values["DRIVE_UPLOAD_CUTOFF"] = "--invalid"
    with pytest.raises(UserError, match="UPLOAD_CUTOFF"):
        drive.flags()
    drive.app.config.values["DRIVE_UPLOAD_CUTOFF"] = "1000T"
    drive.app.config.values["DRIVE_CHUNK_MIB"] = "100"
    with pytest.raises(UserError, match="power of two"):
        drive.flags()


@pytest.mark.asyncio
async def test_drive_global_cooldown_and_safe_diagnostics(tmp_path, db, monkeypatch):
    from gramharbor import drive as module

    drive = make_drive(tmp_path, db)
    drive.binary = "rclone"
    drive.config.touch(mode=0o600)
    failure = AsyncMock(side_effect=ExternalError("rate_limit", 1))
    monkeypatch.setattr(module, "run_tool", failure)
    with pytest.raises(ExternalError, match="429"):
        await drive.call("about")
    assert db.get("drive.cooldown_until") > time.time()
    assert db.get("drive.rate_failures") == 1
    other = make_drive(tmp_path, db)
    other.binary = "rclone"
    with pytest.raises(RetryLater):
        await other.call("about")
    failure.assert_awaited_once()


@pytest.mark.asyncio
async def test_upload_retry_reconciles_and_preserves_source(tmp_path, db):
    source = tmp_path / "item"
    source.write_bytes(b"test data")
    key = db.create("upload", destination="drive")["id"]
    drive = make_drive(tmp_path, db)
    drive.copy = AsyncMock(side_effect=ExternalError("rate_limit", 1))
    with pytest.raises(RetryLater) as caught:
        await drive.upload(key, [source], tmp_path)
    assert caught.value.retry_at > time.time()
    assert db.task(key)["data"]["drive_failures"] == 1
    assert source.exists()
    drive.copy.reset_mock(side_effect=True)
    drive.listing = AsyncMock(return_value={"Size": 9, "ID": "abc", "Hashes": {"MD5": md5(source)}})
    assert "1 MD5" in await drive.upload(key, [source], tmp_path)
    drive.copy.assert_not_awaited()
    assert db.task(key)["data"]["drive_failures"] == 0


@pytest.mark.asyncio
async def test_retry_missing_remote_and_bounded_attempts(tmp_path, db):
    source = tmp_path / "item"
    source.write_bytes(b"test")
    key = db.create("upload", drive_attempted=True)["id"]
    drive = make_drive(tmp_path, db, DRIVE_RETRY_LIMIT="1")
    drive.listing = AsyncMock(side_effect=ExternalError("missing", 3))
    drive.copy = AsyncMock(side_effect=ExternalError("transient", 1))
    with pytest.raises(RetryLater):
        await drive.upload(key, [source], tmp_path)
    with pytest.raises(ExternalError, match="Temporary"):
        await drive.upload(key, [source], tmp_path)
    assert drive.copy.await_count == 2
    assert source.exists()


@pytest.mark.asyncio
async def test_reconciliation_rejects_unknown_hash(tmp_path, db):
    source = tmp_path / "item"
    source.write_bytes(b"test")
    key = db.create("upload", drive_attempted=True)["id"]
    drive = make_drive(tmp_path, db)
    drive.listing = AsyncMock(return_value={"ID": "abc", "Size": 4})
    drive.copy = AsyncMock()
    with pytest.raises(UserError, match="no MD5"):
        await drive.upload(key, [source], tmp_path)
    drive.copy.assert_not_awaited()


def test_telemetry_ignores_bytes_from_failed_attempts(tmp_path, db):
    drive = make_drive(tmp_path, db)
    key = db.create("upload")["id"]
    callback = drive.telemetry(key, complete=100, file_size=200, aggregate=300)
    callback(json.dumps({"stats": {"bytes": 999, "totalBytes": 999,
                                   "speed": 15, "transferring": [{"bytes": 50}]}}))
    assert db.task(key)["data"]["metrics"] == {"current": 150, "total": 300, "rate": 15}


@pytest.mark.asyncio
async def test_external_errors_are_sanitized_and_stdout_is_clean(caplog):
    assert diagnostic("googleapi: HTTP response code 429; automated queries") == "rate_limit"
    assert diagnostic("403 storageQuotaExceeded") == "quota"
    assert diagnostic("invalid_grant: secret") == "auth"
    script = "import sys; print('notice token=private', file=sys.stderr); print('{}')"
    assert await run_tool(sys.executable, "-c", script) == "{}"
    script = "import sys; print('HTTP response code 429 token=private', file=sys.stderr); sys.exit(1)"
    with pytest.raises(ExternalError, match="429") as caught:
        await run_tool(sys.executable, "-c", script)
    assert "private" not in str(caught.value) and "private" not in caplog.text
    assert caught.value.exit_code == 1


@pytest.mark.asyncio
async def test_task_cooldown_persists_without_marking_failed(tmp_path, db):
    app = App(Config({"STATE_DIR": str(tmp_path)}), db, None, 1)
    key = db.create("upload", destination="drive", progress_done=True)["id"]
    retry_at = time.time() + 300
    app.workflows["upload"] = AsyncMock(side_effect=RetryLater(retry_at, "Rate limited"))
    await app.work(key)
    task = db.task(key)
    assert task["status"] == "cooldown"
    assert task["data"]["retry_at"] == retry_at
    assert not task["data"]["progress_done"]
    assert task["data"]["active_since"] is None
