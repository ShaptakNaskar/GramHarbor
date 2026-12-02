import asyncio

import pytest

from gramharbor.config import UserError
from gramharbor.media import media_options, socks_connection


def test_media_options():
    rest, flags = media_options("https://example.com --quality 720p --subs --keep", 1080, "video")
    assert flags == {"quality": 720, "subtitles": True}
    assert rest.endswith("--keep")
    with pytest.raises(UserError):
        media_options("https://example.com --format mp3", 1080, "video")


@pytest.mark.asyncio
async def test_media_proxy_rejects_local_address():
    async with await asyncio.start_server(socks_connection, "127.0.0.1", 0) as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
        writer.write(bytes([5, 1, 0]))
        await writer.drain()
        assert await reader.readexactly(2) == bytes([5, 0])
        writer.write(bytes([5, 1, 0, 1, 127, 0, 0, 1, 0, 80]))
        await writer.drain()
        response = await reader.readexactly(10)
        assert response[1] == 2
        writer.close()
        await writer.wait_closed()
