"""Pydantic schemas for slice requests (Phase 1 of 0.5.x slicer cycle)."""

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

# `#RRGGBB` or `#RRGGBBAA`. Bambu Studio writes the 6-digit form into
# `filament_colour` but accepts and round-trips the 8-digit one, and the AMS
# reports colours with an alpha byte, so both have to pass.
_HEX_COLOUR = re.compile(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")

# The most filament entries a slice request or a saved set may name: every slot a Bambu Studio
# project can hold – 32 physical filaments and 64 mixes (``MAX_PHYSICAL_FILAMENT_COUNT``, its mix
# cap) – since an older request names a profile for each mix row too, trimmed before anything is
# resolved. Upstream caps the list at 16, the Slice dialog's «Add filament» limit (#3826); here 16
# stays that limit only (the dialog, ``added_slots``), so a file with more filaments of its own than
# that is not refused here (G01·Н review r1, M1): it slices as designed, and with profiles on a
# sidecar of version 6, which takes one per physical slot up to 32 (an older one takes 16).
MAX_FILAMENT_SLOTS = 96


# The bed plates a slice may name -- the values of the slicers' own
# ``curr_bed_type`` enum (``s_keys_map_BedType`` in ``libslic3r/PrintConfig.cpp``
# of both), minus ``Default Plate``. ONE list: the slice request, a saved set of
# slice settings and the dialog's picker all read it, so a name one of them
# takes is a name the others take.
#
# ⚠️ ``Textured Cool Plate`` is in OrcaSlicer's enum (``btPCT``) and NOT in
# Bambu Studio's, whose CLI does not refuse an unknown name but slices as if
# for Cool Plate. So it is accepted here and refused for Bambu Studio by
# ``slicer_routing.refuse_bed_type_for_slicer`` once the slicer is known.
BedType = Literal[
    "Cool Plate",
    "Engineering Plate",
    "High Temp Plate",
    "Textured PEI Plate",
    "Supertack Plate",
    "Textured Cool Plate",
]
BED_TYPES: frozenset[str] = frozenset(BedType.__args__)
ORCA_ONLY_BED_TYPES: frozenset[str] = frozenset({"Textured Cool Plate"})

# Bambu Studio's nozzle flow names (``NozzleVolumeType``, ``s_keys_map_NozzleVolumeType``
# minus Hybrid, which is no class). ONE list: ``services/slice_nozzle_plan`` reads it.
NozzleFlowName = Literal["Standard", "High Flow", "TPU High Flow", "TPU285", "E3D High Flow"]

EMBEDDED_NOZZLE_REFUSAL = "A slice with the file's own settings takes no filament side and no flow class"


class PresetRef(BaseModel):
    """A source-aware reference to a printer / process / filament preset.

    The SliceModal pulls dropdown options from four tiers (orca_cloud /
    cloud / local / standard). At submit time the client sends one of these
    per slot so the backend knows where to fetch the preset content from at
    slice time. ``cloud`` is Bambu Cloud (kept as the bare name for backward
    compatibility with existing requests); ``orca_cloud`` is Orca Cloud.
    """

    source: Literal["orca_cloud", "cloud", "local", "standard"]
    id: str = Field(
        ...,
        description=(
            "Orca Cloud profile id, Bambu Cloud setting_id, local DB row id (stringified), or standard preset name."
        ),
    )


class MixEdit(BaseModel):
    """One mixed filament tuned in the Slice dialog, for this slice only (G01·Н §10).

    ``slot`` is the mix's slot IN THE FILE – its identity, which an added slot
    does not change. Every field left ``None`` stays as the file has it:
    ``ratios`` whole percentages, one per component; ``gradient`` the first
    component's share at the bottom and at the top (setting it makes the mix a
    gradient); ``curve`` Bambu Studio's ``filament_mixed_gradient_curve``
    (``""`` removes it, the range then applies); ``per_part`` one gradient per
    part. Bounds are checked against the file (``services/mix_edits``).
    """

    slot: int = Field(ge=1)
    ratios: list[int] | None = None
    gradient: tuple[float, float] | None = None
    curve: str | None = None
    per_part: bool | None = None


class ObjectRotation(BaseModel):
    """A rotation and a move of one object on the plate, for one slice (upstream #3971).

    ``instance_index`` is the position, from 0, of the object in the ``<build>`` list of the 3MF's
    ``3D/3dmodel.model`` – copies that share a mesh are told apart by it; an STL has one object, 0.
    ``x``, ``y``, ``z`` are degrees in the printer's axes, turned in that order about the centre of
    the printed geometry; the object keeps its height above the bed. ``translate_x_mm`` and
    ``translate_y_mm`` are millimetres from where the file has it.
    """

    instance_index: int = Field(ge=0)
    x: float = Field(default=0, allow_inf_nan=False)
    y: float = Field(default=0, allow_inf_nan=False)
    z: float = Field(default=0, allow_inf_nan=False)
    translate_x_mm: float = Field(default=0, allow_inf_nan=False)
    translate_y_mm: float = Field(default=0, allow_inf_nan=False)


class SliceRequest(BaseModel):
    """Body for ``POST /library/files/{file_id}/slice``.

    Two preset shapes are accepted per slot for backwards-compatibility:

    - **Legacy** — bare integer ``*_preset_id`` fields point into the
      ``local_presets`` table. Existing clients (and stale browser tabs after
      a BamDude upgrade) keep working unchanged.
    - **Source-aware** — ``*_preset`` carries an explicit ``{source, id}``.
      Required for cloud / standard tiers; also accepted (and equivalent)
      for local presets when the client is on the new modal.

    Exactly one of each pair must be set; the validator normalises legacy
    integer ids into a ``PresetRef(source='local', id=str(id))`` so the
    downstream resolver only deals with one shape.
    """

    # Legacy fields — kept optional so older clients continue to work.
    printer_preset_id: int | None = Field(
        default=None,
        description="DEPRECATED: prefer printer_preset. LocalPreset id with preset_type='printer'.",
    )
    process_preset_id: int | None = Field(
        default=None,
        description="DEPRECATED: prefer process_preset. LocalPreset id with preset_type='process'.",
    )
    filament_preset_id: int | None = Field(
        default=None,
        description="DEPRECATED: prefer filament_preset. LocalPreset id with preset_type='filament'.",
    )

    # Source-aware fields — set by the new SliceModal.
    printer_preset: PresetRef | None = None
    process_preset: PresetRef | None = None
    filament_preset: PresetRef | None = None

    # Multi-color: one PresetRef per AMS slot the source plate uses. Order is
    # significant — the slicer matches index-by-index against the plate's
    # filament slots. Always preferred over the legacy singular field; the
    # validator promotes a singular field into ``[singular]`` when the list
    # is empty so older clients keep working.
    filament_presets: list[PresetRef] = Field(default_factory=list, max_length=MAX_FILAMENT_SLOTS)

    # Per-slot filament colour, plate-slot-ordered like ``filament_presets``
    # (upstream 4f10d155, #2977). Neither Bambu Studio nor OrcaSlicer stores a
    # colour on a filament PRESET — it is a per-project property their GUIs set
    # from the plate — so the CLI falls back to its compiled-in #00AE42 for
    # every slice unless something supplies one: a green plate thumbnail and a
    # false "colour mismatch" against the AMS slot the job was mapped to.
    # ``default_filament_colour`` is NOT a substitute — measured, the CLI never
    # reads it — so the colour is written to ``filament_colour`` itself.
    #
    # ⚠️ Recording a colour here constrains nothing downstream: dispatch
    # routing ranks by colour, it never requires one unless the job forces
    # colour matching, so printing in another colour stays an ordinary choice.
    filament_colours: list[str] = Field(
        default_factory=list,
        description=(
            "Per-slot filament colour as ``#RRGGBB`` / ``#RRGGBBAA``, in the same "
            "plate-slot order as ``filament_presets``. Written onto each resolved "
            "filament profile as ``filament_colour`` so the sliced file records the "
            "colour actually being printed instead of the slicer's built-in default "
            "(#2977). A shorter list than ``filament_presets`` leaves the remaining "
            "slots to the fallback chain; an empty string in any position does the "
            "same for that one slot. An omitted list (older clients, Slicer "
            "Pipelines) falls back to the preset's own ``default_filament_colour``, "
            "then to the colour the source file's plate was designed with."
        ),
    )

    plate: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Plate number to slice. ``None`` defaults to plate 1 on the sidecar "
            "(pre-multi-plate behaviour). ``0`` is the 'all plates' sentinel – "
            "produces a single multi-plate 3MF covering every plate. ``>= 1`` "
            "slices that one plate."
        ),
    )
    one_file_per_plate: bool = Field(
        default=False,
        description=(
            "Only with ``plate=0`` on a 3MF of several plates: slice each plate on its own and save it as a "
            'file of its own ("<name> - plate N") instead of one 3MF with every plate (upstream #2818). A '
            "plate with nothing on it is left out. Ignored for one plate and for a source with a single plate."
        ),
    )
    export_3mf: bool = Field(
        default=False,
        description="If true, request a 3MF response with embedded G-code instead of raw G-code.",
    )
    process_overrides: dict[str, Any] | None = Field(
        default=None,
        description=(
            "The user's own process-setting edits from the slice dialog's settings panel, as a "
            "sparse ``{option_key: value}`` map (layer height, wall count, supports, speeds – "
            "OrcaSlicer's process parameter set). Written into the process JSON AFTER the "
            "source's support settings and the designer's carried tweaks, so an explicit choice "
            "here wins over both. Values are normalised to the string forms a process preset "
            "stores; keys that are not valid config keys are dropped rather than failing the "
            "slice. None/empty leaves the picked preset untouched."
        ),
    )
    auto_arrange: bool = Field(
        default=False,
        description=(
            "Run the slicer's auto-arrange pass, repositioning objects on the bed before slicing. "
            "Off by default; unions with the automatic cross-nozzle-class arrange rather than "
            "replacing it."
        ),
    )
    auto_orient: bool = Field(
        default=False,
        description=(
            "Run the slicer's auto-orientation pass: score candidate rotations (overhang area, "
            "contour, unprintability) and rotate each object onto the best one. Off by default and "
            "user-driven only – rotating a deliberately laid-out model is not a change to make "
            "silently."
        ),
    )
    object_rotations: list[ObjectRotation] = Field(
        default_factory=list,
        max_length=1000,
        description=(
            "Rotations and moves of single objects on the plate, for this slice only (upstream #3971): the "
            "library file or the archive does not change. One entry per object. ``auto_orient`` takes the "
            "rotations' place, ``auto_arrange`` and ``copies`` the moves'. An object left outside the selected "
            "printer's bed, or on top of another, refuses the slice unless the slicer arranges the plate."
        ),
    )
    copies: int = Field(
        default=1,
        ge=1,
        le=100,
        description=(
            "3MF only: how many copies of the plate to print on one bed (upstream #3865). Above 1, every object "
            "on the plate is repeated in the file the slicer gets (painting, modifiers and per-object settings "
            "kept) and the slicer arranges them, whatever ``auto_arrange`` says; the slice fails when they do not "
            "fit. One plate only, so not with ``plate=0``, and at most 400 objects with the copies."
        ),
    )
    # Bed plate override (sidecar maps to ``--curr-bed-type``). Mirrors the
    use_embedded_settings: bool = Field(
        default=False,
        description=(
            "3MF only. Slice using the file's embedded "
            "``Metadata/project_settings.config`` (the designer's own tweaks – wall "
            "count, infill, etc.) instead of the picked printer/process/filament "
            "triplet. This is the 'slice as designed' path: no ``--load-settings`` "
            "override, so a MakerWorld author's settings survive. Ignored for STL / "
            "plain-model 3MF (no embedded profile to honour). The preset refs are "
            "still required by the validator but go unused on this path. Only makes "
            "sense when the picked printer matches the design's target model – the "
            "UI gates the toggle on that; there is no cross-printer re-targeting "
            "here (that is exactly what the profile path is for)."
        ),
    )
    design_overrides: list[str] | None = Field(
        default=None,
        description=(
            "3MF only. Process setting keys the file's designer changed away from "
            "the stock preset, to carry onto the picked process profile (#2622). "
            "Named individually and authoritative: a key not listed here is not "
            "applied, and a key listed here is applied only if the source really "
            "records it as changed. Distinct from ``use_embedded_settings``, which "
            "is all-or-nothing and only works when the picked printer already "
            "matches the design's target – this is the cross-printer path, where "
            "some of the designer's values are intent (walls, infill) and some are "
            "tuned for their machine (speeds, accelerations, temperatures). "
            "An empty list is not the same answer as ``None``: it says the caller "
            "was shown the file's settings and chose none of them, which also "
            "holds back the support carry-over (#1881) for the support keys the "
            "file offered (#2942), while ``None`` – a caller that predates the "
            "per-key choice – leaves that carry-over unconditional."
        ),
    )
    # five enum values BambuStudio's ``curr_bed_type`` accepts (see
    # libslic3r/PrintConfig.cpp:1069+). Without this override the CLI falls
    # back to per-plate value baked into the source 3MF (when present) and
    # finally to ``Cool Plate`` (the upstream config default) — wrong for
    # Textured PEI users on STL inputs. The SliceModal sends this from a
    # dedicated picker so adhesion temps land on the actual plate.
    bed_type: BedType | None = Field(
        default=None,
        description=(
            "Override the slicer's ``curr_bed_type``. Forwarded to the sidecar's "
            "``bedType`` form field which becomes ``--curr-bed-type`` on the CLI. "
            "Null leaves the slicer's own resolution (3MF embedded → config default)."
        ),
    )
    nozzle_volume_type: list[NozzleFlowName | None] | None = Field(
        default=None,
        description=(
            "Dual-nozzle and High Flow printers: the flow class per slicer extruder, as Bambu Studio "
            "names it. A null entry is planned from the printers (G01·П1); a list of nulls is the "
            "same as no list."
        ),
    )
    filament_map: list[Literal[0, 1, 2]] | None = Field(
        default=None,
        description=(
            "H2D / X2D: the slicer extruder a person picked per filament (1 left, 2 right, 0 not "
            "picked), in ``filament_presets`` order."
        ),
    )
    slicer: Literal["orcaslicer", "bambu_studio"] | None = Field(
        default=None,
        description=(
            "Per-job slicer override. When the user has both OrcaSlicer and BambuStudio "
            "URLs configured, the SliceModal exposes a radio so the slicer can be picked "
            "per source file. Falls back to the global preferred_slicer setting when null."
        ),
    )
    filament_overrides: list[dict[str, Any] | None] | None = Field(
        default=None,
        max_length=MAX_FILAMENT_SLOTS,
        description=(
            "The person's own filament settings per slot (G01·Н §12, upstream #3878): one sparse "
            "``{option_key: value}`` map per entry of ``filament_presets`` (the slice's numbering), "
            "``null`` for a slot left to its profile. Any option of the slicer's Filament tab: "
            "written into that slot's profile after the profile and the designer's values, only into "
            "the variant(s) the slot prints with by this slice's nozzle plan. ``null`` on a Setting "
            "Overrides option is «not overridden». A key that names a program or plugin is refused; "
            "an unknown, read-only or ill-typed one is dropped with a warning. Not used by a slice "
            "as designed."
        ),
    )
    filament_design_overrides: list[list[str] | None] | None = Field(
        default=None,
        max_length=MAX_FILAMENT_SLOTS,
        description=(
            "3MF only. Per entry of ``filament_presets``, the filament setting keys the file's "
            "designer changed for that slot to carry onto its profile (``design_overrides`` of the "
            "filament side). Only the keys travel; the values are read from the original file."
        ),
    )
    mix_edits: list[MixEdit] | None = Field(
        default=None,
        description=(
            "Mixed filaments tuned for this slice (G01·Н §10), each named by its slot in the file. Written into "
            "the copy sent to the slicer, never into the library file or the archive."
        ),
    )
    added_slots: int = Field(
        default=0,
        ge=0,
        le=15,
        description=(
            "Physical filament slots added after the file's own, before its mixes (G01·Н §13). The mixes move "
            "up by this many in the slice's numbering; the file's own numbers stay the mixes' identity."
        ),
    )

    @model_validator(mode="after")
    def refuse_program_filament_keys(self) -> "SliceRequest":
        """A filament setting that names a program or plugin to run is no setting of the print (§12)."""
        from backend.app.services.filament_overrides import REFUSED_FILAMENT_KEY, refused_keys

        if refused_keys(self.filament_overrides):
            raise ValueError(REFUSED_FILAMENT_KEY)
        return self

    @model_validator(mode="after")
    def normalise_preset_refs(self) -> "SliceRequest":
        """Each slot must end up with a ``PresetRef`` set. Legacy integer ids
        become ``(source='local', id=str(int))`` so the route handler only
        deals with the canonical shape. For filament: a non-empty
        ``filament_presets`` list satisfies the requirement on its own; an
        empty list falls back to the singular fields, which then promote
        into a one-element list.
        """
        for slot, ref_attr, legacy_attr in (
            ("printer", "printer_preset", "printer_preset_id"),
            ("process", "process_preset", "process_preset_id"),
        ):
            ref = getattr(self, ref_attr)
            legacy_id = getattr(self, legacy_attr)
            if ref is None and legacy_id is None:
                raise ValueError(
                    f"{slot} preset is required: provide '{ref_attr}' (preferred) or legacy '{legacy_attr}'"
                )
            if ref is None:
                setattr(self, ref_attr, PresetRef(source="local", id=str(legacy_id)))

        # Filament accepts THREE shapes, in priority order:
        #   1. filament_presets    — multi-color array (new clients)
        #   2. filament_preset     — source-aware singular (single-color new clients)
        #   3. filament_preset_id  — legacy bare integer (old clients)
        # The first non-empty shape wins; missing all three raises.
        if not self.filament_presets:
            if self.filament_preset is not None:
                self.filament_presets = [self.filament_preset]
            elif self.filament_preset_id is not None:
                fallback = PresetRef(source="local", id=str(self.filament_preset_id))
                self.filament_preset = fallback
                self.filament_presets = [fallback]
            else:
                raise ValueError(
                    "filament preset is required: provide 'filament_presets' (preferred), "
                    "'filament_preset', or legacy 'filament_preset_id'"
                )
        elif self.filament_preset is None:
            # Multi-color caller: backfill the singular from the first slot
            # so callers that still read the legacy field see a stable value.
            self.filament_preset = self.filament_presets[0]

        # Colours are pasted straight into a profile the slicer parses, so a
        # malformed one is rejected here rather than passed through. Empty
        # strings survive: they are how a caller says "no colour for this slot"
        # without shortening the list and shifting every slot after it.
        # Upper-cased so two equal slices never differ by the case of a digit.
        normalised: list[str] = []
        for i, colour in enumerate(self.filament_colours):
            value = (colour or "").strip()
            if not value:
                normalised.append("")
                continue
            if not _HEX_COLOUR.fullmatch(value):
                raise ValueError(f"filament_colours[{i}] must be '#RRGGBB' or '#RRGGBBAA'")
            normalised.append("#" + value[1:].upper())
        self.filament_colours = normalised

        # The nozzle plan's two person-set fields (G01·П1 §6 «Де відмова»). A flow list of
        # nulls names nothing: it is no list, before anything else asks it.
        if self.nozzle_volume_type is not None and all(entry is None for entry in self.nozzle_volume_type):
            self.nozzle_volume_type = None
        if self.filament_map is not None and len(self.filament_map) != len(self.filament_presets):
            from backend.app.services.slice_nozzle_plan import MAP_LENGTH_REFUSAL

            raise ValueError(MAP_LENGTH_REFUSAL)
        if self.use_embedded_settings and (self.nozzle_volume_type is not None or any(self.filament_map or ())):
            raise ValueError(EMBEDDED_NOZZLE_REFUSAL)
        if self.copies > 1 and self.plate == 0:
            raise ValueError("copies need one plate: pick a plate instead of slicing all of them")
        edited = [edit.instance_index for edit in self.object_rotations]
        if len(set(edited)) != len(edited):
            raise ValueError("object_rotations takes one entry per object")
        return self


