"""A printer's card and internal storage as dicts, behind the calls BamDude makes to them.

Shared by the reprint-from-storage tests: ``FakeCard`` stands in for the FTP wrappers (plain and
checked listings, RENAME, DELE, STOR), ``FakeTunnel`` for the internal-storage transport.
"""

from datetime import UTC, datetime
from pathlib import Path

from backend.app.services.bambu_ftp import DeleteResult
from backend.app.services.printer_files.base import RemoteFile

NOW = datetime(2026, 12, 20, 10, 5)


class FakeCard:
    def __init__(self):
        self.files: dict[str, dict] = {}
        self.unreadable: set[str] = set()
        self.rename_outcome: str | None = None  # None | "error" | "error_after_move"
        self.calls: list[tuple] = []
        self.contents: dict[str, bytes] = {}

    def put(self, path, size=100, mtime=NOW, quality="year_inferred"):
        self.files[path] = {"size": size, "mtime": mtime, "mtime_quality": quality}

    async def list_checked(self, ip, code, path="/", timeout=30.0, socket_timeout=None, printer_model=None):
        self.calls.append(("list", path))
        if path in self.unreadable:
            return [], False
        directory = path.rstrip("/") or "/"
        entries = []
        for full, entry in self.files.items():
            parent, name = full.rsplit("/", 1)
            if (parent or "/") == directory:
                entries.append({"name": name, "path": full, "is_directory": False, **entry})
        return entries, True

    async def rename(self, ip, code, src, dst, socket_timeout=None, printer_model=None, *, may_run=None):
        self.calls.append(("rename", src, dst))
        if may_run is not None and not may_run():
            return False
        if self.rename_outcome == "error":
            return False
        if src not in self.files:
            return None
        self.files[dst] = self.files.pop(src)
        return self.rename_outcome != "error_after_move"

    async def delete(self, ip, code, path, socket_timeout=None, printer_model=None, timeout=60.0, *, may_run=None):
        self.calls.append(("delete", path))
        if may_run is not None and not may_run():
            return DeleteResult.FAILED
        if path not in self.files:
            return DeleteResult.NOT_FOUND
        del self.files[path]
        return DeleteResult.DELETED

    def renames(self):
        return [c for c in self.calls if c[0] == "rename"]

    def uploads(self):
        return [c for c in self.calls if c[0] == "upload"]

    async def list_plain(self, ip, code, path="/", timeout=30.0, socket_timeout=None, printer_model=None):
        entries, _answered = await self.list_checked(ip, code, path, timeout, socket_timeout, printer_model)
        return entries

    async def upload(self, ip, code, local_path, remote_path, *args, may_run=None, **kwargs):
        self.calls.append(("upload", remote_path))
        if may_run is not None and not may_run():
            return False
        self.put(remote_path, size=Path(local_path).stat().st_size)
        return True

    async def download_bytes(self, ip, code, path, *args, **kwargs):
        self.calls.append(("download", path))
        return self.contents.get(path)

    async def upload_bytes(self, ip, code, data, path, *args, may_run=None, **kwargs):
        self.calls.append(("upload", path))
        if may_run is not None and not may_run():
            return False
        self.contents[path] = data
        self.put(path, size=len(data))
        return True


#: The tunnel's listing names an epoch, so its time is aware, as ``printer_files/tunnel.py`` builds it.
TUNNEL_NOW = NOW.replace(tzinfo=UTC)


class FakeTunnel:
    def __init__(self):
        self.files: dict[str, RemoteFile] = {}
        self.deleted: list[str] = []

    def put(self, name, size=100, mtime=TUNNEL_NOW, quality="exact"):
        path = f"/userdata/model/history/{name}"
        self.files[name] = RemoteFile(name=name, path=path, size=size, mtime=mtime, mtime_quality=quality)

    async def list_files(self, path="/"):
        return list(self.files.values())

    async def delete(self, path, *, may_run=None):
        if may_run is not None and not may_run():
            return DeleteResult.FAILED
        for name, entry in list(self.files.items()):
            if entry.path == path:
                del self.files[name]
                self.deleted.append(path)
                return DeleteResult.DELETED
        return DeleteResult.NOT_FOUND
