"""The page this farm serves: its files, and one fingerprint for all of them.

BamDude Cloud keeps the pages of the releases and serves the one whose fingerprint the farm names, so the same
release has to give the same fingerprint from Docker, from the Windows installer and from a checkout.

Standard library only: ``scripts/page_fingerprint.py`` runs it without the rest of BamDude.
"""

import asyncio
import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

# What the farm gives a browser (``routes.PAGE``, ``entrance._PAGE_FOLDERS``); ``/`` is ``index.html``.
_ROOT = ("index.html", "manifest.json", "sw.js", "sw-register.js")
_FOLDERS = ("assets", "img", "icons", "fonts")
# Git writes these with the line ends of the system.
_TEXT = frozenset({".html", ".js", ".mjs", ".css", ".json", ".svg", ".md", ".txt", ".map", ".webmanifest"})
_ENTRY = re.compile(r'(?:src|href)="(/assets/[^"]+)"')


@dataclass(frozen=True)
class Page:
    files: Mapping[str, str]  # "assets/App-….js" → sha256
    fingerprint: str
    entry: tuple[str, ...]  # the /assets/… that index.html names


def without_carriage_returns(text: bytes) -> bytes:
    return text.replace(b"\r\n", b"\n")


def _digest(path: Path) -> str:
    body = path.read_bytes()
    return hashlib.sha256(without_carriage_returns(body) if path.suffix.lower() in _TEXT else body).hexdigest()


def read_page(static: Path) -> Page:
    found = [static / name for name in _ROOT]
    for folder in _FOLDERS:
        found.extend((static / folder).rglob("*"))
    files = {path.relative_to(static).as_posix(): _digest(path) for path in found if path.is_file()}
    files = dict(sorted(files.items()))
    told = "".join(f"{name}\0{digest}\n" for name, digest in files.items())
    index = (static / "index.html").read_text("utf-8")
    return Page(
        MappingProxyType(files), hashlib.sha256(told.encode()).hexdigest(), tuple(dict.fromkeys(_ENTRY.findall(index)))
    )


_own: Page | None = None


async def own_page() -> Page:
    """This farm's, read once: another page comes with another version, and a restart."""
    global _own
    if _own is None:
        _own = await page_on_disk()
    return _own


async def page_on_disk() -> Page:
    """What ``/`` gives now: after an update, and until the restart, it is the page of the next version."""
    from backend.app.core.config import settings

    return await asyncio.to_thread(read_page, settings.static_dir)
