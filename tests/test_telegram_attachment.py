from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gramharbor.config import Config
from gramharbor.core import App
from gramharbor.db import Database
from gramharbor.transfer import Transfer


@pytest.mark.asyncio
async def test_attachment_download_passes_file_object_for_exact_staging_path(tmp_path):
    payload = b"fixture"
    item = SimpleNamespace(file=SimpleNamespace(name="photo.png", size=len(payload)))

    async def media(_message, file):
        file.write(payload)
        return file

    config = Config({"STATE_DIR": str(tmp_path), "MIN_FREE_MIB": "64"})
    db = Database(tmp_path / "attachments.sqlite")
    app = App(config, db, SimpleNamespace(get_messages=AsyncMock(return_value=item),
                                          download_media=media), 1)
    app.transfer = Transfer(app)
    item = db.create("tgdl", attachment=[1, 1], retain=True, local_only=True)
    await app.transfer.tgdl(item["id"])
    result = db.task(item["id"])
    assert result["status"] == "completed"
    assert Path(result["data"]["files"][0]).read_bytes() == payload
    db.connection.close()
