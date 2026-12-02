import asyncio
import contextlib

from .config import UserError


async def run_tool(*args, line=None, timeout=3600):
    try:
        process = await asyncio.create_subprocess_exec(
            *map(str, args), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
    except FileNotFoundError:
        raise UserError("A required system executable is missing.") from None
    lines = []
    try:
        async with asyncio.timeout(timeout):
            async for raw in process.stdout:
                value = raw.decode(errors="replace").rstrip()
                if line:
                    line(value)
                elif len(lines) < 10000:
                    lines.append(value)
                else:
                    raise UserError("Command produced too much output.")
            if await process.wait():
                raise UserError("External operation failed. Check setup and source availability.")
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    return "\n".join(lines)