class SliceMixPreviewMix(BaseModel):
    """A mix a sliced plate prints, as this path slices it (G01·Н §11), named by its slot IN THE FILE."""

    slot: int
    components: list[int]
    #: The colour on this path: recomputed when the mix was edited or a component's colour changed.
    colour: str
    #: Shares after the dialog's edits; empty when the file's do not match its components.
    ratios: list[float]
    gradient: tuple[float, float] | None
    curve: str
    per_part: bool
    #: Why Bambu Studio would not slice it: ``component_missing`` / ``component_not_physical`` /
    #: ``types_differ`` / ``diameters_differ``; ``None`` for a sound mix.
    broken: str | None


class SliceMixPreviewPlate(BaseModel):
    plate: int
    mixes: list[SliceMixPreviewMix]
    #: ``enable_mixed_color_sublayer`` the slice runs with; ``None`` when it cannot be known (no indicator).
    sublayer: bool | None
    variable_layer_height: bool


class SliceMixPreview(BaseModel):
    """The Slice dialog's mix preview: the slice's preparation for its path, stopped before the nozzle plan."""

    plates: list[SliceMixPreviewPlate] = Field(default_factory=list)
    #: The refusal on the way, in the reader's language. A refusal with a code (a mix's among them) also
    #: carries the code and its facts, so the dialog says it again with the number it shows (§10).
    refusal: str | None = None
    refusal_code: str | None = None
    refusal_facts: dict[str, Any] = Field(default_factory=dict)


