import io
import zipfile

import pytest
from PIL import Image

from gramharbor.branding import cover_bytes
from gramharbor.config import UserError
from gramharbor.files import extract_zip


@pytest.mark.parametrize("danger", ["../outside", "/absolute", "dir/CON", "dir/a\\b"])
def test_archive_rejects_unsafe_names(tmp_path, danger):
    archive = tmp_path / "fixture.zip"
    target = tmp_path / "output"
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr(danger.replace("\\", "|"), b"content")
    if "\\" in danger:
        archive.write_bytes(archive.read_bytes().replace(danger.replace("\\", "|").encode(),
                                                         danger.encode()))
    with pytest.raises(UserError):
        extract_zip(archive, target, 1024)
    assert not target.exists()


def test_extract_and_cover(tmp_path):
    archive = tmp_path / "fixture.zip"
    target = tmp_path / "output"
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr("safe/example.txt", b"content")
    extract_zip(archive, target, 1024)
    assert (target / "safe" / "example.txt").read_bytes() == b"content"
    source = io.BytesIO()
    Image.new("RGB", (40, 40)).save(source, "PNG")
    assert cover_bytes(source.getvalue()).startswith(b"\xff\xd8")
    with pytest.raises(UserError):
        cover_bytes(b"bad")
