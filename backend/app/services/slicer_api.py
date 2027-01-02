"""HTTP client for an OrcaSlicer / BambuStudio API sidecar (Phase 1 of
the 0.5.x slicer cycle).

BamDude stores user printer/process/filament profiles itself (cloud-synced
or locally imported), so the slice flow always sends the model file plus an
explicit JSON profile triplet to the sidecar's ``/slice`` endpoint. The
sidecar shape mirrors ``AFKFelix/orca-slicer-api`` (multipart upload,
``--load-settings`` under the hood, response body is raw G-code or 3MF
with metadata in the ``X-Print-Time-Seconds`` / ``X-Filament-Used-G`` /
``X-Filament-Used-Mm`` headers).

Pinned to BamDude's ``kainpl/orca-slicer-api`` fork on the
``bamdude/profile-resolver`` branch — patches OrcaSlicer / BambuStudio CLI
quirks the official ``AFKFelix/orca-slicer-api`` upstream hasn't merged
yet (inherits-chain resolver, empty-value strip, multi-filament input,
``--pipe`` live progress).
"""

import asyncio
import io
import json
import logging
import re
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple, NoReturn

import httpx

from backend.app.services.slicer_cli_refusals import compose_refusal, constant_name

if TYPE_CHECKING:
    from backend.app.services.slice_nozzle_plan import HotendRack

logger = logging.getLogger(__name__)


class SlicerApiError(Exception):
    """Base error from the slicer API sidecar."""


class SlicerApiUnavailableError(SlicerApiError):
    """Sidecar is unreachable (connection error, no response)."""


class SlicerTimeoutError(SlicerApiError):
    """We gave up waiting on a slice that never finished.

    Kept apart from :class:`SlicerApiUnavailableError` because the two call for
    opposite reactions and used to be reported as the same thing: an
    ``httpx.ReadTimeout`` is a subclass of ``RequestError``, so a heavy model
    that simply took a long time surfaced as "Slicer sidecar unreachable" —
    sending the reporter of #2730 off to update a sidecar that was reachable the
    whole time and still slicing when we hung up on it.

    Only raised from the slice calls. On the health and profile probes, which
    carry short timeouts of their own, a read timeout genuinely does mean the
    sidecar is not answering.
    """


class SlicerApiServerError(SlicerApiError):
    """Sidecar responded with a 5xx — usually the wrapped slicer CLI exited
    non-zero (range-validation reject, segfault on complex models, etc.).
    Distinguished from :class:`SlicerApiUnavailableError` so the caller can
    decide whether to retry with a different request shape (e.g. a 3MF
    embedded-settings fallback)."""


class SlicerCliRefusal(SlicerApiServerError):
    """The slicer CLI refused the slice with a number of its own table (sidecar 7).

    ``str()`` is our sentence for the number (``services/slicer_cli_refusals``):
    the plate in front when the caller asked for it and it is known, the
    slicer's own words behind; the boundary translates it. A
    :class:`SlicerApiServerError` so every catcher still catches it, but a
    decision never reads its ``str()``: the CLI's output is ``cli_output`` (the
    sidecar's ``details``), the number ``code``, the plate the CLI named
    ``plate`` (0 = the whole project).
    """

    def __init__(
        self,
        sentence: str,
        *,
        code: int,
        plate: int,
        slicer: str,
        slicer_text: str,
        diagnostic: str | None,
        cli_output: str,
    ) -> None:
        super().__init__(sentence)
        self.code = code
        self.plate = plate
        self.slicer = slicer
        self.slicer_text = slicer_text
        self.diagnostic = diagnostic
        self.cli_output = cli_output


class SlicerInputError(SlicerApiError):
    """Sidecar rejected the input as invalid (4xx)."""


class SlicerPresetUnresolvedError(SlicerInputError):
    """The sidecar refused a preset whose ``inherits`` chain it cannot complete.

    An input error on purpose: the library route retries with the file's
    embedded settings only on :class:`SlicerApiServerError`, and a slice the
    sidecar refused for a preset must not come back sliced with settings the
    operator did not pick.

    ``preset`` is the name of the profile we sent (None when it carried none),
    ``missing_parent`` the link the sidecar could not find — the preset's own
    parent or one further up; for the stub of a "Standard" pick both are the
    same name. ``category`` is the sidecar's (``machine`` / ``process`` /
    ``filament``).
    """

    def __init__(self, message: str, *, preset: str | None, missing_parent: str, category: str | None) -> None:
        super().__init__(message)
        self.preset = preset
        self.missing_parent = missing_parent
        self.category = category


class ResolvedProfile(NamedTuple):
    """A preset's effective values, or why they are unavailable.

    ⚠️ ``reason`` exists so the UI can say something ACTIONABLE instead of one
    generic "could not read the values" for four different causes. The common
    one in practice is a sidecar older than the endpoint — an install rebuilds
    its sidecar independently of BamDude's own version — and that one has a
    one-line fix.
    """

    values: dict | None
    reason: str


class SliceResult(NamedTuple):
    """Result of a slice operation."""

    content: bytes
    print_time_seconds: int
    filament_used_g: float
    filament_used_mm: float


_shared_http_client: httpx.AsyncClient | None = None

_X_Y_Z = re.compile(r"(\d+)\.(\d+)\.(\d+)", re.ASCII)
_COMMIT = re.compile(r"[0-9a-f]{40}")


class SidecarVersion(NamedTuple):
    """A version of the sidecar's code, ``x.y.z``, compared part by part as numbers."""

    major: int
    minor: int = 0
    patch: int = 0

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"

    @classmethod
    def parse(cls, text: object) -> "SidecarVersion | None":
        said = _X_Y_Z.fullmatch(text) if isinstance(text, str) else None
        return cls(*map(int, said.groups())) if said else None


# The sidecar CODE version this backend was written against — the fork's
# ``src/version.ts::SIDECAR_VERSION``, reported as ``apiVersion`` on its
# ``/health``. Not the slicer's version: that is pinned in ``slicer-api/.env``.
# 1.1.0 to 1.9.0 were the whole numbers 1 to 9 (``sidecar_version_of``).
#
# ⚠️ We build the sidecar from the fork's branch whenever an operator rebuilds
# the containers, so the sidecar an install runs is as old as its last build,
# whatever BamDude it serves. Raise this version BY HAND, in the same change
# that starts to depend on a newer sidecar, to the version the fork gave that
# behaviour. An older sidecar is not refused — slicing goes on as far as it
# can — the Slice dialog says the containers want rebuilding.
#
#   1.1.0  presets in subfolders and with "/" in the name, the 422
#          ``preset_unresolved`` refusal, a renamed printer preset, OrcaSlicer's
#          filament library, the ordered filament listing.
#   1.2.0  a printer profile named as a stock preset is that stock preset (a
#          cloud / imported copy of a 0.2 / 0.6 / 0.8 printer is no longer sliced
#          as a user preset of its 0.4 sibling).
#   1.3.0  nothing this backend asks for.
#   1.4.0  a -1 the slice is sent is kept (Bambu Studio's automatic support walls
#          and raft expansion, the bottom interface layers "the same as the top");
#          an older sidecar replaced it with the preset's value.
#   1.5.0  every Bambu Studio flow class in ``nozzleVolumeType`` (TPU High Flow,
#          TPU285, E3D High Flow), and a filament's ``include`` templates resolved
#          as the slicer's loader does.
#   1.6.0  a project's filament slots renumbered by Bambu Studio's own remap,
#          exported without slicing (a filament added to a project with mixed
#          filaments, G01·Н); a filament profile per physical slot, up to 32 (an
#          older sidecar takes 16).
#   1.7.0  a CLI refusal answered by its number (``cli_refused``), translated by
#          our sentence; an older sidecar's refusal keeps the text rules.
#   1.8.0  the hotends of a direct rack (H3C, P3C), Bambu Studio only: a filament
#          is put on a hotend of the flow it needs; an older sidecar is sent none
#          and slices for the extruder's one flow.
REQUIRED_SIDECAR_VERSION = SidecarVersion(1, 8)

