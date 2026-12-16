"""Virtual Printer Manager - coordinates SSDP, MQTT, and FTP services.

Each virtual printer runs its own independent services (FTP, MQTT, SSDP, Bind)
bound to its dedicated IP address, regardless of mode.
"""

import asyncio
import hashlib
import logging
import math
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from backend.app.core.config import settings as app_settings
from backend.app.services.queue_ops import queue_scope_lock
from backend.app.services.virtual_printer.bind_server import BindServer
from backend.app.services.virtual_printer.certificate import CertificateService
from backend.app.services.virtual_printer.ftp_server import VirtualPrinterFTPServer, compute_passive_port_slice
from backend.app.services.virtual_printer.mqtt_bridge import MQTTBridge
from backend.app.services.virtual_printer.mqtt_server import SimpleMQTTServer
from backend.app.services.virtual_printer.ssdp_server import SSDPProxy, VirtualPrinterSSDPServer
from backend.app.services.virtual_printer.tcp_proxy import SlicerProxyManager, TCPProxy

from .lifecycle import (
    DRAIN_TIMEOUT,
    Activities,
    AdmissionClosed,
    Teardown,
    VPDrainRefused,
    restore_required,
    wait_owned,
)

if TYPE_CHECKING:
    from backend.app.services.print_option_defaults import PrintProfile
    from backend.app.services.printer_manager import PrinterManager
    from backend.app.services.virtual_printer.user_codes import Sender

logger = logging.getLogger(__name__)


# Mapping of SSDP model codes to display names
# These are the codes that slicers expect during discovery
# Sources:
#   - https://gist.github.com/Alex-Schaefer/72a9e2491a42da2ef99fb87601955cc3
#   - https://github.com/psychoticbeef/BambuLabOrcaSlicerDiscovery
VIRTUAL_PRINTER_MODELS = {
    # X1 Series
    "BL-P001": "X1C",  # X1 Carbon
    "BL-P002": "X1",  # X1
    "C13": "X1E",  # X1E
    # X2 Series
    "N6": "X2D",  # X2D
    # A2 Series (single-FDM + integrated cutter/plotter)
    "N9": "A2L",  # A2L
    # P Series
    "C11": "P1P",  # P1P
    "C12": "P1S",  # P1S
    "N7": "P2S",  # P2S
    # A1 Series
    "N2S": "A1",  # A1
    "N1": "A1 Mini",  # A1 Mini
    # H2 Series
    "O1D": "H2D",  # H2D
    # H2D Pro (upstream Bambuddy v0.2.4.5, experimental — codes transcribed from
    # the model-codes reference, not yet confirmed against a live H2D Pro SSDP
    # response). Distinct code from H2D's O1D so BambuStudio tells them apart.
    "O1E": "H2D Pro",
    "O2D": "H2D Pro",
    "O1C": "H2C",  # H2C
    "O1C2": "H2C",  # H2C (dual nozzle variant)
    "O1S": "H2S",  # H2S
    # H3 / P3 Series — a direct-connected hotend rack (mirrored BS configs N10 / N11)
    "N10": "H3C",  # H3C
    "N11": "P3C",  # P3C
}

# Serial number prefixes for each model (based on Bambu Lab serial number format)
# Format: MMM??RYMDDUUUUU (15 chars total)
#   MMM = Model prefix (3 chars)
#   ?? = Unknown/revision code (2 chars)
#   R = Revision letter (1 char)
#   Y = Year digit (1 char)
#   M = Month (1 char, hex: 1-9, A=Oct, B=Nov, C=Dec)
#   DD = Day (2 chars)
#   UUUUU = Unit number (5 chars)
MODEL_SERIAL_PREFIXES = {
    # X1 Series
    "BL-P001": "00M00A",  # X1C
    "BL-P002": "00M00A",  # X1
    "C13": "03W00A",  # X1E
    # X2 Series
    "N6": "20P90A",  # X2D (first 4 chars "20P9" match real serials)
    # A2 Series
    "N9": "26A19A",  # A2L (first 5 chars "26A19" match real serials)
    # P Series
    "C11": "01S00A",  # P1P
    "C12": "01P00A",  # P1S
    "N7": "22E00A",  # P2S
    # A1 Series
    "N2S": "03900A",  # A1
    "N1": "03000A",  # A1 Mini
    # H2 Series
    "O1D": "09400A",  # H2D
    "O1E": "09400A",  # H2D Pro (same prefix family as H2D)
    "O2D": "09400A",  # H2D Pro
    "O1C": "09400A",  # H2C, older units: they share the H2D's 094 prefix
    # H2C from 2026: real serials start 31B8B (31B model, 8B revision, then the
    # revision letter). A virtual one in the H2D's 094 family also got the H2D's
    # HMS texts in the slicer (upstream 08bf5c716).
    "O1C2": "31B8BP",
    "O1S": "09400A",  # H2S
    # H3 / P3 Series: the first 3 chars are the mirrored config's ``sn_prefix``
    "N10": "32X00A",  # H3C
    "N11": "33100A",  # P3C
}

# Reverse mapping: display name → SSDP model code (for auto-inheriting from printer model)
DISPLAY_NAME_TO_MODEL_CODE = {v: k for k, v in VIRTUAL_PRINTER_MODELS.items()}

# Display names that cover more than one code, told apart by the printer's
# serial: (first characters, code). The first match wins; no match keeps the
# code the name maps to.
_CODES_BY_SERIAL: dict[str, tuple[tuple[str, str], ...]] = {
    "H2C": (("31B", "O1C2"), ("094", "O1C")),
}


def model_code_for_printer(printer_model: str | None, serial: str | None = None) -> str | None:
    """The VP model code for a printer's model (display name or SSDP code) and serial.

    An H2C is an O1C or an O1C2, and only its serial tells which: Bambu Studio
    syncs printer info only with a virtual printer that reports the printer's
    own code ("Printer not connected" otherwise).
    """
    if not printer_model:
        return None
    code = printer_model if printer_model in VIRTUAL_PRINTER_MODELS else DISPLAY_NAME_TO_MODEL_CODE.get(printer_model)
    name = VIRTUAL_PRINTER_MODELS.get(code or "")
    if name and serial:
        for prefix, by_serial in _CODES_BY_SERIAL.get(name, ()):
            if serial.upper().startswith(prefix):
                return by_serial
    return code


def model_serial_families() -> dict[str, str]:
    """The serial family (first 3 characters) a virtual printer of each model gets."""
    return {code: prefix[:3] for code, prefix in MODEL_SERIAL_PREFIXES.items()}


# Default model
DEFAULT_VIRTUAL_PRINTER_MODEL = "BL-P001"  # X1C


def _options_key(name: str, sender: "Sender | None") -> str:
    """The slicer-options stash key: the FTP name, per sender (review r1, G07).

    A person's print command meets only their own upload of that name: another person sending a
    file of the same name within the window never takes their options. The virtual printer's own
    code is one sender of no person: the bare name. The name is taken as a basename, as an FTP
    upload is named: the print command's ``file`` is the sender's own string, and one like
    ``"7/part.gcode.3mf"`` must not become person 7's key (review r2, G07).
    """
    name = name.rpartition("/")[2]
    return name if sender is None else f"{sender.user_id}/{name}"


# Bound on the per-instance ``_slicer_print_options`` cache. Each print_queue
# ``project_file`` command stashes one entry keyed by filename; the queue path
# pops it on consume, but a project_file whose file is never uploaded/queued
# (slicer cancels, filename mismatch) would linger forever. FIFO-evict the
# oldest when over the cap so the dict stays bounded (upstream v0.2.4.5).
_SLICER_OPTIONS_CACHE_LIMIT = 128

# How long ``_add_to_print_queue`` waits for the slicer's MQTT ``project_file``
# after the FTP upload completes (#1780 round 3). Bambu Studio sends FTP first,
# then the MQTT command immediately after — but on wireless / loaded-Pi setups
# the MQTT command can land 2+ s after FTP, which used to time the wait out and
# silently drop ``nozzle_mapping`` + the other slicer-driven flags. The bumped
# window covers the observed worst case in the field; the late-MQTT fallback in
# ``on_print_command`` covers the rest.
_SLICER_OPTIONS_WAIT_TIMEOUT = 5.0

# How long ``on_print_command`` will retroactively stamp slicer fields onto a
# recently-committed queue item when the MQTT print command arrives after
# ``_SLICER_OPTIONS_WAIT_TIMEOUT`` expired. Covers extra-late MQTT (slow
# wireless slicer, NIC drop+retry) and the scheduler tick interval before
# dispatch picks the item up.
_RECENT_QUEUE_ITEM_TTL = 30.0

# «Send» goes to the library (#153): how far apart a slicer's print command and its upload may stand and
# still be one Print, in either order. The worst lag measured is 2.1 s (#1780 round 3); this is room for a
# loaded network, not for a person pressing Print later -- that is a new upload with its own command.
_PRINT_COMMAND_WINDOW = 15.0
# Bound on uploads waiting out that window for their print command.
_KEPT_UPLOADS_LIMIT = 128
# A print command names its bytes only by a real MD5 digest. Orca sends one; Bambu Studio's LAN print sends
# none or a sentinel, which proves nothing either way.
_MD5_DIGEST = re.compile(r"[0-9a-fA-F]{32}")


@dataclass(frozen=True)
class _KeptUpload:
    """An upload in the library that the slicer's print command, within the window, still queues."""

    library_file: object
    md5: str
    sender: "Sender | None"
    at: float


