"""Durable recipes for bounded Telegram documents, including stored ZIP streams."""
import base64
import hashlib
import zipfile
from contextlib import ExitStack

from .config import UserError


class VolumePlan:
    def __init__(self, limit):
        self.limit = limit
        self.parts = []
        self.total_hash = hashlib.sha256()
        self.source = None
        self.offset = 0

    def write(self, data):
        self.total_hash.update(data)
        view = memoryview(data)
        while view:
            if not self.parts or self.parts[-1]["length"] == self.limit:
                self.parts.append(dict(length=0, segments=[], state="ready"))
                self.digest = hashlib.sha256()
            part = self.parts[-1]
            chunk = view[:self.limit - part["length"]]
            segments = part["segments"]
            if self.source is None:
                segments.append(base64.b64encode(chunk).decode("ascii"))
            elif (segments and isinstance(segments[-1], list)
                  and segments[-1][0] == self.source
                  and segments[-1][1] + segments[-1][2] == self.offset):
                segments[-1][2] += len(chunk)
            else:
                segments.append([self.source, self.offset, len(chunk)])
            self.offset += len(chunk)
            self.digest.update(chunk)
            part["length"] += len(chunk)
            if part["length"] == self.limit:
                part["sha256"] = self.digest.hexdigest()
            view = view[len(chunk):]
        return len(data)

    def flush(self):
        pass


def plan_volumes(paths, parent, name, limit):
    plan = VolumePlan(limit)
    with ExitStack() as stack:
        archive = (stack.enter_context(zipfile.ZipFile(plan, "w", allowZip64=True))
                   if len(paths) > 1 else None)
        for index, path in enumerate(paths):
            with ExitStack() as member:
                writer = plan
                if archive:
                    info = zipfile.ZipInfo.from_file(path, path.relative_to(parent).as_posix())
                    writer = member.enter_context(archive.open(info, "w"))
                reader = member.enter_context(path.open("rb"))
                plan.source, plan.offset = index, 0
                while block := reader.read(1024**2):
                    writer.write(block)
                plan.source = None
    plan.parts[-1]["sha256"] = plan.digest.hexdigest()
    for number, part in enumerate(plan.parts, 1):
        part["name"] = name if len(plan.parts) == 1 else f"{name}.part{number:04}"
    return plan.parts, plan.total_hash.hexdigest()


class VolumeReader:
    def __init__(self, part, paths):
        self.name = part["name"]
        self.expected = part["sha256"]
        self.digest = hashlib.sha256()
        self.segments = iter(part["segments"])
        self.paths = paths
        self.left = 0
        self.file = None
        self.literal = b""

    def close(self):
        if self.file:
            self.file.close()

    def read(self, size):
        if size < 0:
            raise ValueError("A bounded read size is required")
        output = bytearray()
        while len(output) < size:
            if not self.left:
                self.close()
                self.file = None
                segment = next(self.segments, None)
                if segment is None:
                    break
                if isinstance(segment, str):
                    self.literal = base64.b64decode(segment)
                    self.left = len(self.literal)
                else:
                    index, offset, self.left = segment
                    self.file = self.paths[index].open("rb")
                    self.file.seek(offset)
            count = min(size - len(output), self.left)
            if self.file:
                block = self.file.read(count)
                if len(block) != count:
                    raise UserError("Source ended during upload.")
            else:
                block, self.literal = self.literal[:count], self.literal[count:]
            self.left -= count
            output.extend(block)
        self.digest.update(output)
        return bytes(output)

    def verify(self):
        if self.digest.hexdigest() != self.expected:
            raise UserError("Volume checksum changed. Sources were retained.")
