from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gramharbor.config import Config, UserError
from gramharbor.drive import Drive, drive_link, md5, remote_path


def test_drive_input_boundaries():
    assert drive_link("https://drive.google.com/drive/folders/abcABC12345") == ("abcABC12345", True)
    for value in ("../private", "other:folder", "/absolute"):
        with pytest.raises(UserError):
            remote_path(value)
    with pytest.raises(UserError):
        drive_link("https://drive.google.com.evil/file/d/abcABC12345")


@pytest.mark.asyncio
async def test_upload_verification(tmp_path):
    source = tmp_path / "item"
    source.write_bytes(b"test data")
    db = SimpleNamespace(update=lambda *_args, **_kwargs: None)
    drive = Drive(SimpleNamespace(config=Config({"STATE_DIR": str(tmp_path),
                                                 "DRIVE_REMOTE": "example"}), db=db))
    drive.copy = AsyncMock()
    drive.listing = AsyncMock(return_value={"Size": 9, "ID": "abc", "Hashes": {"MD5": md5(source)}})
    assert "1 MD5" in await drive.upload("task", [source], tmp_path)
    assert drive.copy.call_args.args[-1] == "example:GramHarbor/task/item"
    drive.listing.return_value = {"Size": 3, "ID": "abc"}
    with pytest.raises(UserError, match="size"):
        await drive.upload("task", [source], tmp_path)
