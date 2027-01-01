import { useState, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useQueryClient, useQueries } from '@tanstack/react-query';
import {
  Printer as PrinterIcon,
  Loader2,
  AlertCircle,
  AlertTriangle,
  Check,
  Circle,
  RefreshCw,
  Wand2,
} from 'lucide-react';
import { api, type PrinterStatus } from '../../api/client';
import { getColorName } from '../../utils/colors';
import {
  filterFilamentsByNozzle,
  filamentColorMatches,
  filamentRequirementMatches,
} from '../../utils/amsHelpers';
import type { PrinterSelectorProps } from './types';
import type { PrinterMappingResult, PerPrinterConfig } from '../../hooks/useMultiPrinterFilamentMapping';
import type { FilamentRequirement } from '../../hooks/useFilamentMapping';
import { useSlotSpoolNames, useSlotSpoolSwatches } from '../../hooks/useSlotSpoolNames';
import { SlotPicker } from './SlotPicker';
import { RoutingChannelDetails } from './RoutingChannelDetails';
import { checkedSlotStatus } from './feasibility';
import { handSetSeed } from './mappingIntent';
import { modelCompatibility } from '../../utils/modelCompatibility';
import { comparePrinterNames } from '../../utils/printerLabel';

interface PrinterSelectorWithMappingProps extends PrinterSelectorProps {
  /** Per-printer mapping results (only used when multiple printers selected) */
  printerMappingResults?: PrinterMappingResult[];
  /** Filament requirements for the print */
  filamentReqs?: { filaments: FilamentRequirement[] };
  /** Callback to auto-configure a printer */
  onAutoConfigurePrinter?: (printerId: number) => void;
  /** Callback to update printer config */
  onUpdatePrinterConfig?: (printerId: number, config: Partial<PerPrinterConfig>) => void;
}

/** States where the printer is available to accept a new print */
const AVAILABLE_STATES = new Set(['IDLE', 'FINISH', 'FAILED']);

/**
 * Inline AMS mapping editor for a single printer.
 */