# ⚠️ The nozzle plan (``services/slice_nozzle_plan``) compares the sidecar's
# version with THESE, never with REQUIRED_SIDECAR_VERSION — that one moves on
# with later packages, and what each field needs does not.
#: The sidecar sends ``filamentMap`` and ``nozzleVolumeType`` to the CLI (older ones drop both silently).
SIDECAR_MAP_FLOW_VERSION = SidecarVersion(1, 3)
#: The sidecar knows every flow name (older ones only Standard and High Flow).
SIDECAR_ALL_FLOWS_VERSION = SidecarVersion(1, 5)
#: The sidecar renumbers a project's filament slots (``filamentRemap``) and exports the 3MF without
#: slicing it (``noSlice``); an older one ignores both and slices (G01·Н §14).
SIDECAR_REMAP_VERSION = SidecarVersion(1, 6)
#: The sidecar takes a direct rack's hotends (``extruderNozzle*``); an older one drops them silently.
SIDECAR_RACK_VERSION = SidecarVersion(1, 8)


@dataclass(frozen=True)
class FilamentRemap:
    """A renumbering of a project's filament slots for Bambu Studio's own remap (G01·Н §14).

    The sidecar's ``filamentRemap`` (upstream a3c33cc), field for field: ``old_to_new`` has the new
    slot (from 1) of every old slot; every other list has one entry per NEW slot – its colour, whether
    it is a mix, and a mix's components, ratios, gradient, gradient range and curve as the project
    writes them. The sidecar hands it to the CLI's ``--old-to-new-filament-map``.
    """

    old_to_new: tuple[int, ...]
    colours: tuple[str, ...]
    is_mixed: tuple[bool, ...]
    components: tuple[str, ...]
    ratios: tuple[str, ...]
    gradient: tuple[bool, ...]
    gradient_range: tuple[str, ...]
    gradient_curve: tuple[str, ...]

    def __post_init__(self) -> None:
        slots = len(self.colours)
        lists = (self.is_mixed, self.components, self.ratios, self.gradient, self.gradient_range, self.gradient_curve)
        if any(len(values) != slots for values in lists):
            raise ValueError(f"every per-slot list of a filament remap needs {slots} entries")
        if not all(1 <= new <= slots for new in self.old_to_new):
            raise ValueError(f"a filament remap maps every old slot to 1..{slots}")

    def to_json(self) -> str:
        """The sidecar's ``filamentRemap`` form field."""
        return json.dumps(
            {
                "oldToNew": list(self.old_to_new),
                "colours": list(self.colours),
                "isMixed": list(self.is_mixed),
                "components": list(self.components),
                "ratios": list(self.ratios),
                "gradient": list(self.gradient),
                "gradientRange": list(self.gradient_range),
                "gradientCurve": list(self.gradient_curve),
            }
        )


def sidecar_version_of(health_body: object) -> SidecarVersion | None:
    """The sidecar's code version from its ``/health`` body, or None when it states none.

    ``apiVersion`` is the version. An image older than it says a whole number N
    instead (``sidecarVersion``, 1 to 9), which is 1.N.0; a newer one keeps that
    number at 10 for a BamDude that reads nothing else.

    None is an ANSWER, not a failure: every image built before the version
    existed says nothing, and is therefore older than any version we can need.
    Anything that is not x.y.z or a whole positive number is a body we do not
    understand, and guessing "new enough" from it would hide the advice.
    """
    if not isinstance(health_body, dict):
        return None
    if "apiVersion" in health_body:
        return SidecarVersion.parse(health_body["apiVersion"])
    number = health_body.get("sidecarVersion")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        return None
    return SidecarVersion(1, number)


def sidecar_facts(health_body: object) -> dict[str, str | None]:
    """What a sidecar says of itself, for a person to read: its code version, the Node.js it runs on
    and the commit its image was built from. None where it says nothing, or something else."""
    body = health_body if isinstance(health_body, dict) else {}
    version, node, commit = sidecar_version_of(body), SidecarVersion.parse(body.get("nodeVersion")), body.get("commit")
    return {
        "sidecar_version": str(version) if version else None,
        "sidecar_node_version": str(node) if node else None,
        "sidecar_commit": commit if isinstance(commit, str) and _COMMIT.fullmatch(commit) else None,
    }


def sidecar_is_outdated(version: SidecarVersion | None) -> bool:
    """Whether a sidecar of this code version is older than this backend needs."""
    return version is None or version < REQUIRED_SIDECAR_VERSION


# Fallback for callers with no DB session to read the setting from (and for
# tests). The user-facing value is ``slicer_stall_timeout_minutes`` under
# Settings → Slicing.
DEFAULT_SLICE_STALL_TIMEOUT_SECONDS = 15 * 60.0

# How often the progress poller ticks — and therefore the granularity of the
# stall check, since a missed tick is exactly what the stall clock counts.
_PROGRESS_POLL_INTERVAL = 1.0


async def get_stall_timeout_seconds(db) -> float:
    """Read ``slicer_stall_timeout_minutes`` (Settings → Slicing).

    Falls back to the default on anything unparseable rather than raising: a
    settings row nobody can explain must not be the reason a print does not
    happen.
    """
    from backend.app.api.routes.settings import get_setting

    try:
        raw = await get_setting(db, "slicer_stall_timeout_minutes")
    except Exception:
        return DEFAULT_SLICE_STALL_TIMEOUT_SECONDS
    try:
        minutes = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_SLICE_STALL_TIMEOUT_SECONDS
    if minutes < 1:
        return DEFAULT_SLICE_STALL_TIMEOUT_SECONDS
    return float(minutes) * 60.0


def set_shared_http_client(client: httpx.AsyncClient | None) -> None:
    """Register an app-scoped client so per-request services can pool transport.

    Slicing uses a 300 s default timeout (vs cloud's 30 s) so a dedicated
    pool is wired in lifespan with the bigger budget. Per-request callers
    can also pass their own client; the shared one is just the default.
    """
    global _shared_http_client
    _shared_http_client = client