class SlicePlanExtruder(BaseModel):
    """One slicer extruder of the plan: the flow class it will be sliced for and where that came from."""

    extruder: int
    #: The printer's side the extruder is (an H2D's or X2D's); None for a single extruder.
    side: Literal["left", "right"] | None
    #: The flow name sent; None when no list is sent.
    flow: str | None
    #: ``rack``: the slicer picks from the hotends on that printer's direct rack.
    source: Literal["person", "printer", "rack", "project", "profile", "standard", "unread", "outdated", "none"]
    printer_id: int | None = None
    printer_name: str | None = None


class SlicePlanFilament(BaseModel):
    """One filament of the plan (``index`` from 1, in ``filament_presets`` order): the slicer
    extruder it is sent to, and the step that placed it."""

    index: int
    side: int | None
    reason: Literal["person", "plate", "size", "spool"] | None
    #: The slicer extruders a filament setting typed for it is written for (G01·Н §12): the
    #: sent maps' and an allowed retry's sides, on every plate; ``None`` – any (the slicer picks).
    sides: list[int] | None = None
    #: A direct rack's hotend it is cut for, from 1, and that hotend's flow; None – no such rack,
    #: or the slicer picks.
    hotend: int | None = None
    hotend_flow: str | None = None


class SlicePlanPreview(BaseModel):
    """What a slice with the same body will send about the printers' nozzles (G01·П1 §11)."""

    extruders: list[SlicePlanExtruder] = Field(default_factory=list)
    filaments: list[SlicePlanFilament] = Field(default_factory=list)
    #: Slicer extruders a printer has at another nozzle size than the profile's.
    closed_sides: list[int] = Field(default_factory=list)
    #: A slice of all plates sends one map that overrides every plate's own.
    all_plates_note: bool = False
    #: Why the slice would be refused, in the reader's language; None when it would not.
    refusal: str | None = None


