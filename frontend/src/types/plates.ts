import type { SettingValue } from './slicerSettings';
import type { SlicerKind } from '../hooks/useSlicerHealth';

export interface PlateFilament {
  slot_id: number;
  type: string;
  color: string;
  used_grams: number;
  used_meters: number;
  // True when this AMS slot is consumed by the picked plate. False means
  // the slot is configured project-wide but the picked plate doesn't
  // paint with it. Sliced 3MFs (.gcode.3mf) report only used filaments
  // so the field is true for every entry. Unsliced project files report
  // ALL project slots; SliceModal disables the unused rows so the user
  // only interacts with the dropdowns that matter, while the backend
  // still passes the complete list to the slicer CLI to prevent silent
  // fallback to embedded defaults.
  used_in_plate?: boolean;
}

// One mixed filament of a Bambu Studio project, as the plate lists and filament requirements
// give it (G01·Н §6, §8): ``slot`` is its number in the file, ``components`` the physical slots it
// mixes, ``ratios`` one share (0–1) per component or null, ``gradient`` the first component's
// share at the bottom and at the top of a two-component gradient, else null. A mix is never a row
// of the plate's filaments and takes no tray: it prints from its components'.
export interface MixedFilament {
  slot: number;
  type: string;
  colour: string;
  components: number[];
  ratios: number[] | null;
  gradient: [number, number] | null;
  curve: string;
  per_part: boolean;
}

/**
 * What the Slice dialog's requirements (`full_slots`) say of a project's mixes (G01·Н §6): every mix's
 * recipe, by which the dialog lays out the slots of its own settings; the physical slot count; whether
 * the mixes stand after the physical slots; and whether the project has a variable layer height.
 * `model_mixes`: the slots of the mixes the asked plate's geometry prints – the file's process slots
 * left out, which the dialog's own settings replace; `null` when its geometry is unknown, and its
 * mixes as designed (`mixed_filaments`) stand in.
 */
export interface ProjectMixFields {
  project_mixes?: MixedFilament[];
  model_mixes?: number[] | null;
  physical_slots?: number | null;
  mixes_follow_physical?: boolean;
  variable_layer_height?: boolean;
}

export interface PlateMetadata {
  index: number;
  name: string | null;
  objects: string[];
  object_count?: number;
  has_thumbnail: boolean;
  thumbnail_url: string | null;
  print_time_seconds: number | null;
  filament_used_grams: number | null;
  // ⚠️ This plate's own layer count, read from its g-code header — plates of one
  // file routinely differ by hundreds. OPTIONAL rather than merely nullable:
  // `null` is a plate that was never sliced, while an ABSENT key is a cache
  // written before m132 whose 3MF is no longer on disk to re-read. Callers that
  // need a number must handle both.
  total_layers?: number | null;
  filaments: PlateFilament[];
  // Skip-objects + label-object metadata (added 0.4.1+).
  // ``printable_objects`` is keyed by identify_id so the printer can address
  // each one via ``M623`` directly. ``gcode_label_objects`` + ``exclude_object``
  // are file-global slicer flags duplicated per plate for UI convenience —
  // both must be true for the skip-objects button to be functional.
  printable_objects?: Record<number, string>;
  bbox_all?: [number, number, number, number] | null;
  gcode_label_objects?: boolean;
  exclude_object?: boolean | null;
  bed_type?: string | null; // Per-plate build plate type (#1281)
  // The plate keeps its own (Manual) filament map; a map sent for every plate overrides it (G01·П1).
  manual_filament_map?: boolean;
  // The mixes the plate prints, listed apart from its filaments (G01·Н §8). Absent on a cached
  // answer from before mixes were read.
  mixed_filaments?: MixedFilament[];
}

// The bed the 3MF was prepared for, in mm, from its printable_area and
// printable_height (upstream #3813). Null when the file does not say; viewers then
// keep their 256 mm default.
export interface BuildVolume {
  x: number;
  y: number;
  z: number;
}

export interface ArchivePlatesResponse {
  archive_id: number;
  filename: string;
  plates: PlateMetadata[];
  is_multi_plate: boolean;
  // True when the on-disk container actually carries sliced gcode.
  // Source-only project 3MFs (no slice) have plates with thumbnails and
  // filament info but no gcode payload, so the gcode-tab in
  // ModelViewerModal can't render anything for them — the modal falls
  // through to the model-only view when this is false. Optional for
  // backwards compatibility with cached responses from before the field
  // was added.
  has_gcode?: boolean;
  // Printer / process preset names the 3MF was prepared with (read from
  // Metadata/project_settings.config). The SliceModal defaults its printer +
  // process dropdowns to these when the matching presets exist in the listing,
  // instead of blindly taking the first preset (#1325). Optional / nullable:
  // absent on cached responses from before the fields were added, null when
  // the 3MF carries no embedded preset ids.
  embedded_printer?: string | null;
  embedded_process?: string | null;
  // See LibraryFilePlatesResponse.embedded_filaments. The archive route does
  // not send it; declared here because the SliceModal reads both shapes.
  embedded_filaments?: (string | null)[];
  // See LibraryFilePlatesResponse.design_overrides (#2622). Present here too
  // because the SliceModal re-slices archives through this endpoint — offering
  // the designer's settings from one door and not the other would look like a
  // property of the file rather than of the route.
  design_overrides?: DesignOverride[];
  // See LibraryFilePlatesResponse.design_filament_overrides.
  design_filament_overrides?: Record<string, FilamentDesignOverride[]>;
  // See LibraryFilePlatesResponse.design_slicer.
  design_slicer?: SlicerKind | null;
  // See LibraryFilePlatesResponse.places_kept_by.
  places_kept_by?: SlicerKind[] | null;
  build_volume?: BuildVolume | null;
}

