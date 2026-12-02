import hashlib
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gramharbor.config import UserError
from gramharbor.downloads import Downloads, owns
from gramharbor.paths import Mount, PublicResolver, UnresolvedHost, public_url
from gramharbor.torrent import Metainfo, magnet, torrent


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


async def test_unresolved_tracker_is_removed_and_working_tiers_are_preserved(monkeypatch):
    resolve = PublicResolver.resolve

    async def resolve_public(self, host, port):
        if host == "missing.invalid":
            raise socket.gaierror(socket.EAI_NONAME, "No such hostname")
        return await resolve(self, host, port)

    monkeypatch.setattr(PublicResolver, "resolve", resolve_public)
    with pytest.raises(UnresolvedHost, match="could not be resolved"):
        await public_url("https://missing.invalid")

    missing = b"25:udp://missing.invalid:443"
    first = b"17:udp://8.8.8.8:443"
    second = b"17:udp://1.1.1.1:443"
    info = b"d4:name1:a6:pieces0:e"
    blob = (b"d8:announce" + missing + b"13:announce-listll" + missing + b"el"
            + first + missing + b"el" + second + b"ee4:info" + info + b"e")
    digest, sanitized = await torrent(blob)
    parser = Metainfo(sanitized)
    meta = parser.read()
    assert digest == hashlib.sha1(info, usedforsecurity=False).hexdigest()
    assert parser.info == info and meta[b"announce"] == b"udp://8.8.8.8:443"
    assert meta[b"announce-list"] == [[b"udp://8.8.8.8:443"], [b"udp://1.1.1.1:443"]]
    assert await torrent(b"d8:announce" + missing + b"4:info" + info + b"e") == (
        digest, b"d4:info" + info + b"e"
    )
    with pytest.raises(UserError, match="private torrent's trackers"):
        await torrent(b"d13:announce-listll" + missing + b"ee4:infod4:name1:a6:pieces0:7:privatei1eee")

    link = "magnet:?xt=urn:btih:" + digest + "&tr=udp://missing.invalid:443"
    _, cleaned = await magnet(link + "&tr=udp://8.8.8.8:443")
    assert "missing.invalid" not in cleaned and "8.8.8.8" in cleaned
    with pytest.raises(UserError, match="restricted network address"):
        await magnet(link + "&tr=udp://127.0.0.1:443")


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