function InlineMappingEditor({
  printerResult,
  filamentReqs,
  onUpdateConfig,
}: {
  printerResult: PrinterMappingResult;
  filamentReqs: FilamentRequirement[];
  onUpdateConfig: (config: Partial<PerPrinterConfig>) => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  // Assigned slots are named after their spool (upstream d5c70477).
  const slotNames = useSlotSpoolNames(printerResult.printerId);
  const slotSwatches = useSlotSpoolSwatches(printerResult.printerId);
  const [isRefreshing, setIsRefreshing] = useState(false);

  const handleSlotChange = (slotId: number, value: string) => {
    if (slotId <= 0) return;

    // Only the person's own choices are manual; the slots nobody touched keep the plan
    // the card showed (the server's), kept beside them (G03 R6-M1, R7-L2). An
    // auto-configured printer has none of its own yet.
    const manual = printerResult.config.autoConfigured ? {} : printerResult.config.manualMappings ?? {};
    const newMappings = { ...manual };
    if (value === '') {
      delete newMappings[slotId];
    } else {
      newMappings[slotId] = parseInt(value, 10);
    }

    onUpdateConfig({
      useDefault: false,
      manualMappings: newMappings,
      seedMapping: handSetSeed(manual, printerResult.config.seedMapping, newMappings, printerResult.finalMapping),
      autoConfigured: false,
    });
  };

  const handleRefresh = async () => {
    setIsRefreshing(true);
    try {
      await api.refreshPrinterStatus(printerResult.printerId);
      await new Promise((r) => setTimeout(r, 500));
      await queryClient.refetchQueries({ queryKey: ['printer-status', printerResult.printerId] });
      await queryClient.invalidateQueries({ queryKey: ['printer-routing-preview'] });
    } finally {
      setIsRefreshing(false);
    }
  };

  // Show the full assignment, not a second per-channel greedy match. In the
  // dialog this is the same server plan used by the verdict and submit path.
  const slotAssignments = filamentReqs.map((req) => {
    const slotId = req.slot_id || 0;
    const channel = printerResult.routingChannels?.find(row => row.slot_id === slotId);
    const selected = channel ? channel.selected_source_id : printerResult.finalMapping?.[slotId - 1];
    const loaded = printerResult.loadedFilaments.find(f => f.globalTrayId === selected);
    const isManual = !printerResult.config.autoConfigured &&
      printerResult.config.manualMappings[slotId] !== undefined;

    // Determine status
    let status: ReturnType<typeof checkedSlotStatus> = 'mismatch';
    if (printerResult.routingChannels) {
      status = channel ? checkedSlotStatus(channel) : 'unverified';
    } else if (loaded) {
      const typeMatch = filamentRequirementMatches(req, loaded);
      const colorMatch = filamentColorMatches(req, loaded);

      if (typeMatch && colorMatch) {
        status = 'match';
      } else if (typeMatch) {
        status = 'type_only';
      }
    }

    return { req, selected: channel ? selected : loaded?.globalTrayId, status, isManual, channel };
  });

  return (
    <div className="mt-2 bg-bambu-dark rounded-lg p-3 space-y-2">
      <div className="flex items-center justify-between mb-2">
        <span className="text-xs text-bambu-gray">{t('printModal.customSlotMapping')}</span>
        <button
          type="button"
          onClick={handleRefresh}
          className="flex items-center gap-1 px-2 py-0.5 text-xs rounded border border-bambu-gray/30 hover:border-bambu-gray hover:bg-bambu-dark-tertiary transition-colors text-bambu-gray hover:text-white"
          disabled={isRefreshing}
        >
          <RefreshCw className={`w-3 h-3 ${isRefreshing ? 'animate-spin' : ''}`} />
          <span>{t('printModal.reRead')}</span>
        </button>
      </div>

      {slotAssignments.map(({ req, selected, status, isManual, channel }, idx) => (
        <div
          key={idx}
          className="grid items-center gap-2 text-xs grid-cols-[16px_minmax(0,1fr)_16px] sm:grid-cols-[16px_minmax(70px,1fr)_auto_2fr_16px]"
        >
          <span data-hint={t('printModal.requiredFilament', { type: req.type, color: getColorName(req.color) })}>
            <Circle className="w-3 h-3" fill={req.color} stroke={req.color} />
          </span>
          {/* Only the name truncates; the grams are pinned so they cannot clip
              on narrow widths (#2669) — same rule as FilamentMapping. */}
          <span className="text-white flex items-center gap-1 min-w-0">
            <span className="truncate min-w-0" data-hint={req.type}>{req.type}</span>
            <span className="text-bambu-gray shrink-0 whitespace-nowrap">({req.used_grams}g)</span>
          </span>
          <span className="text-bambu-gray max-sm:hidden">→</span>
          <div className="min-w-0 max-sm:col-span-3 max-sm:row-start-2">
            <SlotPicker
              value={selected != null && selected >= 0 ? selected : null}
              onChange={(value) => handleSlotChange(req.slot_id || 0, value == null ? '' : String(value))}
              placeholder={t('printModal.selectSlot')}
              ariaLabel={t('printModal.slotFor', { filament: req.type })}
              exactLabel={t('printModal.slotExactColor')}
              toneClass={`${
                status === 'match'
                  ? 'border-bambu-green/50 text-bambu-green'
                  : status === 'type_only'
                  ? 'border-yellow-500 dark:border-yellow-400/50 text-yellow-700 dark:text-yellow-400'
                  : status === 'unverified'
                  ? 'border-bambu-gray/30 text-bambu-gray'
                  : 'border-orange-500 dark:border-orange-400/50 text-orange-700 dark:text-orange-400'
              } ${isManual ? 'ring-1 ring-blue-400/50' : ''}`}
              title={isManual ? t('printModal.manuallySelected') : t('printModal.autoMatched')}
              options={(printerResult.status?.fila_switch?.installed
                ? printerResult.loadedFilaments
                : filterFilamentsByNozzle(printerResult.loadedFilaments, req.nozzle_id))
                .map((f) => {
                  const bound = slotSwatches.get(f.globalTrayId);
                  const checked = channel?.sources.find(source => source.source_id === f.globalTrayId);
                  return {
                    value: f.globalTrayId,
                    slot: f.label,
                    name: slotNames.get(f.globalTrayId) ?? `${f.traySubBrands || f.type} (${f.colorName})`,
                    color: bound?.rgba ?? f.color,
                    extraColors: bound?.extraColors,
                    effectType: bound?.effectType,
                    subtype: bound?.subtype,
                    exact: printerResult.routingChannels
                      ? checked?.status === 'compatible' && checked.color_matches
                      : filamentRequirementMatches(req, f) && filamentColorMatches(req, f),
                    // A tray the asker may not use (N52) is offered, never chosen.
                    ...(printerResult.routingBlockedSources?.includes(f.globalTrayId)
                      ? { disabled: true, disabledReason: t('filamentRouting.sourceNotAllowed') }
                      : {}),
                  };
                })}
            />
          </div>
          {status === 'match' ? (
            <Check className="w-3 h-3 text-bambu-green max-sm:col-start-3 max-sm:row-start-1" />
          ) : status === 'type_only' ? (
            <span className="max-sm:col-start-3 max-sm:row-start-1" data-hint={t('printModal.sameTypeDifferentColor')}>
              <AlertTriangle className="w-3 h-3 text-yellow-600 dark:text-yellow-400" />
            </span>
          ) : status === 'unverified' ? (
            <span className="max-sm:col-start-3 max-sm:row-start-1" data-hint={t('filamentRouting.channelUnverified')}>
              <Circle className="w-3 h-3 text-bambu-gray" />
            </span>
          ) : (
            <span className="max-sm:col-start-3 max-sm:row-start-1" data-hint={printerResult.routingReason || t('printModal.filamentTypeNotLoaded')}>
              <AlertTriangle className="w-3 h-3 text-orange-600 dark:text-orange-400" />
            </span>
          )}
          {channel && <div className="col-span-full"><RoutingChannelDetails channel={channel} dualNozzle={!!printerResult.routingDualNozzle} /></div>}
        </div>
      ))}
    </div>
  );
}

/**
 * Printer selection component with grid-based UI.
 * Supports single or multi-select modes.
 * When multiple printers are selected, shows per-printer mapping overrides.
 */
export function PrinterSelector({
  printers,
  selectedPrinterIds,
  onMultiSelect,
  isLoading = false,
  allowMultiple = false,
  showInactive = false,
  disableBusy = false,
  locked = false,
  printerMappingResults,
  filamentReqs,
  onAutoConfigurePrinter,
  onUpdatePrinterConfig,
  slicedForModel,
  modelMatrix,
  modelMatrixPending = false,
  swapCompatible,
  pausedQueuePrinterIds,
}: PrinterSelectorWithMappingProps) {
  const { t } = useTranslation();
  // State for showing all printers vs only matching model
  const [showAllPrinters, setShowAllPrinters] = useState(false);

  // Filter printers based on showInactive flag
  const activePrinters = showInactive ? printers : printers.filter((p) => p.is_active);

  // A paused queue is a wait, not a refusal: the item is accepted and sits in
  // that printer's queue until somebody resumes it. So this only ever badges —
  // it must not disable the row, or the dialog would be back to hiding a
  // printer the "Print now" path takes without a word.
  const pausedQueueIds = useMemo(() => new Set(pausedQueuePrinterIds ?? []), [pausedQueuePrinterIds]);

  // Fetch printer statuses to determine busy/idle state
  const statusQueries = useQueries({
    queries: activePrinters.map((printer) => ({
      queryKey: ['printerStatus', printer.id],
      queryFn: ({ signal }: { signal: AbortSignal }) => api.getPrinterStatus(printer.id, signal),
      staleTime: 5000,
    })),
  });

  // Build a map of printer ID -> status for quick lookup
  const printerStatusMap = useMemo(() => {
    const map = new Map<number, PrinterStatus>();
    activePrinters.forEach((printer, idx) => {
      const query = statusQueries[idx];
      if (query?.data) {
        map.set(printer.id, query.data);
      }
    });
    return map;
  }, [activePrinters, statusQueries]);

  const isPrinterBusy = (printerId: number): boolean => {
    const status = printerStatusMap.get(printerId);
    if (!status) return false; // Unknown state - don't block
    if (!status.connected) return true;
    return !AVAILABLE_STATES.has(status.state ?? '');
  };

  const getPrinterStateLabel = (printerId: number): string | null => {
    const status = printerStatusMap.get(printerId);
    if (!status) return null;
    if (!status.connected) return t('printModal.printerStateOffline');
    const state = status.state;
    if (!state) return null;
    // stg_cur_name is an English stage string from Bambu firmware ("Auto bed leveling", "Heatbed preheating",
    // etc.) — preferred over the generic "Printing" label because it tells the user what the printer is actually
    // doing. Falls back to the localized label when firmware doesn't provide a stage name.
    if (state === 'RUNNING') return status.stg_cur_name || t('printModal.printerStatePrinting');
    if (state === 'PREPARE') return t('printModal.printerStatePreparing');
    if (state === 'PAUSE') return t('printModal.printerStatePaused');
    if (state === 'IDLE') return t('printModal.printerStateIdle');
    if (state === 'FINISH') return t('printModal.printerStateFinished');
    if (state === 'FAILED') return t('printModal.printerStateFailed');
    return state;
  };

  // Filter by sliced model and swap compatibility
  const displayPrinters = useMemo(() => {
    let filtered = activePrinters;

    // Filter by swap mode: swap files ONLY on swap-enabled printers
    if (swapCompatible && !showAllPrinters) {
      filtered = filtered.filter((p) => p.swap_mode_enabled);
    }

    // Filter by sliced model
    if (slicedForModel && !showAllPrinters) {
      const matching = filtered.filter((p) =>
        ['exact', 'compatible'].includes(modelCompatibility(
          slicedForModel, printerStatusMap.get(p.id)?.effective_model || p.model, modelMatrix,
        ))
      );
      if (matching.length > 0) filtered = matching;
    }

    return filtered;
  }, [activePrinters, slicedForModel, swapCompatible, showAllPrinters, modelMatrix, printerStatusMap]);

  // Check if there are hidden printers due to model filtering
  const hiddenPrinterCount = activePrinters.length - displayPrinters.length;
  // Keep Select all and the status queries in their original order.
  const rows = useMemo(
    () => [...displayPrinters].sort((a, b) => comparePrinterNames(a.name, b.name)),
    [displayPrinters],
  );

  const showMappingOptions = allowMultiple &&
    selectedPrinterIds.length > 1 &&
    printerMappingResults &&
    filamentReqs?.filaments &&
    filamentReqs.filaments.length > 0 &&
    onAutoConfigurePrinter &&
    onUpdatePrinterConfig;

  if (isLoading) {
    return (
      <div className="flex justify-center py-8">
        <Loader2 className="w-6 h-6 text-bambu-green animate-spin" />
      </div>
    );
  }

  if (displayPrinters.length === 0) {
    return (
      <div className="flex items-center gap-2 text-red-700 dark:text-red-400 text-sm mb-4">
        <AlertCircle className="w-4 h-4" />
        {swapCompatible
          ? t('printModal.noSwapPrinters')
          : showInactive ? t('printModal.noPrintersAll') : t('printModal.noPrintersActive')}
      </div>
    );
  }

  const handlePrinterClick = (printerId: number) => {
    // Pinned: the drop target already chose. The row is shown so the dialog
    // says where the print is going — taking the tick off is not on offer.
    if (locked) return;
    if (disableBusy && isPrinterBusy(printerId)) return;

    if (allowMultiple) {
      if (selectedPrinterIds.includes(printerId)) {
        onMultiSelect(selectedPrinterIds.filter((id) => id !== printerId));
      } else {
        onMultiSelect([...selectedPrinterIds, printerId]);
      }
    } else {
      onMultiSelect([printerId]);
    }
  };

  // A printer that cannot run the file (upstream #3843): listed only beside other models, marked, and
  // never picked by Select all; a picked one stays clickable so the pick can be undone.
  const isIncompatible = (printer: { id: number; model?: string | null }) =>
    !!slicedForModel &&
    modelCompatibility(slicedForModel, printerStatusMap.get(printer.id)?.effective_model || printer.model, modelMatrix) ===
      'incompatible';

  // Before the compatibility matrix has arrived only the file's own model is known to run it.
  // Once its request has ended, answered or failed, every printer is judged as the dialog judges it.
  const notYetJudged = (printer: { id: number; model?: string | null }) =>
    !!slicedForModel && modelMatrixPending &&
    modelCompatibility(slicedForModel, printerStatusMap.get(printer.id)?.effective_model || printer.model) !== 'exact';
  const handleSelectAll = () => {
    const selectable = displayPrinters.filter(
      (p) => !(disableBusy && isPrinterBusy(p.id)) && !isIncompatible(p) && !notYetJudged(p),
    );
    onMultiSelect(selectable.map((p) => p.id));
  };

  const handleDeselectAll = () => {
    onMultiSelect([]);
  };

  const handleOverrideToggle = (printerId: number, enabled: boolean, e: React.MouseEvent) => {
    e.stopPropagation();
    if (!onAutoConfigurePrinter || !onUpdatePrinterConfig) return;

    if (enabled) {
      onAutoConfigurePrinter(printerId);
    } else {
      onUpdatePrinterConfig(printerId, {
        useDefault: true,
        manualMappings: {},
        seedMapping: undefined,
        autoConfigured: false,
      });
    }
  };

  const isSelected = (printerId: number) => selectedPrinterIds.includes(printerId);
  const selectedCount = selectedPrinterIds.length;

  const getPrinterMappingResult = (printerId: number) => {
    return printerMappingResults?.find((r) => r.printerId === printerId);
  };

  return (
    <div className="space-y-2 mb-4">
      {/* Multi-select header */}
      {allowMultiple && displayPrinters.length > 1 && (
        <div className="flex items-center justify-between text-xs text-bambu-gray mb-2">
          <span>
            {selectedCount === 0
              ? t('printModal.selectPrinters')
              : t('printModal.printersSelected', { count: selectedCount })}
          </span>
          <div className="flex gap-2">
            {!locked && selectedCount < displayPrinters.length && (
              <button
                type="button"
                onClick={handleSelectAll}
                className="text-bambu-green hover:text-bambu-green/80 transition-colors"
              >
                {t('printModal.selectAll')}
              </button>
            )}
            {!locked && selectedCount > 0 && (
              <button
                type="button"
                onClick={handleDeselectAll}
                className="text-bambu-gray hover:text-white transition-colors"
              >
                {t('printModal.clear')}
              </button>
            )}
          </div>
        </div>
      )}

      {/* Printer list */}
      {rows.map((printer) => {
        const selected = isSelected(printer.id);
        const mappingResult = getPrinterMappingResult(printer.id);
        const hasOverride = mappingResult && !mappingResult.config.useDefault;
        const busy = isPrinterBusy(printer.id);
        const incompatible = isIncompatible(printer);
        const disabled = (disableBusy && busy) || (incompatible && !selected);
        const stateLabel = getPrinterStateLabel(printer.id);

        return (
          <div key={printer.id}>
            {/* Printer selection button */}
            <button
              type="button"
              onClick={() => handlePrinterClick(printer.id)}
              disabled={disabled}
              className={`w-full flex items-center gap-3 p-3 rounded-lg border transition-colors ${
                disabled
                  ? 'border-bambu-dark-tertiary bg-bambu-dark opacity-50 cursor-not-allowed'
                  : selected
                  ? 'border-bambu-green bg-bambu-green/10'
                  : 'border-bambu-dark-tertiary bg-bambu-dark hover:border-bambu-gray'
              } ${!printer.is_active ? 'opacity-60' : ''}`}
            >
              <div
                className={`p-2 rounded-lg ${
                  disabled ? 'bg-bambu-dark-tertiary' : selected ? 'bg-bambu-green/20' : 'bg-bambu-dark-tertiary'
                }`}
              >
                <PrinterIcon
                  className={`w-5 h-5 ${
                    disabled ? 'text-bambu-gray/50' : selected ? 'text-bambu-green' : 'text-bambu-gray'
                  }`}
                />
              </div>
              <div className="text-left flex-1">
                <p className={`font-medium ${disabled ? 'text-bambu-gray' : 'text-white'}`}>
                  {printer.name}
                  {!printer.is_active && <span className="text-bambu-gray text-xs ml-2">{t('printModal.inactive')}</span>}
                </p>
                <p className="text-xs text-bambu-gray">
                  {printer.model || t('printModal.unknownModel')} • {printer.ip_address}
                  {incompatible && (
                    <span className="text-red-600 dark:text-red-400">
                      {t('printModal.printerSelector.incompatibleSuffix', { model: slicedForModel })}
                    </span>
                  )}
                </p>
              </div>
              {pausedQueueIds.has(printer.id) && (
                <span
                  className="text-xs px-2 py-0.5 rounded-full whitespace-nowrap bg-orange-100 dark:bg-orange-500/20 text-orange-700 dark:text-orange-400"
                  data-hint={t('printModal.queuePausedHint')}
                >
                  {t('printModal.queuePaused')}
                </span>
              )}
              {stateLabel && (
                <span className={`text-xs px-2 py-0.5 rounded-full ${
                  busy
                    ? 'bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400'
                    : 'bg-bambu-green/20 text-bambu-green'
                }`}>
                  {stateLabel}
                </span>
              )}
              {allowMultiple && (
                <div
                  className={`w-5 h-5 rounded border-2 flex items-center justify-center transition-colors ${
                    disabled
                      ? 'border-bambu-gray/30'
                      : selected
                      ? 'bg-bambu-green border-bambu-green'
                      : 'border-bambu-gray/50'
                  }`}
                >
                  {selected && <Check className="w-3 h-3 text-black" strokeWidth={3} />}
                </div>
              )}
            </button>

            {/* Per-printer override checkbox + mapping (only when selected and multi-printer) */}
            {selected && showMappingOptions && mappingResult && (
              <div className="ml-4 mt-2 mb-3">
                {/* Override checkbox row */}
                <div className="flex items-center gap-2">
                  <label
                    className="flex items-center gap-2 cursor-pointer"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <input
                      type="checkbox"
                      checked={hasOverride}
                      onChange={(e) => handleOverrideToggle(printer.id, e.target.checked, e as unknown as React.MouseEvent)}
                      className="accent-bambu-green w-3.5 h-3.5 rounded border-bambu-gray/30 bg-bambu-dark-secondary text-bambu-green focus:ring-bambu-green focus:ring-offset-0"
                    />
                    <span className="text-xs text-bambu-gray">{t('printModal.customMapping')}</span>
                  </label>

                  {/* Match status indicator */}
                  <span className={`text-xs ml-2 ${
                    mappingResult.matchStatus === 'full'
                      ? 'text-bambu-green'
                      : mappingResult.matchStatus === 'partial'
                      ? 'text-yellow-700 dark:text-yellow-400'
                      : 'text-orange-700 dark:text-orange-400'
                  }`}>
                    ({mappingResult.routingReason || t('printModal.matched', { matched: mappingResult.exactMatches, total: mappingResult.totalSlots })})
                  </span>

                  {/* Loading indicator */}
                  {mappingResult.isLoading && (
                    <RefreshCw className="w-3 h-3 text-bambu-gray animate-spin" />
                  )}

                  {/* Auto-configure button (when override is enabled) */}
                  {hasOverride && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onAutoConfigurePrinter!(printer.id);
                      }}
                      className="ml-auto flex items-center gap-1 px-2 py-0.5 text-xs rounded border border-bambu-gray/30 hover:border-bambu-gray hover:bg-bambu-dark-tertiary transition-colors text-bambu-gray hover:text-white"
                    >
                      <Wand2 className="w-3 h-3" />
                      {t('printModal.printerSelector.auto')}
                    </button>
                  )}
                </div>

                {/* Inline mapping editor (shown when override is checked) */}
                {hasOverride && (
                  <InlineMappingEditor
                    printerResult={mappingResult}
                    filamentReqs={filamentReqs!.filaments}
                    onUpdateConfig={(config) => onUpdatePrinterConfig!(printer.id, config)}
                  />
                )}
              </div>
            )}
          </div>
        );
      })}

      {/* Show hidden printers toggle */}
      {hiddenPrinterCount > 0 && !showAllPrinters && (
        <button
          type="button"
          onClick={() => setShowAllPrinters(true)}
          className="text-xs text-bambu-gray hover:text-white transition-colors mt-2 flex items-center gap-1"
        >
          <AlertTriangle className="w-3 h-3 text-yellow-600 dark:text-yellow-400" />
          {t('printModal.hiddenPrinters', { count: hiddenPrinterCount })}{' '}
          <span className="underline">{t('printModal.showAll')}</span>
        </button>
      )}

      {/* Show matching only toggle */}
      {showAllPrinters && slicedForModel && (
        <button
          type="button"
          onClick={() => setShowAllPrinters(false)}
          className="text-xs text-bambu-gray hover:text-white transition-colors mt-2"
        >
          <span className="underline">{t('printModal.showOnlyModel', { model: slicedForModel })}</span>
        </button>
      )}

      {/* Warning when no printer selected */}
      {selectedCount === 0 && (
        <p className="text-xs text-orange-700 dark:text-orange-400 mt-1 flex items-center gap-1">
          <AlertCircle className="w-3 h-3" />
          {t('printModal.selectAtLeastOne')}
        </p>
      )}
    </div>
  );
}
