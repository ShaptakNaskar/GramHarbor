from unittest.mock import AsyncMock

import pytest

from gramharbor.config import UserError
from gramharbor.engines import Aria, Qbit


@pytest.mark.asyncio
async def test_qbit_accepts_two_generations_of_add_response():
    qbit = Qbit(None, "http://localhost", "", "")
    qbit.request = AsyncMock()
    qbit.request.side_effect = (
        "Ok.", '{"success_count":1,"pending_count":0,"failure_count":0}',
        '{"success_count":0,"pending_count":1,"failure_count":0}', "Fails.",
    )
    for _ in range(3):
        await qbit.add(b"metadata", "/data/folder", "gh-own", False)
    with pytest.raises(UserError):
        await qbit.add(b"metadata", "/data/folder", "gh-own", False)


@pytest.mark.asyncio
async def test_aria_uses_durable_gid_and_disables_implicit_follow():
    aria = Aria(None, "http://localhost", "")
    aria.rpc = AsyncMock(return_value="testgid")
    await aria.add("https://example.com/file", "testgid", "/downloads/test")
    _, _, options = aria.rpc.call_args.args
    assert options["gid"] == "testgid" and options["dir"] == "/downloads/test"
    assert options["follow-torrent"] == "false"
    assert options["follow-metalink"] == "false"
