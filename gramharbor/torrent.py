import base64
import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from .config import UserError
from .paths import public_url, safe_component


OMITTED_FIELDS = {b"url-list", b"httpseeds", b"nodes"}


async def magnet(value):
    parsed = urlsplit(value)
    if parsed.netloc or parsed.path:
        raise UserError("Invalid magnet link.")
    values = parse_qsl(parsed.query, max_num_fields=64)
    hashes = [v[9:] for k, v in values if k == "xt" and v.lower().startswith("urn:btih:")]
    if len(hashes) != 1:
        raise UserError("A v1 BitTorrent info hash is required.")
    digest = hashes[0]
    if re.fullmatch("[A-Za-z2-7]{32}", digest):
        digest = base64.b32decode(digest.upper()).hex()
    if not re.fullmatch("[a-fA-F0-9]{40}", digest):
        raise UserError("Invalid BitTorrent hash.")
    digest = digest.lower()
    clean = [("xt", f"urn:btih:{digest}")]
    for key, value in values:
        if key == "tr":
            await public_url(value, ("https", "http", "udp"))
            clean.append((key, value))
    return digest, "magnet:?" + urlencode(clean)


class Metainfo:
    def __init__(self, blob):
        self.blob, self.index, self.info = blob, 0, b""
        self.fields = {}

    def read(self, depth=0):
        if depth > 24 or self.index >= len(self.blob):
            raise ValueError
        marker = self.blob[self.index:self.index + 1]
        self.index += 1
        if marker in (b"l", b"d"):
            values = [] if marker == b"l" else {}
            while self.blob[self.index:self.index + 1] != b"e":
                field_start = self.index
                item = self.read(depth + 1)
                if marker == b"l":
                    values.append(item)
                    continue
                if not isinstance(item, bytes) or item in values:
                    raise ValueError
                start = self.index
                values[item] = self.read(depth + 1)
                if depth == 0:
                    self.fields[item] = (field_start, self.index)
                    if item == b"info":
                        self.info = self.blob[start:self.index]
            self.index += 1
            return values
        if marker == b"i":
            stop = self.blob.index(b"e", self.index)
            number = int(self.blob[self.index:stop])
            self.index = stop + 1
            return number
        stop = self.blob.index(b":", self.index - 1)
        size = int(self.blob[self.index - 1:stop])
        self.index = stop + 1 + size
        if not 0 <= size <= len(self.blob) or self.index > len(self.blob):
            raise ValueError
        return self.blob[stop + 1:self.index]


async def torrent(blob):
    try:
        parser = Metainfo(blob)
        meta = parser.read()
        info = meta[b"info"]
        if parser.index != len(blob) or b"pieces" not in info or b"file tree" in info:
            raise ValueError
        for key in (b"name", b"name.utf-8"):
            if key in info:
                safe_component(info[key].decode())
        for item in info.get(b"files", []):
            if b"l" in item.get(b"attr", b"") or b"symlink path" in item:
                raise ValueError
            for path_key in (b"path", b"path.utf-8"):
                for component in item.get(path_key, []):
                    safe_component(component.decode())
        trackers = [meta[b"announce"]] if b"announce" in meta else []
        trackers.extend(tracker for tier in meta.get(b"announce-list", []) for tracker in tier)
        for tracker in set(trackers):
            await public_url(tracker.decode(), ("https", "http", "udp"))
        digest = hashlib.sha1(parser.info, usedforsecurity=False).hexdigest()
        if OMITTED_FIELDS.intersection(meta):
            # Keep the original bencoding of info to preserve the torrent hash.
            blob = b"d" + b"".join(blob[start:end] for key, (start, end) in parser.fields.items()
                                   if key not in OMITTED_FIELDS) + b"e"
        return digest, blob
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        raise UserError("Invalid or unsupported v1 torrent metadata.") from None
