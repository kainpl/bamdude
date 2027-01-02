import { AlertTriangle, Box, ChevronDown, Cog, Loader2, Plus, X } from 'lucide-react';
import { lazy, Suspense, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQueries, useQuery } from '@tanstack/react-query';

import { Modal } from './Modal';
import { NumberInput } from './NumberInput';
import SlicerSettingsPanel, { type FilamentChoice } from './SlicerSettingsPanel';
import type { SettingValue } from '../types/slicerSettings';
import { useSlicerHealth, type SlicerKind } from '../hooks/useSlicerHealth';
import {
  api,
  ApiError,
  type NozzleFlowName,
  type PresetRef,
  type SliceJobProgress,
  type SliceRequest,
  type SlicerPipeline,
  type UnifiedPresetsResponse,
} from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useSliceJobTracker } from '../contexts/SliceJobTrackerContext';
import { useToast } from '../contexts/ToastContext';
import { SlicePlateSelector } from './SlicePlateSelector';
import type { DesignOverride, MixedFilament, PlateFilament } from '../types/plates';
import type { Slot } from '../utils/presetPickerUtils';
import { useIsWideLayout } from '../hooks/useIsWideLayout';
import { defaultDesignKeys, designOverridesField, notTaken, serializeOverrides, setUnderAfter, takenValues } from '../lib/slicerSettings';
import { loadSlicerFilamentData, useSlicerFilamentData, type SlicerFilamentData } from '../lib/slicerFilamentData';
import { designRefusalText } from '../lib/slicerSettingsText';
import { loadSlicerProcessData, useSlicerProcessData } from '../lib/slicerProcessData';
import type { SlicerProcessData } from '../lib/slicerProcessData';
import { settleSlice } from '../lib/slicerValidate';
import { effectiveProcessValues, plateProcessFilamentSlots, withSupportCarry } from '../utils/processFilamentSlots';
import { filamentColoursPayload, resizeColourOverrides } from '../utils/sliceFilamentColours';
import { buildParentsBySource, buildPrinterParents } from '../utils/printerPresetParents';
import {
  buildCompatibilityIndex,
  presetCompatibility,
  printerPresetModel,
  type PrinterCompatibilityIndex,
} from '../utils/slicerPrinterMatch';
import {
  findPreset,
  findPresetByName,
  pickEmbeddedFilament,
  pickFilamentForSlot,
  pickOfferedFilamentForSlot,
  pickPrinterFallback,
  pickProcessForField,
  statesDifferentMaterial,
} from '../utils/slicePresetPicker';
import { hasPosition, hasRotation, type ObjectPositionMap, type ObjectRotationMap } from '../utils/objectPlacement';
import { bedOfPrinterValues } from '../utils/printerBed';
import { isDualNozzleModel } from '../utils/printerCapabilities';
import { sidecarAtLeast } from '../utils/sidecarVersion';
import { BedPlateSelect } from './slicing-setup/BedPlateSelect';
import SliceFilamentSettings, { FilamentSettingsButton } from './slice-filament/SliceFilamentSettings';
import { filamentVariantView, printerVariants, type FilamentVariantView } from './slice-filament/variants';
import { MixBlock } from './slice-mixes/MixBlock';
import type { MixEditValue } from './slice-mixes/MixEditor';
import { mixRefusalText } from './slice-mixes/mixRefusal';
import { newSlot, renumberSlotSettings, typedAfterResize } from '../utils/slotMap';
import { useMixPreview } from './slice-mixes/useMixPreview';
import { PipelineSelect } from './slicing-setup/PipelineSelect';
import { PresetFilters } from './slicing-setup/PresetFilters';
import { PresetListStatus } from './slicing-setup/PresetListStatus';
import { PresetSelect } from './slicing-setup/PresetSelect';
import { SlicerChoice } from './slicing-setup/SlicerChoice';
import { applyPipeline as applySet } from './slicing-setup/applyPipeline';
import { POLICIES, blocksSubmit, useChoiceFields, type ChoiceEvent } from './slicing-setup/choiceState';
import { buildPresetField } from './slicing-setup/presetSets';
import { useBedPlate } from './slicing-setup/useBedPlate';
import { usePresetCatalogue } from './slicing-setup/usePresetCatalogue';
import { usePresetFilters } from './slicing-setup/usePresetFilters';
import { useSavePipeline } from './slicing-setup/useSavePipeline';
import { useSlicerChoice } from './slicing-setup/useSlicerChoice';
import { FlowPicker } from './slice-nozzles/FlowPicker';
import { PlannedHotend, PlannedSide, SidePicker } from './slice-nozzles/SidePicker';
import {
  SIDECAR_MAP_FLOW_VERSION,
  flowsOffered,
  nozzleRequestFields,
  savedSides,
  type FilamentSide,
} from './slice-nozzles/nozzleRequest';
import { useSlicePlanPreview } from './slice-nozzles/useSlicePlanPreview';

// Most slices never open the editor of objects: three.js is loaded with it.
const SliceObjectOrientation = lazy(() => import('./SliceObjectOrientation'));

export type SliceSource =
  // `assembled`: the file was written by "Assemble project" (the list row's
  // `can_relayout`), so its assembly record can say which presets — source and
  // id, not just a name — it was built from.
  | { kind: 'libraryFile'; id: number; filename: string; assembled?: boolean }
  | { kind: 'archive'; id: number; filename: string };

interface SliceModalProps {
  source: SliceSource;
  onClose: () => void;
}

// A filament field's choice key: one field per plate slot, by index.
const filamentKey = (i: number) => `filament:${i}`;
// An added slot's own key (G01·Н §13), apart from the file's: a new slot count of the file re-picks
// the file's slots and leaves the added ones.
const addedKey = (j: number) => `filament:added:${j}`;

// «Add filament» (G01·Н §13, upstream #3826): the most filaments a slice carries, the file's own
// included (the request's limit), and the formats the slice takes added slots for – a 3MF and an STL
// (our slice door takes no STEP).
const MAX_FILAMENTS = 16;
const canAddFilaments = (filename: string) => /\.(3mf|stl)$/i.test(filename);

// A slot added past the file's own; the colour picked on it rides on the slot.
interface AddedSlot {
  colour: string | null;
}
const NO_ADDED: AddedSlot[] = [];
// A row of the dialog: a slot of the file, or one added.
type FilamentRow = PlateFilament & { added?: boolean };

// Per-slot preset selection helpers (pickDefault / findPreset / findPresetByName
// / pickProcessDefault / pickFilamentForSlot) live in
// ``../utils/slicePresetPicker`` so this file only exports React components
// (react-refresh/only-export-components) and the picker logic — including the
// #1851 hard-skip-on-printer-mismatch contract — is unit-testable in isolation.

// Inline spinner for the filament-requirements query. The backend runs a
// preview slice on first open of an unsliced project file (cached after);
// on a complex multi-color model that's a real slice — multi-second to
// multi-minute. The spinner shows elapsed seconds, polls the sidecar's
// --pipe progress (via /slicer/preview-progress proxy) for live stage +
// percent, and after ~5s surfaces a "this is a one-time slice — repeat
// opens are instant" note so users don't worry it'll be slow forever.
//
// requestId: a UUID generated by the modal when the filament-requirements
// fetch starts. Forwarded to the sidecar via the API call AND used here
// to poll the matching progress snapshot. Same id, two consumers.
function FilamentAnalysisSpinner({
  requestId,
  sourceName,
}: {
  requestId: string;
  sourceName: string;
}) {
  const { t } = useTranslation();
  const { showPersistentToast, dismissToast } = useToast();
  const [elapsed, setElapsed] = useState(0);
  const [progress, setProgress] = useState<SliceJobProgress | null>(null);
  // Defensive decode — see prettifyFilename comment in SliceJobTrackerContext.
  let prettyName = sourceName;
  try {
    prettyName = decodeURIComponent(sourceName);
  } catch {
    /* keep raw on malformed encoding */
  }

  // Elapsed-time tick.
  useEffect(() => {
    const startedAt = Date.now();
    const id = setInterval(() => setElapsed(Math.floor((Date.now() - startedAt) / 1000)), 1000);
    return () => clearInterval(id);
  }, []);

  // Progress polling — once per second while the spinner is mounted.
  // Mirrors the slice-job tracker's cadence. Sidecar 404s during the
  // race window between fetch start and progressStore.start() are
  // swallowed by the API method (returns null) so we keep polling.
  useEffect(() => {
    let cancelled = false;
    const id = setInterval(async () => {
      if (cancelled) return;
      const snap = await api.getPreviewSliceProgress(requestId);
      if (!cancelled && snap) setProgress(snap);
    }, 1000);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [requestId]);

  // Mirror the spinner's contents into a persistent toast so the user
  // sees activity even when their cursor is elsewhere on the page.
  // Dismissed in the parent's effect when the requirements arrive.
  const toastId = `slice-preview-${requestId}`;
  useEffect(() => {
    const hasUseful = progress && progress.stage && progress.total_percent > 0;
    const elapsedStr = formatElapsed(elapsed);
    if (hasUseful) {
      showPersistentToast(
        toastId,
        t(
          'slice.previewWithProgress',
          'Analyzing {{name}} – {{stage}} ({{percent}}%) – {{elapsed}}',
          {
            name: prettyName,
            stage: progress!.stage,
            percent: Math.min(100, Math.max(0, Math.round(progress!.total_percent))),
            elapsed: elapsedStr,
          },
        ),
        'loading',
      );
    } else {
      showPersistentToast(
        toastId,
        t('slice.previewToast', 'Analyzing {{name}} – {{elapsed}}', {
          name: prettyName,
          elapsed: elapsedStr,
        }),
        'loading',
      );
    }
    return () => {
      dismissToast(toastId);
    };
  }, [elapsed, progress, prettyName, showPersistentToast, dismissToast, t, toastId]);

  const stage = progress?.stage;
  const percent = progress?.total_percent;
  const inlineLabel =
    stage && typeof percent === 'number' && percent > 0
      ? `${stage} (${Math.min(100, Math.max(0, Math.round(percent)))}%)`
      : t('slice.analyzingPlateFilaments', 'Analyzing plate filaments…');
  return (
    <div className="flex flex-col gap-1 text-bambu-gray text-sm py-2">
      <div className="flex items-center gap-2">
        <Loader2 className="w-4 h-4 animate-spin" />
        {inlineLabel}
        <span className="text-xs tabular-nums">{elapsed}s</span>
      </div>
      {elapsed >= 5 && (
        <div className="text-xs text-bambu-gray/70 pl-6">
          {t(
            'slice.analyzingPlateFilamentsHint',
            'Running a preview slice to discover which AMS slots this plate uses. Cached after – re-opening is instant.',
          )}
        </div>
      )}
    </div>
  );
}

// Render a slicer parameter value for the design-settings list. Bambu's process
// schema stores everything as strings or arrays of strings, so this only has to
// flatten arrays and keep scalars readable — no unit or type interpretation,
// which would rot against every slicer release.
function formatDesignValue(value: unknown): string {
  if (Array.isArray(value)) return value.map((v) => String(v)).join(', ');
  if (value == null) return '';
  return String(value);
}

function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const remS = s % 60;
  if (m < 60) return `${m}m ${remS}s`;
  const h = Math.floor(m / 60);
  const remM = m % 60;
  return `${h}h ${remM}m`;
}

// ---------------------------------------------------------------------------
// The dialog composes the slicing-setup family (spec slicing-setup r5 §7.1).
//
// ⚠️ A composition, never a host: the controls live in
// `components/slicing-setup/` and are shared with calibration and assembly;
// this file only decides which of them it shows and in what layout, and owns
// its slicing-only parts (plates, design settings, the settings panel).
// ---------------------------------------------------------------------------

