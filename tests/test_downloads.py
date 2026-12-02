from pathlib import Path

import pytest

from gramharbor.config import UserError
from gramharbor.downloads import owns
from gramharbor.paths import Mount, public_url
from gramharbor.torrent import magnet, torrent


@pytest.mark.asyncio
async def test_source_address_and_magnet():
    for url in ("http://127.0.0.1/x", "http://169.254.169.254/", "http://[::1]/"):
        with pytest.raises(UserError):
            await public_url(url)
    digest, sanitized = await magnet("magnet:?xt=urn:btih:" + "a" * 40 + "&xs=http://127.0.0.1")
    assert digest == "a" * 40 and "127.0.0.1" not in sanitized


@pytest.mark.asyncio
async def test_bencode():
    digest = await torrent(b"d4:infod4:name1:a6:pieces0:ee")
    assert len(digest) == 40
    with pytest.raises(UserError):
        await torrent(b"d4:infod4:name2:..6:pieces0:ee")


def test_mount_and_torrent_ownership(tmp_path):
    mount = Mount(tmp_path, "/downloads")
    root = tmp_path / "id"
    assert mount.to_container(root) == "/downloads/id"
    assert mount.to_host("/downloads/id/f", root) == Path(root / "f")
    with pytest.raises(UserError):
        mount.to_host("/downloads/old/f", root)
    info = {"directory": "/downloads/id/", "tags": "manual, gh-id"}
    assert owns(info, "/downloads/id", "id", "qbit")
    assert not owns(info, "/downloads/id", "other", "qbit")
