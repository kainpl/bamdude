import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Circle, Check, AlertTriangle, RefreshCw, ChevronDown, ChevronUp, Palette, Info } from 'lucide-react';
import { api } from '../../api/client';
import { useFilamentMapping } from '../../hooks/useFilamentMapping';
import { useExternalInputs } from '../../utils/externalInput';
import { useSlotSpoolFacts, useSlotSpoolNames, useSlotSpoolSwatches } from '../../hooks/useSlotSpoolNames';
import { filamentColorMatches, filamentRequirementMatches, filamentTypesCompatible } from '../../utils/amsHelpers';
import { disambiguateColorNames, getColorName } from '../../utils/colors';
import { arrangementAdvice, type Inlet } from '../../utils/ftsArrangement';
import { autoAssignRackPositions, rackOptionsForGroup } from '../../utils/nozzleRack';
import { Select } from '../Select';
import { SlotPicker, type SlotOption } from './SlotPicker';
import { useFilamentLabels } from './useFilamentLabels';
import { MixedFilamentList } from '../MixedFilamentList';
import { RoutingChannelDetails } from './RoutingChannelDetails';
import { checkedSlotStatus } from './feasibility';
import type { FilamentMappingProps, RackGroupInfo } from './types';

/**
 * Filament mapping UI for comparing required filaments with loaded AMS slots.
 * Shows auto-matched and manually overridden slot assignments.
 */