def _format_sidecar_error(response: httpx.Response) -> str:
    """Build a human-readable error string from a slicer-API 4xx/5xx response.

    Tries known JSON shapes in order, then falls back to a stripped
    text/HTML body. Limits to 500 chars so a CLI stderr dump can't blow up
    a notification toast.

    JSON shapes handled:

    - ``AppError`` middleware (our own): ``{"message": "...", "details": "..."}``.
      ``details`` carries the CLI stderr / ``error_string`` for slice
      failures and is the actual cause; ``message`` is the user-facing
      headline. Both are joined with " — " when present.
    - Express default 404 / generic: ``{"error": "..."}`` or ``{"detail": "..."}``.
    - Validator errors: ``{"errors": [...]}`` joined with "; ".

    Non-JSON shapes:

    - HTML (Express default ``Cannot POST /...`` page): tags stripped,
      whitespace collapsed.
    - Plain text: passed through.
    """
    try:
        payload = response.json()
    except Exception:
        return _strip_html(response.text)[:500] or f"HTTP {response.status_code}"

    if isinstance(payload, dict):
        message = (payload.get("message") or "").strip()
        details = (payload.get("details") or "").strip()
        if message and details:
            return f"{message} – {details}"[:500]
        if message or details:
            return (message or details)[:500]
        for key in ("error", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:500]
        errors = payload.get("errors")
        if isinstance(errors, list) and errors:
            parts = [str(e).strip() for e in errors if str(e).strip()]
            if parts:
                return "; ".join(parts)[:500]
        return f"HTTP {response.status_code}"
    if isinstance(payload, list) and payload:
        return "; ".join(str(p) for p in payload)[:500]
    return str(payload)[:500] or f"HTTP {response.status_code}"


# ``error`` of the sidecar's refusal for a preset it cannot resolve
# (``presetUnresolved`` in the fork's ``profile-resolver.ts``).
_PRESET_UNRESOLVED = "preset_unresolved"


def _preset_unresolved_payload(response: httpx.Response) -> dict | None:
    """The sidecar's ``preset_unresolved`` answer, or None for any other response."""
    if response.status_code != 422:
        return None
    try:
        payload = response.json()
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("error") != _PRESET_UNRESOLVED:
        return None
    parent = payload.get("missing_parent")
    if not isinstance(parent, str) or not parent:
        return None
    return payload


def _raise_if_preset_unresolved(response: httpx.Response, *, installed: bool = False) -> None:
    """Refuse the slice in words the operator can act on.

    ⚠️ The sidecar's own ``message`` is not forwarded: it is English, written
    for a log, and would reach the Slice dialog untranslated inside "Slicer
    rejected input (422): …". The sentences below are catalog entries
    (``api_errors_uk.json``), built from the answer's FIELDS — never by
    parsing its text.
    """
    payload = _preset_unresolved_payload(response)
    if payload is None:
        return
    parent = payload["missing_parent"]
    preset = payload.get("preset")
    preset = preset if isinstance(preset, str) and preset else None
    category = payload.get("category")
    category = category if isinstance(category, str) else None
    if preset is None or preset == parent:
        # A "Standard" pick is a stub naming the stock preset twice, so the
        # preset itself is what this slicer does not have.
        raise SlicerPresetUnresolvedError(
            f"The preset '{parent}' is not among the profiles of the slicer on this computer, so nothing was "
            "sliced. Pick another preset, or update the slicer if it belongs to a newer version."
            if installed
            else f"The preset '{parent}' is not among the slicer's profiles, so nothing was sliced. "
            "Pick another preset, or rebuild the slicer containers if it belongs to a newer slicer version.",
            preset=preset,
            missing_parent=parent,
            category=category,
        )
    raise SlicerPresetUnresolvedError(
        f"The preset '{preset}' cannot be sliced: its parent preset '{parent}' is not among the profiles of the "
        "slicer on this computer, so nothing was sliced. Pick another preset, or update the slicer if the parent "
        "belongs to a newer version."
        if installed
        else f"The preset '{preset}' cannot be sliced: its parent preset '{parent}' is not among the slicer's "
        "profiles, so nothing was sliced. Pick another preset, or rebuild the slicer containers if the "
        "parent belongs to a newer slicer version.",
        preset=preset,
        missing_parent=parent,
        category=category,
    )


def _strip_html(text: str) -> str:
    """Crude HTML-to-text for the few Express default pages the sidecar emits.

    Express's missing-route handler returns an HTML page; passing that raw
    string into a UI toast looks broken. The pages are simple enough that
    a tag-strip + whitespace-collapse is sufficient — we don't pull in a
    real parser for an unhappy-path one-liner.
    """
    import re

    if not text:
        return ""
    no_tags = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", no_tags).strip()


def _guess_model_content_type(filename: str) -> str:
    lower = filename.lower()
    if lower.endswith(".stl"):
        return "model/stl"
    if lower.endswith(".3mf") or lower.endswith(".gcode.3mf"):
        return "model/3mf"
    if lower.endswith(".step") or lower.endswith(".stp"):
        return "model/step"
    return "application/octet-stream"


def _transport_error_reason(exc: httpx.RequestError) -> str:
    """Describe a transport failure, even when the exception carries no message.

    ⚠️ Several ``httpx.RequestError`` subclasses are raised with no args, so
    ``str(exc)`` is the empty string — which is how log lines came to read
    "Slicer sidecar unreachable:" with nothing after the colon. The class name
    is not much, but it separates a refused connection from a protocol error,
    and a line that names nothing is worth less than one that names the type.
    """
    return str(exc) or type(exc).__name__


# How the sidecar says "your model is bigger than my cap", across versions.
#
# ⚠️ Images built before the cap became reachable answer with multer's raw
# ``LIMIT_FILE_SIZE`` text under a **500** — ``MulterError`` is not the
# sidecar's ``AppError``, so its handler falls through to the default status —
# while current ones send a 413 naming the limit and the env var that raises
# it. Matching on TEXT rather than status covers both, and it matters because a
# 500 otherwise reads as a slicer crash and sends people off tuning reverse
# proxies that were never in the path.
#
# ⚠️ Deliberately specific: a proxy's own "413 Request Entity Too Large" must
# NOT match here — that one really is fixed at the proxy and has its own advice
# below.
_UPLOAD_TOO_LARGE_MARKERS = (
    "file too large",
    "upload limit",
    "max_model_upload_mb",
)

# A sidecar that names the knob is new enough to have one. Older ones only emit
# multer's bare "File too large", and for those the advice has to be "rebuild
# the image" — there is no variable to set.
_CONFIGURABLE_CAP_MARKERS = ("upload limit", "max_model_upload_mb")


#: The largest model the service of an installed slicer takes, as a sidecar's own default (local_slicer/generation).
INSTALLED_MODEL_LIMIT_MB = 512


