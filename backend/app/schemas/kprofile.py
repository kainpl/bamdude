"""Pydantic schemas for K-profile (pressure advance) management."""

from pydantic import BaseModel


class KProfile(BaseModel):
    """A pressure advance (K) calibration profile stored on the printer."""

    slot_id: int  # Storage slot on printer (limited capacity ~20 slots)
    extruder_id: int = 0  # 0 or 1 for dual nozzle printers
    # H + flow letter + material + "-" + diameter. "HS00-0.4" is a standard-flow
    # stainless 0.4 — "00" is stainless, not hardened ("01").
    nozzle_id: str
    nozzle_diameter: str  # e.g., "0.4"
    filament_id: str  # Bambu filament identifier
    name: str  # User-defined name for the profile
    k_value: str  # Pressure advance coefficient as string, e.g., "0.020000"
    n_coef: str = "0.000000"  # N coefficient (usually 0)
    ams_id: int = 0  # AMS unit ID
    tray_id: int = -1  # AMS tray ID (-1 if not linked)
    setting_id: str | None = None  # Unique setting identifier
    # A direct rack (H3C, P3C): the hotend that measured the row — ``0x10 + addr`` and its
    # serial; -1 / "" elsewhere. Provenance only: the PrintTool tabs filter by it.
    nozzle_pos: int = -1
    nozzle_sn: str = ""


class KProfileCreate(BaseModel):
    """Schema for creating/updating a K-profile."""

    slot_id: int = 0  # Storage slot, 0 for new profiles
    extruder_id: int = 0
    nozzle_id: str
    nozzle_diameter: str
    filament_id: str
    name: str
    k_value: str
    n_coef: str = "0.000000"
    ams_id: int = 0
    tray_id: int = -1
    setting_id: str | None = None
    # A direct rack: the PrintTool's hotend the row is for (``0x10 + addr``, its serial).
    nozzle_pos: int | None = None
    nozzle_sn: str | None = None


class KProfilesResponse(BaseModel):
    """Response containing K-profiles from a printer.

    ``fc_id_by_cali_idx`` maps each live ``cali_idx`` to our stable
    ``filament_calibration.id`` so the frontend can look up locally-stored
    notes (and any other per-FC metadata) without inventing a separate
    identity. The route handler runs :func:`sync_printer_kprofiles_to_cache`
    before building this map so it always covers every live profile.
    """

    profiles: list[KProfile]
    nozzle_diameter: str  # Current nozzle filter
    fc_id_by_cali_idx: dict[int, int] = {}
    # Whether the Standard / High Flow choice means anything on this printer
    # (#1748). BS's own gate for this dialog — see
    # ``printer_configs.supports_nozzle_flow_type``. It rides on this response
    # rather than on ``PrinterResponse`` because half the answer is live MQTT
    # state, and the route that builds this already holds the client; putting it
    # on the printer schema would make a Pydantic model reach into
    # ``printer_manager``. False when the printer has not spoken yet.
    supports_flow_type: bool = False
    # A direct rack (H3C / P3C): its PrintTools, Studio's history tabs "All, 1..N"
    # (``DevNozzleRack::GetTotalRackNozzleCount`` — the printer's inputs); 0 elsewhere.
    print_tool_count: int = 0


class KProfileDelete(BaseModel):
    """Schema for deleting a K-profile."""

    slot_id: int  # cali_idx - calibration index to delete
    extruder_id: int = 0
    nozzle_id: str  # e.g., "HH00-0.4"
    nozzle_diameter: str  # e.g., "0.4"
    filament_id: str  # Bambu filament identifier
    setting_id: str | None = None  # Setting ID (for X1C series)
    # A direct rack: the row's hotend, sent as Studio sends it (``nozzle_pos_id >= 0``).
    nozzle_pos: int | None = None
    nozzle_sn: str | None = None


class KProfileNote(BaseModel):
    """Schema for K-profile notes (stored locally; keyed by our stable
    ``filament_calibration.id`` since m065).

    Backwards compat: clients still send ``setting_id`` as a hint. The backend
    resolves it to the corresponding ``filament_calibration_id`` via the
    printer's live K-profile list — see the route handler for the chain.
    """

    filament_calibration_id: int | None = None
    setting_id: str | None = None
    note: str


class KProfileNoteResponse(BaseModel):
    """Response containing notes for K-profiles."""

    # Keyed by filament_calibration_id (stable PK) since m065. Frontend maps
    # via the cali_idx → fc_id lookup returned by the K-profile endpoint.
    notes: dict[int, str]
