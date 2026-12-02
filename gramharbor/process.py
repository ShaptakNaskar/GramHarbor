import asyncio
import contextlib
import logging
import re
from collections import deque

from .config import UserError


log = logging.getLogger(__name__)

# Only these fixed descriptions reach the task database, Telegram or journal.
# External output may contain authorization headers, signed URLs and private paths.
MESSAGES = {
    "rate_limit": "Rate limited by the remote service (HTTP 429 or request quota).",
    "transient": "Temporary remote server or network failure.",
    "timeout": "External operation timed out.",
    "auth": "Remote authentication failed; check or reconnect the authorized account.",
    "quota": "Remote storage or daily transfer quota reached.",
    "checksum": "External checksum verification failed.",
    "conflict": "Destination already exists with different content.",
    "permission": "External operation was denied; check access permissions.",
    "missing": "External source or destination was not found.",
    "unknown": "External operation failed. Check setup and source availability.",
}
RETRYABLE = {"rate_limit", "transient", "timeout"}


def diagnostic(value):
    """Classify a bounded log fragment without retaining untrusted text."""
    value = value[:16384].lower()
    if re.search(r"\b429\b|ratelimitexceeded|userratelimitexceeded|too many requests|automated queries", value):
        return "rate_limit"
    if re.search(r"storagequotaexceeded|daily limit|upload limit|dailylimitexceeded|quota exceeded|quotaexceeded|insufficient storage", value):
        return "quota"
    if re.search(r"invalid_grant|invalid_token|invalid_client|unauthorized|\b401\b|token expired", value):
        return "auth"
    if re.search(r"checksum mismatch|hash mismatch|corrupted on transfer|hashes differ", value):
        return "checksum"
    if re.search(r"immutable|can't modify immutable", value):
        return "conflict"
    if re.search(r"permission denied|insufficientpermissions|access denied|forbidden|\b403\b", value):
        return "permission"
    if re.search(r"\b(?:408|500|502|503|504)\b|connection reset|connection refused|broken pipe|unexpected eof|temporary failure|i/o timeout|deadline exceeded|network is unreachable|tls handshake timeout|no such host", value):
        return "transient"
    if re.search(r"not found|does not exist|no such file|\b404\b", value):
        return "missing"
    return "unknown"


class ExternalError(UserError):
    def __init__(self, category="unknown", exit_code=None):
        self.category = category if category in MESSAGES else "unknown"
        self.exit_code = exit_code
        self.retryable = self.category in RETRYABLE
        detail = f" (exit {exit_code})" if exit_code is not None else ""
        super().__init__(MESSAGES[self.category] + detail)


class RetryLater(UserError):
    """A durable task cooldown, not a permanent failure."""

    def __init__(self, retry_at, message):
        self.retry_at = retry_at
        super().__init__(message)


async def run_tool(*args, line=None, timeout=3600):
    try:
        process = await asyncio.create_subprocess_exec(
            *map(str, args), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=256 * 1024,
        )
    except FileNotFoundError:
        raise UserError("A required system executable is missing.") from None
    lines = []
    diagnostics = deque(maxlen=16)
    output_size = 0

    async def read_stderr():
        async for raw in process.stderr:
            value = raw.decode(errors="replace").rstrip()
            category = diagnostic(value)
            if category != "unknown":
                diagnostics.append(category)
            if line:
                line(value)

    async def read_stdout():
        nonlocal output_size
        async for raw in process.stdout:
            value = raw.decode(errors="replace").rstrip()
            if line:
                line(value)
            else:
                output_size += len(raw)
                if len(lines) >= 10000 or output_size > 32 * 1024**2:
                    raise UserError("Command produced too much output.")
                lines.append(value)

    readers = [asyncio.create_task(reader()) for reader in (read_stdout, read_stderr)]
    try:
        try:
            async with asyncio.timeout(timeout):
                await asyncio.gather(*readers)
                result = await process.wait()
        except TimeoutError:
            log.warning("external_error category=timeout")
            raise ExternalError("timeout") from None
        if result:
            # Prefer the most recent recognizable error; never log the raw response.
            category = diagnostics[-1] if diagnostics else "unknown"
            log.warning("external_error category=%s exit_code=%s", category, result)
            raise ExternalError(category, result)
    finally:
        for reader in readers:
            if not reader.done():
                reader.cancel()
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await asyncio.gather(*readers, return_exceptions=True)
        # Drain both pipes after cancellation to avoid a blocked process.wait().
        async def drain(stream):
            while await stream.read(65536):
                pass
        await asyncio.gather(drain(process.stdout), drain(process.stderr), return_exceptions=True)
        await process.wait()
    return "\n".join(lines)