def _upload_size_rejection(
    response: httpx.Response, model_size_bytes: int | None, *, installed: bool = False
) -> str | None:
    """An explanation if the sidecar refused the upload as oversized, else None.

    ⚠️ The 500 case is matched STRICTLY — the body has to be *only* multer's
    message — because a 500 is also how a genuine CLI failure arrives, and
    those must keep reaching the embedded-settings fallback. A CLI failure
    always carries the slicer's stderr in ``details``, so it never reduces to
    the bare string on its own.
    """
    detail = _format_sidecar_error(response)
    lowered = detail.lower()
    if response.status_code >= 500:
        if lowered.strip() != "file too large":
            return None
    elif not any(marker in lowered for marker in _UPLOAD_TOO_LARGE_MARKERS):
        return None

    size = f" ({model_size_bytes / (1024 * 1024):.0f} MB)" if model_size_bytes else ""
    if installed:
        return (
            f"The model file{size} is too large for the slicer on this computer: "
            f"BamDude hands it files of up to {INSTALLED_MODEL_LIMIT_MB} MB."
        )
    # Both variants must rule out the layers people reach for first, because
    # those are the ones that look like they should apply.
    if any(marker in lowered for marker in _CONFIGURABLE_CAP_MARKERS):
        return (
            f"The slicer sidecar refused the model file{size} as too large. The limit lives inside the sidecar "
            "container, so it is neither a BamDude setting nor a reverse-proxy one – raising "
            "'client_max_body_size' or a proxy body limit will not change it. Raise it by setting "
            f"MAX_MODEL_UPLOAD_MB in slicer-api/.env and rebuilding the service. Sidecar said: {detail}"
        )
    return (
        f"The slicer sidecar refused the model file{size} as too large. The limit lives inside the sidecar "
        "container, so it is neither a BamDude setting nor a reverse-proxy one – raising "
        "'client_max_body_size' or a proxy body limit will not change it. This sidecar image predates the "
        "reachable cap – rebuild it with 'cd slicer-api/ && docker compose --profile all build && docker "
        "compose --profile all up -d', which adds MAX_MODEL_UPLOAD_MB for going higher. "
        f"Sidecar said: {detail}"
    )


def _log_slice_request(filename: str, model_bytes: bytes, *, plate: int | None, profiles: int) -> None:
    """Record what is being sent to the sidecar, size included.

    ⚠️ Nothing logged the payload size, so a support bundle from a slice that
    died on an upload cap looked identical to one that died on a bad profile.
    One line per slice is cheap next to the operation it describes.
    """
    logger.info(
        "Slicing %s (%.1f MB) plate=%s with %d profile(s)",
        filename,
        len(model_bytes) / (1024 * 1024),
        # No plate: the sidecar slices plate 1 (``--slice 1``), not all (upstream #3797).
        "default (1)" if plate is None else plate,
        profiles,
    )


_CLI_REFUSED = "cli_refused"
_DECIMAL = re.compile(r"-?\d+")


def _sendable(value: object) -> str | None:
    """``value`` when it is a string, a lone surrogate replaced by U+FFFD; else None."""
    if not isinstance(value, str):
        return None
    return value.encode("utf-8", "surrogatepass").decode("utf-8", "replace")


def _raise_if_cli_refused(response: httpx.Response, *, plate: int | None, name_plate: bool) -> None:
    """Say a refusal the sidecar (7) answered by the CLI's number by our sentence.

    Any field that does not read as the sidecar writes it (a decimal string for
    the number and the plate) leaves the answer to the plain 5xx branch, as an
    older sidecar's. The plate is named only when the caller asks
    (``name_plate``: a person sliced all plates) and it is known: the plate
    this call sent when it sent one (a one-plate call is refused only for that
    plate), else the CLI's; never "Plate 0". ``CLI_FILAMENT_CAN_NOT_MAP`` under
    a manual map records a filament's number in ``plate_index`` (both pinned
    slicers shadow the plate's loop variable), so a whole-project call names no
    plate for it. A lone surrogate (a sidecar that cut its words inside an
    astral character) becomes U+FFFD, or the sentence could not be sent.
    """
    try:
        payload = response.json()
    except Exception:
        return
    if not isinstance(payload, dict) or payload.get("error") != _CLI_REFUSED:
        return
    code, plate_index = payload.get("return_code"), payload.get("plate_index")
    if not (isinstance(code, str) and _DECIMAL.fullmatch(code)):
        return
    if not (isinstance(plate_index, str) and _DECIMAL.fullmatch(plate_index)):
        return
    slicer = _sendable(payload.get("slicer")) or ""
    slicer_text = _sendable(payload.get("error_string")) or ""
    diagnostic = _sendable(payload.get("diagnostic"))
    details = _sendable(payload.get("details")) or ""
    named = None
    if name_plate:
        if plate is not None and plate >= 1:
            named = plate
        elif int(plate_index) >= 1 and constant_name(slicer, int(code)) != "CLI_FILAMENT_CAN_NOT_MAP":
            named = int(plate_index)
    raise SlicerCliRefusal(
        compose_refusal(
            slicer=slicer,
            code=int(code),
            plate=named,
            slicer_text=slicer_text,
            diagnostic=diagnostic,
        ),
        code=int(code),
        plate=int(plate_index),
        slicer=slicer,
        slicer_text=slicer_text,
        diagnostic=diagnostic,
        cli_output=details,
    )


