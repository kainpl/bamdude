"""install.sh installs the system library the pinned Node.js needs, and update.sh comes to the same function.

Node.js 26 on Linux links libatomic, which Node.js 24 did not; ffmpeg brings it on Debian and Ubuntu, nothing does on
Fedora, RHEL and openSUSE. Run from the real install.sh, with stubs for what would touch the machine.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.tests.unit.test_install_node_version import ROOT, run_shell
from backend.tests.unit.test_update_script_repairs_loop_flag import BASH

pytestmark = pytest.mark.skipif(BASH is None, reason="bash is not available")

THERE = "\\tlibatomic.so.1 (libc6,x86-64) => /lib/x86_64-linux-gnu/libatomic.so.1\\n"


def _calls(tmp_path: Path, manager: str, *, loader: str = "", os_type: str = "linux", sudo_rc: int = 0) -> tuple:
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    result = run_shell(
        tmp_path,
        f"""set -Eeuo pipefail  # as update.sh, which sources install.sh
PKG_MANAGER={manager} OS_TYPE={os_type}
ldconfig() {{ printf '{loader}'; for i in {{1..3000}}; do printf '\\tlibother%s.so => /lib/libother\\n' "$i"; done; }}
sudo() {{ printf '%s\\n' "$*" >> '{log.as_posix()}'; return {sudo_rc}; }}
install_render_runtime_libraries
echo WENT_ON
""",
    )
    assert "WENT_ON" in result.stdout, result.stdout + result.stderr  # never stops the installer
    return log.read_text(encoding="utf-8").splitlines(), result.stdout


@pytest.mark.parametrize(
    ("manager", "asked"),
    [
        ("apt", ["apt-get update -qq", "apt-get install -y libatomic1"]),
        ("dnf", ["dnf install -y libatomic"]),
        ("yum", ["yum install -y libatomic"]),
        ("zypper", ["zypper --non-interactive install libatomic1"]),
    ],
)
def test_a_missing_library_is_installed_by_its_name(tmp_path, manager, asked):
    assert _calls(tmp_path, manager)[0] == asked


@pytest.mark.parametrize("manager", ["apt", "dnf", "zypper", "pacman"])
def test_a_library_that_is_there_asks_the_package_manager_nothing(tmp_path, manager):
    assert _calls(tmp_path, manager, loader=THERE)[0] == []


def test_macos_needs_none(tmp_path):
    assert _calls(tmp_path, "brew", os_type="macos")[0] == []


def test_a_library_that_does_not_install_is_a_warning(tmp_path):
    calls, output = _calls(tmp_path, "dnf", sudo_rc=1)
    assert calls == ["dnf install -y libatomic"] and "libatomic could not be installed" in output


def test_the_runtime_is_provisioned_after_its_library_and_update_sh_takes_the_same_way():
    install = (ROOT / "install" / "install.sh").read_text(encoding="utf-8")
    body = install[install.index("\nprovision_render_runtime() {") :]
    body = body[: body.index("\n}\n")]
    assert body.index("install_render_runtime_libraries") < body.index("backend.app.services.render_runtime provision")
    update = (ROOT / "install" / "update.sh").read_text(encoding="utf-8")
    refresh = update[update.index("\nrefresh_render_runtime() {") :]
    assert refresh[: refresh.index("\n}\n")].endswith("\n  provision_render_runtime")


def test_the_docker_image_names_the_library():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "    libatomic1 \\\n" in dockerfile[: dockerfile.index("render_runtime.py provision")]