export function FilamentMapping({
  printerId,
  filamentReqs,
  manualMappings,
  onManualMappingChange,
  currencySymbol,
  defaultCostPerKg,
  defaultExpanded = false,
  forceColorMatch,
  onForceColorMatchChange,
  requireExactColor = false,
  plateLabel,
  resolvedMapping,
  routingReason,
  routingChannels,
  routingDualNozzle = false,
  routingBlockedSources,
  routingNotices,
  nozzleRackChoice,
  onNozzleRackChoiceChange,
}: FilamentMappingProps & { defaultExpanded?: boolean }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [isExpanded, setIsExpanded] = useState(defaultExpanded);

  // Fetch printer status
  const { data: printerStatus } = useQuery({
    queryKey: ['printer-status', printerId],
    queryFn: ({ signal }) => api.getPrinterStatus(printerId, signal),
    enabled: !!printerId,
  });

  // A person's names of the external inputs (#3874), for the slot labels
  const { data: externalInputs } = useExternalInputs(printerId);

  const { loadedFilaments, filamentComparison: rawFilamentComparison, hasTypeMismatch: rawTypeMismatch, hasColorMismatch: rawColorMismatch } =
    useFilamentMapping(filamentReqs, printerStatus, manualMappings, externalInputs);
  // The global exact-colour rule is a routing rule, not merely a warning.  The
  // old panel still painted it yellow, which made the checkbox look inert even
  // though dispatch would subsequently reject that selection.
  const filamentComparison = useMemo(() => {
    if (routingChannels) return rawFilamentComparison.map(item => {
      const channel = routingChannels.find(row => row.slot_id === item.slot_id);
      const loaded = channel
        ? loadedFilaments.find(source => source.globalTrayId === channel.selected_source_id)
        : item.loaded;
      const status = channel ? checkedSlotStatus(channel) : 'unverified';
      return { ...item, loaded, hasFilament: !!loaded,
        typeMatch: status === 'match' || status === 'type_only', colorMatch: status === 'match', status };
    });
    const comparison = Array.isArray(resolvedMapping) ? rawFilamentComparison.map(item => {
      const loaded = loadedFilaments.find(source => source.globalTrayId === resolvedMapping[item.slot_id - 1]);
      const typeMatch = !!loaded && filamentRequirementMatches(item, loaded);
      const colorMatch = !!loaded && filamentColorMatches(item, loaded);
      return { ...item, loaded, hasFilament: !!loaded, typeMatch, colorMatch,
        status: !typeMatch ? 'mismatch' as const : colorMatch ? 'match' as const : 'type_only' as const };
    }) : rawFilamentComparison;
    return requireExactColor
      ? comparison.map(item => item.status === 'type_only' ? { ...item, status: 'mismatch' as const } : item)
      : comparison;
  }, [requireExactColor, rawFilamentComparison, resolvedMapping, loadedFilaments, routingChannels]);
  const profileMismatch = rawFilamentComparison.some(item => !item.typeMatch &&
    loadedFilaments.some(source => filamentTypesCompatible(source.type, item.type)) &&
    !loadedFilaments.some(source => filamentRequirementMatches(item, source)));
  const hasTypeMismatch = routingChannels ? filamentComparison.some(item => item.status === 'mismatch')
    : Array.isArray(resolvedMapping)
    ? filamentComparison.some(item => !item.hasFilament || !item.typeMatch || (requireExactColor && !item.colorMatch))
    : rawTypeMismatch || (requireExactColor && rawColorMismatch);
  const hasColorMismatch = !requireExactColor && filamentComparison.some(item => item.typeMatch && !item.colorMatch);

  // Per-slot sub-brand + material-disambiguated colour labels (#1718). Shared
  // hook, extracted back when a second (model-mode) panel consumed it, so the
  // sliced-3MF identity resolves in one place. Falls back to the raw type / generic colour
  // bucket when the SKU is unknown or the by-material lookup hasn't resolved —
  // never blanks out the required row.
  const filamentLabels = useFilamentLabels(filamentReqs?.filaments);
  // An assigned slot is named after its spool: telemetry cannot name a spool
  // the printer did not sell (upstream d5c70477). Matching still reads telemetry.
  const slotNames = useSlotSpoolNames(printerId);

  // Each slot's price and grams left come from the spool the ACTIVE inventory
  // binds to it — in Spoolman mode the Spoolman spool, priced the way the
  // print is charged — never from built-in rows that mode does not use.
  const slotFacts = useSlotSpoolFacts(printerId);
  // A bound spool is drawn as itself (two-tone, glitter); an unbound slot by
  // the colour the printer reports for it.
  const slotSwatches = useSlotSpoolSwatches(printerId);

  const trayCostMap = useMemo(() => {
    const map = new Map<number, number | null>();
    for (const [globalTrayId, facts] of slotFacts) map.set(globalTrayId, facts.costPerKg);
    return map;
  }, [slotFacts]);

  const trayRemainingWeightMap = useMemo(() => {
    const map = new Map<number, number | null>();
    for (const [globalTrayId, facts] of slotFacts) map.set(globalTrayId, facts.remainingGrams);
    return map;
  }, [slotFacts]);

  const totalCost = useMemo(() => {
    let total = 0;
    for (const item of filamentComparison) {
      const trayId = item.loaded?.globalTrayId;
      if (trayId == null) continue;
      const assignedCost = trayCostMap.get(trayId) ?? null;
      const costPerKg = assignedCost ?? defaultCostPerKg;
      if (costPerKg > 0) {
        total += (item.used_grams / 1000) * costPerKg;
      }
    }
    return total;
  }, [filamentComparison, trayCostMap, defaultCostPerKg]);

  const hasAnyCost = useMemo(
    () => Array.from(trayCostMap.values()).some((v) => v != null && v > 0),
    [trayCostMap]
  );
  const hasFilamentReqs = filamentReqs?.filaments && filamentReqs.filaments.length > 0;
  const isDualNozzle = filamentReqs?.filaments?.some((f) => f.nozzle_id != null) ?? false;

  // Nozzle rack (upstream #1784). The 3MF names a filament *group* per slot and
  // says which groups need a hotend off the rack; which of the six positions
  // each takes is the operator's to choose and is stated nowhere in the file. A
  // group, not a slot, is the unit of choice — two slots sharing a group share
  // one hotend and cannot point at different positions.
  const rackGroups = useMemo(() => {
    const groups = new Map<number, RackGroupInfo>();
    for (const f of filamentReqs?.filaments ?? []) {
      if (f.group_id != null && f.group) groups.set(f.group_id, f.group);
    }
    return groups;
  }, [filamentReqs]);
  // The H2C's rack picker. A direct-connected rack (H3C, P3C) has none: there the
  // tray decides the PrintTool, and no nozzle mapping is sent.
  const hasRack = !printerStatus?.direct_rack
    && (printerStatus?.nozzle_rack?.some((n) => n.id >= 16) ?? false)
    && [...rackGroups.values()].some((g) => g.on_rack);

  // What the dispatcher would assign if nothing were picked, shown as the
  // pre-selection so the dialog states what will happen rather than leaving
  // every picker blank. Explicit picks are pinned and the rest fill in around
  // them, exactly as the backend does it.
  const effectiveRackChoice = useMemo(() => {
    if (!hasRack) return {};
    return (
      autoAssignRackPositions(printerStatus?.nozzle_rack, rackGroups, nozzleRackChoice ?? {})
      ?? (nozzleRackChoice ?? {})
    );
  }, [hasRack, printerStatus?.nozzle_rack, rackGroups, nozzleRackChoice]);

  const pickRackPosition = (groupId: number, position: number) => {
    if (!onNozzleRackChoiceChange) return;
    // Every group is written back, not just the edited one: leaving the others
    // implicit would let the dispatcher re-assign them around the new pick and
    // silently move a hotend the operator had already seen and accepted.
    onNozzleRackChoiceChange({ ...effectiveRackChoice, [groupId]: position });
  };

  // Filament Track Switch: when installed, AMS-to-extruder mapping is dynamic
  // (any slot can be routed to either extruder), so the per-nozzle dropdown
  // filter is suppressed. Upstream Bambuddy #1162.
  //
  // What a slot CAN be labelled with is the switch inlet its AMS is plumbed
  // into (ams_switch_inlet, from AMS info bits 24-27) — the relationship the
  // printer's own "Manual AMS Setup" screen sets. The live inlet-to-outlet
  // route is deliberately not shown: the firmware never reports which inlet is
  // currently paired with which outlet, so a left/right label on a slot would
  // be a guess (upstream 7a42e0a7 removed the per-slot nozzle hint for that).
  const ftsInstalled = printerStatus?.fila_switch?.installed === true;
  const amsSwitchInlet = printerStatus?.ams_switch_inlet;
  const ftsInletForAms = (amsId: number): 'A' | 'B' | null =>
    (ftsInstalled && amsSwitchInlet?.[String(amsId)]) || null;

  // Which filament belongs behind which inlet, BambuStudio's way: the slicer's
  // optimal_assignment against the live mapping, timed by a simulator of the
  // shared inlet channel (utils/ftsArrangement.ts). Shown only when a move
  // saves at least a second — a bare "everything on one inlet" rule gave the
  // opposite of BambuStudio's advice for a one-hotend print. It advises; it
  // never blocks.
  const trackSwitchPlan = filamentReqs?.track_switch_plan;
  const preloadVersion = printerStatus?.ams_preload_version;
  const arrangement = useMemo(() => {
    if (!ftsInstalled || !trackSwitchPlan) return null;
    const mapping = new Map<number, Inlet | null>();
    for (const item of filamentComparison) {
      const filamentId = (item.slot_id ?? 0) - 1;
      if (filamentId < 0) return null;
      const loaded = item.loaded;
      mapping.set(filamentId, loaded && !loaded.isExternal ? (amsSwitchInlet?.[String(loaded.amsId)] ?? null) : null);
    }
    return arrangementAdvice(trackSwitchPlan, mapping, preloadVersion);
  }, [ftsInstalled, trackSwitchPlan, amsSwitchInlet, filamentComparison, preloadVersion]);
  const formatSaving = (seconds: number) => {
    const whole = Math.round(seconds);
    return whole >= 60
      ? t('printModal.ftsSaveMinutes', { m: Math.floor(whole / 60), s: whole % 60 })
      : t('printModal.ftsSaveSeconds', { s: whole });
  };

  // Don't render if no filament requirements
  if (!hasFilamentReqs) {
    return null;
  }

  // Don't render until we have printer status to do the comparison
  if (!printerStatus) {
    return null;
  }

  // Determine status indicator color
  const statusColor = routingReason || hasTypeMismatch
    ? '#f97316' // orange
    : hasColorMismatch
    ? '#facc15' // yellow
    : '#00ae42'; // green

  const handleSlotChange = (slotId: number, value: string) => {
    if (slotId > 0) {
      if (value === '') {
        // Clear manual override
        const next = { ...manualMappings };
        delete next[slotId];
        onManualMappingChange(next, resolvedMapping);
      } else {
        // The slots nobody touched keep the server's plan the panel showed: the
        // parent keeps it beside the choice (`mappingIntent.handSetSeed`, G03 R6-M1).
        onManualMappingChange({
          ...manualMappings,
          [slotId]: parseInt(value, 10),
        }, resolvedMapping);
      }
    }
  };

  const handleRefresh = async () => {
    setIsRefreshing(true);
    try {
      // Request fresh data from printer via MQTT pushall command
      await api.refreshPrinterStatus(printerId);
      // Wait a moment for printer to respond, then refetch
      await new Promise((r) => setTimeout(r, 500));
      await queryClient.refetchQueries({ queryKey: ['printer-status', printerId] });
      await queryClient.invalidateQueries({ queryKey: ['printer-routing-preview'] });
    } finally {
      setIsRefreshing(false);
    }
  };

  return (
    <div className="mb-4">
      <button
        type="button"
        onClick={() => setIsExpanded(!isExpanded)}
        className="flex items-center gap-2 text-sm text-bambu-gray hover:text-white transition-colors w-full"
      >
        <Circle className="w-4 h-4" fill={statusColor} stroke="none" />
        <span>{plateLabel ? `${t('printModal.filamentMapping')} – ${plateLabel}` : t('printModal.filamentMapping')}</span>
        {routingReason || hasTypeMismatch ? (
          <span className="text-xs text-orange-700 dark:text-orange-400">({routingReason || t(profileMismatch ? 'filamentRouting.feasibility.reason.variant_mismatch' : requireExactColor && rawColorMismatch ? 'printModal.filamentColorMismatch' : 'printModal.filamentTypeNotFound')})</span>
        ) : hasColorMismatch ? (
          <span className="text-xs text-yellow-700 dark:text-yellow-400">({t('printModal.filamentColorMismatch')})</span>
        ) : (
          <span className="text-xs text-bambu-green">({t('printModal.filamentReady')})</span>
        )}
        {isExpanded ? (
          <ChevronUp className="w-4 h-4 ml-auto" />
        ) : (
          <ChevronDown className="w-4 h-4 ml-auto" />
        )}
      </button>

      {isExpanded && (
        <div className="mt-2 bg-bambu-dark rounded-lg p-3 space-y-2">
          <div className="flex items-center justify-between mb-2">
            <span className="text-xs text-bambu-gray">{t('printModal.clickToChangeSlot')}</span>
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
          {arrangement && (
            <div className="flex items-start gap-1.5 rounded border border-blue-500/40 bg-blue-500/10 px-2 py-1.5 text-xs text-blue-700 dark:text-blue-300">
              <Info className="w-3 h-3 mt-0.5 shrink-0" />
              <div>
                <div>{t('printModal.ftsArrangementSaves', { time: formatSaving(arrangement.saveSeconds) })}</div>
                <ul className="mt-0.5 list-disc pl-4">
                  {arrangement.moves.map((move) => (
                    <li key={move.filamentId}>
                      {t('printModal.ftsArrangementMove', { filament: move.filamentId + 1, inlet: move.inlet })}
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          )}
          {filamentComparison.map((item, idx) => {
            // Per-slot strict colour is part of the routing policy, not a pin.
            // Show its control only when the caller can persist that choice.
            const slotId = item.slot_id ?? 0;
            const channel = routingChannels?.find(row => row.slot_id === slotId);
            const canForceMatch = slotId > 0 && onForceColorMatchChange != null;
            // #1718: sub-brand + colour resolution via the shared hook.
            // Indexing is safe because ``useFilamentLabels`` mirrors the input
            // array shape; defensive fallback covers the empty-reqs render path
            // that shouldn't reach here anyway.
            const { resolvedName, colorLabel } = filamentLabels[idx] ?? { resolvedName: item.type, colorLabel: getColorName(item.color) };
            // Both sides of a colour mismatch routinely resolve to the same name
            // — a slicer's pure blue and a spool's navy are both "Blue" — and the
            // warning then contradicts itself (upstream #2941). Qualify them with
            // their hex when the names collide.
            const [requiredColorLabel, loadedColorLabel] = disambiguateColorNames(
              { name: colorLabel, hex: item.color },
              { name: item.loaded?.colorName, hex: item.loaded?.color },
            );
            return (
            <div key={idx} className="space-y-1">
              <div
                data-testid="filament-mapping-row"
                // The rack picker sits inside the required-filament cell, so on
                // a rack machine that cell carries the name *and* a ~85px
                // dropdown. Raising only the floor (not the fraction) keeps
                // every other printer's layout exactly as it was, and keeps the
                // slot picker the widest column. Below `sm` the picker takes a
                // line of its own: on a rack machine the 210px floor left it
                // ~16px on a phone held upright (upstream #3294).
                className={`grid items-center gap-2 text-xs grid-cols-[16px_minmax(0,1fr)_16px] ${
                  hasRack
                    ? 'sm:grid-cols-[16px_minmax(210px,1.4fr)_auto_2fr_16px]'
                    : 'sm:grid-cols-[16px_minmax(70px,1fr)_auto_2fr_16px]'
                }`}
              >
                {/* Required color */}
                <span data-hint={t('printModal.requiredFilament', { type: resolvedName, color: requiredColorLabel })}>
                  <Circle className="w-3 h-3" fill={item.color} stroke={item.color} />
                </span>
                {/* Required type + grams + nozzle badge. Only the name truncates:
                    the grams answer "does the spool have enough left?", so they
                    are the last thing that should be dropped, and sharing one
                    truncating span meant a long name pushed them off the end —
                    partly on a wide screen, entirely in mobile portrait (#2669). */}
                <span className="text-white flex items-center gap-1 min-w-0">
                  {hasRack && item.group_id != null && item.group ? (
                    item.group.on_rack ? (
                      <Select
                        size="xs"
                        tone="raised"
                        value={effectiveRackChoice[item.group_id] ?? ''}
                        onChange={(e) => pickRackPosition(item.group_id!, Number(e.target.value))}
                        disabled={!onNozzleRackChoiceChange}
                        data-hint={t('printModal.rackPositionTooltip')}
                        aria-label={t('printModal.rackPosition')}
                        className="shrink-0 font-bold"
                      >
                        {rackOptionsForGroup(printerStatus?.nozzle_rack, item.group, t).map((option) => (
                          <option
                            key={option.position}
                            value={option.position}
                            disabled={!option.eligible}
                            title={option.reason}
                          >
                            R{option.position}
                            {option.diameter ? ` · ${option.diameter}` : ''}
                          </option>
                        ))}
                      </Select>
                    ) : (
                      // Not on the rack: the fixed hotend, which is the left one.
                      <span
                        className="inline-flex items-center justify-center w-3.5 h-3.5 rounded text-[9px] font-bold leading-none bg-bambu-gray/20 text-bambu-gray shrink-0"
                        data-hint={t('printModal.leftNozzleTooltip')}
                      >
                        {t('printModal.leftNozzle')}
                      </span>
                    )
                  ) : isDualNozzle && item.nozzle_id != null ? (
                    <span
                      className="inline-flex items-center justify-center w-3.5 h-3.5 rounded text-[9px] font-bold leading-none bg-bambu-gray/20 text-bambu-gray shrink-0"
                      data-hint={item.nozzle_id === 1 ? t('printModal.leftNozzleTooltip') : t('printModal.rightNozzleTooltip')}
                    >
                      {item.nozzle_id === 1 ? t('printModal.leftNozzle') : t('printModal.rightNozzle')}
                    </span>
                  ) : null}
                  <span className="truncate min-w-0" data-hint={resolvedName}>{resolvedName}</span>
                  <span className="text-bambu-gray shrink-0 whitespace-nowrap">({item.used_grams}g)</span>
                </span>
                {/* Arrow */}
                <span className="text-bambu-gray max-sm:hidden">→</span>
                {/* Slot picker: every slot with a swatch of what is in it. */}
                <div className="min-w-0 max-sm:col-span-3 max-sm:row-start-2">
                <SlotPicker
                  value={channel ? channel.selected_source_id : item.loaded?.globalTrayId ?? null}
                  onChange={(value) => handleSlotChange(slotId, value == null ? '' : String(value))}
                  placeholder={t('printModal.selectSlot')}
                  ariaLabel={t('printModal.slotFor', { filament: resolvedName })}
                  exactLabel={t('printModal.slotExactColor')}
                  toneClass={`${
                    item.status === 'match'
                      ? 'border-bambu-green/50 text-bambu-green'
                      : item.status === 'type_only'
                      ? 'border-yellow-500 dark:border-yellow-400/50 text-yellow-700 dark:text-yellow-400'
                      : item.status === 'unverified'
                      ? 'border-bambu-gray/30 text-bambu-gray'
                      : 'border-orange-500 dark:border-orange-400/50 text-orange-700 dark:text-orange-400'
                  } ${item.isManual ? 'ring-1 ring-blue-400/50' : ''}`}
                  title={item.isManual ? t('printModal.manuallySelected') : t('printModal.autoMatched')}
                  options={
                  /*
                    #1722: every loaded slot is offered for every filament row,
                    regardless of which extruder the slot is wired to. Before this
                    a slot was only listed when its extruder matched the filament's
                    slicer-assigned nozzle (item.nozzle_id), which locked users out
                    of cross-extruder picks even when they'd intentionally loaded
                    the required filament into the "other" AMS (H2D: AMS A+C left,
                    B right). The L/R badge on the row still shows the slicer's
                    intent; the dropdown now trusts the user's physical setup.
                    Printer firmware accepts/rejects the ams_mapping at start-print
                    — failure is loud, not silent.
                  */
                  loadedFilaments
                    // An old saved external pin remains visible so it can be
                    // corrected, but external is never newly selectable while
                    // FTS is connected.
                    .filter((f) => !ftsInstalled || !f.isExternal || f.globalTrayId === item.loaded?.globalTrayId)
                    .map((f): SlotOption => {
                      const remainingWeight = trayRemainingWeightMap.get(f.globalTrayId);
                      const remainingLabel = remainingWeight != null
                        ? t('printModal.slotRemainingShort', {
                            grams: remainingWeight,
                            defaultValue: ` - ${remainingWeight}g left`,
                          })
                        : '';
                      // FTS badge: which switch inlet this slot's AMS feeds. Not a
                      // nozzle — the slot reaches both through the switch — but it
                      // decides whether a change to the next filament is the fast
                      // cross-inlet one or the slow same-inlet one. The inlet's own
                      // name, as on the switch — never L / R, which would read as a
                      // nozzle. Not translated: IN-A / IN-B are printed on the machine.
                      const ftsInlet = f.isExternal ? null : ftsInletForAms(f.amsId);
                      const ftsBadge = ftsInlet == null ? '' : ` [IN-${ftsInlet}]`;
                      // The swatch is the SPOOL's colour: the bound spool's own
                      // when the inventory knows it, else the tray's — which
                      // `buildLoadedFilaments` already reads from the actual
                      // spool, not from what the printer was told. The mark is
                      // what the row's own status compares (type and colour).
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
                        detail: `${remainingLabel}${ftsBadge}`,
                        exact: routingChannels
                          ? checked?.status === 'compatible' && checked.color_matches
                          : filamentRequirementMatches(item, f) && filamentColorMatches(item, f),
                        // A tray the asker may not use (N52) is offered, never chosen.
                        ...(routingBlockedSources?.includes(f.globalTrayId)
                          ? { disabled: true, disabledReason: t('filamentRouting.sourceNotAllowed') }
                          : {
                              disabled: ftsInstalled && f.isExternal,
                              disabledReason: t('filamentRouting.feasibility.reason.fts_external_unsupported'),
                            }),
                      };
                  })}
                />
                </div>
                {/* Status icon */}
                {item.status === 'match' ? (
                  <Check className="w-3 h-3 text-bambu-green max-sm:col-start-3 max-sm:row-start-1" />
                ) : item.status === 'type_only' ? (
                  <span
                    className="max-sm:col-start-3 max-sm:row-start-1"
                    data-hint={
                      requiredColorLabel && loadedColorLabel
                        ? t('printModal.sameTypeDifferentColorDetail', {
                            required: requiredColorLabel,
                            loaded: loadedColorLabel,
                          })
                        : t('printModal.sameTypeDifferentColor')
                    }
                  >
                    <AlertTriangle className="w-3 h-3 text-yellow-600 dark:text-yellow-400" />
                  </span>
                ) : item.status === 'unverified' ? (
                  <span className="max-sm:col-start-3 max-sm:row-start-1" data-hint={t('filamentRouting.channelUnverified')}>
                    <Circle className="w-3 h-3 text-bambu-gray" />
                  </span>
                ) : (
                  <span className="max-sm:col-start-3 max-sm:row-start-1" data-hint={routingReason || t(profileMismatch ? 'filamentRouting.feasibility.reason.variant_mismatch' : requireExactColor && rawColorMismatch ? 'printModal.filamentColorMismatch' : 'printModal.filamentTypeNotLoaded')}>
                    <AlertTriangle className="w-3 h-3 text-orange-600 dark:text-orange-400" />
                  </span>
                )}
              </div>
              {channel && <RoutingChannelDetails channel={channel} dualNozzle={routingDualNozzle} />}
              {/* Force Color Match checkbox. */}
              {canForceMatch && (
                <label className="inline-flex items-center gap-1.5 text-xs text-bambu-gray cursor-pointer select-none pl-5">
                  <input
                    type="checkbox"
                    checked={forceColorMatch?.[slotId] ?? false}
                    onChange={(e) => onForceColorMatchChange(slotId, e.target.checked)}
                    className="accent-bambu-green w-3 h-3"
                  />
                  <Palette className="w-3 h-3" />
                  {t('printModal.forceColorMatch')}
                </label>
              )}
            </div>
            );
          })}
          {/* The plate's mixes: under its filaments, apart from them, with no tray to pick (G01·Н §8). */}
          <MixedFilamentList mixes={filamentReqs?.mixed_filaments} filaments={filamentReqs?.filaments} />
          <div className="text-xs text-bambu-gray">
            {t('printModal.totalCost')}{' '}
            <span className="text-white">
              {totalCost > 0 || hasAnyCost ? `${currencySymbol}${totalCost.toFixed(2)}` : 'N/A'}
            </span>
          </div>
          {(routingReason || hasTypeMismatch) && (
            <p className="text-xs text-orange-700 dark:text-orange-400 mt-2">
              {routingReason || t(profileMismatch ? 'filamentRouting.feasibility.reason.variant_mismatch'
                : requireExactColor && rawColorMismatch ? 'printModal.filamentColorMismatch' : 'printModal.filamentTypeMismatch')}
            </p>
          )}
          {routingNotices?.filter(notice => notice.code === 'shared_print_tool').map(notice => (
            <p key={notice.message} className="text-xs text-amber-700 dark:text-amber-400 mt-2" data-testid="routing-plan-notice">
              {notice.message}
            </p>
          ))}
        </div>
      )}
    </div>
  );
}