def _handle_slice_response(
    response: httpx.Response,
    *,
    export_3mf: bool,
    model_size_bytes: int | None = None,
    plate: int | None = None,
    name_plate: bool = False,
    installed: bool = False,
) -> SliceResult:
    """Turn a sidecar ``/slice`` response into a validated ``SliceResult``.

    Shared by ``slice_with_profiles`` / ``slice_without_profiles``: the two had
    byte-identical status handling, and a check added to one of them would
    otherwise silently not apply to the other.

    Beyond the status code, this refuses **HTTP 200 carrying a body that is not
    a slice** (upstream #2671). A stock or misconfigured sidecar, a reverse
    proxy interstitial, a truncated response, or an OrcaSlicer/BambuStudio CLI
    that crashed without writing output all return 200 with a few bytes. Those
    bytes used to be written out as a ``.gcode.3mf``, stored as a valid sliced
    file — the 3MF parse failure was swallowed as "no thumbnail" — then queued
    and FTP'd, so the failure surfaced at the printer rather than at the slice.

    This is the same rule the rest of the pipeline already holds: ``archive.py``
    ZIP-validates a 3MF after copying it, and the virtual printer's ``cmd_STOR``
    ZIP-validates before ACKing an upload. The slice path was the one place that
    took bytes on trust.

    Raises:
        SlicerPresetUnresolvedError: the sidecar could not complete a preset's
            ``inherits`` chain and refused to slice on its defaults.
        SlicerInputError: 4xx from the sidecar, including a proxy's 413.
        SlicerCliRefusal: 5xx the sidecar (7) answered with the CLI's number;
            ``plate`` (the plate this call sent) and ``name_plate`` decide
            whether the sentence names a plate.
        SlicerApiServerError: 5xx, or a 2xx whose body is not a valid 3MF.
    """
    if response.status_code >= 400:
        # The toast-facing message is capped at 500 chars by
        # _format_sidecar_error, which buries the real CLI cause when
        # the slicer dumps a long stdout. Log the full body here so
        # the backend console always has the un-truncated failure.
        logger.error(
            "slicer sidecar %d body (full): %s",
            response.status_code,
            response.text[:8000],
        )
    # ⚠️ Checked ahead of the status branches: the same rejection arrives as a
    # 500 from older sidecars and a 413 from newer ones. And raising
    # SlicerInputError rather than SlicerApiServerError is what stops the
    # library route retrying the identical oversized upload with embedded
    # settings — a second slow conversion for a guaranteed same answer.
    oversized = _upload_size_rejection(response, model_size_bytes, installed=installed)
    if oversized:
        raise SlicerInputError(oversized)
    _raise_if_preset_unresolved(response, installed=installed)
    if response.status_code == 413:
        # A 413 almost never comes from the slicer itself — it is a reverse
        # proxy capping the multipart upload (model + profiles). Name the layer
        # that actually has the setting, or the user tunes the wrong one.
        raise SlicerInputError(
            "The slice request was rejected as too large (HTTP 413). A reverse proxy "
            "in front of the slicer sidecar is capping the request body – raise "
            "'client_max_body_size' (nginx/SWAG) or the equivalent on the proxy that "
            "sits directly in front of the sidecar, then reload it. If the sidecar is "
            "behind Cloudflare, note its request-size cap."
        )
    if response.status_code >= 500:
        _raise_if_cli_refused(response, plate=plate, name_plate=name_plate)
        raise SlicerApiServerError(f"Slicer CLI failed ({response.status_code}): {_format_sidecar_error(response)}")
    if response.status_code >= 400:
        raise SlicerInputError(f"Slicer rejected input ({response.status_code}): {_format_sidecar_error(response)}")

    content = response.content
    if export_3mf and not zipfile.is_zipfile(io.BytesIO(content)):
        # Only a small body is worth quoting back; a large non-ZIP blob is
        # noise in a toast and is already in the log above when it was a 4xx.
        detail = _format_sidecar_error(response) if len(content) <= 500 else ""
        if installed:
            raise SlicerApiServerError(
                f"The slicer on this computer returned a file that is not a valid 3MF ({len(content)} bytes). "
                "Usually it ended without writing its result; slice again."
            )
        raise SlicerApiServerError(
            f"Slicer sidecar returned HTTP {response.status_code} but the body is not a valid "
            f"3MF ({len(content)} bytes). This usually means a misconfigured sidecar, an "
            f"OrcaSlicer/BambuStudio CLI crash producing no output, or a reverse proxy returning "
            f"an error page or truncating the response – verify the sidecar URL and any proxy in "
            f"front of it." + (f" Body: {detail}" if detail else "")
        )

    return SliceResult(
        content=content,
        print_time_seconds=_safe_int(response.headers.get("x-print-time-seconds")),
        filament_used_g=_safe_float(response.headers.get("x-filament-used-g")),
        filament_used_mm=_safe_float(response.headers.get("x-filament-used-mm")),
    )


class _Liveness:
    """Tracks when the slicer last showed a sign of life.

    :attr:`deadline` is what a slice waits against, and it moves forward on
    every genuine progress update — so a slice fails after this much *silence*,
    however long the whole thing has been running (#2730).

    :attr:`progress_supported` stays False for a sidecar that never answers the
    progress endpoint. Those give us nothing to judge liveness by, so the caller
    treats the same window as a total-elapsed ceiling instead of pretending a
    stall can be detected.
    """

    def __init__(self, window_seconds: float, poll_interval: float = _PROGRESS_POLL_INTERVAL) -> None:
        # Liveness can only be observed as often as the poller ticks, so a
        # window shorter than a few ticks would expire in the gap between two
        # polls and fail every slice instantly, however healthy. The settings
        # schema floors the user-facing value at a minute; this guards the
        # constructor, which tests and any future caller can pass anything.
        self.window_seconds = max(window_seconds, poll_interval * 3)
        self.progress_supported = False
        self.started_at = time.monotonic()
        self._last_alive = self.started_at

    def saw_progress_endpoint(self) -> None:
        self.progress_supported = True

    def mark_alive(self) -> None:
        self._last_alive = time.monotonic()

    @property
    def deadline(self) -> float:
        """Monotonic time at which we stop waiting."""
        base = self._last_alive if self.progress_supported else self.started_at
        return base + self.window_seconds

    def silent_for(self) -> float:
        return time.monotonic() - self._last_alive

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at

    def timeout_message(self, *, installed: bool = False) -> str:
        minutes = self.window_seconds / 60
        if self.progress_supported:
            return (
                f"The slicer stopped reporting progress for {minutes:.0f} minutes "
                f"(slicing had been running for {self.elapsed() / 60:.0f} minutes). "
                "Raise 'Slicer stall timeout' under Settings → Slicing if this model "
                "legitimately needs longer between progress updates."
            )
        if installed:
            return (
                f"Slicing did not finish within {minutes:.0f} minutes. The slicer on this computer does not report "
                "its progress, so the whole slice is timed. Raise 'Slicer stall timeout' under Settings → Slicing "
                "if the model needs longer."
            )
        return (
            f"Slicing did not finish within {minutes:.0f} minutes, and this sidecar does not "
            "report progress, so there was no way to tell a slow model from a stalled one. "
            "Raise 'Slicer stall timeout' under Settings → Slicing, or update the "
            "sidecar to a version that reports progress."
        )


