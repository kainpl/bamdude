import { useEffect, useMemo, useRef, useState } from 'react';
import { BatchProcessPanel } from './BatchProcessPanel';
import { NumberInput } from '../NumberInput';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, CheckCircle2, Cog, LayoutGrid, Loader2, Minus, Plus, Trash2, XCircle } from 'lucide-react';

import {
  api,
  ApiError,
  type AssemblyJobResult,
  type AssemblyJobState,
  type AssemblyPrinterResult,
  type AssemblyProgress,
  type BedType,
  type LibraryFileListItem,
  type PresetRef,
  type SlicerPipeline,
  type UnifiedPresetsResponse,
} from '../../api/client';
import { useSliceJobTracker } from '../../contexts/SliceJobTrackerContext';
import { buildParentsBySource, buildPrinterParents } from '../../utils/printerPresetParents';
import {
  findPreset,
  pickFilamentForSlot,
  pickFilamentOfMaterials,
  pickPrinterFallback,
  pickProcessDefault,
} from '../../utils/slicePresetPicker';
import { buildCompatibilityIndex, presetCompatibility } from '../../utils/slicerPrinterMatch';
import { useSlicerProcessData } from '../../lib/slicerProcessData';
import { invalidateMadeFiles } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { Select } from '../Select';
import { Toggle } from '../Toggle';
import { BedPlateSelect } from '../slicing-setup/BedPlateSelect';
import { PipelineSelect } from '../slicing-setup/PipelineSelect';
import { PresetFilters } from '../slicing-setup/PresetFilters';
import { PresetListStatus } from '../slicing-setup/PresetListStatus';
import { SlicerChoice } from '../slicing-setup/SlicerChoice';
import { useSlicerChoice } from '../slicing-setup/useSlicerChoice';
import type { SlicerKind } from '../../hooks/useSlicerHealth';
import { PresetSelect } from '../slicing-setup/PresetSelect';
import { applyPipeline } from '../slicing-setup/applyPipeline';
import { POLICIES, useChoiceFields, type ChoicePolicy } from '../slicing-setup/choiceState';
import { buildPresetField } from '../slicing-setup/presetSets';
import { useBedPlate } from '../slicing-setup/useBedPlate';
import { usePresetCatalogue } from '../slicing-setup/usePresetCatalogue';
import { usePresetFilters, type PresetFiltersState } from '../slicing-setup/usePresetFilters';
import { useSavePipeline } from '../slicing-setup/useSavePipeline';
import {
  MAX_COPIES,
  MAX_TARGETS,
  ORIENTATIONS,
  ROTATION_STEPS,
  canStraighten,
  emptyTarget,
  formFromRecord,
  initialForm,
  layerIssue,
  MAX_PARTS,
  offeredChoices,
  toRelayoutRequest,
  toRequest,
  validate,
  type AssembleForm,
  type LayerReach,
  type PartRow,
  type TargetRow,
} from './assembleForm';
import { infillPattern, isGone, orderForm, overridesOf, projectName, rowKey, withKits, type OrderAssembly } from './orderAssembly';
import { AskedOfParts, FilesOfGroup, FilesToAdd, KitsField, LayerWarning } from './OrderAssemblyFields';

/** What the window's first printer was set to: the next group of the page starts from it. */
export interface TargetStart {
  printer: PresetRef;
  bedType: BedType;
  nozzle: number;
}

export type AssembleMode =
  | { kind: 'new'; files: LibraryFileListItem[] }
  /** The parts of an order's group. `from` may be read again while the window is open; the form stays a person's. */
  | { kind: 'order'; from: OrderAssembly; start?: TargetStart }
  | { kind: 'relayout'; fileId: number; filename: string };

interface AssembleProjectModalProps {
  mode: AssembleMode;
  onClose: () => void;
  /** Show one of the written files in the library (the summary's file links). */
  onOpenFile?: (fileId: number) => void;
  /**
   * Open the Slice dialog for one of the written files (the summary's "Slice"). Given only where the page
   * offers in-app slicing to this user; the dialog reads the printer, process and filament the assembly
   * embedded off the file itself, so nothing about them is handed over.
   */
  onSliceFile?: (fileId: number, name: string) => void;
  /** The server took the request: what its first printer was set to. */
  onStarted?: (used: TargetStart) => void;
  /** The server did not take the request: what an order's window was opened with may be old. */
  onRefused?: () => void;
}

const POLL_MS = 1500;
const INPUT =
  'px-3 py-2 rounded-md bg-bambu-dark border border-bambu-dark-tertiary text-white text-sm focus:outline-none focus:border-bambu-gray';

const printerInfoQuery = (printer: PresetRef | null) => ({
  queryKey: ['assemblyPrinterInfo', printer?.source, printer?.id],
  queryFn: () => api.getAssemblyPrinterInfo(printer as PresetRef),
  enabled: printer !== null,
  retry: false,
  staleTime: 5 * 60_000,
});

const SLOTS = ['printer', 'process', 'filament'] as const;
type RowSlot = (typeof SLOTS)[number];
const POLICY: Record<RowSlot, ChoicePolicy> = {
  printer: POLICIES.assemblyPrinter,
  process: POLICIES.assemblyProcess,
  filament: POLICIES.assemblyFilament,
};
/** A row's field in the choice state: keyed by the row's stable key, so removing a row moves nothing. */
const fieldKey = (rowKey: string, slot: RowSlot) => `${rowKey}:${slot}`;

/** The printer name and compatibility index a row's process and filament are judged against. */
function rowContext(data: UnifiedPresetsResponse, printer: PresetRef | null, models: Record<string, string>) {
  const name = printer ? (findPreset(data, printer, 'printer')?.name ?? null) : null;
  const compat = buildCompatibilityIndex(models, buildPrinterParents(data, printer?.source ?? null), data);
  return { name, compat };
}

/** What an order's group may be printed with; empty – nobody said. */
interface Wanted {
  nozzles: string[];
  materials: string[];
}
const NOTHING_WANTED: Wanted = { nozzles: [], materials: [] };

/**
 * A row's automatic picks (spec slicing-setup R5): the printer by the Slice
 * dialog's last step (a 0.4 machine preset first, never a model card), the
 * process by `pickProcessDefault` on the whole catalogue, the filament by the
 * default PLA — a row has no material of its own. An order's group names the
 * nozzles and the materials it may be printed with.
 */
function defaultsFor(
  data: UnifiedPresetsResponse,
  printer: PresetRef | null,
  models: Record<string, string>,
  { nozzles, materials }: Wanted,
): Record<RowSlot, PresetRef | null> {
  const chosen = printer ?? pickPrinterFallback(data, buildParentsBySource(data), nozzles);
  const { name, compat } = rowContext(data, chosen, models);
  return {
    printer: chosen,
    process: pickProcessDefault(data, name, compat, null, chosen?.source),
    filament:
      pickFilamentOfMaterials(data, materials, name, compat, chosen?.source) ??
      pickFilamentForSlot(data, { type: 'PLA', color: '' }, name, compat, chosen?.source),
  };
}

