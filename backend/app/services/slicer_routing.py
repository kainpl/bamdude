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
4. ``slicer_source_<kind>`` = ``installed`` means the slicer installed on
   this computer (``services/local_slicer``) in place of the address of 3.
   Never the other one silently: it may be another version with other
   presets. Its service runs only while slicing on the server is on
   (``use_slicer_api``), whoever asks.
5. A target without a ``base_url`` is nothing to talk to. Callers decide
   whether to refuse (``refuse_unready``) or to fall back to a heuristic.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import settings as app_settings

if TYPE_CHECKING:
    from backend.app.services.slicer_api import SlicerApiService

logger = logging.getLogger(__name__)

SlicerKind = Literal["orcaslicer", "bambu_studio"]
SlicerSource = Literal["sidecar", "installed"]
SLICER_KINDS: tuple[SlicerKind, ...] = ("orcaslicer", "bambu_studio")
#: The settings key that chooses where each slicer runs.
SOURCE_SETTING: dict[SlicerKind, str] = {
    "orcaslicer": "slicer_source_orcaslicer",
    "bambu_studio": "slicer_source_bambu_studio",
}
#: What an installed slicer can be; a sidecar is always "ready" here and says the rest by its answers.
SlicerState = Literal[
    "ready",
    "off",
    "starting",
    "restarting",
    "presets_downloading",
    "presets_failed",
    "not_found",
    "unsafe_location",
    "too_old",
    "runtime_missing",
    "failed",
    "unsupported_here",
]

# Module-level "is any sidecar online?" cache. 30s TTL is enough to dampen
# capability fetches during a wizard open without making stale-state lag
# feel obvious. Separate from slicer_presets.py::_health_cache (which keys
# on resolved URL) because we only care about the OR-of-both answer here.
_ANY_SIDECAR_TTL_SECONDS = 30.0
_any_sidecar_cache: tuple[float, list[str], bool] | None = None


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
    to talk to. ``state``, ``version`` and ``client`` are an installed slicer's: its client alone carries the token
    its service asks for.
    """

    kind: SlicerKind | None
    source: SlicerSource = "sidecar"
    base_url: str | None = None
    state: SlicerState = "ready"
    version: str | None = None
    client: httpx.AsyncClient | None = field(default=None, repr=False, compare=False)

    @property
    def gone(self) -> bool:
        """The installed slicer's service this target was taken for has ended."""
        return self.client is not None and self.client.is_closed

    def service(self, **options) -> SlicerApiService:
        """A client of this slicer; close it (or use ``async with``) when done."""
        from backend.app.services import slicer_api

        if self.base_url is None:
            raise RuntimeError("this slicer has no address: ask base_url first")
        if self.source == "installed":
            options |= {"client": self.client, "installed": True}
        return slicer_api.SlicerApiService(base_url=self.base_url, **options)

    def cache_key(self) -> tuple:
        """What an answer of this slicer is remembered under."""
        return (self.source, self.kind, self.version if self.source == "installed" else self.base_url)


#: Why an installed slicer cannot slice now, and what to do about it. ``{}`` is the slicer's name.
INSTALLED_REFUSALS = {
    "off": (
        "Server-side slicing is off, so {} on this computer does not run. "
        "An administrator can turn it on in Settings \u2192 Slicing."
    ),
    "starting": "{} on this computer is still starting. Try again in a moment.",
    "restarting": "{} on this computer is starting again after a failure. Try again in a minute.",
    "presets_downloading": (
        "The presets for {} on this computer are still being downloaded. Try again in a few minutes."
    ),
    "presets_failed": (
        "The presets for {} on this computer could not be downloaded. "
        "An administrator can try again in Settings \u2192 Slicing."
    ),
    "not_found": (
        "{} is not installed on the computer BamDude runs on. "
        "Install it for all users, or choose the sidecar in Settings \u2192 Slicing."
    ),
    "unsafe_location": (
        "{} is installed where any user of the computer could replace it, so BamDude does not run it. "
        "Install it in Program Files."
    ),
    "too_old": "{} on this computer is too old for BamDude. Update it.",
    "runtime_missing": "{} on this computer cannot run: BamDude's own Node.js is missing. Update or reinstall BamDude.",
    "failed": "{} on this computer does not start. BamDude's log says why.",
    "unsupported_here": (
        "{} can be used from the computer itself only when BamDude runs on Windows without Docker. "
        "Choose the sidecar in Settings \u2192 Slicing."
    ),
}