class SliceResponse(BaseModel):
    """Response from ``POST /library/files/{file_id}/slice``. The result lands
    in the user's library as a new ``LibraryFile`` (in the same folder as
    the source)."""

    library_file_id: int
    name: str
    print_time_seconds: int
    filament_used_g: float
    filament_used_mm: float
    used_embedded_settings: bool = False
    # Set when the source lives in an external folder that could not receive
    # the result (read-only, unreachable, not writable), so the file went to
    # managed storage instead — and names which of those it was. ``None`` on
    # every normal slice.
    #
    # ⚠️ Reported rather than silently absorbed. Filing the output somewhere the
    # user is not looking, with no signal, is exactly what made this
    # unreproducible from the UI.
    external_write_fallback: str | None = None
    # Every file the slice made, in plate order, when it made one per plate
    # (``one_file_per_plate``); the fields above are the first one's.
    library_file_ids: list[int] | None = None
    # A project assembled here is in products, and the same slice was somebody else's file already: theirs
    # stays as it was, outside them (of several plates – any of them).
    not_joined: bool = False


class SliceArchiveResponse(BaseModel):
    """Response from ``POST /archives/{archive_id}/slice``. The result lands
    in the user's archives as a new ``PrintArchive`` row, inheriting
    printer / project metadata from the source archive."""

    archive_id: int
    name: str
    print_time_seconds: int
    filament_used_g: float
    filament_used_mm: float
    used_embedded_settings: bool = False
    # As ``SliceResponse.library_file_ids``: every archive the slice made.
    archive_ids: list[int] | None = None
