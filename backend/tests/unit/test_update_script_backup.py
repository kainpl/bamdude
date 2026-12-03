"""install/update.sh backs up the data directory itself, with the service stopped.

The backup used to be a call to ``GET /settings/backup`` with an API key, but
downloading a backup is an administrator right no API key carries, so the call
never succeeded: ``auto`` went on with no backup, ``require`` always stopped.
The update now packs the whole data directory (database, the bundled PostgreSQL
cluster, archive, library, keys) and ``.env`` into ``backups/`` after the stop,
leaving out only the regenerable worker cache. Where the data is and whether
the copy fits is decided before the stop; a database on a server of its own is
not in the data directory, which ``auto`` says and ``require`` refuses.

The functions are lifted out of the script and run in bash against a stub
``systemctl``, so the test exercises the real shell code.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "install" / "update.sh"


def _usable_bash() -> str | None:
    candidates = [shutil.which("bash")]
    if sys.platform == "win32" and (git := shutil.which("git")):
        candidates.append(str(Path(git).resolve().parent.parent / "bin" / "bash.exe"))
    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        try:
            result = subprocess.run([candidate, "-c", "true"], capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return candidate
    return None


BASH = _usable_bash()

pytestmark = pytest.mark.skipif(BASH is None, reason="bash is not available")


def _sh(path: Path) -> str:
    """The path as bash sees it: GNU tar reads ``C:/...`` as a remote host, so
    Git Bash gets its own ``/c/...`` form (Linux paths carry no colon)."""
    posix = path.as_posix()
    if sys.platform == "win32" and len(posix) > 1 and posix[1] == ":":
        return "/" + posix[0].lower() + posix[2:]
    return posix


FUNCTIONS = ("cleanup_old_backups", "service_env_value", "backup_refused", "plan_backup", "create_backup")


def _functions() -> str:
    text = SCRIPT.read_text(encoding="utf-8").replace("\r\n", "\n")
    parts = []
    for name in FUNCTIONS:
        match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
        assert match, f"update.sh must define {name}()"
        parts.append(match.group(0))
    return "\n".join(parts)


def _install(tmp_path: Path, *, database_url: str = "") -> tuple[Path, Path]:
    install = tmp_path / "opt" / "bamdude"
    data = install / "data"
    (data / "archive" / "1").mkdir(parents=True)
    (data / "archive" / "1" / "print.3mf").write_bytes(b"3mf")
    (data / "bamdude.db").write_bytes(b"sqlite")
    (data / ".mfa_encryption_key").write_bytes(b"key")
    (data / ".cache" / "preview-service").mkdir(parents=True)
    (data / ".cache" / "preview-service" / "store").write_bytes(b"x" * 1024)
    env = "PORT=8000\n" + (f"DATABASE_URL={database_url}\n" if database_url else "")
    (install / ".env").write_text(env, encoding="utf-8", newline="\n")
    return install, data


def _run(
    tmp_path: Path,
    install: Path,
    data: Path,
    *,
    mode: str = "auto",
    extra: str = "",
    keep: int = 3,
) -> subprocess.CompletedProcess[str]:
    program = "\n".join(
        [
            "set -Eeuo pipefail",
            'log() { echo "LOG $*"; }',
            'warn() { echo "WARN $*"; }',
            'die() { echo "DIE $*"; exit 1; }',
            "systemctl() {",
            '  case "$*" in',
            f"    *Environment*) echo 'LOG_DIR=/var/log/x DATA_DIR={_sh(data)}' ;;",
            '    start*) echo "SYSTEMCTL $*" ;;',
            "    *) true ;;",
            "  esac",
            "}",
            "SERVICE_NAME=bamdude",
            f"INSTALL_DIR='{_sh(install)}'",
            f"BACKUP_DIR='{_sh(install / 'backups')}'",
            f"BACKUP_MODE={mode}",
            f"BACKUP_KEEP_COUNT={keep}",
            "SERVICE_STOPPED=1",
            "BACKUP_PLANNED=0",
            'BACKUP_DATA_DIR=""',
            _functions(),
            extra,
            "plan_backup",
            "create_backup",
            'echo "DONE"',
        ]
    )
    script = tmp_path / "run.sh"
    script.write_text(program, encoding="utf-8", newline="\n")
    return subprocess.run([BASH, script.as_posix()], capture_output=True, text=True, timeout=60)


def _archives(install: Path) -> list[Path]:
    return sorted((install / "backups").glob("bamdude-data-*.tar.gz"))


def test_the_data_directory_and_env_are_packed_without_the_worker_cache(tmp_path):
    install, data = _install(tmp_path)
    result = _run(tmp_path, install, data)
    assert "DONE" in result.stdout, result.stdout + result.stderr
    [archive] = _archives(install)
    with tarfile.open(archive) as tar:
        names = set(tar.getnames())
    assert {".env", "data/bamdude.db", "data/.mfa_encryption_key", "data/archive/1/print.3mf"} <= names
    assert not any(".cache" in name for name in names), "the worker cache is regenerable and left out"
    assert not list((install / "backups").glob("*.partial"))


def test_an_external_database_is_named_in_auto_and_refused_in_require(tmp_path):
    install, data = _install(tmp_path, database_url="postgresql+asyncpg://u:p@db:5432/bamdude")
    auto = _run(tmp_path, install, data)
    assert "DONE" in auto.stdout and "server of its own" in auto.stdout
    assert len(_archives(install)) == 1, "the data directory is still copied"

    required = _run(tmp_path, install, data, mode="require")
    assert "DIE" in required.stdout and "pg_dump" in required.stdout
    assert "DONE" not in required.stdout


def test_the_bundled_server_is_part_of_the_copy(tmp_path):
    install, data = _install(tmp_path, database_url="embedded")
    (data / "postgres" / "18").mkdir(parents=True)
    (data / "postgres" / "18" / "PG_VERSION").write_text("18", encoding="utf-8")
    result = _run(tmp_path, install, data, mode="require")
    assert "DONE" in result.stdout, result.stdout + result.stderr
    with tarfile.open(_archives(install)[0]) as tar:
        assert "data/postgres/18/PG_VERSION" in tar.getnames()


def test_only_the_newest_copies_are_kept(tmp_path):
    install, data = _install(tmp_path)
    backups = install / "backups"
    backups.mkdir()
    for day in ("20260101", "20260102", "20260103"):
        old = backups / f"bamdude-data-{day}-000000.tar.gz"
        old.write_bytes(b"old")
    for i, old in enumerate(sorted(backups.iterdir())):
        stamp = 1_700_000_000 + i
        os.utime(old, (stamp, stamp))
    result = _run(tmp_path, install, data, keep=2)
    assert "DONE" in result.stdout
    remaining = _archives(install)
    assert len(remaining) == 2
    assert not (backups / "bamdude-data-20260101-000000.tar.gz").exists()


def test_no_room_is_decided_before_anything_is_written(tmp_path):
    install, data = _install(tmp_path)
    no_room = "df() { printf 'Filesystem 1024-blocks Used Available Capacity Mounted\\nx 10 10 0 100%% /\\n'; }"
    auto = _run(tmp_path, install, data, extra=no_room)
    assert "DONE" in auto.stdout and "Not enough space" in auto.stdout
    assert not _archives(install)

    required = _run(tmp_path, install, data, mode="require", extra=no_room)
    assert "DIE" in required.stdout and "Not enough space" in required.stdout


def test_a_failed_copy_in_require_starts_the_service_again(tmp_path):
    install, data = _install(tmp_path)
    failing_tar = "tar() { return 2; }"
    result = _run(tmp_path, install, data, mode="require", extra=failing_tar)
    assert "SYSTEMCTL start bamdude" in result.stdout
    assert "DIE" in result.stdout and "DONE" not in result.stdout
    assert not list((install / "backups").glob("*"))

    auto = _run(tmp_path, install, data, extra=failing_tar)
    assert "DONE" in auto.stdout and "WARN" in auto.stdout
    assert "SYSTEMCTL" not in auto.stdout


def test_skip_writes_nothing(tmp_path):
    install, data = _install(tmp_path)
    result = _run(tmp_path, install, data, mode="skip")
    assert "DONE" in result.stdout
    assert not (install / "backups").exists()