def installed_refusal(kind: SlicerKind, state: str) -> str:
    return INSTALLED_REFUSALS.get(state, INSTALLED_REFUSALS["failed"]).format(slicer_label(kind))


def refuse_unready(target: SlicerTarget) -> None:
    """Refuse a slice that has no slicer to run on, saying what to do about it."""
    from fastapi import HTTPException

    if target.kind is None:
        raise HTTPException(
            status_code=400,
            detail="Unknown preferred_slicer setting. Expected 'orcaslicer' or 'bambu_studio'.",
        )
    if target.source == "installed":
        if target.base_url is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "slicer_not_ready",
                    "state": target.state,
                    "slicer": target.kind,
                    "message": installed_refusal(target.kind, target.state),
                },
            )
        return
    if target.base_url is None:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{slicer_label(target.kind)} API URL is empty -- configure it in Settings → "
                "Slicing, or pick a different slicer in the Slice dialog."
            ),
        )


async def slicer_source(db: AsyncSession, kind: SlicerKind) -> SlicerSource:
    from backend.app.api.routes.settings import get_setting

    return "installed" if await get_setting(db, SOURCE_SETTING[kind]) == "installed" else "sidecar"


async def server_side_slicing(db: AsyncSession) -> bool:
    """The master toggle. Settings are stored as strings; unset is off."""
    from backend.app.api.routes.settings import get_setting

    return str(await get_setting(db, "use_slicer_api") or "").lower() in ("true", "1", "yes")


async def installed_slicers(db: AsyncSession) -> set[SlicerKind]:
    """The slicers whose service must be running: slicing on the server is on, and the installed one is chosen."""
    if not await server_side_slicing(db):
        return set()
    return {kind for kind in SLICER_KINDS if await slicer_source(db, kind) == "installed"}


async def resolve_slicer(db: AsyncSession, *, slicer_override: str | None = None, wait: bool = True) -> SlicerTarget:
    """The slicer this request is for: the caller's pick, else the preferred one.

    ``wait``: an installed slicer that is starting gets a few seconds; off for whoever only asks how it is.
    """
    from backend.app.api.routes.settings import get_setting

    chosen: SlicerKind | None
    if slicer_override in SLICER_KINDS:
        chosen = slicer_override  # type: ignore[assignment]
    else:
        preferred = (await get_setting(db, "preferred_slicer")) or "bambu_studio"
        if preferred not in SLICER_KINDS:
            logger.warning("Unknown preferred_slicer setting: %r", preferred)
            return SlicerTarget(None)
        chosen = preferred  # type: ignore[assignment]

    if await slicer_source(db, chosen) == "installed":
        from backend.app.services.local_slicer.runtime import local_slicers

        if not await server_side_slicing(db):
            return SlicerTarget(chosen, "installed", state="off")
        return await local_slicers.target(chosen, wait=wait)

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
    """True if an installed slicer is ready or at least one sidecar's ``/health`` is 2xx.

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
    if not await server_side_slicing(db):
        return False

    targets = [await resolve_slicer(db, slicer_override=kind, wait=False) for kind in SLICER_KINDS]
    # Asked before the cache: a slicer that has just become ready is known at once.
    if any(target.source == "installed" and target.base_url for target in targets):
        return True

    global _any_sidecar_cache
    now = time.monotonic()
    urls = [target.base_url for target in targets if target.source == "sidecar" and target.base_url]
    if _any_sidecar_cache:
        asked, of, answer = _any_sidecar_cache
        if of == urls and now - asked < _ANY_SIDECAR_TTL_SECONDS:
            return answer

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

    _any_sidecar_cache = (now, urls, online)
    return online