/** Whether an automatic process / filament still fits the row's printer. */
function usableFor(data: UnifiedPresetsResponse, slot: 'process' | 'filament', printer: PresetRef | null, models: Record<string, string>) {
  const { name, compat } = rowContext(data, printer, models);
  return (ref: PresetRef) => {
    const p = findPreset(data, ref, slot);
    return p !== null && presetCompatibility(p, slot, name, compat) !== 'mismatch';
  };
}

function TargetEditor({
  target,
  index,
  data,
  models,
  refs,
  slicer,
  gone,
  filters,
  parentsBySource,
  removable,
  onPick,
  onApplySet,
  onBedPlate,
  onNozzle,
  onRemove,
}: {
  target: TargetRow;
  index: number;
  data: UnifiedPresetsResponse;
  models: Record<string, string>;
  refs: Record<RowSlot, PresetRef | null>;
  slicer: SlicerKind | null;
  gone: Record<RowSlot, boolean>;
  filters: PresetFiltersState;
  parentsBySource: ReturnType<typeof buildParentsBySource>;
  removable: boolean;
  onPick: (slot: RowSlot, ref: PresetRef | null) => void;
  onApplySet: (set: SlicerPipeline) => { name: string; changed: string[]; unresolved: string[] };
  onBedPlate: (bed: BedType) => void;
  onNozzle: (nozzle: number) => void;
  onRemove: () => void;
}) {
  const { t } = useTranslation();
  const info = useQuery(printerInfoQuery(refs.printer));
  const nozzles = info.data?.nozzles ?? [];
  const presetGone = SLOTS.some((slot) => gone[slot]);
  const canSave = slicer !== null && SLOTS.every((slot) => !gone[slot] && findPreset(data, refs[slot], slot) !== null);
  const save = useSavePipeline();
  const bed = useBedPlate(slicer, { selection: { value: target.bedType, onChange: onBedPlate } });
  const [applied, setApplied] = useState<{ name: string; changed: string[] } | null>(null);
  const [unresolved, setUnresolved] = useState<string[]>([]);
  const clearAppliedSet = () => {
    setApplied(null);
    setUnresolved([]);
  };

  // The row's own printer judges its process and filament, and its loaded test (spec §7.3).
  const { name: printerName, compat } = useMemo(() => rowContext(data, refs.printer, models), [data, refs.printer, models]);
  const fields = useMemo(() => {
    const softFilters = (slot: RowSlot) =>
      filters.softFilters({ slot, printerName, printerSource: refs.printer?.source ?? null, parentsBySource });
    const fit = { printerName, compatIndex: compat, mode: 'group' as const };
    return {
      printer: buildPresetField({ listing: data, slot: 'printer', filters: softFilters('printer'), pinned: refs.printer }),
      process: buildPresetField({ listing: data, slot: 'process', fit, filters: softFilters('process'), pinned: refs.process }),
      filament: buildPresetField({ listing: data, slot: 'filament', fit, filters: softFilters('filament'), pinned: refs.filament }),
    };
  }, [data, filters, printerName, compat, parentsBySource, refs.printer, refs.process, refs.filament]);
  const showAll = filters.turnOff;
  const pick = (slot: RowSlot, ref: PresetRef | null) => {
    clearAppliedSet();
    onPick(slot, ref);
  };

  // A printer with one nozzle has nothing to choose; one that lost the chosen nozzle falls back to the first.
  useEffect(() => {
    if (info.data && !info.data.nozzles.some((nozzle) => nozzle.index === target.nozzle)) {
      onNozzle(info.data.nozzles[0]?.index ?? 1);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only a new answer re-checks the nozzle
  }, [info.data]);

  const labels: Record<RowSlot, string> = {
    printer: t('fileManager.assemble.printerPreset'),
    process: t('fileManager.assemble.processPreset'),
    filament: t('fileManager.assemble.filamentPreset'),
  };
  return (
    <div className="rounded-lg border border-bambu-dark-tertiary p-3 space-y-2" data-testid={`assemble-target-${index}`}>
      <div className="flex items-center justify-between">
        <span className="text-sm text-white">
          {t('fileManager.assemble.targetTitle', { number: index + 1 })}
          {info.data?.model ? <span className="text-bambu-gray"> – {info.data.model}</span> : null}
        </span>
        {removable && (
          <button
            type="button"
            className="p-1 text-bambu-gray hover:text-red-400"
            onClick={onRemove}
            aria-label={t('fileManager.assemble.removeTarget', { number: index + 1 })}
          >
            <Trash2 className="w-4 h-4" />
          </button>
        )}
      </div>
      <PipelineSelect
        onApply={(set) => {
          const out = onApplySet(set);
          if (bed.applyFromSet(set.bed_type).result === 'applied') out.changed.push(t('slice.bedType.label'));
          setApplied({ name: out.name, changed: out.changed });
          setUnresolved(out.unresolved);
        }}
        applied={applied}
        unresolved={unresolved}
        save={{
          canSave,
          pending: save.isPending,
          onSave: (name) => {
            const { printer, process, filament } = refs;
            if (!canSave || !printer || !process || !filament) return Promise.reject(new Error(t('slice.allPresetsRequired')));
            return save.mutateAsync({
              name,
              printer_preset: printer,
              process_preset: process,
              filament_presets: [filament],
              bed_type: bed.value,
            });
          },
        }}
      />
      <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
        {SLOTS.map((slot) => (
          <PresetSelect
            key={slot}
            label={labels[slot]}
            field={fields[slot]}
            value={refs[slot]}
            slicer={slicer}
            gone={gone[slot]}
            onShowAll={showAll}
            onChange={(ref) => pick(slot, ref)}
          />
        ))}
        <BedPlateSelect
          value={bed.value}
          onChange={(plate) => {
            clearAppliedSet();
            bed.choose(plate);
          }}
          slicer={slicer}
          note={bed.note}
          disabled={slicer === null}
        />
        {nozzles.length > 1 && (
          <label className="block text-xs text-bambu-gray">
            <span className="block mb-1">{t('fileManager.assemble.nozzle')}</span>
            <Select
              className="w-full"
              value={String(target.nozzle)}
              onChange={(event) => onNozzle(Number(event.target.value))}
              aria-label={t('fileManager.assemble.nozzleFor', { number: index + 1 })}
            >
              {nozzles.map((nozzle) => (
                <option key={nozzle.index} value={nozzle.index}>
                  {nozzles.length === 2
                    ? t(nozzle.index === 1 ? 'fileManager.assemble.nozzleLeft' : 'fileManager.assemble.nozzleRight')
                    : t('fileManager.assemble.nozzleNumber', { number: nozzle.index })}
                </option>
              ))}
            </Select>
          </label>
        )}
      </div>
      {presetGone && (
        <p className="text-xs text-amber-400 flex items-center gap-1">
          <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
          {t('fileManager.assemble.presetGone')}
        </p>
      )}
      {info.error instanceof ApiError && (
        <p className="text-xs text-amber-400 flex items-center gap-1">
          <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
          {info.error.message}
        </p>
      )}
    </div>
  );
}

function PartEditor({
  part,
  index,
  gone = false,
  onChange,
  onRemove,
}: {
  part: PartRow;
  index: number;
  gone?: boolean;
  onChange: (next: PartRow) => void;
  /** Given where a part may leave the project: an order's, but its last one. */
  onRemove?: () => void;
}) {
  const { t } = useTranslation();
  const clamp = (value: number) => Math.min(MAX_COPIES, Math.max(1, Math.round(value) || 1));
  return (
    // Below `sm` a part is a wrapping block (name, then copies and fill, then
    // orientation): four table columns do not fit a phone. The explicit roles
    // keep it a table for assistive tech whatever the display.
    <tr
      role="row"
      className="border-t border-bambu-dark-tertiary flex flex-wrap items-center gap-x-3 gap-y-2 py-2 sm:table-row sm:py-0"
      data-testid={`assemble-part-${index}`}
    >
      <td role="cell" className="block w-full sm:table-cell sm:w-auto sm:py-2 sm:pr-2 text-sm text-white break-all">
        {part.name}
        {gone && <span className="block text-xs text-red-300">{t('prepare.gone')}</span>}
      </td>
      {part.perKit !== undefined && (
        <td role="cell" className="block sm:table-cell sm:py-2 sm:pr-2 text-sm text-bambu-gray whitespace-nowrap">
          <span className="sm:hidden">{t('prepare.perKit')}: </span>
          <span data-testid="per-kit">{part.perKit}</span>
        </td>
      )}
      <td role="cell" className="block sm:table-cell sm:py-2 sm:pr-2">
        <div className="flex items-center gap-1">
          <button
            type="button"
            className="p-1.5 rounded bg-bambu-dark border border-bambu-dark-tertiary text-white disabled:opacity-40"
            onClick={() => onChange({ ...part, quantity: clamp(part.quantity - 1) })}
            disabled={part.fill || part.quantity <= 1}
            aria-label={t('fileManager.assemble.fewer', { name: part.name })}
          >
            <Minus className="w-3 h-3" />
          </button>
          <NumberInput
            min={1}
            max={MAX_COPIES}
            className={`${INPUT} w-20 text-center disabled:opacity-40`}
            value={part.fill ? null : part.quantity}
            disabled={part.fill}
            onChange={(v) => onChange({ ...part, quantity: clamp(v) })}
            fallback={1}
            aria-label={t('fileManager.assemble.quantityOf', { name: part.name })}
          />
          <button
            type="button"
            className="p-1.5 rounded bg-bambu-dark border border-bambu-dark-tertiary text-white disabled:opacity-40"
            onClick={() => onChange({ ...part, quantity: clamp(part.quantity + 1) })}
            disabled={part.fill || part.quantity >= MAX_COPIES}
            aria-label={t('fileManager.assemble.more', { name: part.name })}
          >
            <Plus className="w-3 h-3" />
          </button>
        </div>
      </td>
      <td role="cell" className="block sm:table-cell sm:py-2 sm:pr-2">
        <label className="flex items-center gap-2 text-sm text-white whitespace-nowrap">
          <input
            type="checkbox"
            checked={part.fill}
            onChange={(event) => onChange({ ...part, fill: event.target.checked })}
            aria-label={t('fileManager.assemble.fillOf', { name: part.name })}
          />
          {t('fileManager.assemble.fill')}
        </label>
      </td>
      <td role="cell" className="block w-full sm:table-cell sm:w-auto sm:py-2">
        <Select
          value={part.orientation}
          onChange={(event) => onChange({ ...part, orientation: event.target.value as PartRow['orientation'] })}
          aria-label={t('fileManager.assemble.orientationOf', { name: part.name })}
        >
          {ORIENTATIONS.map((orientation) => (
            <option key={orientation} value={orientation}>
              {t(`fileManager.assemble.orientation.${orientation}`)}
            </option>
          ))}
        </Select>
      </td>
      {onRemove && (
        <td role="cell" className="block sm:table-cell sm:py-2 sm:pl-2">
          <button
            type="button"
            className="p-1 text-bambu-gray hover:text-red-400"
            onClick={onRemove}
            aria-label={t('prepare.remove', { name: part.name })}
          >
            <Trash2 className="w-4 h-4" />
          </button>
        </td>
      )}
    </tr>
  );
}

/** An order's group with what is asked of it; its infill waits for the slicer's own list. */
const openedForm = (from: OrderAssembly): AssembleForm => ({
  ...orderForm(from),
  processOverrides: overridesOf(from.group.params, []),
});

function progressLine(t: ReturnType<typeof useTranslation>['t'], progress: AssemblyProgress | null): string {
  if (!progress) return t('fileManager.assemble.progress.preparing');
  if (progress.stage === 'waiting') {
    return t('fileManager.assemble.progress.waiting', { position: progress.position ?? 1 });
  }
  if (progress.stage === 'converting') {
    return t('fileManager.assemble.progress.converting', {
      file: progress.convert ?? 1,
      files: progress.convert_count ?? 1,
    });
  }
  if (progress.stage === 'packing') {
    if (!progress.printer_count) return t('fileManager.assemble.progress.starting');
    const where = { printer: (progress.printer_index ?? 0) + 1, printers: progress.printer_count };
    if (progress.search_best_plates) {
      return t('fileManager.assemble.searchProgress', {
        ...where, copies: progress.search_best_copies ?? 0, plates: progress.search_best_plates,
      });
    }
    // a filled plate has no number to reach: the packer's own ceiling is not a total to show
    return progress.fill_part != null
      ? t('fileManager.assemble.progress.filling', { ...where, placed: progress.placed ?? 0 })
      : t('fileManager.assemble.progress.packing', { ...where, placed: progress.placed ?? 0, total: progress.total ?? 0 });
  }
  return t(`fileManager.assemble.progress.${progress.stage}`);
}

function reasonText(t: ReturnType<typeof useTranslation>['t'], reason: string, args?: Record<string, string | number>): string {
  return t(`fileManager.assemble.reason.${reason}`, {
    defaultValue: t('fileManager.assemble.reason.unknown', { reason }),
    ...args,
  });
}

function PrinterSummary({
  row,
  partNames,
  onOpenFile,
  onSliceFile,
}: {
  row: AssemblyPrinterResult;
  partNames: string[];
  onOpenFile?: (fileId: number) => void;
  onSliceFile?: (fileId: number, name: string) => void;
}) {
  const { t } = useTranslation();
  const good = row.status === 'ok';
  return (
    <div className="rounded-lg border border-bambu-dark-tertiary p-3 space-y-2" data-testid="assemble-summary-row">
      <div className="flex items-center gap-2 text-sm text-white">
        {good ? (
          <CheckCircle2 className="w-4 h-4 text-bambu-green shrink-0" />
        ) : (
          <XCircle className="w-4 h-4 text-red-400 shrink-0" />
        )}
        <span>{row.model ? `${row.model} – ${row.label}` : row.label}</span>
      </div>
      {!good && (
        <div className="text-sm text-red-300">
          <p>
            {reasonText(t, row.reason, row.reason_args)}
            {row.detail ? `: ${row.detail}` : ''}
          </p>
          {row.parts.length > 0 && (
            <ul className="list-disc ml-5 mt-1">
              {row.parts.map((part) => (
                <li key={part.index}>
                  {part.name} – {reasonText(t, part.reason)}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {row.files.length > 0 && (
        <ul className="text-sm space-y-1">
          {row.files.map((file) => (
            <li key={file.library_file_id}>
              <span className="flex items-start justify-between gap-3">
                {onOpenFile ? (
                  <button
                    type="button"
                    className="text-bambu-green hover:underline text-left break-all"
                    onClick={() => onOpenFile(file.library_file_id)}
                  >
                    {file.name}
                  </button>
                ) : (
                  <span className="text-white break-all">{file.name}</span>
                )}
                {onSliceFile && (
                  <button
                    type="button"
                    className="shrink-0 inline-flex items-center gap-1.5 rounded-md border border-bambu-dark-tertiary px-2 py-1 text-xs text-white hover:border-bambu-gray transition-colors"
                    aria-label={t('fileManager.assemble.sliceFile', { name: file.name })}
                    onClick={() => onSliceFile(file.library_file_id, file.name)}
                  >
                    <Cog className="w-3.5 h-3.5" />
                    {t('slice.action')}
                  </button>
                )}
              </span>
              {file.fallback_reason && (
                <span className="block text-xs text-amber-400">
                  {t(`fileManager.assemble.fallback.${file.fallback_reason}`, {
                    defaultValue: t('fileManager.assemble.fallback.other'),
                  })}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {row.plates.length > 0 && (
        <div className="grid grid-cols-2 md:grid-cols-3 gap-2">
          {row.plates.map((plate) => (
            <figure key={plate.plate} className="rounded bg-bambu-dark p-2">
              {plate.picture && (
                <img
                  src={plate.picture}
                  alt={t('fileManager.assemble.plateAlt', { number: plate.plate + 1 })}
                  className="w-full rounded"
                />
              )}
              <figcaption className="mt-1 text-xs text-bambu-gray">
                <span className="text-white">{t('fileManager.assemble.plate', { number: plate.plate + 1 })}</span>
                {Object.entries(plate.counts).map(([part, copies]) => (
                  <span key={part} className="block">
                    {plate.fill
                      ? `${partNames[Number(part)] ?? part} – ${t('fileManager.assemble.perPlate', { count: copies })}`
                      : `${partNames[Number(part)] ?? part} × ${copies}`}
                  </span>
                ))}
              </figcaption>
            </figure>
          ))}
        </div>
      )}
    </div>
  );
}

export function AssembleProjectModal({
  mode,
  onClose,
  onOpenFile,
  onSliceFile,
  onStarted,
  onRefused,
}: AssembleProjectModalProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { trackJob } = useSliceJobTracker();
  const relayout = mode.kind === 'relayout';
  const order = mode.kind === 'order' ? mode.from : null;

  // The family's catalogue, filters and choice state (spec slicing-setup §7.3).
  const slicer = useSlicerChoice(null, { catalogueOnly: true });
  const catalogue = usePresetCatalogue({ slicer: slicer.forPresets });
  const filters = usePresetFilters({ source: true, farmModels: true, loaded: true });
  const choices = useChoiceFields<string>();
  const printerModels = useQuery({ queryKey: ['slicerPrinterModels'], queryFn: api.getPrinterModels });
  const models = useMemo(() => printerModels.data ?? {}, [printerModels.data]);
  const record = useQuery({
    queryKey: ['assemblyRecord', relayout ? mode.fileId : null],
    queryFn: () => api.getAssemblyRecord((mode as { fileId: number }).fileId),
    enabled: relayout,
    retry: false,
  });

  const [form, setForm] = useState<AssembleForm | null>(() =>
    mode.kind === 'new' ? initialForm(mode.files) : mode.kind === 'order' ? openedForm(mode.from) : null,
  );
  const [seeded, setSeeded] = useState(false);
  const [jobId, setJobId] = useState<number | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [finished, setFinished] = useState<AssemblyJobState | null>(null);

  // A re-layout's form is the record's; a new one's first target gets its presets once they are listed.
  useEffect(() => {
    if (relayout && record.data && form === null) setForm(formFromRecord(record.data));
  }, [relayout, record.data, form]);
  // Every change goes through the current form, never the one a handler closed over: two rows may report in
  // one commit (each printer's nozzle answer), and the second must not undo the first.
  const update = (change: (current: AssembleForm) => AssembleForm) =>
    setForm((current) => (current ? change(current) : current));
  const data = catalogue.data;
  const parentsBySource = useMemo(() => buildParentsBySource(data), [data]);
  const modelsSettled = printerModels.isFetched || printerModels.isError;
  const refsOf = (rowKey: string): Record<RowSlot, PresetRef | null> => ({
    printer: choices.get(fieldKey(rowKey, 'printer')).ref,
    process: choices.get(fieldKey(rowKey, 'process')).ref,
    filament: choices.get(fieldKey(rowKey, 'filament')).ref,
  });
  const goneOf = (rowKey: string): Record<RowSlot, boolean> => ({
    printer: choices.get(fieldKey(rowKey, 'printer')).gone,
    process: choices.get(fieldKey(rowKey, 'process')).gone,
    filament: choices.get(fieldKey(rowKey, 'filament')).gone,
  });
  const wanted: Wanted = order
    ? {
        nozzles: order.group.params?.nozzles ?? [],
        materials: order.line.material !== null ? [order.line.material] : (order.group.params?.materials ?? []),
      }
    : NOTHING_WANTED;
  const seedRow = (rowKey: string, d: UnifiedPresetsResponse, printer: PresetRef | null = null) => {
    const picks = defaultsFor(d, printer, models, wanted);
    for (const slot of SLOTS) choices.dispatch(fieldKey(rowKey, slot), { kind: 'reset', pick: picks[slot] }, POLICY[slot]);
  };

  // The infill of an order's group, by the slicer's own list: the list comes later, and another slicer has another.
  const infillWord = order?.group.params?.infill_type ?? null;
  const processData = useSlicerProcessData(infillWord !== null ? slicer.forPresets : null);
  const pattern = useMemo(() => {
    if (infillWord === null || slicer.forPresets === null || processData.failed) return null;
    const option = processData.data?.schema.sparse_infill_pattern;
    if (!processData.data) return undefined;
    const offered = option ? offeredChoices(slicer.forPresets, 'sparse_infill_pattern', option) : null;
    return infillPattern(infillWord, (offered ?? []).map((choice) => choice.value));
  }, [infillWord, slicer.forPresets, processData]);
  const seededPattern = useRef<string | null>(null);
  useEffect(() => {
    const before = seededPattern.current;
    if (pattern === undefined || pattern === before) return;
    seededPattern.current = pattern;
    update((current) => {
      const { sparse_infill_pattern: now, ...rest } = current.processOverrides ?? {};
      // one a person set or took away stays theirs
      if ((now ?? null) !== before) return current;
      return { ...current, processOverrides: pattern === null ? rest : { ...rest, sparse_infill_pattern: pattern } };
    });
  }, [pattern]);

  // The first picks of a new form, or a re-layout's record (origin 'record'),
  // once both the form and the catalogue are in — whichever came first. A
  // record ref the listing lacks blocks its row until it returns or a person
  // picks (spec R6).
  const seenData = useRef<UnifiedPresetsResponse | undefined>(undefined);
  useEffect(() => {
    // wait for the printer-model registry too: without it nothing is known to suit the printer
    if (seeded || !data || !form || !modelsSettled || pattern === undefined) return;
    setSeeded(true);
    seenData.current = data;
    for (const target of form.targets) {
      if (!relayout) {
        const start = mode.kind === 'order' ? mode.start : undefined;
        const listed = start && findPreset(data, start.printer, 'printer') !== null ? start : null;
        seedRow(target.key, data, listed?.printer);
        if (listed) {
          setNozzle(target.key, listed.nozzle);
          setBedPlate(target.key, listed.bedType);
        }
        continue;
      }
      for (const slot of SLOTS) {
        const ref = target[slot];
        choices.dispatch(
          fieldKey(target.key, slot),
          { kind: 'seed', ref, origin: 'record', listed: ref !== null && findPreset(catalogue.rawData ?? data, ref, slot) !== null },
          POLICY[slot],
        );
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seeded, data, form, relayout, modelsSettled, pattern]);

  // A new listing (a refresh): an automatic pick that left it is made again;
  // a chosen or recorded ref that left it blocks its row, and is restored when
  // it is listed again.
  useEffect(() => {
    if (!seeded || !data || !form || seenData.current === data) return;
    seenData.current = data;
    const raw = catalogue.rawData ?? data;
    for (const target of form.targets) {
      choices.dispatch(
        fieldKey(target.key, 'printer'),
        {
          kind: 'refresh',
          listed: (r) => findPreset(raw, r, 'printer') !== null,
          usable: (r) => findPreset(data, r, 'printer') !== null,
          repick: () => defaultsFor(data, null, models, wanted).printer,
        },
        POLICY.printer,
      );
      const printer = refsOf(target.key).printer;
      const picks = () => defaultsFor(data, printer, models, wanted);
      for (const slot of ['process', 'filament'] as const) {
        choices.dispatch(
          fieldKey(target.key, slot),
          {
            kind: 'refresh',
            listed: (r) => findPreset(raw, r, slot) !== null,
            usable: usableFor(data, slot, printer, models),
            repick: () => picks()[slot],
          },
          POLICY[slot],
        );
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seeded, data]);

  // A pick by hand. A new printer: the row's automatic process and filament
  // follow it, a process or filament chosen by hand stays (R6), the nozzle
  // starts over.
  const pickInRow = (rowKey: string, slot: RowSlot, ref: PresetRef | null) => {
    const before = choices.get(fieldKey(rowKey, slot)).ref;
    choices.dispatch(fieldKey(rowKey, slot), { kind: 'personPicked', ref }, POLICY[slot]);
    if (slot === 'printer') followPrinter(rowKey, before?.source !== ref?.source);
  };
  // The row's printer changed — by hand or by a saved set, as Slice and
  // calibration follow every printer change: its automatic process and
  // filament are re-checked, a choice made by hand or by the set stays, the
  // nozzle starts over.
  const followPrinter = (rowKey: string, sourceChanged: boolean) => {
    if (!data) return;
    const printer = choices.get(fieldKey(rowKey, 'printer')).ref;
    const picks = defaultsFor(data, printer, models, wanted);
    for (const s of ['process', 'filament'] as const) {
      choices.dispatch(
        fieldKey(rowKey, s),
        {
          kind: 'printerChanged',
          usable: sourceChanged ? () => false : usableFor(data, s, printer, models),
          repick: () => picks[s],
        },
        POLICY[s],
      );
    }
    update((current) => ({
      ...current,
      targets: current.targets.map((target) => (target.key === rowKey ? { ...target, nozzle: 1 } : target)),
    }));
  };
  // Apply preset refs to one row. The row's bed plate uses the shared picker.
  const applySetInRow = (rowKey: string, set: SlicerPipeline) => {
    const changed: string[] = [];
    const unresolved: string[] = [];
    if (!data) return { name: set.name, changed, unresolved };
    const out = applyPipeline(set, data, { printer: true, process: true, plate: false, filaments: 'first' }, null, 1);
    const labels: Record<RowSlot, string> = {
      printer: t('fileManager.assemble.printerPreset'),
      process: t('fileManager.assemble.processPreset'),
      filament: t('fileManager.assemble.filamentPreset'),
    };
    const entries: [RowSlot, (typeof out)['printer']][] = [
      ['printer', out.printer],
      ['process', out.process],
      ['filament', out.filaments[0] ?? null],
    ];
    const previousPrinterSource = refsOf(rowKey).printer?.source;
    for (const [slot, entry] of entries) {
      if (entry === null) continue;
      if ('unresolved' in entry) {
        unresolved.push(labels[slot]);
        continue;
      }
      const before = choices.get(fieldKey(rowKey, slot)).ref;
      if (before?.source !== entry.ref.source || before?.id !== entry.ref.id) changed.push(labels[slot]);
      choices.dispatch(fieldKey(rowKey, slot), { kind: 'pipelineApplied', ref: entry.ref }, POLICY[slot]);
    }
    if (changed.includes(labels.printer)) followPrinter(rowKey, previousPrinterSource !== refsOf(rowKey).printer?.source);
    return { name: set.name, changed, unresolved };
  };
  const removeRow = (rowKey: string) => {
    for (const slot of SLOTS) choices.forget(fieldKey(rowKey, slot));
    update((current) => ({ ...current, targets: current.targets.filter((target) => target.key !== rowKey) }));
  };
  const addRow = () => {
    if (!data) return;
    const row = emptyTarget();
    update((current) => ({ ...current, targets: [...current.targets, row] }));
    seedRow(row.key, data);
  };
  const setNozzle = (rowKey: string, nozzle: number) =>
    update((current) => ({
      ...current,
      targets: current.targets.map((target) => (target.key === rowKey ? { ...target, nozzle } : target)),
    }));
  const setBedPlate = (rowKey: string, bedType: BedType) =>
    update((current) => ({
      ...current,
      targets: current.targets.map((target) => (target.key === rowKey ? { ...target, bedType } : target)),
    }));

  // What is validated and sent: the form with each row's current choices.
  const effectiveForm: AssembleForm | null = form
    ? { ...form, targets: form.targets.map((target) => ({ ...target, ...refsOf(target.key) })) }
    : null;
  // the same queries the rows show their warning from: a printer preset that cannot be used blocks the button
  const printerInfos = useQueries({
    queries: (effectiveForm?.targets ?? []).map((target) => printerInfoQuery(target.printer)),
  });
  // What the printers make of the layer the order asks for; one whose answer is not here yet is not judged.
  const reaches: LayerReach[] = !order
    ? []
    : (effectiveForm?.targets ?? []).flatMap((target, index) => {
        const info = printerInfos[index].data;
        const nozzle = info?.nozzles.find((one) => one.index === target.nozzle);
        if (!info || !nozzle) return [];
        return {
          label: info.model ?? (data && findPreset(data, target.printer, 'printer')?.name) ?? '',
          nozzle: String(nozzle.diameter ?? '?'),
          min: nozzle.min_layer ?? null,
          max: nozzle.max_layer ?? null,
        };
      });
  const issues = effectiveForm ? validate(effectiveForm, reaches) : [];
  const layer = form?.processOverrides?.layer_height;
  const refusedLayer = issues.includes('layer') ? layerIssue(layer, reaches) : null;
  const [layersTaken, setLayersTaken] = useState(0);
  const takeLayer = (layer_height: number) => {
    update((current) => ({ ...current, processOverrides: { ...current.processOverrides, layer_height } }));
    setLayersTaken((count) => count + 1);
  };
  // The plan compares the line's material with the plate's to the letter; a preset without one is not judged.
  const lineMaterial = order?.line.material ?? null;
  const otherMaterial =
    lineMaterial !== null &&
    data !== undefined &&
    (effectiveForm?.targets ?? []).some((target) => {
      const material = findPreset(data, target.filament, 'filament')?.filament_type?.trim();
      return Boolean(material) && material?.toUpperCase() !== lineMaterial.toUpperCase();
    });
  const printerUnusable =
    printerInfos.some((info) => info.isError) ||
    (form?.targets ?? []).some((target) => SLOTS.some((slot) => goneOf(target.key)[slot]));
  const allPresetsListed = slicer.forPresets !== null && data != null && effectiveForm != null && effectiveForm.targets.every((target) =>
    SLOTS.every((slot) => findPreset(data, target[slot], slot) !== null),
  );
  const submit = useMutation({
    mutationFn: () => {
      if (!allPresetsListed) throw new Error(t('slice.allPresetsRequired'));
      return relayout
        ? api.relayoutFile(mode.fileId, toRelayoutRequest(effectiveForm as AssembleForm, slicer.forPresets))
        : api.assembleProject(toRequest(effectiveForm as AssembleForm, slicer.forPresets));
    },
    onMutate: () => setSubmitError(null),
    onSuccess: (job) => {
      setJobId(job.job_id);
      const first = effectiveForm?.targets[0];
      if (first?.printer) onStarted?.({ printer: first.printer, bedType: first.bedType, nozzle: first.nozzle });
    },
    onError: (error) => {
      setSubmitError(error instanceof ApiError ? error.message : t('fileManager.assemble.submitFailed'));
      onRefused?.();
    },
  });

  const job = useQuery({
    queryKey: ['assemblyJob', jobId],
    queryFn: () => api.getAssemblyJob(jobId as number),
    enabled: jobId !== null && finished === null,
    refetchInterval: POLL_MS,
    retry: false,
  });
  useEffect(() => {
    const state = job.data;
    if (state && (state.status === 'completed' || state.status === 'failed') && finished === null) {
      setFinished(state);
      invalidateMadeFiles(queryClient);
    }
  }, [job.data, finished, queryClient]);

  const stop = useMutation({ mutationFn: () => api.cancelSliceJob(jobId as number) });
  const finishSearch = useMutation({ mutationFn: () => api.finishAssemblySearch(jobId as number) });
  const resetFinishSearch = finishSearch.reset;
  useEffect(() => { resetFinishSearch(); }, [jobId, resetFinishSearch]);
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (jobId === null || finished !== null) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [jobId, finished]);

  const phase: 'form' | 'running' | 'summary' = finished ? 'summary' : jobId !== null ? 'running' : 'form';
  const close = () => {
    // closing does not stop the job: the tracker's toast takes it from here
    if (phase === 'running' && jobId !== null && form) trackJob(jobId, 'assembly', form.name);
    onClose();
  };

  const setPart = (index: number, next: PartRow) =>
    update((current) => ({ ...current, parts: current.parts.map((part, i) => (i === index ? next : part)) }));

  const removePart = (index: number) =>
    update((current) => ({ ...current, parts: current.parts.filter((_, i) => i !== index) }));
  const setKits = (kits: number) =>
    update((current) => {
      const next = withKits(current, kits);
      return order && !next.named ? { ...next, name: projectName(order, next.kits ?? 1) } : next;
    });

  const title = relayout
    ? t('fileManager.assemble.relayoutTitle')
    : order
      ? t('prepare.title', { order: order.orderCode, product: projectName(order, 1) })
      : t('fileManager.assemble.title');
  const result: AssemblyJobResult | undefined = finished?.result;
  // Said once, however many printers and plates the project was written for.
  const notJoined = new Set(result?.printers.flatMap((row) => row.files.map((file) => file.product)));
  const canceled = finished?.status === 'failed' && finished.error_status === 499;

  let body;
  let footer;
  let asks;
  if (phase === 'summary') {
    const partNames = form ? form.parts.map((part) => part.name) : [];
    body = (
      <div className="space-y-3" data-testid="assemble-summary">
        {canceled && <p className="text-sm text-amber-400">{t('fileManager.assemble.stopped')}</p>}
        {finished?.status === 'failed' && !canceled && (
          <p className="text-sm text-red-300">{finished.error_detail || t('fileManager.assemble.failed')}</p>
        )}
        {result && result.outcome === 'failed' && (
          <div className="text-sm text-red-300">
            <p>{reasonText(t, result.reason)}</p>
            {result.parts.length > 0 && (
              <ul className="list-disc ml-5 mt-1">
                {result.parts.map((part) => (
                  <li key={part.index}>
                    {part.name} – {reasonText(t, part.reason)}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        {result && result.outcome === 'ok' && result.printers.every((row) => row.status === 'ok') && (
          <p className="text-sm text-bambu-green">{t('fileManager.assemble.done')}</p>
        )}
        {result && result.outcome === 'ok' && result.printers.some((row) => row.status !== 'ok') && (
          <p className="text-sm text-amber-400">{t('fileManager.assemble.doneInPart')}</p>
        )}
        {(['no_right', 'gone', 'failed'] as const)
          .filter((said) => notJoined.has(said))
          .map((said) => (
            <p key={said} className="text-sm text-amber-400">
              {t(`prepare.notJoined.${said}`)}
            </p>
          ))}
        {result?.printers.map((row, index) => (
          <PrinterSummary
            key={index}
            row={row}
            partNames={partNames}
            onOpenFile={onOpenFile}
            onSliceFile={onSliceFile}
          />
        ))}
        {result && result.trashed.length > 0 && (
          <p className="text-xs text-bambu-gray">{t('fileManager.assemble.trashed', { count: result.trashed.length })}</p>
        )}
        {result && result.removed.length > 0 && (
          <p className="text-xs text-bambu-gray">{t('fileManager.assemble.removed', { count: result.removed.length })}</p>
        )}
        {result && result.kept.length > 0 && (
          <p className="text-xs text-amber-400">{t('fileManager.assemble.kept', { count: result.kept.length })}</p>
        )}
      </div>
    );
    footer = (
      <>
        <Button
          variant="secondary"
          onClick={() => {
            // Keep the form, retire the old poll and clear cached mutation state.
            setJobId(null);
            setFinished(null);
            setSubmitError(null);
            submit.reset();
            stop.reset();
            update((current) => ({ ...current, trashPrevious: false }));
          }}
        >
          {t('fileManager.assemble.editAndRetry')}
        </Button>
        <Button variant="primary" onClick={onClose}>
          {t('common.close')}
        </Button>
      </>
    );
  } else if (phase === 'running') {
    body = (
      <div className="flex flex-col items-center gap-3 py-8" data-testid="assemble-running">
        <Loader2 className="w-8 h-8 animate-spin text-bambu-green" />
        <p className="text-sm text-white" role="status">
          {progressLine(t, job.data?.progress ?? null)}
        </p>
        {job.data?.progress?.search_best_plates ? (
          <p className="text-xs text-bambu-gray">
            {t('fileManager.assemble.searchElapsed', {
              seconds: Math.max(0, Math.floor((now - Date.parse(job.data.started_at ?? job.data.created_at)) / 1000)),
            })}
          </p>
        ) : null}
        {(finishSearch.isSuccess || job.data?.finish_requested) && (
          <p className="text-sm text-bambu-green">{t('fileManager.assemble.finishingSearch')}</p>
        )}
        {finishSearch.error instanceof ApiError && (
          <p className="text-sm text-amber-400" role="alert">{finishSearch.error.message}</p>
        )}
        {job.isError ? (
          <p className="text-sm text-red-300" role="alert">
            {t('fileManager.assemble.pollFailed')}
          </p>
        ) : (
          <p className="text-xs text-bambu-gray">{t('fileManager.assemble.runsInBackground')}</p>
        )}
        {stop.error instanceof ApiError && (
          <p className="text-sm text-amber-400" role="alert">
            {stop.error.message}
          </p>
        )}
      </div>
    );
    footer = (
      <>
        <Button variant="secondary" onClick={close}>
          {t('common.close')}
        </Button>
        {job.data?.progress?.search_best_plates && job.data.progress.stage === 'packing' ? (
          <Button variant="primary" onClick={() => finishSearch.mutate()}
            disabled={finishSearch.isPending || finishSearch.isSuccess || job.data.finish_requested}>
            {t('fileManager.assemble.finishSearch')}
          </Button>
        ) : null}
        <Button
          variant="danger"
          onClick={() => stop.mutate()}
          disabled={stop.isPending || stop.isSuccess || job.data?.progress?.stage === 'publishing'}
        >
          {t('fileManager.assemble.stop')}
        </Button>
      </>
    );
  } else if (relayout && record.error) {
    body = (
      <p className="text-sm text-red-300">
        {record.error instanceof ApiError ? record.error.message : t('fileManager.assemble.recordFailed')}
      </p>
    );
    footer = (
      <Button variant="secondary" onClick={onClose}>
        {t('common.close')}
      </Button>
    );
  } else if (!form || !data || (order && !seeded)) {
    body = (
      <div className="flex justify-center py-8">
        <Loader2 className="w-6 h-6 animate-spin text-bambu-gray" />
      </div>
    );
    footer = (
      <Button variant="secondary" onClick={onClose}>
        {t('common.cancel')}
      </Button>
    );
  } else {
    body = (
      <div className="space-y-5">
        <section>
          <h3 className="text-sm font-medium text-white mb-2">{t('fileManager.assemble.parts')}</h3>
          {order && <FilesOfGroup from={order} form={form} />}
          {order && <KitsField form={form} onKits={setKits} />}
          <table role="table" className="w-full block sm:table">
            <thead role="rowgroup" className="hidden sm:table-header-group">
              <tr role="row" className="text-left text-xs text-bambu-gray">
                <th role="columnheader" className="font-normal pb-1">{t('fileManager.assemble.part')}</th>
                {form.kits !== undefined && <th role="columnheader" className="font-normal pb-1">{t('prepare.perKit')}</th>}
                <th role="columnheader" className="font-normal pb-1">{t('fileManager.assemble.quantity')}</th>
                <th role="columnheader" className="font-normal pb-1" />
                <th role="columnheader" className="font-normal pb-1">{t('fileManager.assemble.orientationLabel')}</th>
                {order && <th role="columnheader" className="font-normal pb-1" />}
              </tr>
            </thead>
            <tbody role="rowgroup" className="block sm:table-row-group">
              {form.parts.map((part, index) => (
                <PartEditor
                  key={order ? rowKey(part) : index}
                  part={part}
                  index={index}
                  gone={order !== null && isGone(order, part)}
                  onChange={(next) => setPart(index, next)}
                  onRemove={order && form.parts.length > 1 ? () => removePart(index) : undefined}
                />
              ))}
            </tbody>
          </table>
          {issues.includes('copies') && (
            <p className="mt-1 text-xs text-red-300">{t('fileManager.assemble.issue.copies', { max: MAX_COPIES })}</p>
          )}
          {issues.includes('files') && <p className="mt-1 text-xs text-red-300">{t('prepare.issue.files', { max: MAX_PARTS })}</p>}
          {issues.includes('size') && <p className="mt-1 text-xs text-red-300">{t('prepare.issue.size')}</p>}
          {order && (
            <FilesToAdd
              from={order}
              form={form}
              onAdd={(row) => update((current) => ({ ...current, parts: [...current.parts, row] }))}
            />
          )}
        </section>

        <section className="space-y-2">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-medium text-white">{t('fileManager.assemble.targets')}</h3>
            <Button
              variant="secondary"
              size="sm"
              onClick={addRow}
              disabled={form.targets.length >= MAX_TARGETS}
            >
              <Plus className="w-4 h-4 mr-1" />
              {t('fileManager.assemble.addTarget')}
            </Button>
          </div>
          <p className="text-xs text-bambu-gray">{t('fileManager.assemble.targetsHint')}</p>
          {/* Once, above the rows (spec §7.3). */}
          <SlicerChoice value={slicer.forPresets} onChange={slicer.choose} catalogueOnly />
          <PresetListStatus catalogue={catalogue} />
          <PresetFilters filters={filters} parts={{ source: true, farmModels: true, loaded: true }} />
          {form.targets.map((target, index) => (
            <TargetEditor
              key={target.key}
              target={target}
              index={index}
              data={data}
              models={models}
              refs={refsOf(target.key)}
              slicer={slicer.forPresets}
              gone={goneOf(target.key)}
              filters={filters}
              parentsBySource={parentsBySource}
              removable={form.targets.length > 1}
              onPick={(slot, ref) => pickInRow(target.key, slot, ref)}
              onApplySet={(set) => applySetInRow(target.key, set)}
              onBedPlate={(bed) => setBedPlate(target.key, bed)}
              onNozzle={(nozzle) => setNozzle(target.key, nozzle)}
              onRemove={() => removeRow(target.key)}
            />
          ))}
          {otherMaterial && (
            <p className="text-xs text-amber-400 flex items-center gap-1">
              <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
              {t('prepare.lineMaterial', { material: lineMaterial })}
            </p>
          )}
        </section>

        {issues.includes('process') && <p role="alert" className="text-sm text-red-300">{t('batchProcess.invalid')}</p>}
        <BatchProcessPanel revision={layersTaken} slicer={slicer.forPresets} values={form.processOverrides ?? {}} onChange={(processOverrides) => update((current) => ({ ...current, processOverrides }))} />
        {order && <AskedOfParts from={order} pattern={pattern} />}

        <section className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <label className="block text-xs text-bambu-gray">
            {t('fileManager.assemble.spacing')}
            <input
              type="text"
              inputMode="decimal"
              className={`${INPUT} w-full mt-1`}
              value={form.spacing}
              onChange={(event) => update((current) => ({ ...current, spacing: event.target.value }))}
              aria-invalid={issues.includes('spacing')}
            />
          </label>
          <label className="block text-xs text-bambu-gray">
            {t('fileManager.assemble.rotation')}
            <Select
              className="w-full mt-1"
              value={String(form.rotationStep)}
              onChange={(event) =>
                update((current) => ({ ...current, rotationStep: Number(event.target.value) as AssembleForm['rotationStep'] }))
              }
            >
              {ROTATION_STEPS.map((step) => (
                <option key={step} value={step}>
                  {t(`fileManager.assemble.rotationStep.${step}`)}
                </option>
              ))}
            </Select>
          </label>
          <div className="md:col-span-2">
            <div className="flex items-center justify-between gap-3 text-sm text-white">
              <span>{t('fileManager.assemble.straighten')}</span>
              <Toggle
                checked={form.straighten && canStraighten(form.rotationStep)}
                onChange={(straighten) => update((current) => ({ ...current, straighten }))}
                disabled={!canStraighten(form.rotationStep)}
                label={t('fileManager.assemble.straighten')}
                describedBy="assemble-straighten-help"
              />
            </div>
            <p id="assemble-straighten-help" className="mt-1 text-xs text-bambu-gray">
              {t(canStraighten(form.rotationStep) ? 'fileManager.assemble.straightenHelp' : 'fileManager.assemble.straightenOff')}
            </p>
          </div>
          <div className="flex items-center justify-between gap-3 text-sm text-white">
            <span>{t('fileManager.assemble.centre')}</span>
            <Toggle
              checked={form.centre}
              onChange={(centre) => update((current) => ({ ...current, centre }))}
              label={t('fileManager.assemble.centre')}
            />
          </div>
          <div className="flex items-center justify-between gap-3 text-sm text-white">
            <span>{t('fileManager.assemble.splitPlates')}</span>
            <Toggle
              checked={form.splitPlates}
              onChange={(splitPlates) => update((current) => ({ ...current, splitPlates }))}
              label={t('fileManager.assemble.splitPlates')}
            />
          </div>
        </section>

        <section className="rounded-lg border border-bambu-green/40 bg-bambu-green/5 p-3 space-y-2">
          <label className="flex items-center gap-2 text-sm text-white font-medium">
            <input type="checkbox" checked={form.longSearch ?? false}
              onChange={(event) => update((current) => ({ ...current, longSearch: event.target.checked }))} />
            {t('fileManager.assemble.longSearch')}
          </label>
          <p className="text-xs text-bambu-gray">{t('fileManager.assemble.longSearchHelp')}</p>
        </section>

        <section className="space-y-2">
          <label className="block text-xs text-bambu-gray">
            {t('fileManager.assemble.name')}
            <input
              type="text"
              maxLength={120}
              className={`${INPUT} w-full mt-1`}
              value={form.name}
              onChange={(event) => update((current) => ({ ...current, name: event.target.value, named: true }))}
              aria-invalid={issues.includes('name')}
            />
          </label>
          {relayout && (
            <label className="flex items-center gap-2 text-sm text-white">
              <input
                type="checkbox"
                checked={form.trashPrevious}
                onChange={(event) => update((current) => ({ ...current, trashPrevious: event.target.checked }))}
              />
              {t('fileManager.assemble.trashPrevious')}
            </label>
          )}
        </section>
      </div>
    );
    // What holds the start back stays in sight, wherever the fields are scrolled to.
    asks = refusedLayer && layer !== undefined && <LayerWarning issue={refusedLayer} layer={layer} onTake={takeLayer} />;
    footer = (
      <>
        <Button variant="secondary" onClick={onClose} disabled={submit.isPending}>
          {t('common.cancel')}
        </Button>
        <Button variant="primary" onClick={() => submit.mutate()} disabled={issues.length > 0 || !allPresetsListed || printerUnusable || submit.isPending}>
          {submit.isPending && <Loader2 className="w-4 h-4 mr-1 animate-spin" />}
          {relayout ? t('fileManager.assemble.relayoutSubmit') : t('fileManager.assemble.submit')}
        </Button>
      </>
    );
  }

  return (
    <Modal
      onClose={close}
      closeDisabled={submit.isPending}
      title={title}
      icon={<LayoutGrid className="w-5 h-5" />}
      size="4xl"
      bodyClassName="p-4"
      subheader={
        relayout ? <p className="px-4 pb-2 text-xs text-bambu-gray break-all">{mode.filename}</p> : undefined
      }
      alert={
        submitError || asks ? (
          <div className="space-y-2 border-t border-bambu-dark-tertiary px-4 py-2">
            {submitError && <p className="text-sm text-red-300" role="alert">{submitError}</p>}
            {asks}
          </div>
        ) : undefined
      }
      footer={footer}
    >
      {body}
    </Modal>
  );
}
