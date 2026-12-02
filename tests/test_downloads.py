import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gramharbor.config import UserError
from gramharbor.downloads import Downloads, owns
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
    blob = b"d4:infod4:name1:a6:pieces0:ee"
    digest, sanitized = await torrent(blob)
    assert len(digest) == 40 and sanitized == blob
    with pytest.raises(UserError):
        await torrent(b"d4:infod4:name2:..6:pieces0:ee")


async def test_torrent_sources_strip_web_seeds_and_nodes(monkeypatch):
    announce = b"8:announce22:http://8.8.8.8/tracker"
    info = b"d6:lengthi1e4:name1:a12:piece lengthi16384e6:pieces20:" + b"a" * 20 + b"e"
    blob = (b"d" + announce + b"9:httpseedsl16:http://127.0.0.1e4:info" + info
            + b"5:nodesll9:127.0.0.1i6881eee8:url-list16:http://127.0.0.1e")
    expected = ("qbit", hashlib.sha1(info, usedforsecurity=False).hexdigest(),
                b"d" + announce + b"4:info" + info + b"e")
    url = "https://example.com/file.torrent"
    probe = AsyncMock(return_value=(url, blob))
    monkeypatch.setattr("gramharbor.downloads.probe", probe)
    downloads = Downloads(SimpleNamespace(config={}), None)
    assert await downloads.source(blob, attachment=True) == expected
    assert await downloads.source(url) == expected
    probe.assert_awaited_once_with(url, True)

    restricted = blob.replace(announce, b"8:announce16:http://127.0.0.1")
    with pytest.raises(UserError, match="restricted network address"):
        await downloads.source(restricted, attachment=True)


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