class SlicerApiService:
    """Talks to an OrcaSlicer / BambuStudio API sidecar."""

    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = DEFAULT_SLICE_STALL_TIMEOUT_SECONDS,
        installed: bool = False,
    ) -> None:
        """``timeout_seconds`` bounds *silence*, not total slicing time (#2730).

        While a slice runs we poll the sidecar's progress channel once a second,
        which is what lets us tell a model that is merely slow from one that has
        stopped: the clock resets on every progress update and only runs out
        when the slicer has said nothing for this long. A heavy model that keeps
        reporting runs to completion however long it takes.

        A sidecar too old to report progress offers no liveness signal, so for
        those the same number bounds total elapsed time — the old behaviour,
        configurable and no longer five minutes flat.
        """
        self.base_url = base_url.rstrip("/")
        #: A slicer installed on this computer, not a sidecar: there are no containers to rebuild.
        self.installed = installed
        self.timeout_seconds = timeout_seconds
        # Instance-level so a test can compress the timing; production always
        # uses the module default.
        self.progress_poll_interval = _PROGRESS_POLL_INTERVAL
        if client is not None:
            self._client = client
            self._owns_client = False
        elif _shared_http_client is not None:
            self._client = _shared_http_client
            self._owns_client = False
        else:
            # NOT ``timeout_seconds``: since #2730 that number bounds silence
            # between progress updates, not any single HTTP phase. Every call
            # this service makes passes its own explicit timeout, so this is
            # only a floor for anything added later — and a 15-minute connect
            # timeout would be the wrong floor.
            self._client = httpx.AsyncClient(timeout=30.0)
            self._owns_client = True

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "SlicerApiService":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    def _raise_unreachable(self, exc: httpx.RequestError) -> NoReturn:
        reason = _transport_error_reason(exc)
        if self.installed:
            raise SlicerApiUnavailableError(f"The slicer on this computer does not answer: {reason}") from exc
        raise SlicerApiUnavailableError(f"Slicer sidecar unreachable: {reason}") from exc

    def _raise_refused(self, path: str, response: httpx.Response) -> NoReturn:
        if self.installed:
            raise SlicerApiUnavailableError(f"The slicer on this computer answered {response.status_code} to {path}")
        raise SlicerApiUnavailableError(f"Slicer sidecar {path} returned {response.status_code}")

    async def health(self) -> dict:
        """``GET /health`` — used to surface a clear "sidecar offline" error
        before accepting a slice request from the user."""
        try:
            response = await self._client.get(f"{self.base_url}/health", timeout=10.0)
        except httpx.RequestError as exc:
            self._raise_unreachable(exc)
        if response.status_code >= 400:
            self._raise_refused("/health", response)
        return response.json()

    async def health_version(self, timeout: float = 10.0) -> tuple[bool, SidecarVersion | None]:
        """Whether ``/health`` answered, and the sidecar's code version it names.

        A JSON body is an answer whatever its status: the sidecar answers 503 with its
        version when the slicer's own ``--help`` did not finish in its 5 s, and
        the farm waits 10 s for that answer. A body without a version is an answer from a
        sidecar older than any version we name. A transport error, a timeout, or a body that
        is not JSON is no answer: ``(False, None)``.
        """
        try:
            response = await self._client.get(f"{self.base_url}/health", timeout=timeout)
        except httpx.RequestError as exc:
            logger.warning("Slicer sidecar /health did not answer: %s", _transport_error_reason(exc))
            return False, None
        try:
            body = response.json()
        except ValueError:
            logger.warning("Slicer sidecar /health answered %s with a body that is not JSON", response.status_code)
            return False, None
        return True, sidecar_version_of(body)

    async def progress(self, request_id: str) -> dict | None:
        """The slicer's latest words about a running slice, or None when there are none."""
        try:
            response = await self._client.get(f"{self.base_url}/slice/progress/{request_id}", timeout=5.0)
            if response.status_code == 404:
                return None
            return response.json()
        except (httpx.RequestError, ValueError) as exc:
            raise SlicerApiUnavailableError(f"The slicer's progress could not be read: {type(exc).__name__}") from exc

    async def list_bundled_profiles(self) -> dict:
        """``GET /profiles/bundled`` — return the slicer's stock profiles by slot.

        Powers the "Standard" tier of BamDude's SliceModal preset dropdowns.
        The sidecar walks the slicer's read-only ``resources/profiles/BBL/``
        tree and returns ``{printer, process, filament}`` arrays of
        ``{name, base_id}`` (alphabetised, instantiable presets only —
        abstract bases like ``fdm_filament_pla`` are filtered out by the
        sidecar).

        Returns an empty-shaped dict when the sidecar is unreachable so the
        unified-presets endpoint can degrade to "no standard tier" without
        crashing the modal — cloud + local-imported profiles still render.
        """
        try:
            response = await self._client.get(f"{self.base_url}/profiles/bundled", timeout=10.0)
        except httpx.RequestError as exc:
            self._raise_unreachable(exc)
        if response.status_code >= 400:
            self._raise_refused("/profiles/bundled", response)
        return response.json()

    async def _poll_progress(
        self,
        request_id: str,
        on_progress: Callable[[dict], None],
        *,
        liveness: "_Liveness | None" = None,
    ) -> None:
        """Poll the sidecar's progress endpoint at ~1 Hz and forward each
        snapshot to ``on_progress``. Runs until cancelled.

        With ``liveness`` supplied this doubles as the stall watchdog: every 200
        carrying a *changed* payload marks the slicer alive, which is what keeps
        the slice's deadline moving (#2730). An unchanged payload deliberately
        does not count — the sidecar re-serves its last snapshot on every poll,
        so treating a repeat as progress would leave the watchdog unable to
        detect a stall at all.

        4xx is NOT treated as terminal: the FIRST poll fires the moment
        the slice POST is sent, which can be milliseconds before the
        request actually lands on the sidecar and ``progressStore.start()``
        runs — so a fresh request legitimately returns 404 for the first
        tick or two. Bailing on the first 404 (the original implementation)
        meant we'd quit before progress could ever arrive. The polling
        task is cancelled by the outer slice request anyway, so a
        sustained 404 (older sidecar without progress support, or post-
        slice grace expiry) just costs a few wasted GETs that the cancel
        will stop. Network errors and non-JSON 5xx are swallowed; the
        next tick retries.
        """
        url = f"{self.base_url}/slice/progress/{request_id}"
        last_payload: dict | None = None
        while True:
            try:
                response = await self._client.get(url, timeout=5.0)
                if response.status_code == 200:
                    payload = response.json()
                    if isinstance(payload, dict):
                        if liveness is not None:
                            liveness.saw_progress_endpoint()
                            if payload != last_payload:
                                liveness.mark_alive()
                        last_payload = payload
                        on_progress(payload)
                # 404 / other 4xx = no progress available (yet, or ever
                # for older sidecars). Keep polling — the outer slice
                # request will cancel this task on completion.
            except (httpx.RequestError, ValueError):
                # ValueError covers JSONDecodeError when the sidecar
                # returns a non-JSON 5xx. Don't crash the poller.
                pass
            try:
                await asyncio.sleep(self.progress_poll_interval)
            except asyncio.CancelledError:
                return

    async def _post_slice(self, *, request_id: str | None, **sent) -> httpx.Response:
        """``POST /slice``. On a slicer installed here its start and end are in our log: the service's own is not kept."""
        if not self.installed:
            return await self._supervised_slice(request_id=request_id, **sent)
        name, began, outcome = request_id or "without an id", time.monotonic(), "cancelled"
        logger.info("Slice %s: started on the slicer installed on this computer", name)
        try:
            response = await self._supervised_slice(request_id=request_id, **sent)
            outcome = f"answered {response.status_code}"
            return response
        except SlicerApiError as exc:
            outcome = type(exc).__name__
            raise
        finally:
            logger.info("Slice %s: %s after %.1f s", name, outcome, time.monotonic() - began)

    async def _supervised_slice(
        self,
        *,
        files: dict,
        data: dict,
        request_id: str | None,
        on_progress: Callable[[dict], None] | None,
    ) -> httpx.Response:
        """``POST /slice``, supervised by the progress channel rather than a clock.

        This used to be a plain ``httpx`` call with a flat 300 s timeout applied
        to every phase alike. A genuinely heavy model hit that ceiling while it
        was still slicing perfectly happily, and because ``httpx.ReadTimeout``
        is a ``RequestError`` it surfaced as "Slicer sidecar unreachable" — all
        while we were polling the progress endpoint once a second and could see
        the thing working.

        So the read timeout comes off the HTTP call and the poller supervises
        instead. Connect and pool keep short timeouts: a sidecar that will not
        accept a connection at all *is* unreachable, and should say so quickly.
        """
        liveness = _Liveness(self.timeout_seconds, self.progress_poll_interval)

        # Poll whenever there is a request_id, even when the caller wants no
        # progress callbacks: the poll is what makes stall detection possible at
        # all, and one GET per second is cheaper than a wrongly-cancelled slice.
        progress_task: asyncio.Task | None = None
        if request_id is not None:
            progress_task = asyncio.create_task(
                self._poll_progress(request_id, on_progress or (lambda _payload: None), liveness=liveness),
                name=f"slicer-progress-{request_id}",
            )

        post_task = asyncio.create_task(
            self._client.post(
                f"{self.base_url}/slice",
                files=files,
                data=data,
                timeout=httpx.Timeout(connect=30.0, read=None, write=None, pool=30.0),
            ),
            name="slicer-slice-post",
        )

        try:
            while True:
                remaining = liveness.deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning(
                        "Slice abandoned after %.0fs (silent for %.0fs, progress channel %s)",
                        liveness.elapsed(),
                        liveness.silent_for(),
                        "available" if liveness.progress_supported else "unavailable",
                    )
                    raise SlicerTimeoutError(liveness.timeout_message(installed=self.installed))
                # Re-check at poll granularity so a progress update landing
                # mid-wait extends the deadline promptly.
                done, _pending = await asyncio.wait({post_task}, timeout=min(remaining, self.progress_poll_interval))
                if post_task in done:
                    break
        finally:
            if progress_task is not None:
                progress_task.cancel()
            # Our own caller was cancelled: the closed connection is what tells the
            # slicer's service that nobody waits. A no-op once it has answered.
            post_task.cancel()
            # Await both so neither is left pending — a cancelled POST still
            # needs its connection released back to the pool.
            await asyncio.gather(post_task, progress_task or asyncio.sleep(0), return_exceptions=True)

        try:
            return post_task.result()
        except httpx.RequestError as exc:
            self._raise_unreachable(exc)

    async def resolve_profile(self, profile_json: str, category: str) -> "ResolvedProfile":
        """``POST /profiles/resolve`` — flatten a preset's ``inherits:`` chain.

        Returns the effective key/value map the slicer would actually use, so
        the slice dialog's settings panel can show a preset's REAL values rather
        than the option schema's compiled-in defaults. A "Standard" pick is only
        an ``{inherits: ...}`` stub on our side; everything else it sets lives in
        the sidecar's bundled profiles.

        ⚠️ Deliberately asks the SIDECAR rather than resolving locally. We have
        our own ``inherits:`` resolver, but it walks OrcaSlicer's *published*
        profile tree, which is not necessarily the one baked into the running
        sidecar image — values from it would look authoritative and could
        quietly disagree with what actually gets sliced.

        Genuine transport failures still raise; everything else comes back as a
        reason.
        """
        try:
            payload = json.loads(profile_json)
        except json.JSONDecodeError:
            logger.warning("Cannot resolve %s preset: content is not valid JSON", category)
            return ResolvedProfile(None, "preset_unresolved")

        try:
            response = await self._client.post(
                f"{self.base_url}/profiles/resolve",
                json={"category": category, "profile": payload},
                timeout=15.0,
            )
        except httpx.RequestError as exc:
            self._raise_unreachable(exc)

        if response.status_code == 404:
            # ⚠️ Sidecar predates the endpoint. Not an error, and specifically
            # NOT the same as a broken one — this is the case with a fix the
            # user can act on.
            logger.info("Slicer sidecar has no /profiles/resolve; falling back to schema defaults")
            return ResolvedProfile(None, "sidecar_outdated")
        if _preset_unresolved_payload(response) is not None:
            # The sidecar answered, and the answer is about the PRESET: its
            # parent is not in this image's profiles. Not a sidecar failure.
            logger.info("Slicer sidecar cannot resolve the %s preset: %s", category, _format_sidecar_error(response))
            return ResolvedProfile(None, "preset_unresolved")
        if response.status_code >= 400:
            logger.warning(
                "Slicer sidecar /profiles/resolve returned %s: %s",
                response.status_code,
                _format_sidecar_error(response),
            )
            return ResolvedProfile(None, "sidecar_unavailable")

        try:
            body = response.json()
        except ValueError:
            # A 200 that is not JSON (a proxy's page) says nothing about the preset.
            body = None
        resolved = body.get("profile") if isinstance(body, dict) else None
        if not isinstance(resolved, dict):
            logger.warning("Slicer sidecar /profiles/resolve returned no profile object")
            return ResolvedProfile(None, "sidecar_unavailable")
        return ResolvedProfile(resolved, "ok")

    async def slice_with_profiles(
        self,
        *,
        model_bytes: bytes,
        model_filename: str,
        printer_profile_json: str,
        process_profile_json: str,
        filament_profile_jsons: list[str],
        plate: int | None = None,
        export_3mf: bool = False,
        arrange: bool = False,
        orient: bool = False,
        bed_type: str | None = None,
        request_id: str | None = None,
        on_progress: Callable[[dict], None] | None = None,
        filament_map: list[int] | None = None,
        nozzle_volume_type: list[str] | None = None,
        hotend_rack: "HotendRack | None" = None,
        name_plate: bool = False,
    ) -> SliceResult:
        """``POST /slice`` with model + printer/process/filament profiles.

        ``filament_map`` (slicer extruder per filament, from 1), ``nozzle_volume_type``
        (a flow name per extruder) and ``hotend_rack`` (a direct rack's hotends and the
        one each filament is cut for, in place of the flow) come from the nozzle plan (``services/slice_nozzle_plan``); None sends no field.

        ``filament_profile_jsons`` is plate-slot-ordered: index 0 is the
        profile for slot 1, etc. Single-color callers pass a one-element
        list. Multiple ``filamentProfile`` parts are sent as a repeated
        form field — the sidecar's routes take up to 32 (version 6, a Bambu
        Studio project's physical filaments; an older one 16) and the
        slicing service joins them as semicolon-separated
        ``--load-filaments`` for the OrcaSlicer / BambuStudio CLI.

        ``request_id``: when supplied, the sidecar wires ``--pipe`` to a
        per-request FIFO and publishes structured JSON progress events to
        its in-memory ProgressStore under this id. BamDude's slice
        dispatch polls ``GET /slice/progress/{request_id}`` in parallel
        to drive the live-progress toast.

        Raises:
            SlicerInputError: 4xx from sidecar (caller-supplied input is bad).
            SlicerApiServerError: 5xx from sidecar (slicer CLI failure).
            SlicerApiUnavailableError: connection error.
        """
        # httpx supports repeated multipart fields when ``files`` is a list of
        # tuples — using the dict form would silently overwrite duplicate
        # keys and ship only the last filament profile.
        files: list[tuple[str, tuple[str, bytes, str]]] = [
            ("file", (model_filename, model_bytes, _guess_model_content_type(model_filename))),
            (
                "printerProfile",
                ("printer.json", printer_profile_json.encode("utf-8"), "application/json"),
            ),
            (
                "presetProfile",
                ("preset.json", process_profile_json.encode("utf-8"), "application/json"),
            ),
        ]
        for idx, fjson in enumerate(filament_profile_jsons):
            files.append(
                (
                    "filamentProfile",
                    (f"filament_{idx + 1}.json", fjson.encode("utf-8"), "application/json"),
                )
            )

        data: dict[str, str] = {}
        if plate is not None:
            data["plate"] = str(plate)
        if export_3mf:
            data["exportType"] = "3mf"
        _add_layout_flags(data, arrange=arrange, orient=orient)
        if bed_type is not None:
            # Sidecar's ``SlicingSettings.bedType`` → ``--curr-bed-type`` CLI
            # arg. Empty string falls back to slicer-internal default, so we
            # only set the field when the caller passed a real value.
            data["bedType"] = bed_type
        if request_id is not None:
            data["requestId"] = request_id
        if filament_map is not None:
            data["filamentMap"] = ",".join(str(entry) for entry in filament_map)
        if nozzle_volume_type is not None:
            data["nozzleVolumeType"] = ",".join(nozzle_volume_type)
        if hotend_rack is not None:
            data["extruderNozzleCount"] = str(len(hotend_rack.volume_types))
            data["extruderNozzleVolumeType"] = ",".join(hotend_rack.volume_types)
            data["extruderNozzleDiameter"] = ",".join(hotend_rack.diameters)
            if hotend_rack.filaments is not None:
                data["filamentNozzleMap"] = ",".join(str(hotend) for hotend in hotend_rack.filaments)

        # When the caller supplied a request_id, kick off a parallel poller
        # that reads the sidecar's --pipe-fed progress endpoint and surfaces
        # structured updates via on_progress. Uses a short-tick poll (1 s)
        # since the slicer emits stage changes several times per minute on
        # complex models.
        _log_slice_request(model_filename, model_bytes, plate=plate, profiles=len(filament_profile_jsons) + 2)
        response = await self._post_slice(files=files, data=data, request_id=request_id, on_progress=on_progress)
        return _handle_slice_response(
            response,
            installed=self.installed,
            export_3mf=export_3mf,
            model_size_bytes=len(model_bytes),
            plate=plate,
            name_plate=name_plate,
        )

    async def slice_without_profiles(
        self,
        *,
        model_bytes: bytes,
        model_filename: str,
        plate: int | None = None,
        export_3mf: bool = False,
        arrange: bool = False,
        orient: bool = False,
        bed_type: str | None = None,
        request_id: str | None = None,
        on_progress: Callable[[dict], None] | None = None,
        name_plate: bool = False,
    ) -> SliceResult:
        """``POST /slice`` with only the model file and no profile triplet.

        ⚠️ ``arrange`` / ``orient`` mean the same here as on
        ``slice_with_profiles``: they are CLI actions applied to the loaded
        geometry, independent of where the print config came from. Both paths
        accept them so a per-slice choice survives the embedded-settings route
        and the segfault fallback. The filament-discovery preview leaves them
        off — moving objects there would change nothing about which slots the
        plate consumes.

        For 3MF inputs this lets the slicer fall back on the file's embedded
        ``Metadata/project_settings.config``. Used as a fallback when
        :meth:`slice_with_profiles` triggers a CLI segfault or other 5xx —
        complex H2D / multi-extruder models hit upstream bugs in both the
        OrcaSlicer and BambuStudio CLIs when invoked via ``--load-settings``.

        Also used by the SliceModal's per-plate filament discovery path:
        for an unsliced project file we run a real preview slice via the
        sidecar to find which AMS slots the picked plate consumes. The
        ``request_id`` parameter routes the sidecar's --pipe progress
        events to the ProgressStore so the modal's inline spinner +
        toast can show "Generating G-code (75%)" for that preview as
        well.
        """
        files = {
            "file": (model_filename, model_bytes, _guess_model_content_type(model_filename)),
        }
        data: dict[str, str] = {}
        if plate is not None:
            data["plate"] = str(plate)
        if export_3mf:
            data["exportType"] = "3mf"
        _add_layout_flags(data, arrange=arrange, orient=orient)
        if bed_type is not None:
            data["bedType"] = bed_type
        if request_id is not None:
            data["requestId"] = request_id

        _log_slice_request(model_filename, model_bytes, plate=plate, profiles=0)
        response = await self._post_slice(files=files, data=data, request_id=request_id, on_progress=on_progress)
        return _handle_slice_response(
            response,
            installed=self.installed,
            export_3mf=export_3mf,
            model_size_bytes=len(model_bytes),
            plate=plate,
            name_plate=name_plate,
        )

    async def remap_filaments(
        self,
        model_bytes: bytes,
        filename: str,
        *,
        printer_json: str,
        process_json: str,
        filament_jsons: list[str],
        remap: FilamentRemap,
    ) -> bytes:
        """The project renumbered by Bambu Studio's own remap, not sliced (``noSlice``, sidecar 6).

        ``filament_jsons`` are the profiles of the NEW physical slots, in order; the sidecar gives
        every mix after them an empty entry the CLI fills. The answer is the 3MF the CLI wrote; it is
        only a slicer's input – the farm reads slot numbers from the original (§13).

        Raises as :meth:`slice_with_profiles`: ``SlicerInputError`` on a refused remap (400),
        ``SlicerApiServerError`` on a CLI failure or a body that is no 3MF.
        """
        files: list[tuple[str, tuple[str, bytes, str]]] = [
            ("file", (filename, model_bytes, _guess_model_content_type(filename))),
            ("printerProfile", ("printer.json", printer_json.encode("utf-8"), "application/json")),
            ("presetProfile", ("preset.json", process_json.encode("utf-8"), "application/json")),
        ]
        for idx, fjson in enumerate(filament_jsons):
            files.append(("filamentProfile", (f"filament_{idx + 1}.json", fjson.encode("utf-8"), "application/json")))
        data = {"exportType": "3mf", "noSlice": "true", "filamentRemap": remap.to_json()}
        logger.info(
            "Renumbering the filament slots of %s (%.1f MB): old to new %s",
            filename,
            len(model_bytes) / (1024 * 1024),
            ",".join(str(new) for new in remap.old_to_new),
        )
        response = await self._post_slice(files=files, data=data, request_id=None, on_progress=None)
        return _handle_slice_response(
            response, export_3mf=True, model_size_bytes=len(model_bytes), installed=self.installed
        ).content


def _add_layout_flags(data: dict[str, str], *, arrange: bool, orient: bool) -> None:
    """Set the sidecar's ``arrange`` / ``orient`` form fields, but only when on.

    ⚠️ An off flag is expressed by OMITTING the field. The sidecar branches on
    ``settings.arrange !== undefined``, and multipart fields arrive as strings —
    where ``"false"`` is truthy in JavaScript. Sending ``"false"`` would
    therefore turn the flag ON.

    Omission also keeps the wire payload of default-off callers byte-identical
    to what it was before these parameters existed.

    ``arrange`` repositions objects on the bed; cross-nozzle-class re-slices
    need it so the slicer lays the plate out for the target bed instead of
    inheriting the source printer's coordinates. ``orient`` runs the CLI's
    auto-orientation pass, which scores candidate rotations and turns each
    object onto the best one. ⚠️ Both are user-driven — nothing turns ``orient``
    on by itself, because rotating a deliberately-laid-out model is not a change
    to make silently.
    """
    if arrange:
        data["arrange"] = "true"
    if orient:
        data["orient"] = "true"


def _safe_int(value: str | None) -> int:
    if not value:
        return 0
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _safe_float(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