export interface LibraryFilePlatesResponse {
  file_id: number;
  filename: string;
  plates: PlateMetadata[];
  is_multi_plate: boolean;
  // See ArchivePlatesResponse.embedded_printer / embedded_process (#1325).
  embedded_printer?: string | null;
  embedded_process?: string | null;
  // The filament preset the project names for each slot (index 0 is slot 1;
  // null where a slot names none). The SliceModal starts a slot on it when the
  // preset is in the listing and fits the printer and the plate's material.
  // A NAME only: which source's preset of that name is meant is told by the
  // assembly record for an assembled file, else by the printer preset's source
  // (`pickEmbeddedFilament`) — never by tier order.
  embedded_filaments?: (string | null)[];
  // Process settings the designer changed away from the stock preset, read from
  // the 3MF's own `different_settings_to_system` (#2622). Offered in the
  // SliceModal so a re-slice for another printer can carry them instead of
  // losing them to the picked process profile. Empty for STL and for older
  // exports that predate the field.
  design_overrides?: DesignOverride[];
  // The filament settings the designer changed, per slot of the file (its number as a string;
  // G01·Н §12): the Filament tab of the slot's row offers them by key.
  design_filament_overrides?: Record<string, FilamentDesignOverride[]>;
  // The slicer that wrote those settings (`design_settings.file_slicer`), null
  // when the file does not say: a value Bambu Studio and OrcaSlicer read
  // differently is sent only to the one that wrote it.
  design_slicer?: SlicerKind | null;
  // The slicers that leave the 3MF's objects where the file puts them; another one places them
  // itself, so a move means nothing to it (#3971). Null when it is not known.
  places_kept_by?: SlicerKind[] | null;
  build_volume?: BuildVolume | null;
}

/** One process setting the designer deviated on.
 *
 * `printer_coupled` marks the values that only make sense on the machine they
 * were tuned for — speeds, accelerations, prime-tower geometry. Those are
 * offered but never pre-selected: on another printer they are at best merely
 * wrong, and at worst outside the range its profile accepts, which fails the
 * slice outright. */
export interface DesignOverride {
  key: string;
  value: unknown;
  printer_coupled: boolean;
  /** Layer height and first layer height ARE the picked process preset: also
   *  offered, never pre-selected (upstream 7e77bf58). Absent on older responses. */
  preset_defining?: boolean;
}

/** One filament setting the designer changed for a slot of the file (G01·Н §12): the slot's
 *  value, and a dual-nozzle project's value per variant by name (empty when it keeps one). */
export interface FilamentDesignOverride {
  key: string;
  value: unknown;
  by_variant: Record<string, unknown>;
  printer_coupled: boolean;
}

/** What one object on the plate sets for itself in the project file, and each of
 *  its parts — the filament-requirements answer for a project not sliced yet
 *  (backend `slicer_3mf_convert.plate_object_settings`). The Slice dialog lays
 *  it over its own process settings, as the slice does. */
export interface ObjectSlotSettings {
  own: Record<string, string>;
  parts: Record<string, string>[];
}

/** The project's own slot settings, as each kind of slice reads them (backend
 *  `threemf_tools.project_slot_settings`). `designer`: what a slice with
 *  profiles takes from the file when the picked preset's values are not known.
 *  `support_carry`: what such a slice carries from the file over the preset
 *  whatever it resolves to (#1881). `as_designed`: what a slice as designed
 *  runs with, per slicer. */
export interface ProjectSlotSettings {
  designer: Record<string, SettingValue>;
  support_carry: Record<string, SettingValue>;
  as_designed: Record<'bambu_studio' | 'orcaslicer', Record<string, SettingValue>>;
}

/** Read-only plate object preview — GET /{library|archives}/…/plate-objects.
 *
 * Deliberately has no `skipped` field. Nothing in the preview is skippable —
 * the live SkipObjectsModal owns that — and an always-false flag would be an
 * invitation to grow one.
 */
export interface PlateObjectItem {
  id: number;
  name: string;
  // Normalised pick-PNG centroid when `norm` is true, millimetres otherwise,
  // null when the object appears in no positional source at all (the server's
  // plate_markers then lays it out on its branch-4 grid).
  x: number | null;
  y: number | null;
  norm: boolean;
  /** Marker placement in percentages, computed server-side. See PlateObject. */
  marker: { x: number; y: number };
}

export interface PlateObjectsResponse {
  plate_index: number;
  objects: PlateObjectItem[];
  bbox_all: number[] | null;
  // True when NOT ONE object had a pick-PNG centroid: every marker is on the
  // fallback grid and the layout drawn is plausible-looking fiction.
  positions_approximate: boolean;
  // gcode_label_objects AND exclude_object, read live from the 3MF.
  skip_objects_supported: boolean;
  // False when Metadata/top_N.png is absent. The modal then shows the list with
  // NO image — markers are positioned in top-down space and would sit
  // convincingly on the wrong parts of a 3/4 render.
  has_top_view: boolean;
}
