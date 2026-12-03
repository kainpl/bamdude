"""BamDude's licence and the third-party notices of this installation (Settings, the version card).

The Windows installer and the Docker image carry both files (scripts/third_party_notices.py writes the notices at
build time); this route only shows what the installation holds. Behind sign-in: the notices name the exact version of
every component, which is nobody's business outside the farm.
"""

import asyncio
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.app.core.auth import RequirePermission
from backend.app.core.config import settings
from backend.app.core.permissions import Permission
from backend.app.models.user import User

router = APIRouter(prefix="/about", tags=["about"])

# The file names each distribution uses: the installer renames LICENSE to LICENSE.txt for Windows.
_FILE_NAMES: dict[str, tuple[str, ...]] = {
    "license": ("LICENSE", "LICENSE.txt"),
    "third-party": ("THIRD_PARTY_NOTICES.txt",),
}


class LicenceText(BaseModel):
    name: str
    text: str


def _directories() -> list[Path]:
    """The Docker image keeps both files in /app, the application directory itself; the Windows installer at the
    install root, one level above {app}\\app. A checkout has its LICENSE and no notices."""
    directories = [settings.app_dir]
    if os.name == "nt":
        directories.append(settings.app_dir.parent)
    return directories


def find_licence_file(kind: str) -> Path | None:
    for directory in _directories():
        for name in _FILE_NAMES[kind]:
            path = directory / name
            if path.is_file():
                return path
    return None


@router.get("/licenses/{kind}", response_model=LicenceText)
async def get_licence_text(
    kind: Literal["license", "third-party"],
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
) -> LicenceText:
    path = find_licence_file(kind)
    if path is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "notices_not_shipped", "message": "This installation does not include this file."},
        )
    text = await asyncio.to_thread(path.read_text, encoding="utf-8", errors="replace")
    return LicenceText(name=path.name, text=text)
