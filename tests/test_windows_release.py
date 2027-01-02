"""Release metadata should match the application people actually launch."""

import sys
from importlib.metadata import version

import httpx
import pytest

from mate import __version__
from mate.server import Access, make_app
from scripts import windows_metadata as metadata


@pytest.mark.asyncio
async def test_version_is_public_but_chat_list_is_private(tmp_path):
    app = make_app(tmp_path, tmp_path, "http://127.0.0.1:11434", 7420, Access())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:7420"
    ) as client:
        response = await client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"app": "MATE Core", "version": __version__}
        assert (await client.get("/api/chats")).status_code == 401


def test_windows_version_matches_python_package():
    resource = metadata.version_resource()
    number = "(" + __version__.replace(".", ", ") + ", 0)"
    assert f"filevers={number}, prodvers={number}" in resource
    for field in ("FileVersion", "ProductVersion"):
        assert f"StringStruct('{field}', '{__version__}')" in resource


def test_reject_invalid_version_before_packaging(monkeypatch):
    monkeypatch.setattr(metadata, "VERSION", "1.9.1-preview")
    with pytest.raises(ValueError, match="three-part"):
        metadata.version_resource()


@pytest.mark.skipif(sys.platform != "win32", reason="Needs Windows build dependencies")
def test_portable_license_notices(tmp_path):
    dest = tmp_path / "notices"
    metadata.notices(dest)
    for name in ("Python.txt", "dm-sans-license.txt", "icons-license.txt"):
        assert (dest / name).stat().st_size > 0
    for name in metadata.RUNTIME:
        assert (dest / f"{name}-{version(name)}-0.txt").stat().st_size > 0
    for source in (metadata.ROOT / "library").glob("*/LICENSE.txt"):
        assert (dest / f"{source.parent.name}-LICENSE.txt").read_bytes() == (
            source.read_bytes()
        )
