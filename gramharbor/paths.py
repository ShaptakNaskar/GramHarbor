import ipaddress
import re
import socket
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import aiohttp

from .config import UserError


class UnresolvedHost(UserError):
    """DNS lookup failed for a source URL."""


def safe_path(root, value):
    root = Path(root)
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = root / candidate
    if not candidate.is_relative_to(root) or ".." in candidate.parts:
        raise UserError("Path is outside approved storage.")
    check = root
    if check.is_symlink() or check.resolve() != check:
        raise UserError("The storage root cannot contain symbolic links.")
    for part in candidate.relative_to(root).parts:
        check /= part
        if check.is_symlink() or getattr(check, "is_junction", lambda: False)():
            raise UserError("Symbolic links and junctions are unavailable in managed storage.")
    return candidate


def files_at(root):
    if root.is_file():
        return [root]
    if not root.is_dir():
        raise UserError("The expected file or folder is missing.")
    result = []
    for path in root.rglob("*"):
        checked = safe_path(root, path)
        if checked.is_file():
            result.append(checked)
        elif not checked.is_dir():
            raise UserError("Storage contains an unsupported file type.")
    return sorted(result)


class PublicResolver(aiohttp.abc.AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        import asyncio

        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=family, type=socket.SOCK_STREAM
        )
        addresses = []
        for family, _, proto, _, (address, *_) in infos:
            ip = ipaddress.ip_address(address)
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise UserError("The source resolves to a restricted network address.")
            addresses.append({"hostname": host, "host": address, "port": port,
                              "family": family, "proto": proto, "flags": socket.AI_NUMERICHOST})
        return addresses

    async def close(self):
        pass


async def public_url(url, schemes=("http", "https")):
    try:
        parsed = urlsplit(url)
        port = parsed.port or 443
    except ValueError:
        raise UserError("Invalid URL.") from None
    if (parsed.scheme not in schemes or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or "\\" in url
            or any(char.isspace() or not char.isprintable() for char in url)):
        raise UserError("Use a supported public URL without embedded credentials.")
    try:
        await PublicResolver().resolve(parsed.hostname, port)
    except OSError:
        raise UnresolvedHost("The source hostname could not be resolved.") from None
    return parsed


def public_client():
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False,
                                       family=socket.AF_UNSPEC),
        timeout=aiohttp.ClientTimeout(total=25),
    )


class Mount:
    def __init__(self, local, container):
        self.local = Path(local).expanduser().absolute()
        self.container = PurePosixPath(container)
        if not self.container.is_absolute() or ".." in self.container.parts:
            raise UserError("Engine container mapping must be an absolute path.")

    def to_container(self, path):
        return str(self.container.joinpath(*safe_path(self.local, path).relative_to(self.local).parts))

    def to_host(self, name, task_root):
        path = PurePosixPath(name)
        if not path.is_relative_to(self.container) or ".." in path.parts:
            raise UserError("Engine returned a path outside its mount.")
        host = self.local.joinpath(*path.relative_to(self.container).parts)
        return safe_path(task_root, host)


def safe_component(name):
    if (not name or name in {".", ".."} or re.search(r'[\\/:*?"<>|\x00-\x1f]', name)
            or name.endswith((" ", ".")) or PurePosixPath(name).name != name
            or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])",
                            name.split(".", 1)[0].rstrip())):
        raise UserError("Input contains an unsafe file name.")
    return name
