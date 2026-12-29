"""Which slicer a request is for, and how it is reached: the one reader (``resolve_slicer``).

Everything that slices or asks a slicer something takes a ``SlicerTarget`` from here and talks to it through
``target.service()``. Nobody else builds a ``SlicerApiService`` or reads a slicer's address
(``test_slicer_address_has_one_reader.py``).

Routing rule:

1. ``slicer_override`` from the caller wins. Used by the slice routes when
   the user picked a specific slicer in the SliceModal and the picked one
   isn't the global default. Must be one of ``"orcaslicer"`` /
   ``"bambu_studio"``; anything else falls through to the setting.
2. The ``preferred_slicer`` setting (default ``"bambu_studio"``) decides
   the global default.
3. The per-slicer URL setting (``orcaslicer_api_url`` /
   ``bambu_studio_api_url``) wins over the env default
   (``SLICER_API_URL`` / ``BAMBU_STUDIO_API_URL``). Empty setting falls
   through to env.
4. A target without a ``base_url`` is nothing to talk to. Callers decide
   whether to refuse (``refuse_unready``) or to fall back to a heuristic.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import settings as app_settings

if TYPE_CHECKING:
    from backend.app.services.slicer_api import SlicerApiService

logger = logging.getLogger(__name__)

SlicerKind = Literal["orcaslicer", "bambu_studio"]
SlicerSource = Literal["sidecar", "installed"]
_VALID_SLICERS: tuple[SlicerKind, ...] = ("orcaslicer", "bambu_studio")

# Module-level "is any sidecar online?" cache. 30s TTL is enough to dampen
# capability fetches during a wizard open without making stale-state lag
# feel obvious. Separate from slicer_presets.py::_health_cache (which keys
# on resolved URL) because we only care about the OR-of-both answer here.
_ANY_SIDECAR_TTL_SECONDS = 30.0
_any_sidecar_cache: tuple[float, bool] | None = None


def refuse_bed_type_for_slicer(bed_type: str | None, slicer: str | None) -> None:
    """Refuse (422) a bed plate the chosen slicer does not have.

    ``Textured Cool Plate`` is in OrcaSlicer's ``curr_bed_type`` enum only.
    Bambu Studio's CLI does not reject a name it does not know -- it slices as
    for Cool Plate and then turns the filament down -- so the refusal has to be
    ours, and it is made as soon as the slicer is known: at the request, and
    again where the slice runs.
    """
    from fastapi import HTTPException

    from backend.app.schemas.slicer import ORCA_ONLY_BED_TYPES

    if slicer == "bambu_studio" and bed_type in ORCA_ONLY_BED_TYPES:
        raise HTTPException(
            status_code=422,
            detail=(
                "Textured Cool Plate is available only with OrcaSlicer. "
                "Pick another bed plate, or slice with OrcaSlicer."
            ),
        )


@dataclass(frozen=True)
class SlicerTarget:
    """The slicer a request is for.

    ``kind`` is ``None`` when the preference setting is malformed; ``base_url`` is ``None`` when there is nothing
    to talk to.
    """

    kind: SlicerKind | None
    source: SlicerSource = "sidecar"
    base_url: str | None = None

    def service(self, **options) -> SlicerApiService:
        """A client of this slicer; close it (or use ``async with``) when done."""
        from backend.app.services import slicer_api

        if self.base_url is None:
            raise RuntimeError("this slicer has no address: ask base_url first")
        return slicer_api.SlicerApiService(base_url=self.base_url, **options)

    def cache_key(self) -> tuple:
        """What an answer of this slicer is remembered under."""
        return (self.source, self.kind, self.base_url)


def refuse_unready(target: SlicerTarget) -> None:
    """Refuse a slice that has no slicer to run on, saying what to do about it."""
    from fastapi import HTTPException

    if target.kind is None:
        raise HTTPException(
            status_code=400,
            detail="Unknown preferred_slicer setting. Expected 'orcaslicer' or 'bambu_studio'.",
        )
    if target.base_url is None:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{slicer_label(target.kind)} API URL is empty -- configure it in Settings → "
                "Profiles → Slicer API, or pick a different slicer in the Slice modal."
            ),
        )


async def resolve_slicer(db: AsyncSession, *, slicer_override: str | None = None) -> SlicerTarget:
    """The slicer this request is for: the caller's pick, else the preferred one."""
    from backend.app.api.routes.settings import get_setting

    chosen: SlicerKind | None
    if slicer_override in _VALID_SLICERS:
        chosen = slicer_override  # type: ignore[assignment]
    else:
        preferred = (await get_setting(db, "preferred_slicer")) or "bambu_studio"
        if preferred not in _VALID_SLICERS:
            logger.warning("Unknown preferred_slicer setting: %r", preferred)
            return SlicerTarget(None)
        chosen = preferred  # type: ignore[assignment]

    if chosen == "orcaslicer":
        configured = await get_setting(db, "orcaslicer_api_url")
        url = (configured or app_settings.slicer_api_url).strip()
    else:  # bambu_studio
        configured = await get_setting(db, "bambu_studio_api_url")
        url = (configured or app_settings.bambu_studio_api_url).strip()

    return SlicerTarget(chosen, base_url=url or None)


def slicer_label(kind: SlicerKind) -> str:
    """Human-readable label for an error message ("OrcaSlicer" / "BambuStudio")."""
    return "OrcaSlicer" if kind == "orcaslicer" else "BambuStudio"


async def any_sidecar_online(db: AsyncSession) -> bool:
    """Probe both slicer sidecars and return True if at least one ``/health`` is 2xx.

    Used by the calibration capabilities endpoint to gate STL-based modes
    (PA Line / PA Tower / Temp / VolSpeed / VFA / Retraction) — those need
    a connected sidecar for the Wave 2 slicing pipeline. Result cached
    30 s module-wide to keep the wizard's capability poll off the wire.

    Honours the ``use_slicer_api`` master toggle — when the operator turns
    that off in Settings, BamDude pretends no sidecar exists even if a
    reachable URL is configured (matches the rest of the app: SliceModal
    et al. hide their slicer UI behind the same flag). The toggle check
    runs *before* the cache so flipping the switch in Settings shows up
    in the wizard immediately rather than after the 30 s TTL.

    Returns False on any failure (toggle off, network, non-2xx,
    unconfigured URL) — "available" must be unambiguously true, never
    best-guess.
    """
    from backend.app.api.routes.settings import get_setting

    use_api = await get_setting(db, "use_slicer_api")
    # SettingsService stores bools as JSON strings; treat unset / falsy as off.
    if str(use_api or "").lower() not in ("true", "1", "yes"):
        return False

    global _any_sidecar_cache
    now = time.monotonic()
    if _any_sidecar_cache and (now - _any_sidecar_cache[0]) < _ANY_SIDECAR_TTL_SECONDS:
        return _any_sidecar_cache[1]

    urls: list[str] = []
    for kind in _VALID_SLICERS:
        target = await resolve_slicer(db, slicer_override=kind)
        if target.base_url:
            urls.append(target.base_url)

    online = False
    if urls:
        async with httpx.AsyncClient(timeout=2.0) as client:
            for url in urls:
                try:
                    response = await client.get(f"{url}/health")
                    if 200 <= response.status_code < 300:
                        online = True
                        break
                except httpx.RequestError:
                    continue

    _any_sidecar_cache = (now, online)
    return online