def _file_md5(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _md5_agrees(command: dict, upload_md5: str) -> bool:
    """Whether a print command may be this upload's: one naming a digest is only for those bytes."""
    named = command.get("md5")
    if isinstance(named, str) and _MD5_DIGEST.fullmatch(named):
        return named.lower() == upload_md5
    return True


# How often the camera worker's bridge gets the accepted codes anew while its lease lives (N37):
# a person who loses the camera, the printer or their code is out within this, a new one is in.
# Upstream reads them again after 60 s; this keeps every refresh well inside that.
CAMERA_CODES_REFRESH_SECONDS = 30.0


def _get_serial_for_model(model: str, serial_suffix: str) -> str:
    """Get serial number for the given model and suffix."""
    prefix = MODEL_SERIAL_PREFIXES.get(model, "00M09A")
    return f"{prefix}{serial_suffix}"


def _coerce_flag(v: object) -> bool:
    """Coerce a print-option value to a bool.

    Handles the slicer's bool / int (0/1) shapes AND the tri-state calibration
    string that now rides in saved preferences (``'on'`` → True, ``'off'`` /
    ``'auto'`` → False). Critically NOT ``bool(v)`` — ``bool('off')`` is True.
    The VP has no ``*_mode`` column, so ``'auto'`` degrades to its bool mirror
    (secondary-path behaviour per the SAFE spec §3.5).
    """
    if isinstance(v, str):
        return v.strip().lower() == "on"
    return bool(v)


def _resolve_print_option(
    slicer_opts: dict | None,
    system_opts: dict | None,
    slicer_key: str,
    pref_key: str,
    column_default: bool,
) -> bool:
    """Resolve one queue-item print-option flag for a slicer→VP submission.

    Precedence (upstream Bambuddy #1403 + #1235):
        slicer-sent value → system fallback row → model column default.

    MQTT field naming differs from our column / preference names — the slicer
    sends ``bed_leveling`` (single L) while we store ``bed_levelling`` (double
    L). Slicer values arrive as bool/int; a saved calibration preference now
    arrives as a tri-state string — ``_coerce_flag`` handles both (a plain
    ``bool()`` would read the string ``'off'`` as True).
    """
    if slicer_opts is not None and slicer_key in slicer_opts:
        return _coerce_flag(slicer_opts[slicer_key])
    if system_opts is not None and pref_key in system_opts:
        return _coerce_flag(system_opts[pref_key])
    return column_default


_OFFSET_CALI_WIRE = {0: "off", 1: "on", 2: "auto"}


def _slicer_offset_mode(slicer_opts: dict | None) -> str | None:
    """The slicer's nozzle offset calibration choice, or None when it sent none.

    BambuStudio sends ``nozzle_offset_cali`` on ``project_file`` as an int -- off 0, on 1, auto 2
    (``schemas/calibration_mode.mode_to_int`` is the same table, written the other way).
    """
    if not slicer_opts or "nozzle_offset_cali" not in slicer_opts:
        return None
    raw = slicer_opts["nozzle_offset_cali"]
    if isinstance(raw, bool):
        return "on" if raw else "off"
    if isinstance(raw, int):
        return _OFFSET_CALI_WIRE.get(raw)
    return None


def _slicer_choices(slicer_opts: dict | None) -> dict:
    """What the slicer explicitly chose, under the queue row's option names (``auto_queue_items.slicer_options``).

    Only what was sent: a field the slicer left out stays for the profile to decide.
    """
    choices: dict = {}
    if not slicer_opts:
        return choices
    for wire, option in (
        ("bed_leveling", "bed_levelling"),
        ("flow_cali", "flow_cali"),
        ("layer_inspect", "layer_inspect"),
        ("timelapse", "timelapse"),
    ):
        if wire in slicer_opts:
            choices[option] = _coerce_flag(slicer_opts[wire])
    if slicer_opts.get("timelapse_storage"):
        choices["timelapse_storage"] = slicer_opts["timelapse_storage"]
    offset = _slicer_offset_mode(slicer_opts)
    if offset is not None:
        choices["nozzle_offset_cali"] = offset
    return choices


def _nozzle_offset_mode(slicer_opts: dict | None, system_opts: dict | None) -> str:
    """Nozzle offset calibration for a slicer -> VP job: the slicer's choice, else the system
    print options saved for the model, else what the column defaulted to before ("on").

    No path set it at all, so every job a dual-nozzle printer received through a VP calibrated the
    offset whatever the operator chose in the slicer or saved in the print options.
    """
    from backend.app.schemas.calibration_mode import normalize_mode

    chosen = _slicer_offset_mode(slicer_opts)
    if chosen is not None:
        return chosen
    if system_opts is not None and system_opts.get("nozzle_offset_cali") is not None:
        return normalize_mode(system_opts["nozzle_offset_cali"])
    return "on"


def _captured_ams_mapping(slicer_opts: dict | None, *, dual_nozzle: bool, vp_name: str, layout=None) -> str | None:
    """The slicer's own AMS pick as the JSON a queue row stores, or None when it made none.

    The slicer writes an external spool into the flat ``ams_mapping`` as ``-1`` -- the value it also
    writes for "not mapped" -- and names the holder only in ``ams_mapping2``. Read flat, a job that
    prints one filament from the external spool lost that slot's pick (the job was then held for a
    mapping review), and a job fed ONLY from the external spool looked like "nothing resolved" and
    was routed automatically, possibly to an AMS tray. The holder is put back first (254 / 255, the
    values the rest of BamDude stores), for the printer that will print the job, and only then is
    "every entry is -1" read as the slicer saying it resolved nothing.

    ``layout`` is that printer's tray numbering: a direct rack (H3C, P3C) keeps each PrintTool's
    input as its own id. An A2L AMS-Lite tray (flat local slot, ``{16, n}``) gets its global id
    first, as the printer's own echo does (``resolve_lite_trays_in_mapping``).
    """
    import json

    from backend.app.services.bambu_mqtt import resolve_external_spools_in_mapping, resolve_lite_trays_in_mapping
    from backend.app.utils.tray_ids import ams_ht_from_flat_mapping

    if slicer_opts is None:
        return None
    raw = slicer_opts.get("ams_mapping")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("[VP %s] Slicer ams_mapping is unparseable JSON, dropping: %r", vp_name, raw)
            return None
    if not isinstance(raw, list):
        return None
    detail = slicer_opts.get("ams_mapping2")
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except json.JSONDecodeError:
            detail = None
    resolved = resolve_external_spools_in_mapping(
        resolve_lite_trays_in_mapping(ams_ht_from_flat_mapping(raw), detail), detail, dual_nozzle, layout
    )
    # Still all -1: the slicer resolved nothing. Stored, it would read as an explicit pick.
    if not any(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in resolved):
        return None
    return json.dumps(resolved)


# A service task's name is ``vp_<id>_<key>``; the log and the supervisor name it by this.
_SERVICE_NAMES = {
    "ftp": "FTP",
    "mqtt": "MQTT",
    "bind": "Bind",
    "ssdp": "SSDP",
    "ssdp_proxy": "SSDP Proxy",
    "proxy": "Proxy",
}


def _is_routing_refusal(exc) -> bool:
    """A door's filament refusal (N52, ``filament_intake.ensure_job_allowed``): 403 in the routing shape."""
    from backend.app.i18n.filament_routing import restate

    return exc.status_code == 403 and restate(exc.detail, "en") is not None


class ServicesNotStarted(RuntimeError):
    """Listeners that could not start (an address not assigned yet, a port taken)."""

    def __init__(self, names):
        self.names = list(names)
        super().__init__(", ".join(self.names))


class VirtualPrinterInstance:
    """Per-printer state and file handling logic.

    Each instance represents one virtual printer with its own config,
    upload directory, certificates, and file handling mode.
    """

    def __init__(
        self,
        *,
        vp_id: int,
        name: str,
        mode: str,
        model: str,
        access_code: str,
        serial_suffix: str,
        target_printer_ip: str = "",
        target_printer_serial: str = "",
        target_printer_id: int | None = None,
        target_folder_id: int | None = None,
        auto_dispatch: bool = True,
        queue_force_color_match: bool = False,
        gcode_injection: bool = False,
        save_ams_mapping: bool = False,
        send_to_library: bool = False,
        nozzle_diameter: str = "0.4",
        nozzle_flow: str = "standard",
        bind_ip: str = "",
        remote_interface_ip: str = "",
        tailscale_disabled: bool = True,
        base_dir: Path,
        session_factory: Callable | None = None,
        printer_manager: "PrinterManager | None" = None,
    ):
        self.id = vp_id
        self.name = name
        self.mode = mode
        self.model = model
        self.access_code = access_code
        self.serial_suffix = serial_suffix
        self.target_printer_ip = target_printer_ip
        self.target_printer_serial = target_printer_serial
        self.target_printer_id = target_printer_id
        # Library folder where incoming files land. None = library root.
        # Forwarded to ``_save_to_library`` for every file the VP receives.
        self.target_folder_id = target_folder_id
        self.auto_dispatch = auto_dispatch
        self.queue_force_color_match = queue_force_color_match
        self.gcode_injection = gcode_injection
        self.save_ams_mapping = save_ams_mapping
        # Queue modes: only an upload the slicer prints is queued; a Send stays in the library (#153).
        self.send_to_library = send_to_library
        self.nozzle_diameter = nozzle_diameter
        self.nozzle_flow = nozzle_flow
        self.bind_ip = bind_ip
        self.remote_interface_ip = remote_interface_ip
        self.tailscale_disabled = tailscale_disabled
        self._session_factory = session_factory
        self._printer_manager = printer_manager

        # Directories
        self.upload_dir = base_dir / "uploads" / str(vp_id)
        self.cert_dir = base_dir / "certs" / str(vp_id)
        shared_ca_dir = base_dir / "certs"

        # Ensure directories exist
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        # No upload uses ``cache`` (``ftp_server.start``): a folder that cannot be made never stops a VP.
        try:
            (self.upload_dir / "cache").mkdir(exist_ok=True)
        except OSError as e:
            logger.warning("[VP %s] Could not make %s: %s", name, self.upload_dir / "cache", e)
        self.cert_dir.mkdir(parents=True, exist_ok=True)

        # Certificate service (shared CA, per-instance printer cert)
        self._cert_service = CertificateService(
            cert_dir=self.cert_dir,
            serial=self.serial,
            shared_ca_dir=shared_ca_dir,
        )

        # Pending files for MQTT correlation
        self.activities = Activities()
        self._config_pending = False  # Display only; never an admission authority.
        self._stop_task = None
        # Set only by this VP's owner (a stop, a retirement). A service that ends
        # closes the shared ``activities`` too, so ``closing`` cannot tell them apart.
        self._owner_closed = False
        # The services a failed start or a supervisor restart found down; read by
        # ``ended_services`` once the stop is proven, cleared by the next start.
        self._down_services: list[str] = []
        self._camera_task = None
        self._camera_codes_task: asyncio.Task | None = None
        self._options_seen = set()
        self.missing_options = 0
        self.camera_leases_released = 0
        self.proxy_cuts = {}
        # The uploads being handled, by their path (each upload's own, ``ftp_server.INCOMING_DIR``)
        # to their name: two uploads of one name are two entries.
        self._pending_files: dict[Path, str] = {}

        # Slicer-side print options captured from the MQTT ``project_file``
        # command, keyed by filename. Used by ``_add_to_print_queue`` so the
        # queue item inherits the user's slicer-chosen timelapse /
        # bed_leveling / flow_cali / layer_inspect / use_ams toggles
        # rather than falling back to the model's column defaults
        # (upstream Bambuddy #1403). FTP completes a few hundred ms
        # before the slicer's MQTT ``project_file`` arrives, so the
        # queue-add path waits briefly on the event below before
        # reading the dict. Events are popped along with the options
        # so the dict stays bounded.
        self._slicer_print_options: dict[str, dict] = {}
        self._slicer_print_options_events: dict[str, asyncio.Event] = {}
        # «Send» goes to the library (#153): when each stashed command came, and the uploads in the
        # library still waiting out ``_PRINT_COMMAND_WINDOW`` for theirs.
        self._slicer_print_options_at: dict[str, float] = {}
        self._kept_uploads: dict[str, _KeptUpload] = {}
        # Every ``sequence_id`` bound to or used by an upload of each name, and when (a repeat is ignored).
        self._used_commands: dict[str, dict[str, float]] = {}
        # The newest arrival of each name still being stored, and the command bound to an arrival being stored.
        self._arrivals: dict[str, object] = {}
        self._bound_commands: dict[object, tuple[dict, float]] = {}

        # Queue items recently committed by ``_add_to_print_queue``, keyed by
        # FTP filename. Used by ``on_print_command`` to retroactively stamp the
        # slicer's ``nozzle_mapping`` (and the other slicer-driven flags) onto a
        # queue item when the MQTT ``project_file`` arrives after the queue-add
        # wait timed out — the #1780 round-3 race. Value is
        # (queue_item_ids, monotonic_committed_at); entries older than
        # ``_RECENT_QUEUE_ITEM_TTL`` are evicted opportunistically on each
        # queue-add.
        self._recent_queue_items: dict[str, tuple[list[int], float]] = {}
        # Same shape, auto_queue flavour — ids of just-committed AutoQueueItems.
        self._recent_auto_items: dict[str, tuple[list[int], float]] = {}

        # Per-instance services
        self._proxy: SlicerProxyManager | None = None
        self._ftp: VirtualPrinterFTPServer | None = None
        self._mqtt: SimpleMQTTServer | None = None
        self._mqtt_bridge: MQTTBridge | None = None
        self._rtsp_proxy: TCPProxy | None = None
        self._worker_camera_lease: str | None = None
        self._bind: BindServer | None = None
        self._ssdp: VirtualPrinterSSDPServer | None = None
        self._ssdp_proxy: SSDPProxy | None = None
        self._tasks: list[asyncio.Task] = []

        # Pending timer that re-fires gcode_state=FINISH after a project_file
        # ack. See ``_schedule_finish_release`` for the #1658 rationale.
        self._finish_release_task: asyncio.Task | None = None
        self._finish_tasks = set()

    @property
    def serial(self) -> str:
        """Full serial number for this virtual printer."""
        return _get_serial_for_model(self.model or DEFAULT_VIRTUAL_PRINTER_MODEL, self.serial_suffix)

    @property
    def cert_path(self) -> Path:
        return self._cert_service.cert_path

    @property
    def key_path(self) -> Path:
        return self._cert_service.key_path

    @property
    def is_proxy(self) -> bool:
        return self.mode == "proxy"

    @property
    def is_running(self) -> bool:
        return len(self._tasks) > 0 and all(not t.done() for t in self._tasks)

    def _service_name(self, task) -> str:
        key = task.get_name().removeprefix(f"vp_{self.id}_")
        return _SERVICE_NAMES.get(key, key)

    def _stop_proven(self) -> bool:
        task = self._stop_task
        return task is not None and task.done() and not task.cancelled() and task.exception() is None

    def ended_services(self) -> list[str]:
        """The core services that are down, by name; empty while the VP runs or is stopping.

        Every service task is core: the slicer cannot reach the VP without it. The
        camera is a worker lease, not one of them; the VP works without it. A
        start that failed releases every service (``start_server``), so after a
        proven stop the VP is down as a whole, named by what could not start.
        """
        if self._stop_task is not None:
            return list(self._down_services) if self._stop_proven() else []
        return [self._service_name(task) for task in self._tasks if task.done()]

    def generate_certificates(self) -> tuple[Path, Path]:
        """This instance's certificate: the one on disk while it serves the same serial, addresses and CA, with
        its own key, the extensions of today's recipe and a validity that is not ending and has begun (or begins
        with its CA, while the CA has not begun), else a new one
        (``CertificateService.printer_certificate_is_current``). A start – the supervisor restarts a VP that is
        down every 10–300 s – no longer rewrites ``virtual_printer/certs/<id>`` for nothing: a backup copying it
        meanwhile would fail."""
        self._cert_service.serial = self.serial if not self.is_proxy else (self.target_printer_serial or self.serial)
        additional_ips = [self.remote_interface_ip] if self.remote_interface_ip else None
        if self.bind_ip:
            additional_ips = additional_ips or []
            additional_ips.append(self.bind_ip)
        if self._cert_service.printer_certificate_is_current(additional_ips=additional_ips):
            return self._cert_service.cert_path, self._cert_service.key_path
        self._cert_service.delete_printer_certificate()
        return self._cert_service.generate_certificates(additional_ips=additional_ips)

    # -- File handling callbacks --

    # -- Personal access codes (N37, ``user_codes``) --

    async def authenticate_user_code(self, code: str) -> "Sender | None":
        """Who a personal access code typed into the slicer stands for here, or None to refuse it.

        The FTP and MQTT servers ask it when the code is not this virtual printer's own. Never in
        proxy mode: the real printer checks that sign-in. A failure refuses and logs only the
        error's type -- a database error can carry its statement's parameters, the code among them.
        """
        if self.is_proxy or not self._session_factory:
            return None
        from backend.app.services.virtual_printer import user_codes

        try:
            async with self._session_factory() as db:
                return await user_codes.sign_in(db, code, mode=self.mode, target_printer_id=self.target_printer_id)
        except Exception as exc:
            logger.warning("[VP %s] Personal code sign-in failed: %s", self.name, type(exc).__name__)
            return None

    async def user_still_signed_in(self, sender: "Sender") -> bool:
        """Whether an open connection signed in with ``sender``'s code may stay open (``user_codes.holds``).

        Asked by the MQTT server while the connection lives. A failure answers False: the slicer
        signs in again, and the sign-in asks the same rule.
        """
        if self.is_proxy or not self._session_factory:
            return False
        from backend.app.services.virtual_printer import user_codes

        try:
            async with self._session_factory() as db:
                return await user_codes.holds(db, sender, mode=self.mode, target_printer_id=self.target_printer_id)
        except Exception as exc:
            logger.warning(
                "[VP %s] Session check for user %s failed: %s", self.name, sender.user_id, type(exc).__name__
            )
            return False

    async def user_may_control_target(self, sender: "Sender") -> bool:
        """Whether a slicer signed in with ``sender``'s code may send commands to the target printer now."""
        if self.target_printer_id is None or not self._session_factory:
            return False
        from backend.app.services.virtual_printer import user_codes

        try:
            async with self._session_factory() as db:
                return await user_codes.may_control_printer(db, sender, self.target_printer_id)
        except Exception as exc:
            logger.warning(
                "[VP %s] Command check for user %s failed: %s", self.name, sender.user_id, type(exc).__name__
            )
            return False

    async def _sender_holds(self, db, sender: "Sender | None", *, placed_on: int | None = None):
        """The sender again on the session about to write their upload (``user_codes.current_sender``).

        ``placed_on``: the printer whose queue the job goes to, when that is not the target.
        Returns their ``User``, None for the virtual printer's own code (nothing to ask). Raises
        ``SenderRefused``.
        """
        if sender is None:
            return None
        from backend.app.services.virtual_printer import user_codes

        return await user_codes.current_sender(
            db, sender, mode=self.mode, target_printer_id=self.target_printer_id, placed_on=placed_on
        )

    def _sender_check(self, sender: "Sender | None", *, placed_on: int | None = None):
        """The publication's ``source_access`` for a personal code's job: the sender, asked again.

        ``placed_on`` is the printer the job's queue belongs to: picked on an earlier session, it
        is asked again here, as the target is.
        """
        if sender is None:
            return None

        async def check(db, _principal) -> None:
            await self._sender_holds(db, sender, placed_on=placed_on)

        return check

    async def _tell_sender_not_queued(self, sender: "Sender", filename: str, detail: dict) -> None:
        """Tell the person why their upload was not queued; the file stays in the File Manager.

        A personal code's job is judged by its sender's filament scope (N52) at the door, as a job
        added on the web is; a refused one is not queued (owner, 2026-12-13). The reason is the
        routing refusal said in the system's language -- an inbox row is stored text.
        """
        from backend.app.i18n import current_language
        from backend.app.i18n.filament_routing import restate
        from backend.app.services.notification_service import notification_service

        reason = (restate(detail, current_language()) or detail).get("message") or ""
        logger.info("[VP %s] %s from user %s not queued: %s", self.name, filename, sender.user_id, detail.get("code"))
        try:
            async with self._session_factory() as db:
                await notification_service.notify_in_app(
                    db,
                    "vp_upload_not_queued",
                    {"filename": filename, "virtual_printer": self.name, "reason": reason},
                    only_user_id=sender.user_id,
                )
        except Exception:
            logger.exception(
                "[VP %s] Could not tell user %s that %s was not queued", self.name, sender.user_id, filename
            )

    async def on_file_received(self, file_path: Path, source_ip: str, sender: "Sender | None" = None) -> None:
        """Handle file upload completion from FTP.

        ``sender``: the person whose personal access code signed the slicer in (``user_codes``) --
        the file and the jobs are theirs. None for the virtual printer's own code: a job of no person.
        """
        if sender is None:
            logger.info("[VP %s] Received file: %s from %s", self.name, file_path.name, source_ip)
        else:
            logger.info(
                "[VP %s] Received file: %s from %s (user %s)", self.name, file_path.name, source_ip, sender.user_id
            )

        self._pending_files[file_path] = file_path.name

        # Four supported modes (m002 already migrated legacy ``immediate``
        # / ``review`` rows to ``file_manager``, and ``queue`` to
        # ``print_queue``):
        #   * print_queue  — archive + push directly to a per-printer queue
        #                    (specific target_printer_id, or "least busy of
        #                    matching model" via _find_best_queue).
        #   * auto_queue   — archive + drop into the global auto-queue
        #                    layer; AutoQueueScheduler picks an eligible
        #                    printer with full filament/color check.
        #   * file_manager — save to library for review.
        #   * proxy        — bypasses this handler (the TCP proxy passes
        #                    bytes straight through to the real printer).
        # Anything unexpected falls back to file_manager rather than
        # silently dropping the file.
        try:
            if self.mode in ("print_queue", "auto_queue") and self.send_to_library:
                await self._receive_print_or_send(file_path, source_ip, sender=sender)
            elif self.mode == "print_queue":
                await self._add_to_print_queue(file_path, source_ip, sender=sender)
            elif self.mode == "auto_queue":
                await self._add_to_auto_queue(file_path, source_ip, sender=sender)
            else:
                await self._save_to_library(file_path, source_ip, sender=sender)
        finally:
            # Drop the pending-file marker here so it's cleared for every mode
            # even if the handler raised partway through — the scattered per-path
            # pops inside the handlers missed the exception paths, leaking Path
            # refs into ``_pending_files`` (inflating the status counter) until a
            # later successful upload of the same name (upstream v0.2.4.5).
            self._pending_files.pop(file_path, None)
            options_key = _options_key(file_path.name, sender)
            if (
                self.activities.closing
                and self.mode in ("print_queue", "auto_queue")
                # A Send carries no print command by design: nothing is missing.
                and not self.send_to_library
                and file_path.suffix.lower() == ".3mf"
                and options_key not in self._options_seen
            ):
                self.missing_options += 1
            self._options_seen.discard(options_key)
            # Always resolve the upload state machine to a terminal state, in a
            # ``finally`` so it runs for every mode and even if a handler raised
            # — otherwise the ``PREPARE`` set by the slicer's ``project_file``
            # command sticks and the next pre-flight reads "busy with another
            # print job" (BambuStudio / OrcaSlicer both treat PREPARE as
            # in-printing).
            #
            # Send-flow slicers don't watch the post-upload state, but the Print
            # flow (intended for proxy-mode VPs, though users click it against
            # other modes too — upstream Bambuddy #1280) watches the gcode_state
            # cycle and only releases its in-flight-job lock when it sees
            # ``FINISH``. ``PREPARE → IDLE`` wedges its UI at "Downloading...(0%)";
            # ``PREPARE → FINISH`` satisfies both flows, and
            # ``prepare_percent=100`` unfreezes the "Downloading X%" bar. A
            # non-3MF upload (cover image / slicer junk) carries no job, so we
            # only clear any leftover PREPARE rather than advertising a phantom
            # finished print.
            if self._mqtt:
                if file_path.suffix.lower() == ".3mf":
                    self._mqtt.set_gcode_state("FINISH", filename=file_path.name, prepare_percent="100")
                else:
                    self._mqtt.resolve_stale_prepare()

    def keeps_slicer_nozzle_mapping(self, model: str | None, printer_id: int | None) -> bool:
        """Whether the slicer's ``nozzle_mapping`` may travel with a job that prints on this printer.

        On a nozzle-rack model (H2C) the array names rack POSITIONS, and the slicer read them off the
        one printer this VP is bound to: on another H2C the same position holds another hotend, and
        the dispatcher sends a captured mapping as it is. So it is kept only when the job goes to
        that very printer. A VP without a target, the auto-queue tier (the distributor picks the
        printer) and a fallback to another printer drop it and leave the positions to the
        dispatcher's own rack assignment. On every other model the array names extruders, which are
        the same on each printer of the model -- kept.

        A direct-connected rack (H3C, P3C) never: there the tray decides the PrintTool and Bambu
        Studio sends no ``nozzle_mapping`` (N01 stage B).
        """
        from backend.app.utils.printer_models import is_nozzle_rack_model
        from backend.app.utils.tray_ids import model_is_direct_rack

        if model_is_direct_rack(model):
            return False
        if not is_nozzle_rack_model(model):
            return True
        return self.target_printer_id is not None and printer_id == self.target_printer_id

    def rename(self, name: str) -> None:
        """Take a new display name without dropping a slicer or FTP session.

        The discovery and bind services read their name on every answer, so the slicer shows the new
        name on its next discovery pass; before this a rename reached nothing until the VP was
        restarted.
        """
        if not name or name == self.name:
            return
        self.name = name
        if self._bind is not None:
            self._bind.name = name
        if self._ssdp is not None:
            self._ssdp.name = f"{name} (Proxy)" if self.is_proxy else name
        if self._ssdp_proxy is not None:
            self._ssdp_proxy.proxy_name = name
        for service in (self._ftp, self._mqtt):
            if service is not None and hasattr(service, "vp_name"):
                service.vp_name = name

    async def on_print_command(self, filename: str, data: dict, sender: "Sender | None" = None) -> None:
        """Handle print command from MQTT.

        ``sender``: the person whose personal code signed in the connection that sent it (None for
        the virtual printer's own code); its options are stashed for that sender's upload only.

        Captures the slicer's ``project_file`` options (``timelapse``,
        ``bed_leveling``, ``flow_cali``, ``layer_inspect``, ``use_ams``,
        plus the H2C rack-pick ``nozzle_mapping``) so the VP-queue path
        can inherit them when adding the item to the queue, rather than
        falling back to the model's column defaults (upstream Bambuddy
        #1403, #1780). BOTH queue-building modes (``print_queue`` and
        ``auto_queue``) consume the capture. Only printer queues take the
        slicer's AMS choice as a feed restriction. See the branch below, which is
        where the auto tier's hole was; ``file_manager`` and ``proxy`` ignore
        the print command, so we skip the stash there to keep the dict from
        accumulating one entry per print over the VP's uptime.

        Also schedules the #1658 follow-up that re-fires gcode_state=FINISH a
        moment after the synthetic project_file ack — for every non-proxy mode
        — so the slicer's "Downloading" UI releases on Bambu Studio 2.7.x's
        FTP-first-then-MQTT send order.

        ``filename`` is the slicer's ``subtask_name`` (bare model name, no
        extension) — used verbatim for ``_schedule_finish_release`` because
        push_status echoes it back to the slicer as gcode_file / subtask_name.
        The queue-side stash key is derived from ``data["file"]`` (the FTP
        filename WITH extension) so ``_add_to_print_queue``'s ``file_path.name``
        lookup matches; falls back to ``filename`` when ``data["file"]`` is
        absent (legacy slicers / non-3MF uploads). Stash/lookup mismatch was
        the #1780 root cause — every captured field silently fell back to
        settings defaults on every Bambu Studio "Send".
        """
        logger.info("[VP %s] Print command for: %s", self.name, filename)
        if not self.is_proxy and filename and self._mqtt is not None:
            self._schedule_finish_release(filename)
        # Both queue-building modes consume the stash. auto_queue used to be
        # excluded here, which was the ROOT of the "options don't reach the
        # farm" hole: nothing was ever captured for it, so the router row was
        # built from column defaults and the distributor faithfully copied
        # those defaults to the real printer.
        if self.mode not in ("print_queue", "auto_queue"):
            return
        if self.send_to_library:
            await self._print_command_decides(_options_key(data.get("file") or filename, sender), data)
            return
        # Stash key must match ``_add_to_print_queue``'s lookup, which uses
        # ``file_path.name`` (the FTP filename WITH extension). The slicer's
        # ``subtask_name`` (== this method's ``filename`` arg) is the bare
        # model name, no extension — using it as the stash key silently
        # dropped every captured slicer field (#1780 root cause). The FTP
        # filename rides in ``data["file"]``; fall back to ``filename`` for
        # legacy slicers / non-3MF uploads that omit it.
        stash_key = _options_key(data.get("file") or filename, sender)
        # FIFO-evict the oldest entry when at the cap so a stream of
        # never-consumed project_file captures can't grow unbounded. Dicts
        # preserve insertion order, so iter() yields the oldest key first.
        while len(self._slicer_print_options) >= _SLICER_OPTIONS_CACHE_LIMIT:
            stale_key = next(iter(self._slicer_print_options))
            self._slicer_print_options.pop(stale_key, None)
            self._slicer_print_options_events.pop(stale_key, None)
            if stale_key.rpartition("/")[2] not in self._pending_files.values():
                self._options_seen.discard(stale_key)
        self._options_seen.add(stash_key)
        self._slicer_print_options[stash_key] = dict(data)
        event = self._slicer_print_options_events.get(stash_key)
        if event:
            event.set()
            return
        # No consumer waiting: ``_add_to_print_queue`` either already gave up
        # (wait_for timed out) or hasn't started yet (FTP still uploading). If
        # a queue item was committed within the last ``_RECENT_QUEUE_ITEM_TTL``,
        # the wait timed out and the row holds settings defaults instead of the
        # slicer's pick — retroactively stamp the slicer-driven fields so the
        # dispatcher honours the user's choice. Covers the #1780 round-3 race
        # where Bambu Studio's MQTT lands just past the bumped wait ceiling.
        if self.mode == "auto_queue":
            await self._restamp_recent_auto_item(stash_key, data)
        else:
            await self._restamp_recent_queue_item(stash_key, data)

    async def _receive_print_or_send(self, file_path: Path, source_ip: str, sender: "Sender | None" = None) -> None:
        """Store the upload, and queue it only when the slicer printed it («Send» goes to the library, #153).

        Bambu Studio and Orca tell their two buttons apart on the wire: Print follows the upload with an
        MQTT ``project_file``, Send uploads and nothing more. The file goes to the library at once -- the
        FTP session waits for nothing -- and becomes a queued job only by a print command of its own: the
        same sender and name, the same bytes when the command names a digest, one that came no more than
        ``_PRINT_COMMAND_WINDOW`` before the upload ended, while it was being stored, or within the window
        after. A stashed command older than that is dropped, never used, and a repeat of a command already
        used (its ``sequence_id``) queues nothing.
        """
        if not self._session_factory:
            logger.error("Cannot store the upload: no database session factory configured")
            return
        if file_path.suffix.lower() != ".3mf":
            # Not a job (a cover image, slicer junk): dropped, as in every mode.
            await self._save_to_library(file_path, source_ip, sender=sender)
            return
        key = _options_key(file_path.name, sender)
        # This upload supersedes one of its name still waiting for a command, before the first await: Bambu
        # Studio sends Print's command right after the FTP 226, while this upload is still being stored, and
        # it must find no earlier Send to attach to. That one stays a Send in the library. A command that comes
        # while uploads of the name are being stored is bound to the newest of them at that moment, whichever
        # ends first (reviews r2, r3); an older one with no command of its own ends as a Send.
        self._kept_uploads.pop(key, None)
        token = object()
        self._arrivals[key] = token
        arrived = time.monotonic()
        try:
            md5 = await asyncio.to_thread(_file_md5, file_path)
            library_file = await self._save_to_library(file_path, source_ip, sender=sender)
        finally:
            newest = self._arrivals.get(key) is token
            if newest:
                del self._arrivals[key]
            bound = self._bound_commands.pop(token, None)
        if not library_file:
            return
        if bound is not None:
            command, came = bound
            if _md5_agrees(command, md5):
                logger.info("[VP %s] %s: the slicer printed it – queuing", self.name, file_path.name)
                self._note_used_command(key, command)
                await self._enqueue_printed(library_file, command, sender, key)
                return
            # It names other bytes: an upload of the name still on its way is its own.
            self._forget_command(key, command)
            self._stash_command(key, command, came)
        if not newest:
            logger.info(
                "[VP %s] %s: a newer upload of the name came while it was stored – it stays a Send in the library",
                self.name,
                file_path.name,
            )
            return
        # A command that landed first -- before the upload, or during the awaits above.
        command = self._fresh_print_command(key, md5, arrived)
        if command is not None:
            logger.info("[VP %s] %s: the slicer printed it – queuing", self.name, file_path.name)
            self._note_used_command(key, command)
            await self._enqueue_printed(library_file, command, sender, key)
            return
        now = time.monotonic()
        self._kept_uploads = {k: v for k, v in self._kept_uploads.items() if now - v.at <= _PRINT_COMMAND_WINDOW}
        self._kept_uploads.pop(key, None)
        while len(self._kept_uploads) >= _KEPT_UPLOADS_LIMIT:
            self._kept_uploads.pop(next(iter(self._kept_uploads)))
        self._kept_uploads[key] = _KeptUpload(library_file, md5, sender, now)
        logger.info(
            "[VP %s] %s saved to the library; a print command within %.0f s queues it, else it was a Send",
            self.name,
            file_path.name,
            _PRINT_COMMAND_WINDOW,
        )

    def _fresh_print_command(self, key: str, md5: str, arrived: float) -> dict | None:
        """The stashed print command of the upload under ``key``, if it is fresh and for these bytes.

        Fresh is measured from when the upload ``arrived``, not after its storing: a command that came while
        a large file was being stored is this upload's however long that took.
        """
        command = self._slicer_print_options.get(key)
        if command is None:
            return None
        at = self._slicer_print_options_at.get(key)
        if at is None or arrived - at > _PRINT_COMMAND_WINDOW:
            # Stale: it never turns a Send into a print.
            self._slicer_print_options.pop(key, None)
            self._slicer_print_options_at.pop(key, None)
            return None
        if self._is_repeat(key, command):
            # A copy of a command an upload of the name already took (it came first and stayed): never used.
            self._slicer_print_options.pop(key, None)
            self._slicer_print_options_at.pop(key, None)
            return None
        if not _md5_agrees(command, md5):
            # It names other bytes: an upload still on its way is its own.
            return None
        self._slicer_print_options.pop(key, None)
        self._slicer_print_options_at.pop(key, None)
        return command

    def _note_used_command(self, key: str, command: dict) -> None:
        """Remember the ``sequence_id`` of a command bound to or used by an upload of ``key``, for the window."""
        sequence = command.get("sequence_id")
        if sequence is None:
            return
        now = time.monotonic()
        pruned = {}
        for name, sequences in self._used_commands.items():
            fresh = {s: at for s, at in sequences.items() if now - at <= _PRINT_COMMAND_WINDOW}
            if fresh:
                pruned[name] = fresh
        self._used_commands = pruned
        if key not in self._used_commands:
            while len(self._used_commands) >= _KEPT_UPLOADS_LIMIT:
                self._used_commands.pop(next(iter(self._used_commands)))
        self._used_commands.setdefault(key, {})[str(sequence)] = now
        # A copy of it already waiting in the stash (a command-first slicer firing twice) goes now: kept, it
        # could outlive this record and queue the next Send of the name (review r5).
        stashed = self._slicer_print_options.get(key)
        if stashed is not None and str(stashed.get("sequence_id")) == str(sequence):
            self._slicer_print_options.pop(key, None)
            self._slicer_print_options_at.pop(key, None)

    def _forget_command(self, key: str, command: dict) -> None:
        """A bound command that named other bytes goes back to wait for its own upload: it is no repeat."""
        sequence = command.get("sequence_id")
        if sequence is not None and key in self._used_commands:
            self._used_commands[key].pop(str(sequence), None)

    def _is_repeat(self, key: str, data: dict) -> bool:
        """Whether a command is a copy of one already bound to or used by an upload of this name (``sequence_id``).

        A slicer may send ``project_file`` twice. Bambu Studio numbers every command anew, so a second Print
        -- of the next plate of the same project, which uploads under the same name -- is never a repeat.
        """
        sequence = data.get("sequence_id")
        if sequence is None:
            return False
        at = self._used_commands.get(key, {}).get(str(sequence))
        return at is not None and time.monotonic() - at <= _PRINT_COMMAND_WINDOW

    async def _print_command_decides(self, key: str, data: dict) -> None:
        """A print command, with «Send» going to the library: it queues its upload, or waits for it."""
        if self._is_repeat(key, data):
            # Already used: waiting in the stash, it would turn the next Send of this name into a print.
            logger.info("[VP %s] %s: a repeat of the print command that queued it – ignored", self.name, key)
            return
        storing = self._arrivals.get(key)
        if storing is not None and storing not in self._bound_commands:
            # An upload of the name is being stored now -- Bambu Studio sends Print's command right after the
            # FTP 226. The command is that upload's, the newest of the name at this moment, however the
            # storing of it and of any other upload of the name ends. Only the first is bound; a copy of it is a
            # repeat from now on (review r4).
            self._bound_commands[storing] = (dict(data), time.monotonic())
            self._note_used_command(key, data)
            return
        kept = self._kept_uploads.get(key)
        if kept is not None and time.monotonic() - kept.at > _PRINT_COMMAND_WINDOW:
            del self._kept_uploads[key]
            kept = None
        if kept is not None and _md5_agrees(data, kept.md5):
            del self._kept_uploads[key]
            logger.info("[VP %s] %s: the slicer printed it – queuing", self.name, key.rpartition("/")[2])
            self._note_used_command(key, data)
            await self._enqueue_printed(kept.library_file, dict(data), kept.sender, key)
            return
        # No upload of it in the window yet: the command came first. It waits for its upload, as long as
        # the window lasts.
        self._stash_command(key, data, time.monotonic())

    def _stash_command(self, key: str, data: dict, came: float) -> None:
        """Let a print command wait for its upload, with the time it came (it is used only within the window)."""
        while len(self._slicer_print_options) >= _SLICER_OPTIONS_CACHE_LIMIT:
            stale_key = next(iter(self._slicer_print_options))
            self._slicer_print_options.pop(stale_key, None)
            self._slicer_print_options_at.pop(stale_key, None)
        self._slicer_print_options.pop(key, None)
        self._slicer_print_options[key] = dict(data)
        self._slicer_print_options_at = {
            k: v for k, v in self._slicer_print_options_at.items() if k in self._slicer_print_options
        }
        self._slicer_print_options_at[key] = came

    async def _enqueue_printed(self, library_file, command: dict, sender: "Sender | None", key: str) -> None:
        """Queue an upload the slicer printed, as this virtual printer's queue mode says."""
        if self.mode == "auto_queue":
            await self._enqueue_auto_queue(library_file, command, sender, key, retro=False)
        else:
            await self._enqueue_print_queue(library_file, command, sender, key, retro=False)

    async def _consume_late_slicer_options(self, filename: str) -> None:
        """Apply a slicer command that landed during a queue-add's own awaits.

        The MQTT for this filename can arrive during ANY await between the
        initial pop and the row being registered for the retro stamp —
        ``wait_for`` itself, ``_save_to_library``, ``db.flush``, ``db.commit``.
        In those windows ``on_print_command`` stashed its data, but neither the
        event-signal path nor the retroactive registry was in place yet to
        consume it: the stamp reads an empty registry and gives up silently,
        leaving the row on column defaults.

        ⚠️ BOTH queue-building modes must close this the same way, and they
        share this helper so they cannot drift apart again — an insurance only
        one path carried is precisely how #1780 came back for the auto tier
        (found 2026-08-31 reading the shipped fix back).
        """
        late_opts = self._slicer_print_options.pop(filename, None)
        if late_opts is None:
            return
        logger.info(
            "[VP %s] Late slicer MQTT detected for %s during queue-add — "
            "applying inline (race vs commit/flush/save yield)",
            self.name,
            filename,
        )
        if self.mode == "auto_queue":
            await self._restamp_recent_auto_item(filename, late_opts)
        else:
            await self._restamp_recent_queue_item(filename, late_opts)

    async def _restamp_recent_auto_item(self, stash_key: str, data: dict) -> None:
        """Auto-queue flavour of the late-MQTT retro stamp (see below).

        Patches the slicer-driven fields onto still-``pending`` AutoQueueItems
        the wait window missed. Safe against the distributor for the same
        reason as the print_queue version: an assigned row is no longer
        ``pending`` and is left alone.
        """
        if not self._session_factory:
            return
        entry = self._recent_auto_items.get(stash_key)
        if entry is None:
            return
        item_ids, committed_at = entry
        if time.monotonic() - committed_at > _RECENT_QUEUE_ITEM_TTL:
            self._recent_auto_items.pop(stash_key, None)
            return

        patch: dict = {}
        for mqtt_field, column in (
            ("bed_leveling", "bed_levelling"),
            ("flow_cali", "flow_cali"),
            ("layer_inspect", "layer_inspect"),
            ("timelapse", "timelapse"),
        ):
            if mqtt_field in data:
                patch[column] = bool(data[mqtt_field])
        if "timelapse_storage" in data:
            patch["timelapse_storage"] = data.get("timelapse_storage")
        nozzle_mapping_json = self._parse_nozzle_mapping(data)
        if nozzle_mapping_json is not None:
            patch["nozzle_mapping"] = nozzle_mapping_json
        if not patch and not _slicer_choices(data):
            return

        from backend.app.models.auto_queue import AutoQueueItem
        from backend.app.services.auto_queue_eligibility import begin_router_write
        from backend.app.services.queue_counters import lock_auto_rows

        async with self._session_factory() as db:
            # The rows locked ascending and re-read before any write (G03 B, A20); each written as the incarnation
            # read here, still pending.
            await begin_router_write(db)
            locked = await lock_auto_rows(db, item_ids)
            rows = [row for _id, row in sorted(locked.items()) if row.status == "pending"]
            from sqlalchemy import update

            late_choices = _slicer_choices(data)
            for row in rows:
                row_patch = dict(patch)
                if late_choices:
                    row_patch["slicer_options"] = {**(getattr(row, "slicer_options", None) or {}), **late_choices}
                # The distributor picks the printer: rack positions never ride on this tier.
                if "nozzle_mapping" in row_patch and not self.keeps_slicer_nozzle_mapping(
                    getattr(row, "target_model", None), None
                ):
                    del row_patch["nozzle_mapping"]
                if not row_patch:
                    continue
                await db.execute(
                    update(AutoQueueItem)
                    .where(
                        AutoQueueItem.id == row.id,
                        AutoQueueItem.recovery_identity == row.recovery_identity,
                        AutoQueueItem.status == "pending",
                    )
                    .values(**row_patch)
                )
            await db.commit()
            if rows:
                logger.info(
                    "[VP %s] Retro-stamped slicer options onto %d pending auto-queue item(s) for %r",
                    self.name,
                    len(rows),
                    stash_key,
                )
        self._recent_auto_items.pop(stash_key, None)

    async def _restamp_recent_queue_item(self, stash_key: str, data: dict) -> None:
        """Patch slicer-driven fields onto a queue item the MQTT command missed.

        ``_add_to_print_queue`` waits up to ``_SLICER_OPTIONS_WAIT_TIMEOUT``
        for the slicer's MQTT ``project_file`` before committing the queue
        item. If the MQTT command arrives after that window — observed in the
        field at ~2.1 s on H2C / wireless setups (#1780 round 3) — the row was
        already written with settings defaults. This method runs on the late
        MQTT path: it looks up the most recent queue items committed for this
        filename and patches in the slicer's ``nozzle_mapping`` + workflow
        flags, but only while the items are still ``pending`` (the scheduler
        hasn't dispatched them yet), so we never race the dispatcher.
        """
        if not self._session_factory:
            return
        entry = self._recent_queue_items.get(stash_key)
        if entry is None:
            return
        queue_item_ids, committed_at = entry
        if time.monotonic() - committed_at > _RECENT_QUEUE_ITEM_TTL:
            self._recent_queue_items.pop(stash_key, None)
            return

        import json

        # Mirror the field set ``_add_to_print_queue`` reads off slicer_opts.
        # MQTT sends ``bed_leveling`` (single L); our column is ``bed_levelling``.
        # ``vibration_cali`` is intentionally NOT stamped — PrintQueueItem has
        # no such column (dispatch hardcodes vibration_cali=False in
        # bambu_mqtt.start_print), so writing it would raise.
        patch: dict = {}
        for mqtt_field, column in (
            ("bed_leveling", "bed_levelling"),
            ("flow_cali", "flow_cali"),
            ("layer_inspect", "layer_inspect"),
            ("timelapse", "timelapse"),
            ("use_ams", "use_ams"),
        ):
            if mqtt_field in data:
                patch[column] = bool(data[mqtt_field])

        # Where the slicer asked the recording to go — ``cfg`` bit 2, the same
        # per-print pick BambuStudio offers behind the folder icon beside its
        # timelapse checkbox. Same reasoning as ``nozzle_mapping`` below: the
        # operator chose it in the Send dialog, and dropping it silently sends
        # the print somewhere they did not ask for.
        #
        # ⚠️ **Only the set bit is a choice.** A clear bit 2 is NOT "external":
        # Studio sends ``"0"`` for External, for a timelapse that is off, and
        # for a machine with no internal storage at all — three different things
        # wearing one value. Reading zero as a pick would stamp "external" on
        # every print any slicer ever sent us. Left NULL, it means what it is:
        # nobody said, so nothing is claimed.
        _cfg = data.get("cfg")
        if _cfg is not None:
            try:
                if int(str(_cfg), 16) & 0x4:
                    patch["timelapse_storage"] = "internal"
            except (TypeError, ValueError):
                pass

        late_offset = _slicer_offset_mode(data)
        if late_offset is not None:
            patch["nozzle_offset_cali"] = late_offset == "on"
            patch["nozzle_offset_cali_mode"] = late_offset

        raw = data.get("nozzle_mapping")
        if raw is not None:
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except json.JSONDecodeError:
                    logger.warning(
                        "[VP %s] Late MQTT nozzle_mapping is unparseable JSON, dropping: %r",
                        self.name,
                        raw,
                    )
                    raw = None
            if raw is not None:
                patch["nozzle_mapping"] = json.dumps(raw)

        if not patch:
            self._recent_queue_items.pop(stash_key, None)
            return

        from sqlalchemy import select, update

        from backend.app.models.print_queue import PrintQueueItem
        from backend.app.services.queue_ops import claim_lanes, lock_named_rows
        from backend.app.services.queue_row_basis import row_basis

        try:
            # Each row's routing change is computed first, outside any lock — it reads the job's bytes (G03 B, A7).
            plans: dict[int, tuple[int, str, dict]] = {}
            async with self._session_factory() as db:
                # Only stamp items still pending; once the scheduler has picked
                # the row up we can't safely race the dispatcher.
                result = await db.execute(
                    select(PrintQueueItem.id).where(
                        PrintQueueItem.id.in_(queue_item_ids),
                        PrintQueueItem.status == "pending",
                    )
                )
                eligible_ids = [row[0] for row in result.all()]
                if not eligible_ids:
                    self._recent_queue_items.pop(stash_key, None)
                    return
                from backend.app.services.filament_policy_write import routing_update
                from backend.app.services.printer_manager import printer_manager

                for iid in eligible_ids:
                    item = await db.get(PrintQueueItem, iid)
                    if item is None:
                        continue
                    basis = row_basis(item)
                    item_patch = dict(patch)
                    if "nozzle_mapping" in item_patch and not self.keeps_slicer_nozzle_mapping(
                        printer_manager.effective_model_for(item.queue_id), item.queue_id
                    ):
                        del item_patch["nozzle_mapping"]
                    # No person (N52 §6.3): the slicer's job carries no author to judge.
                    plans[iid] = (
                        item.queue_id,
                        basis,
                        await routing_update(db, item, item_patch, filament_scope=None),
                    )
            # Then one fresh session under the rows' lanes, rows FOR NO KEY UPDATE ascending: each written only if
            # still pending in its queue with the basis the computation read — an operator's edit made meanwhile
            # wins, and the stamp, best-effort, leaves that row with a log line.
            stamped, left = [], []
            async with self._session_factory() as wdb, claim_lanes(wdb, sorted({q for q, _b, _c in plans.values()})):
                rows = await lock_named_rows(wdb, {i: q for i, (q, _b, _c) in plans.items()})
                for iid, (queue_id, basis, changes) in sorted(plans.items()):
                    row = rows.get(iid)
                    if row is None or row.status != "pending" or row.queue_id != queue_id or row_basis(row) != basis:
                        left.append(iid)
                        continue
                    await wdb.execute(
                        update(PrintQueueItem)
                        .where(
                            PrintQueueItem.id == iid,
                            PrintQueueItem.status == "pending",
                            PrintQueueItem.queue_id == queue_id,
                        )
                        .values(**changes)
                        .execution_options(synchronize_session=False)
                    )
                    stamped.append(iid)
                await wdb.commit()
            if left:
                logger.info(
                    "[VP %s] Late slicer MQTT for %s left queue item(s) %s as they are: changed since it was computed",
                    self.name,
                    stash_key,
                    left,
                )
            logger.info(
                "[VP %s] Late slicer MQTT for %s — retroactively stamped %s onto queue item(s) %s",
                self.name,
                stash_key,
                sorted(patch.keys()),
                stamped,
            )
        except Exception as e:
            logger.error(
                "[VP %s] Failed to retroactively stamp queue item(s) %s for %s: %s",
                self.name,
                queue_item_ids,
                stash_key,
                e,
            )
        finally:
            self._recent_queue_items.pop(stash_key, None)

    def _schedule_finish_release(self, filename: str, delay: float = 1.5) -> None:
        """Re-set gcode_state=FINISH on the VP after the project_file ack.

        #1280 set FINISH after the FTP upload completes — correct for the
        slicer flow at the time (MQTT project_file → FTP → done). Bambu Studio
        2.7.x flipped the order to FTP → FTP → MQTT project_file, so the
        synthetic ``project_file`` ack now runs *after* the FINISH set in
        ``on_file_received`` and overwrites the state back to PREPARE. The
        slicer's 1 Hz status stream then carries PREPARE forever and the send
        modal sits at "Downloading" until the VP is restarted (#1658).

        Re-firing FINISH after a short delay closes the gap: the slicer sees the
        synthetic PREPARE in the project_file ack (and likely one PREPARE push
        on the 1 Hz cycle), then the next push carries FINISH and the modal
        releases. Proxy mode is exempt — there the real printer drives the state
        through the bridge and a synthetic FINISH would clobber a real
        PREPARE/RUNNING transition coming back from the printer.

        Cancels any in-flight timer before scheduling a new one so a slicer that
        fires project_file twice in quick succession only ends in one FINISH.
        """
        if self._mqtt is None:
            return
        if self._finish_release_task is not None and not self._finish_release_task.done():
            self._finish_release_task.cancel()
        self._finish_release_task = asyncio.create_task(
            self._delayed_finish_release(filename, delay),
            name=f"vp-{self.id}-finish-release",
        )
        self._finish_tasks.add(self._finish_release_task)
        self._finish_release_task.add_done_callback(self._finish_tasks.discard)

    async def _delayed_finish_release(self, filename: str, delay: float) -> None:
        """Sleep, then set gcode_state=FINISH. Used by ``_schedule_finish_release``."""
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        if self._mqtt is None:
            return
        self._mqtt.set_gcode_state("FINISH", filename=filename, prepare_percent="100")
        logger.debug("[VP %s] Re-set gcode_state=FINISH after project_file ack (%s)", self.name, filename)

    def on_upload_start(self) -> None:
        """FTP STOR began — flag the MQTT side so it advertises the real
        in-flight ``PREPARE`` rather than downgrading it to IDLE."""
        if self._mqtt:
            self._mqtt.upload_started()

    def on_upload_end(self) -> None:
        """FTP STOR ended (success OR failure). A failed upload leaves the
        ``PREPARE`` set by ``project_file`` behind; once no upload is in flight
        the MQTT side reports IDLE so the slicer isn't stuck on "busy"."""
        if self._mqtt:
            self._mqtt.upload_finished()

    async def _save_to_library(self, file_path: Path, source_ip: str, sender: "Sender | None" = None):  # noqa: ARG002
        """Save file to the File Manager library.

        Returns the persisted ``LibraryFile`` row (or ``None`` on failure /
        non-3MF input). The Audit-2 redesign in 0.4.2 made this the single
        ingestion entry-point for **all** VP modes (not just file_manager) —
        ``_add_to_print_queue`` and ``_add_to_auto_queue`` now call it first
        and queue against the resulting ``library_file_id`` instead of
        pre-creating a placeholder ``status='archived'`` archive row.

        ``source_ip`` is currently informational only (preserved in the
        argument list so callers don't have to know it became a no-op).

        A personal code's upload (``sender``, N37) is the person's file: they are asked once more on
        the session that writes it, the row names them as its creator, it goes into the virtual
        printer's folder only when they may put a file there (else the root), and it becomes only a
        file of theirs they may still read. The virtual printer's own code makes a file of no person.
        """
        if not self._session_factory:
            logger.error("Cannot save to library: no database session factory configured")
            return None

        if file_path.suffix.lower() != ".3mf":
            logger.debug("Skipping non-3MF file: %s", file_path.name)
            self._pending_files.pop(file_path, None)
            try:
                file_path.unlink()
            except OSError:
                pass
            return None

        try:
            import uuid

            from backend.app.api.routes.library import (
                _publish_prepared_thumbnail,
                get_library_files_dir,
                to_relative_path,
            )
            from backend.app.models.library import LibraryFile
            from backend.app.services.library_file_runtime import get_library_file_runtime
            from backend.app.services.library_helpers import (
                detect_file_type,
                skip_objects_supported_from_metadata,
                sync_system_tags,
            )
            from backend.app.services.library_ingest import find_reusable_row
            from backend.app.services.virtual_printer import user_codes

            async with self._session_factory() as db_session:
                filename = file_path.name
                # The file the slicer sent is a new external file: the name it
                # arrived under declares, before the sliced-suffix promotion below.
                from backend.app.services import swap_compatibility

                declared_swap = swap_compatibility.classify_external_name(file_path.name)
                # Bambu Studio's "Send to printer" lands files via VP FTP
                # under their bare ``.3mf`` name even when the bytes are a
                # sliced gcode-3mf container. Without promoting the suffix,
                # ``detect_file_type`` returns ``"3mf"`` and the row is
                # tagged as a project, missing the ``sliced`` badge — same
                # mismatch that hit the printer-FTP import path. Probe the
                # zip with the library's one content rule (upstream #2993)
                # and rewrite the apparent filename when it holds G-code, so
                # both the library row and the on-disk copy end up in the
                # canonical sliced shape (``{stem}.gcode.3mf``).
                detected_source_type: str | None = None
                lower = filename.lower()
                # On-disk extension follows the (possibly promoted) filename
                # so a row with ``filename = "X.gcode.3mf"`` keeps a
                # ``{uuid}.gcode.3mf`` copy on disk — matches the regular
                # library upload path.
                ext = file_path.suffix.lower()

                library_files_dir = get_library_files_dir()
                unique_filename = f"{uuid.uuid4().hex}{ext}"
                dest_path = (
                    library_files_dir / unique_filename
                )  # SEC-PATH-OK: unique_filename = uuid4().hex + the extension of an already-basename'd name

                import shutil

                shutil.copy2(str(file_path), str(dest_path))
                prepared = await get_library_file_runtime().prepare(dest_path, root=dest_path.parent, filename=filename)
                if (
                    lower.endswith(".3mf")
                    and not lower.endswith(".gcode.3mf")
                    and prepared.metadata.get("has_sliced_gcode")
                ):
                    filename = f"{filename[:-4]}.gcode.3mf"
                    renamed = dest_path.with_suffix(".gcode.3mf")
                    dest_path.rename(renamed)
                    dest_path = renamed
                    detected_source_type = "sliced"
                file_type = detect_file_type(filename)
                file_hash = prepared.digest
                metadata = prepared.metadata
                thumbnail_path = await _publish_prepared_thumbnail(prepared)

                library_file = LibraryFile(
                    folder_id=self.target_folder_id,
                    filename=filename,
                    file_path=to_relative_path(dest_path),
                    file_type=file_type,
                    skip_objects_supported=skip_objects_supported_from_metadata(metadata),
                    file_size=file_path.stat().st_size,
                    file_hash=file_hash,
                    thumbnail_path=thumbnail_path,
                    file_metadata=metadata,
                    source_type=detected_source_type,
                )
                swap_compatibility.declare_ingest(library_file, declared_swap, origin="classifier")

                def drop_arrival() -> None:
                    # ⚠️ Everything this arrival wrote that no row will hold: the copy in the
                    # library dir, its thumbnail, and the staged upload. Otherwise every resend
                    # leaves three orphans.
                    dest_path.unlink(missing_ok=True)
                    if thumbnail_path:
                        from backend.app.api.routes.library import to_absolute_path

                        thumbnail_file = to_absolute_path(thumbnail_path)
                        if thumbnail_file is not None:
                            thumbnail_file.unlink(missing_ok=True)
                    try:
                        file_path.unlink()
                    except OSError:
                        pass
                    self._pending_files.pop(file_path, None)

                # A personal code's upload: the sender once more, first on this session (the
                # account guard is its first lock), before anything is written.
                try:
                    holder = await self._sender_holds(db_session, sender)
                except user_codes.SenderRefused as refused:
                    drop_arrival()
                    logger.warning("[VP %s] %s not stored: %s", self.name, filename, refused)
                    return None
                if holder is not None:
                    library_file.created_by_id = holder.id
                    library_file.folder_id = await user_codes.upload_folder_id(
                        db_session, holder, self.target_folder_id
                    )
                # The slicer sends the same plate again more often than any
                # other path — "Send to printer", tweak nothing, send again.
                # ``find_reusable_row`` is the one place that decides; it sees only
                # the files of the same owner (``user_codes.OwnFiles``).
                reusable = await find_reusable_row(
                    db_session, content_hash=file_hash, access=await user_codes.reuse_access(db_session, sender)
                )
                if reusable is not None and reusable[1]:
                    drop_arrival()
                    logger.info(
                        "[VP %s] %s is already in the library as %r (id=%s) — using that row",
                        self.name,
                        filename,
                        reusable[0].filename,
                        reusable[0].id,
                    )
                    return reusable[0]

                db_session.add(library_file)
                # ⚠️ Flush before the sync, and sync before the commit: the
                # system-tag associations key off ``library_file.id``. This site
                # kept the pre-m128 form — ``file_tags=`` in the constructor —
                # which writes the cache column and no associations, so every
                # file the slicer sent through the Virtual Printer rendered its
                # badges correctly and was missing from every server-side tag
                # filter.
                await db_session.flush()
                await sync_system_tags(db_session, library_file)
                await db_session.commit()
                await db_session.refresh(library_file)
                logger.info(
                    "[VP %s] Saved to library: %s (id=%s, folder=%s)",
                    self.name,
                    filename,
                    library_file.id,
                    library_file.folder_id,
                )

                # Notify frontend to refresh File Manager
                try:
                    from backend.app.core.websocket import ws_manager

                    await ws_manager.send_library_file_added({"id": library_file.id, "filename": filename})
                except Exception:
                    pass

                try:
                    file_path.unlink()
                except OSError:
                    pass
                self._pending_files.pop(file_path, None)
                return library_file
        except Exception as e:
            logger.error("Error saving to library: %s", e)
            return None

    async def _take_slicer_options(self, filename: str) -> dict | None:
        """Pop the stashed slicer ``project_file`` options, waiting briefly.

        Slicers send the FTP upload first and the MQTT command immediately
        after (typical lag a few hundred ms; #1780 round 3 measured 2.085 s).
        Shared by BOTH queue-building modes — the auto_queue path not reading
        this stash was the vault-tracked hole where a farm-distributed print
        lost every option the operator picked in the Send dialog. The wait is
        skipped when no MQTT server is attached (unit tests calling handlers
        directly).
        """
        slicer_opts = self._slicer_print_options.pop(filename, None)
        if slicer_opts is None and self._mqtt is not None:
            event = asyncio.Event()
            self._slicer_print_options_events[filename] = event
            try:
                await asyncio.wait_for(event.wait(), timeout=_SLICER_OPTIONS_WAIT_TIMEOUT)
                slicer_opts = self._slicer_print_options.pop(filename, None)
            except TimeoutError:
                slicer_opts = None
            finally:
                self._slicer_print_options_events.pop(filename, None)
        # If the cache still misses, workflow flags / nozzle pick will silently
        # fall back to settings defaults. Surface the missed key so a future
        # stash/lookup mismatch (the #1780 root cause) is obvious in the log
        # instead of needing a wire capture to diagnose.
        if slicer_opts is None:
            logger.debug(
                "[VP %s] No slicer options cached for %r (cache keys: %s); "
                "workflow flags + nozzle pick will fall back to settings defaults.",
                self.name,
                filename,
                sorted(self._slicer_print_options.keys()),
            )
        return slicer_opts

    @staticmethod
    def _parse_nozzle_mapping(slicer_opts: dict | None):
        """The slicer's nozzle pick as a JSON string for a queue row, or None.

        Accepts a JSON-encoded string defensively; fail-open (drop) on bad
        JSON so the firmware auto-picks rather than the dispatch breaking.
        """
        import json

        if slicer_opts is None:
            return None
        raw = slicer_opts.get("nozzle_mapping")
        if raw is None:
            return None
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                return None
        if isinstance(raw, list) and raw:
            return json.dumps(raw)
        return None

    async def _add_to_print_queue(self, file_path: Path, source_ip: str, sender: "Sender | None" = None) -> None:
        """Save file to library and add to a per-printer queue.

        Audit-2 redesign (0.4.2): the file lands in the library FIRST
        (single source-of-truth for "files we have"), then the queue item
        is created with ``library_file_id``. The dispatcher's
        ``_run_print_library_file`` path creates the archive at print-start
        with ``status='printing'`` — we no longer pre-create a synthetic
        ``status='archived'`` placeholder.

        A personal code's job (``sender``, N37) is its sender's: it goes only to a printer they
        reach (N62), asks only filaments they may print (N52 -- else it is not queued and they are
        told why, the file stays), and the sender is asked once more where the rows are written.
        """
        if not self._session_factory:
            logger.error("Cannot add to print queue: no database session factory configured")
            return

        if file_path.suffix.lower() != ".3mf":
            self._pending_files.pop(file_path, None)
            try:
                file_path.unlink()
            except OSError:
                pass
            return

        # Wait briefly for the slicer's MQTT ``project_file`` command so
        # the queue item can inherit the slicer-side print options the
        # user picked (timelapse, bed_leveling, etc.). Slicers send the
        # FTP upload first and the MQTT command immediately after, so the
        # typical lag is a few hundred ms. The window is generous enough
        # to absorb wireless / loaded-Pi jitter without making every
        # VP-queue add visibly slow — the observed worst case in #1780
        # round 3 was 2.085 s, just past the previous 2.0 s ceiling. Falls
        # back to the model's column defaults if MQTT doesn't arrive in
        # time (legacy behaviour for users on a slicer that doesn't send a
        # print command — upstream Bambuddy #1403); a late MQTT that lands
        # after the wait is caught by ``on_print_command``'s retroactive
        # stamp path. The wait is skipped when there's no MQTT server
        # attached — covers unit tests that invoke ``_add_to_print_queue``
        # directly without going through ``on_print_command``, so they
        # don't pay the wait tax.
        options_key = _options_key(file_path.name, sender)
        slicer_opts = await self._take_slicer_options(options_key)

        # Step 1: save to library (handles file copy + metadata extraction
        # + cleanup of source temp + WS broadcast). Returns the persisted
        # ``LibraryFile`` row or None on failure; it never raises.
        library_file = await self._save_to_library(file_path, source_ip, sender=sender)
        if not library_file:
            logger.error("[VP %s] Failed to save to library: %s", self.name, file_path.name)
            return
        await self._enqueue_print_queue(library_file, slicer_opts, sender, options_key, retro=True)

    async def _enqueue_print_queue(
        self, library_file, slicer_opts: dict | None, sender: "Sender | None", options_key: str, *, retro: bool
    ) -> None:
        """Queue a library file the virtual printer has stored, on a printer's queue (step 2).

        ``slicer_opts``: the slicer's ``project_file`` options, or None. ``retro``: the upload's own
        intake, which waited for the options -- it registers the rows for the late-MQTT stamp and takes a
        command that landed during its awaits. A print command that decided a Send-or-Print upload
        (#153) brought its options with it: nothing is late, and a stashed command is the NEXT upload's.
        """
        from fastapi import HTTPException

        from backend.app.services.virtual_printer import user_codes

        try:
            # Step 2: pick a queue based on the library row's metadata, copy the
            # file into queue-sources and link the queue items to that copy.
            from backend.app.models.print_queue import PrintQueueItem
            from backend.app.models.printer import Printer
            from backend.app.services import queue_sources
            from backend.app.services.queue_source_capture import (
                capture_staged,
                discard_staged,
                plan_capture,
                publish_staged,
                swap_request,
            )

            sliced_model = None
            sliced_nozzle = None
            if isinstance(library_file.file_metadata, dict):
                sliced_model = library_file.file_metadata.get("sliced_for_model")
                sliced_nozzle = library_file.file_metadata.get("nozzle_diameter")

            async with self._session_factory() as db:
                # A personal code's job goes only to a printer its sender reaches (N62).
                scope = None
                if sender is not None:
                    from backend.app.core import printer_scope

                    scope = await printer_scope.author_scope(db, sender.user_id)
                queue = await self._find_best_queue(db, sliced_model, sliced_nozzle, scope=scope)
                if not queue:
                    # File already in library; just no auto-queue placement.
                    # Operator can pick it up from the File Manager and queue
                    # manually. Same UX as ``mode='file_manager'`` from here on.
                    logger.info(
                        "[VP %s] No matching printer queue for %s — file stays in library only",
                        self.name,
                        library_file.filename,
                    )
                    return

                # #1733: a multi-plate "Send All" upload ships every plate in
                # one 3MF, so ``file_metadata['plates']`` lists each plate with
                # its own index. Enqueue one queue item per plate so the
                # scheduler runs each separately. A single-plate "Send" yields a
                # one-element list, preserving the prior one-item-per-upload
                # behaviour (and ``[None]`` when metadata is missing → the
                # dispatcher defaults plate_id to 1).
                plate_ids = self._extract_plate_indices_from_metadata(library_file.file_metadata)

                # System fallback row (user_id IS NULL) for the target
                # printer's model — fills any flag the slicer omitted. There's
                # no user in a slicer→VP handshake, so the per-user preference
                # rows can't serve here (upstream Bambuddy #1235).
                system_opts, system_profile = await self._load_system_print_profile(db, queue.printer_id)

                # As values: the rows below are written by the publication's own
                # transaction (m173), and an ORM attribute reached across the end
                # of this session would be a lazy load on an async session.
                queue_id, printer_id = queue.id, queue.printer_id
                queue_identity = queue.recovery_identity  # the header this insert is validated against (A25)

                # Precedence per flag: slicer value → system fallback → column
                # default (see ``_resolve_print_option``). Resolved once — only
                # plate_id + position vary per plate.
                bed_levelling = _resolve_print_option(slicer_opts, system_opts, "bed_leveling", "bed_levelling", True)
                flow_cali = _resolve_print_option(slicer_opts, system_opts, "flow_cali", "flow_cali", True)
                layer_inspect = _resolve_print_option(slicer_opts, system_opts, "layer_inspect", "layer_inspect", False)
                timelapse = _resolve_print_option(slicer_opts, system_opts, "timelapse", "timelapse", False)
                # use_ams has no system-preference field (the saved PrintModal
                # toggles don't carry it) — slicer value or column default only.
                use_ams = bool(slicer_opts["use_ams"]) if slicer_opts and "use_ams" in slicer_opts else True
                nozzle_offset_mode = _nozzle_offset_mode(slicer_opts, system_opts)
                # Recording medium, captured from the slicer's ``cfg`` bit 2 in
                # ``on_print_command``. No system fallback and no default: NULL
                # means nobody chose, and the dispatcher leaves the machine to
                # its own devices — see the note there on why a clear bit is not
                # a pick.
                timelapse_storage = (slicer_opts or {}).get("timelapse_storage")

                # H2C dual-nozzle-rack slicer-pick preservation (#1780).
                # BambuStudio's project_file MQTT command for rack-swap models
                # (O1C2 today) carries ``nozzle_mapping`` — the slicer's
                # per-filament array of physical nozzle position IDs
                # (``list[int]``) straight off the wire. Forward it verbatim
                # onto the queue item so the dispatcher can replay it in its
                # own project_file command; without it the H2C firmware falls
                # back to "last matching nozzle" auto-pick and ignores the
                # user's Bambu Studio choice. Every other model has it absent
                # from slicer_opts, so this is a transparent no-op there.
                #
                # DISTINCT from ``utils/threemf_tools.extract_nozzle_mapping_from_3mf``
                # (a server-derived slot→physical-extruder ``dict[int, int]``
                # that feeds per-filament nozzle_id and never reaches
                # command["print"]). Do not conflate the two.
                import json

                selected_macro_ids = json.dumps(system_profile.shared["selected_macro_ids"]) if system_profile else None

                # The slicer's own resolved AMS pick (#2700). Captured only
                # when this VP asks for it: the mapping travels to
                # ``prepare_routing`` below as ``manual_mapping: True``, which
                # turns it into physical pins — so those slots keep the slicer's
                # trays instead of being routed at dispatch, and
                # prefer_lowest_filament, the AMS-Backup gate, the
                # inventory-remain overrides and FTS routing have nothing left to
                # decide for them. Off is today's behaviour, exactly.
                from backend.app.services.printer_manager import printer_manager as _printers
                from backend.app.utils.printer_models import is_dual_nozzle_model

                # The printer the job will really print on -- which is not always this VP's target:
                # ``_find_best_queue`` falls back to another printer when the target is unavailable.
                chosen_model = _printers.effective_model_for(printer_id)
                ams_mapping_json: str | None = None
                if self.save_ams_mapping:
                    from backend.app.services.printer_manager import tray_layout_of

                    ams_mapping_json = _captured_ams_mapping(
                        slicer_opts,
                        dual_nozzle=is_dual_nozzle_model(chosen_model),
                        vp_name=self.name,
                        layout=tray_layout_of(printer_id, _printers, chosen_model),
                    )

                nozzle_mapping_json: str | None = None
                if slicer_opts is not None and self.keeps_slicer_nozzle_mapping(chosen_model, printer_id):
                    raw_nozzle_mapping = slicer_opts.get("nozzle_mapping")
                    if raw_nozzle_mapping is not None:
                        # BambuStudio's NetworkAgent embeds this as parsed JSON
                        # in the project_file body (matching the ams_mapping
                        # shape we already consume as list[int]). Accept a
                        # JSON-encoded string defensively; fail-open (drop) on
                        # bad JSON so the firmware auto-picks rather than the
                        # dispatch breaking.
                        if isinstance(raw_nozzle_mapping, str):
                            try:
                                raw_nozzle_mapping = json.loads(raw_nozzle_mapping)
                            except json.JSONDecodeError:
                                logger.warning(
                                    "[VP %s] Slicer nozzle_mapping is unparseable JSON, dropping: %r",
                                    self.name,
                                    raw_nozzle_mapping,
                                )
                                raw_nozzle_mapping = None
                        if raw_nozzle_mapping is not None:
                            nozzle_mapping_json = json.dumps(raw_nozzle_mapping)

                plan = plan_capture(library_file=library_file)

            # ⚠️ The session is CLOSED for the copy (spec §5 step 1): the slicer's
            # upload is already on our disk, but it lands in the VP's own inbox and
            # the library — the queue prints from ``queue-sources``, and copying
            # there must not hold a read snapshot (on SQLite, the write lock) of
            # the whole database. ONE capture serves every plate of a Send All.
            staged = await capture_staged(plan)
            try:
                from backend.app.services.filament_policy import record_queue_source
                from backend.app.services.filament_policy_write import prepare_routing
                from backend.app.services.filament_requirements import PrintRequirementsCache

                async with self._session_factory() as db:
                    # The sender's filaments (N52 §6.3): a personal code's job is judged as a
                    # job its person added on the web; the virtual printer's own code has no
                    # person to judge by.
                    filament_scope = None
                    if sender is not None:
                        from backend.app.core.filament_scope import author_filament_scope

                        filament_scope = await author_filament_scope(db, sender.user_id)
                    # §5 step 4 — the routing, and with it the resolved plate, come
                    # out of the CAPTURED bytes. A plate the file does not have is
                    # refused here, with the copy still in hand and nothing
                    # published.
                    cache = PrintRequirementsCache()
                    routed_plates = [
                        await prepare_routing(
                            db,
                            printer_id=printer_id,
                            library_file_id=library_file.id,
                            library_file=library_file,
                            # The mapping came out of BambuStudio's own AMS
                            # dialog, so it IS a person pointing at trays — the
                            # one thing that turns an array into physical pins.
                            options={
                                "plate_id": plate,
                                "ams_mapping": ams_mapping_json,
                                "use_ams": use_ams,
                                "manual_mapping": ams_mapping_json is not None,
                            },
                            cache=cache,
                            staged=staged,
                            filament_scope=filament_scope,
                        )
                        for plate in plate_ids
                    ]
                    # The captured bytes, not the library metadata used for the
                    # initial queue search, decide whether each plate may print,
                    # by the rule every door that names a printer asks (upstream #3843).
                    from backend.app.services import printer_model_gate
                    from backend.app.services.printer_manager import printer_manager
                    from backend.app.utils.model_compatibility import model_compatibility

                    printer_model = printer_manager.get_model(printer_id)
                    target_model = printer_manager.effective_model_for(printer_id, printer_model)
                    validated_plates = []
                    for routing, plate_id in routed_plates:
                        if routing:
                            intent = json.loads(routing)
                            printer_model_gate.check(intent.get("file_model"), printer_id, printer_model)
                            intent["exact_model"] = (
                                model_compatibility(intent.get("file_model"), target_model) == "exact"
                            )
                            routing = json.dumps(intent)
                        validated_plates.append((routing, plate_id))
                    routed_plates = validated_plates
                queue_item_ids: list[int] = []

                async def attach(db, source) -> None:
                    from sqlalchemy import func, select

                    async with queue_scope_lock(db, queue_id):
                        from backend.app.services.printer_occupancy import queue_header_holds

                        if not await queue_header_holds(db, queue_id, queue_identity):
                            raise LookupError("The printer's queue changed; nothing was added")
                        execute_swap_macros, swap_events = False, None
                        if system_profile and system_profile.shared["execute_swap_macros"]:
                            swap_enabled = await db.scalar(
                                select(Printer.swap_mode_enabled).where(Printer.id == printer_id)
                            )
                            execute_swap_macros, swap_events = swap_request(
                                staged.receipt.swap_fact.value,
                                execute=True,
                                events=system_profile.shared["swap_macro_events"],
                                printer_swap_mode=swap_enabled is True,
                            )
                        swap_macro_events = json.dumps(swap_events) if swap_events else None
                        # Append at the tail: MAX(position) for this queue, then hand
                        # consecutive positions to each plate so a Send All keeps
                        # plate-order execution. A hardcoded position=1 stacked every
                        # VP-queued print at the head, so two slicer Sends in a row
                        # collided on position 1 and their order became arbitrary
                        # (upstream Bambuddy v0.2.4.5). Read inside the publication's
                        # transaction, which is also the one that inserts.
                        base_pos = (
                            await db.scalar(
                                select(func.coalesce(func.max(PrintQueueItem.position), 0)).where(
                                    PrintQueueItem.queue_id == queue_id
                                )
                            )
                            or 0
                        )
                        # ⚠️ ``created_by_id`` is the sender of a personal code (N37), and
                        # NULL for the virtual printer's own code -- deliberately. A
                        # VirtualPrinter carries no owner, and the obvious substitute is
                        # wrong rather than incomplete: one admin typically configures the
                        # VP while everyone slices through it, so crediting these to that
                        # admin would make the "added by" column lie and drop other people's
                        # jobs into their queue. ``queue:read_own`` filters on it.
                        for offset, (routing, plate_id) in enumerate(routed_plates, start=1):
                            queue_item = PrintQueueItem(
                                created_by_id=sender.user_id if sender is not None else None,
                                queue_source_id=source.id,
                                source_snapshot=queue_sources.snapshot_for(staged.receipt, source),
                                queue_id=queue_id,
                                library_file_id=library_file.id,
                                archive_id=None,  # archive created at print-start by _run_print_library_file
                                plate_id=plate_id,
                                position=base_pos + offset,
                                status="pending",
                                manual_start=not self.auto_dispatch,
                                bed_levelling=bed_levelling,
                                flow_cali=flow_cali,
                                layer_inspect=layer_inspect,
                                timelapse=timelapse,
                                timelapse_storage=timelapse_storage,
                                use_ams=use_ams,
                                nozzle_offset_cali=nozzle_offset_mode == "on",
                                nozzle_offset_cali_mode=nozzle_offset_mode,
                                # Stamp the slicer's H2C rack nozzle pick on every plate
                                # of a multi-plate Send All so each plate replays the
                                # same pick (mirrors the #1697 / #1733 per-plate loop).
                                nozzle_mapping=nozzle_mapping_json,
                                # None unless this VP opted in — see above.
                                ams_mapping=ams_mapping_json,
                                filament_routing=record_queue_source(routing, source),
                                execute_swap_macros=execute_swap_macros,
                                swap_macro_events=swap_macro_events,
                                selected_macro_ids=selected_macro_ids,
                                # Per-VP opt-in for auto-print G-code injection (#1516).
                                # Default off; when on, the dispatcher still no-ops unless
                                # gcode_snippets are configured for the target model, so
                                # it's effectively "inject when enabled AND snippets exist".
                                gcode_injection=self.gcode_injection,
                            )
                            db.add(queue_item)
                            await db.flush()  # populate queue_item.id before logging
                            queue_item_ids.append(queue_item.id)
                        # The card's counter in the transaction that adds the rows, as every web
                        # door does (G03 D7.2) -- ``GET /queues/`` answers the cached column.
                        from backend.app.services.queue_counters import update_queue_counters

                        await update_queue_counters(db, queue_id)

                # The rows and the blob's own row are committed together, after the
                # file is in its final place (§5 step 6). A personal code's sender is
                # asked once more inside that transaction, before its first lock.
                await publish_staged(staged, attach, source_access=self._sender_check(sender, placed_on=printer_id))
            except BaseException:
                # Bytes captured for an upload that is not going to be queued are
                # handed straight back rather than left for the grace window.
                await discard_staged(staged)
                raise
            if retro:
                # Track the freshly-committed queue items so ``on_print_command``
                # can retroactively stamp slicer-side fields if the MQTT
                # ``project_file`` lands AFTER the ``_SLICER_OPTIONS_WAIT_TIMEOUT``
                # window expired — the #1780 round-3 race. Eviction of stale
                # entries here keeps the dict bounded; the queue path is the only
                # writer, so doing it on commit is enough.
                now = time.monotonic()
                cutoff = now - _RECENT_QUEUE_ITEM_TTL
                self._recent_queue_items = {k: v for k, v in self._recent_queue_items.items() if v[1] > cutoff}
                self._recent_queue_items[options_key] = (list(queue_item_ids), now)
                # Last-chance check for a command that landed while we were
                # saving/committing — shared with the auto-queue path so the
                # two cannot drift (see ``_consume_late_slicer_options``).
                await self._consume_late_slicer_options(options_key)
            from backend.app.services.queue_add_effects import announce_queue_add

            await announce_queue_add(staged.receipt.display_filename, printer_id, sessions=self._session_factory)
            if len(queue_item_ids) == 1:
                logger.info(
                    "[VP %s] Added to queue %s (printer %s): item %s, library_file=%s",
                    self.name,
                    queue_id,
                    printer_id,
                    queue_item_ids[0],
                    library_file.id,
                )
            else:
                logger.info(
                    "[VP %s] Added %d queue items for multi-plate upload (plates %s) to queue %s (printer %s): %s, library_file=%s",
                    self.name,
                    len(queue_item_ids),
                    plate_ids,
                    queue_id,
                    printer_id,
                    queue_item_ids,
                    library_file.id,
                )
        except user_codes.SenderRefused as refused:
            logger.warning("[VP %s] %s not queued: %s", self.name, library_file.filename, refused)
        except HTTPException as exc:
            if sender is not None and _is_routing_refusal(exc):
                await self._tell_sender_not_queued(sender, library_file.filename, exc.detail)
            else:
                logger.exception("[VP %s] Error adding to print queue: %s", self.name, exc)
        except Exception as e:
            logger.exception("[VP %s] Error adding to print queue: %s", self.name, e)

    @staticmethod
    async def _load_system_print_profile(db, printer_id: int | None) -> "tuple[dict | None, PrintProfile | None]":
        """Read print toggles and the validated system macro profile from the same row."""
        if not printer_id:
            return None, None
        from sqlalchemy import select as sa_select

        from backend.app.models.printer import Printer
        from backend.app.services.print_option_defaults import _saved_preference, preference_options_from_row

        model = await db.scalar(sa_select(Printer.model).where(Printer.id == printer_id))
        if not isinstance(model, str) or not model:
            return None, None
        pref = await _saved_preference(db, None, model)
        if pref is None or not isinstance(pref.options, dict):
            return None, None
        toggles = pref.options.get("print_options")
        # Older partial profiles still provide the toggles they saved. A macro
        # selection requires the validated profile used by the other writers.
        profile = await preference_options_from_row(db, pref, model)
        return (toggles if isinstance(toggles, dict) else None), profile

    @staticmethod
    async def _load_system_print_options_for_model(db, model: str | None) -> dict | None:
        """The initial print toggles for AutoQueue, before it selects a physical printer."""
        if not model:
            return None
        from sqlalchemy import select as sa_select

        from backend.app.models.print_options_preference import PrintOptionsPreference

        pref = await db.scalar(
            sa_select(PrintOptionsPreference).where(
                PrintOptionsPreference.user_id.is_(None),
                PrintOptionsPreference.printer_model == model,
            )
        )
        # getattr-defensive: whatever came back that is not a preference row
        # (None, or a stub in tests whose session answers every scalar the
        # same) reads as "no system row" rather than raising.
        options = getattr(pref, "options", None) if pref is not None else None
        if not isinstance(options, dict):
            return None
        print_options = options.get("print_options")
        return print_options if isinstance(print_options, dict) else None

    async def _add_to_auto_queue(self, file_path: Path, source_ip: str, sender: "Sender | None" = None) -> None:
        """Save file to library and drop it into the global auto-queue layer.

        Audit-2 redesign (0.4.2): mirrors ``_add_to_print_queue`` — file
        lands in the library first, then the auto-queue row carries
        ``library_file_id`` instead of pre-creating an
        ``status='archived'`` placeholder archive. Unlike
        ``_add_to_print_queue`` this never picks a printer up-front;
        the AutoQueueScheduler later assigns the item to whichever idle
        printer matches model + filaments + colors. ``target_printer_id``
        on the VP config is intentionally ignored in this mode (use
        ``print_queue`` mode for specific-printer routing).

        A personal code's job (``sender``, N37) is its sender's: its filaments are judged by their
        scope at the door (N52 -- else it is not queued and they are told why, the file stays), the
        distributor places it only on a printer they reach (N62, by ``created_by_id``), and the
        sender is asked once more where the row is written.
        """
        if not self._session_factory:
            logger.error("Cannot add to auto-queue: no database session factory configured")
            return

        if file_path.suffix.lower() != ".3mf":
            self._pending_files.pop(file_path, None)
            try:
                file_path.unlink()
            except OSError:
                pass
            return

        # Same stash, same wait, same key as ``_add_to_print_queue`` — the
        # asymmetry here was the vault-tracked hole where a farm-distributed
        # print lost every option picked in the slicer's Send dialog.
        options_key = _options_key(file_path.name, sender)
        slicer_opts = await self._take_slicer_options(options_key)

        # Step 1: save to library. Returns the persisted LibraryFile or
        # None on failure (handles file copy + metadata + cleanup); it never raises.
        library_file = await self._save_to_library(file_path, source_ip, sender=sender)
        if not library_file:
            logger.error("[VP %s] Failed to save to library: %s", self.name, file_path.name)
            return
        await self._enqueue_auto_queue(library_file, slicer_opts, sender, options_key, retro=True)

    async def _enqueue_auto_queue(
        self, library_file, slicer_opts: dict | None, sender: "Sender | None", options_key: str, *, retro: bool
    ) -> None:
        """Drop a library file the virtual printer has stored into the auto-queue tier (step 2).

        One row per plate of a multi-plate upload (Print all / Send all), as the printer-queue intake
        (#1733) and the web door's ``plate_ids`` make them. ``retro``: as ``_enqueue_print_queue``.
        """
        from fastapi import HTTPException

        from backend.app.services.virtual_printer import user_codes

        try:
            import json

            from sqlalchemy import func as sa_func, select as sa_select

            from backend.app.models.auto_queue import AutoQueueItem
            from backend.app.services import queue_sources
            from backend.app.services.filament_requirements import PrintRequirementsCache
            from backend.app.services.queue_source_capture import (
                capture_staged,
                discard_staged,
                plan_capture,
                publish_staged,
                staged_requirements,
            )

            # ⚠️ Copy first, with no session open (spec §5 steps 1-3), and read the
            # requirements out of that copy (step 4): this tier has no printer yet,
            # so the model, the filaments and the plate the distributor will route
            # by are ALL evidence about the bytes — and from here on they are our
            # bytes, not the slicer's inbox.
            plan = plan_capture(library_file=library_file)
            staged = await capture_staged(plan)
            try:
                # Each plate's requirements out of the ONE copy; a single plate -- or metadata naming
                # none -- is one row whose plate the captured bytes resolve (or refuse as ambiguous).
                cache = PrintRequirementsCache()
                plate_requirements = [
                    await staged_requirements(staged, cache, library_file=library_file, plate_id=plate)
                    for plate in self._extract_plate_indices_from_metadata(library_file.file_metadata)
                ]
                # The file's model and nozzle are the same on every plate.
                strict_requirements = plate_requirements[0]
                filament_overrides_json = None

                sliced_model: str | None = None
                if isinstance(library_file.file_metadata, dict):
                    sliced_model = library_file.file_metadata.get("sliced_for_model")

                async with self._session_factory() as db:
                    # The sender's filaments (N52 §6.3), judged before anything is published,
                    # as ``auto_queue_add`` judges a job added on the web.
                    if sender is not None:
                        from backend.app.core.filament_scope import author_filament_scope
                        from backend.app.services.filament_intake import ensure_job_allowed
                        from backend.app.services.filament_policy import choices_policy

                        scope = await author_filament_scope(db, sender.user_id)
                        for requirements in plate_requirements:
                            ensure_job_allowed(scope, requirements, choices_policy({}))
                    # Precedence per flag: slicer value -> system fallback row for
                    # the TARGET MODEL -> column default — the same ladder as
                    # ``_add_to_print_queue``, resolved before a printer exists.
                    system_opts = await self._load_system_print_options_for_model(
                        db, strict_requirements.model or sliced_model
                    )
                    bed_levelling = _resolve_print_option(
                        slicer_opts, system_opts, "bed_leveling", "bed_levelling", True
                    )
                    flow_cali = _resolve_print_option(slicer_opts, system_opts, "flow_cali", "flow_cali", True)
                    layer_inspect = _resolve_print_option(
                        slicer_opts, system_opts, "layer_inspect", "layer_inspect", False
                    )
                    timelapse = _resolve_print_option(slicer_opts, system_opts, "timelapse", "timelapse", False)
                    timelapse_storage = (slicer_opts or {}).get("timelapse_storage")
                    # No printer yet, so rack positions (H2C) never ride on this tier.
                    nozzle_mapping_json = (
                        self._parse_nozzle_mapping(slicer_opts)
                        if self.keeps_slicer_nozzle_mapping(strict_requirements.model or sliced_model, None)
                        else None
                    )

                # Serialise filament fields as JSON strings — the column is
                # ``Text`` and the eligibility scheduler reads via
                # ``json.loads`` in ``auto_queue_eligibility.py``. Storing the
                # raw Python list works on SQLite (silently stringifies via
                # str(list) → e.g. ``"['PLA']"``) but breaks the eligibility
                # parser, which then treats the row as if it had no
                # requirements. The /auto-queue/ POST route already does this
                # right (`auto_queue.py:268`); this aligns the VP path.
                def required_types_json(requirements) -> str | None:
                    if not requirements.used_filaments:
                        return None
                    return json.dumps(list(dict.fromkeys(f["type"] for f in requirements.used_filaments)))

                target_model = strict_requirements.model or sliced_model
                created_ids: list[int] = []

                async def attach(db, source) -> None:
                    # Position at the end of pending items so VP-uploads don't
                    # jump ahead of UI submissions. Read inside the publication's
                    # transaction, which is also the one that inserts.
                    max_pos = await db.scalar(
                        sa_select(sa_func.coalesce(sa_func.max(AutoQueueItem.position), 0)).where(
                            AutoQueueItem.status == "pending"
                        )
                    )
                    for offset, requirements in enumerate(plate_requirements, start=1):
                        item = AutoQueueItem(
                            # The sender of a personal code (N37); NULL for the virtual printer's own.
                            created_by_id=sender.user_id if sender is not None else None,
                            queue_source_id=source.id,
                            source_snapshot=queue_sources.snapshot_for(staged.receipt, source),
                            library_file_id=library_file.id,
                            archive_id=None,  # archive created at print-start by _run_print_library_file
                            target_model=target_model,
                            required_filament_types=required_types_json(requirements),
                            filament_overrides=(
                                json.dumps(filament_overrides_json) if filament_overrides_json else None
                            ),
                            plate_id=requirements.resolved_plate_id,
                            position=(max_pos or 0) + offset,
                            status="pending",
                            manual_start=not self.auto_dispatch,
                            bed_levelling=bed_levelling,
                            flow_cali=flow_cali,
                            layer_inspect=layer_inspect,
                            timelapse=timelapse,
                            timelapse_storage=timelapse_storage,
                            # Without a physical target, the slicer's AMS flag cannot specify a feed.
                            feed_policy="auto",
                            force_color_match=self.queue_force_color_match,
                            nozzle_mapping=nozzle_mapping_json,
                            # What the slicer itself chose; the assignment lays it over the profile (m243).
                            slicer_options=_slicer_choices(slicer_opts) or None,
                            # Per-VP auto-print G-code injection opt-in (#1516). Copied
                            # onto the per-printer print_queue item when the scheduler
                            # promotes this router row. No-op unless snippets exist.
                            gcode_injection=self.gcode_injection,
                        )
                        db.add(item)
                        await db.flush()
                        created_ids.append(item.id)

                # The row and the blob's own row are committed together, after the
                # file is in its final place (§5 step 6). A personal code's sender is
                # asked once more inside that transaction, before its first lock.
                await publish_staged(staged, attach, source_access=self._sender_check(sender))
            except BaseException:
                # ⚠️ ONE handler over everything between the copy and the
                # publication — the requirements read, the options session, the
                # JSON building. A second ``try`` starting at the publish left the
                # steps in between able to fail with the staged file still on disk,
                # waiting out the GC's one-hour orphan grace for nothing.
                await discard_staged(staged)
                raise
            if retro:
                # Same late-MQTT insurance as the print_queue path: if the
                # slicer's command lands after the wait window, the retro
                # stamp patches this still-pending row (see #1780 round 3).
                # Prune on write, exactly as the print_queue registry does —
                # nothing pops an entry whose MQTT arrived on time, so without
                # this the dict grows one entry per print over the VP's uptime.
                now = time.monotonic()
                cutoff = now - _RECENT_QUEUE_ITEM_TTL
                self._recent_auto_items = {k: v for k, v in self._recent_auto_items.items() if v[1] > cutoff}
                self._recent_auto_items[options_key] = (list(created_ids), now)
                # ...and the same last-chance: the registry above did not exist
                # while the library save and commit were running, so a command
                # that landed in that window is still sitting in the stash.
                await self._consume_late_slicer_options(options_key)
            from backend.app.services.queue_add_effects import announce_queue_add

            await announce_queue_add(staged.receipt.display_filename, sessions=self._session_factory)
            logger.info(
                "[VP %s] Added to auto-queue (items %s, plates %s, library_file=%s, target_model=%s, force_color=%s)",
                self.name,
                created_ids,
                [requirements.resolved_plate_id for requirements in plate_requirements],
                library_file.id,
                target_model,
                bool(filament_overrides_json),
            )
        except user_codes.SenderRefused as refused:
            logger.warning("[VP %s] %s not queued: %s", self.name, library_file.filename, refused)
        except HTTPException as exc:
            if sender is not None and _is_routing_refusal(exc):
                await self._tell_sender_not_queued(sender, library_file.filename, exc.detail)
            else:
                logger.exception("[VP %s] Error adding to auto-queue: %s", self.name, exc)
        except Exception as e:
            logger.exception("[VP %s] Error adding to auto-queue: %s", self.name, e)

    @staticmethod
    def _extract_plate_indices_from_metadata(file_metadata: dict | None) -> list[int | None]:
        """Return every plate index cached in ``file_metadata['plates']`` (#1733).

        A multi-plate "Send All" 3MF ships every plate in one upload — the
        plates list has one entry per plate, each with its own ``index``.
        Returns one index per plate so the caller can enqueue one queue item
        each. A single-plate "Send" yields a one-element list (prior
        behaviour). Returns ``[None]`` when the metadata is missing / malformed
        / carries no valid index, so the caller still creates exactly one item
        (strict intake must resolve the source before enqueueing).
        """
        if isinstance(file_metadata, dict):
            plates = file_metadata.get("plates")
            if isinstance(plates, list) and plates:
                indices = [
                    p["index"]
                    for p in plates
                    if isinstance(p, dict) and isinstance(p.get("index"), int) and p["index"] >= 1
                ]
                if indices:
                    return indices
        return [None]

    async def _find_best_queue(
        self, db, sliced_model: str | None, sliced_nozzle: float | str | None = None, *, scope=None
    ):
        """Find the best printer queue for this job.

        ``scope``: the printers a personal code's sender reaches (``core/printer_scope``); a printer
        outside it is never chosen, the target included. None -- every printer.

        If target_printer_id is set, online, and model-compatible → use it.
        Otherwise, find the least busy online exact printer, then a compatible
        one when the AutoQueue fallback setting is enabled.
        Returns None if no matching printer is available (file should go
        to library only).

        "Least busy" = lowest total queue time (current print remaining +
        sum of pending print times). Pending-time accounting walks both
        archive- and library-file-backed queue items so the redesigned
        ingestion path (Audit-2 0.4.2) doesn't make the queue look
        artificially empty.
        """
        from sqlalchemy import select as sa_select
        from sqlalchemy.sql import func as sa_func

        from backend.app.core import printer_scope
        from backend.app.models.archive import PrintArchive
        from backend.app.models.library import LibraryFile
        from backend.app.models.print_queue import PrintQueueItem
        from backend.app.models.printer import Printer
        from backend.app.models.printer_queue import PrinterQueue
        from backend.app.models.settings import Settings
        from backend.app.services.print_scheduler import _installed_nozzle_diameters, _nozzle_mismatch_message
        from backend.app.services.printer_manager import printer_manager
        from backend.app.utils.model_compatibility import model_compatibility

        try:
            sliced_nozzle = float(sliced_nozzle) if sliced_nozzle is not None else None
        except (TypeError, ValueError):
            sliced_nozzle = None
        if sliced_nozzle is not None and (not math.isfinite(sliced_nozzle) or sliced_nozzle <= 0):
            sliced_nozzle = None

        def known_diameters(printer_id, state):
            # Match routing/dispatch: rack hotends count; an empty carriage's
            # stale diameter does not. Legacy state is only a no-evidence fallback.
            snapshot = printer_manager.get_feed_snapshot(printer_id)
            diameters = snapshot.nozzle_diameters if snapshot else {}
            if diameters:
                return sorted({diameter for values in diameters.values() for diameter in values})
            return _installed_nozzle_diameters(state)

        # If explicit target is set and printer is online, use it directly
        if self.target_printer_id:
            state = printer_manager.get_status(self.target_printer_id)
            if state and state.connected and printer_scope.allows(scope, self.target_printer_id):
                result = await db.execute(
                    sa_select(PrinterQueue, Printer.model)
                    .join(Printer, Printer.id == PrinterQueue.printer_id)
                    .where(PrinterQueue.printer_id == self.target_printer_id)
                )
                row = result.one_or_none()
                if (
                    row
                    and not _nozzle_mismatch_message(sliced_nozzle, known_diameters(self.target_printer_id, state))
                    and model_compatibility(
                        sliced_model,
                        printer_manager.effective_model_for(self.target_printer_id, row[1]),
                    )
                    != "incompatible"
                ):
                    queue = row[0]
                    return queue
            logger.info(
                "[VP %s] Target printer %s unavailable or incompatible, searching alternatives",
                self.name,
                self.target_printer_id,
            )

        if not sliced_model:
            logger.info("[VP %s] No sliced_for_model on library file, cannot auto-assign to queue", self.name)
            return None

        setting = await db.scalar(sa_select(Settings.value).where(Settings.key == "auto_queue_compatible_models"))
        allow_compatible = isinstance(setting, str) and setting.lower() == "true"

        # Normalize model aliases and evaluate the target's directed BS row.
        result = await db.execute(
            sa_select(PrinterQueue, Printer.model)
            .join(Printer, Printer.id == PrinterQueue.printer_id)
            .where(Printer.is_active.is_(True), Printer.archived.is_(False))
        )
        matching_queues = result.all()

        # Filter to online and calculate total queue time
        candidates: list[tuple[int, int, PrinterQueue]] = []
        for queue, physical_model in matching_queues:
            if not printer_scope.allows(scope, queue.printer_id):
                continue
            state = printer_manager.get_status(queue.printer_id)
            if not state or not state.connected:
                continue
            if _nozzle_mismatch_message(sliced_nozzle, known_diameters(queue.printer_id, state)):
                continue
            verdict = model_compatibility(
                sliced_model,
                printer_manager.effective_model_for(queue.printer_id, physical_model),
            )
            if verdict != "exact" and not (allow_compatible and verdict == "compatible"):
                continue

            # Current print remaining (minutes → seconds)
            current_remaining = state.remaining_time * 60 if state.remaining_time > 0 else 0

            # Pending items: COALESCE(archive.print_time_seconds,
            # library_file.file_metadata->>'print_time_seconds') so a
            # queue full of library-file dispatches still contributes
            # to the busy-score. JSON path syntax differs between
            # SQLite and Postgres — fall back to summing in Python so
            # the comparator stays portable.
            pending_rows = await db.execute(
                sa_select(
                    sa_func.coalesce(PrintArchive.print_time_seconds, 0),
                    LibraryFile.file_metadata,
                )
                .select_from(PrintQueueItem)
                .join(PrintArchive, PrintArchive.id == PrintQueueItem.archive_id, isouter=True)
                .join(LibraryFile, LibraryFile.id == PrintQueueItem.library_file_id, isouter=True)
                .where(PrintQueueItem.queue_id == queue.id, PrintQueueItem.status == "pending")
            )
            pending_time = 0
            for archive_secs, lib_meta in pending_rows.all():
                if archive_secs:
                    pending_time += int(archive_secs)
                    continue
                if isinstance(lib_meta, dict):
                    secs = lib_meta.get("print_time_seconds")
                    if isinstance(secs, int) and secs > 0:
                        pending_time += secs
            candidates.append((0 if verdict == "exact" else 1, current_remaining + pending_time, queue))

        if not candidates:
            return None

        # Exact first, then least busy and printer ID for determinism.
        candidates.sort(key=lambda c: (c[0], c[1], c[2].printer_id))
        return candidates[0][2]

    # -- Cert + advertise (#1070 post-rip-out) --

    def _resolve_cert_and_advertise(self) -> tuple[Path, Path, str]:
        """Return (cert_path, key_path, advertise_address) for TLS services.

        Always uses the self-signed CA flow — BambuStudio / OrcaSlicer's
        printer-MQTT trust path validates only against the bundled BBL CA
        (not the system trust store), so a publicly-trusted Let's Encrypt
        cert via ``tailscale cert`` would never validate. The Tailscale
        toggle is now informational only — when ON the VP card surfaces
        the host's Tailscale IP / MagicDNS hostname so users know which
        endpoint to paste into the slicer; the cert itself is unaffected.
        """
        cert_path, key_path = self.generate_certificates()
        advertise = self.remote_interface_ip or self.bind_ip or ""
        return cert_path, key_path, advertise

    # -- Service lifecycle --

    def _prepare_start(self):
        if restore_required():
            return False
        if self.activities.closing:
            if self._stop_task is None or not self._stop_task.done() or self._stop_task.cancelled():
                return False
            if self._stop_task.exception() is not None:
                return False
            # Proven ordinary/startup-failure cleanup can be retried. Restore
            # never reaches this reset because its canonical latch stays set.
            self.activities = Activities()
            self._stop_task = None
            self._owner_closed = False
        self._down_services = []
        return True

    async def start_server(self) -> bool:
        """Start all listeners, or release the entire partially started VP."""
        if not self._prepare_start():
            return False
        started = False
        try:
            await self._start_server()
            started = True
        except (ServicesNotStarted, AdmissionClosed) as exc:
            if self._owner_closed or restore_required():
                # Retired or restoring while it started: closed, not down.
                logger.info("[VP %s] Start abandoned: the VP is closing", self.name)
            else:
                # Each service logged its own bind error; this line says the VP is down.
                self._down_services = getattr(exc, "names", [])
                logger.warning(
                    "[VP %s] Not started on %s: %s could not start",
                    self.name,
                    self.bind_ip or "0.0.0.0",  # nosec B104
                    ", ".join(self._down_services),
                )
        except Exception:
            self._down_services = ["FTP", "MQTT", "Bind", "SSDP"]
            logger.exception(
                "[VP %s] Server-mode startup failed on %s; check that the bind IP is assigned "
                "to this host and the required ports are available",
                self.name,
                self.bind_ip or "0.0.0.0",
            )
        finally:
            # Also runs on cancellation and on failures during service creation.
            if not started:
                await self.stop_server()

        if started:
            logger.info("[VP %s] Server-mode services started on %s", self.name, self.bind_ip or "0.0.0.0")
        return started

    async def _start_server(self) -> None:
        """Start server-mode services (FTP, MQTT, SSDP, Bind) on this VP's bind_ip."""
        if self.activities.closed:
            raise AdmissionClosed()
        logger.info("[VP %s] Starting server-mode services on %s", self.name, self.bind_ip)

        cert_path, key_path, advertise_addr = self._resolve_cert_and_advertise()
        bind_addr = self.bind_ip or "0.0.0.0"  # nosec B104

        async def run_with_logging(coro, svc_name):
            try:
                if self.activities.closed:
                    coro.close()
                    return
                await coro
            except Exception as e:
                logger.error("[VP %s] %s failed: %s", self.name, svc_name, e)

        self._tasks = []

        # FTP server. Each VP gets a non-overlapping passive-mode port slice
        # derived from its DB id so bridge-mode Docker users only have to expose
        # a narrow range (#1646). Default slice is 10 ports per VP; see
        # ftp_server.compute_passive_port_slice for the wrap-around behaviour on
        # installs with very high VP ids.
        passive_port_min, passive_port_max = compute_passive_port_slice(self.id)
        self._ftp = VirtualPrinterFTPServer(
            upload_dir=self.upload_dir,
            access_code=self.access_code,
            cert_path=cert_path,
            key_path=key_path,
            on_file_received=self.on_file_received,
            activities=self.activities,
            bind_address=bind_addr,
            vp_name=self.name,
            on_upload_start=self.on_upload_start,
            on_upload_end=self.on_upload_end,
            passive_port_min=passive_port_min,
            passive_port_max=passive_port_max,
            authenticate_user=self.authenticate_user_code,
        )
        self._tasks.append(
            asyncio.create_task(
                run_with_logging(self._ftp.start(), "FTP"),
                name=f"vp_{self.id}_ftp",
            )
        )

        # MQTT server
        self._mqtt = SimpleMQTTServer(
            serial=self.serial,
            access_code=self.access_code,
            cert_path=cert_path,
            key_path=key_path,
            on_print_command=self.on_print_command,
            activities=self.activities,
            model=self.model or DEFAULT_VIRTUAL_PRINTER_MODEL,
            bind_address=bind_addr,
            vp_name=self.name,
            nozzle_diameter=self.nozzle_diameter,
            nozzle_flow=self.nozzle_flow,
            has_target=self.target_printer_id is not None,
            authenticate_user=self.authenticate_user_code,
            authorize_control=self.user_may_control_target,
            recheck_user=self.user_still_signed_in,
        )
        self._tasks.append(
            asyncio.create_task(
                run_with_logging(self._mqtt.start(), "MQTT"),
                name=f"vp_{self.id}_mqtt",
            )
        )

        # MQTT bridge — fans out the target printer's pushes to slicers
        # connected to this VP and forwards their commands back to the
        # printer. Only meaningful when a target printer is configured AND
        # printer_manager was injected (it always is at runtime; tests may
        # omit it).
        if self.target_printer_id is not None and self._printer_manager is not None:
            self._mqtt_bridge = MQTTBridge(
                vp_id=self.id,
                vp_name=self.name,
                vp_serial=self.serial,
                target_printer_id=self.target_printer_id,
                mqtt_server=self._mqtt,
                printer_manager=self._printer_manager,
            )
            self._mqtt.set_bridge(self._mqtt_bridge)

            # Camera passthrough. BambuStudio / OrcaSlicer connect the "camera"
            # button to the device IP they bound on (the VP), not the IP in the
            # printer's ``ipcam.rtsp_url``. Without a listener the slicer gets
            # connection refused → "LAN connection failed" (RTSP models) or
            # OrcaSlicer error ``[2:-10061]`` (chamber-image models, #1868).
            # Same raw TCP pass-through used by SlicerProxyManager in proxy mode.
            #
            # The port depends on the TARGET printer's model:
            #   RTSPS (X1/X2/H2/P2S)        → 322
            #   chamber-image (A1/P1P/P1S)  → 6000
            #
            # ``get_camera_port()`` is the same source of truth used by
            # ``routes/camera.py``, so slicer and BamDude UI agree. Model comes
            # from the physical printer's client, NOT ``self.model`` — the VP's
            # spoofed identity has no bearing on how the real device serves its
            # camera. The ``_rtsp_proxy`` attribute name is kept for a tight diff;
            # it doubles as chamber-image passthrough on A1/P1.
            await self.reconcile_camera_proxy()
            if self.activities.closed:
                raise AdmissionClosed()

        # Bind server
        self._bind = BindServer(
            serial=self.serial,
            model=self.model or DEFAULT_VIRTUAL_PRINTER_MODEL,
            name=self.name,
            bind_address=bind_addr,
            cert_path=cert_path,
            key_path=key_path,
        )
        self._tasks.append(
            asyncio.create_task(
                run_with_logging(self._bind.start(), "Bind"),
                name=f"vp_{self.id}_bind",
            )
        )

        # SSDP server. ``advertise_addr`` is always an IP (remote_interface_ip
        # or bind_ip) — see ``_prepare_tls``. It is NEVER the tailnet FQDN: the
        # Tailscale LE-cert path was removed (#1070 post-rip-out) because the
        # slicers validate MQTT only against the bundled BBL CA, and their Add
        # Printer dialog takes an IP anyway. Tailscale is network reach only.
        self._ssdp = VirtualPrinterSSDPServer(
            name=self.name,
            serial=self.serial,
            model=self.model or DEFAULT_VIRTUAL_PRINTER_MODEL,
            advertise_ip=advertise_addr,
            bind_ip=bind_addr,
        )
        self._tasks.append(
            asyncio.create_task(
                run_with_logging(self._ssdp.start(), "SSDP"),
                name=f"vp_{self.id}_ssdp",
            )
        )

        # Stop waiting as soon as a child exits, even if it caught its own bind
        # error. A timeout or partial startup must not leave a half-working VP.
        ready_targets = [
            ("FTP", self._ftp.ready),
            ("MQTT", self._mqtt.ready),
            ("Bind", self._bind.ready),
            ("SSDP", self._ssdp.ready),
        ]
        if self._rtsp_proxy:
            ready_targets.append(("Camera", self._rtsp_proxy.ready))
        ready = asyncio.gather(*(event.wait() for _, event in ready_targets))
        try:
            done, _ = await asyncio.wait(
                [ready, *self._tasks],
                timeout=5.0,
                return_when=asyncio.FIRST_COMPLETED,
            )
            exited = [self._service_name(task) for task in self._tasks if task.done()]
            if ready not in done or exited:
                # Settled by the first service that ended, not by the timeout.
                not_ready = [name for name, event in ready_targets if not event.is_set()]
                raise ServicesNotStarted(not_ready or exited)
        finally:
            ready.cancel()
            await asyncio.gather(ready, return_exceptions=True)

        if self.activities.closed:
            raise AdmissionClosed()
        # Attach to the real printer only after every listener is usable.
        if self._mqtt_bridge:
            await self._mqtt_bridge.start()

    def _target_access_code(self) -> str | None:
        """The target printer's own access code, which its camera checks."""
        if self._printer_manager is None or self.target_printer_id is None:
            return None
        client = self._printer_manager.get_client(self.target_printer_id)
        code = getattr(client, "access_code", None) if client is not None else None
        return code if isinstance(code, str) and code else None

    async def _camera_accepted_codes(self, printer_code: str) -> list[list] | None:
        """The codes the camera bridge accepts, as the worker takes them: ``[code, user id or None]``.

        The VP's own, the target printer's own, and the personal codes of the people who may
        watch the target printer now (``user_codes.camera_codes``). None once admission is
        closed; a failed lookup leaves the shared codes.
        """
        accepted: list[list] = [[self.access_code, None]] if self.access_code else []
        if printer_code != self.access_code:
            accepted.append([printer_code, None])
        if self._session_factory is None or self.target_printer_id is None:
            return accepted
        from backend.app.services.virtual_printer import user_codes

        try:
            with self.activities.business():
                async with self._session_factory() as db:
                    personal = await user_codes.camera_codes(db, self.target_printer_id)
        except AdmissionClosed:
            return None
        except Exception as exc:  # noqa: BLE001 -- a lookup error leaves only the shared codes
            logger.error("[VP %s] Personal camera code lookup failed: %s", self.name, type(exc).__name__)
            return accepted
        return accepted + [[code, user_id] for code, user_id in personal]

    def _ensure_camera_codes_refresh(self) -> None:
        if self._camera_codes_task is None or self._camera_codes_task.done():
            self._camera_codes_task = asyncio.create_task(
                self._refresh_camera_codes(), name=f"vp_{self.id}_camera_codes"
            )

    async def _refresh_camera_codes(self) -> None:
        """Give the worker's camera bridge its accepted codes again while its lease lives.

        The worker cannot ask the database, so this is how a renewed code, a disabled person or
        a lost permission reaches it. A failed round is tried again at the next; a new worker
        generation is leased anew by ``reconcile_camera_proxy``.
        """
        from backend.app.services.camera_runtime import WorkerCameraRuntime, get_camera_runtime

        while not self.activities.closed:
            await asyncio.sleep(CAMERA_CODES_REFRESH_SECONDS)
            lease = self._worker_camera_lease
            runtime = get_camera_runtime()
            printer_code = self._target_access_code()
            if lease is None or printer_code is None or not isinstance(runtime, WorkerCameraRuntime):
                continue
            codes = await self._camera_accepted_codes(printer_code)
            if codes is None or lease != self._worker_camera_lease:
                continue
            try:
                await runtime.update_camera_codes(lease, codes=codes, printer_code=printer_code)
            except Exception as exc:  # noqa: BLE001 -- the next round tries again
                logger.warning("[VP %s] Camera codes not refreshed: %s", self.name, type(exc).__name__)

    async def reconcile_camera_proxy(self):
        if self.activities.closed:
            return
        if self._camera_task is None or self._camera_task.done():
            self._camera_task = asyncio.create_task(self._reconcile_camera_owned())
        await asyncio.shield(self._camera_task)

    async def _reconcile_camera_owned(self) -> None:
        """Lease the current target's camera after each worker generation."""
        if self.activities.closed:
            return
        if self.is_proxy:
            if self._proxy is not None:
                await self._proxy.reconcile_camera_proxy()
            return
        if self.target_printer_id is None or self._printer_manager is None:
            return
        client = self._printer_manager.get_client(self.target_printer_id)
        target_ip = getattr(client, "ip_address", None)
        target_model = getattr(client, "model", None)
        from backend.app.services.camera import get_camera_port
        from backend.app.services.camera_runtime import WorkerCameraRuntime, get_camera_runtime
        from backend.app.utils.printer_configs import load_printer_config

        if not target_ip or load_printer_config(target_model) is None:
            return
        runtime = get_camera_runtime()
        if not isinstance(runtime, WorkerCameraRuntime):
            return
        camera_port = get_camera_port(target_model)
        self._worker_camera_lease = None  # old generation's lease is not reusable
        # The bridge signs the slicer in with the printer's own code, so the camera works with
        # the VP's code and personal codes too (N37, upstream 3711fa42a).
        printer_code = self._target_access_code()
        if printer_code is None:
            logger.warning("[VP %s] Camera: the target printer's access code is not known", self.name)
            return
        codes = await self._camera_accepted_codes(printer_code)
        if codes is None:
            return
        try:
            self._worker_camera_lease = await runtime.start_raw_proxy(
                identity=str(uuid.uuid5(uuid.NAMESPACE_URL, f"bamdude:printer:{self.target_printer_id}:builtin")),
                bind_address=self.bind_ip or "0.0.0.0",  # nosec B104
                listen_port=camera_port,
                target_host=target_ip,
                target_port=camera_port,
                bridge={
                    "protocol": "rtsp" if camera_port == 322 else "chamber",
                    "cert_path": str(self.cert_path),
                    "key_path": str(self.key_path),
                    "printer_code": printer_code,
                    "codes": codes,
                },
            )
            if self.activities.closed:
                await runtime.stop_raw_proxy(self._worker_camera_lease)
                self._worker_camera_lease = None
                self.camera_leases_released += 1
            else:
                self._ensure_camera_codes_refresh()
        except Exception as exc:
            if self.activities.closing:
                raise
            logger.warning("[VP %s] Camera worker proxy unavailable: %s", self.name, type(exc).__name__)

    def close_admission(self):
        self._owner_closed = True
        self.activities.closing = True
        for service in (self._ftp, self._mqtt, self._bind, self._rtsp_proxy, self._proxy):
            if service:
                service.close_admission()

    async def stop_server(self):
        if self._stop_task is None:
            self.close_admission()
            self._stop_task = asyncio.create_task(self._stop_owned(), name=f"vp_{self.id}_retire")
        await wait_owned(self._stop_task)

    async def _stop_owned(self):
        await self.activities.join()
        cleanup = Teardown()
        if self._camera_task is not None:
            await cleanup.run(self._camera_task)
        timers = self._finish_tasks | ({self._finish_release_task} if self._finish_release_task is not None else set())
        if self._camera_codes_task is not None:
            timers.add(self._camera_codes_task)
            self._camera_codes_task = None
        for task in timers:
            task.cancel()
        await asyncio.gather(*timers, return_exceptions=True)
        self._finish_tasks.clear()
        self._finish_release_task = None
        if self._mqtt_bridge:
            if await cleanup.run(self._mqtt_bridge.stop()):
                if self._mqtt:
                    self._mqtt.set_bridge(None)
                self._mqtt_bridge = None
        for attr in ("_ftp", "_mqtt", "_bind", "_rtsp_proxy", "_proxy", "_ssdp", "_ssdp_proxy"):
            service = getattr(self, attr)
            if service:
                if not await cleanup.run(service.stop()):
                    continue
                if attr == "_proxy":
                    self.proxy_cuts = dict(service.cuts)
                    self.camera_leases_released += service.camera_leases_released
                elif attr in ("_bind", "_rtsp_proxy"):
                    self.proxy_cuts["bind" if attr == "_bind" else "camera"] = service.connections.cuts
                setattr(self, attr, None)
        await cleanup.run(self._stop_worker_camera())
        await cleanup.run(self._cancel_tasks())
        cleanup.finish()

    async def _stop_worker_camera(self):
        if self._worker_camera_lease:
            from backend.app.services.camera_runtime import WorkerCameraRuntime, get_camera_runtime

            runtime = get_camera_runtime()
            if not isinstance(runtime, WorkerCameraRuntime):
                raise VPDrainRefused("camera_owner_missing")
            await runtime.stop_raw_proxy(self._worker_camera_lease)
            self._worker_camera_lease = None
            self.camera_leases_released += 1

    async def start_proxy(self) -> bool:
        """Start proxy mode services, or release what a failed start began."""
        if not self._prepare_start():
            return False
        started = False
        try:
            self._start_proxy_services()
            started = True
        except Exception:
            self._down_services = ["Proxy"]
            logger.exception("[VP %s] Proxy mode failed to start", self.name)
        finally:
            if not started:
                await self.stop_server()
        return started

    def _start_proxy_services(self) -> None:
        """Create the proxy and its SSDP and start their tasks; no await."""
        logger.info("[VP %s] Starting proxy mode to %s", self.name, self.target_printer_ip)

        # Self-signed cert path; the advertise_addr is unused by proxy SSDP
        # (it has its own advertise_ip wired below).
        cert_path, key_path, _ = self._resolve_cert_and_advertise()

        target_client = (
            self._printer_manager.get_client(self.target_printer_id)
            if self._printer_manager is not None and self.target_printer_id is not None
            else None
        )
        self._proxy = SlicerProxyManager(
            target_host=self.target_printer_ip,
            target_model=getattr(target_client, "model", None),
            target_firmware=getattr(getattr(target_client, "state", None), "firmware_version", None),
            target_printer_id=self.target_printer_id,
            cert_path=cert_path,
            key_path=key_path,
            on_activity=lambda n, m: logger.info("[VP %s] Proxy %s: %s", self.name, n, m),
            bind_address=self.bind_ip or "0.0.0.0",  # nosec B104
            bind_identity={
                "serial": self.target_printer_serial or self.serial,
                "model": self.model or DEFAULT_VIRTUAL_PRINTER_MODEL,
                "name": self.name,
                "version": "01.00.00.00",
            },
        )

        async def run_with_logging(coro, svc_name):
            try:
                if self.activities.closed:
                    coro.close()
                    return
                await coro
            except Exception as e:
                logger.error("[VP %s] %s failed: %s", self.name, svc_name, e)

        self._tasks = []

        # SSDP for proxy
        proxy_serial = self.target_printer_serial or self.serial
        if self.remote_interface_ip:
            from backend.app.services.network_utils import find_interface_for_ip

            local_iface = find_interface_for_ip(self.target_printer_ip)
            if local_iface:
                self._ssdp_proxy = SSDPProxy(
                    local_interface_ip=local_iface["ip"],
                    remote_interface_ip=self.remote_interface_ip,
                    target_printer_ip=self.target_printer_ip,
                    name=self.name,
                )
                self._tasks.append(
                    asyncio.create_task(
                        run_with_logging(self._ssdp_proxy.start(), "SSDP Proxy"),
                        name=f"vp_{self.id}_ssdp_proxy",
                    )
                )
            else:
                self._start_fallback_ssdp(proxy_serial, run_with_logging)
        else:
            self._start_fallback_ssdp(proxy_serial, run_with_logging)

        self._tasks.append(
            asyncio.create_task(
                run_with_logging(self._proxy.start(), "Proxy"),
                name=f"vp_{self.id}_proxy",
            )
        )

    def _start_fallback_ssdp(self, proxy_serial: str, run_with_logging) -> None:
        """Start single-interface SSDP server as fallback for proxy mode."""
        self._ssdp = VirtualPrinterSSDPServer(
            name=f"{self.name} (Proxy)",
            serial=proxy_serial,
            model=self.model or DEFAULT_VIRTUAL_PRINTER_MODEL,
            advertise_ip=self.bind_ip or "",
            bind_ip=self.bind_ip or "",
        )
        self._tasks.append(
            asyncio.create_task(
                run_with_logging(self._ssdp.start(), "SSDP"),
                name=f"vp_{self.id}_ssdp",
            )
        )

    async def stop_proxy(self):
        await self.stop_server()

    async def _cancel_tasks(self):
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def get_status(self) -> dict:
        """Get status for this instance."""
        quiet = (
            self.activities.closing
            and self._stop_task is not None
            and self._stop_task.done()
            and not self._stop_task.cancelled()
            and self._stop_task.exception() is None
        )
        status: dict = {
            "running": self.is_running and not self.activities.closing and not self._config_pending,
            "runtime_state": "stopped"
            if quiet
            else "stopping"
            if self.activities.closing or self._config_pending
            else "running",
            "runtime_proven": quiet or (not self.activities.closing and not self._config_pending),
            "pending_files": len(self._pending_files),
            "tailscale_disabled": self.tailscale_disabled,
        }
        if self.is_proxy and self._proxy:
            status["proxy"] = self._proxy.get_status()
        return status


class VirtualPrinterManager:
    """Multi-instance virtual printer registry and orchestrator.

    Every VP runs its own independent services on a dedicated bind IP.
    """

    # How often the supervisor looks for a VP whose services are down, and how
    # long it waits between restarts of one: doubling from the shortest delay to
    # the longest, back to the shortest once the VP runs again.
    SUPERVISE_INTERVAL = 10.0
    RESTART_BACKOFF_MIN = 10.0
    RESTART_BACKOFF_MAX = 300.0

    def __init__(self):
        self._session_factory: Callable | None = None
        self._printer_manager: PrinterManager | None = None
        self._instances: dict[int, VirtualPrinterInstance] = {}
        # Serialises sync_from_db — concurrent PUT /virtual-printers/{id} routes
        # all reconcile through here; without the lock a start/stop sequence
        # races and can leave duplicate sub-services bound to the same port or
        # orphan still-running tasks (upstream Bambuddy v0.2.4.5).
        self._sync_lock = asyncio.Lock()
        self._sync_task = None
        self._sync_revision = 0
        self._starts = {}
        self._camera_tasks = set()
        self._retiring = {}
        self._unproven = {}
        self._deletions = {}
        self._drain_task = None
        self._drain_instances = set()
        self.drain_timeout = DRAIN_TIMEOUT
        self._supervisor_task = None
        # vp_id -> (delay, due): the restart backoff of a VP that is down.
        self._restart_backoff: dict[int, tuple[float, float]] = {}

        # Directories
        self._base_dir = app_settings.base_dir / "virtual_printer"

        # Ensure base directories exist
        self._ensure_base_directories()

    def _ensure_base_directories(self) -> None:
        """Create base directories at startup."""
        for dir_path in [self._base_dir, self._base_dir / "uploads", self._base_dir / "certs"]:
            try:
                dir_path.mkdir(parents=True, exist_ok=True)
            except PermissionError:
                logger.error(
                    f"Cannot create directory {dir_path}: Permission denied. "
                    f"For Docker: ensure the data volume is writable by the container user. "
                    f"For bare metal: run 'sudo chown -R $(whoami) {self._base_dir}'"
                )

    def set_session_factory(self, session_factory: Callable) -> None:
        """Set the database session factory."""
        self._session_factory = session_factory

    def set_printer_manager(self, printer_manager: "PrinterManager") -> None:
        """Inject the global ``printer_manager`` so non-proxy VPs can mirror their target's MQTT stream."""
        self._printer_manager = printer_manager

    def get_ca_certificate_info(self) -> dict:
        """Return the shared virtual-printer CA certificate for slicer-trust import.

        The CA is shared by every VP (one import covers all of them). It is
        generated on demand here if no VP has triggered cert generation yet,
        so the "copy/download certificate" UI works even before the first VP
        is enabled.
        """
        if self._admission_closed():
            raise AdmissionClosed("Virtual printer access is paused for restore; restart after restoring.")
        certs_dir = self._base_dir / "certs"
        cert_service = CertificateService(cert_dir=certs_dir, shared_ca_dir=certs_dir)
        return cert_service.get_ca_certificate_info()

    @property
    def is_enabled(self) -> bool:
        """Check if any virtual printer is running."""
        return len(self._instances) > 0

    def _admission_closed(self):
        return restore_required() or self._drain_task is not None

    def mark_config_pending(self, vp_id):
        """The saved VP is unproven even while the runner is busy elsewhere."""
        if not self._admission_closed():
            instance = self.get_instance(vp_id)
            if instance is not None:
                instance._config_pending = True

    def mark_target_config_pending(self, printer_id):
        """Printer deletion can save target detaches behind another retirement."""
        for instance in self._instances.values():
            if instance.target_printer_id == printer_id:
                self.mark_config_pending(instance.id)

    async def sync_from_db(self):
        if self._admission_closed() or not self._session_factory:
            return
        async with self._sync_lock:
            if self._admission_closed():
                return
            self._sync_revision += 1
            if self._sync_task is None or self._sync_task.done():
                self._sync_task = asyncio.create_task(self._sync_runner(), name="vp_sync")
            task = self._sync_task
        try:
            await wait_owned(task, self.drain_timeout)
        except VPDrainRefused:
            logger.warning("VP configuration saved; runtime stopping, unproven")

    async def _sync_runner(self):
        try:
            while not self._admission_closed():
                revision = self._sync_revision
                await self._sync_from_db_locked()
                if revision == self._sync_revision:
                    return
        finally:
            for instance in self._instances.values():
                instance._config_pending = False

    async def _sync_from_db_locked(self) -> None:
        """Serial sync runner body. It NEVER holds _sync_lock across awaits."""
        if self._admission_closed():
            return
        revision = self._sync_revision
        from sqlalchemy import select

        from backend.app.models.printer import Printer
        from backend.app.models.virtual_printer import VirtualPrinter

        async with self._session_factory() as db:
            result = await db.execute(
                select(VirtualPrinter).where(VirtualPrinter.enabled == True).order_by(VirtualPrinter.position)  # noqa: E712
            )
            enabled_vps = result.scalars().all()

        if self._admission_closed():
            return
        # Stop instances that are no longer enabled or changed mode
        enabled_ids = {vp.id for vp in enabled_vps}
        for vp_id in list(self._instances.keys()):
            if vp_id not in enabled_ids:
                await self.remove_instance(vp_id)

        # Look up printer IPs for proxy VPs
        proxy_vps = [vp for vp in enabled_vps if vp.mode == "proxy"]
        proxy_ips: dict[int, tuple[str, str]] = {}
        if proxy_vps:
            async with self._session_factory() as db:
                for pvp in proxy_vps:
                    if pvp.target_printer_id:
                        result = await db.execute(select(Printer).where(Printer.id == pvp.target_printer_id))
                        printer = result.scalar_one_or_none()
                        if printer:
                            proxy_ips[pvp.id] = (printer.ip_address, printer.serial_number)

        # Detect config changes on running instances and restart if needed
        for vp in enabled_vps:
            if self._admission_closed():
                return
            instance = self._instances.get(vp.id)
            if not instance:
                continue

            # A new name is a hot update too: discovery answers with it from the next pass.
            instance.rename(vp.name)

            # Advertised nozzle changes are hot updates, not reasons to drop
            # slicer/FTP sessions. Saved values remain inert while bound.
            instance.nozzle_diameter = vp.nozzle_diameter
            instance.nozzle_flow = vp.nozzle_flow
            if instance._mqtt is not None:
                instance._mqtt.nozzle_diameter = vp.nozzle_diameter
                instance._mqtt.nozzle_flow = vp.nozzle_flow

            # Proxy mode: detect a target-printer IP / serial change picked up by
            # the ``proxy_ips`` resolve above. Without this a DHCP renewal that
            # hands the target a new IP leaves the running proxy forwarding to
            # the stale address until the user manually toggles the VP (#1552
            # follow-up family, upstream v0.2.4.5). ``target_printer_id`` alone
            # doesn't catch it — the config still points at the same printer.
            proxy_target_changed = False
            if vp.mode == "proxy":
                fresh = proxy_ips.get(vp.id)
                if fresh is not None:
                    fresh_ip, fresh_serial = fresh
                    if instance.target_printer_ip != fresh_ip or instance.target_printer_serial != fresh_serial:
                        proxy_target_changed = True

            changed = (
                instance.mode != vp.mode
                or instance.model != (vp.model or DEFAULT_VIRTUAL_PRINTER_MODEL)
                or instance.access_code != (vp.access_code or "")
                or instance.bind_ip != (vp.bind_ip or "")
                or instance.remote_interface_ip != (vp.remote_interface_ip or "")
                or instance.target_printer_id != vp.target_printer_id
                or instance.target_folder_id != vp.target_folder_id
                or instance.auto_dispatch != vp.auto_dispatch
                or instance.queue_force_color_match != vp.queue_force_color_match
                or instance.gcode_injection != vp.gcode_injection
                or instance.save_ams_mapping != vp.save_ams_mapping
                or instance.send_to_library != vp.send_to_library
                or proxy_target_changed
                # tailscale_disabled is informational only (#1070 post-rip-out):
                # the toggle decides whether the VP card surfaces the host's
                # Tailscale IP / hostname, but does NOT change the cert path
                # (always self-signed) or the bind / advertise behaviour, so a
                # flip doesn't need a service restart. Keep the field on the
                # instance + on get_status, just don't diff it here.
            )

            if changed:
                instance._config_pending = True
                logger.info(
                    "VP %s config changed (mode: %s→%s), restarting",
                    instance.name,
                    instance.mode,
                    vp.mode,
                )
                await self.remove_instance(vp.id)

        # Start instances for all enabled VPs (skip already running)
        for vp in enabled_vps:
            if self._admission_closed():
                return
            if vp.id in self._unproven:
                # A failed owner cannot share its ports with a replacement.
                continue
            deletion = self._deletions.get(vp.id)
            if deletion is not None:
                await deletion["done"].wait()
                if self._admission_closed():
                    return
                if vp.id in self._deletions:
                    continue
            if vp.id in self._retiring:
                try:
                    await self._retiring[vp.id][1]
                except Exception:
                    logger.exception("VP %s retirement unproven; continuing other VPs", vp.id)
                    continue
                if self._admission_closed():
                    return
            if revision != self._sync_revision:
                return
            if vp.id in self._instances:
                continue

            if vp.mode == "proxy":
                ip_info = proxy_ips.get(vp.id)
                if not ip_info:
                    logger.warning("Proxy VP %s: target printer not found, skipping", vp.name)
                    continue
                target_ip, target_serial = ip_info
                async with self._sync_lock:
                    if self._admission_closed():
                        return
                    instance = VirtualPrinterInstance(
                        vp_id=vp.id,
                        name=vp.name,
                        mode=vp.mode,
                        model=vp.model or DEFAULT_VIRTUAL_PRINTER_MODEL,
                        access_code=vp.access_code or "",
                        serial_suffix=vp.serial_suffix,
                        target_printer_ip=target_ip,
                        target_printer_serial=target_serial,
                        target_printer_id=vp.target_printer_id,
                        # Unused by a proxy, and still compared by the change check above: left
                        # out, a row that kept the folder of its earlier mode restarted on every sync.
                        target_folder_id=vp.target_folder_id,
                        auto_dispatch=vp.auto_dispatch,
                        queue_force_color_match=vp.queue_force_color_match,
                        gcode_injection=vp.gcode_injection,
                        save_ams_mapping=vp.save_ams_mapping,
                        send_to_library=vp.send_to_library,
                        nozzle_diameter=vp.nozzle_diameter,
                        nozzle_flow=vp.nozzle_flow,
                        bind_ip=vp.bind_ip or "",
                        remote_interface_ip=vp.remote_interface_ip or "",
                        tailscale_disabled=vp.tailscale_disabled,
                        base_dir=self._base_dir,
                        session_factory=self._session_factory,
                        printer_manager=self._printer_manager,
                    )
                    self._instances[vp.id] = instance
                    start = asyncio.create_task(instance.start_proxy())
                    self._starts[vp.id] = start
                if await start:
                    logger.info("Started proxy VP: %s → %s (bind=%s)", instance.name, target_ip, instance.bind_ip)
            else:
                async with self._sync_lock:
                    if self._admission_closed():
                        return
                    instance = VirtualPrinterInstance(
                        vp_id=vp.id,
                        name=vp.name,
                        mode=vp.mode,
                        model=vp.model or DEFAULT_VIRTUAL_PRINTER_MODEL,
                        access_code=vp.access_code or "",
                        serial_suffix=vp.serial_suffix,
                        target_printer_id=vp.target_printer_id,
                        target_folder_id=vp.target_folder_id,
                        auto_dispatch=vp.auto_dispatch,
                        queue_force_color_match=vp.queue_force_color_match,
                        gcode_injection=vp.gcode_injection,
                        save_ams_mapping=vp.save_ams_mapping,
                        send_to_library=vp.send_to_library,
                        nozzle_diameter=vp.nozzle_diameter,
                        nozzle_flow=vp.nozzle_flow,
                        bind_ip=vp.bind_ip or "",
                        remote_interface_ip=vp.remote_interface_ip or "",
                        tailscale_disabled=vp.tailscale_disabled,
                        base_dir=self._base_dir,
                        session_factory=self._session_factory,
                        printer_manager=self._printer_manager,
                    )
                    self._instances[vp.id] = instance
                    start = asyncio.create_task(instance.start_server())
                    self._starts[vp.id] = start
                if await start:
                    logger.info("Started server-mode VP: %s on %s", instance.name, vp.bind_ip)

    def start_supervisor(self):
        """Restart, from now on, any VP whose services are down.

        A VP whose bind address is not assigned yet when BamDude starts (a DHCP
        interface still waiting for its lease) cannot bind; nothing else would
        try again until the VP was turned off and on.
        """
        if self._admission_closed():
            return
        if self._supervisor_task is None or self._supervisor_task.done():
            self._supervisor_task = asyncio.create_task(self._supervise(), name="vp_supervisor")

    async def _supervise(self):
        loop = asyncio.get_running_loop()
        while not self._admission_closed():
            await asyncio.sleep(self.SUPERVISE_INTERVAL)
            try:
                await self._restart_ended(loop.time())
            except Exception:
                logger.exception("Virtual printer supervisor check failed")

    async def _restart_ended(self, now):
        """Restart each VP whose core services are down, with a backoff.

        Decided under ``_sync_lock`` and published in ``_starts`` as a sync's
        start is, so a retirement joins it; awaited outside the lock. A VP a
        sync is about to change, a deletion holds, or whose start is still
        running is left to its owner. Logs once when a VP goes down and once
        when it runs again; the attempts between log only what the services say.
        """
        restarts = []
        async with self._sync_lock:
            if self._admission_closed():
                return
            for vp_id in list(self._restart_backoff):
                if vp_id not in self._instances:
                    del self._restart_backoff[vp_id]
            if self._sync_task is not None and not self._sync_task.done():
                return
            for vp_id, instance in self._instances.items():
                start = self._starts.get(vp_id)
                if (start is not None and not start.done()) or instance._config_pending or vp_id in self._deletions:
                    continue
                ended = instance.ended_services()
                backoff = self._restart_backoff.get(vp_id)
                if not ended:
                    if backoff is not None and instance.is_running and instance._stop_task is None:
                        del self._restart_backoff[vp_id]
                        logger.info("[VP %s] Running again", instance.name)
                    continue
                if backoff is None:
                    logger.warning(
                        "[VP %s] %s stopped, the VP is unreachable; restarting it until it starts",
                        instance.name,
                        ", ".join(ended),
                    )
                    delay = self.RESTART_BACKOFF_MIN
                else:
                    delay, due = backoff
                    if now < due:
                        continue
                    delay = min(delay * 2, self.RESTART_BACKOFF_MAX)
                self._restart_backoff[vp_id] = (delay, now + delay)
                task = asyncio.create_task(self._restart_owned(instance, ended), name=f"vp_restart_{vp_id}")
                self._starts[vp_id] = task
                restarts.append((instance, task))
        if restarts:
            # Observed, never cancelled: a drain cancels the supervisor, not a start it joins.
            await asyncio.wait([task for _, task in restarts])
            for instance, task in restarts:
                if not task.cancelled() and task.exception() is not None:
                    logger.error("[VP %s] Restart failed", instance.name, exc_info=task.exception())

    async def _restart_owned(self, instance, ended):
        """Stop a VP whose services are down and start it again with the same settings."""
        if instance._stop_task is None:
            # Named before the stop: a stop that outlives its wait still leaves the VP down.
            instance._down_services = list(ended)
            await instance.stop_server()
        # A sync, a deletion or a drain may have retired it meanwhile; a retired VP never starts.
        if self._admission_closed() or self._instances.get(instance.id) is not instance:
            return False
        return await (instance.start_proxy() if instance.is_proxy else instance.start_server())

    def _retire_locked(self, vp_id):
        # Synchronous helper: an already-locked caller MUST NOT reacquire Lock.
        if vp_id in self._retiring:
            return self._retiring[vp_id][1]
        instance = self._instances.pop(vp_id, None)
        if instance is None:
            return None
        instance.close_admission()
        task = asyncio.create_task(self._retire_owned(instance), name=f"vp_retire_{vp_id}")
        self._retiring[vp_id] = (instance, task)
        return task

    async def _retire_owned(self, instance):
        # Instance's bounded observer may expire; retain/join its actual owner.
        try:
            cleanup = Teardown()
            try:
                await (instance.stop_proxy() if instance.is_proxy else instance.stop_server())
            except VPDrainRefused:
                if instance._stop_task is None:
                    raise
                await cleanup.run(instance._stop_task)
            start = self._starts.pop(instance.id, None)
            if start is not None:
                # A completed startup failure is not pending work either.
                await asyncio.gather(start, return_exceptions=True)
            cleanup.finish()
        except BaseException:
            self._unproven[instance.id] = instance
            deletion = self._deletions.get(instance.id)
            if deletion is not None:
                # Wake sync without releasing the ID or claiming cleanup proof.
                deletion["done"].set()
            raise
        finally:
            self._retiring.pop(instance.id, None)
            if instance.id not in self._unproven:
                self._finish_deleted_uploads(instance.id)

    def begin_delete(self, vp_id):
        """Reserve this ID through DB deletion and retirement; no filesystem await."""
        if self._admission_closed():
            return None
        record = self._deletions.setdefault(vp_id, {"committed": False, "done": asyncio.Event()})
        return record

    def finish_delete(self, vp_id, record, *, committed):
        if record is None or self._deletions.get(vp_id) is not record:
            return
        if committed:
            record["committed"] = True
            self._finish_deleted_uploads(vp_id)
        elif not record["committed"]:
            self._deletions.pop(vp_id, None)
            record["done"].set()

    def _finish_deleted_uploads(self, vp_id):
        record = self._deletions.get(vp_id)
        if not record or not record["committed"] or self.has_owned_instance(vp_id):
            return
        if restore_required():
            record["done"].set()
            return
        import shutil

        upload_dir = self._base_dir / "uploads" / str(vp_id)
        try:
            if upload_dir.exists():
                shutil.rmtree(upload_dir)
        except OSError:
            # Keep the reservation: a new VP must not inherit this directory.
            logger.exception("VP %s upload cleanup failed; ID remains reserved until restart", vp_id)
            record["done"].set()
            return
        self._deletions.pop(vp_id, None)
        record["done"].set()

    async def remove_instance(self, vp_id):
        self._restart_backoff.pop(vp_id, None)
        if self._admission_closed():
            return False
        if vp_id in self._unproven:
            return False
        async with self._sync_lock:
            if self._admission_closed():
                return False
            task = self._retire_locked(vp_id)
        if task:
            try:
                await wait_owned(task, self.drain_timeout)
            except VPDrainRefused:
                return False
        return True

    def has_owned_instance(self, vp_id):
        return vp_id in self._instances or vp_id in self._retiring or vp_id in self._unproven

    async def stop_all(self):
        try:
            await self.drain_for_restore()
        except VPDrainRefused:
            logger.error("VP shutdown stopping, unproven; owned work retained")

    async def drain_for_restore(self):
        # Publish root BEFORE first await, even before waiting for the short lock.
        if self._drain_task is None:
            self._drain_task = asyncio.create_task(self._drain_owned(), name="vp_restore_drain")
        try:
            return await wait_owned(self._drain_task, self.drain_timeout)
        except VPDrainRefused:
            logger.warning("VP drain unproven; interruptions=%s", self.get_drain_outcome())
            raise

    def get_drain_outcome(self):
        cuts = {}
        leases = missing = 0
        for instance in self._drain_instances:
            current = instance._proxy.interruptions() if instance._proxy else instance.proxy_cuts
            for category, count in current.items():
                cuts[category] = cuts.get(category, 0) + count
            leases += instance.camera_leases_released
            if instance._proxy:
                leases += instance._proxy.camera_leases_released
            missing += instance.missing_options
        return {"proxy_connections_cut": cuts, "camera_leases_released": leases, "uploads_without_options": missing}

    async def _drain_owned(self):
        async with self._sync_lock:
            self._drain_instances.update(self._instances.values())
            self._drain_instances.update(inst for inst, _ in self._retiring.values())
            self._drain_instances.update(self._unproven.values())
            for vp_id in tuple(self._instances):
                self._retire_locked(vp_id)
            tasks = [task for _, task in self._retiring.values()]
            sync = self._sync_task
            cameras = tuple(self._camera_tasks)
            supervisor, self._supervisor_task = self._supervisor_task, None
        if supervisor is not None:
            # Its restarts are in ``_starts``, joined by the retirements below.
            supervisor.cancel()
            await asyncio.gather(supervisor, return_exceptions=True)
        cleanup = Teardown()
        for task in tasks:
            await cleanup.run(task)
        if sync is not None:
            if not sync.done():
                # A sync read can fail independently of retirement proof.
                await asyncio.gather(sync, return_exceptions=True)
            if not sync.cancelled() and sync.exception() is not None:
                logger.warning("Completed VP sync failed: %s", sync.exception())
            self._sync_task = None
        if cameras:
            for task in cameras:
                await cleanup.run(task)
        # A late startup is gated and joined by its retained retirement owner.
        if self._retiring:
            for _, task in tuple(self._retiring.values()):
                await cleanup.run(task)
        cleanup.finish()
        if self._unproven:
            raise VPDrainRefused("cleanup_failed")
        outcome = self.get_drain_outcome()
        logger.info("VP drain proven; interruptions=%s", outcome)
        return outcome

    async def reconcile_camera_proxies(self):
        if self._admission_closed():
            return
        async with self._sync_lock:
            if self._admission_closed():
                return
            instances = tuple(self._instances.values())
            task = asyncio.create_task(self._reconcile_cameras(instances))
            self._camera_tasks.add(task)
        try:
            await asyncio.shield(task)
        finally:
            if task.done():
                self._camera_tasks.discard(task)

    async def _reconcile_cameras(self, instances):
        for instance in instances:
            if not self._admission_closed() and (instance.is_proxy or instance.is_running):
                await instance.reconcile_camera_proxy()

    def get_instance(self, vp_id: int) -> VirtualPrinterInstance | None:
        """Get a running instance by ID."""
        return (
            self._instances.get(vp_id)
            or (self._retiring[vp_id][0] if vp_id in self._retiring else None)
            or self._unproven.get(vp_id)
        )

    def get_all_status(self) -> list[dict]:
        """Get status for all running instances."""
        return [
            {
                "id": inst.id,
                "name": inst.name,
                "mode": inst.mode,
                **inst.get_status(),
            }
            for inst in self._instances.values()
        ]

    # -- Legacy single-printer compat --

    def get_status(self) -> dict:
        """Get status for first virtual printer (backward compat)."""
        if self._instances:
            first = next(iter(self._instances.values()))
            return {
                "enabled": True,
                "running": first.is_running,
                "mode": first.mode,
                "name": first.name,
                "serial": first.serial,
                "model": first.model or DEFAULT_VIRTUAL_PRINTER_MODEL,
                "model_name": VIRTUAL_PRINTER_MODELS.get(
                    first.model or DEFAULT_VIRTUAL_PRINTER_MODEL,
                    first.model or DEFAULT_VIRTUAL_PRINTER_MODEL,
                ),
                "pending_files": first.get_status().get("pending_files", 0),
                **({"target_printer_ip": first.target_printer_ip} if first.is_proxy else {}),
                **({"proxy": first.get_status().get("proxy", {})} if first.is_proxy else {}),
            }
        return {
            "enabled": False,
            "running": False,
            "mode": "file_manager",
            "name": "BamDude",
            "serial": "",
            "model": DEFAULT_VIRTUAL_PRINTER_MODEL,
            "model_name": VIRTUAL_PRINTER_MODELS[DEFAULT_VIRTUAL_PRINTER_MODEL],
            "pending_files": 0,
        }

    async def configure(
        self,
        enabled: bool,
        access_code: str = "",
        mode: str = "file_manager",
        model: str = "",
        target_printer_ip: str = "",
        target_printer_serial: str = "",
        remote_interface_ip: str = "",
    ) -> None:
        """Legacy single-printer configure. Delegates to sync_from_db()."""
        # This method is kept for backward compat with the settings endpoint.
        # The actual work is done by sync_from_db() which reads from the DB.
        await self.sync_from_db()


# Global instance
virtual_printer_manager = VirtualPrinterManager()