export function SliceModal({ source, onClose }: SliceModalProps) {
  const { t } = useTranslation();
  const headingId = useId();
  const { trackJob } = useSliceJobTracker();
  const { hasPermission } = useAuth();

  // Every preset field's choice state (spec slicing-setup R6): its value, who
  // chose it, and whether it left the listing — keyed 'printer', 'process' and
  // 'filament:<slot index>'. A choice made by hand or by applying a pipeline is
  // replaced by NO automatic pass: a process or filament that left the listing
  // is replaced and said so (`goneChoices`); a printer that left it blocks
  // Slice until somebody picks one (§4.4.5).
  const choices = useChoiceFields<string>();
  const printerPreset = choices.get('printer').ref;
  const processPreset = choices.get('process').ref;
  // Process settings the user edited by hand in the settings panel, as the
  // panel edits them. What a slice is sent of them is worked out from these
  // when it is read (`overridesToSend`), through the schema of the slicer
  // that slices and against the baseline it slices with.
  const [processOverrides, setProcessOverrides] = useState<Record<string, SettingValue>>({});
  const [settingsExpanded, setSettingsExpanded] = useState(false);
  const isWideLayout = useIsWideLayout();
  // ⚠️ The panel is permanently open once it owns a column — there is nothing
  // to collapse it out of the way of. The disclosure exists only because the
  // single-column stack below `lg` cannot afford 348 options unfolded.
  const panelOpen = isWideLayout || settingsExpanded;
  // Per-slot colour picks, plate-slot-ordered alongside the filament fields
  // (upstream 4f10d155, #2977). `null` means "not picked", not "no colour": the
  // slot then falls through to the source plate's colour and, past that, to the
  // backend's own fallbacks. Storing a colour for every slot up front would
  // defeat that chain — a sent colour outranks the preset's own default.
  const [filamentColours, setFilamentColours] = useState<(string | null)[]>([]);
  // Mixes tuned for this slice, by their slot IN THE FILE (G01·Н §10).
  const [mixEdits, setMixEdits] = useState<ReadonlyMap<number, MixEditValue>>(new Map());
  // Fields whose hand-made choice left the listing and was replaced by an
  // automatic pick: 'process', or a filament slot's index.
  const [goneChoices, setGoneChoices] = useState<('process' | number)[]>([]);
  const filamentSlotCount = useRef(0);
  // Slots added past the file's own (G01·Н §13). Kept apart from the file's slot list so a refetch, a
  // plate change or «Slice all plates» does not drop them.
  const [addedSlots, setAddedSlots] = useState<AddedSlot[]>([]);
  // "Slice as designed" (upstream #2611). When on, the backend honours the
  // source 3MF's embedded project_settings.config (the designer's own wall
  // count, infill, …) instead of the picked process/filament profiles. Only
  // offered when the picked printer matches the design's target model — see
  // canUseEmbedded below.
  const [useEmbedded, setUseEmbedded] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  // null = plate not yet picked (or single-plate / non-3MF — picker is skipped
  // and we'll backfill 1 at submit time). Set to a 1-indexed plate number once
  // the user picks one (or implicitly for single-plate sources).
  const [selectedPlate, setSelectedPlate] = useState<number | null>(null);
  // "Slice all plates": sends ``plate=0`` so the backend slices every plate
  // (one archive, one multi-plate 3MF) instead of a single picked plate.
  // Filament selection then covers every project slot (used_in_plate forced
  // true below) since across the whole project every defined slot is used.
  const [sliceAllPlates, setSliceAllPlates] = useState(false);
  // With all plates: each plate sliced on its own and saved as a file of its own (upstream #2818).
  const [onePerPlate, setOnePerPlate] = useState(false);
  const platesApart = sliceAllPlates && onePerPlate;
  // Copies of the plate on one bed (upstream #3865), of a 3MF's one plate: the backend repeats its objects and
  // the slicer arranges them, so the arrange is on, and shown as on, with more than one.
  const [copies, setCopies] = useState(1);
  const canCopy = /\.3mf$/i.test(source.filename);
  const copying = canCopy && !sliceAllPlates && copies > 1;

  // The slicer this slice runs on (R7): the only reachable one, else the one a
  // person picked for this source, else the global preference. Only a
  // person's pick is remembered (§4.4.6). `null` while the health checks are
  // out — nothing is decided about the bed plate until it is known.
  const slicerPickStorageKey = `bamdude:slicer-pick:${source.kind}:${source.id}`;
  const slicer = useSlicerChoice(slicerPickStorageKey);
  const sliceSlicer = slicer.effective;
  // The slicer whose process settings the panel shows: the one this slice runs
  // on, else – while that is not decided – the one the presets are listed for.
  const panelSlicer = sliceSlicer ?? slicer.forPresets;
  const { data: panelData } = useSlicerProcessData(panelSlicer);
  // Which slicer each panel value was set under, so a value the other slicer
  // writes alike for something else is not sent to it (`NAMED_ALIKE`).
  const [overridesSetUnder, setOverridesSetUnder] = useState<Record<string, SlicerKind>>({});
  const changeProcessOverrides = (next: Record<string, SettingValue>, changed?: string) => {
    setOverridesSetUnder(setUnderAfter(overridesSetUnder, processOverrides, next, panelSlicer, changed));
    setProcessOverrides(next);
  };
  const valueOrigin = useMemo(() => ({ slicer: panelSlicer, setUnder: overridesSetUnder }), [panelSlicer, overridesSetUnder]);

  // The picked process preset's effective values, flattened by the sidecar of
  // the slicer this slice runs on – the one the slice route asks too, to count
  // the slots the slice prints with.
  // ⚠️ Without this the settings panel shows the schema's compiled-in defaults —
  // a preset with a 0.42 mm line width would read 0, which is the C++ default
  // meaning "derive from the nozzle", not zero. Keyed on the preset and the
  // slicer so switching either re-baselines the panel.
  const presetValuesQuery = useQuery({
    queryKey: ['slicer-preset-values', processPreset?.source, processPreset?.id, sliceSlicer],
    queryFn: () => api.getSlicerPresetValues(processPreset as PresetRef, sliceSlicer),
    enabled: processPreset != null,
    // Preset contents only change when the user edits them in the slicer, and
    // the dialog is short-lived; no need to re-fetch while it is open.
    staleTime: 5 * 60_000,
  });

  // The picked printer's nozzles, which the slicer's `validate` holds the line
  // widths to. Unknown until the sidecar flattens the printer preset; the
  // widths are then not judged against them.
  const printerValuesQuery = useQuery({
    queryKey: ['slicer-preset-values', 'printer', printerPreset?.source, printerPreset?.id, sliceSlicer],
    queryFn: () => api.getSlicerPresetValues(printerPreset as PresetRef, sliceSlicer, 'printer'),
    enabled: printerPreset != null,
    staleTime: 5 * 60_000,
  });
  const nozzleDiameters = useMemo(() => {
    const raw = printerValuesQuery.data?.resolved ? printerValuesQuery.data.values.nozzle_diameter : undefined;
    if (raw === undefined) return undefined;
    const sizes = (Array.isArray(raw) ? raw.map(String) : String(raw).split(','))
      .map((v) => Number(v.trim()))
      .filter((n) => Number.isFinite(n) && n > 0);
    return sizes.length > 0 ? sizes : undefined;
  }, [printerValuesQuery.data]);
  // The printer preset's own nozzle, which Bambu Studio holds the layer height
  // and each object's widths to (`primary_nozzle_diameter`: `printer_variant`,
  // else the first nozzle).
  const primaryNozzle = useMemo(() => {
    const raw = printerValuesQuery.data?.resolved ? printerValuesQuery.data.values.printer_variant : undefined;
    const variant = Number(String(Array.isArray(raw) ? raw[0] : (raw ?? '')).trim());
    return Number.isFinite(variant) && variant > 0 ? variant : undefined;
  }, [printerValuesQuery.data]);

  // A failed fetch is not an error the user must act on — the panel falls back
  // to schema defaults and says so — so "no data yet" counts as unresolved
  // rather than blocking the panel on it.
  const presetValues = presetValuesQuery.data?.values as Record<string, SettingValue> | undefined;
  const presetValuesResolved = presetValuesQuery.data?.resolved ?? presetValuesQuery.isLoading;
  // A failed REQUEST (rather than a `resolved: false` answer) means we never
  // reached the backend, which is the same situation as an unreachable sidecar
  // as far as the user is concerned.
  const presetValuesReason =
    presetValuesQuery.data?.reason ?? (presetValuesQuery.isError ? 'sidecar_unavailable' : undefined);

  const platesQuery = useQuery({
    queryKey: ['slicePlates', source.kind, source.id],
    queryFn: async () => {
      if (source.kind === 'libraryFile') {
        return api.getLibraryFilePlates(source.id, true);
      }
      return api.getArchivePlates(source.id);
    },
    staleTime: 60_000,
  });

  // An archive with no source project, whose print file kept only the G-code, has nothing to slice (upstream
  // #4065): the server's own answer, the one its slice door refuses by. Unknown – the door decides.
  const archiveCapabilitiesQuery = useQuery({
    queryKey: ['sliceArchiveCapabilities', source.id],
    queryFn: () => api.getArchiveCapabilities(source.id),
    enabled: source.kind === 'archive',
    staleTime: 60_000,
  });
  const noModel = source.kind === 'archive' && archiveCapabilitiesQuery.data?.sliceable === false;

  const isMultiPlate =
    !!platesQuery.data?.is_multi_plate && (platesQuery.data?.plates?.length ?? 0) > 1;
  // Single-plate / non-3MF / fetch failure: skip the picker, default to plate 1
  // at submit time so the backend's existing default behaviour is preserved.
  // Multi-plate: auto-pick the first plate on load so the filament-reqs +
  // presets queries fire immediately (the inline ``<SlicePlateSelector>``
  // lets the user reassign without blocking the rest of the modal).
  const needsPlatePicker = isMultiPlate && selectedPlate == null;
  useEffect(() => {
    if (!isMultiPlate || selectedPlate != null) return;
    const first = platesQuery.data?.plates?.[0]?.index;
    if (first != null) setSelectedPlate(first);
  }, [isMultiPlate, selectedPlate, platesQuery.data]);

  // Per-plate filament requirements via the same endpoint the print/schedule
  // modal uses. Reusing it here keeps the SliceModal honest with whatever
  // logic that endpoint applies (slice_info parsing, preview-slice fallback,
  // future enhancements for unsliced project files, dual-nozzle fields, etc.)
  // instead of duplicating extraction. plate_id is always sent: single-plate
  // falls through to plate 1 server-side; multi-plate uses the user's pick.
  const effectivePlateId = selectedPlate ?? 1;
  // Generate a request_id per (source, plate) pair so the backend's
  // preview-slice and the FilamentAnalysisSpinner's progress poll share the
  // same id. useMemo keeps it stable across renders within the same pair;
  // switching plates regenerates so a stale poll doesn't bleed progress
  // between plates.
  const previewRequestId = useMemo(() => {
    const random =
      typeof crypto !== 'undefined' && 'randomUUID' in crypto
        ? crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    // Tag the id with the (source, plate) so logs/Network panel show which
    // pair owns the poll. Also lets the lint rule see the deps in use.
    return `${source.kind}-${source.id}-p${effectivePlateId}-${random}`;
  }, [source.kind, source.id, effectivePlateId]);
  const filamentReqsQuery = useQuery({
    queryKey: ['sliceFilamentReqs', source.kind, source.id, effectivePlateId],
    queryFn: async () => {
      // `fullSlots`: one row per project slot, not only the ones this plate
      // prints with. The list below is positional all the way to the CLI's
      // filament_N.json parts, so a source whose only used slot is 4 has to
      // present four rows — otherwise the single pick binds to slot 1 and slot
      // 4 slices with whatever the source had baked in (#2712). The unused rows
      // stay disabled exactly as before. PrintModal deliberately does NOT pass
      // it: AMS matching must ask for the spools the job actually needs.
      if (source.kind === 'libraryFile') {
        return api.getLibraryFileFilamentRequirements(source.id, effectivePlateId, previewRequestId, true);
      }
      return api.getArchiveFilamentRequirements(source.id, effectivePlateId, previewRequestId, true);
    },
    enabled: !needsPlatePicker,
    staleTime: 60_000,
  });

  // Filament slot list for the active plate. Falls back to one synthetic slot
  // for STL/STEP and any "no metadata available" case so the modal still
  // works (single dropdown, mono-color slice).
  const fileSlots = useMemo<PlateFilament[]>(() => {
    const reqs = filamentReqsQuery.data?.filaments ?? [];
    const base: PlateFilament[] =
      reqs.length > 0 ? (reqs as PlateFilament[]) : [{ slot_id: 1, type: '', color: '', used_grams: 0, used_meters: 0 }];
    // In slice-all mode every defined slot is used by at least one plate, so
    // drop the per-plate "not used" gating that disables the dropdowns.
    if (sliceAllPlates) {
      return base.map((slot) => ({ ...slot, used_in_plate: true }));
    }
    return base;
  }, [sliceAllPlates, filamentReqsQuery.data]);
  // The file's slots, then the ones added (G01·Н §13): every positional list of the dialog (profiles,
  // colours, sides, Filament tabs) indexes this one. With the file's own settings the slice adds
  // nothing: the added rows are neither shown nor sent, and come back when the switch is off.
  const addedShown = useEmbedded ? NO_ADDED : addedSlots;
  const filamentSlots = useMemo<FilamentRow[]>(
    () => [
      ...fileSlots,
      ...addedShown.map((slot, j) => ({
        slot_id: fileSlots.length + j + 1,
        type: '',
        color: slot.colour ?? '',
        used_grams: 0,
        used_meters: 0,
        used_in_plate: true,
        added: true,
      })),
    ],
    [fileSlots, addedShown],
  );
  // The slot map (G01·Н §13): with slots added to a project with mixes, the mixes move up by the added
  // count, as the slicer renumbers them. Every slot number the file names (objects, the designer's
  // values, the support carry, the mixes) goes through it before any use; the dialog's own numbers are
  // already the slice's. One map for the dialog and the slice (`utils/slotMap`, `SlotMap`).
  const physicalSlots = filamentReqsQuery.data?.physical_slots ?? fileSlots.length;
  const addedCount = addedShown.length;
  const slotsMapped = (filamentReqsQuery.data?.project_mixes?.length ?? 0) > 0 && addedCount > 0;
  const toSlice = useCallback(
    (fileSlot: number) => (slotsMapped ? newSlot(fileSlot, physicalSlots, addedCount) : fileSlot),
    [slotsMapped, physicalSlots, addedCount],
  );
  const sliceNumbered = useCallback(
    <T extends Record<string, SettingValue>>(values: T): T =>
      slotsMapped ? renumberSlotSettings(values, physicalSlots, addedCount) : values,
    [slotsMapped, physicalSlots, addedCount],
  );
  const rowKey = (i: number) => (i < fileSlots.length ? filamentKey(i) : addedKey(i - fileSlots.length));
  const filamentPresets = filamentSlots.map((_, i) => choices.get(rowKey(i)).ref);

  // The presets an assembled project was built from, by source and id. The
  // file itself names them by name only, and a name can exist in two sources
  // (Bambu Cloud lists the stock presets under the bundle's names) — the
  // record is what tells a Standard preset from its Bambu Cloud namesake. Read
  // only for a file known to be assembled; a failed read falls back to names.
  const isAssembled = source.kind === 'libraryFile' && source.assembled === true;
  const assemblyQuery = useQuery({
    queryKey: ['assemblyRecord', source.id],
    queryFn: () => api.getAssemblyRecord(source.id),
    enabled: isAssembled,
    retry: false,
    staleTime: 60_000,
  });
  const builtFrom = isAssembled ? assemblyQuery.data?.printer : undefined;
  const bed = useBedPlate(sliceSlicer, { initial: builtFrom?.bed_type });
  const bedType = bed.value;
  // The dialog's own context for the first pick (R5 *when*): the plates (the
  // file's embedded printer and process) and, for an assembled project, its
  // record. ⚠️ A warm shared catalogue does not bring the first pick forward:
  // a disabled query still hands back its cached data, so the pick effect
  // below asks this flag, not the data.
  const contextReady = !platesQuery.isLoading && !needsPlatePicker && !(isAssembled && assemblyQuery.isLoading);
  const catalogue = usePresetCatalogue({ enabled: contextReady, slicer: slicer.forPresets });
  const data = catalogue.data;
  // A row's material: the file's for a slot of its own, the picked profile's for an added one.
  const rowType = (i: number) => {
    const row = filamentSlots[i];
    if (!row?.added) return row?.type ?? '';
    const ref = filamentPresets[i];
    return (data && ref ? findPreset(data, ref, 'filament')?.filament_type : null) ?? '';
  };
  const slotLabel = (i: number) =>
    filamentSlots.length > 1
      ? t('slice.filamentSlot', { index: i + 1, type: rowType(i), defaultValue: `Filament ${i + 1} (${rowType(i)})` })
      : t('slice.filament', 'Filament profile');
  // The source segment and the farm switches (R2, D4): what the lists OFFER.
  // A filter replaces no choice; the automatic picks read their pick offer.
  const filters = usePresetFilters({ source: true, farmModels: true, loaded: true });

  // Canonical Bambu printer-model registry — drives the @BBL name fallback in
  // the compatibility matcher for cloud / standard presets (#1325). Long
  // staleTime: the registry only changes across backend releases.
  const printerModelsQuery = useQuery({
    queryKey: ['slicerPrinterModels'],
    queryFn: api.getPrinterModels,
    staleTime: Infinity,
  });

  const printerSource = printerPreset?.source ?? null;
  // Selected-printer context for the process / filament filter (#1325).
  const selectedPrinterName = useMemo<string | null>(() => {
    if (!data || !printerPreset) return null;
    return findPreset(data, printerPreset, 'printer')?.name ?? null;
  }, [data, printerPreset]);
  // Compatibility ground truth: the slicer's own `compatible_printers` list
  // on local-imported presets, plus the @BBL <code> name fallback for cloud /
  // standard presets via the backend Bambu printer-model registry. Plus, for a
  // printer preset saved under a name of its own, the preset it was saved from
  // (upstream 3acc52d93): its model, nozzle and compatible presets are the
  // parent's. The ref sent to the slicer stays the picked preset's own. The
  // lookup is built for the chosen preset's SOURCE: a namesake in another
  // source may have been saved from another printer.
  const printerParents = useMemo(() => buildPrinterParents(data, printerSource), [data, printerSource]);
  const compatIndex = useMemo<PrinterCompatibilityIndex>(
    () => buildCompatibilityIndex(printerModelsQuery.data ?? {}, printerParents, data),
    [printerModelsQuery.data, printerParents, data],
  );
  // Each printer preset's identity is read through ITS source's lineage.
  const parentsBySource = useMemo(() => buildParentsBySource(data), [data]);

  // Printer / process preset names the source 3MF was prepared with. The
  // plates query resolves before the presets query (the latter is gated on
  // it), so these are known by the time the pre-pick effects run.
  const embeddedPrinter = platesQuery.data?.embedded_printer ?? null;
  const embeddedProcess = platesQuery.data?.embedded_process ?? null;
  const embeddedFilaments = platesQuery.data?.embedded_filaments;

  // Per-slice layout passes, both off by default. They act on the loaded
  // geometry rather than on the print config, so they apply on every slice
  // path — picked presets, embedded settings and the crash fallback alike.
  const [autoArrange, setAutoArrange] = useState(false);
  const [autoOrient, setAutoOrient] = useState(false);

  // Process settings the designer changed away from the stock preset (#2622),
  // carried onto the picked process profile so a cross-printer re-slice keeps
  // the model's intended wall count / infill / first layer instead of losing
  // them to --load-settings. Keys the file flags as machine-coupled — speeds,
  // accelerations, prime-tower geometry — are listed but start unticked: those
  // were tuned for the designer's printer and can be plain wrong on another, or
  // outside the range its profile accepts, which fails the slice outright.
  const [designKeys, setDesignKeys] = useState<Set<string>>(new Set());
  const [designExpanded, setDesignExpanded] = useState(false);

  const fileDesignOverrides = useMemo<DesignOverride[]>(
    () => platesQuery.data?.design_overrides ?? [],
    [platesQuery.data],
  );
  // The designer's values in the slice's numbering (§13): the slice reads them from the file through
  // the same map; only their keys are sent.
  const designOverrides = useMemo<DesignOverride[]>(
    () =>
      fileDesignOverrides.map((o) => {
        const values = sliceNumbered({ [o.key]: o.value as SettingValue });
        return values[o.key] === o.value ? o : { ...o, value: values[o.key] };
      }),
    [fileDesignOverrides, sliceNumbered],
  );
  // The slicer that wrote the file's settings: a value the two read differently
  // is sent only to that one.
  const designSlicer: SlicerKind | null = platesQuery.data?.design_slicer ?? null;
  // Pre-tick design intent once the source's list arrives; machine-coupled keys
  // wait for the user to opt in.
  useEffect(() => {
    // Unlike an arbitrary designer's layer height, a batch override is an explicit
    // choice for this prepared project. Keep it selected while allowing the user
    // to untick it or replace it through the usual per-slice controls.
    setDesignKeys(defaultDesignKeys(fileDesignOverrides, builtFrom?.process_overrides));
  }, [fileDesignOverrides, builtFrom?.process_overrides]);

  // Slots the slice's process settings print with beyond the geometry: a
  // support, interface, region or prime tower filament picked here, or in the
  // preset or a ticked design key (upstream #3736), with what the plate's
  // objects set for themselves laid over them, as the slice lays it. Their
  // profile picker must be open even when the plate's geometry does not use
  // the slot. While the preset's own values are not known, the file's own
  // picks stand in for them, as they do in the slice route. A slice as
  // designed runs with the file's own settings, read as its slicer reads them
  // – by both readings while the slicer is not known yet.
  // Both read from the file, in the slice's numbering (§13).
  const objectSlotSettings = useMemo(
    () =>
      filamentReqsQuery.data?.object_slot_settings?.map(({ own, parts }) => ({
        own: sliceNumbered(own),
        parts: parts.map((part) => sliceNumbered(part)),
      })),
    [filamentReqsQuery.data, sliceNumbered],
  );
  const projectSlotSettings = useMemo(() => {
    const read = filamentReqsQuery.data?.project_slot_settings;
    return read
      ? {
          designer: sliceNumbered(read.designer),
          support_carry: sliceNumbered(read.support_carry),
          as_designed: {
            bambu_studio: sliceNumbered(read.as_designed.bambu_studio),
            orcaslicer: sliceNumbered(read.as_designed.orcaslicer),
          },
        }
      : undefined;
  }, [filamentReqsQuery.data, sliceNumbered]);
  // Every mix of the project, by its slot IN THE FILE (its identity: an edit, the block, a refusal
  // name it so, G01·Н §10).
  const projectMixes = useMemo<MixedFilament[]>(
    () => filamentReqsQuery.data?.project_mixes ?? [],
    [filamentReqsQuery.data],
  );
  // The same recipes in the slice's numbering, by which the slots of this dialog's settings are laid
  // out as the slice lays them (G01·Н §6, §13).
  const sliceRecipes = useMemo<MixedFilament[]>(
    () => projectMixes.map((mix) => ({ ...mix, slot: toSlice(mix.slot), components: mix.components.map(toSlice) })),
    [projectMixes, toSlice],
  );
  const presetValuesKnown = presetValuesQuery.data?.resolved === true;
  // The preset's values as the slice runs with them: a file with supports on
  // carries its support settings over the preset (#1881) – those the file does
  // not offer among the designer's always, an offered one only when it is sent
  // (`settleSlice` lays it as the file's value). The panel shows them as the
  // preset's, so a value it changes is one the slice is sent.
  const sliceBaseline = useMemo(
    () => withSupportCarry(presetValues, projectSlotSettings?.support_carry, designOverrides),
    [presetValues, projectSlotSettings, designOverrides],
  );
  // Every value of the panel and of the file judged by the slicing slicer as
  // the panel shows it (`settleSlice`): what it takes, and what a combination
  // its `validate` refuses holds back. The request is sent the same, read
  // again when it is sent.
  const settle = useCallback(
    (data: SlicerProcessData) =>
      settleSlice({
        schema: data.schema,
        checks: data.toggles.validate ?? [],
        values: processOverrides,
        baseline: sliceBaseline,
        baselineKnown: presetValuesKnown,
        origin: valueOrigin,
        design: { offered: designOverrides, selected: designKeys, slicer: designSlicer },
        nozzles: nozzleDiameters,
        primaryNozzle,
      }),
    [
      processOverrides,
      sliceBaseline,
      presetValuesKnown,
      valueOrigin,
      designOverrides,
      designKeys,
      designSlicer,
      nozzleDiameters,
      primaryNozzle,
    ],
  );
  const settled = useMemo(() => (panelData ? settle(panelData) : null), [panelData, settle]);
  // How many of the panel's values the slice would be sent now – the header's count.
  const processOverridesSent = settled ? Object.keys(settled.sent).length : 0;
  const processSlots = useMemo(() => {
    const objects = objectSlotSettings ?? [];
    if (useEmbedded) {
      const readings = sliceSlicer ? [sliceSlicer] : (['bambu_studio', 'orcaslicer'] as const);
      const slots = new Set<number>();
      for (const reading of readings) {
        for (const slot of plateProcessFilamentSlots(projectSlotSettings?.as_designed[reading] ?? {}, objects, sliceRecipes)) {
          slots.add(slot);
        }
      }
      return slots;
    }
    // What the slice runs with: the panel's and the file's values the slicing
    // slicer takes and no refused combination holds back.
    if (presetValuesKnown && settled) return plateProcessFilamentSlots(settled.effective, objects, sliceRecipes);
    const base = presetValuesKnown ? sliceBaseline : projectSlotSettings?.designer;
    // The panel's values the slicer takes, less those a refused combination
    // holds back – the request leaves them out.
    const panelRun = panelData
      ? Object.fromEntries(
          Object.entries(takenValues(processOverrides, panelData.schema, valueOrigin)).filter(
            ([key]) => !settled?.held.has(key),
          ),
        )
      : {};
    return plateProcessFilamentSlots(
      effectiveProcessValues(base, designOverrides, settled ? new Set(settled.designSent) : designKeys, panelRun),
      objects,
      sliceRecipes,
    );
  }, [
    settled,
    useEmbedded,
    sliceSlicer,
    presetValuesKnown,
    sliceBaseline,
    projectSlotSettings,
    designOverrides,
    designKeys,
    processOverrides,
    panelData,
    valueOrigin,
    objectSlotSettings,
    sliceRecipes,
  ]);

  // The project's mixes this slice prints (G01·Н §6, §9). One plate: the ones its geometry prints and
  // the ones a process setting of the dialog prints, the same final set the rows are opened by – never
  // the file's own process slots, which the dialog's settings replace (a plate of unknown geometry by
  // its mixes as designed). All plates: every plate's mixes as designed – its objects' own settings
  // among them, which the dialog reads for the asked plate only – and the dialog's, as the rows there
  // are all open. Only these are tuned and sent.
  const sliceMixes = useMemo<MixedFilament[]>(() => {
    const reqs = filamentReqsQuery.data;
    const geometry = sliceAllPlates
      ? (platesQuery.data?.plates ?? []).flatMap((plate) => (plate.mixed_filaments ?? []).map((mix) => mix.slot))
      : (reqs?.model_mixes ?? (reqs?.mixed_filaments ?? []).map((mix) => mix.slot));
    // The file names a mix by its own number; the process slots are the slice's.
    const printed = new Set([...geometry.map((slot) => toSlice(slot)), ...processSlots]);
    return projectMixes.filter((mix) => printed.has(toSlice(mix.slot)));
  }, [sliceAllPlates, platesQuery.data, filamentReqsQuery.data, processSlots, projectMixes, toSlice]);
  // The number the dialog shows for a slot in the file: its number in the slice (§13).
  const shownSlot = toSlice;
  const editMix = useCallback(
    (slot: number, edit: MixEditValue | null) =>
      setMixEdits((current) => {
        const next = new Map(current);
        if (edit) next.set(slot, edit);
        else next.delete(slot);
        return next;
      }),
    [],
  );

  // Single objects turned and moved for this slice (upstream #3971), by the build item's index in the file,
  // whatever plate it stands on: a slice of all plates carries the edits of each.
  const [rotations, setRotations] = useState<ObjectRotationMap>({});
  const [positions, setPositions] = useState<ObjectPositionMap>({});
  const [objectsOpen, setObjectsOpen] = useState(false);
  const objectsId = useId();
  const editedObjects = [...new Set([...Object.keys(rotations), ...Object.keys(positions)].map(Number))].sort((a, b) => a - b);
  // The file the slice takes, whose build items the edits name. An archive's display name need not have an
  // extension; the plates' answer has the file's. A STEP is meshed by the slicer: it has no objects yet.
  const slicedName = source.kind === 'archive' ? (platesQuery.data?.filename ?? '') : source.filename;
  // Which file an archive is sliced from is the capabilities' answer; until it is there nothing is offered.
  const sourceKnown = source.kind === 'libraryFile' || (archiveCapabilitiesQuery.data !== undefined && !noModel);
  const objectsType = !sourceKnown ? null : /\.3mf$/i.test(slicedName) ? '3mf' : /\.stl$/i.test(slicedName) ? 'stl' : null;
  const objectsUrl =
    source.kind === 'libraryFile'
      ? api.getLibraryFileDownloadUrl(source.id)
      : archiveCapabilitiesQuery.data?.has_source
        ? api.getSource3mfDownloadUrl(source.id)
        : api.getArchiveDownload(source.id);
  const targetBed = useMemo(
    () => (printerValuesQuery.data?.resolved ? bedOfPrinterValues(printerValuesQuery.data.values) : null),
    [printerValuesQuery.data],
  );
  // The server arranges a 3MF by itself when the picked printer has another number of nozzles than the one
  // it was made for; a printer either side does not know changes nothing, there as here.
  const madeFor = objectsType === '3mf' ? printerPresetModel(embeddedPrinter, printerParents)?.model : null;
  const madeWith = printerPresetModel(selectedPrinterName, printerParents)?.model;
  const crossesNozzleClass = !!madeFor && !!madeWith && isDualNozzleModel(madeFor) !== isDualNozzleModel(madeWith);
  // A 3MF that is no project of the slicer (a CAD program's): the slicer places its objects by itself.
  const placesKeptBy = platesQuery.data?.places_kept_by;
  const placedBySlicer =
    objectsType === '3mf' &&
    !!placesKeptBy &&
    (placesKeptBy.length === 0 || (panelSlicer !== null && !placesKeptBy.includes(panelSlicer)));
  const arrangesSource = autoArrange || crossesNozzleClass || placedBySlicer;
  const effectiveArrange = arrangesSource || copying;

  // The toggle is offered only when the source carries embedded settings (a
  // real project 3MF, not an STL) AND the picked printer matches the design's
  // target model. The match gate is load-bearing: honouring embedded settings
  // for a different model would place the model on the wrong bed. Names come
  // from the same preset namespace, so a normalised (strip "# " prefix,
  // case-fold) equality is enough.
  const canUseEmbedded = useMemo<boolean>(() => {
    if (!embeddedPrinter || !embeddedProcess || !selectedPrinterName) return false;
    const norm = (s: string) => s.replace(/^#\s*/, '').trim().toLowerCase();
    return norm(selectedPrinterName) === norm(embeddedPrinter);
  }, [embeddedPrinter, embeddedProcess, selectedPrinterName]);

  // Drop back to profile slicing whenever the toggle stops being offered (e.g.
  // the user switches to a printer that doesn't match the design).
  useEffect(() => {
    if (!canUseEmbedded) setUseEmbedded(false);
  }, [canUseEmbedded]);

  // The nozzles (G01·П1 §11). The printer profile's extruders come with its
  // flattened values; the sidecar's version limits what may be picked. Only
  // what a person changed is sent – the plan fills the rest by rules the
  // frontend does not have, and its preview below says what it will send.
  // Neither is offered with the file's own settings.
  const profileExtruders = printerValuesQuery.data?.resolved ? (printerValuesQuery.data.extruders ?? null) : null;
  const orcaHealth = useSlicerHealth('orcaslicer');
  const bambuHealth = useSlicerHealth('bambu_studio');
  const sidecarVersion =
    (sliceSlicer === 'orcaslicer' ? orcaHealth.data : sliceSlicer === 'bambu_studio' ? bambuHealth.data : undefined)
      ?.sidecar_version ?? null;
  // A flow pick belongs to the profile it was made on: another printer
  // profile (or slicer) starts from Auto again.
  const flowProfileKey = printerPreset ? JSON.stringify([printerPreset.source, printerPreset.id, sliceSlicer]) : null;
  const [flowPick, setFlowPick] = useState<{ profile: string | null; flows: (NozzleFlowName | null)[] }>({
    profile: null,
    flows: [],
  });
  const changedFlow =
    profileExtruders && flowPick.profile === flowProfileKey
      ? profileExtruders.sides.map((_, i) => flowPick.flows[i] ?? null)
      : [];
  // One side per filament row, by index like the rows themselves (0 – Auto).
  const [sides, setSides] = useState<FilamentSide[]>([]);
  const sidesOffered = profileExtruders != null && profileExtruders.count === 2 && !profileExtruders.rack;
  // A profile known to have no two sides takes none; one not read yet keeps
  // what a set put there, and the plan judges it.
  const sidesToSend = filamentSlots.map((_, i) => (profileExtruders && !sidesOffered ? 0 : (sides[i] ?? 0)));
  const showSidePickers =
    !useEmbedded && sidesOffered && sidecarAtLeast(sidecarVersion, SIDECAR_MAP_FLOW_VERSION);
  const nozzleFields = nozzleRequestFields({ changedFlow, sides: sidesToSend, useEmbedded, sidecarVersion });

  // The fields (R2): what each list shows and what an automatic pick may take.
  const fit = useMemo(
    () => ({ printerName: selectedPrinterName, compatIndex, mode: 'group' as const }),
    [selectedPrinterName, compatIndex],
  );
  const printerFilters = useMemo(
    () => filters.softFilters({ slot: 'printer', printerName: selectedPrinterName, printerSource, parentsBySource }),
    [filters, selectedPrinterName, printerSource, parentsBySource],
  );
  const processFilters = useMemo(
    () => filters.softFilters({ slot: 'process', printerName: selectedPrinterName, printerSource, parentsBySource }),
    [filters, selectedPrinterName, printerSource, parentsBySource],
  );
  const filamentFilters = useMemo(
    () => filters.softFilters({ slot: 'filament', printerName: selectedPrinterName, printerSource, parentsBySource }),
    [filters, selectedPrinterName, printerSource, parentsBySource],
  );
  const printerField = useMemo(
    () => (data ? buildPresetField({ listing: data, slot: 'printer', filters: printerFilters, pinned: printerPreset }) : null),
    [data, printerFilters, printerPreset],
  );
  const processField = useMemo(
    () => (data ? buildPresetField({ listing: data, slot: 'process', fit, filters: processFilters, pinned: processPreset }) : null),
    [data, fit, processFilters, processPreset],
  );
  // The filament pick offer is the same for every slot; only the pinned ref
  // differs, so each row builds its own field from this.
  const filamentOffer = useMemo(
    () => (data ? buildPresetField({ listing: data, slot: 'filament', fit, filters: filamentFilters, pinned: null }) : null),
    [data, fit, filamentFilters],
  );

  // The automatic picks (R5). The printer works on the whole catalogue; the
  // process and the filaments try their pick offer before the whole listing.
  const pickPrinter = (d: UnifiedPresetsResponse): PresetRef | null => {
    // The preset an assembled project was built from, by identity, before
    // any lookup by name.
    const built = builtFrom && findPreset(d, builtFrom.printer, 'printer') ? builtFrom.printer : null;
    return built ?? findPresetByName(d, 'printer', embeddedPrinter) ?? pickPrinterFallback(d, buildParentsBySource(d));
  };
  const pickProcess = (d: UnifiedPresetsResponse): PresetRef | null =>
    pickProcessForField(d, processField?.pickKeep ?? (() => true), selectedPrinterName, compatIndex, {
      file: { ref: builtFrom?.process ?? null, name: embeddedProcess },
      printerSource,
    });
  const pickFilament = (d: UnifiedPresetsResponse, slot: PlateFilament): PresetRef | null =>
    // The preset the project itself names for this slot comes first (a file
    // from "Assemble project" names the one chosen there), when it is listed
    // and fits the printer and the plate's material. A name that several
    // sources hold is told apart by what the project was built from, else by
    // the printer preset's source — never by tier order.
    pickEmbeddedFilament(d, embeddedFilaments?.[slot.slot_id - 1], { type: slot.type }, selectedPrinterName, compatIndex, {
      built: builtFrom?.filament,
      printerSource,
    })
    ?? pickOfferedFilamentForSlot(
      d,
      filamentOffer?.pickKeep ?? (() => true),
      { type: slot.type, color: slot.color },
      selectedPrinterName,
      compatIndex,
      printerSource,
    )
    ?? pickFilamentForSlot(d, { type: slot.type, color: slot.color }, selectedPrinterName, compatIndex, printerSource);
  // An automatic pick is kept while it is usable: the process while it fits
  // the printer; a filament while it fits AND states the plate's material — a
  // PETG profile does not survive on a PLA plate (#2982).
  const processUsable = (d: UnifiedPresetsResponse) => (r: PresetRef) => {
    const p = findPreset(d, r, 'process');
    return p !== null && presetCompatibility(p, 'process', selectedPrinterName, compatIndex) !== 'mismatch';
  };
  const filamentUsable = (d: UnifiedPresetsResponse, slot: PlateFilament) => (r: PresetRef) => {
    const p = findPreset(d, r, 'filament');
    return (
      p !== null
      && !statesDifferentMaterial(p, slot.type)
      && presetCompatibility(p, 'filament', selectedPrinterName, compatIndex) !== 'mismatch'
    );
  };
  // Every row's field – or only the file's (a new slot list re-picks those, never an added one).
  const forEachFilament = (event: (slot: PlateFilament, i: number) => ChoiceEvent, rows: readonly PlateFilament[] = filamentSlots) =>
    rows.map((slot, i) => choices.dispatch(rowKey(i), event(slot, i), POLICIES.sliceFilament));

  // The first pick: once the listing AND the dialog's own context are in. The
  // printer is picked here; the process and the filaments follow from the
  // printer context below, on the next render, with that printer known.
  const [seeded, setSeeded] = useState(false);
  const seenData = useRef<UnifiedPresetsResponse | undefined>(undefined);
  const seenPrinterSource = useRef(printerSource);
  useEffect(() => {
    if (seeded || !data || !contextReady) return;
    seenData.current = data;
    choices.dispatch('printer', { kind: 'reset', pick: pickPrinter(data) }, POLICIES.slicePrinter);
    setSeeded(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seeded, data, contextReady]);

  // The printer context changed (R6): automatic process and filament picks
  // are re-checked and an empty automatic field is filled; a choice made by
  // hand stays, marked beside its field when it is for another printer.
  useEffect(() => {
    if (!seeded || !data) return;
    const sourceChanged = seenPrinterSource.current !== printerSource;
    seenPrinterSource.current = printerSource;
    choices.dispatch(
      'process',
      { kind: 'printerChanged', usable: sourceChanged ? () => false : processUsable(data), repick: () => pickProcess(data) },
      POLICIES.sliceProcess,
    );
    forEachFilament((slot) => ({
      kind: 'printerChanged', usable: sourceChanged ? () => false : filamentUsable(data, slot), repick: () => pickFilament(data, slot),
    }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seeded, selectedPrinterName, printerSource, compatIndex]);

  // The slot list changed. A new COUNT renumbers the slots (slot 2 of the new
  // plate is not slot 2 of the old one): every slot is picked again and its
  // origin is automatic. The same count on another plate re-checks the
  // automatic picks against the slots' materials.
  // The FILE's slot list only: an added slot keeps its pick (G01·Н §13).
  useEffect(() => {
    if (!seeded || !data) return;
    const count = fileSlots.length;
    if (filamentSlotCount.current !== count) {
      for (let i = count; i < filamentSlotCount.current; i++) choices.forget(filamentKey(i));
      filamentSlotCount.current = count;
      forEachFilament((slot) => ({ kind: 'reset', pick: pickFilament(data, slot) }), fileSlots);
      setGoneChoices((gone) => (gone.some((g) => g !== 'process') ? gone.filter((g) => g === 'process') : gone));
      return;
    }
    forEachFilament(
      (slot) => ({ kind: 'printerChanged', usable: filamentUsable(data, slot), repick: () => pickFilament(data, slot) }),
      fileSlots,
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seeded, fileSlots]);

  // A colour belongs to its slot: a renumbered slot list of the file drops the picks of its slots; an
  // added slot keeps its own on itself.
  useEffect(() => {
    setFilamentColours((current) => resizeColourOverrides(current, fileSlots.length));
  }, [fileSlots]);
  // Each row's colour pick, the file's slots then the added ones.
  const colourPicks = useMemo(
    () => [...fileSlots.map((_, i) => filamentColours[i] ?? null), ...addedShown.map((slot) => slot.colour)],
    [fileSlots, filamentColours, addedShown],
  );
  const pickColour = (i: number, colour: string) => {
    if (i < fileSlots.length) {
      setFilamentColours((current) => {
        const next = resizeColourOverrides([...current], fileSlots.length);
        next[i] = colour;
        return next;
      });
      return;
    }
    const j = i - fileSlots.length;
    setAddedSlots((current) => current.map((slot, k) => (k === j ? { ...slot, colour } : slot)));
  };

  // A new listing (a refresh, a cloud change). An automatic pick that left it
  // or stopped being usable is picked again; a process or filament chosen by
  // hand that left it is replaced and said so; a printer that left it blocks
  // Slice until a person picks — also when it comes back (§4.4.5).
  useEffect(() => {
    if (!seeded || !data || seenData.current === data) return;
    seenData.current = data;
    const raw = catalogue.rawData ?? data;
    const listed = (slot: Slot) => (r: PresetRef) => findPreset(raw, r, slot) !== null;
    choices.dispatch(
      'printer',
      { kind: 'refresh', listed: listed('printer'), usable: (r) => findPreset(data, r, 'printer') !== null, repick: () => pickPrinter(data) },
      POLICIES.slicePrinter,
    );
    const named: ('process' | number)[] = [];
    const process = choices.dispatch(
      'process',
      { kind: 'refresh', listed: listed('process'), usable: processUsable(data), repick: () => pickProcess(data) },
      POLICIES.sliceProcess,
    );
    if (process.namedGone) named.push('process');
    forEachFilament((slot) => ({
      kind: 'refresh',
      listed: listed('filament'),
      usable: filamentUsable(data, slot),
      repick: () => pickFilament(data, slot),
    })).forEach((outcome, i) => {
      if (outcome.namedGone) named.push(i);
    });
    if (named.length > 0) setGoneChoices((known) => [...known, ...named.filter((n) => !known.includes(n))]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seeded, data]);

  // The source filter changed (§4.4.7): the automatic process and filament
  // picks are made again from the new pick offer; a choice made by hand stays
  // and an empty field stays empty.
  const seenSource = useRef(filters.source);
  useEffect(() => {
    if (seenSource.current === filters.source) return;
    seenSource.current = filters.source;
    if (!seeded || !data) return;
    choices.dispatch('process', { kind: 'filterChanged', repick: () => pickProcess(data) }, POLICIES.sliceProcess);
    forEachFilament((slot) => ({ kind: 'filterChanged', repick: () => pickFilament(data, slot) }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters.source]);

  // Turning "only loaded filaments" on or off, or a new farm answer, runs the
  // AUTOMATIC filament picks again — only those: a slot chosen by hand keeps
  // its preset and an empty slot stays empty. An answer that is not readable
  // (the switch is on, nothing to prefer) re-picks nothing. The farm-models
  // switch re-picks nothing at all (§4.4.7).
  const loadedAnswer = filters.onlyLoaded && filters.farmStatus === 'ready' ? filters.farm : undefined;
  const seenLoaded = useRef<{ on: boolean; answer: unknown }>({ on: filters.onlyLoaded, answer: loadedAnswer });
  useEffect(() => {
    if (seenLoaded.current.on === filters.onlyLoaded && seenLoaded.current.answer === loadedAnswer) return;
    seenLoaded.current = { on: filters.onlyLoaded, answer: loadedAnswer };
    if (!seeded || !data || (filters.onlyLoaded && loadedAnswer === undefined)) return;
    forEachFilament((slot) => ({ kind: 'loadedAnswered', repick: () => pickFilament(data, slot) }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters.onlyLoaded, loadedAnswer]);

  // "Show all" in a relaxation note turns that one filter off, for good.
  const showAll = filters.turnOff;

  const fieldBlocks = (key: string) => blocksSubmit(choices.get(key), true);
  const choiceBlocked =
    fieldBlocks('printer') || fieldBlocks('process') || filamentSlots.some((_, i) => fieldBlocks(rowKey(i)));

  // What a request may carry: nothing blocked, every ref listed in the
  // current catalogue. Slicing and saving a set both ask it right before
  // they send, so neither carries a profile the lists no longer show.
  const selectionSendable = () => {
    const listed = (ref: PresetRef | null, slot: Slot) => ref != null && data != null && findPreset(data, ref, slot) != null;
    return (
      !choiceBlocked &&
      listed(printerPreset, 'printer') &&
      listed(processPreset, 'process') &&
      filamentPresets.length > 0 &&
      filamentPresets.every((r) => listed(r, 'filament'))
    );
  };

  // The slice's body: one builder for the slice and the plan's preview, so the preview answers
  // for the slice it will send (G01·П1 §11) – the plan reads the colours, the arrange and the
  // support slots of the process overrides. `data` is the slicing slicer's process data and
  // `sending` its judgement of the panel; both null when nothing of the panel is sent.
  const mixEditsBody = sliceMixes.flatMap((mix) => {
    const edit = mixEdits.get(mix.slot);
    return edit ? [{ slot: mix.slot, ...edit }] : [];
  });
  const sliceBody = (data: SlicerProcessData | null, sending: ReturnType<typeof settle> | null): SliceRequest => {
    const processOverridesBody = data && sending ? serializeOverrides(sending.sent, data.schema) : {};
    return {
      printer_preset: printerPreset as PresetRef,
      process_preset: processPreset as PresetRef,
      // The first slot also goes into the legacy singular field so the
      // backend's older callers / clients keep behaving the same — the
      // backend validator prefers `filament_presets` when both are set.
      filament_preset: filamentPresets[0] as PresetRef,
      filament_presets: filamentPresets as PresetRef[],
      // The colour each slot is printed in, so the sliced file stops recording
      // the CLI's #00AE42 whatever was picked (#2977). An untouched slot sends
      // the source plate's colour, or "" when it has none.
      filament_colours: filamentColoursPayload(filamentSlots, colourPicks),
      // Always send a concrete plate number when the source is multi-plate;
      // omit otherwise so the backend default applies for STL / single-plate
      // 3MF sources where the concept doesn't apply.
      ...(sliceAllPlates ? { plate: 0 } : selectedPlate != null ? { plate: selectedPlate } : {}),
      ...(platesApart ? { one_file_per_plate: true } : {}),
      // The slicer this dialog decided on; while it is unknown the global
      // preferred_slicer setting decides on the server.
      ...(sliceSlicer != null ? { slicer: sliceSlicer } : {}),
      // Bed plate override → sidecar's ``bedType`` form field →
      // ``--curr-bed-type`` CLI flag.
      bed_type: bedType,
      // The flows and sides a person changed; none with the file's own settings.
      ...nozzleFields,
      // The preset refs above are still sent (the backend validator requires
      // them) but go unused when this flag is set — the slicer falls back on
      // the file's embedded project_settings.config instead.
      // Sent only when on: the backend omits the sidecar form field entirely
      // for an off flag, because a literal "false" is truthy over multipart.
      ...(autoArrange ? { auto_arrange: true } : {}),
      ...(autoOrient ? { auto_orient: true } : {}),
      ...(useEmbedded && canUseEmbedded ? { use_embedded_settings: true } : {}),
      // Carried design settings are patched onto the resolved process JSON,
      // which the embedded-settings path never sends — so the two are
      // mutually exclusive by construction (#2622).
      ...designOverridesField(useEmbedded, designOverrides, sending ? new Set(sending.designSent) : designKeys),
      ...(Object.keys(processOverridesBody).length > 0 ? { process_overrides: processOverridesBody } : {}),
      // The mixes tuned here, each by its slot in the file; on either path (G01·Н §10).
      ...(mixEditsBody.length > 0 ? { mix_edits: mixEditsBody } : {}),
      // The slots added after the file's own, before its mixes (§13); none with the file's own settings.
      ...(addedCount > 0 ? { added_slots: addedCount } : {}),
    };
  };

  // Outside `sliceBody`: neither the plan nor the mixes ask where an object stands.
  const placementFields: Pick<SliceRequest, 'object_rotations'> = (() => {
    // The slicer turns the objects itself, and what room they need is not known before it has.
    if (autoOrient) return {};
    const edits = editedObjects.flatMap((index) => {
      // An arrange places the objects, also the one a change of nozzle class brings: the moves are left out.
      // The server takes a move as deliberate and would not lay such a plate out as it was (#3945).
      const moved = !effectiveArrange && hasPosition(positions[index]);
      if (!moved && !hasRotation(rotations[index])) return [];
      const { x, y, z } = rotations[index] ?? { x: 0, y: 0, z: 0 };
      return [
        {
          instance_index: index,
          x,
          y,
          z,
          ...(moved ? { translate_x_mm: positions[index].x, translate_y_mm: positions[index].y } : {}),
        },
      ];
    });
    return edits.length > 0 ? { object_rotations: edits } : {};
  })();

  // The plan's preview: asked for a profile with something to say about its
  // nozzles, with the body the slice would send – once the panel's data is in,
  // as the slice waits for it. Its answer is printer facts (names, nozzles,
  // where a spool sits): asked only with the right to read printers.
  const previewWanted =
    !useEmbedded &&
    !noModel &&
    hasPermission('printers:read') &&
    profileExtruders != null &&
    (profileExtruders.count > 1 || profileExtruders.sides.some((s) => flowsOffered(s.classes, sidecarVersion).length > 1));
  const previewBody: SliceRequest | null =
    previewWanted && filamentReqsQuery.isSuccess && selectionSendable() && (panelSlicer === null || panelData !== null)
      ? sliceBody(panelData, settled)
      : null;
  const planPreview = useSlicePlanPreview(
    source.kind === 'libraryFile' ? { libraryFileId: source.id } : { archiveId: source.id },
    previewBody,
  );
  const plan = previewBody ? planPreview.data : undefined;
  // The mix preview (G01·Н §11): for a project with mixes, on any profile and with the file's own
  // settings – the swatch, the broken-mix check and the sublayer notes come from it alone.
  const mixPreviewBody: SliceRequest | null =
    !noModel &&
    projectMixes.length > 0 &&
    filamentReqsQuery.isSuccess &&
    selectionSendable() &&
    (panelSlicer === null || panelData !== null)
      ? sliceBody(panelData, settled)
      : null;
  const mixPreview = useMixPreview(
    source.kind === 'libraryFile' ? { libraryFileId: source.id } : { archiveId: source.id },
    mixPreviewBody,
  );
  const mixAnswer = mixPreviewBody ? mixPreview.data : undefined;
  // Bambu Studio does not slice a broken mix: Slice waits while a sliced plate prints one.
  const mixBroken = (mixAnswer?.plates ?? []).some((plate) => plate.mixes.some((mix) => mix.broken));
  // On all plates one map goes to every plate: said when a person picked a
  // side or a plate keeps its own map – the plan's word once it has answered;
  // while the next body is asked, the last answer still shown was about
  // another body and does not decide it (while a body settles, it still does).
  // Arranged, or saved as a file per plate, all plates are sliced one by one,
  // each with its own map; a profile without sides is sent none.
  const allPlatesNote =
    sliceAllPlates &&
    !useEmbedded &&
    (plan && !planPreview.isPlaceholderData
      ? plan.all_plates_note
      : showSidePickers &&
        !autoArrange &&
        !platesApart &&
        (sidesToSend.some((s) => s !== 0) || (platesQuery.data?.plates ?? []).some((p) => p.manual_filament_map)));

  // The Filament tab of each row (G01·Н §12): what a person set there, the slicer each value was
  // set under and the designer's values switched on – per row of the file's slot list they were set
  // on (an added row's after them); another list starts them afresh, as a new count renumbers the
  // slots.
  const [filamentTab, setFilamentTab] = useState<{
    slots: PlateFilament[] | null;
    typed: Record<string, SettingValue>[];
    setUnder: Record<string, SlicerKind>[];
    design: (Set<string> | undefined)[];
  }>({ slots: null, typed: [], setUnder: [], design: [] });
  const [openFilamentRow, setOpenFilamentRow] = useState<number | null>(null);
  const filamentTabCurrent = filamentTab.slots === fileSlots;
  const typedFilament = (i: number) => (filamentTabCurrent ? (filamentTab.typed[i] ?? {}) : {});
  const filamentSetUnder = (i: number) => (filamentTabCurrent ? (filamentTab.setUnder[i] ?? {}) : {});
  // A row the slice prints: the plate's geometry or a process setting uses its slot.
  const rowPrinted = (slot: PlateFilament, i: number) =>
    slot.used_in_plate !== false || processSlots.has(slot.slot_id ?? i + 1);
  // The designer's filament settings of each row's slot in the file; an added slot has none (its
  // number may be a mix's in the file, §13).
  const designFilament = platesQuery.data?.design_filament_overrides;
  const filamentOffers = useMemo(
    () => filamentSlots.map((slot, i) => (slot.added ? [] : (designFilament?.[String(slot.slot_id ?? i + 1)] ?? []))),
    [filamentSlots, designFilament],
  );
  // A machine-coupled value waits for a person, as the process side's does.
  const filamentDesignKeys = (i: number) =>
    (filamentTabCurrent ? filamentTab.design[i] : undefined) ?? defaultDesignKeys(filamentOffers[i]);
  const setFilamentValues = (i: number, next: Record<string, SettingValue>, changed?: string) =>
    setFilamentTab((current) => {
      const live = current.slots === fileSlots;
      const typed = live ? [...current.typed] : [];
      const setUnder = live ? [...current.setUnder] : [];
      setUnder[i] = setUnderAfter(setUnder[i] ?? {}, typed[i] ?? {}, next, panelSlicer, changed);
      typed[i] = next;
      return { slots: fileSlots, typed, setUnder, design: live ? current.design : [] };
    });
  const toggleFilamentDesign = (i: number, key: string, on: boolean) =>
    setFilamentTab((current) => {
      const live = current.slots === fileSlots;
      const design = live ? [...current.design] : [];
      const keys = new Set(design[i] ?? defaultDesignKeys(filamentOffers[i]));
      if (on) keys.add(key);
      else keys.delete(key);
      design[i] = keys;
      return live ? { ...current, design } : { slots: fileSlots, typed: [], setUnder: [], design };
    });
  const filamentTyped = filamentTabCurrent && filamentTab.typed.some((v) => v !== undefined && Object.keys(v).length > 0);
  // The tab's data, read once something of it is in play: a row opened, a value set, a designer's value.
  const filamentWork =
    !useEmbedded && (openFilamentRow !== null || filamentTyped || filamentOffers.some((offer) => offer.length > 0));
  const { data: filamentData } = useSlicerFilamentData(filamentWork ? panelSlicer : null);
  // Each row's profile flattened by the slicing slicer's sidecar: the values the tab shows and a
  // value set there is compared with. Asked for a row opened or holding values.
  const filamentProfiles = useQueries({
    queries: filamentSlots.map((_, i) => {
      const ref = filamentPresets[i];
      return {
        queryKey: ['slicer-preset-values', 'filament', ref?.source, ref?.id, sliceSlicer],
        queryFn: () => api.getSlicerPresetValues(ref as PresetRef, sliceSlicer, 'filament'),
        enabled: ref != null && !useEmbedded && (openFilamentRow === i || Object.keys(typedFilament(i)).length > 0),
        staleTime: 5 * 60_000,
      };
    }),
  });
  // Where a value set for a row goes: the variants of the sides the plan may put it on, at each
  // side's flow – the preview names the sides by the slice's own rule; without a preview, any.
  const filamentPrinter = useMemo(
    () => printerVariants(printerValuesQuery.data?.resolved ? printerValuesQuery.data.values : undefined, profileExtruders),
    [printerValuesQuery.data, profileExtruders],
  );
  const planFlows = useMemo(
    () => Object.fromEntries((plan?.extruders ?? []).map((e) => [e.extruder, e.flow])) as Record<number, string | null>,
    [plan],
  );
  const filamentViews: (FilamentVariantView | null)[] = filamentSlots.map((_, i) => {
    const answer = filamentProfiles[i]?.data;
    if (!answer) return null;
    const sides = plan?.filaments.find((f) => f.index === i + 1)?.sides ?? null;
    return filamentVariantView(answer.resolved ? answer.values : {}, filamentPrinter, sides, planFlows);
  });
  // The designer's values of a row, each as the variant shown holds it.
  const filamentDesign = (i: number): DesignOverride[] => {
    const variant = filamentViews[i]?.variants[0];
    return filamentOffers[i].map(({ key, value, by_variant, printer_coupled }) => ({
      key,
      value: variant !== undefined && by_variant[variant] !== undefined ? by_variant[variant] : value,
      printer_coupled,
    }));
  };
  // A row's values judged as its tab shows them: what the slice is sent of them.
  const settleFilament = (data: SlicerFilamentData, i: number) => {
    const values = typedFilament(i);
    const offered = filamentDesign(i);
    if (Object.keys(values).length === 0 && offered.length === 0) return null;
    return settleSlice({
      schema: data.schema,
      checks: [],
      values,
      baseline: filamentViews[i]?.baseline,
      baselineKnown: filamentProfiles[i]?.data?.resolved === true,
      origin: { slicer: panelSlicer, setUnder: filamentSetUnder(i) },
      design: { offered, selected: filamentDesignKeys(i), slicer: designSlicer },
    });
  };
  // Each row's button: how many of its values the slice is sent, and whether one is not taken.
  const filamentRows = filamentSlots.map((slot, i) => {
    const settled = filamentData && rowPrinted(slot, i) ? settleFilament(filamentData, i) : null;
    const origin = { slicer: panelSlicer, setUnder: filamentSetUnder(i) };
    return {
      changed: settled ? new Set([...Object.keys(settled.sent), ...settled.designSent]).size : 0,
      invalid:
        filamentData != null &&
        Object.entries(typedFilament(i)).some(([key, value]) => value !== '' && notTaken(filamentData.schema, key, value, origin) !== null),
    };
  });
  // What the slice carries of the rows' tabs, per entry of `filament_presets`; nothing with the
  // file's own settings, nothing of a row the slice does not print.
  const filamentFields = (data: SlicerFilamentData | null): Pick<SliceRequest, 'filament_overrides' | 'filament_design_overrides'> => {
    if (useEmbedded || !data) return {};
    const rows = filamentSlots.map((slot, i) => (rowPrinted(slot, i) ? settleFilament(data, i) : null));
    const overrides = rows.map((row) => (row && Object.keys(row.sent).length > 0 ? serializeOverrides(row.sent, data.schema) : null));
    const design = rows.map((row) => (row && row.designSent.length > 0 ? row.designSent : null));
    return {
      ...(overrides.some((o) => o !== null) ? { filament_overrides: overrides } : {}),
      ...(design.some((d) => d !== null) ? { filament_design_overrides: design } : {}),
    };
  };

  // «Add filament» (G01·Н §13): a row after the file's own (and the earlier added ones), starting
  // from row 1's profile and that profile's colour, else row 1's colour; picked as by hand, so no
  // automatic pick replaces it. Only the last added row is removed, and not while a process setting
  // prints with it: the panel's typed values follow (a mix they name moves, a value naming the gone
  // slot goes), as do the row's side and Filament tab.
  const showAddFilament = canAddFilaments(source.filename) && !useEmbedded;
  const atFilamentLimit = filamentSlots.length >= MAX_FILAMENTS;
  const highestProcessSlot = Math.max(0, ...processSlots);
  // A project without mixes leaves out the added slots past the last one a setting prints with (a
  // gap before it stays; `slot_count_for_slice`); with mixes, or an STL, every slot is kept.
  const trimsAddedSlots = /\.3mf$/i.test(source.filename) && projectMixes.length === 0;
  const resizeAdded = (before: number, after: number) => {
    const next = typedAfterResize(processOverrides, physicalSlots, before, after, projectMixes.length > 0);
    const moved = Object.keys(next).length !== Object.keys(processOverrides).length
      || Object.entries(next).some(([key, value]) => value !== processOverrides[key]);
    if (moved) {
      setOverridesSetUnder((current) => Object.fromEntries(Object.entries(current).filter(([key]) => key in next)));
      setProcessOverrides(next);
    }
  };
  const addFilament = () => {
    if (atFilamentLimit) return;
    const preset = filamentPresets[0] ?? null;
    const own = data && preset ? findPreset(data, preset, 'filament')?.filament_colour : null;
    const j = addedSlots.length;
    choices.dispatch(addedKey(j), { kind: 'personPicked', ref: preset }, POLICIES.sliceFilament);
    setAddedSlots((current) => [...current, { colour: own || colourPicks[0] || fileSlots[0]?.color || null }]);
    resizeAdded(j, j + 1);
  };
  const removeLastFilament = () => {
    const j = addedSlots.length - 1;
    if (j < 0) return;
    const idx = fileSlots.length + j;
    choices.forget(addedKey(j));
    setAddedSlots((current) => current.slice(0, -1));
    setSides((current) => current.slice(0, idx));
    setFilamentTab((current) =>
      current.slots === fileSlots
        ? {
            ...current,
            typed: current.typed.slice(0, idx),
            setUnder: current.setUnder.slice(0, idx),
            design: current.design.slice(0, idx),
          }
        : current,
    );
    setOpenFilamentRow((open) => (open === idx ? null : open));
    setGoneChoices((gone) => gone.filter((g) => g !== idx));
    resizeAdded(j + 1, j);
  };

  const enqueueMutation = useMutation({
    mutationFn: async () => {
      if (!selectionSendable()) {
        throw new Error(t('slice.allPresetsRequired', 'All presets must be selected'));
      }
      // The user's own edits from the settings panel, serialised now through
      // the schema of the slicer that slices and against the baseline it
      // slices with, so a preset or slicer changed since the last edit counts.
      // Like design_overrides these patch the resolved process JSON, so the
      // embedded-settings path — which sends no process JSON at all — cannot
      // carry them.
      // The file's own settings are judged the same way: one this slicer does
      // not take, or that a refused combination holds back, is not sent.
      const data = !useEmbedded && panelSlicer !== null ? await loadSlicerProcessData(panelSlicer) : null;
      const sending = data ? settle(data) : null;
      // The rows' Filament tabs, judged by the same slicer's tab (G01·Н §12).
      const filament = filamentWork && panelSlicer !== null ? await loadSlicerFilamentData(panelSlicer) : null;
      const body = { ...sliceBody(data, sending), ...filamentFields(filament), ...placementFields, ...(copying ? { copies } : {}) };
      if (source.kind === 'libraryFile') {
        return api.sliceLibraryFile(source.id, body);
      }
      return api.sliceArchive(source.id, body);
    },
    onSuccess: (enqueue) => {
      trackJob(enqueue.job_id, source.kind, source.filename);
      onClose();
    },
    onError: (err: unknown) => {
      // A refusal about the project's mixes names the slot in the file: said again here from its
      // code and facts, with the number this dialog shows (G01·Н §9, §10).
      const mixText =
        err instanceof ApiError
          ? mixRefusalText(t, err.code, { slot: err.mixSlot, reason: err.reason, field: err.mixField }, shownSlot)
          : null;
      setErrorMessage(mixText ?? (err instanceof Error ? err.message : String(err)));
    },
  });

  // Cross-printer re-slicing is supported: the slicer CLI re-slices a 3MF
  // for whatever printer the chosen bundle/preset names — bed, kinematics,
  // nozzle count and start-gcode all come from the target. No source/target
  // model gate (#1325 cross-printer; upstream Bambuddy ed27b27a).

  // Slice button gates on a complete selection with nothing gone. Multi-plate
  // sources also need an explicit plate pick so the slicer (and the
  // filament-reqs query that feeds the dropdowns) target the right plate.
  // Also gates on the preview-slice / embedded-metadata read having
  // succeeded (``filamentReqsQuery.isSuccess``) — until then, the synthetic
  // single-slot fallback would have auto-enabled the button on opaque
  // defaults before the slicer returned the real slot map.
  // Upstream Bambuddy commit a64cfbbd.
  const isReady =
    selectionSendable() &&
    filamentReqsQuery.isSuccess &&
    (!isMultiPlate || sliceAllPlates || selectedPlate != null) &&
    !mixBroken &&
    !noModel;
  const isEnqueuing = enqueueMutation.isPending;

  // The slicer's own look at the objects it turns or arranges, asked while the editor is open: the slice's
  // body, but always one file, and without the copies, which are laid out for the slice only.
  const placementPreview: SliceRequest | null =
    objectsOpen && (autoOrient || arrangesSource) && isReady && (panelSlicer === null || panelData !== null)
      ? { ...sliceBody(panelData, settled), ...placementFields, one_file_per_plate: undefined }
      : null;

  // The settings panel's slot pickers (supports, regions, the prime tower): the rows by the profile
  // picked for them, then the project's mixes, which the panel offers where the slicer's own GUI
  // does (G01·Н §9). A bare number field would make a person count slots by hand.
  const filamentChoices: FilamentChoice[] = [
    ...filamentSlots.map((row, idx) => {
      const ref = filamentPresets[idx] ?? null;
      const preset = data && ref ? findPreset(data, ref, 'filament') : null;
      return {
        index: idx + 1,
        label: preset?.name || row.type || t('slice.filamentSlotUnset'),
        color: colourPicks[idx] || row.color || undefined,
      };
    }),
    ...projectMixes.map((mix) => ({
      index: shownSlot(mix.slot),
      label: t('mixedFilaments.label', { slot: shownSlot(mix.slot) }),
      color: mix.colour || undefined,
      mix: true,
    })),
  ];

  // Saved preset bundles (#1425) — load a saved printer / process / filament /
  // bed selection into this dialog with one pick, or save the current one for
  // next time. Managed in Settings → Pipelines. Read + write are separately
  // permissioned; the select itself asks for them.
  const { showToast } = useToast();
  // Slot labels from the last loaded bundle whose saved PresetRef is no longer
  // in the catalogue (preset deleted in Bambu Studio / Orca since the bundle
  // was saved). Those slots keep their current pick rather than being set to a
  // ref the dropdown can't render — and the banner names them, because a
  // silently half-applied bundle would slice with the wrong profile.
  const [unresolvedBundleSlots, setUnresolvedBundleSlots] = useState<string[] | null>(null);
  // The last applied set and the fields it changed — the note beside the
  // picker. Retired, like the banner above, by the next pick made by hand.
  const [appliedSet, setAppliedSet] = useState<{ name: string; changed: string[] } | null>(null);
  const retireBundleNotes = () => {
    setUnresolvedBundleSlots(null);
    setAppliedSet(null);
  };
  const createPipelineMutation = useSavePipeline();

  // A person's pick in one field: it becomes that field's choice and retires
  // the notes about the last applied set.
  const pickByHand = (key: string, ref: PresetRef | null, policy: (typeof POLICIES)[keyof typeof POLICIES]) => {
    retireBundleNotes();
    choices.dispatch(key, { kind: 'personPicked', ref }, policy);
  };

  // Load a saved set into the dialog (R11): every saved ref is resolved
  // against the listing first; one that is gone keeps the field's value and
  // is named. Filaments go by slot index, and slots beyond the set keep theirs.
  const applyPipeline = (picked: SlicerPipeline) => {
    if (!data) return;
    const out = applySet(
      picked,
      data,
      { printer: true, process: true, plate: false, filaments: 'all', sides: !useEmbedded },
      sliceSlicer,
      filamentSlots.length,
    );
    const unresolved: string[] = [];
    // The fields this set gave another value than they had — said beside the
    // picker, because applying a set is the one action besides the user's own
    // pick that replaces a choice made by hand.
    const changed: string[] = [];
    const apply = (
      key: string,
      label: string,
      entry: (typeof out)['printer'],
      policy: (typeof POLICIES)[keyof typeof POLICIES],
    ) => {
      if (entry === null) return;
      if ('unresolved' in entry) {
        unresolved.push(label);
        return;
      }
      const before = choices.get(key).ref;
      if (before?.source !== entry.ref.source || before?.id !== entry.ref.id) changed.push(label);
      choices.dispatch(key, { kind: 'pipelineApplied', ref: entry.ref }, policy);
    };
    apply('printer', t('slice.printer', 'Printer profile'), out.printer, POLICIES.slicePrinter);
    apply('process', t('slice.process', 'Process profile'), out.process, POLICIES.sliceProcess);
    // A saved bed plate that is not applied is said, never skipped in
    // silence: a set saved before the server checked the name can carry
    // anything, and an OrcaSlicer-only plate means nothing to Bambu Studio.
    if (bed.applyFromSet(picked.bed_type).result === 'applied') changed.push(t('slice.bedType.label', 'Bed plate'));
    out.filaments.forEach((entry, i) => apply(rowKey(i), slotLabel(i), entry, POLICIES.sliceFilament));
    // The set's sides by position; a row it does not fill keeps its own.
    if (out.sides) {
      const setSidesOut = out.sides;
      const next = filamentSlots.map((_, i) => setSidesOut[i] ?? sides[i] ?? 0);
      if (next.some((side, i) => side !== (sides[i] ?? 0))) changed.push(t('slice.nozzles.sidesChanged'));
      setSides(next);
    }
    // What the set filled is no longer "replaced because it was gone".
    setGoneChoices([]);
    setAppliedSet({ name: picked.name, changed });
    setUnresolvedBundleSlots(unresolved.length > 0 ? unresolved : null);
    if (unresolved.length === 0) {
      showToast(
        t('slice.pipelines.toast.applied', 'Applied "{{name}}"', { name: picked.name }),
        'success',
      );
    }
  };

  // Single-screen layout: preset picker
  // picker. While the plates query is in-flight we still render the shell
  // because the presets query is gated on it; the loader covers both.
  return (
    <Modal
      onClose={onClose}
      closeDisabled={isEnqueuing}
      labelledBy={headingId}
      size="xl"
      panelClassName="lg:max-w-5xl xl:max-w-7xl 2xl:max-w-8xl"
      bodyClassName="flex flex-col"
      header={
        <div className="min-w-0">
          <h3 id={headingId} className="text-white font-medium flex items-center gap-2">
            <Cog className="w-4 h-4" />
            {t('slice.title', 'Slice model')}
          </h3>
          <p className="text-xs text-bambu-gray mt-1 truncate" data-hint={source.filename}>
            {source.filename}
            {selectedPlate != null
              ? ` • ${t('archives.platePicker.plateLabel', { index: selectedPlate })}`
              : ''}
          </p>
        </div>
      }
    >
      {/* Body */}
      <div className="flex-1 overflow-y-auto p-4 space-y-4">
        {noModel && (
          <div
            role="status"
            className="flex items-start gap-2 text-sm rounded-md border p-2 border-amber-300 dark:border-amber-700/40 bg-amber-50 dark:bg-amber-900/20 text-amber-800 dark:text-amber-200"
          >
            <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" aria-hidden="true" />
            <span className="min-w-0 break-words">{t('slice.archiveNoModel')}</span>
          </div>
        )}
        {/* Inline plate picker for multi-plate sources. Visually mirrors
            ``PrintModal/PlateSelector`` so the slice + print flows feel
            consistent (vertical paginator strip + big details card).
            Renders above the other sections so the user sees their
            plate context first; switching plates re-keys the
            filament-reqs query so the dropdowns below realign to the
            new plate's required (type, color) automatically. */}
        {isMultiPlate && platesQuery.data && (
          <>
            <label className="flex items-center gap-2 text-sm text-white cursor-pointer">
              <input
                type="checkbox"
                checked={sliceAllPlates}
                onChange={(e) => setSliceAllPlates(e.target.checked)}
                disabled={isEnqueuing}
                className="accent-bambu-green"
              />
              {t('slice.allPlates', 'Slice all plates')}
            </label>
            {sliceAllPlates && (
              <label className="flex items-start gap-2 pl-6 text-sm text-bambu-gray cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={onePerPlate}
                  onChange={(e) => setOnePerPlate(e.target.checked)}
                  disabled={isEnqueuing}
                  className="accent-bambu-green mt-0.5 cursor-pointer"
                />
                <span>
                  {t('slice.onePerPlate')}
                  <span className="block text-xs text-bambu-gray/70">{t('slice.onePerPlateHint')}</span>
                </span>
              </label>
            )}
            {!sliceAllPlates && (
              <SlicePlateSelector
                plates={platesQuery.data.plates}
                selectedPlate={selectedPlate}
                onSelect={setSelectedPlate}
                disabled={isEnqueuing}
              />
            )}
          </>
        )}
        {/* Preset listing loader — printer/process dropdowns can't render
            without it. Plate query reuses the same spinner since it's
            also blocking. */}
        {(platesQuery.isLoading || catalogue.isLoading) && (
          <div className="flex items-center gap-2 text-bambu-gray text-sm">
            <Loader2 className="w-4 h-4 animate-spin" />
            {t('slice.loadingPresets', 'Loading presets…')}
          </div>
        )}

        {catalogue.isError && (
          <div className="text-sm text-red-700 dark:text-red-400" role="alert">
            {t(
              'slice.presetsLoadFailed',
              'Failed to load presets. Open Settings → Profiles to import them, or sign in to Bambu Cloud.',
            )}
          </div>
        )}

        {data && (
          <>
            <PresetListStatus catalogue={catalogue} disabled={isEnqueuing} />
            {objectsType && (
              <div className="rounded-lg border border-bambu-dark-tertiary bg-bambu-dark/40">
                <button
                  type="button"
                  onClick={() => setObjectsOpen((open) => !open)}
                  aria-expanded={objectsOpen}
                  aria-controls={objectsId}
                  disabled={isEnqueuing}
                  className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm text-white disabled:opacity-50"
                >
                  <Box className="h-4 w-4 shrink-0 text-bambu-gray" aria-hidden="true" />
                  <span className="min-w-0">{t('slice.orientation.disclosure')}</span>
                  {editedObjects.length > 0 && (
                    <span className="ml-auto shrink-0 text-xs text-bambu-gray">
                      {t('slice.orientation.editCount', { count: editedObjects.length })}
                    </span>
                  )}
                  <ChevronDown
                    className={`h-4 w-4 shrink-0 text-bambu-gray transition-transform ${editedObjects.length > 0 ? '' : 'ml-auto'} ${objectsOpen ? 'rotate-180' : ''}`}
                    aria-hidden="true"
                  />
                </button>
                {objectsOpen && (
                  <div id={objectsId} className="border-t border-bambu-dark-tertiary p-3">
                    <Suspense
                      fallback={
                        <div className="flex items-center gap-2 text-sm text-bambu-gray" role="status">
                          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                          {t('common.loading')}
                        </div>
                      }
                    >
                      <SliceObjectOrientation
                        source={source}
                        modelUrl={objectsUrl}
                        fileType={objectsType}
                        sourceBed={platesQuery.data?.build_volume}
                        previewBed={targetBed}
                        selectedPlateId={selectedPlate}
                        sliceAllPlates={sliceAllPlates}
                        rotations={rotations}
                        positions={positions}
                        autoOrient={autoOrient}
                        autoArrange={effectiveArrange}
                        copiesPlacement={copying && !arrangesSource}
                        placedBySlicer={placedBySlicer}
                        disabled={isEnqueuing}
                        onRotationsChange={setRotations}
                        onPositionsChange={setPositions}
                        previewRequest={placementPreview}
                      />
                    </Suspense>
                  </div>
                )}
              </div>
            )}
            {/* Two columns once there is room for them. The left keeps
                the "what am I slicing with" decisions together; the right
                gives the process-settings panel a column of its own, which
                is the only way 348 options are comfortable to work through.
                ⚠️ Below lg both collapse back into the single stack this
                dialog used to be, so nothing on a phone changes.
                The left column grows with the frame (upstream bda14f753):
                fixed at 20rem it cut preset names off and wrapped every
                filament label while the settings panel sat half empty. 20rem
                is its floor now, and the frame keeps widening past lg in
                steps of the modal's own size table. */}
            <div className="lg:grid lg:grid-cols-[minmax(20rem,2fr)_minmax(0,3fr)] lg:gap-4 lg:items-start">
              <div className="space-y-4 min-w-0">
            {/* Slicer picker — two big card-buttons matching the
                "Filament Tracking" pattern in Settings. Each card carries
                its own live health status (version / offline / checking)
                pulled from the same shared React Query cache. Always
                renders so the user sees what's available even when only
                one sidecar is up; offline ones are disabled and can't
                be picked. */}
            <SlicerChoice value={sliceSlicer} onChange={slicer.choose} disabled={isEnqueuing} />
            {/* Saved preset bundles (#1425). Same label + full-width select
                shape as the preset dropdowns below, so loading a bundle
                reads as one more picker rather than a separate widget. The
                select is an action list (value is always ""), which is why
                re-picking the same bundle re-applies it. Bundles are
                managed in Settings → Pipelines. */}
            <PipelineSelect
              onApply={applyPipeline}
              disabled={isEnqueuing || useEmbedded}
              applied={appliedSet}
              unresolved={unresolvedBundleSlots ?? undefined}
              save={{
                onSave: (name) =>
                  !selectionSendable()
                    ? Promise.reject(new Error(t('slice.allPresetsRequired', 'All presets must be selected')))
                    : createPipelineMutation.mutateAsync({
                        name,
                        printer_preset: printerPreset as PresetRef,
                        process_preset: processPreset as PresetRef,
                        filament_presets: filamentPresets.filter((f): f is PresetRef => f !== null),
                        bed_type: bedType,
                        filament_map: savedSides(sidesToSend),
                      }),
                pending: createPipelineMutation.isPending,
                canSave: selectionSendable() && !useEmbedded && !isEnqueuing,
              }}
            />
            {/* Bed plate picker — five values from BambuStudio's
                ``curr_bed_type`` enum. Always sent on slice (the slicer
                CLI's silent fallback to "Cool Plate" is the bug we're
                fixing for STL / pure-3MF inputs). Default Textured PEI
                matches the factory plate on X1C / P1S / H2D; A1 owners
                flip to SuperTack once and localStorage persists. */}
            {/* Bed-type patches curr_bed_type onto the resolved process JSON,
                which the embedded-settings path never sends — so it has no
                effect there and is disabled rather than implying it does. */}
            <BedPlateSelect
              value={bed.value}
              onChange={bed.choose}
              disabled={isEnqueuing || useEmbedded}
              slicer={sliceSlicer}
              note={bed.note}
            />
            {/* "Slice as designed" (upstream #2611): honour the file's embedded
                settings instead of the picked process/filament. Offered only
                when the picked printer matches the design's target. */}
            {/* Layout passes the slicer runs on the geometry before slicing.
                Off by default: both move the user's objects, and arrange in
                particular is applied automatically on a cross-nozzle-class
                re-slice, so the box unions with that rather than governing
                it. */}
            <label className="flex items-start gap-2 text-sm text-bambu-gray cursor-pointer select-none">
              <input
                type="checkbox"
                checked={autoArrange || copying}
                onChange={(e) => setAutoArrange(e.target.checked)}
                disabled={isEnqueuing || copying}
                className="accent-bambu-green mt-0.5 cursor-pointer"
              />
              <span>
                {t('slice.autoArrange')}
                <span className="block text-xs text-bambu-gray/70">{t('slice.autoArrangeHint')}</span>
              </span>
            </label>
            <label className="flex items-start gap-2 text-sm text-bambu-gray cursor-pointer select-none">
              <input
                type="checkbox"
                checked={autoOrient}
                onChange={(e) => setAutoOrient(e.target.checked)}
                disabled={isEnqueuing}
                className="accent-bambu-green mt-0.5 cursor-pointer"
              />
              <span>
                {t('slice.autoOrient')}
                <span className="block text-xs text-bambu-gray/70">{t('slice.autoOrientHint')}</span>
              </span>
            </label>
            {canCopy && (
              <label className="flex items-start gap-2 text-sm text-bambu-gray select-none">
                <NumberInput
                  value={copies}
                  onChange={setCopies}
                  min={1}
                  max={100}
                  integer
                  disabled={isEnqueuing || sliceAllPlates}
                  className="w-16 px-2 py-0.5 rounded bg-bambu-dark border border-bambu-dark-tertiary text-white text-sm disabled:opacity-50"
                />
                <span>
                  {t('slice.copies')}
                  <span className="block text-xs text-bambu-gray/70">{t('slice.copiesHint')}</span>
                </span>
              </label>
            )}
            {canUseEmbedded && (
              <label className="flex items-start gap-2 text-sm text-bambu-gray cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={useEmbedded}
                  onChange={(e) => setUseEmbedded(e.target.checked)}
                  disabled={isEnqueuing}
                  className="accent-bambu-green mt-0.5 cursor-pointer"
                />
                <span>
                  {t('slice.useEmbedded')}
                  <span className="block text-xs text-bambu-gray/70">
                    {t('slice.useEmbeddedHint')}
                  </span>
                </span>
              </label>
            )}
            {/* The designer's own process tweaks (#2622). BambuStudio records
                which keys deviate from the stock preset in the 3MF itself, so
                a re-slice for another printer can carry them instead of
                flattening them under --load-settings. Hidden entirely when
                the source lists none, and disabled in embedded mode, where
                the process JSON these patch is never sent at all. */}
            {designOverrides.length > 0 && (
              <div className="rounded-lg border border-bambu-dark-tertiary bg-bambu-dark/40 p-3">
                <button
                  type="button"
                  onClick={() => setDesignExpanded((v) => !v)}
                  className="flex w-full items-center justify-between gap-2 text-left"
                >
                  <span className="text-sm text-white">
                    {t('slice.designSettings')}
                    <span className="block text-xs text-bambu-gray/70">
                      {t('slice.designSettingsHint', { count: designOverrides.length })}
                    </span>
                  </span>
                  <span className="shrink-0 text-xs text-bambu-gray">
                    {t('slice.designSettingsSelected', { selected: designKeys.size, total: designOverrides.length })}
                  </span>
                </button>
                {designExpanded && (
                  <div className="mt-3 space-y-1.5 border-t border-bambu-dark-tertiary pt-3">
                    {designOverrides.map((o) => (
                      <label
                        key={o.key}
                        className={`flex items-start gap-2 text-xs ${useEmbedded ? 'opacity-50' : 'cursor-pointer'}`}
                      >
                        <input
                          type="checkbox"
                          checked={designKeys.has(o.key)}
                          disabled={isEnqueuing || useEmbedded}
                          onChange={(e) => {
                            setDesignKeys((prev) => {
                              const next = new Set(prev);
                              if (e.target.checked) next.add(o.key);
                              else next.delete(o.key);
                              return next;
                            });
                          }}
                          className="accent-bambu-green mt-0.5 shrink-0 cursor-pointer"
                        />
                        <span className="min-w-0 flex-1">
                          <span className="font-mono text-bambu-gray">{o.key}</span>
                          <span className="ml-1.5 break-all text-white">{formatDesignValue(o.value)}</span>
                          {o.printer_coupled && (
                            <span
                              className="ml-1.5 rounded bg-amber-100 px-1 py-0.5 text-[10px] text-amber-700 dark:bg-amber-500/20 dark:text-amber-400"
                              data-hint={t('slice.designSettingsPrinterCoupledHint')}
                            >
                              {t('slice.designSettingsPrinterCoupled')}
                            </span>
                          )}
                          {!o.printer_coupled && o.preset_defining && (
                            <span
                              className="ml-1.5 rounded bg-amber-100 px-1 py-0.5 text-[10px] text-amber-700 dark:bg-amber-500/20 dark:text-amber-400"
                              data-hint={t('slice.designSettingsOverridesPresetHint')}
                            >
                              {t('slice.designSettingsOverridesPreset')}
                            </span>
                          )}
                          {/* A ticked value the slicing slicer does not take, or that a
                              combination it refuses holds back, is not sent – said here
                              as the settings panel says it. */}
                          {designKeys.has(o.key) && (settled?.designRefusals[o.key] || settled?.held.has(o.key)) && (
                            <span className="block text-[0.65rem] text-amber-500 dark:text-amber-400">
                              {settled.designRefusals[o.key]
                                ? designRefusalText(t, settled.designRefusals[o.key], formatDesignValue(o.value))
                                : t('slicerSettings.fileValueHeld', { value: formatDesignValue(o.value) })}
                            </span>
                          )}
                        </span>
                      </label>
                    ))}
                  </div>
                )}
              </div>
            )}
            {/* Any manual re-pick retires the "bundle had missing presets"
                banner — it describes the state right after a load, and the
                user is now driving the slots by hand. */}
            <PresetFilters
              filters={filters}
              parts={{ source: true, farmModels: true, loaded: true }}
              disabled={isEnqueuing || useEmbedded}
            />
            {/* A choice made by hand that the listing no longer has was
                replaced by an automatic pick — said, never done in silence. */}
            {goneChoices.length > 0 && (
              <div
                className="flex items-start gap-2 text-xs rounded-md border p-2 border-amber-300 dark:border-amber-700/40 bg-amber-50 dark:bg-amber-900/20 text-amber-800 dark:text-amber-200"
                role="status"
              >
                <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" />
                <span>
                  {t('slice.chosenPresetGone', {
                    fields: goneChoices
                      .map((field) =>
                        field === 'process'
                          ? t('slice.process', 'Process profile')
                          : slotLabel(field),
                      )
                      .join(', '),
                    defaultValue:
                      'A profile you chose is no longer in the list, so another one was selected. Check: {{fields}}',
                  })}
                </span>
              </div>
            )}
            {/* Changing the printer by hand replaces no choice made by hand:
                a process or filament chosen for the old printer stays and is
                marked beside its field; only automatic picks follow. */}
            {printerField && (
              <PresetSelect
                label={t('slice.printer', 'Printer profile')}
                field={printerField}
                value={printerPreset}
                slicer={slicer.forPresets}
                gone={choices.get('printer').gone}
                onShowAll={showAll}
                onChange={(ref) => pickByHand('printer', ref, POLICIES.slicePrinter)}
                // Locked in embedded mode too: the picked printer is unused on
                // the embedded-settings path, and changing it away from the
                // design's target would drop canUseEmbedded and yank the toggle
                // out from under the user.
                disabled={isEnqueuing || useEmbedded}
              />
            )}
            {!useEmbedded && profileExtruders && (
              <FlowPicker
                extruders={profileExtruders.sides}
                sidecarVersion={sidecarVersion}
                value={changedFlow}
                onChange={(flows) => setFlowPick({ profile: flowProfileKey, flows })}
                planned={plan?.extruders}
                disabled={isEnqueuing}
              />
            )}
            {processField && (
              <PresetSelect
                label={t('slice.process', 'Process profile')}
                field={processField}
                value={processPreset}
                slicer={slicer.forPresets}
                onShowAll={showAll}
                onChange={(ref) => {
                  setGoneChoices((gone) => gone.filter((g) => g !== 'process'));
                  pickByHand('process', ref, POLICIES.sliceProcess);
                }}
                disabled={isEnqueuing || useEmbedded}
              />
            )}
            {/* Filament reqs may need a server-side preview-slice for
                unsliced project files (single-pass, then cached). Show a
                scoped spinner so the user sees the printer/process
                dropdowns instead of an opaque "Loading presets…" wait. */}
            {filamentReqsQuery.isLoading ? (
              <FilamentAnalysisSpinner
                requestId={previewRequestId}
                sourceName={source.filename}
              />
            ) : (
              filamentSlots.map((slot, idx) => {
                // Slots flagged by the backend as not used by the
                // picked plate are auto-picked from project metadata
                // and disabled — the slicer CLI still needs a
                // profile per project slot, but the user shouldn't
                // have to think about slots their plate doesn't
                // paint with. used_in_plate defaults to true when
                // missing (sliced 3MFs and the no-flag legacy path).
                const slotNumber = slot.slot_id ?? idx + 1;
                const isUsed = slot.used_in_plate !== false || processSlots.has(slotNumber);
                const baseLabel = slotLabel(idx);
                // An added slot nothing prints with yet is left out of a project without mixes: said
                // until a setting uses it or a later one. Only the last added row is removed.
                const addedUnused = slot.added && trimsAddedSlots && slotNumber > highestProcessSlot;
                const isLastAdded = slot.added === true && idx === filamentSlots.length - 1;
                const removeBlocked = processSlots.has(slotNumber);
                const label = isUsed
                  ? baseLabel
                  : `${baseLabel} ${t('slice.notUsedByPlate', '– not used by this plate')}`;
                if (!data) return null;
                const filamentField = buildPresetField({
                  listing: data,
                  slot: 'filament',
                  fit,
                  filters: filamentFilters,
                  pinned: filamentPresets[idx] ?? null,
                });
                const side = sides[idx] ?? 0;
                return (
                  <div key={`filament-${idx}`} className="space-y-2">
                    <PresetSelect
                      label={label}
                      field={filamentField}
                      value={filamentPresets[idx] ?? null}
                      slicer={slicer.forPresets}
                      onShowAll={showAll}
                      onChange={(ref) => {
                        setGoneChoices((gone) => gone.filter((g) => g !== idx));
                        pickByHand(rowKey(idx), ref, POLICIES.sliceFilament);
                      }}
                      disabled={isEnqueuing || !isUsed || useEmbedded}
                      // Every filament row, single-slot ones included: an STL
                      // is exactly the source with no colour anywhere else to
                      // inherit.
                      colour={{
                        value: colourPicks[idx] ?? slot.color,
                        label: t('slice.filamentColour'),
                        onChange: (colour) => pickColour(idx, colour),
                      }}
                    />
                    {(addedUnused || isLastAdded) && (
                      <div className="flex items-start justify-between gap-2 pl-1">
                        <p className="text-xs text-bambu-gray/70">{addedUnused ? t('slice.addedFilamentUnused') : null}</p>
                        {isLastAdded && (
                          <button
                            type="button"
                            onClick={removeLastFilament}
                            disabled={isEnqueuing || removeBlocked}
                            data-hint={removeBlocked ? t('slice.removeFilamentInUse') : undefined}
                            className="flex-shrink-0 inline-flex items-center gap-1 text-xs px-2 py-1 text-bambu-gray hover:text-white border border-bambu-dark-tertiary rounded disabled:opacity-50 disabled:cursor-not-allowed"
                          >
                            <X className="w-3 h-3" aria-hidden="true" />
                            {t('slice.removeFilament')}
                          </button>
                        )}
                      </div>
                    )}
                    {showSidePickers && isUsed && profileExtruders && (
                      <SidePicker
                        filament={baseLabel}
                        options={profileExtruders.sides
                          .filter((s) => s.side === 'left' || s.side === 'right')
                          .map((s) => ({ extruder: s.extruder as 1 | 2, side: s.side as 'left' | 'right' }))}
                        value={side}
                        onChange={(next) =>
                          setSides((current) => {
                            const out = filamentSlots.map((_, i) => current[i] ?? 0);
                            out[idx] = next;
                            return out;
                          })
                        }
                        planned={plan?.filaments.find((f) => f.index === idx + 1)}
                        closed={side !== 0 && (plan?.closed_sides ?? []).includes(side)}
                        disabled={isEnqueuing}
                      />
                    )}
                    {!showSidePickers && !useEmbedded && isUsed && profileExtruders?.count === 2 && (
                      <PlannedSide planned={plan?.filaments.find((f) => f.index === idx + 1)} />
                    )}
                    {!useEmbedded && isUsed && profileExtruders?.direct_rack && (
                      <PlannedHotend planned={plan?.filaments.find((f) => f.index === idx + 1)} />
                    )}
                    {/* The row's Filament tab (G01·Н §12): none for a slot the slice does not print, none
                        with the file's own settings. */}
                    {isUsed && !useEmbedded && (
                      <FilamentSettingsButton
                        filament={baseLabel}
                        open={openFilamentRow === idx}
                        changed={filamentRows[idx].changed}
                        invalid={filamentRows[idx].invalid}
                        onToggle={() => setOpenFilamentRow((open) => (open === idx ? null : idx))}
                        disabled={isEnqueuing}
                      />
                    )}
                    {isUsed && !useEmbedded && openFilamentRow === idx && (
                      <SliceFilamentSettings
                        slicer={panelSlicer}
                        idPrefix={`slice-filament-${idx}`}
                        view={filamentViews[idx]}
                        profileResolved={filamentProfiles[idx]?.data?.resolved ?? filamentProfiles[idx]?.isLoading ?? true}
                        profileReason={
                          filamentProfiles[idx]?.data?.reason ?? (filamentProfiles[idx]?.isError ? 'sidecar_unavailable' : undefined)
                        }
                        printerValues={printerValuesQuery.data?.resolved ? printerValuesQuery.data.values : undefined}
                        values={typedFilament(idx)}
                        onChange={(next, changed) => setFilamentValues(idx, next, changed)}
                        valuesSetUnder={filamentSetUnder(idx)}
                        design={filamentDesign(idx)}
                        designSelected={filamentDesignKeys(idx)}
                        onToggleDesign={(key, on) => toggleFilamentDesign(idx, key, on)}
                        designSlicer={designSlicer}
                        sideAdvice={showSidePickers}
                        disabled={isEnqueuing}
                      />
                    )}
                  </div>
                );
              })
            )}
            {showAddFilament && data && !filamentReqsQuery.isLoading && (
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={addFilament}
                  disabled={isEnqueuing || atFilamentLimit || filamentPresets[0] == null}
                  className="inline-flex items-center gap-1 text-xs px-2 py-1 bg-bambu-green/20 hover:bg-bambu-green/30 text-bambu-green border border-bambu-green/40 rounded disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <Plus className="w-3 h-3" aria-hidden="true" />
                  {t('slice.addFilament')}
                </button>
                {atFilamentLimit && (
                  <span className="text-xs text-bambu-gray/70">{t('slice.filamentLimitReached', { max: MAX_FILAMENTS })}</span>
                )}
              </div>
            )}
            {!filamentReqsQuery.isLoading && (
              <MixBlock
                mixes={sliceMixes}
                preview={mixAnswer}
                // The file's slots: a mix's components are slots of the file.
                filaments={fileSlots.map((row, idx) => ({
                  slot_id: row.slot_id ?? idx + 1,
                  // A slice with the file's own settings prints the mixes from the file's colours.
                  color: (useEmbedded ? null : colourPicks[idx]) || row.color,
                  type: row.type,
                }))}
                edits={mixEdits}
                onEdit={editMix}
                shown={shownSlot}
                disabled={isEnqueuing}
              />
            )}
            {allPlatesNote && (
              <p role="status" className="text-xs text-bambu-gray">
                {t('slice.nozzles.allPlates')}
              </p>
            )}
            {plan?.refusal && (
              <div
                role="status"
                className="flex items-start gap-2 text-xs rounded-md border p-2 border-amber-300 dark:border-amber-700/40 bg-amber-50 dark:bg-amber-900/20 text-amber-800 dark:text-amber-200"
              >
                <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" aria-hidden="true" />
                <span className="min-w-0 break-words">{t('slice.nozzles.refused', { reason: plan.refusal })}</span>
              </div>
            )}
              </div>

              {/* Right column: the settings panel. ⚠️ Kept on screen in
                  embedded mode but DISABLED rather than removed — nothing
                  here is sent on that path (the file's own settings drive
                  the slice), and dropping the column outright made the
                  dialog look like it had lost a feature whenever the
                  toggle was flipped. */}
              <div className="mt-4 lg:mt-0 min-w-0">
            {/* Process settings, mirroring OrcaSlicer's own Print Settings
                tabs. Collapsed by default: the common case is slicing with a
                preset as-is, and the full option set unfolded would bury the
                preset pickers above. Hidden entirely in embedded mode, where
                no process JSON is sent for these to patch. */}
            {(
              <div
                className={`rounded border border-bambu-dark-tertiary p-3 ${useEmbedded ? 'opacity-60' : ''}`}
              >
                <button
                  type="button"
                  onClick={() => setSettingsExpanded((v) => !v)}
                  aria-expanded={panelOpen}
                  disabled={isWideLayout}
                  className="flex w-full items-center justify-between gap-2 text-left lg:cursor-default"
                >
                  <span className="text-sm text-white">
                    {t('slice.processSettings')}
                    <span className="block text-xs text-bambu-gray/70">{t('slice.processSettingsHint')}</span>
                  </span>
                  <span className="shrink-0 text-xs text-bambu-gray">
                    {/* The file's own settings send none of the panel's values. */}
                    {useEmbedded
                      ? t('slice.processSettingsFromFile')
                      : processOverridesSent > 0
                        ? t('slice.processSettingsChanged', { count: processOverridesSent })
                        : t('slice.processSettingsUnchanged')}
                  </span>
                </button>
                {panelOpen && !useEmbedded && (
                  <div className="mt-3 border-t border-bambu-dark-tertiary pt-3">
                    <SlicerSettingsPanel
                      slicer={panelSlicer}
                      filamentChoices={filamentChoices}
                      values={processOverrides}
                      onChange={changeProcessOverrides}
                      valuesSetUnder={overridesSetUnder}
                      presetValues={sliceBaseline}
                      presetValuesResolved={presetValuesResolved}
                      presetValuesReason={presetValuesReason}
                      disabled={isEnqueuing}
                      // The designer's settings and which of them are on — the
                      // same state as the list above, so a tick in either place
                      // is one tick. The panel's greying rules need it: a file
                      // value that is on is one the slice runs with (#2942).
                      sourceOverrides={designOverrides}
                      sourceSelected={designKeys}
                      sourceSlicer={designSlicer}
                      nozzleDiameters={nozzleDiameters}
                      primaryNozzle={primaryNozzle}
                      onToggleSource={(key, on) =>
                        setDesignKeys((prev) => {
                          const next = new Set(prev);
                          if (on) next.add(key);
                          else next.delete(key);
                          return next;
                        })
                      }
                    />
                  </div>
                )}
              </div>
            )}
              </div>
            </div>
          </>
        )}

        {errorMessage && (
          <div className="text-sm text-red-700 dark:text-red-400 bg-red-900/20 border border-red-900/40 rounded p-2" role="alert">
            {errorMessage}
          </div>
        )}
      </div>

      {/* Footer */}
      <div className="flex-shrink-0 flex justify-end gap-2 px-4 py-3 border-t border-bambu-dark-tertiary/40">
        <button
          type="button"
          onClick={onClose}
          disabled={isEnqueuing}
          className="px-3 py-1.5 text-sm rounded-md border border-bambu-dark-tertiary text-bambu-gray hover:text-white hover:border-bambu-gray transition-colors disabled:opacity-50"
        >
          {t('common.cancel', 'Cancel')}
        </button>
        <button
          type="button"
          onClick={() => {
            setErrorMessage(null);
            enqueueMutation.mutate();
          }}
          disabled={!isReady || isEnqueuing}
          className="px-3 py-1.5 text-sm rounded-md bg-bambu-green hover:bg-bambu-green/90 text-white font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
        >
          {isEnqueuing ? (
            <>
              <Loader2 className="w-4 h-4 animate-spin" />
              {t('slice.enqueuing', 'Submitting slice job…')}
            </>
          ) : (
            t(platesApart ? 'slice.actionPerPlate' : 'slice.action')
          )}
        </button>
      </div>
    </Modal>
  );
}
