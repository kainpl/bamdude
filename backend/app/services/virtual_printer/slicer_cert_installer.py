"""Scripts that add the virtual-printer CA to the slicers' printer.cer.

Bambu Studio and OrcaSlicer trust only the certificates in their own
``printer.cer``, and every slicer update or reinstall puts the stock file
back. Settings -> Virtual printer offers these scripts for download with this
installation's CA written into them, so they need no key and no connection to
BamDude: one for Windows (a ``.cmd`` that elevates itself and installs a task
that checks again after updates) and one for Linux and macOS.
"""

from dataclasses import dataclass
from pathlib import Path

_TEMPLATES = Path(__file__).resolve().parents[2] / "data" / "slicer_cert"

# platform -> template file, which is also the download's file name.
_PLATFORMS = {
    "windows": "bamdude-slicer-cert.cmd",
    "unix": "bamdude-slicer-cert.sh",
}

INSTALLER_PLATFORMS = tuple(_PLATFORMS)


@dataclass(frozen=True)
class SlicerCertInstaller:
    filename: str
    content: str


def build_slicer_cert_installer(platform: str, pem: str, fingerprint: str) -> SlicerCertInstaller:
    """Return the script for ``platform`` with the CA in ``pem`` written into it.

    Raises ``KeyError`` for an unknown platform.
    """
    filename = _PLATFORMS[platform]
    template = (_TEMPLATES / filename).read_text(encoding="utf-8")
    content = template.replace("__BAMDUDE_CA_PEM__", pem.strip()).replace("__BAMDUDE_CA_FINGERPRINT__", fingerprint)
    # Line ends are the script's, whatever the checkout's: cmd.exe misreads a
    # batch file with bare LF ends, and bash a script with CR in it.
    content = content.replace("\r\n", "\n")
    if filename.endswith(".cmd"):
        content = content.replace("\n", "\r\n")
    return SlicerCertInstaller(filename=filename, content=content)
