import { QueueStateBadge } from '../components/QueueStateBadge';
import { PreheatStartNowButton, PreheatTemperatures } from '../components/QueuePreheat';
import { formatCountdown, preheatProgress, preheatStageLabel, preheatTimedOutText, useSoakSecondsLeft } from '../utils/queuePreheat';
import { NumberInput } from '../components/NumberInput';
import { ValuationSection } from '../components/ValuationSection';
import { getCurrencySymbol } from '../utils/currency';
import { useUiPreferences } from '../hooks/useUiPreferences';
import { QueueDuration } from '../components/QueueDuration';
import { useState, useEffect, useId, useLayoutEffect, useMemo, useRef, useCallback, memo } from 'react';
import { PlateDetectionAreaEditor } from '../components/PlateDetectionAreaEditor';
import type { PlateDetectionROI, PlatePoint, PlateDetectionResult } from '../api/client';
import { createPortal } from 'react-dom';
import { useQuery, useQueries, useMutation, useQueryClient } from '@tanstack/react-query';
import { WindowVirtualGrid } from '../components/WindowVirtualGrid';
import { ZigbeeStatusBadge } from '../components/zigbee/ZigbeeStatusBadge';
import { useTranslation } from 'react-i18next';
import { PrinterLocationSelect } from '../components/PrinterLocationSelect';
import { PrinterTagsSelect } from '../components/PrinterTagsSelect';
import { PrinterTagChip } from '../components/PrinterTagChip';
import { UsageProjection } from '../components/UsageProjection';
import { NextPauseLine } from '../components/NextPauseLine';
import { farmPollInterval, farmQueryResumeOptions, farmRead, farmReadRetry, farmReadRetryDelay, farmStatusPollInterval } from '../api/farmReadBudget';
import { CardSizeSwitch } from '../components/CardSizeSwitch';
import { ListViewToggle } from '../components/ListViewToggle';
import { parsePrintersPageView, type PrintersPageView } from '../hooks/usePersistedState';
import { useFromAfar } from '../utils/fromAfar';
import { shownView } from '../utils/viewModes';
import { readStoredCardSize, storeCardSize } from '../utils/cardSize';
import { LoadingBlock } from '../components/LoadingBlock';
import { formatFileSize } from '../utils/file';
import { refusedBy } from '../utils/refusedControl';
import { comparePrinterNames } from '../utils/printerLabel';
import { compareLocationNames } from '../utils/locationOrder';
import { compareCurrentJobEta, compareFreeAt, forecastById, type EtaStatus } from '../utils/etaSort';
import { buildLocationIndex } from '../utils/locationTree';
import { useTheme } from '../contexts/ThemeContext';
import { useAuth } from '../contexts/AuthContext';
import {
  RotateCcw,
  Plus,
  Link,
  Unlink,
  Signal,
  Clock,
  MoreVertical,
  Trash2,
  RefreshCw,
  Box,
  HardDrive,
  DoorOpen,
  DoorClosed,
  AlertTriangle,
  AlertCircle,
  Terminal,
  Power,
  PowerOff,
  Zap,
  Wrench,
  Sparkles,
  Droplet,
  ChevronDown,
  Filter,
  MoreHorizontal,
  SlidersHorizontal,
  Stethoscope,
  LayoutGrid,
  MonitorPlay,
  Repeat,
  Pencil,
  ArrowUpNarrowWide,
  ArrowDownWideNarrow,
  ArrowUp,
  ArrowDown,
  MoveVertical,
  Layers,
  ListPlus,
  Video,
  Search,
  List,
  Loader2,
  Square,
  Maximize2,
  Pause,
  Play,
  X,
  Fan,
  Wind,
  AirVent,
  Download,
  ScanSearch,
  Check,
  CheckCircle,
  XCircle,
  User,
  Home,
  Printer as PrinterIcon,
  Info,
  UserCheck,
  Cable,
  Flame,
  Hourglass,
  Gauge,
  LineChart,
  Move,
  Thermometer,
  ArrowLeftRight,
  ArrowDownToLine,
  ArrowUpFromLine,
  Eye,
  EyeOff,
  Settings,
  Archive,
  SquareStack,
  PackagePlus,
} from 'lucide-react';
import { SelectionBox } from '../components/SelectionBox';

import { Link as RouterLink, useNavigate, useSearchParams } from 'react-router';
import { api, ApiError, discoveryApi, firmwareApi, macrosApi, withMediaToken, DEFAULT_BACKUP_COMPATIBILITY, DEFAULT_AUTO_STOCK_SPOOL } from '../api/client';
import { invalidateDeletedPrinterAssignments, invalidatePrinterFleet } from '../utils/printerFleetInvalidation';
import { AutoStockSpoolFields } from '../components/AutoStockSpoolFields';
import { BulkPrinterToolbar, type BulkAction } from '../components/BulkPrinterToolbar';
import { BulkPrinterActionDialog } from '../components/BulkPrinterActionDialog';
import { BulkPrinterPlacementDialog } from '../components/BulkPrinterPlacementDialog';
import { PauseChip } from '../components/PauseChip';
import { formatDateOnly, formatETA, formatDuration, formatTimeOnly, parseUTCDate } from '../utils/date';
import type { Printer, PrinterCreate, PrinterStatus, AirductFan, AMSUnit, DiscoveredPrinter, FirmwareBatchItem, FirmwareUpdateInfo, FirmwareUploadStatus, LinkedSpoolInfo, SpoolAssignment, HMSError, Macro, InventorySpool, SmartPlug, PrinterDiagnosticResult, HeaterSensorKind, ScheduledDryingInput, DryingScheduleInput, DryingPlan } from '../api/client';
import { backupCompatibilityPatch } from './printersEditPayload';

// Source of truth for Spoolman ↔ AMS slot binding (upstream PR #1241).
// Mirrors backend `spoolman_slot_assignments` rows; PrintersPage subscribes to
// the bulk endpoint and drops a row into PrinterCard's prop bag.
// The status filter's options, and the only values it may hold. ⚠️ One list, so
// a saved filter cannot be validated against a set the dropdown has since moved
// on from.
const STATUS_FILTER_OPTIONS = [
  { value: 'all', labelKey: 'printers.filter.allStatuses' },
  { value: 'printing', labelKey: 'printers.status.printing' },
  { value: 'paused', labelKey: 'printers.status.paused' },
  { value: 'idle', labelKey: 'printers.status.idle' },
  { value: 'finished', labelKey: 'printers.status.finished' },
  { value: 'error', labelKey: 'printers.status.error' },
  { value: 'offline', labelKey: 'printers.status.offline' },
] as const;

function isKnownStatusFilter(value: string | null): boolean {
  return STATUS_FILTER_OPTIONS.some((option) => option.value === value);
}

export interface SpoolmanSlotAssignmentRow {
  printer_id: number;
  ams_id: number;
  tray_id: number;
  spoolman_spool_id: number;
}
import { Card, CardContent } from '../components/Card';
import { Button } from '../components/Button';
import { Select } from '../components/Select';
import { CardActionMenu, CardActionMenuItem } from '../components/CardActionMenu';
import { LocationAccessNote } from '../components/LocationAccessNote';
import { Modal } from '../components/Modal';
import { ConfirmModal } from '../components/ConfirmModal';
import { MaintenanceCausePrompt } from '../components/downtime/MaintenanceCausePrompt';
import { FileManagerModal } from '../components/FileManagerModal';
import { useEmbeddedCamera } from '../contexts/EmbeddedCameraContext';
import { CameraWall } from '../components/CameraWall';
import { saveCamWallControlsMode, savedCamWallControlsMode, type CamWallControlsMode } from '../components/camWallControls';
import { CAM_WALL_TILE_SIZE_KEY, DEFAULT_CAM_WALL_TILE_SIZE } from '../utils/camWallTileSize';
import { MQTTDebugModal } from '../components/MQTTDebugModal';
import { CalibrationModal } from '../components/CalibrationModal';
import { HMSErrorModal, filterKnownHMSErrors, hmsBrief } from '../components/HMSErrorModal';
import { PrinterQueueWidget } from '../components/PrinterQueueWidget';
import { PreviousFailureHold } from '../components/PreviousFailureHold';
import { FarmQueueScope, usePrinterQueueRows } from '../hooks/FarmQueueScope';
import { usePendingQueueItems, usePrintingQueueItems } from '../hooks/useQueueItems';
import { usePlateDefects } from '../hooks/usePlateDefects';
import { PlateDefectsRow } from '../components/PlateDefectsRow';
import { AMSHistoryModal } from '../components/AMSHistoryModal';
import { HeaterHistoryModal } from '../components/HeaterHistoryModal';
import { PlugPowerHistoryModal } from '../components/PlugPowerHistoryModal';
import { HeaterThermometer } from '../components/HeaterThermometer';
import { FilamentHoverCard, EmptySlotHoverCard } from '../components/FilamentHoverCard';
import { builtinAssignments, slotInventoryMode } from '../utils/slotInventoryMode';
import { LinkSpoolModal } from '../components/LinkSpoolModal';
import { AssignSpoolModal } from '../components/AssignSpoolModal';
import { hasRfidTag, type RfidTag } from '../utils/rfidTagLink';
import { LinkTagModal, type LinkTagTarget } from '../components/LinkTagModal';
import { ConfigureAmsSlotModal } from '../components/ConfigureAmsSlotModal';
import { AMSSettingsModal } from '../components/AMSSettingsModal';
import { AmsBackupModal } from '../components/AmsBackupModal';
import { PrinterSettingsModal } from '../components/PrinterSettingsModal';
import { FilamentCalibrationModal } from '../components/FilamentCalibrationModal';
import { CalibrationHistoryModal } from '../components/CalibrationHistoryModal';
import { partitionDroppedFiles, dropRejectionFor, dropRejectionKey } from '../utils/printableDrop';
import { isPrintable } from '../lib/fileTags';
import { useToast } from '../contexts/ToastContext';
import { ChamberLight } from '../components/icons/ChamberLight';
import { PlateClearedIcon } from '../components/icons/PlateClearedIcon';
import { SkipObjectsModal, SkipObjectsIcon } from '../components/SkipObjectsModal';
import { FileUploadModal } from '../components/FileUploadModal';
import { LibraryPickerModal } from '../components/LibraryPickerModal';
import { shouldShowClearPlateButton } from '../utils/plateClear';
import { QueueSequencer } from '../components/QueueSequencer';
import type { SequencedFile } from '../components/QueueSequencer';
import { PrintModal } from '../components/PrintModal';
import { PrinterInfoModal } from '../components/PrinterInfoModal';
import { ConnectionDiagnosticModal, DiagnosticChecklist } from '../components/ConnectionDiagnostic';
import { ExternalInputSettingsModal } from '../components/ExternalInputSettingsModal';
import { externalInputLink, externalInputName, useExternalInputs } from '../utils/externalInput';
import { getGlobalTrayId, getFillBarColor, getSpoolmanFillLevel, getFallbackSpoolTag, isBambuLabSpool, getEmptySlotKind, resolveSlotNozzleDiameter, resolveSlotNozzleFlow, amsSideBadge, formatSlotLabel, isAmsHtUnit, trayForSlot, amsHasLoadedTray, isDryerSlot, rackExternalForSlot } from '../utils/amsHelpers';
import { DRYING_FOCUS_RING, DRYING_TOUCH_HEIGHT, DryerSlotTiles, DryerSlotsHeader, DryingPlanSummary, DryingStatusView, type DryerTile } from '../components/DryingPopoverParts';
import { Toggle } from '../components/Toggle';
import {
  AmsType,
  EXTERNAL_AMS_ID,
  EXTERNAL_DEPUTY_ID,
  externalLabel,
  externalPrintTool,
  externalSlotIndex,
  externalsByPrintTool,
  isAmsHtId,
  isExternal,
  isZmulti,
  layoutAmsType,
  dryingCeiling,
  namesLoadedSource,
  printTool,
  slotKey,
  trayLayoutOf,
  unitName,
} from '../utils/trayIds';
import { FeedDirectionModal } from '../components/FeedDirectionModal';
import { getPrinterImage, getWifiStrength, hasDoorSensor, isPrinterCurrentlyDispatchable, mapModelCode } from '../utils/printer';
import { modelCompatibility } from '../utils/modelCompatibility';
import { OpenMonitorButton } from '../features/monitor/OpenMonitorButton';
import { useMonitorTarget } from '../features/monitor/useMonitorTarget';
import { useProgressiveListLength } from '../hooks/useProgressiveListLength';
import { useMountedPrinterPriority } from '../hooks/useMountedPrinterPriority';
import { useActiveFirmwareBatches } from '../hooks/useActiveFirmwareBatches';
import { firmwareBatchLabel } from '../utils/firmwareBatchLabel';
import { formatPrintName } from '../utils/printName';
import { compareFwVersions } from '../utils/firmwareVersion';
import { computePopoverPosition } from '../utils/popoverPosition';
import {
  isExternalSpoolHidden,
  setExternalSpoolHidden as persistExternalSpoolHidden,
} from '../utils/printerCardPrefs';
import { dryingPresetColumn, resolveDryingPresetKey, type DryingPreset } from '../utils/dryingPresets';
import { dryStartVerdict, isDryingParked, isDryingRunning } from '../utils/amsDrying';
import { dryingBlockedKey } from '../utils/dryingBlockers';
import { ALL_WEEKDAYS, DRYING_SCHEDULES_KEY, SCHEDULED_DRYINGS_KEY, WEEKDAY_BITS, WEEKDAY_NAMES, computeStartAfter, farmZoneDiffers, type DryingStartMode } from '../utils/scheduledDrying';
import { ScheduledDryingStrip } from '../components/ScheduledDryingStrip';

// AMS drying popover dimensions — w-[280px] on the popover (its dryer slot
// rows), estimated height covers header + slot rows + the plan's notes +
// filament select + temp slider + duration + start modes + rotate-tray toggle
// + buttons. Over-estimating is fine (flip-above kicks in slightly earlier);
// under-estimating leaves the popover clipped off the bottom (#1447).
const DRYING_POPOVER_WIDTH = 280;
const DRYING_POPOVER_ESTIMATED_HEIGHT = 560;
// The lowest temperature every AMS dryer takes, and the longest cycle the
// popover sends.
const DRYING_MIN_TEMP = 45;
const DRYING_MAX_HOURS = 72;
// How long Stop in the drying status view waits for its confirming second click.
const DRYING_STOP_CONFIRM_MS = 4000;
// "Restart with these settings" (upstream #3892): how long to wait for the AMS
// to report the stopped cycle over before sending the new one, polling once a
// second.
const DRYING_RESTART_POLL_MS = 1000;
const DRYING_RESTART_POLLS = 15;
// The stopped cycle was still not over after that wait (still drying, cooling
// or stopping): the new one is not sent. The start endpoint does not check
// whether the unit is still drying, and the old cycle's cooling state would
// then pass for the new cycle having started.
class DryingRestartNotIdleError extends Error {}
// A person's Stop of the unit came while the restart waited: the Stop wins and
// nothing is started.
class DryingRestartCancelledError extends Error {}
// How long to wait after a drying command is acked before declaring that the AMS
// never actually started (#2533). Generous: a unit runs its own pre-checks first.
const DRY_START_CONFIRM_MS = 30_000;
// A MODELS_WITH_CHAMBER_FAN set used to live here, deciding whether to draw the
// chamber-fan badge. It is gone: the printer reporting a chamber fan is what
// says it has one, and the backend now builds the whole fan list from that.
// A hand-kept model table can only ever be wrong about a machine it has not
// met — see the per-model-capability invariant in the vault.
import { FilamentSlotCircle } from '../components/FilamentSlotCircle';
import { getColorName, parseFilamentColor, isLightColor, resolveMultiColorName } from '../utils/colors';
import { formatSpoolDisplayName, DEFAULT_SPOOL_DISPLAY_TEMPLATE } from '../utils/spoolName';
import { groupByLocation } from '../utils/locationGroups';
import { groupByTag } from '../utils/tagGroups';
import { TagFilterMenu } from '../components/printers/TagFilterMenu';
import { parseIdList } from '../components/settings/staggerGroupIds';
import { StaggerLoadField } from '../components/StaggerLoadField';
import { LocationConditions } from '../components/zigbee/LocationConditions';
import { LocationCameras } from '../components/LocationCameras';
import { openCameraWindow, printerSource } from '../utils/cameraSource';
import {
  cameraViewModes, rememberCameraViewMode, resolveCameraViewMode, storedCameraViewMode, type CameraViewMode,
} from '../utils/cameraViewMode';
import { PrinterConditions } from '../components/zigbee/PrinterConditions';
import { PrinterHASensorRow } from '../components/PrinterHASensorRow';
import { AirductModal } from '../components/AirductModal';
import { TemperatureModal } from '../components/TemperatureModal';
import { PandaBreathTile } from '../components/PandaBreathTile';
import { MotionModal } from '../components/MotionModal';
import { invalidateQueueViews } from '../utils/queryInvalidation';
import { NO_AUTOFILL, NO_AUTOFILL_SECRET } from '../utils/noAutofill';

// Color names resolve via getColorName() which reads the backend color_catalog
// (loaded once at app startup by ColorCatalogProvider). Hardcoded hex/code tables
// were removed in 0.3.2 - they were structurally guaranteed to produce wrong
// names for any color the hand-maintained list didn't cover (upstream #857).


// formatPrintName extracted to utils/printName.ts so PrintersPage.tsx can
// keep react-refresh/only-export-components happy when the helper is imported
// by tests — upstream move for upstream #881 / #730 follow-ups.

// Format K value with 3 decimal places, default to 0.020 if null
function formatKValue(k: number | null | undefined): string {
  const value = k ?? 0.020;
  return value.toFixed(3);
}

// The K-profile value on the slot card itself, not only inside the hover card
// (upstream 8d1daab2). `k` arrives already resolved for this slot
// (utils/kprofile_lookup, both status shapers) and gated on the slot being
// loaded; falsy means no calibration is known for it. formatKValue()'s 0.020
// default is captioned in the hover card but would read as a measured K on
// this permanent, uncaptioned line, so an uncalibrated slot shows nothing. A
// ternary, not `k && <div/>`: a firmware-reported 0 would make that expression
// the number 0, and React renders numbers.
//
// `reserve` holds the row open on slots without a value whenever another slot
// on the same card has one, so every fill bar stays on one line.
function KValueLine({ k, reserve }: { k: number | null | undefined; reserve: boolean }) {
  const { t } = useTranslation();
  const className = 'text-[length:var(--pc-t8,8px)] text-bambu-gray tabular-nums leading-none truncate';
  if (!k) {
    return reserve ? <div className={className} aria-hidden="true">&nbsp;</div> : null;
  }
  // Short label with the full name on the title: a spelled-out "K Factor"
  // clipped the value itself at the narrowest slot width.
  return (
    <div className={className} data-hint={t('ams.kFactor')}>
      {t('ams.kFactorShort')} {formatKValue(k)}
    </div>
  );
}

// Nozzle side indicators (Bambu Lab style - square badge with L/R)
function NozzleBadge({ side }: { side: 'L' | 'R' }) {
  const { mode } = useTheme();
  const { t } = useTranslation();
  // Light mode: #e7f5e9 (light green), Dark mode: #1a4d2e (dark green)
  const bgColor = mode === 'dark' ? '#1a4d2e' : '#e7f5e9';
  return (
    <span
      className="inline-flex shrink-0 items-center justify-center w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] text-[length:var(--pc-t10,10px)] font-bold rounded"
      style={{ backgroundColor: bgColor, color: '#00ae42' }}
      data-hint={side === 'L' ? t('common.left') : t('common.right')}
    >
      {side}
    </span>
  );
}

// Filament Track Switch inlet indicator: the inlet's own letter, A or B, as the
// switch and BambuStudio ("Filament Inlet A") name it. Never L / R — an inlet
// reaches BOTH nozzles through the switch; only its outlets are fixed (OUT-A
// left, OUT-B right). A different colour from NozzleBadge for the same reason.
function InletBadge({ inlet, title }: { inlet: 'A' | 'B'; title: string }) {
  const { mode } = useTheme();
  const bgColor = mode === 'dark' ? '#1e3a5f' : '#e3f0fb';
  return (
    <span
      className="inline-flex shrink-0 items-center justify-center w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] text-[length:var(--pc-t10,10px)] font-bold rounded"
      style={{ backgroundColor: bgColor, color: '#3b82f6' }}
      data-hint={title}
      data-testid="ams-inlet-badge"
    >
      {inlet}
    </span>
  );
}

// Expand nozzle type codes to material names
// Handles full text ("hardened_steel"), 2-char codes ("HS"/"HH"), and 4-char codes ("HS01")
// Material mapping: 00=stainless steel, 01=hardened steel, 05=tungsten carbide
function nozzleTypeName(type: string, t: (key: string) => string): string {
  if (!type) return '';
  // Full text names (from main nozzle info)
  if (type.includes('hardened')) return t('printers.nozzleHardenedSteel');
  if (type.includes('stainless')) return t('printers.nozzleStainlessSteel');
  if (type.includes('tungsten')) return t('printers.nozzleTungstenCarbide');
  // 4-char codes (e.g. "HS01"): last 2 digits = material
  if (type.length >= 4) {
    const material = type.slice(2, 4);
    if (material === '00') return t('printers.nozzleStainlessSteel');
    if (material === '01') return t('printers.nozzleHardenedSteel');
    if (material === '05') return t('printers.nozzleTungstenCarbide');
  }
  // 2-digit numeric codes
  if (type === '00') return t('printers.nozzleStainlessSteel');
  if (type === '01') return t('printers.nozzleHardenedSteel');
  if (type === '05') return t('printers.nozzleTungstenCarbide');
  // 2-char alpha codes: H prefix = hardened steel
  if (type.startsWith('H')) return t('printers.nozzleHardenedSteel');
  return type;
}

// Parse flow type from nozzle type code
// HH = high flow, HS = standard/normal
function nozzleFlowName(type: string, t: (key: string) => string): string {
  if (!type) return '';
  if (type.startsWith('HH')) return t('printers.nozzleHighFlow');
  if (type.startsWith('HS')) return t('printers.nozzleStandardFlow');
  return '';
}

// Per-slot hover card for nozzle rack
// activeStatus: when true, show "Active" instead of "Mounted"/"Docked" (for hotend nozzles)
function NozzleSlotHoverCard({ slot, index, activeStatus, filamentName, children }: {
  slot: import('../api/client').NozzleRackSlot;
  index: number;
  activeStatus?: boolean;
  filamentName?: string;
  children: React.ReactNode;
}) {
  const { t } = useTranslation();
  const [isVisible, setIsVisible] = useState(false);
  const [position, setPosition] = useState<'top' | 'bottom'>('top');
  const triggerRef = useRef<HTMLDivElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const isEmpty = !slot.nozzle_diameter && !slot.nozzle_type;
  // On a toolhead = an id below 0x10 (Studio: a high nibble of 1 is the rack;
  // `stat` 1 means "data reliable", not "mounted" — upstream 0ca2a9b54).
  const isMounted = slot.id >= 0 && slot.id < 16;

  useEffect(() => {
    if (isVisible && triggerRef.current && cardRef.current) {
      const triggerRect = triggerRef.current.getBoundingClientRect();
      const cardHeight = cardRef.current.offsetHeight;
      const headerHeight = 56;
      const spaceAbove = triggerRect.top - headerHeight;
      const spaceBelow = window.innerHeight - triggerRect.bottom;
      if (spaceAbove < cardHeight + 12 && spaceBelow > spaceAbove) {
        setPosition('bottom');
      } else {
        setPosition('top');
      }
    }
  }, [isVisible]);

  const handleMouseEnter = () => {
    if (timeoutRef.current) clearTimeout(timeoutRef.current);
    timeoutRef.current = setTimeout(() => setIsVisible(true), 80);
  };

  const handleMouseLeave = () => {
    if (timeoutRef.current) clearTimeout(timeoutRef.current);
    timeoutRef.current = setTimeout(() => setIsVisible(false), 100);
  };

  useEffect(() => {
    return () => {
      if (timeoutRef.current) clearTimeout(timeoutRef.current);
    };
  }, []);

  const filamentCss = parseFilamentColor(slot.filament_color);
  const typeFull = nozzleTypeName(slot.nozzle_type, t);
  const flowFull = nozzleFlowName(slot.nozzle_type, t);

  return (
    <div
      ref={triggerRef}
      className="relative"
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
    >
      {children}

      {isVisible && (
        <div
          ref={cardRef}
          className={`
            absolute left-1/2 -translate-x-1/2 z-50
            ${position === 'top' ? 'bottom-full mb-2' : 'top-full mt-2'}
            animate-in fade-in-0 zoom-in-95 duration-150
          `}
          style={{ maxWidth: 'calc(100vw - 24px)' }}
        >
          <div className="w-44 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl overflow-hidden backdrop-blur-sm">
            {isEmpty ? (
              <div className="px-3 py-2 text-xs text-bambu-gray text-center whitespace-nowrap">
                {t('printers.nozzleSlotEmpty', { slot: index + 1 })}
              </div>
            ) : (
              <div className="p-2.5 space-y-1.5">
                {/* Diameter */}
                <div className="flex items-center justify-between">
                  <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.nozzleDiameter')}</span>
                  <span className="text-xs text-white font-semibold">{slot.nozzle_diameter} mm</span>
                </div>

                {/* Type */}
                {typeFull && (
                  <div className="flex items-center justify-between">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.nozzleType')}</span>
                    <span className="text-xs text-white font-semibold truncate max-w-[100px]">{typeFull}</span>
                  </div>
                )}

                {/* Flow (hide if empty) */}
                {flowFull && (
                  <div className="flex items-center justify-between">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.nozzleFlow')}</span>
                    <span className="text-xs text-white font-semibold">{flowFull}</span>
                  </div>
                )}

                {/* Status badge */}
                <div className="flex items-center justify-between">
                  <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.nozzleStatus')}</span>
                  <span className={`text-[length:var(--pc-t10,10px)] font-bold px-1.5 py-0.5 rounded ${
                    activeStatus || isMounted
                      ? 'bg-green-900/50 text-green-400'
                      : 'bg-bambu-dark-tertiary text-bambu-gray'
                  }`}>
                    {activeStatus ? t('printers.nozzleActive') : isMounted ? t('printers.nozzleMounted') : t('printers.nozzleDocked')}
                  </span>
                </div>

                {/* A direct rack (H3C, P3C): the PrintTool and the hotend's own temperature */}
                {slot.print_tool != null && (
                  <div className="flex items-center justify-between">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.rackAms.printTool')}</span>
                    <span className="text-xs text-white font-semibold">{slot.print_tool}</span>
                  </div>
                )}
                {slot.print_tool != null && slot.current_temp != null && (
                  <div className="flex items-center justify-between">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.rackAms.hotendTemp')}</span>
                    <span className="text-xs text-white font-semibold">
                      {Math.round(slot.current_temp)}°{slot.target_temp ? ` / ${Math.round(slot.target_temp)}°` : ''}
                    </span>
                  </div>
                )}

                {/* Wear (hide if null) */}
                {slot.wear != null && (
                  <div className="flex items-center justify-between">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.nozzleWear')}</span>
                    <span className="text-xs text-white font-semibold">{slot.wear}%</span>
                  </div>
                )}

                {/* Used time and switch count — only when the firmware reports them */}
                {slot.print_time_s != null && (
                  <div className="flex items-center justify-between">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.nozzleUsedTime')}</span>
                    <span className="text-xs text-white font-semibold">{formatDuration(slot.print_time_s, t)}</span>
                  </div>
                )}
                {slot.switch_count != null && (
                  <div className="flex items-center justify-between">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.nozzleSwitchCount')}</span>
                    <span className="text-xs text-white font-semibold">{slot.switch_count}</span>
                  </div>
                )}

                {/* Max Temp (hide if 0) */}
                {slot.max_temp > 0 && (
                  <div className="flex items-center justify-between">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.nozzleMaxTemp')}</span>
                    <span className="text-xs text-white font-semibold">{slot.max_temp}°C</span>
                  </div>
                )}

                {/* Serial (hide if empty) */}
                {slot.serial_number && (
                  <div className="flex items-center justify-between">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.nozzleSerial')}</span>
                    <span className="text-[length:var(--pc-t10,10px)] text-white font-mono truncate max-w-[80px]">{slot.serial_number}</span>
                  </div>
                )}

                {/* Filament: material type + color swatch (hide if no color) */}
                {(filamentCss || slot.filament_type) && (
                  <div className="flex items-center justify-between">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{t('printers.nozzleFilament')}</span>
                    <div className="flex items-center gap-1">
                      {filamentCss && (
                        <div className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] rounded-sm border border-white/20" style={{ backgroundColor: filamentCss }} />
                      )}
                      <span className="text-[length:var(--pc-t10,10px)] text-white font-semibold truncate max-w-[100px]">{filamentName || slot.filament_type || slot.filament_id || ''}</span>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Arrow pointer */}
          <div
            className={`
              absolute left-1/2 -translate-x-1/2 w-0 h-0
              border-l-[6px] border-l-transparent
              border-r-[6px] border-r-transparent
              ${position === 'top'
                ? 'top-full border-t-[6px] border-t-bambu-dark-tertiary'
                : 'bottom-full border-b-[6px] border-b-bambu-dark-tertiary'}
            `}
          />
        </div>
      )}
    </div>
  );
}

// Dual-nozzle hover card showing L and R nozzle details side by side
function DualNozzleHoverCard({ leftSlot, rightSlot, activeNozzle, filamentInfo, children }: {
  leftSlot?: import('../api/client').NozzleRackSlot;
  rightSlot?: import('../api/client').NozzleRackSlot;
  activeNozzle: 'L' | 'R';
  filamentInfo?: Record<string, { name: string; k: number | null }>;
  children: React.ReactNode;
}) {
  const { t } = useTranslation();
  const [isVisible, setIsVisible] = useState(false);
  const [position, setPosition] = useState<'top' | 'bottom'>('top');
  const triggerRef = useRef<HTMLDivElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (isVisible && triggerRef.current && cardRef.current) {
      const triggerRect = triggerRef.current.getBoundingClientRect();
      const cardHeight = cardRef.current.offsetHeight;
      const headerHeight = 56;
      const spaceAbove = triggerRect.top - headerHeight;
      const spaceBelow = window.innerHeight - triggerRect.bottom;
      if (spaceAbove < cardHeight + 12 && spaceBelow > spaceAbove) {
        setPosition('bottom');
      } else {
        setPosition('top');
      }
    }
  }, [isVisible]);

  const handleMouseEnter = () => {
    if (timeoutRef.current) clearTimeout(timeoutRef.current);
    timeoutRef.current = setTimeout(() => setIsVisible(true), 80);
  };

  const handleMouseLeave = () => {
    if (timeoutRef.current) clearTimeout(timeoutRef.current);
    timeoutRef.current = setTimeout(() => setIsVisible(false), 100);
  };

  useEffect(() => {
    return () => { if (timeoutRef.current) clearTimeout(timeoutRef.current); };
  }, []);

  if (!leftSlot && !rightSlot) return <>{children}</>;

  const renderColumn = (slot: import('../api/client').NozzleRackSlot, side: 'L' | 'R') => {
    const isActive = activeNozzle === side;
    const typeFull = nozzleTypeName(slot.nozzle_type, t);
    const flowFull = nozzleFlowName(slot.nozzle_type, t);
    const filamentCss = parseFilamentColor(slot.filament_color);
    const filamentName = slot.filament_id ? filamentInfo?.[slot.filament_id]?.name : undefined;
    return (
      <div className="flex-1 space-y-1.5">
        <div className={`text-[length:var(--pc-t10,10px)] font-bold pb-1 border-b border-bambu-dark-tertiary/50 ${isActive ? 'text-amber-700 dark:text-amber-400' : 'text-bambu-gray'}`}>
          {side === 'L' ? t('common.left') : t('common.right')}
        </div>
        {slot.nozzle_diameter && (
          <div className="flex items-center justify-between">
            <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.nozzleDiameter')}</span>
            <span className="text-xs text-white font-semibold">{slot.nozzle_diameter} mm</span>
          </div>
        )}
        {typeFull && (
          <div className="flex items-center justify-between">
            <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.nozzleType')}</span>
            <span className="text-[length:var(--pc-t10,10px)] text-white font-semibold">{typeFull}</span>
          </div>
        )}
        {flowFull && (
          <div className="flex items-center justify-between">
            <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.nozzleFlow')}</span>
            <span className="text-[length:var(--pc-t10,10px)] text-white font-semibold">{flowFull}</span>
          </div>
        )}
        <div className="flex items-center justify-between">
          <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.nozzleStatus')}</span>
          <span className={`text-[length:var(--pc-t10,10px)] font-bold px-1.5 py-0.5 rounded ${
            isActive
              ? 'bg-green-900/50 text-green-400'
              : 'bg-bambu-dark-tertiary text-bambu-gray'
          }`}>
            {isActive ? t('printers.nozzleActive') : t('printers.nozzleIdle')}
          </span>
        </div>
        {slot.wear != null && (
          <div className="flex items-center justify-between">
            <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.nozzleWear')}</span>
            <span className="text-xs text-white font-semibold">{slot.wear}%</span>
          </div>
        )}
        {slot.print_time_s != null && (
          <div className="flex items-center justify-between">
            <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.nozzleUsedTime')}</span>
            <span className="text-xs text-white font-semibold">{formatDuration(slot.print_time_s, t)}</span>
          </div>
        )}
        {slot.switch_count != null && (
          <div className="flex items-center justify-between">
            <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.nozzleSwitchCount')}</span>
            <span className="text-xs text-white font-semibold">{slot.switch_count}</span>
          </div>
        )}
        {/* Serial and max temp only available on the right (removable) nozzle */}
        {side === 'R' && slot.max_temp > 0 && (
          <div className="flex items-center justify-between">
            <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.nozzleMaxTemp')}</span>
            <span className="text-xs text-white font-semibold">{slot.max_temp}°C</span>
          </div>
        )}
        {side === 'R' && slot.serial_number && (
          <div className="flex items-center justify-between">
            <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.nozzleSerial')}</span>
            <span className="text-[length:var(--pc-t10,10px)] text-white font-mono">{slot.serial_number}</span>
          </div>
        )}
        {(filamentCss || slot.filament_type || slot.filament_id) && (
          <div className="flex items-center justify-between">
            <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.nozzleFilament')}</span>
            <div className="flex items-center gap-1">
              {filamentCss && (
                <div className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] rounded-sm border border-white/20" style={{ backgroundColor: filamentCss }} />
              )}
              <span className="text-[length:var(--pc-t10,10px)] text-white font-semibold truncate max-w-[100px]">
                {filamentName || slot.filament_type || slot.filament_id || ''}
              </span>
            </div>
          </div>
        )}
      </div>
    );
  };

  return (
    <div
      ref={triggerRef}
      className="relative flex-1"
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
    >
      {children}

      {isVisible && (
        <div
          ref={cardRef}
          className={`
            absolute left-1/2 -translate-x-1/2 z-50
            ${position === 'top' ? 'bottom-full mb-2' : 'top-full mt-2'}
            animate-in fade-in-0 zoom-in-95 duration-150
          `}
          style={{ maxWidth: 'calc(100vw - 24px)' }}
        >
          <div className="w-96 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl overflow-hidden backdrop-blur-sm">
            <div className="p-2.5 flex gap-3">
              {leftSlot && renderColumn(leftSlot, 'L')}
              {leftSlot && rightSlot && <div className="w-px bg-bambu-dark-tertiary/50" />}
              {rightSlot && renderColumn(rightSlot, 'R')}
            </div>
          </div>

          {/* Arrow pointer */}
          <div
            className={`
              absolute left-1/2 -translate-x-1/2 w-0 h-0
              border-l-[6px] border-l-transparent
              border-r-[6px] border-r-transparent
              ${position === 'top'
                ? 'top-full border-t-[6px] border-t-bambu-dark-tertiary'
                : 'bottom-full border-b-[6px] border-b-bambu-dark-tertiary'}
            `}
          />
        </div>
      )}
    </div>
  );
}

// H2C Nozzle Rack Card - compact single row showing 6-position tool-changer dock
/** Chip size for the six rack slots, by card size.
 *
 *  The chips were a hard-coded 28px at every card size while the type and
 *  icons around them grew, so setting the card larger left a shrunken strip
 *  beside neighbours that had scaled. S and M are unchanged, as they are for
 *  every other property that scales with the card. */
function rackChipClass(cardSize: number): string {
  switch (cardSize) {
    case 3: return 'w-8 h-8 text-[length:var(--pc-t11,11px)]';
    case 4: return 'w-10 h-10 text-[13px]';
    default: return 'w-[var(--pc-i7,1.75rem)] h-[var(--pc-i7,1.75rem)] text-[length:var(--pc-t10,10px)]';
  }
}

function NozzleRackCard({ slots, filamentInfo, cardSize = 2, directRackSize = 0 }: { slots: import('../api/client').NozzleRackSlot[]; filamentInfo?: Record<string, { name: string; k: number | null }>; cardSize?: number; directRackSize?: number }) {
  const { t } = useTranslation();
  if (directRackSize > 0) {
    return <DirectRackCard slots={slots} filamentInfo={filamentInfo} cardSize={cardSize} rackSize={directRackSize} />;
  }
  // Rack nozzles only (IDs >= 2) - excludes L/R hotend nozzles (IDs 0, 1).
  // H2C rack slot IDs are fixed at 16..21. When a nozzle is picked up into the
  // hotend the firmware omits that rack ID entirely, so we must map by the fixed
  // base - computing it from min(present IDs) shifts everything left when slot 16
  // is the one currently mounted (upstream #943).
  const rackNozzles = slots.filter(s => s.id >= 2);
  const RACK_SIZE = 6;
  const RACK_BASE_ID = 16;
  const rackSlots: (import('../api/client').NozzleRackSlot)[] = Array.from(
    { length: RACK_SIZE },
    (_, i) => rackNozzles.find(s => s.id === RACK_BASE_ID + i) ?? {
      id: -(i + 1), nozzle_type: '', nozzle_diameter: '', wear: null, stat: null,
      max_temp: 0, serial_number: '', filament_color: '', filament_id: '', filament_type: '',
    },
  );

  return (
    // Sized to its contents rather than growing (upstream d0e217f6): the six
    // chips are fixed-size, so any extra width is dead space taken from the
    // temperature cards beside it — flex-1 with a 0 basis, which wrap their
    // values ("220° / 220°") as soon as they lose it. Shrink stays enabled so
    // the card still gives way on a narrow printer card instead of overflowing.
    <div className="text-center px-2.5 py-1.5 bg-bambu-dark rounded-lg flex-[0_1_auto] flex flex-col justify-center">
      <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray mb-1">{t('printers.nozzleRack')}</p>
      <div className="flex gap-[3px] justify-center">
        {rackSlots.map((slot, i) => {
          const isEmpty = !slot.nozzle_diameter && !slot.nozzle_type;
          const filamentBg = !isEmpty ? parseFilamentColor(slot.filament_color) : null;
          const lightBg = filamentBg ? isLightColor(slot.filament_color) : false;

          return (
            <NozzleSlotHoverCard key={slot.id >= 0 ? slot.id : `empty-${i}`} slot={slot} index={i} filamentName={slot.filament_id ? filamentInfo?.[slot.filament_id]?.name : undefined}>
              <div className="flex flex-col items-center gap-0.5">
                <div
                  className={`${rackChipClass(cardSize)} rounded flex items-center justify-center cursor-default transition-colors border-b-2 ${
                    isEmpty
                      ? 'bg-bambu-dark-tertiary/20 border-bambu-dark-tertiary/20'
                      : 'bg-bambu-dark-tertiary/40 border-bambu-dark-tertiary/40'
                  }`}
                  style={filamentBg ? { backgroundColor: filamentBg } : undefined}
                >
                  <span
                    data-rack-diameter
                    className={`font-semibold ${isEmpty ? 'text-bambu-gray/30' : lightBg ? 'text-black/80' : 'text-white'}`}
                    style={filamentBg && !lightBg ? { textShadow: '0 1px 3px rgba(0,0,0,0.9)' } : undefined}
                  >
                    {isEmpty ? '-' : (slot.nozzle_diameter || '?')}
                  </span>
                </div>
                {/* Physical rack position (upstream d0e217f6), so "the nozzle in
                    R4" — the print dialog's rack picker names positions the same
                    way — can be acted on without counting chips. Positional: an
                    empty slot keeps its number. Below the chip, not in it: the
                    chip already carries the diameter over the filament colour. */}
                <span
                  data-rack-position
                  className="text-[length:var(--pc-t8,8px)] leading-none tabular-nums text-bambu-gray/70"
                >
                  {i + 1}
                </span>
              </div>
            </NozzleSlotHoverCard>
          );
        })}
      </div>
    </div>
  );
}

/**
 * A direct-connected rack (H3C, P3C): one chip per PrintTool, by the hotend's
 * fixed dock (`addr_id`), so the hotend on the toolhead keeps its number. The
 * number is the PrintTool a person reads (addr + 1); the toolhead's hotend is
 * marked; each hotend's own temperature is in its hover card. Shown, not
 * commanded (N01 stage C).
 */
function DirectRackCard({ slots, filamentInfo, cardSize, rackSize }: { slots: import('../api/client').NozzleRackSlot[]; filamentInfo?: Record<string, { name: string; k: number | null }>; cardSize: number; rackSize: number }) {
  const { t } = useTranslation();
  const positions = Array.from({ length: rackSize }, (_, addr) => slots.find(s => s.addr_id === addr) ?? null);
  return (
    <div className="text-center px-2.5 py-1.5 bg-bambu-dark rounded-lg flex-[0_1_auto] flex flex-col justify-center">
      <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray mb-1">{t('printers.nozzleRack')}</p>
      <div className="flex flex-wrap gap-[3px] justify-center">
        {positions.map((slot, addr) => {
          const isEmpty = !slot || (!slot.nozzle_diameter && !slot.nozzle_type);
          const onToolhead = !!slot && slot.id >= 0 && slot.id < 16;
          const filamentBg = slot && !isEmpty ? parseFilamentColor(slot.filament_color) : null;
          const lightBg = filamentBg && slot ? isLightColor(slot.filament_color) : false;
          const chip = (
            <div className="flex flex-col items-center gap-0.5">
              <div
                className={`${rackChipClass(cardSize)} rounded flex items-center justify-center cursor-default transition-colors border-b-2 ${
                  onToolhead ? 'ring-1 ring-bambu-green ' : ''
                }${
                  isEmpty
                    ? 'bg-bambu-dark-tertiary/20 border-bambu-dark-tertiary/20'
                    : 'bg-bambu-dark-tertiary/40 border-bambu-dark-tertiary/40'
                }`}
                style={filamentBg ? { backgroundColor: filamentBg } : undefined}
                data-hint={onToolhead ? t('printers.nozzleMounted') : undefined}
              >
                <span
                  data-rack-diameter
                  className={`font-semibold ${isEmpty ? 'text-bambu-gray/30' : lightBg ? 'text-black/80' : 'text-white'}`}
                  style={filamentBg && !lightBg ? { textShadow: '0 1px 3px rgba(0,0,0,0.9)' } : undefined}
                >
                  {isEmpty ? '-' : (slot?.nozzle_diameter || '?')}
                </span>
              </div>
              <span
                data-rack-position
                className={`text-[length:var(--pc-t8,8px)] leading-none tabular-nums ${onToolhead ? 'text-bambu-green' : 'text-bambu-gray/70'}`}
              >
                {addr + 1}
              </span>
            </div>
          );
          return slot ? (
            <NozzleSlotHoverCard key={`addr-${addr}`} slot={slot} index={addr} filamentName={slot.filament_id ? filamentInfo?.[slot.filament_id]?.name : undefined}>
              {chip}
            </NozzleSlotHoverCard>
          ) : (
            <div key={`addr-${addr}`}>{chip}</div>
          );
        })}
      </div>
    </div>
  );
}

// Water drop SVG - empty outline (Bambu Lab style from bambu-humidity)
function WaterDropEmpty({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 36 54" fill="none" xmlns="http://www.w3.org/2000/svg">
      <path d="M17.8131 0.00538C18.4463 -0.15091 20.3648 3.14642 20.8264 3.84781C25.4187 10.816 35.3089 26.9368 35.9383 34.8694C37.4182 53.5822 11.882 61.3357 2.53721 45.3789C-1.73471 38.0791 0.016 32.2049 3.178 25.0232C6.99221 16.3662 12.6411 7.90372 17.8131 0.00538ZM18.3738 7.24807L17.5881 7.48441C14.4452 12.9431 10.917 18.2341 8.19369 23.9368C4.6808 31.29 1.18317 38.5479 7.69403 45.5657C17.3058 55.9228 34.9847 46.8808 31.4604 32.8681C29.2558 24.0969 22.4207 15.2913 18.3776 7.24807H18.3738Z" fill="#C3C2C1"/>
    </svg>
  );
}

// Water drop SVG - half filled with blue water (Bambu Lab style from bambu-humidity)
function WaterDropHalf({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 35 53" fill="none" xmlns="http://www.w3.org/2000/svg">
      <path d="M17.3165 0.0038C17.932 -0.14959 19.7971 3.08645 20.2458 3.77481C24.7103 10.6135 34.3251 26.4346 34.937 34.2198C36.3757 52.5848 11.5505 60.1942 2.46584 44.534C-1.68714 37.3735 0.0148 31.6085 3.08879 24.5603C6.79681 16.0605 12.2884 7.75907 17.3165 0.0038ZM17.8615 7.11561L17.0977 7.34755C14.0423 12.7048 10.6124 17.8974 7.96483 23.4941C4.54975 30.7107 1.14949 37.8337 7.47908 44.721C16.8233 54.8856 34.01 46.0117 30.5838 32.2595C28.4405 23.6512 21.7957 15.0093 17.8652 7.11561H17.8615Z" fill="#C3C2C1"/>
      <path d="M5.03547 30.112C9.64453 30.4936 11.632 35.7985 16.4154 35.791C19.6339 35.7873 20.2161 33.2283 22.3853 31.6197C31.6776 24.7286 33.5835 37.4894 27.9881 44.4254C18.1878 56.5653 -1.16063 44.6013 5.03917 30.1158L5.03547 30.112Z" fill="#1F8FEB"/>
    </svg>
  );
}

// Water drop SVG - fully filled with blue water (Bambu Lab style from bambu-humidity)
function WaterDropFull({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 36 54" fill="none" xmlns="http://www.w3.org/2000/svg">
      <path d="M17.9625 4.48059L4.77216 26.3154L2.08228 40.2175L10.0224 50.8414H23.1594L33.3246 42.1693V30.2455L17.9625 4.48059Z" fill="#1F8FEB"/>
      <path d="M17.7948 0.00538C18.4273 -0.15091 20.3438 3.14642 20.8048 3.84781C25.3921 10.816 35.2715 26.9368 35.9001 34.8694C37.3784 53.5822 11.8702 61.3357 2.53562 45.3789C-1.73163 38.0829 0.0134 32.2087 3.1757 25.027C6.98574 16.3662 12.6284 7.90372 17.7948 0.00538ZM18.3549 7.24807L17.57 7.48441C14.4306 12.9431 10.9063 18.2341 8.1859 23.9368C4.67686 31.29 1.18305 38.5479 7.68679 45.5657C17.2881 55.9228 34.9476 46.8808 31.4271 32.8681C29.2249 24.0969 22.3974 15.2913 18.3587 7.24807H18.3549Z" fill="#C3C2C1"/>
    </svg>
  );
}

// Thermometer SVG - empty outline
function ThermometerEmpty({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 12 20" fill="none" xmlns="http://www.w3.org/2000/svg">
      <path d="M6 0.5C4.6 0.5 3.5 1.6 3.5 3V12.1C2.6 12.8 2 13.9 2 15C2 17.2 3.8 19 6 19C8.2 19 10 17.2 10 15C10 13.9 9.4 12.8 8.5 12.1V3C8.5 1.6 7.4 0.5 6 0.5Z" stroke="#C3C2C1" strokeWidth="1" fill="none"/>
      <circle cx="6" cy="15" r="2.5" stroke="#C3C2C1" strokeWidth="1" fill="none"/>
    </svg>
  );
}

// Thermometer SVG - half filled (gold - same as humidity fair)
function ThermometerHalf({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 12 20" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="4.5" y="8" width="3" height="4.5" fill="#d4a017" rx="0.5"/>
      <circle cx="6" cy="15" r="2" fill="#d4a017"/>
      <path d="M6 0.5C4.6 0.5 3.5 1.6 3.5 3V12.1C2.6 12.8 2 13.9 2 15C2 17.2 3.8 19 6 19C8.2 19 10 17.2 10 15C10 13.9 9.4 12.8 8.5 12.1V3C8.5 1.6 7.4 0.5 6 0.5Z" stroke="#C3C2C1" strokeWidth="1" fill="none"/>
    </svg>
  );
}

// Nozzle icon — schematic hot-end view (filament body + heater block + tip).
// Added for visual parity with the thermometer icons on the dual-nozzle card
// that previously had no icon at all (#1115).
function NozzleIcon({ className }: { className?: string }) {
  return (
    <svg
      className={className}
      viewBox="0 0 24 24"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <rect x="9.2" y="3.4" width="5.6" height="8.1" />
      <rect x="6" y="11.5" width="12.1" height="3.7" />
      <path d="M 7.3 15.2 L 12.1 19.6 L 16.7 15.2" />
    </svg>
  );
}

// Thermometer SVG - fully filled (red - same as humidity bad)
function ThermometerFull({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 12 20" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="4.5" y="3" width="3" height="9.5" fill="#c62828" rx="0.5"/>
      <circle cx="6" cy="15" r="2" fill="#c62828"/>
      <path d="M6 0.5C4.6 0.5 3.5 1.6 3.5 3V12.1C2.6 12.8 2 13.9 2 15C2 17.2 3.8 19 6 19C8.2 19 10 17.2 10 15C10 13.9 9.4 12.8 8.5 12.1V3C8.5 1.6 7.4 0.5 6 0.5Z" stroke="#C3C2C1" strokeWidth="1" fill="none"/>
    </svg>
  );
}

// HeaterThermometer moved to components/HeaterThermometer.tsx (shared with the Heater History window)

// Hide/show the external spool in the filament row. Pinned to the right-hand
// end of the section header: this is a view preference for the row, not a
// property of the printer, and the affordance stays where it applies rather
// than moving to a settings page — so the choice is discoverable and
// reversible in the same place.
interface ExternalSpoolToggleProps {
  hidden: boolean;
  onClick: () => void;
}

function ExternalSpoolToggle({ hidden, onClick }: ExternalSpoolToggleProps) {
  const { t } = useTranslation();
  const title = hidden ? t('printers.externalSpool.show') : t('printers.externalSpool.hide');

  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={hidden}
      data-hint={title}
      aria-label={title}
      className={`p-1 rounded transition-colors ${
        hidden
          ? 'bg-bambu-green/20 text-bambu-green hover:bg-bambu-green/30'
          : 'text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary/30'
      }`}
    >
      {hidden ? <EyeOff className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" /> : <Eye className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />}
    </button>
  );
}

// Humidity indicator with water drop that fills based on level (Bambu Lab style)
// Reference: https://github.com/theicedmango/bambu-humidity
interface HumidityIndicatorProps {
  humidity: number | string;
  goodThreshold?: number;  // <= this is green
  fairThreshold?: number;  // <= this is orange, > is red
  onClick?: () => void;
  compact?: boolean;  // Smaller version for grid layout
}

function HumidityIndicator({ humidity, goodThreshold = 40, fairThreshold = 60, onClick, compact }: HumidityIndicatorProps) {
  const { t } = useTranslation();
  const humidityValue = typeof humidity === 'string' ? parseInt(humidity, 10) : humidity;
  const good = typeof goodThreshold === 'number' ? goodThreshold : 40;
  const fair = typeof fairThreshold === 'number' ? fairThreshold : 60;

  // Status thresholds (configurable via settings)
  // Good: ≤goodThreshold (green #22a352), Fair: ≤fairThreshold (gold #d4a017), Bad: >fairThreshold (red #c62828)
  let textColor: string;
  let statusText: string;

  if (isNaN(humidityValue)) {
    textColor = '#C3C2C1';
    statusText = t('printers.ams.status.unknown');
  } else if (humidityValue <= good) {
    textColor = '#22a352'; // Green - Good
    statusText = t('printers.ams.status.good');
  } else if (humidityValue <= fair) {
    textColor = '#d4a017'; // Gold - Fair
    statusText = t('printers.ams.status.fair');
  } else {
    textColor = '#c62828'; // Red - Bad
    statusText = t('printers.ams.status.bad');
  }

  // Fill level based on status: Good=Empty (dry), Fair=Half, Bad=Full (wet)
  let DropComponent: React.FC<{ className?: string }>;
  if (isNaN(humidityValue)) {
    DropComponent = WaterDropEmpty;
  } else if (humidityValue <= good) {
    DropComponent = WaterDropEmpty; // Good - empty drop (dry)
  } else if (humidityValue <= fair) {
    DropComponent = WaterDropHalf; // Fair - half filled
  } else {
    DropComponent = WaterDropFull; // Bad - full (too humid)
  }

  return (
    <button
      type="button"
      onClick={onClick}
      className={`flex items-center gap-1 ${onClick ? 'cursor-pointer hover:opacity-80 transition-opacity' : ''}`}
      data-hint={`${t('printers.ams.humidityHint', { value: humidityValue, status: statusText })}${onClick ? ` ${t('printers.ams.clickForHistory')}` : ''}`}
    >
      <DropComponent className={compact ? "w-2.5 h-3" : "w-3 h-4"} />
      <span className={`font-medium tabular-nums ${compact ? 'text-[length:var(--pc-t10,10px)]' : 'text-xs'}`} style={{ color: textColor }}>{humidityValue}%</span>
    </button>
  );
}

// Temperature indicator with dynamic icon and coloring
interface TemperatureIndicatorProps {
  temp: number;
  goodThreshold?: number;  // <= this is blue
  fairThreshold?: number;  // <= this is orange, > is red
  onClick?: () => void;
  compact?: boolean;  // Smaller version for grid layout
}

function TemperatureIndicator({ temp, goodThreshold = 28, fairThreshold = 35, onClick, compact }: TemperatureIndicatorProps) {
  const { t } = useTranslation();
  // Ensure thresholds are numbers
  const good = typeof goodThreshold === 'number' ? goodThreshold : 28;
  const fair = typeof fairThreshold === 'number' ? fairThreshold : 35;

  let textColor: string;
  let statusText: string;
  let ThermoComponent: React.FC<{ className?: string }>;

  if (temp <= good) {
    textColor = '#22a352'; // Green - good (same as humidity)
    statusText = t('printers.ams.status.good');
    ThermoComponent = ThermometerEmpty;
  } else if (temp <= fair) {
    textColor = '#d4a017'; // Gold - fair (same as humidity)
    statusText = t('printers.ams.status.fair');
    ThermoComponent = ThermometerHalf;
  } else {
    textColor = '#c62828'; // Red - bad (same as humidity)
    statusText = t('printers.ams.status.bad');
    ThermoComponent = ThermometerFull;
  }

  return (
    <button
      type="button"
      onClick={onClick}
      className={`flex items-center gap-1 ${onClick ? 'cursor-pointer hover:opacity-80 transition-opacity' : ''}`}
      data-hint={`${t('printers.ams.temperatureHint', { value: temp, status: statusText })}${onClick ? ` ${t('printers.ams.clickForHistory')}` : ''}`}
    >
      <ThermoComponent className={compact ? "w-2.5 h-3" : "w-3 h-4"} />
      <span className={`tabular-nums text-right whitespace-nowrap ${compact ? 'text-[length:var(--pc-t10,10px)] min-w-[calc(var(--pc-i4,1rem)*2)]' : 'w-12'}`} style={{ color: textColor }}>{temp}°C</span>
    </button>
  );
}

// Get AMS label: AMS-A/B/C/D for regular AMS, HT-A/B for AMS-HT (single spool)
// The unit id is the source of truth (128-135 = AMS-HT), never how many trays a
// unit listed: a regular AMS can report only some of them. The second argument
// is kept so the call sites need not change.
function getAmsLabel(amsId: number | string, _trayCount?: number, amsType?: number | null): string {
  // Ensure amsId is a number (backend might send string)
  const id = typeof amsId === 'string' ? parseInt(amsId, 10) : amsId;
  const safeId = isNaN(id) ? 0 : id;
  // AMS-A.., HT-A.., AMS-3H / AMS-3P (utils/trayIds.unitName).
  return unitName(safeId, amsType);
}


// isBambuLabSpool moved to ../utils/amsHelpers (upstream PR #1241).

export function CoverImage({ url, printName, paused }: { url: string | null; printName?: string; paused?: boolean }) {
  const { t } = useTranslation();
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState(false);
  const [showOverlay, setShowOverlay] = useState(false);
  const imgRef = useRef<HTMLImageElement>(null);

  // Cache-bust the image URL when the print name changes so the browser
  // fetches the new cover instead of serving the stale cached image.
  const cacheBustedUrl = useMemo(() => {
    if (!url) return null;
    const sep = url.includes('?') ? '&' : '?';
    return withMediaToken(`${url}${sep}v=${encodeURIComponent(printName || Date.now().toString())}`);
  }, [url, printName]);

  // Re-evaluate load state when the image URL changes, and ⚠️ ASK THE ELEMENT
  // whether it is already showing something rather than assuming it is not.
  //
  // `onLoad` used to be the only thing that could set `loaded`, and this
  // effect reset it to false unconditionally. That is right when the URL
  // really changes — but it also runs on MOUNT, and the two are not the same
  // situation. The URL is cache-busted on the print NAME, which is constant
  // for the duration of a print, so navigating away from this page and back
  // re-mounts with a byte-identical src that the browser serves from its
  // in-memory cache. The `load` event for a cache hit and React's
  // passive-effect flush are both plain tasks with no ordering between them,
  // so when `load` won, this effect ran afterwards and undid it: `loaded`
  // stayed false, the img stayed `hidden`, and the placeholder sat there
  // until a full reload. Nothing recovered it, because the URL never changes
  // again during the print and so this effect never re-runs.
  //
  // Being a race, it reproduces for some people every time and for others not
  // at all — and it is why the network panel shows no request: there is none.
  //
  // `complete && naturalWidth > 0` settles it without needing to know which
  // task ran first, and covers the variant where `load` fires before React's
  // handler is even live.
  useEffect(() => {
    setError(false);
    const el = imgRef.current;
    setLoaded(Boolean(el?.complete && el.naturalWidth > 0));
  }, [cacheBustedUrl]);

  return (
    <>
      <div
        className={`relative w-20 h-20 flex-shrink-0 rounded-lg overflow-hidden bg-bambu-dark-tertiary flex items-center justify-center ${cacheBustedUrl && loaded ? 'cursor-pointer' : ''}`}
        onClick={() => cacheBustedUrl && loaded && setShowOverlay(true)}
      >
        {cacheBustedUrl && !error ? (
          <>
            <img
              ref={imgRef}
              src={cacheBustedUrl}
              alt={t('printers.printPreview')}
              className={`w-full h-full object-cover ${loaded ? 'block' : 'hidden'}`}
              onLoad={() => setLoaded(true)}
              onError={() => setError(true)}
            />
            {!loaded && <Box className="w-8 h-8 text-bambu-gray" />}
          </>
        ) : (
          <Box className="w-8 h-8 text-bambu-gray" />
        )}
        {/* Paused overlay — a large translucent pause glyph dimming the
            preview. The amber/dark treatment sits on the cover image
            (theme-independent content), so it needs no light/dark variant;
            ``status-warning`` is the same amber as the PauseChip. */}
        {paused && cacheBustedUrl && !error && (
          <div className="absolute inset-0 flex items-center justify-center bg-black/35 pointer-events-none">
            <Pause className="w-12 h-12 text-status-warning drop-shadow-md opacity-50" fill="currentColor" />
          </div>
        )}
      </div>

      {/* Cover Image Overlay */}
      {showOverlay && cacheBustedUrl && (
        <Modal variant="lightbox" onClose={() => setShowOverlay(false)} ariaLabel={t('printers.printPreview')}>
          <div className="relative max-w-2xl max-h-full">
            <img
              src={cacheBustedUrl}
              alt={t('printers.printPreview')}
              className="max-w-full max-h-[80vh] rounded-lg shadow-2xl"
            />
            {printName && (
              <p className="text-white text-center mt-4 text-lg">{printName}</p>
            )}
          </div>
        </Modal>
      )}
    </>
  );
}

interface PrinterMaintenanceInfo {
  due_count: number;
  warning_count: number;
  total_print_hours: number;
}

// Status summary bar component - uses queryClient to read cached statuses
function StatusSummaryBar({ printers }: { printers: Printer[] | undefined }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();

  // Subscribe to query cache changes to re-render when status updates
  // Throttled to prevent rapid re-renders from causing tab crashes
  const [cacheTick, setCacheTick] = useState(0);
  useEffect(() => {
    let pending = false;
    const unsubscribe = queryClient.getQueryCache().subscribe(() => {
      if (!pending) {
        pending = true;
        requestAnimationFrame(() => {
          setCacheTick(t => t + 1);
          pending = false;
        });
      }
    });
    return () => unsubscribe();
  }, [queryClient]);

  const { counts, nextFinish } = useMemo(() => {
    let printing = 0;
    let idle = 0;
    let offline = 0;
    let loading = 0;
    let problem = 0;
    let nextPrinterName: string | null = null;
    let nextRemainingMin: number | null = null;
    let nextProgress: number = 0;

    printers?.forEach((printer) => {
      const status = queryClient.getQueryData<{ connected: boolean; state: string | null; remaining_time: number | null; progress: number | null; hms_errors?: HMSError[] }>(['printerStatus', printer.id]);
      if (status === undefined) {
        // Status not yet loaded - don't count as offline yet
        loading++;
      } else if (!status.connected) {
        offline++;
      } else {
        // Count printers with HMS errors
        if (status.hms_errors && filterKnownHMSErrors(status.hms_errors).length > 0) {
          problem++;
        }
        if (status.state === 'RUNNING') {
          printing++;
          if (status.remaining_time != null && status.remaining_time > 0) {
            if (nextRemainingMin === null || status.remaining_time < nextRemainingMin) {
              nextRemainingMin = status.remaining_time;
              nextPrinterName = printer.name;
              nextProgress = status.progress || 0;
            }
          }
        } else {
          idle++;
        }
      }
    });

    return {
      counts: { printing, idle, offline, loading, problem, total: (printers?.length || 0) },
      nextFinish: nextPrinterName && nextRemainingMin ? { name: nextPrinterName, remainingMin: nextRemainingMin, progress: nextProgress } : null,
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [printers, queryClient, cacheTick]);

  if (!printers?.length) return null;

  return (
    <div className="flex flex-wrap items-center gap-4 gap-y-2 text-sm">
      <div className="flex items-center gap-1.5">
        <div className={`w-[var(--pc-i2,0.5rem)] h-[var(--pc-i2,0.5rem)] rounded-full ${counts.idle > 0 ? 'bg-bambu-green' : 'bg-gray-500'}`} />
        <span className="text-bambu-gray">
          <span className="text-white font-medium">{counts.idle}</span>{' '}
          {t('printers.summary.available', { count: counts.idle })}
        </span>
      </div>
      {counts.printing > 0 && (
        <div className="flex items-center gap-1.5">
          <div className="w-[var(--pc-i2,0.5rem)] h-[var(--pc-i2,0.5rem)] rounded-full bg-bambu-green animate-pulse" />
          <span className="text-bambu-gray">
            <span className="text-white font-medium">{counts.printing}</span>{' '}
            {t('printers.summary.printing', { count: counts.printing })}
          </span>
        </div>
      )}
      {counts.offline > 0 && (
        <div className="flex items-center gap-1.5">
          <div className="w-[var(--pc-i2,0.5rem)] h-[var(--pc-i2,0.5rem)] rounded-full bg-gray-400" />
          <span className="text-bambu-gray">
            <span className="text-white font-medium">{counts.offline}</span>{' '}
            {t('printers.summary.offline', { count: counts.offline })}
          </span>
        </div>
      )}
      {counts.problem > 0 && (
        <div className="flex items-center gap-1.5">
          <div className="w-[var(--pc-i2,0.5rem)] h-[var(--pc-i2,0.5rem)] rounded-full bg-status-error" />
          <span className="text-bambu-gray">
            <span className="text-white font-medium">{counts.problem}</span>{' '}
            {t('printers.summary.problem', { count: counts.problem })}
          </span>
        </div>
      )}
      {nextFinish && (
        <>
          <div className="w-px h-4 bg-bambu-dark-tertiary" />
          <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:gap-2">
            <div className="flex items-center gap-2">
              <span className="text-bambu-green font-medium">{t('printers.nextAvailable')}:</span>
              <span className="text-white font-medium">{nextFinish.name}</span>
            </div>
            <div className="flex items-center gap-2 w-full sm:w-auto">
              {/* The percentage and the time never wrap; the bar takes what is left, from 64px (upstream #3663). */}
              <div className="w-16 flex-1 min-w-0 sm:flex-none bg-bambu-dark-tertiary rounded-full h-1.5">
                <div
                  className="bg-bambu-green h-1.5 rounded-full transition-all"
                  style={{ width: `${nextFinish.progress}%` }}
                />
              </div>
              <span className="shrink-0 whitespace-nowrap text-white font-medium">{Math.round(nextFinish.progress)}%</span>
              <span className="shrink-0 whitespace-nowrap text-bambu-gray">({formatDuration(nextFinish.remainingMin * 60)})</span>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

type SortOption = 'name' | 'status' | 'model' | 'location' | 'eta' | 'freeAt' | 'tag';

// The sort dropdown's options, and the only values the saved sort may hold. ⚠️
// One list, the way STATUS_FILTER_OPTIONS is one list: a sort read back from
// storage with a bare cast is how a value no option carries survives there
// forever — the grid then sits in whatever order the sort switch falls through
// to, with nothing picked in the dropdown to explain it.
const SORT_OPTIONS: { value: SortOption; labelKey: string }[] = [
  { value: 'name', labelKey: 'printers.sort.name' },
  { value: 'status', labelKey: 'printers.sort.status' },
  { value: 'model', labelKey: 'printers.sort.model' },
  { value: 'location', labelKey: 'printers.sort.location' },
  { value: 'tag', labelKey: 'printers.sort.tag' },
  { value: 'eta', labelKey: 'printers.sort.eta' },
  { value: 'freeAt', labelKey: 'printers.sort.freeAt' },
];

function isKnownSortOption(value: string | null): value is SortOption {
  return SORT_OPTIONS.some((option) => option.value === value);
}

type ViewMode = 'expanded' | 'compact';

// Toolbar building blocks (upstream PR #1203). The Printers page header
// renders the same control set inline on wide viewports and grouped under
// 3 overflow menus (Filters / View / Actions) on narrow viewports — a
// ResizeObserver below decides which layout fits.

type ToolbarDropdownOption<T extends string> = {
  value: T;
  label: string;
};

function ToolbarDropdown<T extends string>({
  value,
  options,
  onChange,
  fullWidth = false,
  inactive = false,
  hint,
}: {
  value: T;
  options: ToolbarDropdownOption<T>[];
  onChange: (value: T) => void;
  fullWidth?: boolean;
  inactive?: boolean;
  /** What the control filters or sorts by, shown on hover — the button shows only the choice. */
  hint?: string;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const listId = useId();
  const selectedOption = options.find((option) => option.value === value) ?? options[0];

  useEffect(() => {
    if (inactive) setIsOpen(false);
  }, [inactive]);

  useEffect(() => {
    if (!isOpen || !fullWidth || inactive) return;
    const closeOutside = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setIsOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || rootRef.current?.contains(event.target as Node)) return;
      event.stopPropagation();
      event.preventDefault();
      setIsOpen(false);
      buttonRef.current?.focus();
    };
    document.addEventListener('mousedown', closeOutside);
    document.addEventListener('keydown', closeOnEscape);
    return () => {
      document.removeEventListener('mousedown', closeOutside);
      document.removeEventListener('keydown', closeOnEscape);
    };
  }, [isOpen, fullWidth, inactive]);

  return (
    <div
      ref={rootRef}
      data-toolbar-nested-open={(isOpen && !inactive) || undefined}
      className={`relative ${fullWidth ? 'w-full min-w-0' : ''}`}
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || !isOpen) return;
        event.stopPropagation();
        event.preventDefault();
        setIsOpen(false);
        buttonRef.current?.focus();
      }}
    >
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setIsOpen((open) => !open)}
        aria-expanded={isOpen && !inactive}
        aria-controls={isOpen && !inactive ? listId : undefined}
        data-hint={hint}
        className={`h-8 px-2 rounded-lg border bg-bambu-dark border-bambu-dark-tertiary text-white text-sm font-medium transition-colors hover:bg-bambu-dark-tertiary focus:outline-none focus:border-bambu-green flex items-center justify-between gap-2 ${fullWidth ? 'w-full' : 'min-w-28'}`}
      >
        <span className="truncate">{selectedOption?.label}</span>
        <ChevronDown className={`w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] text-bambu-gray transition-transform ${isOpen ? 'rotate-180' : ''}`} />
      </button>

      {isOpen && !inactive && (
        <>
          {/* not-a-modal: menu */}
          {!fullWidth && <div className="fixed inset-0 z-10" onClick={() => setIsOpen(false)} />}
          <div id={listId} className="absolute left-0 top-full z-20 mt-1 min-w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary py-1 shadow-xl">
            {options.map((option) => (
              <button
                key={option.value}
                type="button"
                onClick={() => {
                  onChange(option.value);
                  setIsOpen(false);
                }}
                className={`w-full px-3 py-2 text-left text-sm transition-colors hover:bg-bambu-dark-tertiary ${
                  option.value === value ? 'text-bambu-green' : 'text-white'
                }`}
              >
                {option.label}
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

function ToolbarMenu({
  label,
  icon,
  children,
  onClose,
}: {
  label: string;
  icon: React.ReactNode;
  children: (close: () => void) => React.ReactNode;
  onClose?: () => void;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const panelId = useId();
  const close = () => {
    setIsOpen(false);
    onClose?.();
    buttonRef.current?.focus();
  };

  return (
    <div
      className="relative"
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || !isOpen) return;
        const nested = panelRef.current?.querySelector<HTMLElement>('[data-toolbar-nested-open="true"]');
        if (nested) {
          // A child handles Escape while focused. If focus moved to a sibling,
          // close that child here before the key reaches document listeners.
          if (nested.contains(event.target as Node)) return;
          event.stopPropagation();
          event.preventDefault();
          const trigger = nested.querySelector<HTMLButtonElement>('button');
          trigger?.click();
          trigger?.focus();
          return;
        }
        event.stopPropagation();
        event.preventDefault();
        close();
      }}
    >
      <button
        ref={buttonRef}
        type="button"
        onClick={() => isOpen ? close() : setIsOpen(true)}
        aria-expanded={isOpen}
        aria-controls={isOpen ? panelId : undefined}
        className="h-8 w-8 rounded-lg border bg-bambu-dark border-bambu-dark-tertiary text-white hover:bg-bambu-dark-tertiary transition-colors flex items-center justify-center"
        aria-label={label}
        data-hint={label}
      >
        {icon}
      </button>

      {isOpen && (
        <>
          {/* not-a-modal: menu */}
          <div className="fixed inset-0 z-10" onClick={close} />
          <div
            ref={panelRef}
            id={panelId}
            role="group"
            aria-label={label}
            className="absolute right-0 top-full z-20 mt-1 min-w-40 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary p-2 shadow-xl"
          >
            {children(close)}
          </div>
        </>
      )}
    </div>
  );
}

/**
 * Get human-readable status display text for a printer.
 * Uses stg_cur_name for detailed calibration/preparation stages,
 * otherwise formats the gcode_state nicely.
 */
// The status word for a card. The firmware's stage name wins when there is
// one (calibrating, heating …); otherwise the gcode_state, translated — these
// used to be English literals, so a Ukrainian UI said "Finished" (2026-09-09).
function getStatusDisplay(
  state: string | null | undefined,
  stg_cur_name: string | null | undefined,
  t: (key: string) => string,
): string {
  if (stg_cur_name) {
    return stg_cur_name;
  }
  switch (state) {
    case 'RUNNING':
      return t('printers.status.printing');
    case 'PAUSE':
      return t('printers.status.paused');
    case 'FINISH':
      return t('printers.status.finished');
    case 'FAILED':
      return t('printers.status.failed');
    case 'IDLE':
      return t('printers.status.idle');
    default:
      return state ? state.charAt(0) + state.slice(1).toLowerCase() : t('printers.status.idle');
  }
}

// ─── AMS Name Hover Card ──────────────────────────────────────────────────────
// Wraps the AMS label (e.g. "AMS-A") and shows a popup with:
//  • User-defined friendly name (editable, protected by printers:update)
//  • AMS serial number
//  • AMS firmware version
//
// Internal — rendered twice in PrintersPage; not consumed elsewhere.
function AmsNameHoverCard({
  ams,
  printerId,
  label,
  amsLabels,
  canEdit,
  onSaved,
  children,
}: {
  ams: import('../api/client').AMSUnit;
  printerId: number;
  label: string;           // auto-generated label, e.g. "AMS-A"
  amsLabels?: Record<number, string>;
  canEdit: boolean;
  onSaved: () => void;
  children: React.ReactNode;
}) {
  const { t } = useTranslation();
  const [isVisible, setIsVisible] = useState(false);
  const [position, setPosition] = useState<'top' | 'bottom'>('top');
  const [editValue, setEditValue] = useState('');
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [isInputFocused, setIsInputFocused] = useState(false);
  const triggerRef = useRef<HTMLDivElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (isVisible) {
      setEditValue(amsLabels?.[ams.id] ?? '');
      setSaveError(null);
      requestAnimationFrame(() => {
        if (triggerRef.current && cardRef.current) {
          const rect = triggerRef.current.getBoundingClientRect();
          const spaceAbove = rect.top - 56;
          const spaceBelow = window.innerHeight - rect.bottom;
          setPosition(spaceAbove < cardRef.current.offsetHeight + 12 && spaceBelow > spaceAbove ? 'bottom' : 'top');
        }
      });
    }
  }, [isVisible, amsLabels, ams.id]);

  const handleMouseEnter = () => {
    if (timeoutRef.current) clearTimeout(timeoutRef.current);
    timeoutRef.current = setTimeout(() => setIsVisible(true), 80);
  };
  const handleMouseLeave = () => {
    if (timeoutRef.current) clearTimeout(timeoutRef.current);
    if (!isInputFocused) {
      timeoutRef.current = setTimeout(() => setIsVisible(false), 200);
    }
  };
  useEffect(() => () => { if (timeoutRef.current) clearTimeout(timeoutRef.current); }, []);

  const handleSave = async () => {
    if (!canEdit) return;
    setIsSaving(true);
    setSaveError(null);
    try {
      const trimmed = editValue.trim();
      if (trimmed) {
        await api.saveAmsLabel(printerId, ams.id, trimmed, ams.serial_number);
      } else {
        await api.deleteAmsLabel(printerId, ams.id, ams.serial_number);
      }
      onSaved();
      setIsVisible(false);
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : String(err));
    } finally {
      setIsSaving(false);
    }
  };

  const handleClear = async () => {
    if (!canEdit) return;
    setIsSaving(true);
    setSaveError(null);
    try {
      await api.deleteAmsLabel(printerId, ams.id, ams.serial_number);
      onSaved();
      setIsVisible(false);
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : String(err));
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <div
      ref={triggerRef}
      className="relative inline-block min-w-0 max-w-full"
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
    >
      {children}

      {isVisible && (
        <div
          ref={cardRef}
          className={`
            absolute left-0 z-50
            ${position === 'top' ? 'bottom-full mb-2' : 'top-full mt-2'}
            animate-in fade-in-0 zoom-in-95 duration-150
          `}
          style={{ maxWidth: 'calc(100vw - 24px)' }}
          onMouseEnter={handleMouseEnter}
          onMouseLeave={handleMouseLeave}
        >
          <div className="w-52 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl overflow-hidden backdrop-blur-sm p-2.5 space-y-2">
            {/* AMS auto-label */}
            <div className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">{label}</div>

            {/* Serial number */}
            <div className="flex items-center justify-between gap-2">
              <span className="text-[length:var(--pc-t10,10px)] tracking-wide text-bambu-gray font-medium shrink-0">
                {t('printers.amsPopup.serialNumber')}
              </span>
              <span className="text-[length:var(--pc-t10,10px)] text-white font-mono truncate">{ams.serial_number || '-'}</span>
            </div>

            {/* Firmware version */}
            <div className="flex items-center justify-between gap-2">
              <span className="text-[length:var(--pc-t10,10px)] tracking-wide text-bambu-gray font-medium shrink-0">
                {t('printers.amsPopup.firmwareVersion')}
              </span>
              <span className="text-[length:var(--pc-t10,10px)] text-white font-mono truncate">{ams.sw_ver || '-'}</span>
            </div>

            {/* Divider */}
            <div className="h-px bg-bambu-dark-tertiary/50" />

            {/* Friendly name editor */}
            <div className="space-y-1">
              <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray font-medium block">
                {t('printers.amsPopup.friendlyName')}
              </span>
              <input
                type="text"
                value={editValue}
                onChange={(e) => canEdit && setEditValue(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && handleSave()}
                onFocus={() => setIsInputFocused(true)}
                onBlur={() => {
                  setIsInputFocused(false);
                  if (timeoutRef.current) clearTimeout(timeoutRef.current);
                    timeoutRef.current = setTimeout(() => setIsVisible(false), 200);
                }}
                placeholder={canEdit ? t('printers.amsPopup.friendlyNamePlaceholder') : (amsLabels?.[ams.id] || '-')}
                disabled={!canEdit}
                data-hint={!canEdit ? t('printers.amsPopup.noEditPermission') : undefined}
                className="w-full bg-bambu-dark border border-bambu-dark-tertiary rounded px-2 py-1 text-xs text-white placeholder-bambu-gray/60 focus:outline-none focus:border-bambu-green disabled:opacity-50 disabled:cursor-not-allowed"
                maxLength={100}
              />
              {canEdit && (
                <div className="space-y-1">
                  {saveError && (
                    <p className="text-[length:var(--pc-t10,10px)] text-red-700 dark:text-red-400 break-words">{saveError}</p>
                  )}
                  <div className="flex gap-1 justify-end">
                    <button
                      onClick={handleSave}
                      disabled={isSaving}
                      className="px-2 py-0.5 text-[length:var(--pc-t10,10px)] bg-bambu-green text-white rounded hover:bg-bambu-green/80 disabled:opacity-50"
                    >
                      {t('printers.amsPopup.save')}
                    </button>
                    {amsLabels?.[ams.id] && (
                      <button
                        onClick={handleClear}
                        disabled={isSaving}
                        className="px-2 py-0.5 text-[length:var(--pc-t10,10px)] bg-bambu-dark-tertiary text-bambu-gray rounded hover:bg-bambu-dark-tertiary/70 disabled:opacity-50"
                      >
                        {t('printers.amsPopup.clear')}
                      </button>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}


// AMS drying presets from BambuStudio filament profiles (idle mode temps)
// Format: { n3f temp, n3s temp, n3f hours, n3s hours }
const DRYING_PRESETS: Record<string, DryingPreset> = {
  'PLA':   { n3f: 45, n3s: 45, n3f_hours: 12, n3s_hours: 12 },
  'PETG':  { n3f: 65, n3s: 65, n3f_hours: 12, n3s_hours: 12 },
  'TPU':   { n3f: 65, n3s: 75, n3f_hours: 12, n3s_hours: 18 },
  'ABS':   { n3f: 65, n3s: 80, n3f_hours: 12, n3s_hours: 8 },
  'ASA':   { n3f: 65, n3s: 80, n3f_hours: 12, n3s_hours: 8 },
  'PA':    { n3f: 65, n3s: 85, n3f_hours: 12, n3s_hours: 12 },
  'PC':    { n3f: 65, n3s: 80, n3f_hours: 12, n3s_hours: 8 },
  'PVA':   { n3f: 65, n3s: 85, n3f_hours: 12, n3s_hours: 18 },
};

/** The AI failure-detection state for one printer, as a badge (#1546).
 *
 * The live classification was only visible under Settings → Failure Detection,
 * so following how detection was tracking an ongoing print meant flipping
 * between two screens. Renders only for printers detection is actually watching
 * — a printer outside the monitored subset shows nothing at all, rather than a
 * badge that would imply it is covered.
 *
 * Grey Idle while no print is being watched; green / amber / red once one is.
 */
function AiDetectionBadge({ printerId }: { printerId: number }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  // Shared query keys: TanStack dedupes, so a farm of cards is one request each.
  const { data: obico } = useQuery({
    queryKey: ['obicoPrinterStatus'],
    queryFn: api.getObicoPrinterStatus,
    staleTime: 10_000,
    retry: false,
  });
  const { data: octoEverywhere } = useQuery({
    queryKey: ['octoEverywherePrinterStatus'],
    queryFn: api.getOctoEverywherePrinterStatus,
    staleTime: 10_000,
    retry: false,
  });
  // One provider runs at a time (upstream Bambuddy): the enabled one's state is the badge.
  const data = octoEverywhere?.enabled ? octoEverywhere : obico;

  if (!data?.enabled) return null;
  // null = every printer is monitored.
  if (data.monitored_printers && !data.monitored_printers.includes(printerId)) return null;

  const live = data.per_printer?.[String(printerId)];
  // ⚠️ A watched print with no verdict is never "Idle", and never "Safe": the
  // last poll produced nothing (`error`) or nothing has come back yet — any
  // other class the server might send reads as the latter (upstream #2952).
  const klass = !live
    ? null
    : ['failure', 'warning', 'safe', 'error'].includes(live.class)
      ? live.class
      : 'unknown';
  const look =
    klass === 'failure'
      ? 'bg-status-error/20 text-status-error'
      : klass === 'warning' || klass === 'error'
        ? 'bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400'
        : klass === 'safe'
          ? 'bg-status-ok/20 text-status-ok'
          : 'bg-bambu-dark-tertiary text-bambu-gray';
  const label =
    klass === 'failure'
      ? t('printers.ai.failure')
      : klass === 'warning'
        ? t('printers.ai.warning')
        : klass === 'safe'
          ? t('printers.ai.safe')
          : klass === 'error'
            ? t('printers.ai.error')
            : klass === 'unknown'
              ? t('printers.ai.unknown')
              : t('printers.ai.idle');
  // No score is quoted without a verdict: 0.000 beside "not checking" reads as
  // a reassuring measurement rather than the absence of one.
  const title =
    klass === 'error'
      ? t('printers.ai.errorTitle', { reason: live?.error || t('printers.ai.errorNoReason') })
      : klass === 'unknown'
        ? t('printers.ai.unknownTitle')
        : live
          ? 'print_quality' in live
            ? t('printers.ai.qualityTitle', { quality: live.print_quality ?? '–' })
            : t('printers.ai.scoreTitle', { score: live.score })
          : t('printers.ai.idleTitle');

  return (
    <button
      type="button"
      onClick={() => navigate('/settings?tab=printing#failure-detection')}
      className={`flex items-center gap-1.5 px-2 py-1 rounded-full text-xs transition-opacity hover:opacity-80 ${look}`}
      data-hint={title}
    >
      <Sparkles className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
      {label}
    </button>
  );
}

/** One badge per fan the printer reports, and every fan goes through here.
 *
 * There used to be three hardcoded tiles (part cooling / auxiliary / chamber)
 * fed by flat status fields, plus this badge for "the rest" behind a
 * `![1,2,3]` filter. That was two sources of truth for one question, and it
 * cost real control: on an X2D the airduct reports parts 2 and 10, so the
 * filter handed a menu to part 10 and left part 2 — fully controllable in
 * Strong Cooling — as a plain readout.
 *
 * The icon and colour still follow the part id, so the row looks as it always
 * did; what changed is that the list comes from one place.
 *
 * It is a button rather than a plain tile only when the fan can actually be
 * driven. BambuStudio replaces the slider with the word "Off" or "Auto"; the
 * badge is 40 px wide, so that reason lives in the tooltip instead.
 */
const FAN_LOOKS: Record<number, { Icon: typeof Wind; tint: string; bg: string }> = {
  1: { Icon: Fan, tint: 'text-cyan-400', bg: 'bg-cyan-500/10' },
  3: { Icon: AirVent, tint: 'text-green-400', bg: 'bg-green-500/10' },
};
const FAN_LOOK_DEFAULT = { Icon: Wind, tint: 'text-blue-400', bg: 'bg-blue-500/10' };

function FanBadge({
  fan,
  label,
  open,
  onToggle,
  onPick,
  canControl,
}: {
  fan: AirductFan;
  label: string;
  open: boolean;
  onToggle: () => void;
  onPick: (percent: number) => void;
  canControl: boolean;
}) {
  const { t } = useTranslation();
  const on = fan.speed > 0;
  const control = fan.control ?? (fan.controllable ? 'ctrl' : 'off');
  const interactive = canControl && control === 'ctrl';
  const { Icon, tint, bg } = FAN_LOOKS[fan.part_id] ?? FAN_LOOK_DEFAULT;
  const reason =
    control === 'off' ? t('printers.fans.forcedOff') : control === 'auto' ? t('printers.fans.autoDriven') : null;
  const title = reason ? `${label} – ${reason}` : label;
  const body = (
    <>
      <Icon className={`w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] ${on ? tint : 'text-bambu-gray/50'}`} />
      <span className={`text-[length:var(--pc-t10,10px)] ${on ? tint : 'text-bambu-gray/50'}`}>{fan.speed}%</span>
    </>
  );
  const className = `flex items-center gap-1 px-1.5 py-1 rounded ${on ? bg : 'bg-bambu-dark'}`;

  if (!interactive) {
    return (
      <div className={className} data-hint={title}>
        {body}
      </div>
    );
  }

  // BambuStudio's own steps. Its control counts GEARS, 1..10, and turns each
  // into a wire value — gear x 10 on the new protocol, floor(gear x 25.5) on
  // the old one. So the printer understands 0, 10, 20 ... 100 and nothing
  // between: the previous 0/25/50/75/100 offered three values it cannot
  // express. Gear 0 is reached by stepping below 1, which is why "off" is a
  // separate action below rather than another entry here.
  const steps = Array.from({ length: 10 }, (_, i) => (i + 1) * 10).filter(
    (p) => p >= fan.range_start && p <= fan.range_end,
  );
  return (
    <div className="relative">
      <button onClick={onToggle} className={`${className} hover:brightness-125 transition-all`} data-hint={title}>
        {body}
      </button>
      {open && (
        <>
          {/* not-a-modal: popover */}
          <div className="fixed inset-0 z-40" onClick={onToggle} />
          <div className="absolute bottom-full left-0 mb-1 z-50 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-lg py-1 min-w-[110px] max-h-[280px] overflow-y-auto">
            <div className="px-3 py-1 text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray">{label}</div>
            {/* Turning it off is its own action, not the first row of eleven —
                it is the one people reach for in a hurry, and in BambuStudio it
                is likewise not a speed but the result of stepping past the
                lowest gear. Shown only when there is something to turn off. */}
            {on && (
              <button
                onClick={() => onPick(0)}
                className="w-full text-left px-3 py-1.5 text-xs text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white transition-colors border-b border-bambu-dark-tertiary/60"
              >
                {t('printers.fans.turnOff')}
              </button>
            )}
            {steps.map((pct) => (
              <button
                key={pct}
                onClick={() => onPick(pct)}
                className={`w-full text-left px-3 py-1.5 text-xs transition-colors ${
                  fan.speed === pct ? 'text-bambu-green bg-bambu-green/10' : 'text-white hover:bg-bambu-dark-tertiary'
                }`}
              >
                {pct}%
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

// How much the printer card's body type and icons grow at each card size.
// ⚠️ S and M stay at 1.0 — S is the dense fleet view where density is the
// point and M is the default, so an existing install looks identical until the
// user reaches for a size that is already asking for more room.
const CARD_BODY_SCALE: Record<number, number> = { 1: 1, 2: 1, 3: 1.2, 4: 1.4 };

// `content-visibility: auto` skips offscreen layout and paint, but an
// intrinsic fallback keeps the grid and scrollbar stable until a card is first
// visited. These sizes mirror the four card modes rather than forcing all
// printers into a misleading uniform height.
const CARD_INTRINSIC_HEIGHT: Record<number, string> = {
  1: 'auto 240px',
  2: 'auto 700px',
  3: 'auto 850px',
  4: 'auto 1000px',
};

// Row estimates make the first scroll position plausible; the virtualizer
// replaces them with each rendered row's measured height. Keep the values in
// step with `CARD_INTRINSIC_HEIGHT`, which is the fallback before a card has
// ever been laid out.
const CARD_ROW_HEIGHT_ESTIMATE: Record<number, number> = {
  1: 240,
  2: 700,
  3: 850,
  4: 1000,
};

// The grid breakpoints are viewport media queries, not container queries, so
// this mirrors `getGridClasses` exactly. Virtualization works in every card
// size; only the number of complete cards per virtual row changes.
function printerGridColumnCount(cardSize: number, viewportWidth: number): number {
  switch (cardSize) {
    case 1:
      return viewportWidth >= 1280 ? 4 : viewportWidth >= 1024 ? 3 : viewportWidth >= 640 ? 2 : 1;
    case 2:
      return viewportWidth >= 1280 ? 3 : viewportWidth >= 768 ? 2 : 1;
    case 3:
      return viewportWidth >= 1024 ? 2 : 1;
    default:
      return 1;
  }
}

// The scaled sizes, handed to the card subtree as custom properties.
//
// ⚠️ Custom properties rather than an em-based root font-size: setting
// font-size on the card would silently reshape any text that declares no size
// of its own, and would not reach portalled content at all.
//
// ⚠️ Every converted class names its OLD fixed value as the fallback, so a
// component that also renders outside a card root — a portalled popover — keeps
// exactly the size it has today. That is what makes the conversion safe to
// apply broadly rather than site by site.
function buildCardScaleStyle(cardSize: number): React.CSSProperties {
  const scale = CARD_BODY_SCALE[cardSize] ?? 1;
  // Rounded to a tenth so the values stay readable in devtools.
  const px = (base: number) => `${Math.round(base * scale * 10) / 10}px`;
  return {
    '--pc-t8': px(8),
    '--pc-t9': px(9),
    '--pc-t10': px(10),
    '--pc-t11': px(11),
    '--pc-i2': px(8),
    '--pc-i25': px(10),
    '--pc-i3': px(12),
    '--pc-i35': px(14),
    '--pc-i4': px(16),
    '--pc-i5': px(20),
    '--pc-i7': px(28),
  } as React.CSSProperties;
}

// Size S has no status pip since the 2026-09-09 redesign: the card's shadow
// says it instead. Set through `--card-shadow`, the variable the `card-shadow`
// utility reads, so the theme's own shadow is replaced rather than stacked.
const COMPACT_SHADOW_WARNING = '0 0 0 1px rgba(245, 158, 11, 0.45), 0 4px 18px rgba(245, 158, 11, 0.28)';
const COMPACT_SHADOW_ERROR = '0 0 0 1px rgba(239, 68, 68, 0.5), 0 4px 18px rgba(239, 68, 68, 0.32)';

const PrinterCard = memo(function PrinterCard({
  printer,
  hideIfDisconnected,
  maintenanceInfo,
  viewMode = 'expanded',
  cardSize = 2,
  amsThresholds,
  spoolmanEnabled = false,
  spoolmanUnreachable = false,
  inventoryModeUnknown = false,
  rfidActionsReady = false,
  linkedSpools,
  spoolmanUrl,
  spoolmanSyncMode,
  spoolmanSpools,
  spoolmanSlotAssignments,
  spoolmanLoading = false,
  onUnassignSpoolmanSpool,
  onGetAssignment,
  onUnassignSpool,
  unassigningSpool = false,
  timeFormat = 'system',
  dateFormat = 'system',
  cameraViewMode = 'window',
  onCameraViewModeChange,
  onOpenEmbeddedCamera,
  checkPrinterFirmware = true,
  firmwareBatchItem,
  useSlicerApi = false,
  dryingPresets = DRYING_PRESETS,
  isSelected = false,
  onSelect,
  onExpand,
  onCollapse,
  spoolDisplayTemplate,
  virtualized = false,
}: {
  printer: Printer;
  hideIfDisconnected?: boolean;
  maintenanceInfo?: PrinterMaintenanceInfo;
  viewMode?: ViewMode;
  cardSize?: number;
  amsThresholds?: {
    humidityGood: number;
    humidityFair: number;
    tempGood: number;
    tempFair: number;
  };
  spoolmanEnabled?: boolean;
  /** Spoolman is the inventory but does not answer: neither ledger takes an assignment. */
  spoolmanUnreachable?: boolean;
  /** The Spoolman status has not answered yet: neither inventory's Assign is offered. */
  inventoryModeUnknown?: boolean;
  /** Built-in inventory, its slot rows loaded, and the rights to link a tag (upstream #3658). */
  rfidActionsReady?: boolean;
  hasUnlinkedSpools?: boolean;
  linkedSpools?: Record<string, LinkedSpoolInfo>;
  spoolmanUrl?: string | null;
  spoolmanSyncMode?: string | null;
  spoolmanSpools?: InventorySpool[];
  spoolmanSlotAssignments?: SpoolmanSlotAssignmentRow[];
  spoolmanLoading?: boolean;
  onUnassignSpoolmanSpool?: (spoolmanSpoolId: number) => void;
  spoolAssignments?: SpoolAssignment[];
  onGetAssignment?: (printerId: number, amsId: number, trayId: number) => SpoolAssignment | undefined;
  onUnassignSpool?: (printerId: number, amsId: number, trayId: number) => void;
  /** An unassign is running, until the assignments without it are loaded. */
  unassigningSpool?: boolean;
  timeFormat?: 'system' | '12h' | '24h';
  dateFormat?: 'system' | 'us' | 'eu' | 'iso';
  cameraViewMode?: CameraViewMode;
  /** This browser's camera mode was picked on the camera button's caret (audit D9 b). */
  onCameraViewModeChange?: (mode: CameraViewMode) => void;
  onOpenEmbeddedCamera?: (printerId: number, printerName: string) => void;
  checkPrinterFirmware?: boolean;
  firmwareBatchItem?: FirmwareBatchItem;
  // Master "Server-side slicing" toggle from Settings. When off, the Filament
  // Calibration and Calibration History kebab entries are hidden — every
  // calibration mode in this app needs the slicer pipeline (BS does the same
  // — even PA Pattern + Flow Rate load geometry then run full slicing).
  useSlicerApi?: boolean;
  dryingPresets?: Record<string, DryingPreset>;
  isSelected?: boolean;
  // Modifier-aware select handler — receives the raw MouseEvent so the
  // parent can branch on ``shiftKey`` (range), ``ctrlKey`` / ``metaKey``
  // (toggle), or treat a plain checkbox click as a toggle. Always passed
  // by ``PrintersPage``; the card always renders the selection checkbox
  // and reacts to Ctrl/Cmd/Shift-click on its body.
  onSelect?: (id: number, e: React.MouseEvent) => void;
  // Expand-into-popup handler. Only renders the maximise button on
  // compact (S) cards — expanded cards already show everything. The
  // parent opens a modal that re-mounts ``<PrinterCard>`` with
  // ``viewMode='expanded'`` cardSize={2} for the picked printer; this
  // way nothing is duplicated and the controls inside the popup behave
  // identically to a real M-size card.
  onExpand?: (id: number) => void;
  // Close handler for the card rendered INSIDE the expand popup. Renders an
  // X in the header cluster where the compact card shows its maximise
  // button; the popup shell passes it and hides its own header, so this is
  // the popup's only visible close control (Esc is the other).
  onCollapse?: () => void;
  spoolDisplayTemplate?: string;
  // A mounted virtual row is already guaranteed to be near the viewport.
  // Its height must be fully measurable, so it does not also use the p1
  // `content-visibility` optimization.
  virtualized?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const effectiveSpoolTemplate = spoolDisplayTemplate || DEFAULT_SPOOL_DISPLAY_TEMPLATE;
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const { showToast } = useToast();
  const { hasPermission, isAdmin } = useAuth();
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [deleteArchives, setDeleteArchives] = useState(true);
  const [showEditModal, setShowEditModal] = useState(false);
  const [showFileManager, setShowFileManager] = useState(false);
  const [showMQTTDebug, setShowMQTTDebug] = useState(false);
  const [showCalibration, setShowCalibration] = useState(false);
  const [showPowerOnConfirm, setShowPowerOnConfirm] = useState(false);
  const [showRefillConfirm, setShowRefillConfirm] = useState(false);
  const [showPowerOffConfirm, setShowPowerOffConfirm] = useState(false);
  const [haToggleConfirm, setHaToggleConfirm] = useState<SmartPlug | null>(null);
  const [showHMSModal, setShowHMSModal] = useState(false);
  const [showStopConfirm, setShowStopConfirm] = useState(false);
  const [showPauseConfirm, setShowPauseConfirm] = useState(false);
  const [showSpeedMenu, setShowSpeedMenu] = useState<number | null>(null);
  // Keyed "<printerId>-<partId>": a printer can report more than one airduct
  // fan, so a bare printer id could not tell two menus apart.
  const [showFanMenu, setShowFanMenu] = useState<string | null>(null);
  const [showResumeConfirm, setShowResumeConfirm] = useState(false);
  const [showBedJogMenu, setShowBedJogMenu] = useState<number | null>(null);
  const [bedJogStep, setBedJogStep] = useState<number>(10);
  const [showNotHomedModal, setShowNotHomedModal] = useState(false);
  // Pending fan change awaiting the mid-print acknowledgement.
  const [showFanPrintingModal, setShowFanPrintingModal] = useState<null | { partId: number; percent: number }>(null);
  const [showAirductModal, setShowAirductModal] = useState(false);
  const [showTemperatureModal, setShowTemperatureModal] = useState(false);
  const [showMotionModal, setShowMotionModal] = useState(false);
  const [showSkipObjectsModal, setShowSkipObjectsModal] = useState(false);
  const [showUploadForPrint, setShowUploadForPrint] = useState(false);
  const [showPrinterInfo, setShowPrinterInfo] = useState(false);
  const [showDiagnostic, setShowDiagnostic] = useState(false);
  const [showMacrosMenu, setShowMacrosMenu] = useState(false);
  const closePrinterInfo = useCallback(() => setShowPrinterInfo(false), []);
  const [printAfterUpload, setPrintAfterUpload] = useState<{ id: number; filename: string; created: boolean } | null>(null);
  // ⚠️ Separate from ``printAfterUpload`` on purpose. That one is the
  // upload-and-print BUTTON, which is still Direct-Print: transient upload,
  // print now, delete after dispatch. A DROP now queues instead — several files
  // cannot all print at once, so the queue is the only coherent meaning, and
  // the files stay in the library because a queued item must outlive the drop.
  const [droppedForQueue, setDroppedForQueue] = useState<SequencedFile[] | null>(null);
  // The same batch, chosen instead of dropped. Both end in `droppedForQueue`
  // and the same per-file Schedule dialog — only the way in differs.
  const [pickerOpen, setPickerOpen] = useState(false);
  // AMS drying popover state: which AMS unit has the popover open
  const [dryingPopoverAmsId, setDryingPopoverAmsId] = useState<number | null>(null);
  const [dryingPopoverModuleType, setDryingPopoverModuleType] = useState<string>('n3f');
  // The unit's ceiling by its type (utils/trayIds.dryingCeiling): AMS 3H 85, the P3C module 75.
  const [dryingPopoverCeiling, setDryingPopoverCeiling] = useState<number>(65);
  const [dryingFilament, setDryingFilament] = useState('PLA');
  const [dryingTemp, setDryingTemp] = useState(50);
  const [dryingDuration, setDryingDuration] = useState(4);
  const [dryingRotateTray, setDryingRotateTray] = useState(false);
  // When the drying starts: now (the immediate command), or a scheduled run /
  // rule the backend's scheduled-drying tick starts later.
  const [dryingMode, setDryingMode] = useState<DryingStartMode>('now');
  const [dryingDelayHours, setDryingDelayHours] = useState(3);
  const [dryingAt, setDryingAt] = useState('');
  const [dryingRepeatTime, setDryingRepeatTime] = useState('01:00');
  const [dryingWeekdays, setDryingWeekdays] = useState(ALL_WEEKDAYS);
  const [dryingLatest, setDryingLatest] = useState('');
  // The popover is portalled into body (the card's content-visibility would
  // clip it) and placed in DOCUMENT coordinates, so the page's own scroll
  // carries it with its card like the bed-jog menu — nothing chases the button
  // in JS. `viewportTop` keeps the max-height cap in viewport terms. Re-placed
  // only on resize, when the card itself reflows.
  const [dryingPopoverPos, setDryingPopoverPos] = useState<{ top: number; left: number; viewportTop: number } | null>(null);
  const dryingTriggerRef = useRef<HTMLElement | null>(null);
  // 'start' sets up a cycle; 'status' shows the running one with Change and
  // Stop (upstream #3892), so the flame button while drying opens the cycle.
  const [dryingPopoverView, setDryingPopoverView] = useState<'start' | 'status'>('start');
  // Bumped on every open, so the drying plan prefills the controls again even
  // when it comes back unchanged from the cache.
  const [dryingOpenSeq, setDryingOpenSeq] = useState(0);
  // Stop in the status view takes a second click within a few seconds.
  const [dryingStopArmed, setDryingStopArmed] = useState(false);
  // "Restart with these settings" gave up waiting for the stopped cycle to be
  // over: said in the Change view, which stays open.
  const [dryingRestartError, setDryingRestartError] = useState<string | null>(null);
  useEffect(() => {
    if (!dryingStopArmed) return;
    const timer = setTimeout(() => setDryingStopArmed(false), DRYING_STOP_CONFIRM_MS);
    return () => clearTimeout(timer);
  }, [dryingStopArmed]);
  // The popover's box, for moving focus into it when it opens.
  const dryingPopoverRef = useRef<HTMLDivElement | null>(null);
  // Whether the popover was opened, or its view switched, from the keyboard:
  // then focus goes to its first field; from a pointer, to the popover itself,
  // as a text field always shows its focus ring.
  const dryingKeyboardFocusRef = useRef(false);
  // The controls the user changed in this open: a plan that arrives (or
  // changes) afterwards leaves those alone and fills in the rest.
  const dryingUserEditedRef = useRef(new Set<'temp' | 'hours' | 'filament'>());
  // What the popover opened with, for a plan that has nothing to recommend.
  const dryingDefaultsRef = useRef<{ filament: string; temp: number; hours: number } | null>(null);
  const editDryingTemp = (temp: number) => {
    dryingUserEditedRef.current.add('temp');
    setDryingTemp(temp);
  };
  const editDryingDuration = (hours: number) => {
    dryingUserEditedRef.current.add('hours');
    setDryingDuration(hours);
  };
  const clampDryingTemp = (temp: number) => Math.min(dryingPopoverCeiling, Math.max(DRYING_MIN_TEMP, temp));
  const placeDryingPopover = useCallback((trigger: HTMLElement) => {
    const pos = computePopoverPosition({
      triggerRect: trigger.getBoundingClientRect(),
      popoverWidth: DRYING_POPOVER_WIDTH,
      estimatedHeight: DRYING_POPOVER_ESTIMATED_HEIGHT,
    });
    setDryingPopoverPos({ top: pos.top + window.scrollY, left: pos.left + window.scrollX, viewportTop: pos.top });
  }, []);
  // The flame opens the popover in every state but screen-only: a unit that is
  // drying opens its running cycle (`view` 'status'), whose Change still
  // schedules the next one; a blocked unit can be scheduled, only "Now" is off.
  // The temperature, time and filament come from the drying plan once it loads
  // (upstream #3892); the first spool's material preset below is only what
  // shows until then, and what stays if the plan cannot be fetched.
  const openDryingPopover = (ams: AMSUnit, trigger: HTMLElement, view: 'start' | 'status' = 'start', byKeyboard = false) => {
    dryingKeyboardFocusRef.current = byKeyboard;
    const firstTray = ams.tray.find(tr => tr.tray_type);
    const filType = resolveDryingPresetKey(firstTray?.tray_type, dryingPresets);
    // Only reachable if a custom preset set dropped PLA itself.
    const preset = dryingPresets[filType] ?? DRYING_PRESETS['PLA'];
    // The plan's column (an AMS 3H the AMS-HT presets, an AMS 3P the AMS 2 Pro ones), under the dryer's ceiling.
    const moduleType = dryingPresetColumn(ams.id, ams.ams_type, ams.module_type);
    const ceiling = dryingCeiling(ams.id, ams.ams_type, ams.module_type);
    const defaults = {
      filament: filType,
      temp: Math.min(ceiling, preset[moduleType] || preset.n3f),
      hours: moduleType === 'n3s' ? preset.n3s_hours : preset.n3f_hours,
    };
    dryingDefaultsRef.current = defaults;
    setDryingFilament(defaults.filament);
    setDryingTemp(defaults.temp);
    setDryingDuration(defaults.hours);
    setDryingRotateTray(false);
    // Blocked now: go as soon as it can. A parked timer is not drying: a start
    // replaces it.
    setDryingMode(ams.dry_sf_reason?.length ? 'when_free' : 'now');
    setDryingPopoverModuleType(moduleType);
    setDryingPopoverCeiling(ceiling);
    setDryingPopoverView(view);
    setDryingStopArmed(false);
    setDryingRestartError(null);
    dryingUserEditedRef.current.clear();
    setDryingOpenSeq(seq => seq + 1);
    setDryingPopoverAmsId(ams.id);
    dryingTriggerRef.current = trigger;
    placeDryingPopover(trigger);
  };
  const dryingButtonTitle = (ams: AMSUnit) =>
    status?.drying_screen_only
      ? t('printers.drying.screenOnly')
      : isDryingRunning(ams)
        ? t('printers.drying.statusTitle')
        : ams.dry_sf_reason?.length
          ? t(dryingBlockedKey(ams.dry_sf_reason))
          : t('printers.drying.start');
  useEffect(() => {
    if (dryingPopoverAmsId === null) return;
    const onResize = () => {
      const trigger = dryingTriggerRef.current;
      if (trigger?.isConnected) placeDryingPopover(trigger);
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [dryingPopoverAmsId, placeDryingPopover]);
  // Post-ack drying watch (#2533). The firmware's ack only proves the command was
  // TAKEN — a P1 answers success and discards it, and even on capable hardware a
  // blocker the `dry_sf_reason` guard didn't catch can swallow it. So after a
  // successful ack we watch the unit and, if it never actually starts, say so.
  //
  // Keyed by AMS id rather than a single slot: a farm printer carries up to four
  // units, and starting a second cycle inside the window must not discard the
  // first unit's verdict — silently losing a verdict is the exact failure this
  // watch exists to remove.
  // The value is the countdown the unit showed when the command went out: a
  // start may replace a parked timer, and that timer still standing is no start.
  const [dryStartWatch, setDryStartWatch] = useState<Record<number, number>>({});
  const dryStartTimersRef = useRef<Record<number, ReturnType<typeof setTimeout>>>({});
  const [isDraggingFile, setIsDraggingFile] = useState(false);
  const [isDropUploading, setIsDropUploading] = useState(false);
  const dragCounterRef = useRef(0);
  const [amsHistoryModal, setAmsHistoryModal] = useState<{
    amsId: number;
    amsLabel: string;
    mode: 'humidity' | 'temperature';
  } | null>(null);
  const [amsSettingsOpen, setAmsSettingsOpen] = useState(false);
  const [amsBackupModalOpen, setAmsBackupModalOpen] = useState(false);
  // External spool visibility — browser-local, per printer. Read once per
  // card; the toggle that writes it is the only thing that changes it.
  const [externalSpoolHidden, setExternalSpoolHidden] = useState(() => isExternalSpoolHidden(printer.id));
  const toggleExternalSpool = useCallback(() => {
    setExternalSpoolHidden((prev) => {
      const next = !prev;
      persistExternalSpoolHidden(printer.id, next);
      return next;
    });
  }, [printer.id]);
  const [heaterHistoryOpen, setHeaterHistoryOpen] = useState(false);
  const [plugPowerHistoryOpen, setPlugPowerHistoryOpen] = useState(false);
  const [printerSettingsOpen, setPrinterSettingsOpen] = useState(false);
  const [filamentCaliOpen, setFilamentCaliOpen] = useState(false);
  const [calibrationHistoryOpen, setCalibrationHistoryOpen] = useState(false);
  const [linkSpoolModal, setLinkSpoolModal] = useState<{
    tagUid: string;
    trayUuid: string;
    printerId: number;
    amsId: number;
    trayId: number;
  } | null>(null);
  const [assignSpoolModal, setAssignSpoolModal] = useState<{
    printerId: number;
    amsId: number;
    trayId: number;
    trayInfo: { type: string; color: string; location: string; material?: string; profile?: string };
    /** Set when the dialog was opened over a slot that already holds a spool
     *  (the hover card's Replace button) — this page decides WHAT is currently
     *  assigned, the dialog only presents it. Undefined on an empty slot. */
    currentSpool?: { id: number; displayName: string; source: 'inventory' | 'spoolman' };
  } | null>(null);
  // Linking an RFID slot's tag to a spool, or moving it to the right one (upstream #3658).
  const [linkTagTarget, setLinkTagTarget] = useState<LinkTagTarget | null>(null);
  // The slot card's tag actions for a slot the AMS read an RFID tag in, in
  // built-in inventory: link the tag when no spool is assigned (the
  // unknown-tag prompt was missed or dismissed), or move it when the assigned
  // spool got it from an automatic match. Not the external holders: they have
  // no reader, and the link refuses them.
  const rfidTagActions = (
    assignment: SpoolAssignment | undefined,
    tray: (RfidTag & { tray_type?: string | null; tray_color?: string | null }) | null | undefined,
    amsId: number,
    trayId: number,
    slotLabel: string,
  ): { onLinkExistingSpool?: () => void; onMoveTag?: () => void } => {
    if (!rfidActionsReady || amsId === 255 || !tray || !hasRfidTag(tray)) return {};
    const target: LinkTagTarget = {
      tag: tray,
      slot: { printerId: printer.id, amsId, trayId },
      location: `${printer.name} • ${slotLabel}`,
      material: tray.tray_type ?? null,
      colorHex: tray.tray_color ?? null,
    };
    if (!assignment) return { onLinkExistingSpool: () => setLinkTagTarget(target) };
    if (assignment.spool?.data_origin === 'rfid_linked') {
      return { onMoveTag: () => setLinkTagTarget({ ...target, holder: assignment.spool }) };
    }
    return {};
  };
  const [configureSlotModal, setConfigureSlotModal] = useState<{
    amsId: number;
    trayId: number;
    trayCount: number;
    trayType?: string;
    trayColor?: string;
    traySubBrands?: string;
    trayInfoIdx?: string;
    extruderId?: number;
    caliIdx?: number | null;
    savedPresetId?: string;
  } | null>(null);
  // What BamDude holds for a slot the printer reports BLANK (no filament type):
  // a reel put in after a runout, or a spool assigned before the reel went in.
  // The blank-slot card names it and offers Replace / Unassign through the same
  // dialog and handlers as a filled slot; a blank slot with no spool offers
  // Assign only where the caller says a reel is there (`offerAssign`).
  // `notLoaded`: the slot is a dryer slot the printer reports physically empty,
  // where the drying plan counts the held spool as put in without feeding its
  // filament (upstream #3892); the card says so.
  const blankSlotSpool = (amsId: number, trayId: number, location: string, offerAssign: boolean, notLoaded = false) => {
    if (inventoryModeUnknown || spoolmanUnreachable || (spoolmanEnabled && spoolmanLoading)) return {};
    const open = (currentSpool?: { id: number; displayName: string; source: 'inventory' | 'spoolman' }) =>
      setAssignSpoolModal({ printerId: printer.id, amsId, trayId, trayInfo: { type: '', profile: '', color: '', location }, currentSpool });
    if (spoolmanEnabled) {
      const row = spoolmanSlotAssignments?.find((a) => a.printer_id === printer.id && a.ams_id === amsId && a.tray_id === trayId);
      const held = row ? spoolmanSpools?.find((s) => s.id === row.spoolman_spool_id) : undefined;
      if (!held) return { onAssignSpool: offerAssign ? () => open() : undefined };
      const displayName = formatSpoolDisplayName(held, effectiveSpoolTemplate);
      return {
        assigned: { label: displayName, colorHex: held.rgba ?? null, notLoaded, onUnassign: () => onUnassignSpoolmanSpool?.(held.id) },
        onAssignSpool: () => open({ id: held.id, displayName, source: 'spoolman' }),
      };
    }
    const held = onGetAssignment?.(printer.id, amsId, trayId)?.spool;
    if (!held) return { onAssignSpool: offerAssign ? () => open() : undefined };
    const displayName = formatSpoolDisplayName(held, effectiveSpoolTemplate);
    return {
      assigned: { label: displayName, colorHex: held.rgba ?? null, notLoaded, onUnassign: () => onUnassignSpool?.(printer.id, amsId, trayId) },
      onAssignSpool: () => open({ id: held.id, displayName, source: 'inventory' }),
    };
  };
  const [showFirmwareModal, setShowFirmwareModal] = useState(false);
  const [plateCheckResult, setPlateCheckResult] = useState<PlateDetectionResult | null>(null);
  const [isCheckingPlate, setIsCheckingPlate] = useState(false);
  const [isCalibrating, setIsCalibrating] = useState(false);
  const [editingRoi, setEditingRoi] = useState<{ x: number; y: number; w: number; h: number } | null>(null);
  const [isSavingRoi, setIsSavingRoi] = useState(false);
  const plateCheckHeadingId = useId();

  const { data: status, isError: statusFailed } = useQuery({
    queryKey: ['printerStatus', printer.id],
    queryFn: ({ signal }) => api.getPrinterStatus(printer.id, signal),
    refetchInterval: query => farmStatusPollInterval(30_000, query), // Fallback polling, WebSocket handles real-time
  });
  const { data: modelMatrix } = useQuery({
    queryKey: ['modelCompatibility'],
    queryFn: api.getModelCompatibility,
    staleTime: 60 * 60 * 1000,
  });

  // Opens this printer's camera the way asked — the icon passes the browser's
  // remembered mode, the caret the mode just picked.
  const openCamera = (mode: CameraViewMode) => {
    if (mode === 'embedded' && onOpenEmbeddedCamera) {
      onOpenEmbeddedCamera(printer.id, printer.name);
    } else {
      // Same helper the location header's camera buttons use, so the two
      // cannot drift apart over the window's geometry.
      openCameraWindow(printerSource(printer.id));
    }
  };

  // Check if any macros match this printer (for showing/hiding Macros menu item)
  const { data: allMacros } = useQuery({
    queryKey: ['macros'],
    queryFn: macrosApi.getMacros,
    staleTime: 60000,
  });
  const hasMatchingMacros = (allMacros || []).some((m: Macro) => {
    if (!m.enabled || !m.gcode?.trim()) return false;
    if (!m.printer_models.includes('*') && (!printer.model || !m.printer_models.includes(printer.model))) return false;
    if (m.swap_mode_only && !printer.swap_mode_enabled) return false;
    // A profile-bound macro only matches a printer that opted into that profile;
    // generic (null) macros still show everywhere.
    if (m.swap_profile && m.swap_profile !== printer.swap_profile) return false;
    return true;
  });

  // Check for firmware updates (cached for 5 minutes, can be disabled in settings)
  const { data: firmwareInfo } = useQuery({
    queryKey: ['firmwareUpdate', printer.id],
    queryFn: () => firmwareApi.checkPrinterUpdate(printer.id),
    staleTime: 5 * 60 * 1000,
    refetchInterval: 5 * 60 * 1000,
    enabled: checkPrinterFirmware && hasPermission('firmware:read'),
  });

  // Collect unique tray_info_idx values for cloud filament info lookup
  const trayInfoIds = useMemo(() => {
    const ids = new Set<string>();
    if (status?.ams) {
      for (const ams of status.ams) {
        for (const tray of ams.tray || []) {
          if (tray.tray_info_idx) {
            ids.add(tray.tray_info_idx);
          }
        }
      }
    }
    for (const vt of status?.vt_tray ?? []) {
      if (vt.tray_info_idx) ids.add(vt.tray_info_idx);
    }
    if (status?.nozzle_rack) {
      for (const slot of status.nozzle_rack) {
        if (slot.filament_id) {
          ids.add(slot.filament_id);
        }
      }
    }
    return Array.from(ids);
  }, [status?.ams, status?.vt_tray, status?.nozzle_rack]);

  // Fetch cloud filament info for tooltips (name includes color, also has K value)
  const { data: filamentInfo } = useQuery({
    queryKey: ['filamentInfo', trayInfoIds],
    queryFn: () => api.getFilamentInfo(trayInfoIds),
    enabled: trayInfoIds.length > 0,
    staleTime: 5 * 60 * 1000, // 5 minutes
  });

  // Fetch plate list for the archive linked to the active print (upstream #881
  // follow-up). Only queried when there's a running print backed by an archive;
  // shared React Query cache with the Queue / Archives pages keeps it cheap.
  // A calibration print's run is no archive entry (current_run_listed false): no plates to ask.
  const activeArchiveId =
    (status?.state === 'RUNNING' || status?.state === 'PAUSE') && status?.current_run_listed !== false
      ? status?.current_archive_id ?? null
      : null;
  const { data: activeArchivePlates } = useQuery({
    queryKey: ['archive-plates', activeArchiveId],
    queryFn: () => api.getArchivePlates(activeArchiveId!),
    enabled: activeArchiveId != null,
    staleTime: 5 * 60 * 1000,
  });
  const activePlateLabel = (() => {
    if (!activeArchivePlates?.is_multi_plate || status?.current_plate_id == null) return null;
    const plate = activeArchivePlates.plates.find(p => p.index === status.current_plate_id);
    return plate?.name || t('printers.plateNumber', { number: status.current_plate_id });
  })();

  // Fetch user-defined AMS friendly names from the database
  const { data: amsLabels, refetch: refetchAmsLabels } = useQuery({
    queryKey: ['amsLabels', printer.id],
    queryFn: () => api.getAmsLabels(printer.id),
    staleTime: 5 * 60 * 1000, // 5 minutes
  });
  // A person's names and links of the external spool inputs (upstream #3874)
  const { data: externalInputs } = useExternalInputs(printer.id);
  const [externalInputEditorOpen, setExternalInputEditorOpen] = useState(false);

  // Cache WiFi signal to prevent it disappearing on updates
  const [cachedWifiSignal, setCachedWifiSignal] = useState<number | null>(null);
  useEffect(() => {
    if (status?.wifi_signal != null) {
      setCachedWifiSignal(status.wifi_signal);
    }
  }, [status?.wifi_signal]);
  const wifiSignal = status?.wifi_signal ?? cachedWifiSignal;

  // Cache connected state to prevent flicker when status briefly becomes undefined
  const cachedConnected = useRef<boolean | undefined>(undefined);
  useEffect(() => {
    if (status?.connected !== undefined) {
      cachedConnected.current = status.connected;
    }
  }, [status?.connected]);
  const isConnected = status?.connected ?? cachedConnected.current;
  // Before the first status arrives the printer is neither connected nor offline: a red Offline
  // and Run diagnostic then were wrong (upstream #3570).
  const connectionState: 'connected' | 'offline' | 'pending' | 'unavailable' =
    isConnected === true ? 'connected' : isConnected === false ? 'offline' : statusFailed ? 'unavailable' : 'pending';
  const connectionUnknown = connectionState === 'pending' || connectionState === 'unavailable';

  // Cache ams_extruder_map to prevent L/R indicators bouncing on updates
  const cachedAmsExtruderMap = useRef<Record<string, number>>({});
  useEffect(() => {
    if (status?.ams_extruder_map && Object.keys(status.ams_extruder_map).length > 0) {
      cachedAmsExtruderMap.current = status.ams_extruder_map;
    }
  }, [status?.ams_extruder_map]);
  const amsExtruderMap = (status?.ams_extruder_map && Object.keys(status.ams_extruder_map).length > 0)
    ? status.ams_extruder_map
    : cachedAmsExtruderMap.current;

  // Same caching for the Filament Track Switch inlet bindings, for the same
  // reason: a partial MQTT frame briefly empties the map and the badges would
  // otherwise blink out. Dropped with the switch itself — a stale inlet on a
  // printer whose switch was removed would outrank its real extruder map.
  const ftsInstalled = status?.fila_switch?.installed === true;
  const cachedAmsSwitchInlet = useRef<Record<string, 'A' | 'B'>>({});
  useEffect(() => {
    if (status?.ams_switch_inlet && Object.keys(status.ams_switch_inlet).length > 0) {
      cachedAmsSwitchInlet.current = status.ams_switch_inlet;
    }
  }, [status?.ams_switch_inlet]);
  const amsSwitchInlet = !ftsInstalled
    ? {}
    : (status?.ams_switch_inlet && Object.keys(status.ams_switch_inlet).length > 0)
      ? status.ams_switch_inlet
      : cachedAmsSwitchInlet.current;

  // Cache AMS data to prevent it disappearing on idle/offline printers
  const cachedAmsData = useRef<AMSUnit[]>([]);
  useEffect(() => {
    if (status?.ams && status.ams.length > 0) {
      cachedAmsData.current = status.ams;
    }
  }, [status?.ams]);
  const amsData = (status?.ams && status.ams.length > 0) ? status.ams : cachedAmsData.current;
  // The K line exists only on slots with a known calibration. The AMS units and
  // the external spools are flex siblings in one row, so when any slot on the
  // card shows a value the others reserve its height — otherwise their fill
  // bars sit a line above their neighbours'. A card with no value anywhere
  // keeps its old height.
  const anySlotHasKValue = amsData.some(unit => unit.tray.some(tray => tray.k))
    || (status?.vt_tray ?? []).some(tray => tray.k);

  // Cache tray_now to prevent flickering when undefined values come in
  // Valid tray IDs: 0-253 for AMS, 254 for external spool
  // tray_now=255 means "no tray loaded" (Bambu protocol sentinel) - never active,
  // except on a direct rack whose snow said PrintTool 1's input (utils/trayIds).
  const cachedTrayNow = useRef<number | undefined>(undefined);
  const currentTrayNow = status?.tray_now;
  const currentTrayLoaded = namesLoadedSource(trayLayoutOf(status), currentTrayNow);
  // Update cache: "no tray" clears the cache; valid values get cached
  if (currentTrayNow !== undefined && currentTrayLoaded) {
    cachedTrayNow.current = currentTrayNow;
  } else if (currentTrayNow === 255) {
    cachedTrayNow.current = undefined;
  }
  const effectiveTrayNow = (currentTrayNow !== undefined && currentTrayLoaded)
    ? currentTrayNow
    : cachedTrayNow.current;

  // Runout / filament-replacement guidance (upstream #2587). The backend fills
  // these only while the print is PAUSED (global tray IDs, or null when idle /
  // unresolvable):
  //   expectedTray = the slot the firmware now expects filament in
  //   previousTray = the slot that ran out
  // With AMS Filament Backup the firmware advances to the next compatible slot,
  // so these are often different — the graphic highlights the expected one.
  const expectedTray = status?.expected_tray ?? null;
  const previousTray = status?.previous_tray ?? null;
  // #1762 (comment 2): while a print is running or paused, each AMS slot the
  // job actually pulls from gets a small "P1 / P2 / P3" pill naming the
  // print-slot mapped to it. Catches the reported scenario — an "any X1C"
  // queue job staged onto a printer with mismatched filament — because the
  // wrong-slot pill is visible the moment printing starts. Same wire data we
  // already receive (`PrinterStatus.ams_mapping`); this is purely surface.
  const activeMapping: number[] =
    (status?.state === 'RUNNING' || status?.state === 'PAUSE') && Array.isArray(status?.ams_mapping)
      ? status.ams_mapping
      : [];
  // Pre-format the runout slot labels (honoring user AMS friendly names) for the
  // HMS modal. null when the slot can't be placed → honest fallback copy.
  const formatRunoutSlotLabel = (globalId: number | null): string | null => {
    if (globalId === null) return null;
    const runoutLayout = trayLayoutOf(status);
    if (isExternal(runoutLayout, globalId)) {
      // A direct rack names its inputs by PrintTool (Ext-n); elsewhere one external. A person's
      // name of the input first (#3874) – on a dual-nozzle printer only the rack's ids say which
      // input, so there the generic label stays.
      if (runoutLayout.directRack) return externalInputName(externalInputs, globalId) ?? externalLabel(globalId);
      const single = status?.vt_tray?.length === 1 ? status.vt_tray[0].id ?? EXTERNAL_DEPUTY_ID : null;
      return (single !== null && externalInputName(externalInputs, single)) || t('printers.expectedSlot.external');
    }
    if (isAmsHtId(globalId)) {
      return amsLabels?.[globalId] || getAmsLabel(globalId, 1);
    }
    const [amsId, slot] = slotKey(runoutLayout, globalId);
    const amsName = amsLabels?.[amsId] || getAmsLabel(amsId, 4, layoutAmsType(runoutLayout, amsId));
    return t('printers.expectedSlot.label', { ams: amsName, slot: slot + 1 });
  };
  const runoutGuidance = status?.state === 'PAUSE'
    ? {
        expectedSlotLabel: formatRunoutSlotLabel(expectedTray),
        ranOutSlotLabel: formatRunoutSlotLabel(previousTray),
      }
    : null;

  // Fetch smart plug for this printer
  const { data: smartPlug } = useQuery({
    queryKey: ['smartPlugByPrinter', printer.id],
    queryFn: () => api.getSmartPlugByPrinter(printer.id),
  });

  // Fetch script plugs for this printer (for multi-device control)
  const { data: scriptPlugs } = useQuery({
    queryKey: ['scriptPlugsByPrinter', printer.id],
    queryFn: () => api.getScriptPlugsByPrinter(printer.id),
  });

  // Fetch smart plug status if plug exists (faster refresh for energy monitoring)
  const { data: plugStatus } = useQuery({
    queryKey: ['smartPlugStatus', smartPlug?.id],
    queryFn: () => smartPlug ? api.getSmartPlugStatus(smartPlug.id) : null,
    enabled: !!smartPlug,
    refetchInterval: 10000, // 10 seconds for real-time power display
  });

  // Fetch queue count for this printer
  const { data: queueItems } = usePrinterQueueRows(printer.id, 'pending');
  const queueCount = queueItems?.length ?? 0;

  // Pull this printer's summary counters off the global queues list. Shared
  // react-query key with the Queue page means no extra network on visits that
  // already hydrated the cache.
  const { data: printerQueues } = useQuery({
    ...farmQueryResumeOptions,
    queryKey: ['queues'],
    queryFn: api.getQueues,
    staleTime: 15000,
  });
  const printerQueue = printerQueues?.find(q => q.printer_id === printer.id);

  // Fetch currently printing queue item to show who started it (Issue #206)
  const { data: printingQueueItems } = usePrinterQueueRows(printer.id, 'printing', status?.state === 'RUNNING' || status?.state === 'PAUSE');

  // Fetch reprint user info (for prints started via Reprint, not queue - Issue #206). Keyed by
  // the run on the plate too, so an earlier run's answer is never shown while the new one loads;
  // the server answers `{}` when no run is bound, and then no name is shown.
  const { data: reprintUser } = useQuery({
    queryKey: ['currentPrintUser', printer.id, status?.current_archive_id ?? null],
    queryFn: () => api.getCurrentPrintUser(printer.id),
    enabled: status?.state === 'RUNNING',
  });

  // Combine both sources: queue item user takes precedence, then reprint user
  const currentPrintUser = printingQueueItems?.[0]?.created_by_username || reprintUser?.username;

  // The printer's newest archive. One request for the page: the cards' reads of a tick
  // travel together (`api.getLastPrint`). Kept under `['archives', …]` so whatever
  // refreshes the archive lists refreshes this line too.
  const { data: lastPrint } = useQuery({
    queryKey: ['archives', printer.id, 'last'],
    queryFn: () => api.getLastPrint(printer.id),
    enabled: status?.connected && status?.state !== 'RUNNING',
  });

  // Plate-clear status pill + button (#939, ported from upstream b046c2ca).
  const requirePlateClear = printer.require_plate_clear;
  const isPrintingOrPaused = status?.state === 'RUNNING' || status?.state === 'PAUSE';
  // Calibration flows physically drive the printer (run a print / send
  // commands), so both calibration kebab entries are gated on the printer
  // being online and not mid-print.
  const calibrationAvailable = isConnected === true && !isPrintingOrPaused;
  // The setting controls future holds. An existing hold (including an
  // auto-eject run) must remain visible and manually answerable when it is off.
  const needsPlateClear = status?.awaiting_plate_clear === true;
  // A queue job heating this printer before its start (upstream #3839): the card shows the stage in place
  // of the print before it. No job name -- the queue row names it.
  const queuePreheat = status?.connected && status.state !== 'RUNNING' && status.state !== 'PAUSE'
    ? status.queue_preheat ?? null
    : null;
  const soakSecondsLeft = useSoakSecondsLeft(queuePreheat);
  // Repeat needs a finished queue row to re-arm, and the gate can be armed
  // over nothing — then the button only ever answered "nothing is waiting".
  // An older backend does not send the field; then the button stays as before.
  const repeatAvailable = status?.repeat_available !== false;
  // Share the same queue query PrinterQueueWidget already uses — react-query
  // dedupes, zero extra network. We only need to know whether the widget will
  // be rendering its green "Clear & Start Next" CTA so we can hide our yellow
  // duplicate while it's visible.
  const pendingQueue = status?.connected === true ? queueItems : undefined;
  const hasAutoDispatchableQueue = (pendingQueue ?? []).some(i => !i.manual_start);
  const greenClearCtaVisible =
    needsPlateClear
    && (status?.state === 'FINISH' || status?.state === 'FAILED')
    && hasAutoDispatchableQueue;
  const showClearPlateButton = shouldShowClearPlateButton({
    needsPlateClear,
    isPrintingOrPaused,
    greenClearCtaVisible,
    viewMode,
  });
  // The same defects counters the queue widget carries beside its green pair,
  // here beside the yellow one — the pair the operator sees once the queue has
  // run dry, and the only pair the compact card ever draws.
  const plateDefects = usePlateDefects(
    printer.id,
    showClearPlateButton,
  );
  const plateStatus = (() => {
    if ((!requirePlateClear && !needsPlateClear) || !status?.connected) return null;
    if (isPrintingOrPaused) {
      return {
        label: t('printers.plateStatus.inUse'),
        className: 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-400',
      };
    }
    if (status.awaiting_plate_clear) {
      return {
        label: t('printers.plateStatus.notCleared'),
        className: 'bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400',
      };
    }
    return {
      label: t('printers.plateStatus.cleared'),
      className: 'bg-status-ok/20 text-status-ok',
    };
  })();
  const plateStatusPill = plateStatus ? (
    <span className={`inline-flex flex-shrink-0 items-center rounded-full px-2 py-0.5 text-[length:var(--pc-t10,10px)] font-medium ${plateStatus.className}`}>
      {plateStatus.label}
    </span>
  ) : null;

  // ── Size S (compact) — the 2026-09-09 redesign ───────────────────────────
  // No thumbnail, no status pip: model and name on one line, the state and
  // every chip on the next, the printer's condition in the card's shadow, the
  // job and the queue named. Everything below is derived once, for both the
  // header and the body.
  const compact = viewMode === 'compact';
  const hmsErrors = status?.connected && status.hms_errors ? filterKnownHMSErrors(status.hms_errors) : [];
  const hmsSevere = hmsErrors.some((e) => e.severity <= 2);
  const worstHms = hmsErrors.length ? [...hmsErrors].sort((a, b) => a.severity - b.severity)[0] : null;
  // The same catalogue query the HMS dialog runs, same key — react-query
  // shares it, so opening the dialog costs nothing more. Only asked for while
  // a compact card has an error to describe.
  const hmsDevicePrefix = (printer.serial_number ?? '').slice(0, 3).toUpperCase();
  const { data: hmsCatalogue } = useQuery({
    queryKey: ['hms-descriptions', hmsDevicePrefix, i18n.language],
    queryFn: () => api.getHMSDescriptions(hmsDevicePrefix, i18n.language),
    staleTime: Infinity,
    gcTime: Infinity,
    enabled: compact && hmsDevicePrefix.length === 3 && hmsErrors.length > 0,
  });
  const compactHms = worstHms ? hmsBrief(worstHms, hmsCatalogue?.descriptions) : null;
  const compactPaused = status?.connected === true && status.state === 'PAUSE';
  const compactShadow = !compact || !status?.connected
    ? undefined
    : hmsSevere || status.state === 'FAILED'
      ? COMPACT_SHADOW_ERROR
      : hmsErrors.length > 0 || compactPaused
        ? COMPACT_SHADOW_WARNING
        : undefined;
  // An offline card fades — its content, not the header actions or the menu.
  const compactDim = compact && status?.connected === false ? 'card-dimmed' : '';
  const compactStatusWord = connectionState === 'pending'
    ? t('printers.connection.pending')
    : connectionState === 'unavailable'
      ? t('printers.connection.unavailable')
      : !status?.connected
        ? t('printers.status.offline')
        : queuePreheat
          ? preheatStageLabel(queuePreheat, t)
          : getStatusDisplay(status.state, status.stg_cur_name, t);
  const compactJobName = compact && status?.connected && (status.state === 'RUNNING' || status.state === 'PAUSE')
    ? formatPrintName(status.subtask_name || status.current_print, status.gcode_file, t, activePlateLabel)
    : '';
  // "Далі: …" — the head of this printer's own queue, from the query the
  // green CTA decision already runs; nothing new on the wire.
  const nextQueued = pendingQueue?.[0];
  const nextQueuedName = nextQueued
    ? nextQueued.archive_name || nextQueued.library_file_name || t('common.fileNumber', { id: nextQueued.archive_id || nextQueued.library_file_id })
    : '';
  const queueStrip = compact && status?.connected && nextQueued && pendingQueue ? (
    <div className="mt-1.5 flex min-w-0 items-center gap-1.5 text-xs text-bambu-gray-light">
      <List className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] shrink-0" />
      <span className="min-w-0 truncate" data-hint={`${t('queue.nextInQueue')}: ${nextQueuedName}`}>
        {t('printers.queueStrip.next', { name: nextQueuedName })}
      </span>
      <QueueDuration seconds={nextQueued.print_time_seconds} />
      {pendingQueue.length > 1 && (
        <span className="shrink-0 rounded-full bg-yellow-500/20 px-1.5 py-px text-[length:var(--pc-t10,10px)] font-medium leading-none text-yellow-400">
          +{pendingQueue.length - 1}
        </span>
      )}
    </div>
  ) : null;

  // Determine if this card should be hidden (use cached connected state to prevent flicker)
  const shouldHide = hideIfDisconnected && isConnected === false;

  const deleteMutation = useMutation({
    mutationFn: (options: { deleteArchives: boolean }) =>
      api.deletePrinter(printer.id, options.deleteArchives),
    onSuccess: () => {
      void invalidatePrinterFleet(queryClient);
      invalidateDeletedPrinterAssignments(queryClient);
      queryClient.invalidateQueries({ queryKey: ['archives'] });
      queryClient.invalidateQueries({ queryKey: ['maintenanceOverview'] });
    },
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToDelete'), 'error'),
  });

  const connectMutation = useMutation({
    mutationFn: () => api.connectPrinter(printer.id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
    },
  });

  // Maintenance mode toggle (#1476). Wraps the `is_active` backend field that
  // already gates MQTT connection, queue dispatch, scheduler eligibility,
  // metrics and the print picker — so flipping this flag puts the printer out
  // of service across every consumer in one place. Used from the overflow menu
  // and EditPrinterModal.
  // With extended maintenance on, entering the mode here asks for the cause of
  // the downtime record it opened (the edit dialog and the bulk action do not).
  const { data: uiPreferences } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences });
  const asksDowntimeCause = uiPreferences?.extended_maintenance_enabled === true && hasPermission('maintenance:update');
  const [causePrompt, setCausePrompt] = useState(false);
  const closeCausePrompt = useCallback(() => setCausePrompt(false), []);
  const maintenanceMutation = useMutation({
    mutationFn: (isActive: boolean) => api.updatePrinter(printer.id, { is_active: isActive }),
    onSuccess: (_data, isActive) => {
      void invalidatePrinterFleet(queryClient);
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
      if (!isActive && asksDowntimeCause) {
        void queryClient.invalidateQueries({ queryKey: ['downtime'] });
        setCausePrompt(true);
      }
      showToast(
        isActive
          ? t('printers.maintenance.toastExited', { name: printer.name })
          : t('printers.maintenance.toastEntered', { name: printer.name }),
        'success',
      );
    },
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToUpdateSetting'), 'error'),
  });

  // Confirm before entering maintenance on a printing printer (entering mode
  // disconnects MQTT, which stops progress tracking + completion notifications
  // for the in-flight job).
  const [confirmMaintenanceEnter, setConfirmMaintenanceEnter] = useState(false);
  const handleEnterMaintenance = () => {
    if (status?.state === 'RUNNING' || status?.state === 'PAUSE') {
      setConfirmMaintenanceEnter(true);
    } else {
      maintenanceMutation.mutate(false);
    }
  };

  // Archive (soft-retire) the printer — hides it from the whole app + drops
  // MQTT while keeping its history. Blocked while printing (the backend also
  // 409s); pending queue items are cancelled server-side. Restore from
  // Settings → Printers. Distinct from Maintenance Mode (temporary park).
  const [confirmArchive, setConfirmArchive] = useState(false);
  const archiveMutation = useMutation({
    mutationFn: () => api.archivePrinter(printer.id),
    onSuccess: (res) => {
      void invalidatePrinterFleet(queryClient);
      invalidateQueueViews(queryClient);
      showToast(
        t('printers.archive.toastArchived', { name: printer.name, count: res.cancelled_items }),
        'success',
      );
      setConfirmArchive(false);
    },
    onError: (error: Error) => showToast(error.message || t('printers.archive.toastFailed'), 'error'),
  });

  const unlinkSpoolMutation = useMutation({
    mutationFn: (spoolId: number) => api.unlinkSpool(spoolId),
    onSuccess: (result) => {
      showToast(t('spoolman.unlinkSuccess') || result?.message, 'success');
      queryClient.invalidateQueries({ queryKey: ['linked-spools'] });
      queryClient.invalidateQueries({ queryKey: ['unlinked-spools'] });
    },
    onError: (error: Error) => {
      showToast(error.message || t('spoolman.unlinkFailed'), 'error');
    },
  });

  // AMS drying mutations
  const startDryingMutation = useMutation({
    mutationFn: ({ amsId, temp, duration, filament, rotateTray }: { amsId: number; temp: number; duration: number; filament: string; rotateTray: boolean; standing: number }) =>
      api.startDrying(printer.id, amsId, temp, duration, filament, rotateTray),
    onSuccess: (_data, { amsId, standing }) => {
      // Closed only while it still shows this unit.
      setDryingPopoverAmsId(current => (current === amsId ? null : current));
      // "Command sent", not "drying started" — the ack proves only that the
      // printer took it. The watch below reports whether it actually began.
      showToast(t('printers.drying.toastCommandSent'), 'success');
      setDryStartWatch(prev => ({ ...prev, [amsId]: standing }));
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
    },
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToSendCommand'), 'error'),
  });

  const { data: dryingSchedules } = useQuery({
    queryKey: DRYING_SCHEDULES_KEY,
    queryFn: () => api.listDryingSchedules(),
  });
  const onDryingScheduled = (amsId: number) => {
    queryClient.invalidateQueries({ queryKey: SCHEDULED_DRYINGS_KEY });
    queryClient.invalidateQueries({ queryKey: DRYING_SCHEDULES_KEY });
    setDryingPopoverAmsId(current => (current === amsId ? null : current));
    showToast(t('printers.drying.scheduled'), 'success');
  };
  const scheduleDryingMutation = useMutation({
    mutationFn: (body: ScheduledDryingInput) => api.createScheduledDrying(body),
    onSuccess: (_data, body) => onDryingScheduled(body.ams_id),
    onError: (error: Error) => showToast(error.message || t('printers.drying.scheduleFailed'), 'error'),
  });
  const createDryingRuleMutation = useMutation({
    mutationFn: (body: DryingScheduleInput) => api.createDryingSchedule(body),
    onSuccess: (_data, body) => onDryingScheduled(body.ams_id),
    onError: (error: Error) => showToast(error.message || t('printers.drying.scheduleFailed'), 'error'),
  });

  // Each Stop a person sends, counted per unit: a restart still waiting for its
  // unit to go idle sees one that came after it began and starts nothing.
  const dryingStopsRef = useRef<Record<number, number>>({});
  const stopDryingMutation = useMutation({
    mutationFn: (amsId: number) => api.stopDrying(printer.id, amsId),
    onMutate: (amsId) => {
      dryingStopsRef.current[amsId] = (dryingStopsRef.current[amsId] ?? 0) + 1;
    },
    onSuccess: (_data, amsId) => {
      showToast(t('printers.drying.toastStopSent'), 'success');
      // A stop cancels any pending start verdict for that unit.
      setDryStartWatch(prev => {
        if (!(amsId in prev)) return prev;
        const next = { ...prev };
        delete next[amsId];
        return next;
      });
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
    },
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToSendCommand'), 'error'),
  });

  // "Restart with these settings" from the settings of a running cycle
  // (upstream #3892). The firmware takes no new settings mid-cycle, so this
  // stops the running one, waits for the AMS to report it over (not drying,
  // cooling or stopping), then starts the new one. Until then the cycle keeps
  // running: "Change" alone only opens the settings.
  // Which AMS and view the popover shows now, for the restart's error: inline
  // when the popover is still on that unit's settings, a toast otherwise (it
  // was closed, or reopened on the running cycle's status).
  const dryingPopoverAmsIdRef = useRef(dryingPopoverAmsId);
  dryingPopoverAmsIdRef.current = dryingPopoverAmsId;
  const dryingPopoverViewRef = useRef(dryingPopoverView);
  dryingPopoverViewRef.current = dryingPopoverView;
  const restartDryingMutation = useMutation({
    mutationFn: async ({ amsId, temp, duration, filament, rotateTray }: { amsId: number; temp: number; duration: number; filament: string; rotateTray: boolean }) => {
      const stopsBefore = dryingStopsRef.current[amsId] ?? 0;
      const stoppedMeanwhile = () => (dryingStopsRef.current[amsId] ?? 0) !== stopsBefore;
      await api.stopDrying(printer.id, amsId);
      let idle = false;
      for (let poll = 0; poll < DRYING_RESTART_POLLS && !stoppedMeanwhile(); poll++) {
        const fresh = await queryClient.fetchQuery({
          queryKey: ['printerStatus', printer.id],
          queryFn: () => api.getPrinterStatus(printer.id),
          staleTime: 0,
        });
        const unit = fresh?.ams?.find(a => a.id === amsId);
        if (unit && unit.dry_time === 0 && !unit.dry_status) {
          idle = true;
          break;
        }
        await new Promise(resolve => setTimeout(resolve, DRYING_RESTART_POLL_MS));
      }
      // Still drying, cooling or stopping after the wait: send nothing. The
      // start endpoint would take it, and the old cycle's cooling would then
      // read as the new one having started.
      if (stoppedMeanwhile()) throw new DryingRestartCancelledError();
      if (!idle) throw new DryingRestartNotIdleError(t('printers.drying.restartNotIdle'));
      return api.startDrying(printer.id, amsId, temp, duration, filament, rotateTray);
    },
    onSuccess: (_data, { amsId }) => {
      setDryingPopoverAmsId(current => (current === amsId ? null : current));
      showToast(t('printers.drying.toastCommandSent'), 'success');
      // The unit was idle when the start went out: no timer stands.
      setDryStartWatch(prev => ({ ...prev, [amsId]: 0 }));
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
    },
    onError: (error: Error, { amsId }) => {
      if (error instanceof DryingRestartCancelledError) {
        // The Stop said its own word.
      } else if (
        error instanceof DryingRestartNotIdleError
        && dryingPopoverAmsIdRef.current === amsId
        && dryingPopoverViewRef.current === 'start'
      ) {
        setDryingRestartError(error.message);
      } else {
        showToast(error.message || t('printers.toast.failedToSendCommand'), 'error');
      }
      // The stop may have gone through before the start failed.
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
    },
  });

  // The drying plan for the AMS whose popover is open (upstream #3892): the
  // backend's temperature, time and limiting spool, the same plan auto-drying
  // runs on. Keyed on what the plan reads from the unit and the printer, so a
  // spool swapped in a dryer slot (or assigned from the popover), or filament
  // fed through a hotend's bypass inlet (the slot's presence and the external
  // inputs), fetches a new one.
  const dryingPlanAms = dryingPopoverAmsId !== null ? amsData.find(a => a.id === dryingPopoverAmsId) : undefined;
  const dryingPlanTrayKey = (tray: { tray_type?: string | null; tray_info_idx?: string | null; drying_temp?: number | null; drying_time?: number | null }) =>
    `${tray.tray_type ?? ''}:${tray.tray_info_idx ?? ''}:${tray.drying_temp ?? ''}:${tray.drying_time ?? ''}`;
  const dryingPlanKey = dryingPlanAms
    ? [
        (dryingPlanAms.dryer_slots ?? []).join(','),
        ...dryingPlanAms.tray.map(tray => `${tray.id}:${dryingPlanTrayKey(tray)}:${tray.exists ?? ''}:${tray.state ?? ''}`),
        ...(status?.vt_tray ?? []).map(vt => `vt${vt.id}:${dryingPlanTrayKey(vt)}`),
        status?.state ?? '',
      ].join('|')
    : '';
  const dryingPlanQuery = useQuery({
    queryKey: ['drying-plan', printer.id, dryingPopoverAmsId, dryingPlanKey],
    queryFn: () => api.getDryingPlan(printer.id, dryingPopoverAmsId as number),
    enabled: dryingPopoverAmsId !== null && dryingPopoverView === 'start',
    // Fetched again on every open (the presets table can change too); Start
    // waits for it, so a cycle never starts from an earlier answer.
    retry: false,
    staleTime: 0,
  });
  const dryingPlan = dryingPlanQuery.data && dryingPlanQuery.data.ams_id === dryingPopoverAmsId ? dryingPlanQuery.data : undefined;
  // Prefill the controls from the plan when the popover opens and whenever the
  // plan's answer changes, until the user changes one of them in this open.
  // The temperature is the inlet-safe one, as auto-drying uses: Studio's
  // recommendation above it needs a filament end pulled out of the AMS inlet
  // first, which the popover offers as an opt-in.
  useEffect(() => {
    if (!dryingPlan) return;
    const edited = dryingUserEditedRef.current;
    const defaults = dryingDefaultsRef.current;
    if (dryingPlan.temp == null && defaults) {
      // Nothing to recommend, as after the only spool it counted was unassigned
      // (upstream #3975): not that spool's settings, but what the popover opened with.
      if (!edited.has('temp')) setDryingTemp(defaults.temp);
      if (!edited.has('hours')) setDryingDuration(defaults.hours);
      if (!edited.has('filament')) setDryingFilament(defaults.filament);
      return;
    }
    const temp = dryingPlan.inlet_safe_temp ?? dryingPlan.temp;
    if (temp != null && !edited.has('temp')) setDryingTemp(clampDryingTemp(temp));
    if (dryingPlan.hours != null && !edited.has('hours')) setDryingDuration(Math.min(DRYING_MAX_HOURS, Math.max(1, Math.round(dryingPlan.hours))));
    // The material the start command names, as auto-drying would name it: the
    // presets table's key, or the material itself when the table has no row
    // for it (the select then offers it too).
    if (dryingPlan.filament && !edited.has('filament')) setDryingFilament(dryingPlan.filament);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- refill only on a new open or a changed answer, not on every edit
  }, [dryingOpenSeq, dryingPlan?.ams_id, dryingPlan?.temp, dryingPlan?.inlet_safe_temp, dryingPlan?.hours, dryingPlan?.filament]);

  // While a restart of the popover's unit runs, Back and Escape do nothing: the
  // settings stay up until it ends. A Stop sent meanwhile (the card, a reopened
  // status view) cancels the restart's start.
  const dryingRestartRunning = restartDryingMutation.isPending && restartDryingMutation.variables?.amsId === dryingPopoverAmsId;
  // The settings of a running cycle, opened with "Change" from its status
  // view. It stays that view while its restart runs and after one that found
  // the AMS not done stopping, though the stopped cycle is gone by then. A
  // parked timer is no running cycle: Now replaces it as before.
  const dryingInChangeView = dryingPopoverView === 'start' && !!dryingPlanAms
    && (isDryingRunning(dryingPlanAms) || dryingRestartRunning || !!dryingRestartError);
  const backToDryingStatus = (byKeyboard: boolean) => {
    dryingKeyboardFocusRef.current = byKeyboard;
    setDryingPopoverView('status');
    setDryingStopArmed(false);
    setDryingRestartError(null);
  };

  // Escape closes the popover (not while the assign dialog opened from it is
  // up); from the settings of a running cycle it goes back to its status first.
  useEffect(() => {
    if (dryingPopoverAmsId === null || assignSpoolModal || dryingRestartRunning) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (dryingInChangeView) {
        backToDryingStatus(true);
      } else {
        setDryingPopoverAmsId(null);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [dryingPopoverAmsId, assignSpoolModal, dryingInChangeView, dryingRestartRunning]);

  // A cycle that starts while the start form is open (at the printer, from a
  // schedule, from another tab) turns that form into a running cycle's
  // settings: show the running cycle instead.
  const dryingPopoverCycleRunning = !!dryingPlanAms && isDryingRunning(dryingPlanAms);
  const dryingPrevCycleRunningRef = useRef(dryingPopoverCycleRunning);
  useEffect(() => {
    const was = dryingPrevCycleRunningRef.current;
    dryingPrevCycleRunningRef.current = dryingPopoverCycleRunning;
    if (was || !dryingPopoverCycleRunning || dryingPopoverView !== 'start' || dryingRestartRunning) return;
    setDryingMode('now');
    setDryingPopoverView('status');
    setDryingStopArmed(false);
    setDryingRestartError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only on the change from not running to running
  }, [dryingPopoverCycleRunning]);

  // The status view is for a running cycle: close it once the cycle is over
  // (it finished, or was stopped at the printer or from the card's bar).
  useEffect(() => {
    if (dryingPopoverView !== 'status' || dryingPopoverAmsId === null || stopDryingMutation.isPending) return;
    const unit = amsData.find(a => a.id === dryingPopoverAmsId);
    if (unit && !isDryingRunning(unit)) setDryingPopoverAmsId(null);
  }, [dryingPopoverView, dryingPopoverAmsId, amsData, stopDryingMutation.isPending]);

  // "Change" on a running cycle opens the settings for a new one and leaves the
  // cycle running: only "Restart with these settings" (Now) stops it, and the
  // other start modes schedule the next cycle; closing the popover keeps it
  // going.
  const changeDryingCycle = (byKeyboard: boolean) => {
    dryingKeyboardFocusRef.current = byKeyboard;
    setDryingPopoverView('start');
    setDryingMode('now');
    setDryingStopArmed(false);
    setDryingRestartError(null);
    dryingUserEditedRef.current.clear();
    setDryingOpenSeq(seq => seq + 1);
  };

  // Keyboard focus: into the popover when it opens or switches view. From the
  // keyboard, its first field (the temperature, or Change in the status view;
  // else the first control that is not the close button); from a pointer, the
  // popover itself, so Tab starts there with no ring on show. Back to the
  // flame button when it closes.
  const dryingPopoverShown = dryingPopoverAmsId !== null && dryingPopoverPos !== null && !assignSpoolModal;
  useEffect(() => {
    if (!dryingPopoverShown) return;
    if (!dryingKeyboardFocusRef.current) {
      dryingPopoverRef.current?.focus({ preventScroll: true });
      return;
    }
    const initial = dryingPopoverRef.current?.querySelector<HTMLElement>('[data-drying-initial]:not(:disabled)');
    if (initial) {
      initial.focus({ preventScroll: true });
      return;
    }
    const controls = dryingPopoverRef.current?.querySelectorAll<HTMLElement>(
      'button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex]:not([tabindex="-1"])',
    );
    const list = controls ? Array.from(controls) : [];
    (list.find(el => !el.hasAttribute('data-drying-close')) ?? list[0])?.focus({ preventScroll: true });
  }, [dryingPopoverShown, dryingPopoverView, dryingOpenSeq]);
  useEffect(() => {
    if (dryingPopoverAmsId === null) return;
    const anchor = dryingTriggerRef.current;
    return () => {
      if (anchor?.isConnected) anchor.focus({ preventScroll: true });
    };
  }, [dryingPopoverAmsId]);

  // Resolve a pending drying watch off the live AMS state: silently when the unit
  // really started, with a warning when it reports Error (#2533).
  useEffect(() => {
    const watched = Object.keys(dryStartWatch);
    if (watched.length === 0) return;
    const started: number[] = [];
    const failed: number[] = [];
    for (const key of watched) {
      const amsId = Number(key);
      const unit = amsData?.find(u => u.id === amsId);
      if (!unit) continue;
      const verdict = dryStartVerdict(unit, dryStartWatch[amsId]);
      if (verdict === 'started') started.push(amsId);
      else if (verdict === 'failed') failed.push(amsId);
    }
    if (started.length === 0 && failed.length === 0) return;
    failed.forEach(() => showToast(t('printers.drying.toastNotStarted'), 'warning'));
    setDryStartWatch(prev => {
      const next = { ...prev };
      for (const amsId of [...started, ...failed]) delete next[amsId];
      return next;
    });
  }, [amsData, dryStartWatch, showToast, t]);

  // Arm one timeout per watched unit; a watch that survives it is the verdict.
  useEffect(() => {
    const timers = dryStartTimersRef.current;
    for (const key of Object.keys(dryStartWatch)) {
      const amsId = Number(key);
      if (timers[amsId]) continue;
      timers[amsId] = setTimeout(() => {
        delete timers[amsId];
        showToast(t('printers.drying.toastNotStarted'), 'warning');
        setDryStartWatch(prev => {
          if (!(amsId in prev)) return prev;
          const next = { ...prev };
          delete next[amsId];
          return next;
        });
      }, DRY_START_CONFIRM_MS);
    }
    // Drop timers for units that already resolved.
    for (const key of Object.keys(timers)) {
      const amsId = Number(key);
      if (!(amsId in dryStartWatch)) {
        clearTimeout(timers[amsId]);
        delete timers[amsId];
      }
    }
  }, [dryStartWatch, showToast, t]);

  // Card unmount (printer removed / archived / view switched) must not leak a timer.
  useEffect(() => {
    const timers = dryStartTimersRef.current;
    return () => {
      for (const id of Object.values(timers)) clearTimeout(id);
    };
  }, []);

  // Smart plug control mutations
  const powerControlMutation = useMutation({
    mutationFn: (action: 'on' | 'off') =>
      smartPlug ? api.controlSmartPlug(smartPlug.id, action) : Promise.reject('No plug'),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['smartPlugStatus', smartPlug?.id] });
    },
  });

  const toggleAutoOffMutation = useMutation({
    mutationFn: (enabled: boolean) =>
      smartPlug ? api.updateSmartPlug(smartPlug.id, { auto_off: enabled }) : Promise.reject('No plug'),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['smartPlugByPrinter', printer.id] });
      // Also invalidate the smart-plugs list to keep Settings page in sync
      queryClient.invalidateQueries({ queryKey: ['smart-plugs'] });
    },
  });

  // Run HA entity mutation - scripts use 'on' (trigger), switches use 'toggle'
  const runScriptMutation = useMutation({
    mutationFn: ({ id, action }: { id: number; action: 'on' | 'toggle' }) => api.controlSmartPlug(id, action),
    onSuccess: () => {
      showToast(t('printers.toast.scriptTriggered'));
    },
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToRunScript'), 'error'),
  });

  // Print control mutations
  const stopPrintMutation = useMutation({
    mutationFn: () => api.stopPrint(printer.id),
    onSuccess: () => {
      showToast(t('printers.toast.printStopped'));
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
    },
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToStopPrint'), 'error'),
  });

  const pausePrintMutation = useMutation({
    mutationFn: () => api.pausePrint(printer.id),
    onSuccess: () => {
      showToast(t('printers.toast.printPaused'));
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
    },
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToPausePrint'), 'error'),
  });

  const resumePrintMutation = useMutation({
    mutationFn: () => api.resumePrint(printer.id),
    onSuccess: () => {
      showToast(t('printers.toast.printResumed'));
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
    },
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToResumePrint'), 'error'),
  });

  const clearPlateMutation = useMutation({
    mutationFn: () => api.clearPlate(printer.id, plateDefects.body()),
    onSuccess: (result) => {
      showToast(t('queue.clearPlateSuccess'));
      queryClient.setQueryData(['printerStatus', printer.id], (old: PrinterStatus | undefined) =>
        old ? { ...old, awaiting_plate_clear: false } : old
      );
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
      invalidateQueueViews(queryClient);
      plateDefects.afterAnswer(result);
    },
    onError: (error: Error) => {
      showToast(error.message || t('printers.toast.failedToSendCommand'), 'error');
      plateDefects.afterFailedAnswer();
    },
  });

  // A swap printer's plate changer (upstream #3575, G02 N14): counted and shown in Swap mode only. At 0
  // the queue sends the printer nothing, so the reset always asks first. A missing count with a capacity
  // reads as empty, as the server reads it, and so does a count the server could not book. The count is
  // BamDude's own: shown with the printer off too.
  const plateCapacity = printer.swap_mode_enabled ? printer.plate_capacity : null;
  const platesRemaining = plateCapacity != null ? Math.max(0, printer.plates_remaining ?? 0) : null;
  const plateChangerEmpty = plateCapacity != null && (platesRemaining === 0 || printer.plates_count_unknown === true);
  const canRefillPlates = hasPermission('printers:clear_plate');
  const refillPlatesMutation = useMutation({
    mutationFn: () => api.refillPlates(printer.id),
    onSuccess: (updated: Printer) => {
      showToast(t('printers.plateChanger.refilledToast', { capacity: updated.plate_capacity }));
      void invalidatePrinterFleet(queryClient);
      invalidateQueueViews(queryClient);
    },
    onError: (error: Error) => showToast(error.message || t('printers.plateChanger.refillFailed'), 'error'),
  });
  const plateChangerText = plateChangerEmpty
    ? t('printers.plateChanger.empty')
    : t('printers.plateChanger.count', { remaining: platesRemaining, capacity: plateCapacity });
  const plateChangerChip = plateCapacity != null && (printer.plate_changer_show_count !== false || plateChangerEmpty) ? (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        setShowRefillConfirm(true);
      }}
      disabled={!canRefillPlates || refillPlatesMutation.isPending}
      className={`text-[length:var(--pc-t10,10px)] px-1 py-0.5 rounded inline-flex items-center gap-0.5 disabled:cursor-default ${
        plateChangerEmpty
          ? 'bg-red-100 dark:bg-red-500/20 text-red-700 dark:text-red-400'
          : platesRemaining === 1
            ? 'bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400'
            : 'bg-bambu-green/15 text-bambu-green'
      }`}
      data-hint={canRefillPlates ? `${plateChangerText} – ${t('printers.plateChanger.refillHint', { capacity: plateCapacity })}` : plateChangerText}
      aria-label={plateChangerText}
    >
      <SquareStack className="w-[var(--pc-i25,0.625rem)] h-[var(--pc-i25,0.625rem)]" />
      {`${platesRemaining}/${plateCapacity}`}
    </button>
  ) : null;
  // Only an empty changer gets the full-width button, beside the plate-clear answer.
  const refillPlatesButton = plateChangerEmpty ? (
    <div className="mt-2">
      <button
        type="button"
        onClick={() => setShowRefillConfirm(true)}
        disabled={refillPlatesMutation.isPending || !canRefillPlates}
        className="w-full inline-flex items-center justify-center gap-2 px-3 py-1.5 rounded-lg bg-red-100 dark:bg-red-500/20 border border-red-300 dark:border-red-400/40 text-red-700 dark:text-red-400 hover:bg-red-500/30 transition-colors text-xs font-medium disabled:opacity-50"
        data-hint={canRefillPlates ? t('printers.plateChanger.refillHint', { capacity: plateCapacity }) : t('printers.permission.noControl')}
      >
        {refillPlatesMutation.isPending ? (
          <Loader2 className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] animate-spin" />
        ) : (
          <PackagePlus className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
        )}
        {t('printers.plateChanger.refill')}
      </button>
    </div>
  ) : null;

  // The other answer to a full plate. Drops the gate optimistically exactly as
  // clearPlate does — the backend releases it too, and leaving it set would keep
  // the pair on screen after the job has already gone back into the queue.
  const repeatPrintMutation = useMutation({
    mutationFn: () => api.repeatPrint(printer.id, plateDefects.repeatBody()),
    onSuccess: (result) => {
      showToast(t('queue.repeatPrintSuccess'));
      queryClient.setQueryData(['printerStatus', printer.id], (old: PrinterStatus | undefined) =>
        old ? { ...old, awaiting_plate_clear: false } : old
      );
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
      invalidateQueueViews(queryClient);
      plateDefects.afterAnswer(result);
    },
    onError: (error: Error) => {
      showToast(error.message || t('printers.toast.failedToSendCommand'), 'error');
      plateDefects.afterFailedAnswer();
    },
  });

  // Chamber light mutation with optimistic update
  const chamberLightMutation = useMutation({
    mutationFn: (on: boolean) => api.setChamberLight(printer.id, on),
    onMutate: async (on) => {
      // Cancel any outgoing refetches
      await queryClient.cancelQueries({ queryKey: ['printerStatus', printer.id] });
      // Snapshot the previous value
      const previousStatus = queryClient.getQueryData(['printerStatus', printer.id]);
      // Optimistically update
      queryClient.setQueryData(['printerStatus', printer.id], (old: typeof status) => ({
        ...old,
        chamber_light: on,
      }));
      return { previousStatus };
    },
    onSuccess: (_, on) => {
      showToast(t(on ? 'camera.chamberLightTurnedOn' : 'camera.chamberLightTurnedOff'));
    },
    onError: (error: Error, _, context) => {
      // Rollback on error
      if (context?.previousStatus) {
        queryClient.setQueryData(['printerStatus', printer.id], context.previousStatus);
      }
      showToast(error.message || t('printers.toast.failedToControlChamberLight'), 'error');
    },
  });

  // Print speed mutation with optimistic update
  const printSpeedMutation = useMutation({
    mutationFn: (mode: number) => api.setPrintSpeed(printer.id, mode),
    onMutate: async (mode) => {
      await queryClient.cancelQueries({ queryKey: ['printerStatus', printer.id] });
      const previousStatus = queryClient.getQueryData(['printerStatus', printer.id]);
      queryClient.setQueryData(['printerStatus', printer.id], (old: typeof status) => ({
        ...old,
        speed_level: mode,
      }));
      return { previousStatus };
    },
    onError: (error: Error, _, context) => {
      if (context?.previousStatus) {
        queryClient.setQueryData(['printerStatus', printer.id], context.previousStatus);
      }
      showToast(error.message || t('printers.toast.failedToSetSpeed'), 'error');
    },
  });

  // Airduct fan speed. No optimistic update: the printer's own reported speed
  // is the only honest source, the mode can refuse the change outright, and a
  // badge that snapped to the requested value and then drifted back would read
  // as the control being flaky rather than as the mode owning the fan.
  const fanSpeedMutation = useMutation({
    mutationFn: ({ partId, percent, confirm }: { partId: number; percent: number; confirm?: boolean }) =>
      api.setFanSpeed(printer.id, partId, percent, confirm ?? false),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] }),
    onError: (error: Error) =>
      showToast(error.message || t('printers.toast.failedToSendCommand'), 'error'),
  });

  // Backup toggle from the AMS Backup modal. Deliberately the SAME wire call
  // the AMS settings dialog makes (`action: 'auto_switch_filament'`) rather
  // than upstream's separate /ams-backup route, which we never ported — one
  // write path for one printer flag.
  const amsBackupToggleMutation = useMutation({
    mutationFn: (enabled: boolean) =>
      api.postAmsSettings(printer.id, { action: 'auto_switch_filament', enabled }),
    onError: (error: Error) =>
      showToast(error.message || t('printers.toast.failedToSendCommand'), 'error'),
  });

  // ⚠️ /jog, not /bed-jog. The arrows send BambuStudio's arrow value ("up" =
  // negative = the part that travels on Z goes up) and the backend applies the
  // i3 flip. /bed-jog means a model-independent GAP for API clients — the
  // opposite sign of an arrow on a bed-slinger (upstream #1334, audit D11).
  const bedJogMutation = useMutation({
    mutationFn: ({ distance }: { distance: number }) => api.jogAxis(printer.id, 'z', distance),
    onError: (error: Error) =>
      showToast(error.message || t('printers.toast.failedToSendCommand'), 'error'),
  });

  const homeAxesMutation = useMutation({
    mutationFn: (axes: 'z' | 'xy' | 'all') => api.homeAxes(printer.id, axes),
    onSuccess: () => {
      showToast(t('printers.bedJog.homingStarted'));
      // Nothing is remembered here: whether the card's Z jog asks to home first
      // is the printer's own home flag (status.axis_at_home), which the printer
      // reports once it has actually homed — as in the motion window.
    },
    onError: (error: Error) =>
      showToast(error.message || t('printers.toast.failedToSendCommand'), 'error'),
  });

  // Plate detection setting mutation
  const plateDetectionMutation = useMutation({
    mutationFn: (enabled: boolean) => api.updatePrinter(printer.id, { plate_detection_enabled: enabled }),
    onSuccess: () => {
      void invalidatePrinterFleet(queryClient);
      showToast(plateDetectionMutation.variables ? t('printers.toast.plateCheckEnabled') : t('printers.toast.plateCheckDisabled'));
    },
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToUpdateSetting'), 'error'),
  });

  // Query for printable objects (for skip functionality)
  // Fetch when printing with 2+ objects, slicer-side exclude support, OR when modal is open
  const isPrintingWithObjects =
    (status?.state === 'RUNNING' || status?.state === 'PAUSE')
    && (status?.printable_objects_count ?? 0) >= 2
    && (status?.skip_objects_supported ?? false);
  const { data: objectsData } = useQuery({
    ...farmQueryResumeOptions,
    queryKey: ['printableObjects', printer.id, activeArchiveId ?? 'unbound'],
    queryFn: ({ signal }) => farmRead(`objects-${printer.id}-${activeArchiveId ?? 'unbound'}`, signal,
      owned => api.getPrintableObjects(printer.id, owned)),
    enabled: showSkipObjectsModal || isPrintingWithObjects,
    refetchInterval: showSkipObjectsModal
      ? query => farmPollInterval(5000, query)
      : isPrintingWithObjects ? query => farmPollInterval(30000, query) : false,
    retry: farmReadRetry,
    retryDelay: farmReadRetryDelay,
  });

  // State for tracking which AMS slot is being refreshed
  const [refreshingSlot, setRefreshingSlot] = useState<{ amsId: number; slotId: number } | null>(null);
  // Track if we've seen the printer enter "busy" state (ams_status_main !== 0)
  const seenBusyStateRef = useRef<boolean>(false);
  // Fallback timeout ref
  const refreshTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Minimum display time passed
  const minTimePassedRef = useRef<boolean>(false);

  // AMS slot refresh mutation
  const refreshAmsSlotMutation = useMutation({
    mutationFn: ({ amsId, slotId }: { amsId: number; slotId: number }) =>
      api.refreshAmsSlot(printer.id, amsId, slotId),
    onMutate: ({ amsId, slotId }) => {
      // Clear any existing timeout
      if (refreshTimeoutRef.current) {
        clearTimeout(refreshTimeoutRef.current);
      }
      // Reset state
      seenBusyStateRef.current = false;
      minTimePassedRef.current = false;
      setRefreshingSlot({ amsId, slotId });
      // Minimum display time (2 seconds)
      setTimeout(() => {
        minTimePassedRef.current = true;
      }, 2000);
      // Fallback timeout (30 seconds max)
      refreshTimeoutRef.current = setTimeout(() => {
        setRefreshingSlot(null);
      }, 30000);
    },
    onSuccess: (data) => {
      showToast(data.message || t('printers.toast.rfidRereadInitiated'));
    },
    onError: (error: Error) => {
      showToast(error.message || t('printers.toast.failedToRereadRfid'), 'error');
      if (refreshTimeoutRef.current) {
        clearTimeout(refreshTimeoutRef.current);
      }
      setRefreshingSlot(null);
    },
  });

  // AMS load / unload mutations (#891). The printer no-ops gracefully if the
  // target slot is empty, so the button stays enabled and the toast surfaces
  // whatever the printer actually reports.
  // A direct rack's load into a warm chamber (BS62 check_chamber_soft_temp): the
  // backend refuses with chamber_too_hot_for_load and the operator may continue.
  const [hotChamberLoad, setHotChamberLoad] = useState<{ trayId: number; message: string } | null>(null);
  const amsLoadMutation = useMutation({
    mutationFn: ({ trayId, extruderId, confirmHotChamber }: { trayId: number; extruderId?: number; confirmHotChamber?: boolean }) =>
      api.amsLoadFilament(printer.id, trayId, extruderId, confirmHotChamber),
    onSuccess: () => {
      setFeedDirectionRequest(null);
      showToast(t('printers.ams.loadSuccess'));
    },
    onError: (error: Error, variables) => {
      setFeedDirectionRequest(null);
      if (error instanceof ApiError && error.code === 'chamber_too_hot_for_load') {
        setHotChamberLoad({ trayId: variables.trayId, message: error.message });
        return;
      }
      showToast(error.message || t('printers.ams.loadFailed'), 'error');
    },
  });
  // A direct rack's slot command refused by its verdict (services/direct_rack_actions): the reason, in words.
  const rackRefusalText = (code?: string | null) =>
    code ? t(`printers.rackAction.${code}`, { defaultValue: code }) : undefined;
  // A direct rack's running filament change: Studio's Retry and Stop.
  const filamentChangeMutation = useMutation({
    mutationFn: (action: 'retry' | 'stop') => api.controlFilamentChange(printer.id, action),
    onError: (error: Error) => showToast(error.message, 'error'),
  });
  // P3C "Read all": every AMS 3P slot's tag.
  const readAllRfidMutation = useMutation({
    mutationFn: (amsId: number) => api.readAllAmsRfid(printer.id, amsId),
    onSuccess: () => showToast(t('printers.rackAms.readAllSent')),
    onError: (error: Error) => showToast(error.message, 'error'),
  });
  // Names the slot, so a dual-nozzle printer unloads the hotend holding it —
  // not whatever the printer-wide tray_now names (upstream 9500c046).
  const amsUnloadMutation = useMutation({
    mutationFn: (trayId: number | undefined) => api.amsUnloadFilament(printer.id, trayId),
    onSuccess: () => showToast(t('printers.ams.unloadSuccess')),
    onError: (error: Error) => showToast(error.message || t('printers.ams.unloadFailed'), 'error'),
  });
  // A direct rack's Unload all: every hotend the slot verdicts let unload, in one command
  // (Bambu Studio's batch Unload). Asked to confirm first; the printer then wants a hand pull.
  const [unloadAllConfirm, setUnloadAllConfirm] = useState(false);
  const amsUnloadAllMutation = useMutation({
    mutationFn: () => api.amsUnloadAll(printer.id),
    onSuccess: () => showToast(t('printers.rackAms.unloadAllSent')),
    onError: (error: Error) => showToast(error.message || t('printers.ams.unloadFailed'), 'error'),
  });

  // The pending "which hotend?" question, set only while its dialog is open.
  // A Filament Track Switch makes both hotends reachable from every AMS slot,
  // so the load has to name one (upstream 9500c046, BambuStudio's
  // FeedDirectionDialog).
  const [feedDirectionRequest, setFeedDirectionRequest] = useState<{
    trayId: number;
    amsId: number;
    slotId: number;
    slotLabel: string;
  } | null>(null);
  const startAmsSlotLoad = (amsId: number, slotId: number) => {
    // An AMS-HT tray is its unit id (128-135), as tray_now reports it — not
    // unit * 4 + slot, which is 512 for HT-A (upstream 5a9415e2e).
    const trayId = getGlobalTrayId(amsId, slotId, false);
    if (!status?.fila_switch?.installed) {
      amsLoadMutation.mutate({ trayId });
      return;
    }
    // Nothing can be routed until every AMS sits on an inlet; Studio shows the
    // same refusal and publishes nothing. The backend refuses too.
    if (!status.fila_switch.ready) {
      showToast(t('printers.ams.switchNotReady'), 'warning');
      return;
    }
    setFeedDirectionRequest({ trayId, amsId, slotId, slotLabel: formatSlotLabel(amsId, slotId, isAmsHtUnit(amsId), false) });
  };

  // Plate references state
  const [plateReferences, setPlateReferences] = useState<{
    references: Array<{ index: number; label: string; timestamp: string; has_image: boolean; thumbnail_url: string }>;
    max_references: number;
  } | null>(null);
  const [editingRefLabel, setEditingRefLabel] = useState<{ index: number; label: string } | null>(null);

  // Fetch plate references
  const fetchPlateReferences = async () => {
    try {
      const data = await api.getPlateReferences(printer.id);
      setPlateReferences(data);
    } catch {
      // Ignore errors - references will show as empty
    }
  };

  // Toggle plate detection enabled/disabled
  const handleTogglePlateDetection = () => {
    plateDetectionMutation.mutate(!printer.plate_detection_enabled);
  };

  // Open plate detection management modal (for calibration/references)
  const handleOpenPlateManagement = async () => {
    setIsCheckingPlate(true);
    setPlateCheckResult(null);

    // The chamber light is the server's business: the plate check takes it
    // through the camera-light lease like every other capture — within the
    // farm's and this printer's setting, only when it is off, and it waits
    // for the printer to confirm it before the frame. This used to switch
    // the light from here, for this one consumer, whatever the settings said.
    try {
      const result = await api.checkPlateEmpty(printer.id, { includeDebugImage: true });
      setPlateCheckResult(result);
      fetchPlateReferences();
    } catch (error) {
      showToast(error instanceof Error ? error.message : t('printers.toast.failedToCheckPlate'), 'error');
    } finally {
      setIsCheckingPlate(false);
    }
  };

  const closePlateCheckModal = useCallback(() => {
    setPlateCheckResult(null);
  }, []);

  // Calibrate plate detection handler
  const handleCalibratePlate = async (label?: string) => {
    setIsCalibrating(true);
    try {
      const result = await api.calibratePlateDetection(printer.id, { label });
      if (result.success) {
        showToast(result.message || t('printers.toast.calibrationSaved'), 'success');
        // Refresh references and re-check
        fetchPlateReferences();
        const checkResult = await api.checkPlateEmpty(printer.id, { includeDebugImage: true });
        setPlateCheckResult(checkResult);
      } else {
        showToast(result.message || t('printers.toast.calibrationFailed'), 'error');
      }
    } catch (error) {
      showToast(error instanceof Error ? error.message : t('printers.toast.calibrationFailed'), 'error');
    } finally {
      setIsCalibrating(false);
    }
  };

  // Update reference label
  const handleUpdateRefLabel = async (index: number, label: string) => {
    try {
      await api.updatePlateReferenceLabel(printer.id, index, label);
      setEditingRefLabel(null);
      fetchPlateReferences();
    } catch (error) {
      showToast(error instanceof Error ? error.message : t('printers.toast.failedToUpdateLabel'), 'error');
    }
  };

  // Delete reference
  const handleDeleteRef = async (index: number) => {
    try {
      await api.deletePlateReference(printer.id, index);
      showToast(t('printers.toast.referenceDeleted'), 'success');
      fetchPlateReferences();
      // Re-check to update counts
      const checkResult = await api.checkPlateEmpty(printer.id, { includeDebugImage: true });
      setPlateCheckResult(checkResult);
    } catch (error) {
      showToast(error instanceof Error ? error.message : t('printers.toast.failedToDeleteReference'), 'error');
    }
  };

  // Save ROI settings
  const handleSaveRoi = async (roi: PlateDetectionROI, polygon: PlatePoint[] | null) => {
    setIsSavingRoi(true);
    try {
      await api.updatePrinter(printer.id, { plate_detection_roi: roi, plate_detection_polygon: polygon });
      showToast(t('printers.toast.detectionAreaSaved'), 'success');
      setEditingRoi(null);
      // Re-check to see new ROI in action
      const checkResult = await api.checkPlateEmpty(printer.id, { includeDebugImage: true });
      setPlateCheckResult(checkResult);
    } catch (error) {
      showToast(error instanceof Error ? error.message : t('printers.toast.failedToSaveDetectionArea'), 'error');
    } finally {
      setIsSavingRoi(false);
    }
  };

  // Watch ams_status_main to detect when RFID read completes
  // ams_status_main: 0=idle, 2=rfid_identifying
  const deferredClearRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!refreshingSlot) return;

    const amsStatus = status?.ams_status_main ?? 0;

    // Track when we see non-idle state (printer is working)
    if (amsStatus !== 0) {
      seenBusyStateRef.current = true;
      // Cancel any deferred clear since we're back to busy
      if (deferredClearRef.current) {
        clearTimeout(deferredClearRef.current);
        deferredClearRef.current = null;
      }
    }

    // When we've seen busy and now idle, clear (with min time check)
    if (seenBusyStateRef.current && amsStatus === 0) {
      if (minTimePassedRef.current) {
        // Min time passed - clear now
        if (refreshTimeoutRef.current) {
          clearTimeout(refreshTimeoutRef.current);
        }
        setRefreshingSlot(null);
      } else {
        // Schedule clear after min time (2 seconds from start)
        if (!deferredClearRef.current) {
          deferredClearRef.current = setTimeout(() => {
            if (refreshTimeoutRef.current) {
              clearTimeout(refreshTimeoutRef.current);
            }
            setRefreshingSlot(null);
          }, 2000);
        }
      }
    }

    return () => {
      if (deferredClearRef.current) {
        clearTimeout(deferredClearRef.current);
      }
    };
  }, [status?.ams_status_main, refreshingSlot]);

  // State for AMS slot menu
  // `place: 'rack'`: an external input's menu opened on the rack slot showing it, not in the External card.
  const [amsSlotMenu, setAmsSlotMenu] = useState<{ amsId: number; slotId: number; place?: 'rack' } | null>(null);

  if (shouldHide) {
    return null;
  }

  // Size-based styling helpers
  const getImageSize = () => {
    switch (cardSize) {
      case 1: return 'w-10 h-10';
      case 2: return 'w-12 h-12';
      case 3: return 'w-12 h-12';
      case 4: return 'w-14 h-14';
      default: return 'w-12 h-12';
    }
  };
  const getTitleSize = () => {
    switch (cardSize) {
      case 1: return 'text-base truncate';
      case 2: return 'text-lg';
      case 3: return 'text-xl';
      case 4: return 'text-2xl';
      default: return 'text-lg';
    }
  };
  const getSpacing = () => {
    switch (cardSize) {
      case 1: return 'mb-2';
      case 2: return 'mb-4';
      case 3: return 'mb-4';
      case 4: return 'mb-4';
      default: return 'mb-4';
    }
  };

  // A dropped file goes through the Schedule dialog into this printer's queue,
  // so a printer that is printing, paused or offline is no reason to refuse it
  // — the item only waits its turn (upstream #2849). What the drop performs is
  // an upload and a queue add, so those are the permissions it asks for; it
  // never touches printers:control, which it used to check.
  const canDrop = hasPermission('library:upload') && hasPermission('queue:create');
  // Wording only: whether the queued job would start at once or wait.
  const dropWouldQueue = !isPrinterCurrentlyDispatchable(status);

  const handleCardDragEnter = (e: React.DragEvent) => {
    e.preventDefault();
    dragCounterRef.current++;
    if (dragCounterRef.current === 1) setIsDraggingFile(true);
  };

  const handleCardDragOver = (e: React.DragEvent) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = canDrop ? 'copy' : 'none';
  };

  const handleCardDragLeave = (e: React.DragEvent) => {
    e.preventDefault();
    dragCounterRef.current--;
    if (dragCounterRef.current === 0) setIsDraggingFile(false);
  };

  const handleCardDrop = async (e: React.DragEvent) => {
    e.preventDefault();
    dragCounterRef.current = 0;
    setIsDraggingFile(false);

    if (!canDrop) return;

    // ⚠️ Every dropped file is answered for — the unwanted ones by name, right
    // here; the rest by going through the Schedule dialog one at a time.
    const { candidates, rejected } = partitionDroppedFiles(Array.from(e.dataTransfer.files));
    for (const { file: bad, rejection } of rejected) {
      showToast(t(dropRejectionKey(rejection), { filename: bad.name }), 'error');
    }
    if (candidates.length === 0) return;

    setIsDropUploading(true);
    try {
      // ⚠️ Every candidate, not just the first. Each goes through the same
      // deduplication as any upload, so re-dropping a file the library already
      // has reuses that row instead of making a second one.
      const queued: { id: number; name: string }[] = [];
      for (const candidate of candidates) {
        try {
          const result = await api.uploadLibraryFile(candidate, null);
          if (result.outcome !== 'created') {
            showToast(t('fileManager.dedupUsedExisting', { name: result.filename }), 'info');
          }
          if (!isPrintable(result)) {
            if (result.outcome === 'created') await api.deleteLibraryFile(result.id).catch(() => {});
            showToast(t('printers.dropNoGcodeInside', { filename: candidate.name }), 'error');
            continue;
          }
          // ⚠️ No recorded model means nothing can be verified — not the
          // target for the auto-queue, not the match against the printer this
          // was dropped on. Refused here, before the dialog, rather than
          // queued on a guess: the item would otherwise wait for a machine
          // nobody chose, or print on the wrong one.
          const slicedFor = (result.metadata as Record<string, unknown>)?.sliced_for_model as string | undefined;
          if (!slicedFor) {
            if (result.outcome === 'created') await api.deleteLibraryFile(result.id).catch(() => {});
            showToast(t('printers.dropNoSlicedForModel', { filename: candidate.name }), 'error');
            continue;
          }
          if (modelCompatibility(slicedFor, status?.effective_model || printer.model, modelMatrix?.models) === 'incompatible') {
            if (result.outcome === 'created') await api.deleteLibraryFile(result.id).catch(() => {});
            showToast(t('printers.incompatibleFile', { slicedFor, printerModel: mapModelCode(printer.model) }), 'error');
            continue;
          }
          queued.push({ id: result.id, name: result.filename });
        } catch (err) {
          // The server's own sentence when it answered (a 503 says what to do); the generic line otherwise.
          showToast(err instanceof ApiError ? err.message : t('common.uploadFailed'), 'error');
        }
      }
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      queryClient.invalidateQueries({ queryKey: ['library-stats'] });
      if (queued.length > 0) setDroppedForQueue(queued);
    } finally {
      setIsDropUploading(false);
    }
  };


  // Two answers to a full plate, side by side: print it again, or clear and
  // let the queue move on. One element for both sizes — the expanded card
  // hides it while the queue widget draws its green pair (see
  // shouldShowClearPlateButton), the compact card never has that pair.
  // ⚠️ The `mt-2` lives on the row rather than each button — on both it
  // doubles the gap.
  const plateClearButtons = showClearPlateButton ? (
    <>
      <PlateDefectsRow defects={plateDefects} className="mt-2" />
      <div className="mt-2 flex gap-2">
      {repeatAvailable && (
        <button
          type="button"
          onClick={() => plateDefects.answer(() => repeatPrintMutation.mutate())}
          disabled={repeatPrintMutation.isPending || !hasPermission('printers:clear_plate') || !plateDefects.repeatReady}
          className="flex-1 inline-flex items-center justify-center gap-2 px-3 py-1.5 rounded-lg bg-yellow-100 dark:bg-yellow-500/20 border border-yellow-300 dark:border-yellow-400/40 text-yellow-700 dark:text-yellow-400 hover:bg-yellow-500/30 transition-colors text-xs font-medium disabled:opacity-50"
          data-hint={
            !hasPermission('printers:clear_plate')
              ? t('printers.permission.noControl')
              : plateDefects.repeatWithoutOrder
                ? t('orderFiling.repeatWithoutOrder')
                : t('queue.repeatPrint')
          }
        >
          {repeatPrintMutation.isPending ? (
            <Loader2 className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] animate-spin" />
          ) : (
            <RotateCcw className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
          )}
          {plateDefects.repeatWithoutOrder ? t('orderFiling.repeatWithoutOrder') : t('queue.repeatPrint')}
        </button>
      )}
      <button
        type="button"
        onClick={() => plateDefects.answer(() => clearPlateMutation.mutate())}
        disabled={clearPlateMutation.isPending || !hasPermission('printers:clear_plate')}
        className="flex-1 inline-flex items-center justify-center gap-2 px-3 py-1.5 rounded-lg bg-yellow-100 dark:bg-yellow-500/20 border border-yellow-300 dark:border-yellow-400/40 text-yellow-700 dark:text-yellow-400 hover:bg-yellow-500/30 transition-colors text-xs font-medium disabled:opacity-50"
        data-hint={!hasPermission('printers:clear_plate') ? t('printers.permission.noControl') : t('printers.plateStatus.markCleared')}
      >
        {clearPlateMutation.isPending ? (
          <Loader2 className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] animate-spin" />
        ) : (
          <PlateClearedIcon className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
        )}
        {t('queue.clearPlateShort')}
      </button>
      </div>
    </>
  ) : null;

  // The drying popover's slot rows (upstream #3892): the slots the unit's dryer
  // heats (a rack AMS's dryer slots, every slot of an AMS 2 Pro or AMS HT),
  // each with the spool assigned to it and that spool's last drying. With
  // `assignable`, a row opens the same assign dialog as the slot on the card.
  const buildDryerTiles = (ams: AMSUnit, plan: DryingPlan | undefined, assignable: boolean): DryerTile[] => {
    const isHt = isAmsHtUnit(ams.id);
    const rack = isZmulti(ams.ams_type);
    const slots = isHt
      ? [ams.tray[0]?.id ?? 0]
      : rack
        ? (ams.dryer_slots ?? [])
        : [0, 1, 2, 3];
    // Inventory is offered as on the card's blank slots: not while the mode is
    // unknown, Spoolman is unreachable or its spools are still loading.
    const inventoryReady = !(inventoryModeUnknown || spoolmanUnreachable || (spoolmanEnabled && spoolmanLoading));
    return [...slots].sort((a, b) => a - b).map((slot) => {
      const slotTray = isHt ? ams.tray[0] : trayForSlot(ams.tray, slot);
      // Filament fed through the hotend's bypass inlet: the slot reports empty
      // and the filament is on the hotend's external input. The drying plan
      // dries it as this slot's spool, so the row shows it, and acts on the
      // input.
      const bypassTray = rack && getEmptySlotKind(slotTray) === 'physical' ? rackExternalForSlot(status?.vt_tray, slot) : undefined;
      const tray = bypassTray ?? slotTray;
      const assignAmsId = bypassTray ? EXTERNAL_AMS_ID : ams.id;
      const assignTrayId = bypassTray ? externalSlotIndex(bypassTray.id) : slot;
      const material = tray?.tray_type || null;
      // The slot's assigned spool, found as the card finds it.
      const spoolmanAssignment = spoolmanEnabled
        ? spoolmanSlotAssignments?.find(a => a.printer_id === printer.id && a.ams_id === assignAmsId && a.tray_id === assignTrayId)
        : undefined;
      const inventoryAssignment = spoolmanEnabled ? undefined : onGetAssignment?.(printer.id, assignAmsId, assignTrayId);
      const assigned = !!(spoolmanAssignment ?? inventoryAssignment);
      const spool = spoolmanEnabled
        ? (spoolmanAssignment ? spoolmanSpools?.find(s => s.id === spoolmanAssignment.spoolman_spool_id) : undefined)
        : inventoryAssignment?.spool ?? undefined;
      // A spool put in without feeding its filament: the printer reports the
      // slot blank, the inventory says which spool is there, and the drying
      // plan counts it.
      const notLoaded = !material && !!spool?.material;
      const colorName = material && tray?.tray_color ? getColorName(tray.tray_color, tray.tray_sub_brands, tray.tray_info_idx) : null;
      const spoolColorName = spool && !spool.color_name_is_synthesized ? spool.color_name ?? null : null;
      const planRow = plan?.trays.find(row => row.slot === slot);
      const label = spool && (material || notLoaded)
        ? [spool.material, spool.subtype, spoolColorName].filter(Boolean).join(' ')
        : [tray?.tray_sub_brands || planRow?.name || material, colorName].filter(Boolean).join(' ');
      const cloudInfo = tray?.tray_info_idx ? filamentInfo?.[tray.tray_info_idx] : null;
      const profile = material
        ? spool?.slicer_filament_name || cloudInfo?.name || tray?.tray_sub_brands || material
        : '';
      const location = bypassTray
        ? externalLabel(bypassTray.id)
        : isHt
          ? getAmsLabel(ams.id, ams.tray.length)
          : t('configureAmsSlot.slotLabel', { ams: getAmsLabel(ams.id, ams.tray.length), slot: slot + 1 });
      // Assign where the card's slot offers it: on a loaded slot only while no
      // spool is assigned and the spool has no RFID tag (whose tag decides
      // which spool it is); on a blank slot only while it holds no assigned
      // spool. Elsewhere the card offers Replace / Unassign, and the row
      // Unassign: as on the card, the built-in inventory leaves an AMS slot
      // with a read tag to that tag.
      const canEdit = assignable && inventoryReady && hasPermission('inventory:update');
      const canAssign = canEdit && (material ? !assigned && !isBambuLabSpool(tray) : !spool);
      const tagDecides = !!material && !spoolmanEnabled && !bypassTray && isBambuLabSpool(tray);
      const unassign = !canEdit || tagDecides || !spool
        ? undefined
        : spoolmanEnabled
          ? () => onUnassignSpoolmanSpool?.(spool.id)
          : () => onUnassignSpool?.(printer.id, assignAmsId, assignTrayId);
      return {
        slot,
        material: notLoaded ? spool!.material : material,
        colorHex: material ? tray?.tray_color || null : notLoaded ? spool!.rgba || null : null,
        colorName: notLoaded ? spoolColorName : colorName,
        label: label || material || '',
        emptyKind: material || notLoaded ? null : getEmptySlotKind(tray),
        notLoaded,
        bypass: !!bypassTray,
        lastDried: spool?.last_dried_at
          ? { at: spool.last_dried_at, temp: spool.last_dried_temp ?? null, hours: spool.last_dried_hours ?? null }
          : null,
        // The temperature this spool alone would get; undefined without a plan.
        planTemp: plan && plan.temp != null ? planRow?.temp ?? null : undefined,
        onAssign: canAssign
          ? () => setAssignSpoolModal({
              printerId: printer.id,
              amsId: assignAmsId,
              trayId: assignTrayId,
              trayInfo: material
                ? { type: material, material, profile, color: tray?.tray_color || '', location }
                : { type: '', profile: '', color: '', location },
            })
          : undefined,
        // The button goes with the assignment: focus moves to the popover, or it
        // would fall to the page behind it.
        onUnassign: unassign && (() => {
          dryingPopoverRef.current?.focus({ preventScroll: true });
          unassign();
        }),
        unassigning: unassigningSpool,
      };
    });
  };

  return (
    <Card
      id={`printer-${printer.id}`}
      data-live-status-printer-id={printer.id}
      // The click handler below only acts on modifier clicks — a plain click
      // is a no-op, so the card must not wear a link cursor.
      pointer={false}
      className={`relative scroll-mt-20 ${compact ? 'group' : ''}`}
      style={{
        ...buildCardScaleStyle(cardSize),
        contentVisibility: virtualized ? 'visible' : 'auto',
        containIntrinsicSize: virtualized ? undefined : CARD_INTRINSIC_HEIGHT[cardSize] ?? CARD_INTRINSIC_HEIGHT[2],
        ...(compactShadow ? ({ '--card-shadow': compactShadow } as React.CSSProperties) : {}),
      }}
      onDragEnter={handleCardDragEnter}
      onDragOver={handleCardDragOver}
      onDragLeave={handleCardDragLeave}
      onDrop={handleCardDrop}
      // Card-body modifier-click → enter selection. Plain click is left
      // alone so the buttons / hover cards inside the card aren't
      // hijacked. Buttons that bubble (no e.stopPropagation()) are still
      // safe because we only react to Ctrl/Cmd/Shift modifiers — ordinary
      // single clicks are no-op here.
      onClick={(e) => {
        if (!onSelect) return;
        if (e.ctrlKey || e.metaKey || e.shiftKey) {
          e.preventDefault();
          onSelect(printer.id, e);
        }
      }}
    >
      {/* The ticked ``SelectionBox`` in the header cluster (see below) is
          the "this printer is selected" indicator. The card root used to
          add ``ring-2 ring-bambu-green`` as well, but ``card-shadow`` was a
          plain class that overrode the ring's box-shadow, so it never
          painted — removed rather than resurrected: the tick already says
          it, and a green frame on a 300 px card would compete with the
          drop-zone overlay's border. */}

      {/* Drop zone overlay */}
      {(isDraggingFile || isDropUploading) && (
        <div
          className={`absolute inset-0 z-10 rounded-xl border-2 border-dashed flex items-center justify-center transition-colors ${
            isDropUploading
              ? 'bg-bambu-green/10 border-bambu-green/50'
              : canDrop
                ? 'bg-bambu-green/10 border-bambu-green'
                : 'bg-red-50 dark:bg-red-500/10 border-red-300 dark:border-red-500/50'
          }`}
        >
          <div className="text-center">
            {isDropUploading ? (
              <>
                <Loader2 className="w-8 h-8 mx-auto mb-2 text-bambu-green animate-spin" />
                <p className="text-sm font-medium text-bambu-green">{t('common.uploading', 'Uploading...')}</p>
              </>
            ) : canDrop ? (
              <>
                <PrinterIcon className="w-8 h-8 mx-auto mb-2 text-bambu-green" />
                <p className="text-sm font-medium text-bambu-green">
                  {dropWouldQueue ? t('printers.dropToQueue') : t('printers.dropToPrint')}
                </p>
              </>
            ) : (
              <>
                <X className="w-8 h-8 mx-auto mb-2 text-red-600 dark:text-red-400" />
                <p className="text-sm font-medium text-red-700 dark:text-red-400">
                  {!hasPermission('library:upload')
                    ? t('fileManager.noPermissionUpload')
                    : t('fileManager.noPermissionAddToQueue')}
                </p>
              </>
            )}
          </div>
        </div>
      )}
      <CardContent className={cardSize >= 3 ? 'p-4' : compact ? 'p-3' : ''}>
        {/* Header */}
        <div className={getSpacing()}>
          {/* Top row: Image, Name, Menu */}
          <div className="flex items-start justify-between gap-2">
            <div className={`flex items-center gap-3 min-w-0 flex-1 ${compactDim}`}>
              {compact ? (
                /* Size S: no thumbnail. Model and name share the first line;
                   the state, the pause chip, the recording badge, the plate
                   pill and any HMS text share the second. Tags and the SWAP
                   badge are deliberately absent at this size (owner's call,
                   2026-09-09) — the expanded card keeps both. A name with an
                   HMS error behind it is the way into the HMS dialog —
                   underlined in the severity colour, no extra badge on a
                   300 px card. */
                <div className="min-w-0 flex-1">
                  <div className="flex min-w-0 items-center gap-1">
                    <span className="shrink-0 text-sm leading-none text-bambu-gray">{printer.model || t('printers.unknownModel')}</span>
                    <span className="shrink-0 text-sm leading-none text-bambu-gray/50" aria-hidden="true">|</span>
                    <h3 className="min-w-0 truncate text-base font-semibold leading-none text-white">
                      {hmsErrors.length > 0 ? (
                        <button
                          type="button"
                          onClick={() => setShowHMSModal(true)}
                          data-hint={t('hmsErrors.openFromCard')}
                          className={`max-w-full truncate text-left underline decoration-2 underline-offset-[3px] transition-colors ${
                            hmsSevere ? 'decoration-status-error/70 hover:text-status-error' : 'decoration-status-warning/60 hover:text-status-warning'
                          }`}
                        >
                          {printer.name}
                        </button>
                      ) : (
                        printer.name
                      )}
                    </h3>
                  </div>
                  <div className="mt-1 flex min-w-0 flex-wrap items-center gap-1.5">
                    <span
                      className={`min-w-0 truncate text-xs ${
                        connectionUnknown
                          ? 'text-bambu-gray'
                          : !status?.connected
                            ? 'text-red-400'
                            : compactPaused
                              ? 'text-amber-400'
                              : queuePreheat
                                ? 'text-orange-400'
                                : 'text-bambu-gray'
                      }`}
                    >
                      {compactStatusWord}
                    </span>
                    <PauseChip
                      state={status?.state}
                      pauseReason={status?.pause_reason}
                      pauseReasonLabel={status?.pause_reason_label}
                      pauseStartedAt={status?.pause_started_at}
                      size="xs"
                    />
                    {status?.mqtt_recording && (
                      <button
                        type="button"
                        className="inline-flex items-center gap-1 text-[length:var(--pc-t10,10px)] font-semibold px-1.5 py-0.5 rounded bg-red-900/50 text-red-300 flex-shrink-0 hover:bg-red-900/70 transition-colors"
                        data-hint={t('printers.mqttRecording.tooltip')}
                        onClick={(e) => {
                          e.stopPropagation();
                          setShowMQTTDebug(true);
                        }}
                      >
                        <span className="w-1.5 h-1.5 rounded-full bg-red-400 animate-pulse" />
                        {t('printers.mqttRecording.badge', { size: formatFileSize(status.mqtt_recording_bytes ?? 0) })}
                      </button>
                    )}
                    {printer.is_active === false && (
                      <span className="inline-flex flex-shrink-0 items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[length:var(--pc-t10,10px)] font-medium text-amber-700 dark:bg-amber-500/20 dark:text-amber-400">
                        <Wrench className="w-[var(--pc-i25,0.625rem)] h-[var(--pc-i25,0.625rem)]" />
                        {t('printers.maintenance.pillLabel')}
                      </span>
                    )}
                    {status?.connected && plateStatusPill}
                    {plateChangerChip}
                    {compactHms && !hmsSevere && (
                      <span className="min-w-0 truncate text-xs text-amber-400" data-hint={compactHms.description}>
                        HMS {compactHms.code}
                        {compactHms.description ? ` · ${compactHms.description}` : ''}
                      </span>
                    )}
                  </div>
                  {compactHms && hmsSevere && (
                    <p className="mt-1 min-w-0 truncate text-xs text-red-300" data-hint={compactHms.description}>
                      HMS {compactHms.code}
                      {compactHms.description ? ` · ${compactHms.description}` : ''}
                    </p>
                  )}
                </div>
              ) : (
              <>
              {/* Printer Model Image */}
              <img
                src={getPrinterImage(printer.model)}
                alt={printer.model || t('common.printer')}
                className={`object-contain rounded-lg bg-bambu-dark flex-shrink-0 ${getImageSize()}`}
              />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2 flex-wrap">
                  <h3 className={`font-semibold text-white ${getTitleSize()}`}>{printer.name}</h3>
                  {/* Pause chip — visible whenever state === 'PAUSE'; renders the
                      classified reason + a live-ticking elapsed counter. Sits next
                      to the printer name in both compact (xs) and expanded (sm)
                      modes so the cause is immediately scannable across a grid. */}
                  <PauseChip
                    state={status?.state}
                    pauseReason={status?.pause_reason}
                    pauseReasonLabel={status?.pause_reason_label}
                    pauseStartedAt={status?.pause_started_at}
                    size="sm"
                  />
                  {/* MQTT recording chip.
                      ⚠️ The SIZE is the point of it, not decoration. Nothing caps
                      the file — recording runs until it is switched off — so this
                      number is the only thing between a recording somebody forgot
                      and a full disk. Shown in every view mode for the same reason. */}
                  {status?.mqtt_recording && (
                    <button
                      type="button"
                      className="inline-flex items-center gap-1 text-[length:var(--pc-t10,10px)] font-semibold px-1.5 py-0.5 rounded bg-red-900/50 text-red-300 flex-shrink-0 hover:bg-red-900/70 transition-colors"
                      data-hint={t('printers.mqttRecording.tooltip')}
                      onClick={(e) => {
                        // ⚠️ The badge is the fast way back into a running
                        // recording. Stopping it lives in the dialog, so hunting
                        // through the kebab to reach what is already announcing
                        // itself on the card would be a step too many.
                        e.stopPropagation();
                        setShowMQTTDebug(true);
                      }}
                    >
                      <span className="w-1.5 h-1.5 rounded-full bg-red-400 animate-pulse" />
                      {t('printers.mqttRecording.badge', { size: formatFileSize(status.mqtt_recording_bytes ?? 0) })}
                    </button>
                  )}
                </div>
                {/* Tags, on a line of their own.
                    ⚠️ Deliberately NOT inside the name row above: that row is
                    `items-center` and carries the pause chip, the recording
                    badge and the connection pip, and a wrapping strip of tags
                    added there pushes all three around as soon as a printer
                    wears more than one label. This `min-w-0 flex-1` column is
                    the wrap the chips need — the name row keeps its badges,
                    the tags get their own width. */}
                {printer.tags?.length > 0 && (
                  <div className="flex flex-wrap gap-1 mt-0.5">
                    {printer.tags.map((tag) => (
                      <PrinterTagChip key={tag.id} tag={tag} size="xs" />
                    ))}
                  </div>
                )}
                <p className="text-sm text-bambu-gray flex items-center gap-1.5 flex-wrap">
                  {printer.swap_mode_enabled && (
                    <span className="text-[length:var(--pc-t10,10px)] px-1 py-0.5 bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400 rounded inline-flex items-center gap-0.5" data-hint={t('printers.swapMode')}>
                      <ArrowLeftRight className="w-[var(--pc-i25,0.625rem)] h-[var(--pc-i25,0.625rem)]" />
                      SWAP
                    </span>
                  )}
                  {plateChangerChip}
                  {printer.model || t('printers.unknownModel')}
                  {viewMode === 'expanded' && (() => {
                    // Every nozzle, not [0]: a dual-nozzle machine showed only
                    // its left one. Index 0 = left/primary, 1 = right.
                    const nozzles = (status?.nozzles ?? []).filter((n) => n.nozzle_diameter);
                    if (nozzles.length === 0) return null;
                    const side = (i: number) => (nozzles.length > 1 ? (i === 0 ? 'L: ' : 'R: ') : '');
                    return (
                      <span
                        className="text-bambu-gray"
                        data-hint={nozzles.map((n, i) => `${side(i)}${n.nozzle_type || 'Nozzle'}`).join(' · ')}
                      >
                        • {nozzles.map((n) => n.nozzle_diameter).join('/')}mm
                      </span>
                    );
                  })()}
                  {viewMode === 'expanded' && maintenanceInfo && maintenanceInfo.total_print_hours > 0 && (
                    <span className="text-bambu-gray">
                      <Clock className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] inline-block mr-1" />
                      {Math.round(maintenanceInfo.total_print_hours)}h
                    </span>
                  )}
                </p>
              </div>
              </>
              )}
            </div>
            {/* Selection checkbox + menu button + dropdown — one
                ``relative flex`` wrapper so the dropdown's ``right-0``
                anchors to the menu button's right edge (checkbox and, on
                compact cards, the maximise button sit to its left). The
                popup's close X lives in the outer flex, to the RIGHT of
                the kebab, deliberately outside that wrapper — inside it
                the menu would unfurl from the X's corner instead.
                Checkbox is hidden when the parent doesn't pass
                ``onSelect`` (single-printer farms etc.). Native click on
                the checkbox preserves Shift/Ctrl/Meta modifiers, so
                range-select works from the checkbox the same as from the
                card body. */}
            <div
              className={
                compact
                  ? 'card-actions-reveal card-actions-pill absolute top-1.5 right-1.5 flex items-center gap-1 rounded-full px-1 py-0.5'
                  : 'flex items-center gap-1 flex-shrink-0'
              }
              data-locked={compact ? String(isSelected) : undefined}
            >
              <div className="relative flex items-center gap-1">
              {onSelect && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={(e) => {
                    e.stopPropagation();
                    onSelect(printer.id, e);
                  }}
                  aria-label={t('printers.bulk.selectHint')} data-hint={t('printers.bulk.selectHint')}
                  aria-pressed={isSelected}
                  className={compact ? '!p-1.5 !rounded-md' : undefined}
                >
                  {isSelected ? (
                    <SelectionBox checked={true} className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                  ) : (
                    <SelectionBox checked={false} className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                  )}
                </Button>
              )}
              {/* Maximise: only meaningful on compact (S) cards — clicking
                  pops up the same printer rendered as a regular M-card so
                  the operator can poke its controls without flipping the
                  whole grid out of compact view. Hidden on M/L/XL where
                  every action is already inline. */}
              {viewMode === 'compact' && onExpand && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={(e) => {
                    e.stopPropagation();
                    onExpand(printer.id);
                  }}
                  data-hint={t('printers.expandCardHint')}
                  aria-label={t('printers.expandCard')}
                  className="!p-1.5 !rounded-md"
                >
                  <Maximize2 className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                </Button>
              )}
              {/* The kebab. Rendered through the shared CardActionMenu: a portal
                  on document.body, position: fixed from the kebab's own box,
                  recomputed on scroll, flipped above when the bottom is close.
                  The hand-rolled `absolute` panel it replaces lived inside the
                  card and was cut off at the card's bottom edge — on the
                  Printers grid a fourteen-item menu is taller than the card. */}
              <CardActionMenu
                label={t('common.actions')}
                testId={`printer-menu-${printer.id}`}
                width="max-content"
                estimatedHeight={560}
                triggerClassName={`inline-flex items-center justify-center rounded-lg transition-colors focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-offset-bambu-dark bg-transparent hover:bg-bambu-dark-tertiary text-bambu-gray-light hover:text-white text-sm min-h-[44px] md:min-h-0 ${compact ? 'p-1.5 rounded-md' : 'px-3 py-1.5'}`}
                iconClassName="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]"
              >
                {(close) => (
                  <>
                    {/* Info & Maintenance */}
                    <CardActionMenuItem
                      onSelect={() => {
                        setShowPrinterInfo(true);
                        close();
                      }}
                    >
                      <Info className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                      {t('printers.printerInformation')}
                    </CardActionMenuItem>
                    {/* ⚠️ There is no separate "start recording" item here any more.
                        Two MQTT rows in one kebab were one thing wearing two
                        labels: starting a recording and reading it are the same
                        job, and the dialog below does both. The badge on the card
                        is the second way in, for a recording already running. */}
                    {/* Maintenance Mode toggle (#1476) — leverages backend is_active flag */}
                    <CardActionMenuItem
                      disabled={maintenanceMutation.isPending || !hasPermission('printers:update')}
                      title={!hasPermission('printers:update') ? t('printers.permission.noEdit') : undefined}
                      onSelect={() => {
                        close();
                        if (printer.is_active !== false) {
                          handleEnterMaintenance();
                        } else {
                          maintenanceMutation.mutate(true);
                        }
                      }}
                    >
                      <Wrench className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                      {printer.is_active !== false
                        ? t('printers.maintenance.menuEnter')
                        : t('printers.maintenance.menuExit')}
                    </CardActionMenuItem>
                    <CardActionMenuItem
                      onSelect={() => {
                        navigate(`/maintenance?printer=${printer.id}`);
                        close();
                      }}
                    >
                      <Wrench className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                      {t('printers.maintenanceHistory')}
                    </CardActionMenuItem>
                    {hasPermission('printers:delete') && (
                      <CardActionMenuItem
                        disabled={isPrintingOrPaused || archiveMutation.isPending}
                        title={isPrintingOrPaused ? t('printers.archive.blockedPrinting') : undefined}
                        onSelect={() => {
                          close();
                          setConfirmArchive(true);
                        }}
                      >
                        <Archive className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                        {t('printers.archive.action')}
                      </CardActionMenuItem>
                    )}
                    {/* N62: which limited groups reach this printer — the access page, on it. */}
                    {isAdmin && (
                      <CardActionMenuItem
                        onSelect={() => {
                          navigate(`/settings?tab=users&sub=printer-access&printer=${printer.id}`);
                          close();
                        }}
                      >
                        <UserCheck className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                        {t('settings.printerAccess.whoHasAccess')}
                      </CardActionMenuItem>
                    )}
                    <div className="mx-3 my-1 border-t border-bambu-dark-tertiary" />
                    {/* Calibration & Macros */}
                    <CardActionMenuItem
                      disabled={!hasPermission('printers:control') || !calibrationAvailable}
                      title={calibrationAvailable ? undefined : t('printers.calibration.requiresIdle')}
                      onSelect={() => {
                        setShowCalibration(true);
                        close();
                      }}
                    >
                      <Wrench className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                      {t('printers.calibration.menuItem')}
                    </CardActionMenuItem>
                    <CardActionMenuItem
                      disabled={!hasPermission('printers:options')}
                      onSelect={() => {
                        setPrinterSettingsOpen(true);
                        close();
                      }}
                    >
                      <Settings className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                      {t('printerSettings.menuItem')}
                    </CardActionMenuItem>
                    {useSlicerApi && (
                      <>
                        <CardActionMenuItem
                          disabled={!hasPermission('printers:update') || !calibrationAvailable}
                          title={calibrationAvailable ? undefined : t('printers.calibration.requiresIdle')}
                          onSelect={() => {
                            setFilamentCaliOpen(true);
                            close();
                          }}
                        >
                          <Droplet className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                          {t('filamentCali.menuItem')}
                        </CardActionMenuItem>
                        <CardActionMenuItem
                          disabled={!hasPermission('printers:update')}
                          onSelect={() => {
                            setCalibrationHistoryOpen(true);
                            close();
                          }}
                        >
                          <Droplet className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                          {t('filamentCali.history.menuItem')}
                        </CardActionMenuItem>
                      </>
                    )}
                    {hasMatchingMacros && (
                      <CardActionMenuItem
                        disabled={!hasPermission('printers:control')}
                        onSelect={() => {
                          setShowMacrosMenu(true);
                          close();
                        }}
                      >
                        <Play className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                        {t('printers.macros')}
                      </CardActionMenuItem>
                    )}
                    <div className="mx-3 my-1 border-t border-bambu-dark-tertiary" />
                    {/* Connection & Debug */}
                    <CardActionMenuItem
                      onSelect={() => {
                        connectMutation.mutate();
                        close();
                      }}
                    >
                      <RefreshCw className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                      {t('printers.reconnect')}
                    </CardActionMenuItem>
                    <CardActionMenuItem
                      onSelect={() => {
                        setShowMQTTDebug(true);
                        close();
                      }}
                    >
                      <Terminal className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                      {t('printers.mqttDebug')}
                    </CardActionMenuItem>
                    <CardActionMenuItem
                      onSelect={() => {
                        setShowDiagnostic(true);
                        close();
                      }}
                    >
                      <Stethoscope className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                      {t('diagnostic.runButton')}
                    </CardActionMenuItem>
                    <div className="mx-3 my-1 border-t border-bambu-dark-tertiary" />
                    {/* Edit & Delete */}
                    <CardActionMenuItem
                      disabled={!hasPermission('printers:update')}
                      title={!hasPermission('printers:update') ? t('printers.permission.noEdit') : undefined}
                      onSelect={() => {
                        setShowEditModal(true);
                        close();
                      }}
                    >
                      <Pencil className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                      {t('common.edit')}
                    </CardActionMenuItem>
                    <CardActionMenuItem
                      danger
                      disabled={!hasPermission('printers:delete')}
                      title={!hasPermission('printers:delete') ? t('printers.permission.noDelete') : undefined}
                      onSelect={() => {
                        setShowDeleteConfirm(true);
                        close();
                      }}
                    >
                      <Trash2 className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                      {t('common.delete')}
                    </CardActionMenuItem>
                  </>
                )}
              </CardActionMenu>
              </div>
              {/* Collapse: closes the expand popup. Rightmost, after the
                  kebab, and OUTSIDE the ``relative`` wrapper above so the
                  dropdown keeps anchoring to the kebab's corner rather than
                  to this button's. The popup's shell draws no header of its
                  own — a title bar above a card that already carries the
                  printer's name and its own button cluster was one name and
                  one X too many — so this is where the popup is closed from
                  (Esc still works through the modal stack). */}
              {viewMode === 'expanded' && onCollapse && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={(e) => {
                    e.stopPropagation();
                    onCollapse();
                  }}
                  data-hint={t('printers.collapseCardHint')}
                  aria-label={t('printers.collapseCard')}
                >
                  <X className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                </Button>
              )}
            </div>
          </div>

          {firmwareBatchItem && (
            <button
              type="button"
              className="mt-2 inline-flex items-center gap-1 rounded-full bg-status-warning/20 px-2 py-1 text-xs text-status-warning"
              onClick={(event) => {
                event.stopPropagation();
                navigate('/firmware');
              }}
            >
              <Download className="h-3 w-3 shrink-0" />
              {t('firmware.activeUpload', { status: firmwareBatchLabel(firmwareBatchItem, t) })}
            </button>
          )}
          {/* Badges row - only in expanded mode */}
          {viewMode === 'expanded' && (
            <div className="flex flex-wrap items-center gap-2 mt-2">
              {/* Connection status badge (or Maintenance pill when out of service).
                  Defensive: only swap when is_active is EXPLICITLY false. An
                  undefined / missing field defaults to "active" so the regular
                  pill renders — matches the backend default. */}
              {printer.is_active === false ? (
                <span
                  className="flex items-center gap-1.5 px-2 py-1 rounded-full text-xs bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400"
                  data-hint={t('printers.maintenance.subtitle')}
                >
                  <Wrench className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  {t('printers.maintenance.pillLabel')}
                </span>
              ) : (
                <span
                  data-testid="printer-connection-badge"
                  data-connection={connectionState}
                  className={`flex items-center gap-1.5 px-2 py-1 rounded-full text-xs ${
                    connectionState === 'connected'
                      ? 'bg-status-ok/20 text-status-ok'
                      : connectionState === 'offline'
                        ? 'bg-status-error/20 text-status-error'
                        : 'bg-bambu-dark-tertiary text-bambu-gray'
                  }`}
                >
                  {connectionState === 'connected' ? (
                    <Link className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  ) : connectionState === 'pending' ? (
                    <Loader2 className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] animate-spin" />
                  ) : (
                    <Unlink className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  )}
                  {connectionState === 'connected'
                    ? t('printers.connection.connected')
                    : connectionState === 'offline'
                      ? t('printers.connection.offline')
                      : connectionState === 'pending'
                        ? t('printers.connection.pending')
                        : t('printers.connection.unavailable')}
                </span>
              )}
              {/* Renders itself only when detection is on AND watching this
                  printer — a printer outside the monitored subset shows nothing
                  rather than a badge implying it is covered (#1546). */}
              <AiDetectionBadge printerId={printer.id} />
              {/* Run connection diagnostic — offered once the printer is known to be offline, NOT in maintenance */}
              {printer.is_active !== false && connectionState === 'offline' && (
                <button
                  onClick={() => setShowDiagnostic(true)}
                  className="flex items-center gap-1 px-2 py-1 rounded-full text-xs cursor-pointer bg-bambu-dark-tertiary text-bambu-gray hover:text-white transition-colors"
                  data-hint={t('diagnostic.runButton')}
                >
                  <Stethoscope className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  {t('diagnostic.runButton')}
                </button>
              )}
              {/* Network connection indicator */}
              {status?.connected && status?.wired_network && (
                <span
                  className="flex items-center gap-1 px-2 py-1 rounded-full text-xs bg-status-ok/20 text-status-ok"
                  data-hint={t('printers.connection.ethernet', 'Ethernet')}
                >
                  <Cable className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  {t('printers.connection.ethernet', 'Ethernet')}
                </span>
              )}
              {/* WiFi signal indicator */}
              {status?.connected && !status?.wired_network && wifiSignal != null && (
                <span
                  className={`flex items-center gap-1 px-2 py-1 rounded-full text-xs ${
                    wifiSignal >= -50
                      ? 'bg-status-ok/20 text-status-ok'
                      : wifiSignal >= -60
                      ? 'bg-status-ok/20 text-status-ok'
                      : wifiSignal >= -70
                      ? 'bg-status-warning/20 text-status-warning'
                      : wifiSignal >= -80
                      ? 'bg-orange-100 dark:bg-orange-500/20 text-orange-600'
                      : 'bg-status-error/20 text-status-error'
                  }`}
                  data-hint={`WiFi: ${wifiSignal} dBm - ${t(getWifiStrength(wifiSignal).labelKey)}`}
                >
                  <Signal className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  {wifiSignal}dBm
                </span>
              )}
              {/* HMS Status Indicator */}
              {status?.connected && (() => {
                const knownErrors = status.hms_errors ? filterKnownHMSErrors(status.hms_errors) : [];
                return (
                  <button
                    onClick={() => setShowHMSModal(true)}
                    className={`flex items-center gap-1 px-2 py-1 rounded-full text-xs cursor-pointer hover:opacity-80 transition-opacity ${
                      knownErrors.length > 0
                        ? knownErrors.some(e => e.severity <= 2)
                          ? 'bg-status-error/20 text-status-error'
                          : 'bg-status-warning/20 text-status-warning'
                        : 'bg-status-ok/20 text-status-ok'
                    }`}
                    data-hint={t('printers.clickToViewHmsErrors')}
                  >
                    <AlertTriangle className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                    {knownErrors.length > 0 ? knownErrors.length : 'OK'}
                  </button>
                );
              })()}
              {/* Firmware states in which the printer will not take work. Both
                  come from its own push, so this is visible on a LAN-only farm
                  with no cloud account — ``consistency_request`` in particular
                  is what an SD-card update can leave behind when one module
                  takes the new firmware and another does not. Without this the
                  printer simply stops accepting jobs and the card looked
                  perfectly ordinary. */}
              {status?.connected && (status.firmware_consistency_request || status.firmware_force_upgrade) && (
                <span
                  className="flex items-center gap-1 px-2 py-1 rounded-full text-xs bg-status-error/20 text-status-error"
                  data-hint={
                    status.firmware_consistency_request
                      ? t('printers.firmwareBlocked.consistency')
                      : t('printers.firmwareBlocked.forced')
                  }
                >
                  <AlertTriangle className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  {t('printers.firmwareBlocked.badge')}
                </span>
              )}
              {/* SD card indicator — shown only when the printer is online and a
                  print cannot be sent to it because of its card. Heartbeat flap from upstream's #899/#0D7C0D40
                  series can't happen here because our permissive sdcard parser
                  reads the top-level field only (it doesn't derive from
                  home_flag bits 8-9, which is what flipped on heartbeats). */}
              {/* ⚠️ The dispatcher's own verdict, not "has internal storage":
                  a machine that prints from internal storage has nothing to
                  fix, and one that merely HAS such storage may still refuse a
                  print without a card – the person learned it only from the
                  refusal. Nothing reported yet is no verdict and no badge. */}
              {status?.connected && status.storage_capability?.print_target === null && (
                <button
                  onClick={() => setShowPrinterInfo(true)}
                  className="flex items-center gap-1 px-2 py-1 rounded-full text-xs bg-status-warning/20 text-status-warning cursor-pointer hover:opacity-80 transition-opacity"
                  data-hint={
                    status.storage_capability.reason === 'card_unusable'
                      ? t('printers.sdCardUnusable')
                      : t('printers.sdCardMissing')
                  }
                >
                  <HardDrive className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  {status.storage_capability.reason === 'card_unusable' ? t('printers.sdFault') : t('printers.noSd')}
                </button>
              )}
              {/* Enclosure door badge — rendered only for printers with a
                  confirmed door-open sensor exposed via MQTT (X1 family only).
                  Open = yellow warning (firmware may pause the print), closed
                  = green OK. See utils/printer.ts::hasDoorSensor for the
                  whitelist + rationale; keep it in sync with the backend
                  counterpart in utils/printer_models.py. */}
              {status?.connected && hasDoorSensor(printer.model) && (
                <span
                  className={`flex items-center px-2 py-1 rounded-full text-xs ${
                    status.door_open
                      ? 'bg-status-warning/20 text-status-warning'
                      : 'bg-status-ok/20 text-status-ok'
                  }`}
                  data-hint={status.door_open ? t('printers.door.open') : t('printers.door.closed')}
                >
                  {status.door_open ? <DoorOpen className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" /> : <DoorClosed className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />}
                </span>
              )}
              {/* Maintenance Status Indicator */}
              {maintenanceInfo && (
                <button
                  onClick={() => navigate('/maintenance')}
                  className={`flex items-center gap-1 px-2 py-1 rounded-full text-xs cursor-pointer hover:opacity-80 transition-opacity ${
                    maintenanceInfo.due_count > 0
                      ? 'bg-status-error/20 text-status-error'
                      : maintenanceInfo.warning_count > 0
                      ? 'bg-status-warning/20 text-status-warning'
                      : 'bg-status-ok/20 text-status-ok'
                  }`}
                  data-hint={
                    maintenanceInfo.due_count > 0 && maintenanceInfo.warning_count > 0
                      ? t('printers.maintenanceDueAndWarningTooltip', {
                          due: maintenanceInfo.due_count,
                          warning: maintenanceInfo.warning_count,
                        })
                      : maintenanceInfo.due_count > 0
                      ? t('printers.maintenanceDueTooltip', { count: maintenanceInfo.due_count })
                      : maintenanceInfo.warning_count > 0
                      ? t('printers.maintenanceWarningTooltip', { count: maintenanceInfo.warning_count })
                      : t('printers.maintenanceUpToDate')
                  }
                >
                  <Wrench className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  {maintenanceInfo.due_count > 0 || maintenanceInfo.warning_count > 0
                    ? maintenanceInfo.due_count + maintenanceInfo.warning_count
                    : 'OK'}
                </button>
              )}
              {/* Queue Count Badge */}
              {queueCount > 0 && (
                <button
                  onClick={() => navigate('/queue')}
                  className="flex items-center gap-1 px-2 py-1 rounded-full text-xs bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-400 hover:opacity-80 transition-opacity"
                  data-hint={t('printers.queue.inQueue', { count: queueCount })}
                >
                  <Layers className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  {queueCount}
                </button>
              )}
              {/* Firmware Version Badge */}
              {checkPrinterFirmware && firmwareInfo?.current_version && firmwareInfo?.latest_version ? (
                <button
                  onClick={() => setShowFirmwareModal(true)}
                  className={`flex items-center gap-1 px-2 py-1 rounded-full text-xs hover:opacity-80 transition-opacity ${
                    firmwareInfo.update_available
                      ? 'bg-orange-100 dark:bg-orange-500/20 text-orange-700 dark:text-orange-400'
                      : 'bg-status-ok/20 text-status-ok'
                  }`}
                  data-hint={
                    firmwareInfo.update_available
                      ? t('printers.firmwareUpdateAvailable', { current: firmwareInfo.current_version, latest: firmwareInfo.latest_version })
                      : t('printers.firmwareUpToDate', { version: firmwareInfo.current_version })
                  }
                >
                  {firmwareInfo.update_available ? <Download className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" /> : <CheckCircle className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />}
                  {firmwareInfo.current_version}
                </button>
              ) : status?.firmware_version ? (
                <span className="flex items-center gap-1 px-2 py-1 rounded-full text-xs bg-bambu-dark-tertiary/50 text-bambu-gray">
                  {status.firmware_version}
                </span>
              ) : null}
            </div>
          )}
        </div>

        {/* Delete Confirmation */}
        {showDeleteConfirm && (
          <Modal
            onClose={() => {
              setShowDeleteConfirm(false);
              setDeleteArchives(true);
            }}
            hideClose
            ariaLabel={t('printers.confirm.deleteTitle')}
            size="md"
          >
            <div className="p-4">
              <div className="flex items-start gap-3 mb-4">
                <div className="p-2 rounded-full bg-red-100 dark:bg-red-500/20">
                  <AlertTriangle className="w-[var(--pc-i5,1.25rem)] h-[var(--pc-i5,1.25rem)] text-red-600 dark:text-red-400" />
                </div>
                <div>
                  <h3 className="text-lg font-semibold text-white">{t('printers.confirm.deleteTitle')}</h3>
                  <p className="text-sm text-bambu-gray mt-1">
                    {t('printers.confirm.deleteMessage', { name: printer.name })}
                  </p>
                </div>
              </div>

              <div className="bg-bambu-dark rounded-lg p-3 mb-4">
                <label className="flex items-start gap-3 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={deleteArchives}
                    onChange={(e) => setDeleteArchives(e.target.checked)}
                    className="accent-bambu-green mt-0.5 w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] rounded border-bambu-gray bg-bambu-dark-secondary text-bambu-green focus:ring-bambu-green focus:ring-offset-0"
                  />
                  <div>
                    <span className="text-sm text-white">{t('printers.deleteArchives')}</span>
                    <p className="text-xs text-bambu-gray mt-0.5">
                      {deleteArchives
                        ? t('printers.confirm.deleteArchivesNote')
                        : t('printers.confirm.keepArchivesNote')}
                    </p>
                  </div>
                </label>
              </div>

              <div className="flex justify-end gap-2">
                <Button
                  variant="secondary"
                  onClick={() => {
                    setShowDeleteConfirm(false);
                    setDeleteArchives(true);
                  }}
                >
                  {t('common.cancel')}
                </Button>
                <Button
                  variant="danger"
                  onClick={() => {
                    deleteMutation.mutate({ deleteArchives });
                    setShowDeleteConfirm(false);
                    setDeleteArchives(true);
                  }}
                >
                  {t('common.delete')}
                </Button>
              </div>
            </div>
          </Modal>
        )}

        {/* Status — see the equivalent defensive `=== false` check on the
            header pill above for why this is not `!printer.is_active`. */}
        {printer.is_active === false ? (
          // Maintenance mode (#1476) — replaces the cover/progress container so
          // the card keeps the same height. Renders for both compact and
          // expanded view modes so the printer stays visible but plainly
          // out-of-service.
          <>
            {viewMode === 'compact' ? (
              // Size S says it in the header's status row (the amber pill);
              // nothing replaces the body.
              null
            ) : (
              <>
                <div className="flex items-center gap-2 mb-2">
                  <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">
                    {t('printers.maintenance.statusHeader')}
                  </span>
                  <div className="flex-1 h-[2px] bg-bambu-dark-tertiary" />
                </div>
                <div className="p-3 bg-amber-50 dark:bg-amber-500/10 border border-amber-300 dark:border-amber-500/30 rounded-[10px] flex items-center gap-3">
                  <Wrench className="w-6 h-6 text-amber-600 dark:text-amber-400 shrink-0" />
                  <div className="flex-1 min-w-0">
                    <p className="text-sm text-amber-700 dark:text-amber-400 font-medium">
                      {t('printers.maintenance.title')}
                    </p>
                    <p className="text-xs text-bambu-gray mt-0.5">
                      {t('printers.maintenance.subtitle')}
                    </p>
                  </div>
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={maintenanceMutation.isPending || !hasPermission('printers:update')}
                    onClick={() => maintenanceMutation.mutate(true)}
                    data-hint={!hasPermission('printers:update') ? t('printers.permission.noEdit') : undefined}
                  >
                    {t('printers.maintenance.exitButton')}
                  </Button>
                </div>
              </>
            )}
          </>
        ) : status?.connected && (
          <>
            {/* Compact: one body block per state — the job and its progress
                while printing, the last print and the plate buttons after it,
                the queue's head under either. The metrics line keeps the same
                formatters as the expanded card so the two sizes read alike. */}
            {viewMode === 'compact' ? (
              <div className={compactDim}>
                {(status.state === 'RUNNING' || status.state === 'PAUSE') ? (
                  <>
                    {compactJobName && (
                      <p className="mt-2 min-w-0 truncate text-sm text-bambu-gray-light" data-hint={compactJobName}>{compactJobName}</p>
                    )}
                    <div className="mt-1 flex items-center gap-2">
                      <div className="flex-1 bg-bambu-dark-tertiary rounded-full h-1.5">
                        <div
                          className={`${status.state === 'PAUSE' ? 'bg-status-warning' : 'bg-bambu-green'} h-1.5 rounded-full transition-all`}
                          style={{ width: `${status.progress || 0}%` }}
                        />
                      </div>
                      <span className="flex-shrink-0 text-xs text-white">{Math.round(status.progress || 0)}%</span>
                    </div>
                    <div className="mt-1 flex min-h-[14px] items-center gap-2 overflow-hidden text-[length:var(--pc-t11,11px)] leading-none text-bambu-gray">
                      {status.remaining_time != null && status.remaining_time > 0 && (
                        <>
                          <span className="flex shrink-0 items-center gap-1">
                            <Clock className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                            {formatDuration(status.remaining_time * 60)}
                          </span>
                          <span className="shrink-0 font-medium text-bambu-green" data-hint={t('printers.estimatedCompletion')}>
                            ETA {formatETA(status.remaining_time, timeFormat, t)}
                          </span>
                        </>
                      )}
                      {status.layer_num != null && status.total_layers != null && status.total_layers > 0 && (
                        <span className="flex min-w-0 items-center gap-1 truncate">
                          <Layers className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] shrink-0" />
                          {status.layer_num}/{status.total_layers}
                        </span>
                      )}
                    </div>
                    {/* The next slicer pause, on a line of its own: the metrics
                        line above is one clipped row and has no room for it. */}
                    <NextPauseLine
                      nextPause={status.next_pause}
                      className="mt-1 text-[length:var(--pc-t11,11px)]"
                    />
                    {/* Filament so far — the same line the expanded card shows
                        under the file name; it polls only while printing. */}
                    <UsageProjection printerId={printer.id} printing archiveId={status.current_archive_id} />
                  </>
                ) : (
                  <>
                    {queuePreheat && (() => {
                      const timedOut = preheatTimedOutText(queuePreheat, t);
                      return (
                        <div data-testid="compact-preheat">
                          <div className="mt-2 flex items-center gap-2">
                            <div className="flex-1 bg-bambu-dark-tertiary rounded-full h-1.5">
                              <div
                                className="bg-orange-400 h-1.5 rounded-full transition-all"
                                style={{ width: `${preheatProgress(queuePreheat, status.temperatures, soakSecondsLeft)}%` }}
                              />
                            </div>
                            {soakSecondsLeft != null && (
                              <span className="flex-shrink-0 text-xs text-white">
                                {t('printers.queuePreheat.soakLeft', { time: formatCountdown(soakSecondsLeft) })}
                              </span>
                            )}
                          </div>
                          <div className="mt-1 flex min-h-[14px] items-center gap-2 overflow-hidden text-[length:var(--pc-t11,11px)] leading-none text-bambu-gray">
                            {timedOut ? (
                              <span className="min-w-0 truncate text-amber-400" data-hint={timedOut}>{timedOut}</span>
                            ) : (
                              <PreheatTemperatures preheat={queuePreheat} temperatures={status.temperatures} />
                            )}
                            <PreheatStartNowButton preheat={queuePreheat} className="ml-auto" />
                          </div>
                        </div>
                      );
                    })()}
                    {(status.state === 'FINISH' || status.state === 'FAILED') && lastPrint && !queuePreheat && (() => {
                      const finishedAt = lastPrint.completed_at ? parseUTCDate(lastPrint.completed_at) : null;
                      const name = lastPrint.print_name || lastPrint.filename;
                      return (
                        <div className="mt-2 flex min-w-0 items-baseline gap-1.5">
                          <span className="min-w-0 truncate text-sm text-bambu-gray-light" data-hint={name}>{name}</span>
                          {finishedAt && (
                            <span className="shrink-0 text-[length:var(--pc-t11,11px)] text-bambu-gray">{formatTimeOnly(finishedAt, timeFormat)}</span>
                          )}
                        </div>
                      );
                    })()}
                    {plateClearButtons}
                    {refillPlatesButton}
                  </>
                )}
                {queueStrip}
              </div>
            ) : (
              /* Expanded: Full status section */
              <>
                {/* Current Print or Idle Placeholder */}
                <div className="mb-4 p-3 bg-bambu-dark rounded-lg relative">
                  {/* Skip Objects button - top right corner, always visible.
                      A running print always has at least one object, so a count of
                      0 means "not loaded yet" (a restart mid-print), not "nothing to
                      skip" — and support is unknown then too. Disabling on 0 killed
                      the only control that opens the modal, whose fetch is what
                      rebuilds the list (upstream cfecfa36). Exactly one object is
                      the real nothing-to-skip case. */}
                  {(() => {
                    const objectCount = status.printable_objects_count ?? 0;
                    const printing = status.state === 'RUNNING' || status.state === 'PAUSE';
                    const canSkipObjects =
                      printing
                      && hasPermission('printers:control')
                      && (objectCount === 0 || (objectCount >= 2 && (status.skip_objects_supported ?? false)));
                    return (
                  <button
                    onClick={() => setShowSkipObjectsModal(true)}
                    disabled={!canSkipObjects}
                    className={`absolute top-2 right-2 p-1.5 rounded transition-colors z-10 ${
                      canSkipObjects
                        ? 'text-bambu-gray hover:text-white hover:bg-white/10'
                        : 'text-bambu-gray/30 cursor-not-allowed'
                    }`}
                    data-hint={
                      !hasPermission('printers:control')
                        ? t('printers.permission.noControl')
                        : !printing
                          ? t('printers.skipObjects.onlyWhilePrinting')
                          : objectCount === 1
                            ? t('printers.skipObjects.requiresMultiple')
                            : t('printers.skipObjects.tooltip')
                    }
                  >
                    <SkipObjectsIcon className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                    {/* Badge showing skipped count */}
                    {objectsData && objectsData.skipped_count > 0 && (
                      <span className="absolute -top-1 -right-1 min-w-[16px] h-4 px-1 flex items-center justify-center text-[length:var(--pc-t10,10px)] font-bold bg-red-500 text-white rounded-full">
                        {objectsData.skipped_count}
                      </span>
                    )}
                  </button>
                    );
                  })()}
                  <div className="flex gap-3">
                    {/* Cover Image, with the printer's queue state under it */}
                    <div className="flex w-20 flex-shrink-0 flex-col items-center gap-1.5">
                      <CoverImage
                        url={(status.state === 'RUNNING' || status.state === 'PAUSE') ? status.cover_url : null}
                        printName={(status.state === 'RUNNING' || status.state === 'PAUSE') ? (formatPrintName(status.subtask_name || status.current_print, status.gcode_file, t, activePlateLabel) || undefined) : undefined}
                        paused={status.state === 'PAUSE'}
                      />
                      <QueueStateBadge printerId={printer.id} />
                    </div>
                    {/* Print Info */}
                    <div className="flex-1 min-w-0">
                      {status.current_print && (status.state === 'RUNNING' || status.state === 'PAUSE') ? (
                        <>
                          <div className="mb-1 flex items-center gap-2">
                            <p className="text-sm text-bambu-gray">{getStatusDisplay(status.state, status.stg_cur_name, t)}</p>
                            {plateStatusPill}
                          </div>
                          <p className="text-white text-sm mb-2 truncate">
                            {formatPrintName(status.subtask_name || status.current_print, status.gcode_file, t, activePlateLabel)}
                          </p>
                          <div className="flex items-center justify-between text-sm">
                            <div className="flex-1 bg-bambu-dark-tertiary rounded-full h-2 mr-3">
                              <div
                                className={`${status.state === 'PAUSE' ? 'bg-status-warning' : 'bg-bambu-green'} h-2 rounded-full transition-all`}
                                style={{ width: `${status.progress || 0}%` }}
                              />
                            </div>
                            <span className="text-white">{Math.round(status.progress || 0)}%</span>
                          </div>
                          <div className="flex items-center gap-3 mt-2 text-xs text-bambu-gray">
                            {status.remaining_time != null && status.remaining_time > 0 && (
                              <>
                                <span className="flex items-center gap-1">
                                  <Clock className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                  {formatDuration(status.remaining_time * 60)}
                                </span>
                                <span className="text-bambu-green font-medium" data-hint={t('printers.estimatedCompletion')}>
                                  ETA {formatETA(status.remaining_time, timeFormat, t)}
                                </span>
                              </>
                            )}
                            {status.layer_num != null && status.total_layers != null && status.total_layers > 0 && (
                              <span className="flex items-center gap-1">
                                <Layers className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                {status.layer_num}/{status.total_layers}
                              </span>
                            )}
                            {currentPrintUser && (
                              <span className="flex items-center gap-1" data-hint={t('printers.startedBy', { user: currentPrintUser })}>
                                <User className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                {currentPrintUser}
                              </span>
                            )}
                          </div>
                          <NextPauseLine nextPause={status.next_pause} className="mt-1 text-xs" />
                          <UsageProjection
                            printerId={printer.id}
                            printing={status.state === 'RUNNING' || status.state === 'PAUSE'}
                            archiveId={status.current_archive_id}
                          />
                        </>
                      ) : queuePreheat ? (
                        <div data-testid="card-preheat">
                          <p className="text-sm text-bambu-gray mb-1">{t('printers.sort.status')}</p>
                          <div className="mb-2 flex items-center gap-2">
                            <p className="text-orange-400 text-sm">{preheatStageLabel(queuePreheat, t)}</p>
                            {plateStatusPill}
                          </div>
                          <div className="flex items-center justify-between text-sm">
                            <div className="flex-1 bg-bambu-dark-tertiary rounded-full h-2 mr-3">
                              <div
                                className="bg-orange-400 h-2 rounded-full transition-all"
                                style={{ width: `${preheatProgress(queuePreheat, status.temperatures, soakSecondsLeft)}%` }}
                              />
                            </div>
                            <span className="text-white text-xs" data-testid="preheat-soak-left">
                              {soakSecondsLeft != null ? t('printers.queuePreheat.soakLeft', { time: formatCountdown(soakSecondsLeft) }) : ''}
                            </span>
                          </div>
                          <div className="mt-2 flex min-h-[16px] items-center gap-2 text-xs text-bambu-gray">
                            {preheatTimedOutText(queuePreheat, t) ? (
                              <span className="min-w-0 truncate text-amber-400" data-hint={preheatTimedOutText(queuePreheat, t) ?? undefined}>
                                {preheatTimedOutText(queuePreheat, t)}
                              </span>
                            ) : (
                              <PreheatTemperatures preheat={queuePreheat} temperatures={status.temperatures} />
                            )}
                            <PreheatStartNowButton preheat={queuePreheat} className="ml-auto" />
                          </div>
                        </div>
                      ) : (
                        <>
                          <p className="text-sm text-bambu-gray mb-1">{t('printers.sort.status')}</p>
                          <div className="mb-2 flex items-center gap-2">
                            <p className="text-white text-sm">
                              {getStatusDisplay(status.state, status.stg_cur_name, t)}
                            </p>
                            {plateStatusPill}
                          </div>
                          <div className="flex items-center justify-between text-sm">
                            <div className="flex-1 bg-bambu-dark-tertiary rounded-full h-2 mr-3">
                              <div className="bg-bambu-dark-tertiary h-2 rounded-full" />
                            </div>
                            <span className="text-bambu-gray">-</span>
                          </div>
                          {lastPrint ? (
                            <p className="text-xs text-bambu-gray mt-2 truncate" data-hint={lastPrint.print_name || lastPrint.filename}>
                              {t('printers.lastPrint', { name: lastPrint.print_name || lastPrint.filename })}
                              {lastPrint.completed_at && (
                                <span className="ml-1 text-bambu-gray/60">
                                  • {formatDateOnly(lastPrint.completed_at, { month: 'short', day: 'numeric' }, dateFormat)}
                                </span>
                              )}
                            </p>
                          ) : (
                            <p className="text-xs text-bambu-gray mt-2">{t('printers.readyToPrint')}</p>
                          )}
                        </>
                      )}
                    </div>
                  </div>
                </div>

                {/* Queue Widget - always visible when there are pending items */}
                <PrinterQueueWidget printerId={printer.id} printerModel={status.effective_model || printer.model} printerState={status.state} awaitingPlateClear={status.awaiting_plate_clear} repeatAvailable={repeatAvailable} requirePlateClear={printer.require_plate_clear}
                  acceptsAutoQueue={!!printerQueue?.auto_distribute_eligible && !printerQueue.is_paused &&
                    printerQueue.status !== 'paused' && printerQueue.status !== 'error'} />
                {/* Jobs held for a failed last print — AutoQueue work too, which has no row here. */}
                <PreviousFailureHold queue={printerQueue} />
              </>
            )}

            {/* Temperatures */}
            {status.temperatures && viewMode === 'expanded' && (() => {
              // Use actual heater states from MQTT stream
              const nozzleHeating = status.temperatures.nozzle_heating || status.temperatures.nozzle_2_heating || false;
              const bedHeating = status.temperatures.bed_heating || false;
              const chamberHeating = status.temperatures.chamber_heating || false;
              const isDualNozzle = printer.nozzle_count === 2 || status.temperatures.nozzle_2 !== undefined;
              // active_extruder: 0=right, 1=left
              const activeNozzle = status.active_extruder === 1 ? 'L' : 'R';
              // Extended nozzle data from nozzle_rack (H2 series: wear, serial, max_temp, etc.)
              // nozzle_rack id 0 = extruder 0 = RIGHT, id 1 = extruder 1 = LEFT
              const leftNozzleSlot = status.nozzle_rack?.find(s => s.id === 1);
              const rightNozzleSlot = status.nozzle_rack?.find(s => s.id === 0);
              // Single-nozzle models (H2D, H2C): use the primary nozzle (id 0)
              const singleNozzleSlot = rightNozzleSlot || leftNozzleSlot;
              // A direct rack (H3C, P3C): the toolhead's hotend is the entry with id 0;
              // its PrintTool is addr + 1. No hotend on the toolhead -> Studio's hint.
              const toolheadPrintTool = status.direct_rack ? rightNozzleSlot?.print_tool ?? null : null;
              const toolheadEmpty = !!status.direct_rack && status.ext_has_nozzle?.[0] === false;
              const nozzleLabel = toolheadPrintTool != null
                ? t('printers.rackAms.toolheadLabel', { tool: toolheadPrintTool })
                : t('printers.temperatures.nozzle');

              return (
                <div className="flex items-stretch gap-1.5 flex-wrap">
                  {/* Nozzle temp - combined for dual nozzle */}
                  <div className="text-center px-2 py-1.5 bg-bambu-dark rounded-lg flex-1 flex flex-col justify-center items-center">
                    <HeaterThermometer className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] mb-0.5" color="text-orange-400" isHeating={nozzleHeating} />
                    {toolheadEmpty ? (
                      <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray">{t('printers.rackAms.noHotend')}</p>
                    ) : status.temperatures.nozzle_2 !== undefined ? (
                      <>
                        <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray">L / R</p>
                        <p className="text-[length:var(--pc-t11,11px)] text-white">
                          {Math.round(status.temperatures.nozzle || 0)}° / {Math.round(status.temperatures.nozzle_2 || 0)}°
                        </p>
                      </>
                    ) : singleNozzleSlot ? (
                      <NozzleSlotHoverCard slot={singleNozzleSlot} index={0} activeStatus filamentName={singleNozzleSlot.filament_id ? filamentInfo?.[singleNozzleSlot.filament_id]?.name : undefined}>
                        <div className="cursor-default">
                          <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray">{nozzleLabel}</p>
                          <p className="text-[length:var(--pc-t11,11px)] text-white">
                            {Math.round(status.temperatures.nozzle || 0)}°C
                          </p>
                        </div>
                      </NozzleSlotHoverCard>
                    ) : (
                      <>
                        <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray">{t('printers.temperatures.nozzle')}</p>
                        <p className="text-[length:var(--pc-t11,11px)] text-white">
                          {Math.round(status.temperatures.nozzle || 0)}°C
                        </p>
                      </>
                    )}
                  </div>
                  <div className="text-center px-2 py-1.5 bg-bambu-dark rounded-lg flex-1 flex flex-col justify-center items-center">
                    <HeaterThermometer className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] mb-0.5" color="text-blue-400" isHeating={bedHeating} />
                    <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray">{t('printers.temperatures.bed')}</p>
                    <p className="text-[length:var(--pc-t11,11px)] text-white">
                      {Math.round(status.temperatures.bed || 0)}°C
                    </p>
                  </div>
                  {status.temperatures.chamber !== undefined && (
                    <div className="text-center px-2 py-1.5 bg-bambu-dark rounded-lg flex-1 flex flex-col justify-center items-center">
                      <HeaterThermometer className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] mb-0.5" color="text-green-400" isHeating={chamberHeating} />
                      <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray">{t('printers.temperatures.chamber')}</p>
                      <p className="text-[length:var(--pc-t11,11px)] text-white">
                        {Math.round(status.temperatures.chamber || 0)}°C
                      </p>
                    </div>
                  )}
                  {status.panda_breath && (
                    <PandaBreathTile
                      printerId={printer.id}
                      panda={status.panda_breath}
                      canControl={hasPermission('printers:control')}
                    />
                  )}
                  {/* Setpoints — the readout above is the display, this is the
                      control surface, the same division BambuStudio makes. */}
                  {hasPermission('printers:control') && (
                    <button
                      type="button"
                      onClick={() => setShowTemperatureModal(true)}
                      className="px-2 py-1.5 bg-bambu-dark rounded-lg flex flex-col justify-center items-center text-bambu-gray hover:text-white transition-colors"
                      data-hint={t('printers.temperatureControl.title')}
                      aria-label={t('printers.temperatureControl.title')}
                    >
                      <Thermometer className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)]" />
                    </button>
                  )}
                  {/* Motion — head, bed gap and extruder. Separate from the
                      temperature dialog because they answer different questions
                      about the same machine, the same split Studio makes. */}
                  {hasPermission('printers:control') && (
                    <button
                      type="button"
                      onClick={() => setShowMotionModal(true)}
                      className="px-2 py-1.5 bg-bambu-dark rounded-lg flex flex-col justify-center items-center text-bambu-gray hover:text-white transition-colors"
                      data-hint={t('printers.motion.title')}
                      aria-label={t('printers.motion.title')}
                    >
                      <Move className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)]" />
                    </button>
                  )}
                  {/* Heater history — opens the nozzle/bed/chamber temperature chart */}
                  <button
                    type="button"
                    onClick={() => setHeaterHistoryOpen(true)}
                    className="px-2 py-1.5 bg-bambu-dark rounded-lg flex flex-col justify-center items-center text-bambu-gray hover:text-white transition-colors"
                    data-hint={t('printers.heaterHistory.title')}
                    aria-label={t('printers.heaterHistory.title')}
                  >
                    <LineChart className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)]" />
                  </button>
                  {/* Active nozzle indicator for dual-nozzle printers */}
                  {isDualNozzle && (
                    <DualNozzleHoverCard
                      leftSlot={leftNozzleSlot}
                      rightSlot={rightNozzleSlot}
                      activeNozzle={activeNozzle}
                      filamentInfo={filamentInfo}
                    >
                      <div className="text-center px-3 py-1.5 bg-bambu-dark rounded-lg h-full flex flex-col justify-center items-center cursor-default" data-hint={t('printers.activeNozzle', { nozzle: activeNozzle === 'L' ? t('common.left') : t('common.right') })}>
                        <NozzleIcon className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] mb-0.5 text-amber-600 dark:text-amber-400" />
                        <div className="flex items-center gap-2">
                          <span className={`text-[length:var(--pc-t11,11px)] font-bold ${activeNozzle === 'L' ? 'text-amber-400' : 'text-gray-500'}`}>
                            L{leftNozzleSlot?.nozzle_diameter ? ` ${leftNozzleSlot.nozzle_diameter}` : ''}
                          </span>
                          <span className="text-[length:var(--pc-t9,9px)] text-bambu-gray/40">·</span>
                          <span className={`text-[length:var(--pc-t11,11px)] font-bold ${activeNozzle === 'R' ? 'text-amber-400' : 'text-gray-500'}`}>
                            R{rightNozzleSlot?.nozzle_diameter ? ` ${rightNozzleSlot.nozzle_diameter}` : ''}
                          </span>
                        </div>
                        <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray">{t('printers.temperatures.nozzle')}</p>
                      </div>
                    </DualNozzleHoverCard>
                  )}
                  {/* H2C nozzle rack (tool-changer dock) - only show when rack nozzles exist (IDs >= 2);
                      a direct rack (H3C, P3C) - its rack_size PrintTools, by dock */}
                  {status.direct_rack && (status.rack_size ?? 0) > 0 ? (
                    <NozzleRackCard slots={status.nozzle_rack ?? []} filamentInfo={filamentInfo} cardSize={cardSize} directRackSize={status.rack_size ?? 0} />
                  ) : status.nozzle_rack && status.nozzle_rack.some(s => s.id >= 2) && (
                    <NozzleRackCard slots={status.nozzle_rack} filamentInfo={filamentInfo} cardSize={cardSize} />
                  )}
                </div>
              );
            })()}

            {viewMode === 'expanded' && plateClearButtons}
            {viewMode === 'expanded' && refillPlatesButton}

            {/* Controls - Fans + Print Buttons */}
            {viewMode === 'expanded' && (() => {
              // Determine print state for control buttons
              const isRunning = status.state === 'RUNNING';
              const isPaused = status.state === 'PAUSE';
              const isPrinting = isRunning || isPaused;
              const isControlBusy = stopPrintMutation.isPending || pausePrintMutation.isPending || resumePrintMutation.isPending;

              // Every fan the printer reports, from one list. The backend
              // supplies it for both protocols — a machine with no airduct has
              // parts 1/2/3 synthesised from the flat status fields, the way
              // BambuStudio's converse_to_duct does — so there is no longer a
              // second set of hardcoded tiles beside this, and no model table
              // deciding whether a chamber fan exists. The printer reporting one
              // is what says it exists.
              const airductFans = status.airduct_fans ?? [];
              const fanName = (f: AirductFan) =>
                f.label_key
                  ? t(`printers.fans.${f.label_key}`, f.label ?? '')
                  : (f.label ??
                    (f.part_id === 1
                      ? t('printers.fans.partCooling')
                      : f.part_id === 3
                        ? t('printers.fans.exhaust')
                        : t('printers.fans.auxiliary')));
              // Part cooling first, then left before right — the badges read in
              // the order the fans sit in the machine rather than in part-id
              // order, which is mirrored between the P2S and the X2D.
              const orderedFans = [...airductFans].sort((a, b) => {
                if ((a.part_id === 1) !== (b.part_id === 1)) return a.part_id === 1 ? -1 : 1;
                const side = (f: AirductFan) => (/left/i.test(f.label ?? '') ? 0 : /right/i.test(f.label ?? '') ? 1 : 2);
                return side(a) - side(b) || a.part_id - b.part_id;
              });

              return (
                <div className="mt-3">
                  {/* Section Header */}
                  <div className="flex items-center gap-2 mb-2">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">
                      {t('printers.controls')}
                    </span>
                    <div className="flex-1 h-px bg-bambu-dark-tertiary/30" />
                  </div>

                  <div className="flex flex-wrap items-start justify-between gap-x-2 gap-y-2">
                    {/* Left: Fan Status - always visible, dynamic coloring */}
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 min-w-0">
                      {orderedFans.map((f) => (
                        <FanBadge
                          key={f.part_id}
                          fan={f}
                          label={fanName(f)}
                          open={showFanMenu === `${printer.id}-${f.part_id}`}
                          onToggle={() =>
                            setShowFanMenu(
                              showFanMenu === `${printer.id}-${f.part_id}` ? null : `${printer.id}-${f.part_id}`,
                            )
                          }
                          onPick={(pct) => {
                            setShowFanMenu(null);
                            // BambuStudio warns before a mid-print fan change and
                            // offers "Change Anyway". Asked once per printer per
                            // browser session, like the not-homed prompt; the
                            // server refuses without the acknowledgement either
                            // way, so skipping the dialog cannot skip the guard.
                            const warned = (() => {
                              try {
                                return sessionStorage.getItem(`bamdude.fanSpeed.warned.${printer.id}`) === '1';
                              } catch {
                                return false;
                              }
                            })();
                            if (isPrinting && !warned) {
                              setShowFanPrintingModal({ partId: f.part_id, percent: pct });
                              return;
                            }
                            fanSpeedMutation.mutate({ partId: f.part_id, percent: pct, confirm: isPrinting });
                          }}
                          canControl={hasPermission('printers:control')}
                        />
                      ))}

                      {/* The air duct as a whole: mode, filtration, every fan.
                          Shown only where the printer reports modes — on the
                          old protocol there is no mode to choose, and the
                          badges above are already the whole story. */}
                      {(status.airduct_modes?.length ?? 0) > 0 && (
                        <button
                          onClick={() => setShowAirductModal(true)}
                          className="flex items-center gap-1 px-1.5 py-1 rounded bg-bambu-dark hover:bg-bambu-dark-tertiary transition-colors"
                          aria-label={t('printers.airduct.title')} data-hint={t('printers.airduct.title')}
                        >
                          <SlidersHorizontal className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] text-bambu-gray" />
                        </button>
                      )}

                      {/* Separator */}
                      <div className="w-px h-5 bg-bambu-gray/30" />

                      {/* Print Speed */}
                      {(() => {
                        const speedLabels: Record<number, string> = { 1: '50%', 2: '100%', 3: '124%', 4: '166%' };
                        const speedPct = speedLabels[status.speed_level] || '100%';
                        return (
                          <div className="relative">
                            <button
                              onClick={() => setShowSpeedMenu(showSpeedMenu === printer.id ? null : printer.id)}
                              disabled={!isPrinting || !hasPermission('printers:control')}
                              className={`flex items-center gap-1 px-1.5 py-1 rounded transition-colors ${
                                isPrinting
                                  ? 'bg-amber-500/10 hover:bg-amber-500/20'
                                  : 'bg-bambu-dark cursor-not-allowed'
                              }`}
                              data-hint={isPrinting ? t('printers.speed.title') : undefined}
                            >
                              <Gauge className={`w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] ${
                                isPrinting ? 'text-amber-400' : 'text-bambu-gray/50'
                              }`} />
                              <span className={`text-[length:var(--pc-t10,10px)] ${
                                isPrinting ? 'text-amber-400' : 'text-bambu-gray/50'
                              }`}>
                                {speedPct}
                              </span>
                            </button>
                            {showSpeedMenu === printer.id && (
                              <>
                                {/* not-a-modal: menu */}
                                <div className="fixed inset-0 z-40" onClick={() => setShowSpeedMenu(null)} />
                                <div className="absolute bottom-full left-0 mb-1 z-50 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-lg py-1 min-w-[130px]">
                                  {([
                                    { mode: 1, label: t('printers.speed.silent') },
                                    { mode: 2, label: t('printers.speed.standard') },
                                    { mode: 3, label: t('printers.speed.sport') },
                                    { mode: 4, label: t('printers.speed.ludicrous') },
                                  ] as const).map(({ mode, label }) => (
                                    <button
                                      key={mode}
                                      onClick={() => {
                                        printSpeedMutation.mutate(mode);
                                        setShowSpeedMenu(null);
                                      }}
                                      className={`w-full text-left px-3 py-1.5 text-xs transition-colors ${
                                        status.speed_level === mode
                                          ? 'text-bambu-green bg-bambu-green/10'
                                          : 'text-white hover:bg-bambu-dark-tertiary'
                                      }`}
                                    >
                                      {label}
                                    </button>
                                  ))}
                                </div>
                              </>
                            )}
                          </div>
                        );
                      })()}

                      {/* Separator */}
                      <div className="w-px h-5 bg-bambu-gray/30" />

                      {/* Bed Jog (Z-axis) — compact badge, popover holds the actual controls.
                          The same rules as the motion window's Z row (MotionModal):
                          - Homed is the printer's own flag (axis_at_home.z; absent reads
                            as homed). Not homed → a modal offering Auto Home or Cancel.
                            Since #2579 there is no "Move anyway" — it drove the move with
                            the soft endstops disabled. ⚠️ Stricter than Studio, which sends
                            the jog first and advises recentering afterwards: Studio is a
                            window in front of the machine, this page may be a phone in
                            another room.
                          - Steps are 1 and 10 mm, Studio's two: on printers that take
                            `xyz_ctrl` the command carries a direction and a coarse/fine flag
                            (cutoff 10) and no distance, so a larger step would move 10.
                          - The arrows wait for the previous jog (or Auto Home) to answer. */}
                      {(() => {
                        const canControl = hasPermission('printers:control');
                        const disabled = isPrinting || !canControl;
                        const jogBusy = bedJogMutation.isPending || homeAxesMutation.isPending;
                        // Wording only: on an i3 bed-slinger (A1 / A1 Mini / A2L)
                        // Z carries the toolhead, so the card says "Z" /
                        // "toolhead" as BambuStudio does. ⚠️ The sign is never
                        // flipped here — "up" sends BS's arrow value (negative)
                        // on every model and the backend applies the i3 flip.
                        const zMovesToolhead = status?.is_bed_slinger === true;
                        const requestJog = (direction: 1 | -1) => {
                          if (status?.axis_at_home?.z === false) {
                            setShowBedJogMenu(null);
                            setShowNotHomedModal(true);
                            return;
                          }
                          bedJogMutation.mutate({ distance: direction * bedJogStep });
                        };
                        return (
                          <div className="relative">
                            <button
                              onClick={() => setShowBedJogMenu(showBedJogMenu === printer.id ? null : printer.id)}
                              disabled={disabled}
                              className={`flex items-center gap-1 px-1.5 py-1 rounded transition-colors ${
                                disabled
                                  ? 'bg-bambu-dark cursor-not-allowed'
                                  : 'bg-indigo-500/10 hover:bg-indigo-500/20'
                              }`}
                              data-hint={!canControl ? t('printers.permission.noControl') : isPrinting ? t('printers.bedJog.disabledWhilePrinting') : t(zMovesToolhead ? 'printers.bedJog.titleToolhead' : 'printers.bedJog.title')}
                            >
                              <MoveVertical className={`w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] ${disabled ? 'text-bambu-gray/50' : 'text-indigo-400'}`} />
                              <span className={`text-[length:var(--pc-t10,10px)] ${disabled ? 'text-bambu-gray/50' : 'text-indigo-400'}`}>
                                {t(zMovesToolhead ? 'printers.bedJog.z' : 'printers.bedJog.bed')}
                              </span>
                              <span className={`text-[length:var(--pc-t10,10px)] tabular-nums opacity-70 ${disabled ? 'text-bambu-gray/50' : 'text-indigo-400'}`}>
                                {bedJogStep}mm
                              </span>
                            </button>
                            {showBedJogMenu === printer.id && (
                              <>
                                {/* not-a-modal: menu */}
                                <div className="fixed inset-0 z-40" onClick={() => setShowBedJogMenu(null)} />
                                <div className="absolute bottom-full left-0 mb-1 z-50 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-lg p-2 min-w-[140px]">
                                  <div className="flex items-center justify-between gap-1 mb-2">
                                    <button
                                      onClick={() => requestJog(-1)}
                                      disabled={jogBusy}
                                      className="flex-1 flex items-center justify-center py-1.5 rounded bg-indigo-500/15 hover:bg-indigo-500/30 text-indigo-300 disabled:opacity-40 disabled:cursor-wait"
                                      aria-label={t(zMovesToolhead ? 'printers.bedJog.upToolhead' : 'printers.bedJog.up')}
                                    >
                                      <ArrowUp className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                                    </button>
                                    <button
                                      onClick={() => requestJog(1)}
                                      disabled={jogBusy}
                                      className="flex-1 flex items-center justify-center py-1.5 rounded bg-indigo-500/15 hover:bg-indigo-500/30 text-indigo-300 disabled:opacity-40 disabled:cursor-wait"
                                      aria-label={t(zMovesToolhead ? 'printers.bedJog.downToolhead' : 'printers.bedJog.down')}
                                    >
                                      <ArrowDown className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                                    </button>
                                  </div>
                                  <div className="text-[length:var(--pc-t9,9px)] uppercase tracking-wider text-bambu-gray/70 px-1 mb-1">
                                    {t('printers.bedJog.step')}
                                  </div>
                                  <div className="flex gap-1">
                                    {[1, 10].map((step) => (
                                      <button
                                        key={step}
                                        onClick={() => setBedJogStep(step)}
                                        className={`flex-1 px-1 py-1 rounded text-[length:var(--pc-t10,10px)] transition-colors ${
                                          bedJogStep === step
                                            ? 'bg-bambu-green/20 text-bambu-green'
                                            : 'bg-bambu-dark text-bambu-gray hover:bg-bambu-dark-tertiary'
                                        }`}
                                      >
                                        {step}
                                      </button>
                                    ))}
                                  </div>
                                  {/* Residual-risk notice (#2579). We re-enable the
                                      soft endstops before every jog, but Bambu's
                                      firmware has been observed running a move past
                                      the limit anyway, and it reports no axis
                                      position, so the move can't be clamped here
                                      either. */}
                                  <div className="mt-2 flex items-start gap-1 border-t border-bambu-dark-tertiary pt-2">
                                    <AlertTriangle className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] text-amber-400 flex-shrink-0 mt-px" />
                                    <span className="text-[length:var(--pc-t9,9px)] leading-snug text-bambu-gray">
                                      {t('printers.bedJog.limitWarning')}
                                    </span>
                                  </div>
                                </div>
                              </>
                            )}
                          </div>
                        );
                      })()}

                    </div>

                    {/* Right: Print Control Buttons */}
                    <div className="flex items-center gap-2 flex-shrink-0 max-[550px]:self-start">
                      {/* Stop button */}
                      <button
                        onClick={() => setShowStopConfirm(true)}
                        disabled={!isPrinting || isControlBusy || !hasPermission('printers:control')}
                        className={`
                          flex items-center justify-center gap-1 px-3 py-1.5 rounded-lg text-xs font-medium
                          transition-colors
                          ${isPrinting && hasPermission('printers:control')
                            ? 'bg-red-100 dark:bg-red-500/20 text-red-700 dark:text-red-400 hover:bg-red-500/30'
                            : 'bg-bambu-dark text-bambu-gray/50 cursor-not-allowed'
                          }
                        `}
                        data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : t('printers.stop')}
                      >
                        <Square className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                        {t('printers.stop')}
                      </button>

                      {/* Pause/Resume button */}
                      <button
                        onClick={() => isPaused ? setShowResumeConfirm(true) : setShowPauseConfirm(true)}
                        disabled={!isPrinting || isControlBusy || !hasPermission('printers:control')}
                        className={`
                          flex items-center justify-center gap-1 px-3 py-1.5 rounded-lg text-xs font-medium
                          transition-colors
                          ${isPrinting && hasPermission('printers:control')
                            ? isPaused
                              ? 'bg-bambu-green/20 text-bambu-green hover:bg-bambu-green/30'
                              : 'bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 hover:bg-yellow-500/30'
                            : 'bg-bambu-dark text-bambu-gray/50 cursor-not-allowed'
                          }
                        `}
                        data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : (isPaused ? t('printers.resume') : t('printers.pause'))}
                      >
                        {isPaused ? <Play className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" /> : <Pause className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />}
                        {isPaused ? t('printers.resume') : t('printers.pause')}
                      </button>
                    </div>
                  </div>
                </div>
              );
            })()}

            {/* AMS Units - 2-Column Grid Layout */}
            {(amsData?.length > 0 || status.vt_tray.length > 0) && viewMode === 'expanded' && (() => {
              // Separate regular AMS from AMS-HT by the unit id (128-135), not by
              // how many trays a unit listed: a regular AMS that listed one tray
              // was drawn in the HT column, and one that listed none vanished.
              const regularAms = amsData.filter(ams => !isAmsHtUnit(ams.id));
              const htAms = amsData.filter(ams => isAmsHtUnit(ams.id));
              // How this printer numbers its trays (utils/trayIds): a rack AMS
              // (AMS 3H / 3P) and a direct rack's PrintTool inputs.
              const trayLayout = trayLayoutOf(status);
              // A direct rack: each tray's load / unload / RFID verdict — Bambu Studio's
              // per-tray rule, the same answer the backend refuses by (services/direct_rack_actions).
              const rackActions = new Map((status?.rack_slot_actions ?? []).map(a => [a.tray, a] as const));
              // What an Unload all takes now, or why nothing (the same verdict the route refuses by).
              const rackUnloadAll = status?.rack_unload_all ?? null;
              // ⚠️ The external spool can only be hidden while some AMS remains
              // to fill the row. On an A1 mini or a bare P1P it IS the whole
              // filament section, so the toggle is not offered there — and a
              // preference stored before an AMS was unplugged cannot blank the
              // row either, because both read through this same flag.
              const canHideExternalSpool = amsData.length > 0 && status.vt_tray.length > 0;
              const showExternalSpool = !(canHideExternalSpool && externalSpoolHidden);
              const isDualNozzle = printer.nozzle_count === 2 || status?.temperatures?.nozzle_2 !== undefined;

              // One external input's tile: in the External card, and on a rack AMS slot that is
              // physically empty while its hotend's external input holds a spool – Bambu Studio
              // shows it there (upstream #3927). Either way every action is the input's.
              const renderExternalTile = (
                extTray: PrinterStatus['vt_tray'][number],
                onRackSlot?: { slotNumber: number; inDryZone: boolean },
              ) => {
                              const extTrayId = extTray.id ?? 254;
                              // The slot menu of this tile: the External card's, or the rack slot's.
                              const extMenuPlace = onRackSlot ? 'rack' as const : undefined;
                              const extMenuOpen = amsSlotMenu?.amsId === 255 && amsSlotMenu?.slotId === externalSlotIndex(extTrayId)
                                && amsSlotMenu?.place === extMenuPlace;
                              // A direct rack's input: its commands follow the tray's verdict.
                              const extRackAction = rackActions.get(extTrayId);
                              // On dual-nozzle (H2C/H2D), tray_now=254 means "external spool"
                              // generically - use active_extruder to determine L vs R:
                              // extruder 1=left → Ext-L (id=254), extruder 0=right → Ext-R (id=255)
                              const isExtActive = isDualNozzle && effectiveTrayNow === 254
                                ? (extTrayId === 254 && status.active_extruder === 1) ||
                                  (extTrayId === 255 && status.active_extruder === 0)
                                : effectiveTrayNow === extTrayId;
                              // The stored index: 0 / 1, a direct rack's 247-253 -> 2-8 (utils/trayIds)
                              const slotTrayId = externalSlotIndex(extTrayId);
                              // A person's name of the input (#3874) replaces its default label.
                              const extName = externalInputName(externalInputs, extTrayId);
                              const extLabel = extName ?? (trayLayout.directRack
                                ? externalLabel(extTrayId)
                                : isDualNozzle
                                  ? (extTrayId === 254 ? t('printers.extL') : t('printers.extR'))
                                  : '');
                              // "Open <name>": the input's own page (a dryer, a feeder) in a new tab.
                              const extLink = externalInputLink(externalInputs, extTrayId);
                              const extOpenLink = extLink
                                ? { href: extLink, label: t('printers.externalInputSettings.open', { name: extLabel || t('printers.external') }) }
                                : undefined;
                              const extCloudInfo = extTray.tray_info_idx ? filamentInfo?.[extTray.tray_info_idx] : null;

                              const extTrayTag = (extTray.tray_uuid || extTray.tag_uid || getFallbackSpoolTag(printer.serial_number, 255, slotTrayId))?.toUpperCase();
                              const extLinkedSpool = extTrayTag ? linkedSpools?.[extTrayTag] : undefined;
                              const extSpoolmanFill = getSpoolmanFillLevel(extLinkedSpool);
                              // Slot-assigned-only spool for the External Spool slot (upstream PR #1241).
                              // External feed AMS id is 255 (firmware convention).
                              const extSlotAssignmentForFill = spoolmanEnabled && !spoolmanLoading
                                ? spoolmanSlotAssignments?.find((a) => a.printer_id === printer.id && a.ams_id === 255 && a.tray_id === slotTrayId)
                                : undefined;
                              const extSlotSpoolForFill = extSlotAssignmentForFill
                                ? spoolmanSpools?.find((s) => s.id === extSlotAssignmentForFill.spoolman_spool_id)
                                : undefined;
                              const extSlotSpoolFill = (extSlotSpoolForFill && (extSlotSpoolForFill.label_weight ?? 0) > 0)
                                ? Math.round(Math.max(0, (extSlotSpoolForFill.label_weight ?? 0) - extSlotSpoolForFill.weight_used) / (extSlotSpoolForFill.label_weight ?? 1) * 100)
                                : null;
                              const extInventoryAssignment = onGetAssignment?.(printer.id, 255, slotTrayId);
                              const extInventoryFill = (() => {
                                const sp = extInventoryAssignment?.spool;
                                if (sp && sp.label_weight > 0 && sp.weight_used != null) {
                                  return Math.round(Math.max(0, sp.label_weight - sp.weight_used) / sp.label_weight * 100);
                                }
                                return null;
                              })();
                              const extHasFillLevel = extTray.tray_type && extTray.remain >= 0;
                              // The assigned spool's own figure, 0 % included (no #676 override).
                              const extEffectiveFill = extSpoolmanFill ?? extSlotSpoolFill ?? extInventoryFill ?? (extHasFillLevel ? extTray.remain : null);
                              const extFillSource = (extSpoolmanFill !== null || extSlotSpoolFill !== null) ? 'spoolman' as const
                                : extInventoryFill !== null ? 'inventory' as const
                                : extHasFillLevel ? 'ams' as const
                                : undefined;

                              const extFilamentData = {
                                vendor: (isBambuLabSpool(extTray) ? 'Bambu Lab' : 'Generic') as 'Bambu Lab' | 'Generic',
                                profile: (extSlotSpoolForFill ? [extSlotSpoolForFill.brand, extSlotSpoolForFill.slicer_filament_name?.split('@')[0].trim() || extSlotSpoolForFill.material].filter(Boolean).join(' ').trim() : null)
                                  || extInventoryAssignment?.spool?.slicer_filament_name
                                  || extCloudInfo?.name
                                  || extTray.tray_sub_brands
                                  || extTray.tray_type
                                  || 'Unknown',
                                colorName: resolveMultiColorName(extTray.cols) ?? getColorName(extTray.tray_color || '', extTray.tray_sub_brands, extTray.tray_info_idx),
                                colorHex: extTray.tray_color || null,
                                kFactor: formatKValue(extTray.k),
                                fillLevel: extEffectiveFill,
                                trayUuid: extTray.tray_uuid || null,
                                tagUid: extTray.tag_uid || null,
                                fillSource: extFillSource,
                              };

                              const isEmpty = !extTray.tray_type;
                              const blankSpool = isEmpty
                                ? blankSlotSpool(255, slotTrayId, extLabel || t('printers.external'), false)
                                : {};
                              const extSlotContent = (
                                <div className={`relative bg-bambu-dark-tertiary rounded p-1 text-center ${isEmpty ? 'opacity-50' : ''} ${isExtActive ? 'ring-2 ring-bambu-green ring-offset-1 ring-offset-bambu-dark' : onRackSlot?.inDryZone ? 'ring-1 ring-amber-500/60' : ''}`}>
                                  {/* On a rack slot: the spool is fed through the hotend's external input (Studio's mark). */}
                                  {onRackSlot && (
                                    <span
                                      data-testid="rack-slot-external-marker"
                                      data-hint={t('printers.rackSlotExternal', { label: extLabel })}
                                      className="absolute top-0.5 left-0.5 px-1 py-px text-[length:var(--pc-t8,8px)] font-bold text-white bg-sky-600 rounded leading-none"
                                    >
                                      {t('printers.external')}
                                    </span>
                                  )}
                                  {/* Filament color circle with 1-based slot number centered inside */}
                                  <FilamentSlotCircle
                                    trayColor={extTray.tray_color}
                                    trayColors={extTray.cols}
                                    ctype={extTray.ctype}
                                    trayType={extTray.tray_type}
                                    isEmpty={isEmpty}
                                    slotNumber={onRackSlot ? onRackSlot.slotNumber : trayLayout.directRack ? externalPrintTool(extTrayId) : isDualNozzle ? (extTrayId === 254 ? 'L' : 'R') : slotTrayId + 1}
                                    pendingColor={blankSpool.assigned?.colorHex}
                                  />
                                  <div className={`text-[length:var(--pc-t9,9px)] font-bold truncate ${isEmpty ? 'text-white/40' : 'text-white'}`}>
                                    {extTray.tray_type || '-'}
                                  </div>
                                  <KValueLine k={isEmpty ? null : extTray.k} reserve={anySlotHasKValue} />
                                  <div className="mt-1 h-1.5 bg-black/30 rounded-full overflow-hidden">
                                    {extEffectiveFill !== null && extEffectiveFill >= 0 && !isEmpty && (
                                      <div
                                        className="h-full rounded-full transition-all"
                                        style={{
                                          width: `${extEffectiveFill}%`,
                                          backgroundColor: getFillBarColor(extEffectiveFill),
                                        }}
                                      />
                                    )}
                                  </div>
                                </div>
                              );

                              return (
                                <div key={onRackSlot ? `rack-${extTrayId}` : extTrayId} className="relative group" data-testid={onRackSlot ? 'rack-slot-external' : undefined}>
                                  {/* Slot-options menu (#891 — Load/Unload from the printer card).
                                   * For external spools the global tray_id IS extTrayId (254=Ext-L
                                   * single-extruder/H2D-left, 255=Ext-R H2D-right) — different from
                                   * the inline AMS slots where the tray_id is computed from the
                                   * unit's numbering (utils/trayIds). Hidden while RUNNING, mirroring the
                                   * AMS-slot popover gating above. */}
                                  {status?.state !== 'RUNNING' && (
                                    <button
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        setAmsSlotMenu(extMenuOpen ? null : { amsId: 255, slotId: slotTrayId, place: extMenuPlace });
                                      }}
                                      className="absolute -top-1 -right-1 w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-full flex items-center justify-center can-hover:opacity-0 group-hover:opacity-100 focus-visible:opacity-100 transition-opacity z-10 hover:bg-bambu-dark-tertiary"
                                      aria-label={t('printers.slotOptions')} data-hint={t('printers.slotOptions')}
                                    >
                                      <MoreVertical className="w-[var(--pc-i25,0.625rem)] h-[var(--pc-i25,0.625rem)] text-bambu-gray" />
                                    </button>
                                  )}
                                  {status?.state !== 'RUNNING' && extMenuOpen && (
                                    <div className="absolute top-full left-0 mt-1 z-50 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl py-1 min-w-[140px]">
                                      <button
                                        className={`w-full px-3 py-1.5 text-left text-xs flex items-center gap-2 ${
                                          hasPermission('printers:control')
                                            ? 'text-white hover:bg-bambu-dark-tertiary'
                                            : 'text-bambu-gray/50 cursor-not-allowed'
                                        }`}
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          if (!hasPermission('printers:control')) return;
                                          amsLoadMutation.mutate({ trayId: extTrayId });
                                          setAmsSlotMenu(null);
                                        }}
                                        disabled={amsLoadMutation.isPending || !hasPermission('printers:control') || extRackAction?.can_load === false}
                                        data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : rackRefusalText(extRackAction?.load_refusal)}
                                      >
                                        <ArrowDownToLine className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                        {amsLoadMutation.isPending ? t('printers.ams.loading') : t('printers.ams.load')}
                                      </button>
                                      <button
                                        className={`w-full px-3 py-1.5 text-left text-xs flex items-center gap-2 ${
                                          hasPermission('printers:control')
                                            ? 'text-white hover:bg-bambu-dark-tertiary'
                                            : 'text-bambu-gray/50 cursor-not-allowed'
                                        }`}
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          if (!hasPermission('printers:control')) return;
                                          amsUnloadMutation.mutate(extTrayId);
                                          setAmsSlotMenu(null);
                                        }}
                                        disabled={amsUnloadMutation.isPending || !hasPermission('printers:control') || extRackAction?.can_unload === false}
                                        data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : rackRefusalText(extRackAction?.unload_refusal)}
                                      >
                                        <ArrowUpFromLine className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                        {amsUnloadMutation.isPending ? t('printers.ams.unloading') : t('printers.ams.unload')}
                                      </button>
                                      {/* A direct rack: a TPU285 hotend's input is read through its rack slot (Studio). */}
                                      {extRackAction && (
                                        <button
                                          className={`w-full px-3 py-1.5 text-left text-xs flex items-center gap-2 ${
                                            hasPermission('printers:ams_rfid') && extRackAction.can_read
                                              ? 'text-white hover:bg-bambu-dark-tertiary'
                                              : 'text-bambu-gray/50 cursor-not-allowed'
                                          }`}
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            if (!hasPermission('printers:ams_rfid') || !extRackAction.can_read) return;
                                            refreshAmsSlotMutation.mutate({ amsId: 255, slotId: slotTrayId });
                                            setAmsSlotMenu(null);
                                          }}
                                          disabled={!hasPermission('printers:ams_rfid') || !extRackAction.can_read}
                                          data-hint={!hasPermission('printers:ams_rfid') ? t('printers.permission.noAmsRfid') : rackRefusalText(extRackAction.read_refusal)}
                                        >
                                          <RefreshCw className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                          {t('printers.rfid.reread')}
                                        </button>
                                      )}
                                    </div>
                                  )}
                                  {!isEmpty ? (
                                    <FilamentHoverCard
                                      data={extFilamentData}
                                      externalLink={extOpenLink}
                                      spoolman={{
                                        enabled: spoolmanEnabled,
                                        // #1457: slot assignment outranks tag-link (see top-level slot block).
                                        linkedSpoolId: extSlotAssignmentForFill?.spoolman_spool_id
                                          ?? (extTrayTag ? linkedSpools?.[extTrayTag]?.id : undefined),
                                        spoolmanUrl,
                                        syncMode: spoolmanSyncMode,
                                        onLinkSpool: (spoolmanEnabled && !extSlotAssignmentForFill && !extInventoryAssignment) ? () => {
                                          const linkTag = (extFilamentData.trayUuid || extFilamentData.tagUid || getFallbackSpoolTag(printer.serial_number, 255, slotTrayId)).toUpperCase();
                                          setLinkSpoolModal({
                                            tagUid: extFilamentData.tagUid || linkTag,
                                            trayUuid: extFilamentData.trayUuid || '',
                                            printerId: printer.id,
                                            amsId: 255,
                                            trayId: slotTrayId,
                                          });
                                        } : undefined,
                                        onUnlinkSpool: extLinkedSpool?.id ? () => unlinkSpoolMutation.mutate(extLinkedSpool.id) : undefined,
                                      }}
                                      inventory={(() => {
                                        // Spoolman-mode inventory branch (upstream PR #1241).
                                        if (spoolmanEnabled) {
                                          if (spoolmanLoading) return undefined;
                                          const spoolmanSpool = extSlotSpoolForFill;
                                          return {
                                            assignedSpool: spoolmanSpool ? {
                                              id: spoolmanSpool.id,
                                              material: spoolmanSpool.material,
                                              brand: spoolmanSpool.brand ?? null,
                                                // A synthesized name is the spool's subtype, not a colour: it must
                                                // not outrank the catalogue answer on the card.
                                                color_name: spoolmanSpool.color_name_is_synthesized ? null : (spoolmanSpool.color_name ?? null),
                                                // The spool's own swatch (upstream #2967). Spoolman carries the
                                                // extra stops but no effect field, so those rolls gradient and never shimmer.
                                                subtype: spoolmanSpool.subtype ?? null,
                                                rgba: spoolmanSpool.rgba ?? null,
                                                extra_colors: spoolmanSpool.extra_colors ?? null,
                                                effect_type: spoolmanSpool.effect_type ?? null,
                                              remainingWeightGrams: spoolmanSpool.label_weight
                                                ? Math.max(0, Math.round(spoolmanSpool.label_weight - spoolmanSpool.weight_used))
                                                : undefined,
                                              displayName: formatSpoolDisplayName(spoolmanSpool, effectiveSpoolTemplate),
                                            } : null,
                                            onAssignSpool: () => setAssignSpoolModal({
                                              printerId: printer.id,
                                              amsId: 255,
                                              trayId: slotTrayId,
                                              trayInfo: {
                                                type: extTray.tray_type || extFilamentData.profile,
                                                material: extTray.tray_type ?? undefined,
                                                profile: extFilamentData.profile,
                                                color: extFilamentData.colorHex || '',
                                                location: extLabel || t('printers.external'),
                                              },
                                              currentSpool: spoolmanSpool ? {
                                                id: spoolmanSpool.id,
                                                displayName: formatSpoolDisplayName(spoolmanSpool, effectiveSpoolTemplate),
                                                source: 'spoolman',
                                              } : undefined,
                                            }),
                                            onUnassignSpool: spoolmanSpool ? () => onUnassignSpoolmanSpool?.(spoolmanSpool.id) : undefined,
                                          };
                                        }
                                        if (inventoryModeUnknown) return { assignedSpool: null, unavailableReason: t('inventory.inventoryModeUnknownAssign') };
                                        if (spoolmanUnreachable) return { assignedSpool: null, unavailableReason: t('inventory.spoolmanUnreachableAssign') };
                                        const assignment = onGetAssignment?.(printer.id, 255, slotTrayId);
                                        return {
                                          assignedSpool: assignment?.spool ? {
                                            id: assignment.spool.id,
                                            material: assignment.spool.material,
                                            brand: assignment.spool.brand,
                                            color_name: assignment.spool.color_name,
                                            // The spool's own swatch (upstream #2967).
                                            subtype: assignment.spool.subtype ?? null,
                                            rgba: assignment.spool.rgba ?? null,
                                            extra_colors: assignment.spool.extra_colors ?? null,
                                            effect_type: assignment.spool.effect_type ?? null,
                                            remainingWeightGrams: Math.max(0, Math.round(assignment.spool.label_weight - assignment.spool.weight_used)),
                                            displayName: formatSpoolDisplayName(assignment.spool, effectiveSpoolTemplate),
                                          } : null,
                                          onAssignSpool: () => setAssignSpoolModal({
                                            printerId: printer.id,
                                            amsId: 255,
                                            trayId: slotTrayId,
                                            trayInfo: {
                                              type: extTray.tray_type || extFilamentData.profile,
                                              material: extTray.tray_type ?? undefined,
                                              profile: extFilamentData.profile,
                                              color: extFilamentData.colorHex || '',
                                              location: extLabel || t('printers.external'),
                                            },
                                            currentSpool: assignment?.spool ? {
                                              id: assignment.spool.id,
                                              displayName: formatSpoolDisplayName(assignment.spool, effectiveSpoolTemplate),
                                              source: 'inventory',
                                            } : undefined,
                                          }),
                                          onUnassignSpool: assignment ? () => onUnassignSpool?.(printer.id, 255, slotTrayId) : undefined,
                                        };
                                      })()}
                                      configureSlot={{
                                        enabled: hasPermission('printers:control'),
                                        onConfigure: () => setConfigureSlotModal({
                                          amsId: 255,
                                          trayId: slotTrayId,
                                          trayCount: 1,
                                          trayType: extTray.tray_type || undefined,
                                          trayColor: extTray.tray_color || undefined,
                                          traySubBrands: extTray.tray_sub_brands || undefined,
                                          trayInfoIdx: extTray.tray_info_idx || undefined,
                                          extruderId: isDualNozzle ? (extTrayId === 254 ? 1 : 0) : undefined,
                                          caliIdx: extTray.cali_idx,
                                        }),
                                      }}
                                    >
                                      {extSlotContent}
                                    </FilamentHoverCard>
                                  ) : (
                                    <EmptySlotHoverCard
                                      {...blankSpool}
                                      externalLink={extOpenLink}
                                      configureSlot={{
                                        enabled: hasPermission('printers:control'),
                                        onConfigure: () => setConfigureSlotModal({
                                          amsId: 255,
                                          trayId: slotTrayId,
                                          trayCount: 1,
                                          extruderId: isDualNozzle ? (extTrayId === 254 ? 1 : 0) : undefined,
                                        }),
                                      }}
                                    >
                                      {extSlotContent}
                                    </EmptySlotHoverCard>
                                  )}
                                </div>
                              );
              };

              return (
                <div className="mt-3">
                  {/* A direct rack's running filament change (Bambu Studio's device page):
                      the hand step it waits for, and its Retry / Stop. */}
                  {status?.filament_change && (
                    <div
                      data-testid="rack-filament-change"
                      className="flex flex-wrap items-center gap-2 px-2 py-1.5 mb-2 bg-sky-500/10 border border-sky-500/20 rounded text-[length:var(--pc-t10,10px)]"
                    >
                      <RefreshCw className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] text-sky-400 animate-spin shrink-0" />
                      <span className="text-sky-300 font-medium">
                        {status.filament_change.prompt
                          ? t(`printers.rackAms.step.${status.filament_change.prompt}`, { number: status.filament_change.prompt_number })
                          : t('printers.rackAms.changeRunning')}
                      </span>
                      {hasPermission('printers:control') && (
                        <span className="ml-auto flex items-center gap-1">
                          {status.filament_change.can_retry && (
                            <button
                              type="button"
                              onClick={() => filamentChangeMutation.mutate('retry')}
                              disabled={filamentChangeMutation.isPending}
                              className="px-1.5 py-0.5 rounded bg-bambu-dark-tertiary/60 text-white hover:bg-bambu-dark-tertiary disabled:opacity-50"
                            >
                              {t('printers.rackAms.retry')}
                            </button>
                          )}
                          {status.filament_change.can_stop && (
                            <button
                              type="button"
                              onClick={() => filamentChangeMutation.mutate('stop')}
                              disabled={filamentChangeMutation.isPending}
                              className="px-1.5 py-0.5 rounded bg-bambu-dark-tertiary/60 text-white hover:bg-bambu-dark-tertiary disabled:opacity-50"
                            >
                              {t('printers.rackAms.stop')}
                            </button>
                          )}
                        </span>
                      )}
                    </div>
                  )}
                  {/* Section Header */}
                  <div className="flex items-center gap-2 mb-2">
                    <span className="text-[length:var(--pc-t10,10px)] uppercase tracking-wider text-bambu-gray font-medium">
                      {t('printers.filaments')}
                    </span>
                    <div className="flex-1 h-px bg-bambu-dark-tertiary/30" />
                    {/* AMS Filament Backup status badge (#1766) — glanceable ON/OFF/Unknown.
                        Click opens the backup modal (#1762): the toggle plus a ring per
                        backup pair, showing the rotation order the firmware will follow.
                        The gear button beside it still opens the full AMS settings. */}
                    {amsData.length > 0 && (status?.connected ?? false) && status?.ams_auto_switch_filament !== undefined && (() => {
                      const backup = status.ams_auto_switch_filament;
                      const title = backup === true
                        ? t('printers.amsBackup.titleOn')
                        : backup === false
                          ? t('printers.amsBackup.titleOff')
                          : t('printers.amsBackup.titleUnknown');
                      const color = backup === true
                        ? 'text-bambu-green'
                        : backup === false
                          ? 'text-bambu-gray'
                          : 'text-bambu-gray/50';
                      return (
                        <button
                          type="button"
                          onClick={() => setAmsBackupModalOpen(true)}
                          data-hint={title}
                          aria-label={title}
                          className={`flex items-center p-1 rounded ${color} hover:bg-bambu-dark-tertiary/30`}
                        >
                          <Repeat className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                        </button>
                      );
                    })()}
                    {hasPermission('printers:options') && (status?.connected ?? false) && amsData.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setAmsSettingsOpen(true)}
                        data-hint={t('amsSettings.openTooltip')}
                        aria-label={t('amsSettings.openTooltip')}
                        className="p-1 rounded hover:bg-bambu-dark-tertiary/30 text-bambu-gray hover:text-white"
                      >
                        <Settings className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                      </button>
                    )}
                    {/* Offered only when an AMS is present: on a printer that
                        feeds from the external spool alone, hiding it would
                        empty the row entirely. */}
                    {canHideExternalSpool && (
                      <ExternalSpoolToggle hidden={externalSpoolHidden} onClick={toggleExternalSpool} />
                    )}
                  </div>

                  {/* AMS Content */}
                  <div className="space-y-3">
                    {/* Regular AMS: up to two per row, one per row on a card too narrow for
                        two. A column is never narrower than half the card (so never a third
                        one, and a lone AMS keeps half the card instead of stretching) nor
                        than what four slots need, counted in --pc-i4 (1rem at M) so it grows
                        with the card scale. */}
                    {regularAms.length > 0 && (
                      <div className="grid grid-cols-[repeat(auto-fill,minmax(max(min(100%,calc(var(--pc-i4,1rem)*14)),calc((100%_-_0.75rem)/2)),1fr))] gap-3">
                        {regularAms.map((ams) => {
                        const mappedExtruderId = amsExtruderMap[String(ams.id)];
                        const sideBadge = amsSideBadge(ams.id, amsExtruderMap, amsSwitchInlet, ftsInstalled, trayLayout.directRack);
                        // A rack AMS (AMS 3H / 3P): one slot per PrintTool, the whole row,
                        // its drying zone framed; its slot commands follow each tray's verdict.
                        const isRackAms = isZmulti(layoutAmsType(trayLayout, ams.id));
                        const isAms3P = layoutAmsType(trayLayout, ams.id) === AmsType.ZMULTI_B;
                        const slotIndices = isRackAms
                          ? Array.from({ length: Math.max(ams.slot_count ?? ams.tray.length, trayLayout.rackSize, 1) }, (_, i) => i)
                          : [0, 1, 2, 3];
                        const dryZone = (ams.drying_zones ?? []).find(zone => zone.can_dry);

                        return (
                          <div key={ams.id} className={`min-w-0 p-2.5 bg-bambu-dark rounded-lg border border-bambu-dark-tertiary/30${isRackAms ? ' col-span-full' : ''}`}>
                            {/* Header: Label + Stats (no icon) */}
                            <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1 mb-2">
                              <div className="flex min-w-0 max-w-full items-center gap-1.5">
                                {/* AMS name - hover to see serial, firmware, and edit friendly name */}
                                <AmsNameHoverCard
                                  ams={ams}
                                  printerId={printer.id}
                                  label={getAmsLabel(ams.id, ams.tray.length)}
                                  amsLabels={amsLabels}
                                  canEdit={hasPermission('printers:update')}
                                  onSaved={refetchAmsLabels}
                                >
                                  <span className="text-[length:var(--pc-t10,10px)] text-white font-medium cursor-default select-none block truncate">
                                    {amsLabels?.[ams.id] || getAmsLabel(ams.id, ams.tray.length)}
                                  </span>
                                </AmsNameHoverCard>
                                {sideBadge?.kind === 'inlet' ? (
                                  <InletBadge
                                    inlet={sideBadge.inlet}
                                    title={t('printers.amsSwitchInletTooltip', { inlet: sideBadge.inlet })}
                                  />
                                ) : isDualNozzle && sideBadge?.kind === 'nozzle' ? (
                                  <NozzleBadge side={sideBadge.side} />
                                ) : null}
                              </div>
                              {(ams.humidity != null || ams.temp != null || (isRackAms && !!rackUnloadAll && hasPermission('printers:control'))) && (
                                <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
                                  {ams.humidity != null && (
                                    <HumidityIndicator
                                      humidity={ams.humidity}
                                      goodThreshold={amsThresholds?.humidityGood}
                                      fairThreshold={amsThresholds?.humidityFair}
                                      onClick={() => setAmsHistoryModal({
                                        amsId: ams.id,
                                        amsLabel: getAmsLabel(ams.id, ams.tray.length),
                                        mode: 'humidity',
                                      })}
                                      compact
                                    />
                                  )}
                                  {ams.temp != null && (
                                    <TemperatureIndicator
                                      temp={ams.temp}
                                      goodThreshold={amsThresholds?.tempGood}
                                      fairThreshold={amsThresholds?.tempFair}
                                      onClick={() => setAmsHistoryModal({
                                        amsId: ams.id,
                                        amsLabel: getAmsLabel(ams.id, ams.tray.length),
                                        mode: 'temperature',
                                      })}
                                      compact
                                    />
                                  )}
                                  {/* A direct rack's "Unload all" (Bambu Studio's batch Unload, upstream #3531 / #3737). */}
                                  {isRackAms && !!rackUnloadAll && hasPermission('printers:control') && (
                                    <button
                                      data-testid="rack-unload-all"
                                      onClick={() => setUnloadAllConfirm(true)}
                                      disabled={amsUnloadAllMutation.isPending || rackUnloadAll.trays.length === 0}
                                      className="px-1.5 py-0.5 rounded text-[length:var(--pc-t9,9px)] bg-bambu-dark-tertiary/50 text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary disabled:opacity-50"
                                      data-hint={rackUnloadAll.trays.length > 0 ? t('printers.rackAms.unloadAllHint') : rackRefusalText(rackUnloadAll.refusal)}
                                    >
                                      {amsUnloadAllMutation.isPending ? t('printers.ams.unloading') : t('printers.rackAms.unloadAll')}
                                    </button>
                                  )}
                                  {/* P3C "Read all": every AMS 3P slot's tag (BS62). */}
                                  {isAms3P && hasPermission('printers:ams_rfid') && (
                                    <button
                                      onClick={() => readAllRfidMutation.mutate(ams.id)}
                                      disabled={readAllRfidMutation.isPending}
                                      className="flex items-center gap-0.5 px-1 py-0.5 rounded text-[length:var(--pc-t9,9px)] bg-bambu-dark-tertiary/50 text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary disabled:opacity-50"
                                      aria-label={t('printers.rackAms.readAll')} data-hint={t('printers.rackAms.readAll')}
                                    >
                                      <RefreshCw className={`w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] ${readAllRfidMutation.isPending ? 'animate-spin' : ''}`} />
                                    </button>
                                  )}
                                  {/* Drying button - only for AMS 2 Pro (n3f) and AMS-HT (n3s).
                                      Screen-only models (P1 series) keep the control but can't be
                                      commanded: it stays disabled and says why (#2533). */}
                                  {(status.supports_drying || !!status.drying_screen_only) && (((ams.module_type === 'n3f' || ams.module_type === 'n3s') && !isRackAms) || (isRackAms && !!ams.rack_dryer)) && hasPermission('printers:control') && (
                                    <button
                                      disabled={!!status.drying_screen_only}
                                      onClick={(e) => {
                                        if (dryingPopoverAmsId === ams.id) {
                                          setDryingPopoverAmsId(null);
                                        } else {
                                          // While drying it opens the running cycle (upstream #3892);
                                          // a click from Enter or Space has no pointer press.
                                          openDryingPopover(ams, e.currentTarget as HTMLElement, isDryingRunning(ams) ? 'status' : 'start', e.detail === 0);
                                        }
                                      }}
                                      className={`flex items-center gap-0.5 px-1 py-0.5 rounded text-[length:var(--pc-t9,9px)] transition-colors ${
                                        isDryingRunning(ams)
                                          ? 'bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400'
                                          : status.drying_screen_only
                                            ? 'bg-bambu-dark-tertiary/30 text-bambu-gray/50 cursor-not-allowed'
                                            : ams.dry_sf_reason?.length
                                              ? 'bg-bambu-dark-tertiary/30 text-bambu-gray/50 hover:text-white'
                                              : 'bg-bambu-dark-tertiary/50 text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary'
                                      }`}
                                      aria-label={dryingButtonTitle(ams)} data-hint={dryingButtonTitle(ams)}
                                    >
                                      <Flame className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                    </button>
                                  )}
                                </div>
                              )}
                            </div>
                            {/* A timer the printer holds without running it is not a cycle:
                                grey, no countdown, and the timer can still be taken off. */}
                            {isDryingParked(ams) && (
                              <div
                                data-testid={`ams-drying-parked-${ams.id}`}
                                data-hint={t('printers.drying.notRunningHint')}
                                className="flex items-center gap-2 px-2 py-1 mb-1 bg-bambu-dark-tertiary/30 border border-bambu-dark-tertiary rounded text-[length:var(--pc-t9,9px)]"
                              >
                                <Hourglass className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] text-bambu-gray shrink-0" />
                                <span className="text-bambu-gray font-medium">{t('printers.drying.notRunning')}</span>
                                {ams.dry_filament && ams.dry_target_temp != null && (
                                  <span className="text-bambu-gray/70">
                                    {t('printers.drying.targetSummary', { filament: ams.dry_filament, temp: ams.dry_target_temp })}
                                  </span>
                                )}
                                {!status.drying_screen_only && (
                                  <button
                                    onClick={() => stopDryingMutation.mutate(ams.id)}
                                    disabled={stopDryingMutation.isPending}
                                    className="ml-auto text-bambu-gray hover:text-white transition-colors disabled:opacity-50"
                                    aria-label={t('printers.drying.stop')} data-hint={t('printers.drying.stop')}
                                  >
                                    <X className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                  </button>
                                )}
                              </div>
                            )}
                            {/* Drying status bar */}
                            {isDryingRunning(ams) && (
                              <div className="flex items-center gap-2 px-2 py-1 mb-1 bg-amber-500/10 border border-amber-500/20 rounded text-[length:var(--pc-t9,9px)]">
                                <Flame className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] text-amber-600 dark:text-amber-400 shrink-0" />
                                <span className="text-amber-700 dark:text-amber-400 font-medium">{t('printers.drying.active')}</span>
                                {ams.dry_filament && ams.dry_target_temp != null && (
                                  <span className="text-amber-700/80 dark:text-amber-300/70">
                                    {t('printers.drying.targetSummary', { filament: ams.dry_filament, temp: ams.dry_target_temp })}
                                  </span>
                                )}
                                <span className="text-amber-700/80 dark:text-amber-300/70">
                                  {t('printers.drying.timeRemaining', {
                                    time: ams.dry_time >= 60
                                      ? `${Math.floor(ams.dry_time / 60)}h ${ams.dry_time % 60}m`
                                      : `${ams.dry_time}m`
                                  })}
                                </span>
                                {/* A cycle on a screen-only model was started at the printer
                                    and can only be stopped there (#2533). */}
                                {!status.drying_screen_only && (
                                  <button
                                    onClick={() => stopDryingMutation.mutate(ams.id)}
                                    disabled={stopDryingMutation.isPending}
                                    className="ml-auto text-amber-700 dark:text-amber-400 hover:text-amber-900 dark:hover:text-amber-300 transition-colors disabled:opacity-50"
                                    aria-label={t('printers.drying.stop')} data-hint={t('printers.drying.stop')}
                                  >
                                    <X className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                  </button>
                                )}
                              </div>
                            )}
                            {/* A rack AMS's drying zone (its dryer: the button above). */}
                            {isRackAms && dryZone && (
                              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 mb-1.5 text-[length:var(--pc-t9,9px)] text-bambu-gray">
                                <span className="inline-block w-2 h-2 rounded-sm ring-1 ring-amber-500/60" />
                                <span>
                                  {t('printers.rackAms.dryZone', { slots: dryZone.slots.map(s => s + 1).join(', ') })}
                                </span>
                                {dryZone.temp != null && <span>{t('printers.rackAms.zoneTemp', { temp: Math.round(dryZone.temp) })}</span>}
                                {dryZone.humidity != null && <span>{t('printers.rackAms.zoneHumidity', { humidity: dryZone.humidity })}</span>}
                              </div>
                            )}
                            {/* Slots grid: 4 columns (always 4 slots); a rack AMS one slot per
                                PrintTool, wrapping on a narrow card */}
                            <div className={isRackAms
                              ? 'grid grid-cols-[repeat(auto-fill,minmax(calc(var(--pc-i4,1rem)*3),1fr))] gap-1.5'
                              : 'grid grid-cols-4 gap-1.5'}>
                              {slotIndices.map((slotIdx) => {
                                // The tray of this slot by its id (may be undefined if the
                                // unit listed only some); the position decides only when
                                // the ids do not tell the trays apart — see trayForSlot.
                                const tray = trayForSlot(ams.tray, slotIdx);
                                const hasFillLevel = tray?.tray_type && tray.remain >= 0;
                                const isEmpty = !tray?.tray_type;
                                // A loaded-but-unconfigured slot (spool present, no type) shows
                                // "?" rather than "-" so it's not mistaken for an empty slot (#1694).
                                const emptyKind = getEmptySlotKind(tray);
                                // Check if this is the currently loaded tray
                                // Global tray ID (utils/trayIds): ams.id * 4 + slot for a standard AMS,
                                // 28 + slot / 37 + slot for a rack AMS
                                const globalTrayId = getGlobalTrayId(ams.id, slotIdx, false, ams.ams_type);
                                const inDryZone = isRackAms && !!dryZone?.slots.includes(slotIdx);
                                // A direct rack: a physically empty slot whose hotend's external input holds a
                                // spool shows that spool, marked Ext (a spool drying in the slot, not fed in, is
                                // reported on the input). A slot holding a spool it cannot read stays "?".
                                if (isRackAms && trayLayout.directRack && emptyKind === 'physical') {
                                  const tool = printTool(trayLayout, globalTrayId);
                                  const fedInput = tool === null ? undefined : status.vt_tray.find(
                                    (vt) => !!vt.tray_type && printTool(trayLayout, vt.id ?? EXTERNAL_DEPUTY_ID) === tool,
                                  );
                                  if (fedInput) return renderExternalTile(fedInput, { slotNumber: slotIdx + 1, inDryZone });
                                }
                                const rackAction = rackActions.get(globalTrayId);
                                const isActive = effectiveTrayNow === globalTrayId;
                                // Runout guidance (upstream #2587): the slot the paused
                                // print now expects filament in, and the one that ran out.
                                const isExpectedSlot = expectedTray !== null && expectedTray === globalTrayId;
                                const isRanOutSlot = previousTray !== null && previousTray === globalTrayId;
                                // Get cloud preset info if available. Keyed on the LIVE
                                // tray_info_idx on purpose: on a masked slot that resolves the
                                // ADVERTISED profile, which is what the badge below shows — and it
                                // is only ever reached as a fallback, since the assigned spool's
                                // own name (Spoolman or inventory) wins ahead of it.
                                const cloudInfo = tray?.tray_info_idx ? filamentInfo?.[tray.tray_info_idx] : null;

                                // Fill level fallback chain: Spoolman link → Spoolman slot-assignment → Inventory → AMS remain
                                const trayTag = (tray?.tray_uuid || tray?.tag_uid || getFallbackSpoolTag(printer.serial_number, ams.id, slotIdx))?.toUpperCase();
                                const linkedSpool = trayTag ? linkedSpools?.[trayTag] : undefined;
                                const spoolmanFill = getSpoolmanFillLevel(linkedSpool);
                                // Slot-assigned-only spool (no tag link required) — upstream PR #1241.
                                // When the operator explicitly assigned a Spoolman spool to this
                                // (printer, ams, tray) via spoolman_slot_assignments, we resolve the
                                // full spool record so hover card / fill bar / preset name reflect it.
                                const slotAssignmentForFill = spoolmanEnabled && !spoolmanLoading
                                  ? spoolmanSlotAssignments?.find((a) => a.printer_id === printer.id && a.ams_id === ams.id && a.tray_id === slotIdx)
                                  : undefined;
                                const slotSpoolForFill = slotAssignmentForFill
                                  ? spoolmanSpools?.find((s) => s.id === slotAssignmentForFill.spoolman_spool_id)
                                  : undefined;
                                const slotSpoolFill = (slotSpoolForFill && (slotSpoolForFill.label_weight ?? 0) > 0)
                                  ? Math.round(Math.max(0, (slotSpoolForFill.label_weight ?? 0) - slotSpoolForFill.weight_used) / (slotSpoolForFill.label_weight ?? 1) * 100)
                                  : null;
                                const inventoryAssignment = onGetAssignment?.(printer.id, ams.id, slotIdx);
                                const inventoryFill = (() => {
                                  const sp = inventoryAssignment?.spool;
                                  if (sp && sp.label_weight > 0 && sp.weight_used != null) {
                                    return Math.round(Math.max(0, sp.label_weight - sp.weight_used) / sp.label_weight * 100);
                                  }
                                  return null;
                                })();
                                // The assigned spool's own figure, 0 % included: the tray's
                                // remain never overrides it (upstream's #676 rule is not ours).
                                const effectiveFill = spoolmanFill ?? slotSpoolFill ?? inventoryFill ?? (hasFillLevel ? tray.remain : null);
                                const fillSource = (spoolmanFill !== null || slotSpoolFill !== null) ? 'spoolman' as const
                                  : inventoryFill !== null ? 'inventory' as const
                                  : hasFillLevel ? 'ams' as const
                                  : undefined;

                                // The real spool behind an advertised profile (backup-compatibility
                                // policy); null whenever the slot advertises what it actually holds.
                                const trayActual = tray?.actual ?? null;

                                // Build filament data for hover card
                                const filamentData = tray?.tray_type ? {
                                  vendor: (isBambuLabSpool(tray) ? 'Bambu Lab' : 'Generic') as 'Bambu Lab' | 'Generic',
                                  // Spoolman spool name wins over cloud lookup so a slot bound to a
                                  // Spoolman spool shows that spool's preset name (e.g. "Devil
                                  // Design PLA") instead of whatever the printer's filament_id
                                  // resolves to (often "Generic PLA" for P-prefix local presets).
                                  // Spoolman's filament.name is just the material+subtype
                                  // ("PLA Basic"); prepend the spool's brand so the hover card
                                  // shows "Devil Design PLA Basic" rather than the vendor-less
                                  // form. Strip the "@<printer>..." suffix that BambuStudio
                                  // appends to user-preset names.
                                  profile: (slotSpoolForFill ? [slotSpoolForFill.brand, slotSpoolForFill.slicer_filament_name?.split('@')[0].trim() || slotSpoolForFill.material].filter(Boolean).join(' ').trim() : null)
                                    || inventoryAssignment?.spool?.slicer_filament_name
                                    || cloudInfo?.name
                                    || tray.tray_sub_brands
                                    || tray.tray_type,
                                  colorName: resolveMultiColorName(trayActual ? (trayActual.cols ?? null) : tray.cols)
                                    ?? getColorName((trayActual?.tray_color ?? tray.tray_color) || '', tray.tray_sub_brands, trayActual?.tray_info_idx ?? tray.tray_info_idx),
                                  colorHex: (trayActual?.tray_color ?? tray.tray_color) || null,
                                  kFactor: formatKValue(tray.k),
                                  fillLevel: effectiveFill,
                                  trayUuid: tray.tray_uuid || null,
                                  tagUid: tray.tag_uid || null,
                                  fillSource,
                                  advertised: trayActual ? { colorHex: tray.tray_color, profile: tray.tray_info_idx } : null,
                                } : null;

                                // Check if this specific slot is being refreshed
                                const isRefreshing = refreshingSlot?.amsId === ams.id &&
                                  refreshingSlot?.slotId === slotIdx;

                                // Which print-slot the running job maps to THIS tray (#1762).
                                const activePrintSlotIdx = activeMapping.indexOf(globalTrayId);
                                const activePrintSlotLabel = activePrintSlotIdx >= 0 ? `P${activePrintSlotIdx + 1}` : null;

                                // The spool held for this slot while the printer reports it blank.
                                const blankSpool = isEmpty
                                  ? blankSlotSpool(ams.id, slotIdx, t('configureAmsSlot.slotLabel', { ams: getAmsLabel(ams.id, ams.tray.length), slot: slotIdx + 1 }), emptyKind === 'reset', emptyKind === 'physical' && isDryerSlot(ams, slotIdx))
                                  : {};

                                // Slot visual content (goes inside hover card)
                                const slotVisual = (
                                  <div
                                    className={`relative bg-bambu-dark-tertiary rounded p-1 text-center ${isEmpty ? 'opacity-50' : ''} ${
                                      isExpectedSlot
                                        ? 'ring-2 ring-amber-400 ring-offset-1 ring-offset-bambu-dark animate-pulse'
                                        : isRanOutSlot
                                          ? 'ring-2 ring-red-500/60 ring-offset-1 ring-offset-bambu-dark'
                                          : isActive
                                            ? 'ring-2 ring-bambu-green ring-offset-1 ring-offset-bambu-dark'
                                            : inDryZone
                                              ? 'ring-1 ring-amber-500/60'
                                              : ''
                                    }`}
                                  >
                                    {activePrintSlotLabel && (
                                      <span
                                        aria-label={t('printers.activeJobSlot.ariaLabel', { n: activePrintSlotIdx + 1 })}
                                        data-hint={t('printers.activeJobSlot.title', { n: activePrintSlotIdx + 1 })}
                                        className="absolute top-0.5 right-0.5 px-1 py-px text-[length:var(--pc-t8,8px)] font-bold text-white bg-bambu-green rounded pointer-events-none leading-none"
                                      >
                                        {activePrintSlotLabel}
                                      </span>
                                    )}
                                    {isExpectedSlot && (
                                      <span
                                        aria-label={t('printers.expectedSlot.ariaLabel', { n: slotIdx + 1 })}
                                        data-hint={t('printers.expectedSlot.title')}
                                        className="absolute top-0.5 left-0.5 px-1 py-px text-[length:var(--pc-t8,8px)] font-bold text-bambu-dark bg-amber-400 rounded pointer-events-none leading-none"
                                      >
                                        ↓
                                      </span>
                                    )}
                                    {/* Filament color circle with 1-based slot number centered inside */}
                                    <FilamentSlotCircle
                                      trayColor={trayActual?.tray_color ?? tray?.tray_color}
                                      trayColors={trayActual ? (trayActual.cols ?? null) : tray?.cols}
                                      ctype={tray?.ctype}
                                      trayType={tray?.tray_type}
                                      isEmpty={isEmpty}
                                      slotNumber={slotIdx + 1}
                                      emptyKind={emptyKind}
                                      pendingColor={blankSpool.assigned?.colorHex}
                                    />
                                    <div
                                      className="text-[length:var(--pc-t9,9px)] text-white font-bold truncate"
                                      data-hint={emptyKind === 'reset' ? t('printers.ams.slotUnconfiguredTooltip') : undefined}
                                    >
                                      {tray?.tray_type || (emptyKind === 'reset' ? t('printers.ams.slotUnconfigured') : '-')}
                                    </div>
                                    <KValueLine k={filamentData ? tray?.k : null} reserve={anySlotHasKValue} />
                                    {/* Fill bar */}
                                    <div className="mt-1 h-1.5 bg-black/30 rounded-full overflow-hidden">
                                      {effectiveFill !== null && effectiveFill >= 0 && !isEmpty && tray && (
                                        <div
                                          className="h-full rounded-full transition-all"
                                          style={{
                                            width: `${effectiveFill}%`,
                                            backgroundColor: getFillBarColor(effectiveFill),
                                          }}
                                        />
                                      )}
                                    </div>
                                  </div>
                                );

                                // Wrapper with menu button, dropdown, and loading overlay (outside hover card)
                                return (
                                  <div key={slotIdx} className="relative group">
                                    {/* Loading overlay during RFID re-read */}
                                    {isRefreshing && (
                                      <div className="absolute inset-0 bg-bambu-dark-tertiary/80 rounded flex items-center justify-center z-20">
                                        <RefreshCw className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] text-bambu-green animate-spin" />
                                      </div>
                                    )}
                                    {/* Menu button - appears on hover, hidden when printer busy */}
                                    {status?.state !== 'RUNNING' && (
                                      <button
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          setAmsSlotMenu(
                                            amsSlotMenu?.amsId === ams.id && amsSlotMenu?.slotId === slotIdx
                                              ? null
                                              : { amsId: ams.id, slotId: slotIdx }
                                          );
                                        }}
                                        className="absolute -top-1 -right-1 w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-full flex items-center justify-center can-hover:opacity-0 group-hover:opacity-100 focus-visible:opacity-100 transition-opacity z-10 hover:bg-bambu-dark-tertiary"
                                        aria-label={t('printers.slotOptions')} data-hint={t('printers.slotOptions')}
                                      >
                                        <MoreVertical className="w-[var(--pc-i25,0.625rem)] h-[var(--pc-i25,0.625rem)] text-bambu-gray" />
                                      </button>
                                    )}
                                    {/* Dropdown menu */}
                                    {status?.state !== 'RUNNING' && amsSlotMenu?.amsId === ams.id && amsSlotMenu?.slotId === slotIdx && (
                                      <div className="absolute top-full left-0 mt-1 z-50 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl py-1 min-w-[140px]">
                                        <button
                                          className={`w-full px-3 py-1.5 text-left text-xs flex items-center gap-2 ${
                                            hasPermission('printers:ams_rfid')
                                              ? 'text-white hover:bg-bambu-dark-tertiary'
                                              : 'text-bambu-gray/50 cursor-not-allowed'
                                          }`}
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            if (!hasPermission('printers:ams_rfid')) return;
                                            refreshAmsSlotMutation.mutate({ amsId: ams.id, slotId: slotIdx });
                                            setAmsSlotMenu(null);
                                          }}
                                          disabled={isRefreshing || !hasPermission('printers:ams_rfid') || rackAction?.can_read === false}
                                          data-hint={!hasPermission('printers:ams_rfid') ? t('printers.permission.noAmsRfid') : rackRefusalText(rackAction?.read_refusal)}
                                        >
                                          <RefreshCw className={`w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] ${isRefreshing ? 'animate-spin' : ''}`} />
                                          {t('printers.rfid.reread')}
                                        </button>
                                        <button
                                          className={`w-full px-3 py-1.5 text-left text-xs flex items-center gap-2 ${
                                            hasPermission('printers:control')
                                              ? 'text-white hover:bg-bambu-dark-tertiary'
                                              : 'text-bambu-gray/50 cursor-not-allowed'
                                          }`}
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            if (!hasPermission('printers:control')) return;
                                            startAmsSlotLoad(ams.id, slotIdx);
                                            setAmsSlotMenu(null);
                                          }}
                                          disabled={amsLoadMutation.isPending || !hasPermission('printers:control') || rackAction?.can_load === false}
                                          data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : rackRefusalText(rackAction?.load_refusal)}
                                        >
                                          <ArrowDownToLine className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                          {amsLoadMutation.isPending ? t('printers.ams.loading') : t('printers.ams.load')}
                                        </button>
                                        <button
                                          className={`w-full px-3 py-1.5 text-left text-xs flex items-center gap-2 ${
                                            hasPermission('printers:control')
                                              ? 'text-white hover:bg-bambu-dark-tertiary'
                                              : 'text-bambu-gray/50 cursor-not-allowed'
                                          }`}
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            if (!hasPermission('printers:control')) return;
                                            amsUnloadMutation.mutate(getGlobalTrayId(ams.id, slotIdx, false, ams.ams_type));
                                            setAmsSlotMenu(null);
                                          }}
                                          disabled={amsUnloadMutation.isPending || !hasPermission('printers:control') || rackAction?.can_unload === false}
                                          data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : rackRefusalText(rackAction?.unload_refusal)}
                                        >
                                          <ArrowUpFromLine className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                          {amsUnloadMutation.isPending ? t('printers.ams.unloading') : t('printers.ams.unload')}
                                        </button>
                                      </div>
                                    )}
                                    {/* Hover card wraps only the visual content */}
                                    {filamentData ? (
                                      <FilamentHoverCard
                                        data={filamentData}
                                        spoolman={{
                                          enabled: spoolmanEnabled,
                                          // #1457: slot assignment is the user's most explicit action — it must
                                          // outrank the tag-link, which can be stale when a non-RFID slot's
                                          // fallback tag is still attached to a previous spool in Spoolman.
                                          linkedSpoolId: slotAssignmentForFill?.spoolman_spool_id
                                            ?? (trayTag ? linkedSpools?.[trayTag]?.id : undefined),
                                          spoolmanUrl,
                                          syncMode: spoolmanSyncMode,
                                          // Suppress Link button when slot is already occupied by ANY assignment
                                          // (Spoolman SlotAssignment OR local SpoolAssignment) — upstream PR #1241.
                                          onLinkSpool: (spoolmanEnabled && !slotAssignmentForFill && !inventoryAssignment) ? () => {
                                            const linkTag = (filamentData.trayUuid || filamentData.tagUid || getFallbackSpoolTag(printer.serial_number, ams.id, slotIdx)).toUpperCase();
                                            setLinkSpoolModal({
                                              tagUid: filamentData.tagUid || linkTag,
                                              trayUuid: filamentData.trayUuid || '',
                                              printerId: printer.id,
                                              amsId: ams.id,
                                              trayId: slotIdx,
                                            });
                                          } : undefined,
                                          onUnlinkSpool: linkedSpool?.id ? () => unlinkSpoolMutation.mutate(linkedSpool.id) : undefined,
                                        }}
                                        inventory={(() => {
                                          // Spoolman-mode inventory branch (upstream PR #1241): the slot's
                                          // bound Spoolman spool drives the hover-card "Assigned spool"
                                          // pill + Assign/Unassign buttons. Falls through to the local
                                          // SpoolAssignment branch when Spoolman is not configured.
                                          if (spoolmanEnabled) {
                                            if (spoolmanLoading) return undefined;
                                            const spoolmanSpool = slotSpoolForFill;
                                            return {
                                              assignedSpool: spoolmanSpool ? {
                                                id: spoolmanSpool.id,
                                                material: spoolmanSpool.material,
                                                brand: spoolmanSpool.brand ?? null,
                                                // A synthesized name is the spool's subtype, not a colour: it must
                                                // not outrank the catalogue answer on the card.
                                                color_name: spoolmanSpool.color_name_is_synthesized ? null : (spoolmanSpool.color_name ?? null),
                                                // The spool's own swatch (upstream #2967). Spoolman carries the
                                                // extra stops but no effect field, so those rolls gradient and never shimmer.
                                                subtype: spoolmanSpool.subtype ?? null,
                                                rgba: spoolmanSpool.rgba ?? null,
                                                extra_colors: spoolmanSpool.extra_colors ?? null,
                                                effect_type: spoolmanSpool.effect_type ?? null,
                                                remainingWeightGrams: spoolmanSpool.label_weight
                                                  ? Math.max(0, Math.round(spoolmanSpool.label_weight - spoolmanSpool.weight_used))
                                                  : undefined,
                                                displayName: formatSpoolDisplayName(spoolmanSpool, effectiveSpoolTemplate),
                                              } : null,
                                              onAssignSpool: () => setAssignSpoolModal({
                                                printerId: printer.id,
                                                amsId: ams.id,
                                                trayId: slotIdx,
                                                trayInfo: {
                                                  type: tray?.tray_type || filamentData.profile,
                                                  material: tray?.tray_type ?? undefined,
                                                  profile: filamentData.profile,
                                                  color: filamentData.colorHex || '',
                                                  location: `${getAmsLabel(ams.id, ams.tray.length)} Slot ${slotIdx + 1}`,
                                                },
                                                currentSpool: spoolmanSpool ? {
                                                  id: spoolmanSpool.id,
                                                  displayName: formatSpoolDisplayName(spoolmanSpool, effectiveSpoolTemplate),
                                                  source: 'spoolman',
                                                } : undefined,
                                              }),
                                              onUnassignSpool: spoolmanSpool ? () => onUnassignSpoolmanSpool?.(spoolmanSpool.id) : undefined,
                                            };
                                          }
                                          if (inventoryModeUnknown) return { assignedSpool: null, unavailableReason: t('inventory.inventoryModeUnknownAssign') };
                                          if (spoolmanUnreachable) return { assignedSpool: null, unavailableReason: t('inventory.spoolmanUnreachableAssign') };
                                          const assignment = onGetAssignment?.(printer.id, ams.id, slotIdx);
                                          return {
                                            assignedSpool: assignment?.spool ? {
                                              id: assignment.spool.id,
                                              material: assignment.spool.material,
                                              brand: assignment.spool.brand,
                                              color_name: assignment.spool.color_name,
                                              // The spool's own swatch (upstream #2967).
                                              subtype: assignment.spool.subtype ?? null,
                                              rgba: assignment.spool.rgba ?? null,
                                              extra_colors: assignment.spool.extra_colors ?? null,
                                              effect_type: assignment.spool.effect_type ?? null,
                                              remainingWeightGrams: Math.max(0, Math.round(assignment.spool.label_weight - assignment.spool.weight_used)),
                                              displayName: formatSpoolDisplayName(assignment.spool, effectiveSpoolTemplate),
                                            } : null,
                                            onAssignSpool: filamentData.vendor !== 'Bambu Lab' ? () => setAssignSpoolModal({
                                              printerId: printer.id,
                                              amsId: ams.id,
                                              trayId: slotIdx,
                                              trayInfo: {
                                                type: tray?.tray_type || filamentData.profile,
                                                material: tray?.tray_type ?? undefined,
                                                profile: filamentData.profile,
                                                color: filamentData.colorHex || '',
                                                location: `${getAmsLabel(ams.id, ams.tray.length)} Slot ${slotIdx + 1}`,
                                              },
                                              currentSpool: assignment?.spool ? {
                                                id: assignment.spool.id,
                                                displayName: formatSpoolDisplayName(assignment.spool, effectiveSpoolTemplate),
                                                source: 'inventory',
                                              } : undefined,
                                            }) : undefined,
                                            onUnassignSpool: assignment && filamentData.vendor !== 'Bambu Lab' ? () => onUnassignSpool?.(printer.id, ams.id, slotIdx) : undefined,
                                            ...rfidTagActions(assignment, tray, ams.id, slotIdx, t('configureAmsSlot.slotLabel', { ams: getAmsLabel(ams.id, ams.tray.length), slot: slotIdx + 1 })),
                                          };
                                        })()}
                                        configureSlot={{
                                          enabled: hasPermission('printers:control'),
                                          onConfigure: () => setConfigureSlotModal({
                                            amsId: ams.id,
                                            trayId: slotIdx,
                                            trayCount: ams.tray.length,
                                            trayType: tray?.tray_type || undefined,
                                            trayColor: tray?.tray_color || undefined,
                                            traySubBrands: tray?.tray_sub_brands || undefined,
                                            trayInfoIdx: tray?.tray_info_idx || undefined,
                                            extruderId: mappedExtruderId,
                                            caliIdx: tray?.cali_idx,
                                          }),
                                        }}
                                      >
                                        {slotVisual}
                                      </FilamentHoverCard>
                                    ) : (
                                      <EmptySlotHoverCard
                                        emptyKind={emptyKind}
                                        {...blankSpool}
                                        configureSlot={{
                                          enabled: hasPermission('printers:control'),
                                          onConfigure: () => setConfigureSlotModal({
                                            amsId: ams.id,
                                            trayId: slotIdx,
                                            trayCount: ams.tray.length,
                                            extruderId: mappedExtruderId,
                                          }),
                                        }}
                                      >
                                        {slotVisual}
                                      </EmptySlotHoverCard>
                                    )}
                                  </div>
                                );
                              })}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}

                    {/* AMS-HT: a row of their own, up to three per row. A column is never
                        narrower than a third of the card nor than the slot with its
                        temperature and humidity need (in --pc-i4), so a narrow card shows
                        fewer per row instead of squeezing them. */}
                    {htAms.length > 0 && (
                      <div className="grid grid-cols-[repeat(auto-fill,minmax(max(min(100%,calc(var(--pc-i4,1rem)*12)),calc((100%_-_1.5rem)/3)),1fr))] gap-3">
                      {/* HT AMS units - name/badge top, slot left, stats right */}
                      {htAms.map((ams) => {
                        const mappedExtruderId = amsExtruderMap[String(ams.id)];
                        const sideBadge = amsSideBadge(ams.id, amsExtruderMap, amsSwitchInlet, ftsInstalled);
                        const tray = ams.tray[0];
                        const hasFillLevel = tray?.tray_type && tray.remain >= 0;
                        const isEmpty = !tray?.tray_type;
                        // A loaded-but-unconfigured slot (spool present, no type) shows
                        // "?" rather than "-" so it's not mistaken for an empty slot (#1694).
                        const emptyKind = getEmptySlotKind(tray);
                        // Check if this is the currently loaded tray
                        const globalTrayId = getGlobalTrayId(ams.id, tray?.id ?? 0, false);
                        const isActive = effectiveTrayNow === globalTrayId;
                        // Runout guidance (upstream #2587): expected / ran-out slot on this HT unit.
                        const isExpectedSlot = expectedTray !== null && expectedTray === globalTrayId;
                        const isRanOutSlot = previousTray !== null && previousTray === globalTrayId;
                        // Get cloud preset info if available — LIVE tray_info_idx, i.e. the
                        // advertised profile on a masked slot; the assigned spool's own name
                        // wins ahead of it (see the regular-unit branch above).
                        const cloudInfo = tray?.tray_info_idx ? filamentInfo?.[tray.tray_info_idx] : null;
                        const htSlotId = tray?.id ?? 0;

                        // Fill level fallback chain: Spoolman → Inventory → AMS remain
                        const htTrayTag = (tray?.tray_uuid || tray?.tag_uid || getFallbackSpoolTag(printer.serial_number, ams.id, htSlotId))?.toUpperCase();
                        const htLinkedSpool = htTrayTag ? linkedSpools?.[htTrayTag] : undefined;
                        const htSpoolmanFill = getSpoolmanFillLevel(htLinkedSpool);
                        // Slot-assigned-only spool (upstream PR #1241) — same shape as the regular AMS branch.
                        const htSlotAssignmentForFill = spoolmanEnabled && !spoolmanLoading
                          ? spoolmanSlotAssignments?.find((a) => a.printer_id === printer.id && a.ams_id === ams.id && a.tray_id === htSlotId)
                          : undefined;
                        const htSlotSpoolForFill = htSlotAssignmentForFill
                          ? spoolmanSpools?.find((s) => s.id === htSlotAssignmentForFill.spoolman_spool_id)
                          : undefined;
                        const htSlotSpoolFill = (htSlotSpoolForFill && (htSlotSpoolForFill.label_weight ?? 0) > 0)
                          ? Math.round(Math.max(0, (htSlotSpoolForFill.label_weight ?? 0) - htSlotSpoolForFill.weight_used) / (htSlotSpoolForFill.label_weight ?? 1) * 100)
                          : null;
                        const htInventoryAssignment = onGetAssignment?.(printer.id, ams.id, htSlotId);
                        const htInventoryFill = (() => {
                          const sp = htInventoryAssignment?.spool;
                          if (sp && sp.label_weight > 0 && sp.weight_used != null) {
                            return Math.round(Math.max(0, sp.label_weight - sp.weight_used) / sp.label_weight * 100);
                          }
                          return null;
                        })();
                        // The assigned spool's own figure, 0 % included (no #676 override).
                        const htEffectiveFill = htSpoolmanFill ?? htSlotSpoolFill ?? htInventoryFill ?? (hasFillLevel ? tray.remain : null);
                        const htFillSource = (htSpoolmanFill !== null || htSlotSpoolFill !== null) ? 'spoolman' as const
                          : htInventoryFill !== null ? 'inventory' as const
                          : hasFillLevel ? 'ams' as const
                          : undefined;

                        // The real spool behind an advertised profile (backup-compatibility
                        // policy); null whenever the slot advertises what it actually holds.
                        const htTrayActual = tray?.actual ?? null;

                        // Build filament data for hover card
                        const filamentData = tray?.tray_type ? {
                          vendor: (isBambuLabSpool(tray) ? 'Bambu Lab' : 'Generic') as 'Bambu Lab' | 'Generic',
                          profile: (htSlotSpoolForFill ? [htSlotSpoolForFill.brand, htSlotSpoolForFill.slicer_filament_name?.split('@')[0].trim() || htSlotSpoolForFill.material].filter(Boolean).join(' ').trim() : null)
                            || htInventoryAssignment?.spool?.slicer_filament_name
                            || cloudInfo?.name
                            || tray.tray_sub_brands
                            || tray.tray_type,
                          colorName: resolveMultiColorName(htTrayActual ? (htTrayActual.cols ?? null) : tray.cols)
                            ?? getColorName((htTrayActual?.tray_color ?? tray.tray_color) || '', tray.tray_sub_brands, htTrayActual?.tray_info_idx ?? tray.tray_info_idx),
                          colorHex: (htTrayActual?.tray_color ?? tray.tray_color) || null,
                          kFactor: formatKValue(tray.k),
                          fillLevel: htEffectiveFill,
                          trayUuid: tray.tray_uuid || null,
                          tagUid: tray.tag_uid || null,
                          fillSource: htFillSource,
                          advertised: htTrayActual ? { colorHex: tray.tray_color, profile: tray.tray_info_idx } : null,
                        } : null;

                        // Check if this specific slot is being refreshed
                        const isHtRefreshing = refreshingSlot?.amsId === ams.id &&
                          refreshingSlot?.slotId === htSlotId;

                        // Which print-slot the running job maps to THIS tray (#1762).
                        const activePrintSlotIdx = activeMapping.indexOf(globalTrayId);
                        const activePrintSlotLabel = activePrintSlotIdx >= 0 ? `P${activePrintSlotIdx + 1}` : null;

                        // Slot visual content (goes inside hover card)
                        const blankSpool = isEmpty
                          ? blankSlotSpool(ams.id, htSlotId, getAmsLabel(ams.id, ams.tray.length), emptyKind === 'reset', emptyKind === 'physical' && isDryerSlot(ams, htSlotId))
                          : {};
                        const slotVisual = (
                          <div
                            className={`relative bg-bambu-dark-tertiary rounded p-1 text-center ${isEmpty ? 'opacity-50' : ''} ${
                              isExpectedSlot
                                ? 'ring-2 ring-amber-400 ring-offset-1 ring-offset-bambu-dark animate-pulse'
                                : isRanOutSlot
                                  ? 'ring-2 ring-red-500/60 ring-offset-1 ring-offset-bambu-dark'
                                  : isActive
                                    ? 'ring-2 ring-bambu-green ring-offset-1 ring-offset-bambu-dark'
                                    : ''
                            }`}
                          >
                            {activePrintSlotLabel && (
                              <span
                                aria-label={t('printers.activeJobSlot.ariaLabel', { n: activePrintSlotIdx + 1 })}
                                data-hint={t('printers.activeJobSlot.title', { n: activePrintSlotIdx + 1 })}
                                className="absolute top-0.5 right-0.5 px-1 py-px text-[length:var(--pc-t8,8px)] font-bold text-white bg-bambu-green rounded pointer-events-none leading-none"
                              >
                                {activePrintSlotLabel}
                              </span>
                            )}
                            {isExpectedSlot && (
                              <span
                                aria-label={t('printers.expectedSlot.ariaLabel', { n: 1 })}
                                data-hint={t('printers.expectedSlot.title')}
                                className="absolute top-0.5 left-0.5 px-1 py-px text-[length:var(--pc-t8,8px)] font-bold text-bambu-dark bg-amber-400 rounded pointer-events-none leading-none"
                              >
                                ↓
                              </span>
                            )}
                            {/* Filament color circle with 1-based slot number centered inside */}
                            <FilamentSlotCircle
                              trayColor={htTrayActual?.tray_color ?? tray?.tray_color}
                              trayColors={htTrayActual ? (htTrayActual.cols ?? null) : tray?.cols}
                              ctype={tray?.ctype}
                              trayType={tray?.tray_type}
                              isEmpty={isEmpty}
                              slotNumber={1}
                              emptyKind={emptyKind}
                              pendingColor={blankSpool.assigned?.colorHex}
                            />
                            <div
                              className="text-[length:var(--pc-t9,9px)] text-white font-bold truncate"
                              data-hint={emptyKind === 'reset' ? t('printers.ams.slotUnconfiguredTooltip') : undefined}
                            >
                              {tray?.tray_type || (emptyKind === 'reset' ? t('printers.ams.slotUnconfigured') : '-')}
                            </div>
                            <KValueLine k={filamentData ? tray?.k : null} reserve={anySlotHasKValue} />
                            {/* Fill bar */}
                            <div className="mt-1 h-1.5 bg-black/30 rounded-full overflow-hidden">
                              {htEffectiveFill !== null && htEffectiveFill >= 0 && !isEmpty && (
                                <div
                                  className="h-full rounded-full transition-all"
                                  style={{
                                    width: `${htEffectiveFill}%`,
                                    backgroundColor: getFillBarColor(htEffectiveFill),
                                  }}
                                />
                              )}
                            </div>
                          </div>
                        );

                        return (
                          <div key={ams.id} className="min-w-0 p-2.5 bg-bambu-dark rounded-lg border border-bambu-dark-tertiary/30">
                            {/* Row 1: Label + Nozzle + Drying */}
                            <div className="flex items-center gap-1 mb-2">
                              {/* AMS name - hover to see serial, firmware, and edit friendly name */}
                              <AmsNameHoverCard
                                ams={ams}
                                printerId={printer.id}
                                label={getAmsLabel(ams.id, ams.tray.length)}
                                amsLabels={amsLabels}
                                canEdit={hasPermission('printers:update')}
                                onSaved={refetchAmsLabels}
                              >
                                <span className="text-[length:var(--pc-t10,10px)] text-white font-medium cursor-default select-none block truncate">
                                  {amsLabels?.[ams.id] || getAmsLabel(ams.id, ams.tray.length)}
                                </span>
                              </AmsNameHoverCard>
                              {sideBadge?.kind === 'inlet' ? (
                                <InletBadge
                                  inlet={sideBadge.inlet}
                                  title={t('printers.amsSwitchInletTooltip', { inlet: sideBadge.inlet })}
                                />
                              ) : isDualNozzle && sideBadge?.kind === 'nozzle' ? (
                                <NozzleBadge side={sideBadge.side} />
                              ) : null}
                              {/* Drying button for HT AMS. Screen-only models (P1 series)
                                  keep the control but can't be commanded (#2533). */}
                              {(status.supports_drying || !!status.drying_screen_only) && (ams.module_type === 'n3f' || ams.module_type === 'n3s') && hasPermission('printers:control') && (
                                <div className="relative ml-auto shrink-0">
                                  <button
                                    disabled={!!status.drying_screen_only}
                                    onClick={(e) => {
                                      if (dryingPopoverAmsId === ams.id) {
                                        setDryingPopoverAmsId(null);
                                      } else {
                                        openDryingPopover(ams, e.currentTarget as HTMLElement, isDryingRunning(ams) ? 'status' : 'start', e.detail === 0);
                                      }
                                    }}
                                    className={`flex items-center gap-0.5 px-1 py-0.5 rounded text-[length:var(--pc-t9,9px)] transition-colors ${
                                      isDryingRunning(ams)
                                        ? 'bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400'
                                        : status.drying_screen_only
                                          ? 'bg-bambu-dark-tertiary/30 text-bambu-gray/50 cursor-not-allowed'
                                          : 'bg-bambu-dark-tertiary/50 text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary'
                                    }`}
                                    aria-label={dryingButtonTitle(ams)} data-hint={dryingButtonTitle(ams)}
                                  >
                                    <Flame className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                  </button>
                                </div>
                              )}
                            </div>
                            {/* HT AMS: a parked timer, as on the standard AMS above */}
                            {isDryingParked(ams) && (
                              <div
                                data-testid={`ams-drying-parked-${ams.id}`}
                                data-hint={t('printers.drying.notRunningHint')}
                                className="flex items-center gap-1.5 px-2 py-1 mb-1 bg-bambu-dark-tertiary/30 border border-bambu-dark-tertiary rounded text-[length:var(--pc-t9,9px)] whitespace-nowrap overflow-hidden"
                              >
                                <Hourglass className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] text-bambu-gray shrink-0" />
                                <span className="text-bambu-gray font-medium text-[length:var(--pc-t8,8px)] truncate">{t('printers.drying.notRunning')}</span>
                                {!status.drying_screen_only && (
                                  <button
                                    onClick={() => stopDryingMutation.mutate(ams.id)}
                                    disabled={stopDryingMutation.isPending}
                                    className="ml-auto text-bambu-gray hover:text-white transition-colors disabled:opacity-50 shrink-0"
                                    aria-label={t('printers.drying.stop')} data-hint={t('printers.drying.stop')}
                                  >
                                    <X className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                  </button>
                                )}
                              </div>
                            )}
                            {/* HT AMS drying status bar */}
                            {isDryingRunning(ams) && (
                              <div className="flex items-center gap-1.5 px-2 py-1 mb-1 bg-amber-500/10 border border-amber-500/20 rounded text-[length:var(--pc-t9,9px)] whitespace-nowrap overflow-hidden">
                                <Flame className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] text-amber-600 dark:text-amber-400 shrink-0" />
                                {ams.dry_filament && ams.dry_target_temp != null && (
                                  <span className="text-amber-700/80 dark:text-amber-300/70 text-[length:var(--pc-t8,8px)] truncate">
                                    {t('printers.drying.targetSummary', { filament: ams.dry_filament, temp: ams.dry_target_temp })}
                                  </span>
                                )}
                                <span className="text-amber-700/80 dark:text-amber-300/70 text-[length:var(--pc-t8,8px)] truncate">
                                  {ams.dry_time >= 60
                                    ? `${Math.floor(ams.dry_time / 60)}h ${ams.dry_time % 60}m`
                                    : `${ams.dry_time}m`}
                                </span>
                                {!status.drying_screen_only && (
                                  <button
                                    onClick={() => stopDryingMutation.mutate(ams.id)}
                                    disabled={stopDryingMutation.isPending}
                                    className="ml-auto text-amber-700 dark:text-amber-400 hover:text-amber-900 dark:hover:text-amber-300 transition-colors disabled:opacity-50 shrink-0"
                                    aria-label={t('printers.drying.stop')} data-hint={t('printers.drying.stop')}
                                  >
                                    <X className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                  </button>
                                )}
                              </div>
                            )}
                            {/* Row 2: Slot (left) + Stats (right stacked) */}
                            <div className="flex gap-1.5 max-[550px]:flex-col max-[550px]:items-start">
                              {/* Slot wrapper with menu button, dropdown, and loading overlay */}
                              <div className="relative group flex-1 max-[550px]:w-full">
                                {/* Loading overlay during RFID re-read */}
                                {isHtRefreshing && (
                                  <div className="absolute inset-0 bg-bambu-dark-tertiary/80 rounded flex items-center justify-center z-20">
                                    <RefreshCw className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] text-bambu-green animate-spin" />
                                  </div>
                                )}
                                {/* Menu button - appears on hover, hidden when printer busy */}
                                {status?.state !== 'RUNNING' && (
                                  <button
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      setAmsSlotMenu(
                                        amsSlotMenu?.amsId === ams.id && amsSlotMenu?.slotId === htSlotId
                                          ? null
                                          : { amsId: ams.id, slotId: htSlotId }
                                      );
                                    }}
                                    className="absolute -top-1 -right-1 w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-full flex items-center justify-center can-hover:opacity-0 group-hover:opacity-100 focus-visible:opacity-100 transition-opacity z-10 hover:bg-bambu-dark-tertiary"
                                    aria-label={t('printers.slotOptions')} data-hint={t('printers.slotOptions')}
                                  >
                                    <MoreVertical className="w-[var(--pc-i25,0.625rem)] h-[var(--pc-i25,0.625rem)] text-bambu-gray" />
                                  </button>
                                )}
                                {/* Dropdown menu */}
                                {status?.state !== 'RUNNING' && amsSlotMenu?.amsId === ams.id && amsSlotMenu?.slotId === htSlotId && (
                                  <div className="absolute top-full left-0 mt-1 z-50 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl py-1 min-w-[120px]">
                                    <button
                                      className={`w-full px-3 py-1.5 text-left text-xs flex items-center gap-2 ${
                                        hasPermission('printers:ams_rfid')
                                          ? 'text-white hover:bg-bambu-dark-tertiary'
                                          : 'text-bambu-gray/50 cursor-not-allowed'
                                      }`}
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        if (!hasPermission('printers:ams_rfid')) return;
                                        refreshAmsSlotMutation.mutate({ amsId: ams.id, slotId: htSlotId });
                                        setAmsSlotMenu(null);
                                      }}
                                      disabled={isHtRefreshing || !hasPermission('printers:ams_rfid')}
                                      data-hint={!hasPermission('printers:ams_rfid') ? t('printers.permission.noAmsRfid') : undefined}
                                    >
                                      <RefreshCw className={`w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] ${isHtRefreshing ? 'animate-spin' : ''}`} />
                                      {t('printers.rfid.reread')}
                                    </button>
                                    <button
                                      className={`w-full px-3 py-1.5 text-left text-xs flex items-center gap-2 ${
                                        hasPermission('printers:control')
                                          ? 'text-white hover:bg-bambu-dark-tertiary'
                                          : 'text-bambu-gray/50 cursor-not-allowed'
                                      }`}
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        if (!hasPermission('printers:control')) return;
                                        startAmsSlotLoad(ams.id, htSlotId);
                                        setAmsSlotMenu(null);
                                      }}
                                      disabled={amsLoadMutation.isPending || !hasPermission('printers:control')}
                                      data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : undefined}
                                    >
                                      <ArrowDownToLine className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                      {amsLoadMutation.isPending ? t('printers.ams.loading') : t('printers.ams.load')}
                                    </button>
                                    <button
                                      className={`w-full px-3 py-1.5 text-left text-xs flex items-center gap-2 ${
                                        hasPermission('printers:control')
                                          ? 'text-white hover:bg-bambu-dark-tertiary'
                                          : 'text-bambu-gray/50 cursor-not-allowed'
                                      }`}
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        if (!hasPermission('printers:control')) return;
                                        amsUnloadMutation.mutate(globalTrayId);
                                        setAmsSlotMenu(null);
                                      }}
                                      disabled={amsUnloadMutation.isPending || !hasPermission('printers:control')}
                                      data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : undefined}
                                    >
                                      <ArrowUpFromLine className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                                      {amsUnloadMutation.isPending ? t('printers.ams.unloading') : t('printers.ams.unload')}
                                    </button>
                                  </div>
                                )}
                                {/* Hover card wraps only the visual content */}
                                {filamentData ? (
                                  <FilamentHoverCard
                                    data={filamentData}
                                    spoolman={{
                                      enabled: spoolmanEnabled,
                                      // #1457: slot assignment outranks tag-link (see top-level slot block).
                                      linkedSpoolId: htSlotAssignmentForFill?.spoolman_spool_id
                                        ?? (htTrayTag ? linkedSpools?.[htTrayTag]?.id : undefined),
                                      spoolmanUrl,
                                      syncMode: spoolmanSyncMode,
                                      onLinkSpool: (spoolmanEnabled && !htSlotAssignmentForFill && !htInventoryAssignment) ? () => {
                                        const linkTag = (filamentData.trayUuid || filamentData.tagUid || getFallbackSpoolTag(printer.serial_number, ams.id, htSlotId)).toUpperCase();
                                        setLinkSpoolModal({
                                          tagUid: filamentData.tagUid || linkTag,
                                          trayUuid: filamentData.trayUuid || '',
                                          printerId: printer.id,
                                          amsId: ams.id,
                                          trayId: htSlotId,
                                        });
                                      } : undefined,
                                      onUnlinkSpool: htLinkedSpool?.id ? () => unlinkSpoolMutation.mutate(htLinkedSpool.id) : undefined,
                                    }}
                                    inventory={(() => {
                                      // Spoolman-mode inventory branch (upstream PR #1241).
                                      if (spoolmanEnabled) {
                                        if (spoolmanLoading) return undefined;
                                        const spoolmanSpool = htSlotSpoolForFill;
                                        return {
                                          assignedSpool: spoolmanSpool ? {
                                            id: spoolmanSpool.id,
                                            material: spoolmanSpool.material,
                                            brand: spoolmanSpool.brand ?? null,
                                                // A synthesized name is the spool's subtype, not a colour: it must
                                                // not outrank the catalogue answer on the card.
                                                color_name: spoolmanSpool.color_name_is_synthesized ? null : (spoolmanSpool.color_name ?? null),
                                                // The spool's own swatch (upstream #2967). Spoolman carries the
                                                // extra stops but no effect field, so those rolls gradient and never shimmer.
                                                subtype: spoolmanSpool.subtype ?? null,
                                                rgba: spoolmanSpool.rgba ?? null,
                                                extra_colors: spoolmanSpool.extra_colors ?? null,
                                                effect_type: spoolmanSpool.effect_type ?? null,
                                            remainingWeightGrams: spoolmanSpool.label_weight
                                              ? Math.max(0, Math.round(spoolmanSpool.label_weight - spoolmanSpool.weight_used))
                                              : undefined,
                                            displayName: formatSpoolDisplayName(spoolmanSpool, effectiveSpoolTemplate),
                                          } : null,
                                          onAssignSpool: () => setAssignSpoolModal({
                                            printerId: printer.id,
                                            amsId: ams.id,
                                            trayId: htSlotId,
                                            trayInfo: {
                                              type: tray?.tray_type || filamentData.profile,
                                              material: tray?.tray_type ?? undefined,
                                              profile: filamentData.profile,
                                              color: filamentData.colorHex || '',
                                              location: getAmsLabel(ams.id, ams.tray.length),
                                            },
                                            currentSpool: spoolmanSpool ? {
                                              id: spoolmanSpool.id,
                                              displayName: formatSpoolDisplayName(spoolmanSpool, effectiveSpoolTemplate),
                                              source: 'spoolman',
                                            } : undefined,
                                          }),
                                          onUnassignSpool: spoolmanSpool ? () => onUnassignSpoolmanSpool?.(spoolmanSpool.id) : undefined,
                                        };
                                      }
                                      if (inventoryModeUnknown) return { assignedSpool: null, unavailableReason: t('inventory.inventoryModeUnknownAssign') };
                                      if (spoolmanUnreachable) return { assignedSpool: null, unavailableReason: t('inventory.spoolmanUnreachableAssign') };
                                      const assignment = onGetAssignment?.(printer.id, ams.id, htSlotId);
                                      return {
                                        assignedSpool: assignment?.spool ? {
                                          id: assignment.spool.id,
                                          material: assignment.spool.material,
                                          brand: assignment.spool.brand,
                                          color_name: assignment.spool.color_name,
                                          // The spool's own swatch (upstream #2967).
                                          subtype: assignment.spool.subtype ?? null,
                                          rgba: assignment.spool.rgba ?? null,
                                          extra_colors: assignment.spool.extra_colors ?? null,
                                          effect_type: assignment.spool.effect_type ?? null,
                                          remainingWeightGrams: Math.max(0, Math.round(assignment.spool.label_weight - assignment.spool.weight_used)),
                                          displayName: formatSpoolDisplayName(assignment.spool, effectiveSpoolTemplate),
                                        } : null,
                                        onAssignSpool: filamentData.vendor !== 'Bambu Lab' ? () => setAssignSpoolModal({
                                          printerId: printer.id,
                                          amsId: ams.id,
                                          trayId: htSlotId,
                                          trayInfo: {
                                            type: tray?.tray_type || filamentData.profile,
                                            material: tray?.tray_type ?? undefined,
                                            profile: filamentData.profile,
                                            color: filamentData.colorHex || '',
                                            location: getAmsLabel(ams.id, ams.tray.length),
                                          },
                                          currentSpool: assignment?.spool ? {
                                            id: assignment.spool.id,
                                            displayName: formatSpoolDisplayName(assignment.spool, effectiveSpoolTemplate),
                                            source: 'inventory',
                                          } : undefined,
                                        }) : undefined,
                                        onUnassignSpool: assignment && filamentData.vendor !== 'Bambu Lab' ? () => onUnassignSpool?.(printer.id, ams.id, htSlotId) : undefined,
                                        ...rfidTagActions(assignment, tray, ams.id, htSlotId, getAmsLabel(ams.id, ams.tray.length)),
                                      };
                                    })()}
                                    configureSlot={{
                                      enabled: hasPermission('printers:control'),
                                      onConfigure: () => setConfigureSlotModal({
                                        amsId: ams.id,
                                        trayId: htSlotId,
                                        trayCount: ams.tray.length,
                                        trayType: tray?.tray_type || undefined,
                                        trayColor: tray?.tray_color || undefined,
                                        traySubBrands: tray?.tray_sub_brands || undefined,
                                        trayInfoIdx: tray?.tray_info_idx || undefined,
                                        extruderId: mappedExtruderId,
                                        caliIdx: tray?.cali_idx,
                                      }),
                                    }}
                                  >
                                    {slotVisual}
                                  </FilamentHoverCard>
                                ) : (
                                  <EmptySlotHoverCard
                                    emptyKind={emptyKind}
                                    {...blankSpool}
                                    configureSlot={{
                                      enabled: hasPermission('printers:control'),
                                      onConfigure: () => setConfigureSlotModal({
                                        amsId: ams.id,
                                        trayId: htSlotId,
                                        trayCount: ams.tray.length,
                                        extruderId: mappedExtruderId,
                                      }),
                                    }}
                                  >
                                    {slotVisual}
                                  </EmptySlotHoverCard>
                                )}
                              </div>
                              {/* Stats stacked vertically: Temp on top, Humidity below */}
                              {(ams.humidity != null || ams.temp != null) && (
                                <div className="flex flex-col justify-center gap-1 shrink-0 max-[550px]:w-full">
                                  {ams.temp != null && (
                                    <TemperatureIndicator
                                      temp={ams.temp}
                                      goodThreshold={amsThresholds?.tempGood}
                                      fairThreshold={amsThresholds?.tempFair}
                                      onClick={() => setAmsHistoryModal({
                                        amsId: ams.id,
                                        amsLabel: getAmsLabel(ams.id, ams.tray.length),
                                        mode: 'temperature',
                                      })}
                                      compact
                                    />
                                  )}
                                  {ams.humidity != null && (
                                    <HumidityIndicator
                                      humidity={ams.humidity}
                                      goodThreshold={amsThresholds?.humidityGood}
                                      fairThreshold={amsThresholds?.humidityFair}
                                      onClick={() => setAmsHistoryModal({
                                        amsId: ams.id,
                                        amsLabel: getAmsLabel(ams.id, ams.tray.length),
                                        mode: 'humidity',
                                      })}
                                      compact
                                    />
                                  )}
                                </div>
                              )}
                            </div>
                          </div>
                        );
                      })}
                      </div>
                    )}

                    {/* External spool(s): a row of their own, one compact tile */}
                      {status.vt_tray.length > 0 && showExternalSpool && (() => {
                        // A direct rack: one input per PrintTool, Ext-1..Ext-N in PrintTool order.
                        const shownExternals = trayLayout.directRack
                          ? externalsByPrintTool(status.vt_tray.map(tray => ({ ...tray, id: tray.id ?? EXTERNAL_DEPUTY_ID })))
                          : [...status.vt_tray].sort((a, b) => (a.id ?? EXTERNAL_DEPUTY_ID) - (b.id ?? EXTERNAL_DEPUTY_ID));
                        // The label an input has without a person's name (#3874).
                        const defaultExternalLabel = (trayId: number) => trayLayout.directRack
                          ? externalLabel(trayId)
                          : isDualNozzle
                            ? (trayId === 254 ? t('printers.extL') : t('printers.extR'))
                            : t('printers.external');
                        // The header names the named inputs: one tile – its name; several –
                        // "Ext · Ext-R: Dryer", the full text as the hint when it is cut.
                        const namedExternals = shownExternals.flatMap((vt) => {
                          const trayId = vt.id ?? EXTERNAL_DEPUTY_ID;
                          const name = externalInputName(externalInputs, trayId);
                          if (!name) return [];
                          return [shownExternals.length === 1 ? name : t('printers.externalInputSettings.namedSlot', { label: defaultExternalLabel(trayId), name })];
                        });
                        const externalHeader = shownExternals.length === 1 && namedExternals.length === 1
                          ? namedExternals[0]
                          : [t('printers.external'), ...namedExternals].join(' · ');
                        const canEditExternalInputs = hasPermission('printers:update');
                        return (
                        <div className={`max-w-full min-w-0 p-2.5 bg-bambu-dark rounded-lg border border-bambu-dark-tertiary/30 ${trayLayout.directRack ? 'w-full' : status.vt_tray.length === 1 ? 'w-[calc(var(--pc-i4,1rem)*6)]' : 'w-[calc(var(--pc-i4,1rem)*10)]'}`}>
                          <div className="flex items-center justify-center gap-1 mb-2 min-w-0">
                            <span
                              className="min-w-0 truncate text-[length:var(--pc-t10,10px)] text-white font-medium"
                              data-testid="external-header"
                              data-hint={namedExternals.length > 0 ? externalHeader : undefined}
                            >
                              {externalHeader}
                            </span>
                            {canEditExternalInputs && (
                              <button
                                type="button"
                                onClick={(e) => { e.stopPropagation(); setExternalInputEditorOpen(true); }}
                                className="shrink-0 p-0.5 text-bambu-gray hover:text-white rounded"
                                aria-label={t('printers.externalInputSettings.edit')}
                                data-hint={t('printers.externalInputSettings.edit')}
                                data-testid="external-input-settings-edit"
                              >
                                <Pencil className="w-[var(--pc-i25,0.625rem)] h-[var(--pc-i25,0.625rem)]" />
                              </button>
                            )}
                          </div>
                          {externalInputEditorOpen && canEditExternalInputs && (
                            <ExternalInputSettingsModal
                              printerId={printer.id}
                              inputs={shownExternals.map((vt) => ({ trayId: vt.id ?? EXTERNAL_DEPUTY_ID, defaultLabel: defaultExternalLabel(vt.id ?? EXTERNAL_DEPUTY_ID) }))}
                              settings={externalInputs}
                              onClose={() => setExternalInputEditorOpen(false)}
                            />
                          )}
                          <div className={`grid ${trayLayout.directRack ? 'grid-cols-[repeat(auto-fill,minmax(calc(var(--pc-i4,1rem)*3),1fr))]' : status.vt_tray.length > 1 ? 'grid-cols-2' : 'grid-cols-1'} gap-1.5`}>
                            {shownExternals.map((extTray) => renderExternalTile(extTray))}
                          </div>
                        </div>
                        );
                      })()}
                  </div>
                </div>
              );
            })()}

            {/* Scheduled drying — what waits, runs or was missed, and the rules */}
            {viewMode === 'expanded' && <ScheduledDryingStrip printerId={printer.id} />}
          </>
        )}

        {/* The plate gate outlives the power (upstream #2864): with Auto Power
            Off a finished printer is off with its gate still up, and clearing
            sends nothing to the printer. The live-status body above renders
            nothing without a connection, so the answer gets its own slot. */}
        {printer.is_active !== false && !status?.connected && plateClearButtons}
        {!status?.connected && refillPlatesButton}

        {/* The Panda Breath keeps running with the printer off, so its tile
            stays reachable on the card of a printer that is not connected (upstream #1466). */}
        {!status?.connected && viewMode === 'expanded' && status?.panda_breath && (
          <div className="flex items-stretch gap-1.5 mt-3">
            <PandaBreathTile
              printerId={printer.id}
              panda={status.panda_breath}
              canControl={hasPermission('printers:control')}
            />
          </div>
        )}

        {/* Smart Plug Controls - hidden in compact mode */}
        {smartPlug && viewMode === 'expanded' && (
          <div className="mt-4 pt-4 border-t border-bambu-dark-tertiary">
            <div className="flex items-center gap-3">
              {/* Plug name and status */}
              <div className="flex items-center gap-2 min-w-0">
                <Zap className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] text-bambu-gray flex-shrink-0" />
                <span className="text-sm text-white truncate">{smartPlug.name}</span>
                {/* This is where power gets switched, so this is where a dead
                    radio explains a button that does nothing. */}
                {smartPlug.plug_type === 'zigbee' && <ZigbeeStatusBadge variant="dot" />}
                {plugStatus && (
                  <span
                    className={`text-xs px-1.5 py-0.5 rounded flex-shrink-0 ${
                      plugStatus.state === 'ON'
                        ? 'bg-bambu-green/20 text-bambu-green'
                        : plugStatus.state === 'OFF'
                        ? 'bg-red-100 dark:bg-red-500/20 text-red-700 dark:text-red-400'
                        : 'bg-bambu-gray/20 text-bambu-gray'
                    }`}
                  >
                    {plugStatus.state || '?'}
                    {plugStatus.state === 'ON' && plugStatus.energy?.power != null && (
                      <span className="text-yellow-700 dark:text-yellow-400 ml-1.5">· {Math.round(plugStatus.energy.power)}W</span>
                    )}
                  </span>
                )}
              </div>

              {/* Spacer */}
              <div className="flex-1" />

              {/* Power buttons */}
              <div className="flex items-center gap-1">
                {/* The history belongs where the plug already is: this row
                    already says what it is drawing right now. */}
                <button
                  onClick={() => setPlugPowerHistoryOpen(true)}
                  data-hint={t('smartPlugs.powerHistory.open')}
                  aria-label={t('smartPlugs.powerHistory.open')}
                  className="p-1.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary transition-colors"
                >
                  <LineChart className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                </button>
                <button
                  onClick={() => setShowPowerOnConfirm(true)}
                  disabled={powerControlMutation.isPending || plugStatus?.state === 'ON'}
                  className={`px-2 py-1 text-xs rounded transition-colors flex items-center gap-1 ${
                    !hasPermission('smart_plugs:control')
                      ? 'bg-bambu-dark text-bambu-gray/50 cursor-not-allowed'
                      : plugStatus?.state === 'ON'
                        ? 'bg-bambu-green text-white'
                        : 'bg-bambu-dark text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary'
                  }`}
                  {...refusedBy(hasPermission('smart_plugs:control') ? null : t('printers.permission.noSmartPlugControl'))}
                >
                  <Power className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  {t('printers.plugOn')}
                </button>
                <button
                  onClick={() => setShowPowerOffConfirm(true)}
                  disabled={powerControlMutation.isPending || plugStatus?.state === 'OFF'}
                  className={`px-2 py-1 text-xs rounded transition-colors flex items-center gap-1 ${
                    !hasPermission('smart_plugs:control')
                      ? 'bg-bambu-dark text-bambu-gray/50 cursor-not-allowed'
                      : plugStatus?.state === 'OFF'
                        ? 'bg-red-500/30 text-red-400'
                        : 'bg-bambu-dark text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary'
                  }`}
                  {...refusedBy(hasPermission('smart_plugs:control') ? null : t('printers.permission.noSmartPlugControl'))}
                >
                  <PowerOff className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  {t('printers.plugOff')}
                </button>
              </div>

              {/* Auto-off toggle */}
              <div className="flex items-center gap-2 flex-shrink-0">
                <span className={`text-xs hidden sm:inline ${smartPlug.auto_off_executed ? 'text-bambu-green' : 'text-bambu-gray'}`}>
                  {smartPlug.auto_off_executed ? t('printers.autoOffDone') : t('printers.autoOff')}
                </span>
                {/* Saved as a plug setting, so it needs smart_plugs:update like
                    any other edit, not smart_plugs:control. */}
                <button
                  onClick={() => toggleAutoOffMutation.mutate(!smartPlug.auto_off)}
                  disabled={toggleAutoOffMutation.isPending || smartPlug.auto_off_executed}
                  aria-label={smartPlug.auto_off_executed ? t('printers.autoOffExecuted') : t('printers.autoOffAfterPrint')} data-hint={smartPlug.auto_off_executed ? t('printers.autoOffExecuted') : t('printers.autoOffAfterPrint')}
                  className={`relative w-9 h-5 rounded-full transition-colors flex-shrink-0 ${
                    !hasPermission('smart_plugs:update')
                      ? 'bg-bambu-dark-tertiary/50 cursor-not-allowed'
                      : smartPlug.auto_off_executed
                        ? 'bg-bambu-green/50 cursor-not-allowed'
                        : smartPlug.auto_off ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
                  }`}
                  {...refusedBy(hasPermission('smart_plugs:update') ? null : t('smartPlugs.permission.noUpdate'))}
                >
                  <span
                    className={`absolute top-[2px] left-[2px] w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] bg-white rounded-full transition-transform ${
                      smartPlug.auto_off || smartPlug.auto_off_executed ? 'translate-x-4' : 'translate-x-0'
                    }`}
                  />
                </button>
              </div>
            </div>

            {/* HA entity buttons row */}
            {scriptPlugs && scriptPlugs.length > 0 && (
              <div className="flex items-center gap-2 mt-2 pt-2 border-t border-bambu-dark-tertiary/50">
                <Home className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] text-blue-600 dark:text-blue-400 flex-shrink-0" />
                <span className="text-xs text-bambu-gray">HA:</span>
                <div className="flex flex-wrap gap-1">
                  {scriptPlugs.map(script => {
                    const isScript = script.ha_entity_id?.startsWith('script.');
                    return (
                      <button
                        key={script.id}
                        onClick={() => {
                          if (isScript) {
                            runScriptMutation.mutate({ id: script.id, action: 'on' });
                          } else {
                            setHaToggleConfirm(script);
                          }
                        }}
                        // Runs through the plug's /control, which needs smart_plugs:control.
                        disabled={runScriptMutation.isPending}
                        data-hint={
                          isScript
                            ? t('printers.haRunEntity', { entity: script.ha_entity_id })
                            : t('printers.haToggleEntity', { entity: script.ha_entity_id })
                        }
                        className="px-2 py-0.5 text-xs bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-400 hover:bg-blue-500/30 rounded transition-colors flex items-center gap-1 disabled:opacity-50 disabled:cursor-not-allowed aria-disabled:opacity-50 aria-disabled:cursor-not-allowed"
                        {...refusedBy(hasPermission('smart_plugs:control') ? null : t('printers.permission.noSmartPlugControl'))}
                      >
                        <Play className="w-[var(--pc-i25,0.625rem)] h-[var(--pc-i25,0.625rem)]" />
                        {script.name}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}

        {/* This printer's own sensors — an enclosure probe, a door contact.
            Below the plug because both answer "what is around the machine",
            and a sensor bound to a PLACE is deliberately not here: it already
            shows on that group's header, and repeating it on every card in the
            room would claim the enclosure reads what the room reads. Expanded
            only, like the plug row above it. */}
        {viewMode === 'expanded' && <PrinterConditions printerId={printer.id} />}
        {viewMode === 'expanded' && <PrinterHASensorRow printerId={printer.id} />}

        {/* On S cards the queue state and archive counters share one footer.
            The two destinations remain sibling links, never nested links.
            M and L cards show the queue state under the print's cover; it
            comes down here only when that block is not drawn (offline or
            in maintenance). */}
        <div className={compact && (printerQueue || hasPermission('queue:read')) ? 'flex items-center gap-2 pt-2 mt-2 border-t border-bambu-dark-tertiary' : undefined}>
          {(compact || printer.is_active === false || !status?.connected) && (
            <QueueStateBadge printerId={printer.id} bordered={!compact} />
          )}
          {printerQueue && (
            <RouterLink
              to={`/archives?printer=${printer.id}`}
              className={`${compact ? 'min-w-0 flex-1 truncate' : 'block pt-2 mt-2 border-t border-bambu-dark-tertiary'} text-xs text-bambu-gray hover:text-white transition-colors ${compactDim}`}
              data-hint={t('queueCard.footer.viewArchivesTitle')}
            >
              {t('queueCard.footer.pending', { count: printerQueue.pending_count })}
              {' \u00B7 '}
              {t('queueCard.footer.done', { count: printerQueue.completed_count })}
              {printerQueue.failed_count > 0 && <>{' \u00B7 '}{t('queueCard.footer.failed', { count: printerQueue.failed_count })}</>}
              {printerQueue.cancelled_count > 0 && <>{' \u00B7 '}{t('queueCard.footer.cancelled', { count: printerQueue.cancelled_count })}</>}
            </RouterLink>
          )}
        </div>

        {/* Connection Info & Actions - hidden in compact mode */}
        {viewMode === 'expanded' && (
          <div className="mt-2 pt-4 border-t border-bambu-dark-tertiary flex items-center justify-end gap-2 flex-wrap">
              {/* Chamber Light */}
              <Button
                variant="secondary"
                size="sm"
                onClick={() => chamberLightMutation.mutate(!status?.chamber_light)}
                disabled={!status?.connected || chamberLightMutation.isPending || !hasPermission('printers:control')}
                aria-label={!hasPermission('printers:control') ? t('printers.permission.noControl') : (status?.chamber_light ? t('printers.chamberLightOff') : t('printers.chamberLightOn'))} data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : (status?.chamber_light ? t('printers.chamberLightOff') : t('printers.chamberLightOn'))}
                className={status?.chamber_light ? '!border-yellow-500 !text-yellow-700 dark:!text-yellow-400 hover:!bg-yellow-500/20' : ''}
              >
                <ChamberLight on={status?.chamber_light ?? false} className={`w-[var(--pc-i5,1.25rem)] h-[var(--pc-i5,1.25rem)] ${status?.chamber_light ? 'text-yellow-400' : ''}`} />
              </Button>
              {/* Camera: the icon opens it the way this browser last chose;
                  the caret offers both and remembers the pick (audit D9 b). */}
              <div className="inline-flex rounded-md">
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => openCamera(cameraViewMode)}
                  disabled={!status?.connected || !hasPermission('camera:view')}
                  aria-label={!hasPermission('camera:view') ? t('printers.permission.noCamera') : (cameraViewMode === 'embedded' ? t('printers.openCameraOverlay') : t('printers.openCameraWindow'))} data-hint={!hasPermission('camera:view') ? t('printers.permission.noCamera') : (cameraViewMode === 'embedded' ? t('printers.openCameraOverlay') : t('printers.openCameraWindow'))}
                  className="!rounded-r-none !border-r-0"
                >
                  <Video className="w-[var(--pc-i5,1.25rem)] h-[var(--pc-i5,1.25rem)]" />
                </Button>
                <CardActionMenu
                  label={t('printers.cameraViewModeMenu')}
                  title={t('printers.cameraViewModeMenu')}
                  disabled={!status?.connected || !hasPermission('camera:view')}
                  width="max-content"
                  estimatedHeight={96}
                  triggerClassName="inline-flex items-center justify-center font-medium transition-colors focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-offset-bambu-dark disabled:opacity-50 disabled:cursor-not-allowed border border-bambu-dark-tertiary bg-bambu-dark-tertiary hover:bg-bambu-gray-dark text-white focus:ring-bambu-gray text-sm min-h-[44px] md:min-h-0 py-1.5 px-1.5 rounded-r-lg"
                  icon={<ChevronDown className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />}
                >
                  {(close) => (
                    <>
                      {cameraViewModes().map((mode) => (
                        <CardActionMenuItem
                          key={mode}
                          onSelect={() => {
                            close();
                            onCameraViewModeChange?.(mode);
                            openCamera(mode);
                          }}
                        >
                          <Check className={`w-4 h-4 ${cameraViewMode === mode ? 'text-bambu-green' : 'invisible'}`} />
                          {mode === 'window' ? t('settings.newWindow') : t('settings.embeddedOverlay')}
                        </CardActionMenuItem>
                      ))}
                    </>
                  )}
                </CardActionMenu>
              </div>
              {/* Split button: main part toggles detection, chevron opens modal */}
              <div className={`inline-flex rounded-md ${printer.plate_detection_enabled ? 'ring-1 ring-green-500' : ''}`}>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={handleTogglePlateDetection}
                  disabled={!status?.connected || plateDetectionMutation.isPending || !hasPermission('printers:update')}
                  aria-label={!hasPermission('printers:update') ? t('printers.plateDetection.noPermission') : (printer.plate_detection_enabled ? t('printers.plateDetection.enabledClick') : t('printers.plateDetection.disabledClick'))} data-hint={!hasPermission('printers:update') ? t('printers.plateDetection.noPermission') : (printer.plate_detection_enabled ? t('printers.plateDetection.enabledClick') : t('printers.plateDetection.disabledClick'))}
                  className={`!rounded-r-none !border-r-0 ${printer.plate_detection_enabled ? "!border-green-500 !text-green-700 dark:!text-green-400 hover:!bg-green-500/20" : ""}`}
                >
                  {plateDetectionMutation.isPending ? (
                    <Loader2 className="w-[var(--pc-i5,1.25rem)] h-[var(--pc-i5,1.25rem)] animate-spin" />
                  ) : (
                    <ScanSearch className="w-[var(--pc-i5,1.25rem)] h-[var(--pc-i5,1.25rem)]" />
                  )}
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={handleOpenPlateManagement}
                  disabled={!status?.connected || isCheckingPlate || !hasPermission('printers:update')}
                  aria-label={!hasPermission('printers:update') ? t('printers.plateDetection.noPermission') : t('printers.plateDetection.manageCalibration')} data-hint={!hasPermission('printers:update') ? t('printers.plateDetection.noPermission') : t('printers.plateDetection.manageCalibration')}
                  className={`!rounded-l-none !px-1.5 ${printer.plate_detection_enabled ? "!border-green-500 !text-green-700 dark:!text-green-400 hover:!bg-green-500/20" : ""}`}
                >
                  {isCheckingPlate ? (
                    <Loader2 className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] animate-spin" />
                  ) : (
                    <ChevronDown className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)]" />
                  )}
                </Button>
              </div>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => setShowFileManager(true)}
                disabled={!isConnected || !hasPermission('printers:files')}
                data-hint={!hasPermission('printers:files') ? t('printers.permission.noFiles') : t('printers.browseFiles')}
              >
                <HardDrive className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                {t('printers.files')}
              </Button>
              {/* Fill this printer's queue from the library. Gated on
                  `queue:create`, not on the neighbouring Print button's
                  `printers:control` + not-RUNNING: printing is exactly when you
                  load the queue, and it queues rather than prints. Icon only,
                  matching the same control on the queue cards. */}
              {hasPermission('queue:create') && (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setPickerOpen(true)}
                  data-hint={t('libraryPicker.open')}
                  aria-label={t('libraryPicker.open')}
                >
                  <ListPlus className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                </Button>
              )}
              {isConnected && status?.state !== 'RUNNING' && status?.state !== 'PAUSE' && (
                <Button
                  size="sm"
                  onClick={() => setShowUploadForPrint(true)}
                  disabled={!hasPermission('printers:control')}
                  data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : t('common.print')}
                  className="!bg-bambu-green hover:!bg-bambu-green/80 !text-white"
                >
                  <PrinterIcon className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)]" />
                  {t('common.print')}
                </Button>
              )}
          </div>
        )}
      </CardContent>

      {/* File Manager Modal */}
      {showFileManager && (
        <FileManagerModal
          printerId={printer.id}
          printerName={printer.name}
          onClose={() => setShowFileManager(false)}
        />
      )}

      {/* Upload for Print Modal */}
      {showUploadForPrint && (
        <FileUploadModal
          folderId={null}
          onClose={() => setShowUploadForPrint(false)}
          onUploadComplete={() => {}}
          autoUpload
          accept=".3mf"
          validateFile={(file) => {
            // Same one rule as the three drop zones — this was a fourth copy of
            // it, and the ``accept=".gcode,.3mf"`` beside it offered the raw
            // .gcode the backend refuses.
            const rejection = dropRejectionFor(file.name);
            if (rejection) return t(dropRejectionKey(rejection), { filename: file.name });
          }}
          onFileUploaded={(uploadedFile) => {
            // ⚠️ Content, not name: a plain model .3mf passes the picker and
            // would otherwise be sent to the printer unprintable.
            if (!isPrintable(uploadedFile)) {
              if (uploadedFile.outcome === 'created') api.deleteLibraryFile(uploadedFile.id).catch(() => {});
              return t('printers.dropNoGcodeInside', { filename: uploadedFile.filename });
            }
            // Check printer compatibility if sliced_for_model is available in metadata
            const slicedFor = (uploadedFile.metadata as Record<string, unknown>)?.sliced_for_model as string | undefined;
            const printerModel = status?.effective_model || mapModelCode(printer.model);
            if (slicedFor && modelCompatibility(slicedFor, printerModel, modelMatrix?.models) === 'incompatible') {
              if (uploadedFile.outcome === 'created') api.deleteLibraryFile(uploadedFile.id).catch(() => {});
              return t('printers.incompatibleFile', 'This file was sliced for {{slicedFor}}, but this printer is a {{printerModel}}', { slicedFor, printerModel });
            }
            setPrintAfterUpload({ id: uploadedFile.id, filename: uploadedFile.filename, created: uploadedFile.outcome === 'created' });
          }}
        />
      )}

      {/* Print Modal (after upload) — Direct-Print flow: the upload is transient,
          so the library row + disk file get deleted after the print dispatches
          (upstream #730 / #1682b695). Every other api.printLibraryFile caller
          (File Manager Print, Project Detail Print) leaves the flag unset. Only
          a row this upload created is transient: one the library already held
          (the same content already there, or a row whose stored copy had gone
          missing and that the upload put back) stays. The print door refuses
          the removal without library:delete_own / delete_all (#3880); the
          upload is the user's own, so either right is enough, and without them
          the file stays. */}
      {printAfterUpload && (
        <PrintModal
          mode="reprint"
          libraryFileId={printAfterUpload.id}
          archiveName={printAfterUpload.filename}
          initialSelectedPrinterIds={[printer.id]}
          onClose={() => setPrintAfterUpload(null)}
          onSuccess={() => setPrintAfterUpload(null)}
          cleanupLibraryAfterDispatch={
            printAfterUpload.created && (hasPermission('library:delete_own') || hasPermission('library:delete_all'))
          }
        />
      )}

      {pickerOpen && (
        <LibraryPickerModal
          printerModel={printer.model}
          targetName={printer.name}
          onCancel={() => setPickerOpen(false)}
          onConfirm={(files) => {
            setPickerOpen(false);
            setDroppedForQueue(files);
          }}
        />
      )}

      {droppedForQueue && (
        <QueueSequencer
          files={droppedForQueue}
          // The card IS the printer, so the run is pinned to it — shown in the
          // dialog and not untickable, rather than hidden.
          initialSelectedPrinterIds={[printer.id]}
          lockPrinterSelection
          lockDispatchMode
          onDone={() => {
            setDroppedForQueue(null);
            invalidateQueueViews(queryClient);
          }}
        />
      )}

      {/* MQTT Debug Modal */}
      {showMQTTDebug && (
        <MQTTDebugModal
          printerId={printer.id}
          printerName={printer.name}
          onClose={() => setShowMQTTDebug(false)}
        />
      )}

      {/* Calibration Modal */}
      {showCalibration && (
        <CalibrationModal
          printerId={printer.id}
          printerName={printer.name}
          printerModel={printer.model}
          onClose={() => setShowCalibration(false)}
        />
      )}

      {showMacrosMenu && (
        <MacrosPanel
          printer={printer}
          macroExecuting={status?.macro_executing ?? null}
          onClose={() => setShowMacrosMenu(false)}
        />
      )}

      {showPrinterInfo && (
        <PrinterInfoModal
          printer={printer}
          status={status}
          totalPrintHours={maintenanceInfo?.total_print_hours}
          onClose={closePrinterInfo}
        />
      )}

      {showDiagnostic && (
        <ConnectionDiagnosticModal
          printerId={printer.id}
          printerName={printer.name}
          onClose={() => setShowDiagnostic(false)}
        />
      )}

      {/* Plate Check Result Modal */}
      {plateCheckResult && (
        <Modal
          onClose={() => closePlateCheckModal()}
          labelledBy={plateCheckHeadingId}
          header={
            <>
              {plateCheckResult.needs_calibration ? (
                <ScanSearch className="w-[var(--pc-i5,1.25rem)] h-[var(--pc-i5,1.25rem)] text-blue-500" />
              ) : plateCheckResult.is_empty ? (
                <CheckCircle className="w-[var(--pc-i5,1.25rem)] h-[var(--pc-i5,1.25rem)] text-green-500" />
              ) : (
                <XCircle className="w-[var(--pc-i5,1.25rem)] h-[var(--pc-i5,1.25rem)] text-yellow-500" />
              )}
              <h2 id={plateCheckHeadingId} className="text-lg font-semibold text-white">
                {t('printers.plateDetection.title')}
              </h2>
              {plateCheckResult.reference_count !== undefined && plateCheckResult.max_references && (
                <span className="text-xs text-bambu-gray bg-bambu-dark-tertiary px-2 py-1 rounded">
                  {t('printers.plateDetection.refsCount', { count: plateCheckResult.reference_count, max: plateCheckResult.max_references })}
                </span>
              )}
            </>
          }
          size="lg"
        >
          <div className="p-4 space-y-4">
            {plateCheckResult.needs_calibration ? (
              <>
                <div className="p-3 rounded-lg bg-blue-100 dark:bg-blue-500/20 border border-blue-300 dark:border-blue-500/50">
                  <p className="font-medium text-blue-700 dark:text-blue-400">
                    {t('printers.plateDetection.calibrationRequired')}
                  </p>
                  <p className="text-sm text-bambu-gray mt-1" dangerouslySetInnerHTML={{ __html: t('printers.plateDetection.calibrationInstructions') }} />
                </div>
                <div className="text-sm text-bambu-gray space-y-2">
                  <p>{t('printers.plateDetection.calibrationDescription')}</p>
                  <p dangerouslySetInnerHTML={{ __html: t('printers.plateDetection.calibrationTip') }} />
                </div>
              </>
            ) : (
              <>
                <div className={`p-3 rounded-lg ${plateCheckResult.is_empty ? 'bg-green-100 dark:bg-green-500/20 border border-green-300 dark:border-green-500/50' : 'bg-yellow-100 dark:bg-yellow-500/20 border border-yellow-300 dark:border-yellow-500/50'}`}>
                  <p className={`font-medium ${plateCheckResult.is_empty ? 'text-green-700 dark:text-green-400' : 'text-yellow-700 dark:text-yellow-400'}`}>
                    {plateCheckResult.status === 'unavailable' ? t('autoEject.checkUnavailable') : plateCheckResult.is_empty ? t('printers.plateDetection.plateEmpty') : t('printers.plateDetection.objectsDetected')}
                  </p>
                  <p className="text-sm text-bambu-gray mt-1">
                    {t('printers.plateDetection.confidence')}: {Math.round(plateCheckResult.confidence * 100)}% | {t('printers.plateDetection.difference')}: {plateCheckResult.difference_percent.toFixed(1)}%
                  </p>
                </div>
                {plateCheckResult.debug_image_url && (
                  <div>
                    <p className="text-sm text-bambu-gray mb-2">{t('printers.plateDetection.analysisPreview')}</p>
                    <img
                      src={plateCheckResult.debug_image_url}
                      alt={t('printers.plateDetection.analysisPreview')}
                      className="w-full rounded-lg border border-bambu-dark-tertiary"
                    />
                    <p className="text-xs text-bambu-gray mt-2">
                      {t('printers.plateDetection.analysisLegend')}
                    </p>
                  </div>
                )}
                <p className="text-xs text-bambu-gray">
                  {plateCheckResult.message}
                </p>
              </>
            )}

            {/* Saved References Grid */}
            {plateReferences && plateReferences.references.length > 0 && (
              <div className="mt-4 pt-4 border-t border-bambu-dark-tertiary">
                <p className="text-sm font-medium text-white mb-2">
                  {t('printers.plateDetection.savedReferences', { count: plateReferences.references.length, max: plateReferences.max_references })}
                </p>
                <div className="grid grid-cols-5 gap-2">
                  {plateReferences.references.map((ref) => (
                    <div key={ref.index} className="relative group">
                      <img
                        src={api.getPlateReferenceThumbnailUrl(printer.id, ref.index)}
                        alt={ref.label || t('printers.plateDetection.referenceAlt', { n: ref.index + 1 })}
                        className="w-full aspect-video object-cover rounded border border-bambu-dark-tertiary"
                      />
                      {/* Delete button */}
                      <button
                        onClick={() => handleDeleteRef(ref.index)}
                        className="absolute top-1 right-1 p-0.5 bg-red-500/80 rounded can-hover:opacity-0 group-hover:opacity-100 focus-visible:opacity-100 transition-opacity"
                        aria-label={t('printers.plateDetection.deleteReference')} data-hint={t('printers.plateDetection.deleteReference')}
                      >
                        <X className="w-[var(--pc-i3,0.75rem)] h-[var(--pc-i3,0.75rem)] text-white" />
                      </button>
                      {/* Label */}
                      {editingRefLabel?.index === ref.index ? (
                        <input
                          type="text"
                          value={editingRefLabel.label}
                          onChange={(e) => setEditingRefLabel({ ...editingRefLabel, label: e.target.value })}
                          onBlur={() => handleUpdateRefLabel(ref.index, editingRefLabel.label)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') handleUpdateRefLabel(ref.index, editingRefLabel.label);
                            // Inner layer: cancel the inline edit only — the
                            // modal stack's window listener must not also
                            // close the plate-check modal on this keypress.
                            if (e.key === 'Escape') {
                              e.stopPropagation();
                              setEditingRefLabel(null);
                            }
                          }}
                          className="w-full mt-1 px-1 py-0.5 text-xs bg-bambu-dark-tertiary border border-bambu-green rounded text-white"
                          autoFocus
                          placeholder={t('printers.plateDetection.labelPlaceholder')}
                        />
                      ) : (
                        <p
                          className="text-xs text-bambu-gray mt-1 truncate cursor-pointer hover:text-white"
                          onClick={() => setEditingRefLabel({ index: ref.index, label: ref.label })}
                          data-hint={ref.label ? t('printers.plateDetection.clickToEdit', { label: ref.label }) : t('printers.plateDetection.clickToAddLabel')}
                        >
                          {ref.label || <span className="italic opacity-50">{t('printers.noLabel')}</span>}
                        </p>
                      )}
                      {/* Timestamp — respect user's date_format choice */}
                      <p className="text-[length:var(--pc-t10,10px)] text-bambu-gray/60">
                        {ref.timestamp ? formatDateOnly(ref.timestamp, undefined, dateFormat) : ''}
                      </p>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Both shapes use source-image coordinates, never the debug overlay. */}
            {plateCheckResult.source_image_url && (
              <div className="mt-4 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between mb-2">
                  <p className="text-sm font-medium text-white">{t('printers.roi.title')}</p>
                  {!editingRoi && <Button variant="ghost" size="sm"
                    onClick={() => setEditingRoi(plateCheckResult.roi ?? { x: 0.15, y: 0.35, w: 0.70, h: 0.55 })}>
                    <Pencil className="w-3 h-3 mr-1" />{t('common.edit')}
                  </Button>}
                </div>
                {editingRoi ? <PlateDetectionAreaEditor
                  imageUrl={plateCheckResult.source_image_url}
                  roi={editingRoi} polygon={plateCheckResult.polygon}
                  saving={isSavingRoi} onSave={handleSaveRoi} onCancel={() => setEditingRoi(null)}
                /> : <p className="text-xs text-bambu-gray">
                  {t(plateCheckResult.polygon ? 'printers.roi.polygon' : 'printers.roi.rectangle')}
                </p>}
              </div>
            )}
          </div>
          <div className="flex justify-end gap-2 p-4 border-t border-bambu-dark-tertiary">
            {plateCheckResult.needs_calibration ? (
              <>
                <Button variant="ghost" onClick={() => closePlateCheckModal()}>
                  {t('common.cancel')}
                </Button>
                <Button
                  onClick={() => handleCalibratePlate()}
                  disabled={isCalibrating}
                >
                  {isCalibrating ? (
                    <>
                      <Loader2 className="w-[var(--pc-i4,1rem)] h-[var(--pc-i4,1rem)] mr-2 animate-spin" />
                      {t('printers.plateDetection.calibrating')}
                    </>
                  ) : (
                    t('printers.plateDetection.calibrateEmptyPlate')
                  )}
                </Button>
              </>
            ) : (
              <>
                <Button variant="ghost" onClick={() => handleCalibratePlate()} disabled={isCalibrating}>
                  {isCalibrating ? t('printers.plateDetection.adding') : t('printers.plateDetection.addReference', { count: plateReferences?.references.length || 0, max: plateReferences?.max_references || 5 })}
                </Button>
                <Button onClick={() => closePlateCheckModal()}>
                  {t('common.close')}
                </Button>
              </>
            )}
          </div>
        </Modal>
      )}

      {/* A direct rack's load into a warm chamber (BS62): Studio's "Continue loading". */}
      {hotChamberLoad && (
        <ConfirmModal
          title={t('printers.rackAms.hotChamberTitle')}
          message={hotChamberLoad.message}
          confirmText={t('printers.rackAms.continueLoading')}
          variant="default"
          onConfirm={() => {
            amsLoadMutation.mutate({ trayId: hotChamberLoad.trayId, confirmHotChamber: true });
            setHotChamberLoad(null);
          }}
          onCancel={() => setHotChamberLoad(null)}
        />
      )}

      {/* The plate changer's reset (upstream #3575): at 0 the queue holds this printer, and the reset releases it. */}
      {showRefillConfirm && plateCapacity != null && (
        <ConfirmModal
          title={t('printers.plateChanger.refillConfirmTitle')}
          message={t('printers.plateChanger.refillConfirmMessage', { capacity: plateCapacity })}
          confirmText={t('printers.plateChanger.refill')}
          variant="warning"
          onConfirm={() => {
            refillPlatesMutation.mutate();
            setShowRefillConfirm(false);
          }}
          onCancel={() => setShowRefillConfirm(false)}
        />
      )}

      {/* A direct rack's Unload all: confirm, and say the printer will ask for a hand pull. */}
      {unloadAllConfirm && (
        <ConfirmModal
          title={t('printers.rackAms.unloadAllTitle')}
          message={t('printers.rackAms.unloadAllMessage')}
          confirmText={t('printers.rackAms.unloadAll')}
          variant="default"
          onConfirm={() => {
            amsUnloadAllMutation.mutate();
            setUnloadAllConfirm(false);
          }}
          onCancel={() => setUnloadAllConfirm(false)}
        />
      )}

      {/* Power On Confirmation */}
      {showPowerOnConfirm && smartPlug && (
        <ConfirmModal
          title={t('printers.confirm.powerOnTitle')}
          message={t('printers.confirm.powerOnMessage', { name: printer.name })}
          confirmText={t('printers.confirm.powerOnButton')}
          variant="default"
          onConfirm={() => {
            powerControlMutation.mutate('on');
            setShowPowerOnConfirm(false);
          }}
          onCancel={() => setShowPowerOnConfirm(false)}
        />
      )}

      {/* HA entity toggle confirmation (switch/light/etc. on the printer card).
          script.* entities skip this — they're fire-once triggers and adding a
          confirm modal would annoy. Mirrors the power-off variant + warning
          copy when status.state === 'RUNNING'. */}
      {haToggleConfirm && (
        <ConfirmModal
          title={t('printers.confirm.haToggleTitle', { name: haToggleConfirm.name })}
          message={
            status?.state === 'RUNNING'
              ? t('printers.confirm.haToggleWarning', { name: printer.name, entity: haToggleConfirm.ha_entity_id || haToggleConfirm.name })
              : t('printers.confirm.haToggleMessage', { entity: haToggleConfirm.ha_entity_id || haToggleConfirm.name })
          }
          confirmText={t('printers.confirm.haToggleButton')}
          variant={status?.state === 'RUNNING' ? 'danger' : 'default'}
          onConfirm={() => {
            runScriptMutation.mutate({ id: haToggleConfirm.id, action: 'toggle' });
            setHaToggleConfirm(null);
          }}
          onCancel={() => setHaToggleConfirm(null)}
        />
      )}

      {/* Maintenance Mode mid-print confirmation (#1476) — entering maintenance
          disconnects MQTT, which stops progress tracking + completion
          notifications for the in-flight job. Idle / FINISH / FAILED states skip
          this dialog and toggle directly. */}
      {confirmMaintenanceEnter && (
        <ConfirmModal
          title={t('printers.maintenance.confirmMidPrintTitle')}
          message={t('printers.maintenance.confirmMidPrintMessage', { name: printer.name })}
          confirmText={t('printers.maintenance.menuEnter')}
          variant="danger"
          onConfirm={() => {
            maintenanceMutation.mutate(false);
            setConfirmMaintenanceEnter(false);
          }}
          onCancel={() => setConfirmMaintenanceEnter(false)}
        />
      )}
      {causePrompt && (
        <MaintenanceCausePrompt printerId={printer.id} printerName={printer.name} onClose={closeCausePrompt} />
      )}

      {confirmArchive && (
        <ConfirmModal
          title={t('printers.archive.action')}
          message={t('printers.archive.confirmBody', { name: printer.name })}
          confirmText={t('printers.archive.action')}
          variant="danger"
          onConfirm={() => archiveMutation.mutate()}
          onCancel={() => setConfirmArchive(false)}
        />
      )}

      {/* Power Off Confirmation */}
      {showPowerOffConfirm && smartPlug && (
        <ConfirmModal
          title={t('printers.confirm.powerOffTitle')}
          message={
            status?.state === 'RUNNING'
              ? t('printers.confirm.powerOffWarning', { name: printer.name })
              : t('printers.confirm.powerOffMessage', { name: printer.name })
          }
          confirmText={t('printers.confirm.powerOffButton')}
          variant="danger"
          onConfirm={() => {
            powerControlMutation.mutate('off');
            setShowPowerOffConfirm(false);
          }}
          onCancel={() => setShowPowerOffConfirm(false)}
        />
      )}

      {/* Stop Print Confirmation */}
      {showStopConfirm && (
        <ConfirmModal
          title={t('printers.confirm.stopTitle')}
          message={t('printers.confirm.stopMessage', { name: printer.name })}
          confirmText={t('printers.confirm.stopButton')}
          variant="danger"
          onConfirm={() => {
            stopPrintMutation.mutate();
            setShowStopConfirm(false);
          }}
          onCancel={() => setShowStopConfirm(false)}
        />
      )}

      {/* Pause Print Confirmation */}
      {showPauseConfirm && (
        <ConfirmModal
          title={t('printers.confirm.pauseTitle')}
          message={t('printers.confirm.pauseMessage', { name: printer.name })}
          confirmText={t('printers.confirm.pauseButton')}
          variant="default"
          onConfirm={() => {
            pausePrintMutation.mutate();
            setShowPauseConfirm(false);
          }}
          onCancel={() => setShowPauseConfirm(false)}
        />
      )}

      {/* Resume Print Confirmation */}
      {showResumeConfirm && (
        <ConfirmModal
          title={t('printers.confirm.resumeTitle')}
          message={t('printers.confirm.resumeMessage', { name: printer.name })}
          confirmText={t('printers.confirm.resumeButton')}
          variant="default"
          onConfirm={() => {
            resumePrintMutation.mutate();
            setShowResumeConfirm(false);
          }}
          onCancel={() => setShowResumeConfirm(false)}
        />
      )}

      {/* Bed Jog — not-homed gate. Shown when the printer reports Z not homed
          (axis_at_home.z === false). Since #2579 the only way past it is Auto
          Home; the old "Move anyway" escape hatch drove the move with the soft
          endstops disabled.
          ⚠️ Do not describe this as Studio parity — it is stricter on purpose.
          StatusPanel::check_axis_z_at_home runs AFTER Ctrl_Axis has published,
          so Studio's unhomed Z jog happens and then advises recentering. */}
      {showNotHomedModal && (
        <Modal
          onClose={() => setShowNotHomedModal(false)}
          hideClose
          ariaLabel={t('printers.bedJog.notHomedTitle')}
          size="sm"
        >
          <div className="p-4">
            <div className="flex items-start gap-3 mb-4">
              <AlertTriangle className="w-[var(--pc-i5,1.25rem)] h-[var(--pc-i5,1.25rem)] text-yellow-600 dark:text-yellow-400 flex-shrink-0 mt-0.5" />
              <div>
                <h3 className="text-sm font-semibold text-white mb-1">
                  {t('printers.bedJog.notHomedTitle')}
                </h3>
                <p className="text-xs text-bambu-gray leading-relaxed">
                  {t('printers.bedJog.notHomedMessage')}
                </p>
              </div>
            </div>
            <div className="flex flex-col gap-2">
              <button
                onClick={() => {
                  homeAxesMutation.mutate('all');
                  setShowNotHomedModal(false);
                }}
                className="w-full px-3 py-2 rounded-lg text-xs font-medium bg-bambu-green/20 text-bambu-green hover:bg-bambu-green/30 transition-colors"
              >
                {t('printers.bedJog.homeZ')}
              </button>
              <button
                onClick={() => setShowNotHomedModal(false)}
                className="w-full px-3 py-2 rounded-lg text-xs font-medium bg-bambu-dark text-bambu-gray hover:bg-bambu-dark-tertiary transition-colors"
              >
                {t('common.cancel')}
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Fan speed during a print — BambuStudio's own warning
          (FanOperate::check_printing_state), which offers "Change Anyway"
          rather than refusing. Acknowledging it remembers the choice for this
          printer for the rest of the browser session, as Studio's
          "do not show again" does. The server still requires the
          acknowledgement on every call, so this dialog is the explanation, not
          the guard. */}
      {showFanPrintingModal && (
        <Modal
          onClose={() => setShowFanPrintingModal(null)}
          hideClose
          ariaLabel={t('printers.fans.printingWarningTitle')}
          size="sm"
        >
          <div className="p-4">
            <div className="flex items-start gap-3 mb-4">
              <AlertTriangle className="w-[var(--pc-i5,1.25rem)] h-[var(--pc-i5,1.25rem)] text-yellow-600 dark:text-yellow-400 flex-shrink-0 mt-0.5" />
              <div>
                <h3 className="text-sm font-semibold text-white mb-1">
                  {t('printers.fans.printingWarningTitle')}
                </h3>
                <p className="text-xs text-bambu-gray leading-relaxed">
                  {t('printers.fans.printingWarningMessage')}
                </p>
              </div>
            </div>
            <div className="flex flex-col gap-2">
              <button
                onClick={() => {
                  const pending = showFanPrintingModal;
                  setShowFanPrintingModal(null);
                  try {
                    sessionStorage.setItem(`bamdude.fanSpeed.warned.${printer.id}`, '1');
                  } catch {
                    // Private mode: the dialog simply asks again next time.
                  }
                  fanSpeedMutation.mutate({ partId: pending.partId, percent: pending.percent, confirm: true });
                }}
                className="w-full px-3 py-2 rounded-lg text-xs font-medium bg-bambu-green/20 text-bambu-green hover:bg-bambu-green/30 transition-colors"
              >
                {t('printers.fans.changeAnyway')}
              </button>
              <button
                onClick={() => setShowFanPrintingModal(null)}
                className="w-full px-3 py-2 rounded-lg text-xs font-medium bg-bambu-dark text-bambu-gray hover:bg-bambu-dark-tertiary transition-colors"
              >
                {t('common.cancel')}
              </button>
            </div>
          </div>
        </Modal>
      )}

      {status && (
        <MotionModal
          printerId={printer.id}
          isOpen={showMotionModal}
          onClose={() => setShowMotionModal(false)}
          status={status}
          isDualNozzle={printer.nozzle_count === 2 || status.temperatures?.nozzle_2 !== undefined}
          canControl={hasPermission('printers:control')}
        />
      )}

      {status && (
        <TemperatureModal
          printerId={printer.id}
          isOpen={showTemperatureModal}
          onClose={() => setShowTemperatureModal(false)}
          status={status}
          isDualNozzle={printer.nozzle_count === 2 || status.temperatures?.nozzle_2 !== undefined}
          supportsChamberHeater={status.supports_chamber_heater ?? false}
          canControl={hasPermission('printers:control')}
        />
      )}

      <AirductModal
        printerId={printer.id}
        isOpen={showAirductModal}
        onClose={() => setShowAirductModal(false)}
        fans={status?.airduct_fans ?? []}
        modes={status?.airduct_modes ?? []}
        currentMode={status?.airduct_mode ?? -1}
        subMode={status?.airduct_sub_mode ?? -1}
        supportsCoolingFilter={status?.supports_cooling_filter ?? false}
        isPrinting={status?.state === 'RUNNING' || status?.state === 'PAUSE'}
        canControl={hasPermission('printers:control')}
      />

      {/* Skip Objects Modal */}
      <SkipObjectsModal
        printerId={printer.id}
        isOpen={showSkipObjectsModal}
        archiveId={activeArchiveId}
        onClose={() => setShowSkipObjectsModal(false)}
      />

      {/* HMS Error Modal */}
      {showHMSModal && (
        <HMSErrorModal
          printerName={printer.name}
          errors={status?.hms_errors || []}
          mutedErrors={status?.hms_muted || []}
          onClose={() => setShowHMSModal(false)}
          printerId={printer.id}
          serialNumber={printer.serial_number}
          hasPermission={hasPermission}
          runoutGuidance={runoutGuidance}
        />
      )}

      {/* Heater History Modal */}
      {heaterHistoryOpen && (() => {
        const kinds: HeaterSensorKind[] = ['nozzle'];
        if (status?.temperatures?.nozzle_2 !== undefined) kinds.push('nozzle_2');
        kinds.push('bed');
        if (status?.temperatures?.chamber !== undefined) kinds.push('chamber');
        return (
          <HeaterHistoryModal
            isOpen
            onClose={() => setHeaterHistoryOpen(false)}
            printerId={printer.id}
            printerName={printer.name}
            availableKinds={kinds}
            liveTemps={status?.temperatures}
          />
        );
      })()}

      {plugPowerHistoryOpen && smartPlug && (
        <PlugPowerHistoryModal
          isOpen
          onClose={() => setPlugPowerHistoryOpen(false)}
          plugId={smartPlug.id}
          plugName={smartPlug.name}
        />
      )}

      {/* AMS History Modal */}
      {amsHistoryModal && (
        <AMSHistoryModal
          isOpen={!!amsHistoryModal}
          onClose={() => setAmsHistoryModal(null)}
          printerId={printer.id}
          printerName={printer.name}
          amsId={amsHistoryModal.amsId}
          amsLabel={amsHistoryModal.amsLabel}
          initialMode={amsHistoryModal.mode}
          thresholds={amsThresholds}
        />
      )}

      {/* AMS Settings Modal */}
      <AmsBackupModal
        isOpen={amsBackupModalOpen}
        state={status?.ams_auto_switch_filament ?? null}
        amsUnits={status?.ams}
        amsExtruderMap={cachedAmsExtruderMap.current ?? status?.ams_extruder_map}
        firmwareGroups={status?.ams_backup_groups}
        isDualNozzle={printer.nozzle_count === 2 || status?.temperatures?.nozzle_2 !== undefined}
        directRack={status?.direct_rack === true}
        canToggle={hasPermission('printers:options')}
        pending={amsBackupToggleMutation.isPending}
        onToggle={(next) => amsBackupToggleMutation.mutate(next)}
        onClose={() => setAmsBackupModalOpen(false)}
        compat={{
          // Shown whenever the policy is on OR any tray still carries `actual` — the
          // latter is a slot advertised under a policy since switched off, which
          // the same button reverts.
          policyEnabled: Boolean(printer.ams_policies?.backup_compatibility?.normalize_color || printer.ams_policies?.backup_compatibility?.generic_base_material)
            || Boolean(status?.ams?.some((u) => u.tray.some((tr) => tr.actual))),
          canApply: hasPermission('printers:control'),
          onPreview: () => api.applyAmsBackupCompatibility(printer.id, true),
          onApply: async () => {
            const r = await api.applyAmsBackupCompatibility(printer.id, false);
            queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
            return r;
          },
        }}
      />

      <AMSSettingsModal
        isOpen={amsSettingsOpen}
        onClose={() => setAmsSettingsOpen(false)}
        printerId={printer.id}
      />

      {/* Printer Settings Modal (Print Options + Parts tabs) */}
      <PrinterSettingsModal
        isOpen={printerSettingsOpen}
        onClose={() => setPrinterSettingsOpen(false)}
        printerId={printer.id}
      />

      {/* Filament Calibration wizard (Plan 2) */}
      <FilamentCalibrationModal
        isOpen={filamentCaliOpen}
        onClose={() => setFilamentCaliOpen(false)}
        printerId={printer.id}
      />

      {/* Calibration History modal */}
      <CalibrationHistoryModal
        isOpen={calibrationHistoryOpen}
        onClose={() => setCalibrationHistoryOpen(false)}
        printerId={printer.id}
      />

      {/* Link Spool Modal */}
      {linkSpoolModal && (
        <LinkSpoolModal
          isOpen={!!linkSpoolModal}
          onClose={() => setLinkSpoolModal(null)}
          tagUid={linkSpoolModal.tagUid}
          trayUuid={linkSpoolModal.trayUuid}
          printerId={linkSpoolModal.printerId}
          amsId={linkSpoolModal.amsId}
          trayId={linkSpoolModal.trayId}
        />
      )}

      {/* Assign Spool Modal */}
      {assignSpoolModal && (
        <AssignSpoolModal
          isOpen={!!assignSpoolModal}
          onClose={() => {
            setAssignSpoolModal(null);
            // Opened from the drying popover, which shows again with the new spool.
            queryClient.invalidateQueries({ queryKey: ['drying-plan', printer.id] });
          }}
          printerId={assignSpoolModal.printerId}
          amsId={assignSpoolModal.amsId}
          trayId={assignSpoolModal.trayId}
          trayInfo={assignSpoolModal.trayInfo}
          currentSpool={assignSpoolModal.currentSpool}
          spoolmanEnabled={!!spoolmanEnabled}
        />
      )}

      {linkTagTarget && <LinkTagModal target={linkTagTarget} onClose={() => setLinkTagTarget(null)} />}

      {/* Configure AMS Slot Modal */}
      {configureSlotModal && (
        <ConfigureAmsSlotModal
          isOpen={!!configureSlotModal}
          onClose={() => setConfigureSlotModal(null)}
          printerId={printer.id}
          slotInfo={configureSlotModal}
          printerModel={mapModelCode(printer.model) || undefined}
          printerBusy={['RUNNING', 'PAUSE', 'PREPARE', 'SLICING'].includes(status?.state ?? '')}
          nozzleDiameter={resolveSlotNozzleDiameter(status, configureSlotModal.amsId, configureSlotModal.extruderId, configureSlotModal.trayId)}
          nozzleFlow={resolveSlotNozzleFlow(status, configureSlotModal.amsId, configureSlotModal.extruderId, configureSlotModal.trayId)}
          onSuccess={() => {
            // Printer status will update automatically via WebSocket when AMS data changes
            queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
          }}
        />
      )}

      {/* Which hotend to feed — asked only on a printer with a Filament Track Switch */}
      {feedDirectionRequest && (
        <FeedDirectionModal
          slotLabel={feedDirectionRequest.slotLabel}
          amsId={feedDirectionRequest.amsId}
          slotId={feedDirectionRequest.slotId}
          extruderSlots={status?.extruder_slots ?? {}}
          isLoading={amsLoadMutation.isPending}
          onConfirm={(extruderId) => amsLoadMutation.mutate({ trayId: feedDirectionRequest.trayId, extruderId })}
          onCancel={() => setFeedDirectionRequest(null)}
        />
      )}

      {/* Edit Printer Modal */}
      {showEditModal && (
        <EditPrinterModal
          printer={printer}
          onClose={() => setShowEditModal(false)}
        />
      )}

      {/* Firmware Update Modal */}
      {showFirmwareModal && firmwareInfo && (
        <FirmwareUpdateModal
          printer={printer}
          firmwareInfo={firmwareInfo}
          printerIdle={['IDLE', 'FINISH', 'FAILED'].includes(status?.state ?? '')}
          onClose={() => setShowFirmwareModal(false)}
        />
      )}

      {/* AMS Slot Menu Backdrop - closes menu when clicking outside */}
      {amsSlotMenu && (
        // not-a-modal: menu
        <div
          className="fixed inset-0 z-40"
          onClick={() => setAmsSlotMenu(null)}
        />
      )}

      {/* AMS Drying Popover - portalled, placed in document coordinates. Hidden,
          not closed, while the assign dialog opened from one of its slot rows
          is up; it shows again with the new spool afterwards (upstream #3892). */}
      {dryingPopoverAmsId !== null && dryingPopoverPos && !assignSpoolModal && (() => {
        const maxTemp = dryingPopoverCeiling;
        // Firmware locks the whole AMS (and rejects rotate with dry_sf_reason=[3])
        // when any tray in it is threaded/loaded (state 11). Disable the rotate
        // option in that case so we don't send a command the printer will refuse.
        const targetAms = amsData.find(a => a.id === dryingPopoverAmsId);
        const anyTrayLoaded = amsHasLoadedTray(targetAms, status?.tray_now, status?.extruder_slots);
        const showStatus = dryingPopoverView === 'status' && !!targetAms;
        const cycleRunning = !!targetAms && isDryingRunning(targetAms);
        const dryerTiles = targetAms ? buildDryerTiles(targetAms, dryingPlan, !showStatus) : [];
        const popoverAmsLabel = targetAms ? (amsLabels?.[targetAms.id] || getAmsLabel(targetAms.id, targetAms.tray.length)) : '';
        // Start waits for the plan's answer for this open, never an earlier one.
        const planLoading = dryingPlanQuery.isFetching;
        const planFailed = !dryingPlan && dryingPlanQuery.isError;
        // A rack AMS dries in a zone of its own: the status reads the zone.
        const rackDryer = !!targetAms && isZmulti(targetAms.ams_type);
        // The settings of a running cycle ("Change"): Now restarts it with them.
        const restarting = !showStatus && dryingInChangeView;
        const startPending = startDryingMutation.isPending || restartDryingMutation.isPending;
        // Why "Now" cannot run on this unit right now; the other modes wait for it.
        // A running cycle is no reason in its own settings: Now restarts it.
        const nowBlocked = !targetAms
          ? null
          : isDryingRunning(targetAms) && !restarting
            ? t('printers.drying.dryingNow')
            : targetAms.dry_sf_reason?.length
              ? t(dryingBlockedKey(targetAms.dry_sf_reason))
              : null;
        const closePopover = () => setDryingPopoverAmsId(null);
        const fieldId = (name: string) => `drying-${printer.id}-${name}`;
        // The secondary buttons beside a wide one (Change | Stop, Back | Restart).
        const sideButton = `shrink-0 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary hover:bg-bambu-dark-tertiary text-white text-xs font-medium rounded-lg transition-colors disabled:opacity-50 ${DRYING_TOUCH_HEIGHT} ${DRYING_FOCUS_RING}`;
        // Portalled into body: the coordinates are document-relative, outside
        // the card's content-visibility clipping. Inside the card, the popover
        // opened off its edge and was invisible.
        return createPortal(
          <>
            {/* not-a-modal: popover */}
            <div className="fixed inset-0 z-[48]" onClick={closePopover} />
            {/* Popover — below the modal layer (z = 50 + stack position): it lives
                inside #root, which the modal stack marks inert, so anything of
                ours painting over a dialog would be visible but dead. */}
            <div
              ref={dryingPopoverRef}
              tabIndex={-1}
              role="dialog"
              aria-label={`${cycleRunning ? t('printers.drying.active') : t('printers.drying.start')}${popoverAmsLabel ? ` · ${popoverAmsLabel}` : ''}`}
              data-testid="ams-drying-popover"
              className="absolute z-[49] flex flex-col w-[280px] outline-none bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-xl shadow-2xl overflow-hidden"
              style={{
                top: dryingPopoverPos.top,
                left: dryingPopoverPos.left,
                // Cap to the space between the popover's top and the bottom
                // viewport margin (8px, matching computePopoverPosition's
                // margin). When the popover is taller than that space — short
                // viewport, landscape phone, zoomed-in — the body scrolls and
                // the footer stays pinned, so the Start button is always
                // reachable (#1458 / #1447 follow-up). dvh (not vh) so iOS
                // Safari's bottom toolbar overlay doesn't clip the footer
                // (#1669, iPhone 17 Safari).
                maxHeight: `calc(100dvh - ${dryingPopoverPos.viewportTop}px - 8px)`,
              }}
              onClick={e => e.stopPropagation()}
            >
              {/* Header: what it is, which unit, and a close button. */}
              <div className="shrink-0 flex items-center gap-2 pl-3 pr-1.5 py-1.5 border-b border-bambu-dark-tertiary">
                <Flame className="shrink-0 w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] text-amber-600 dark:text-amber-400" aria-hidden />
                <span className="min-w-0 truncate text-xs text-white font-medium">
                  {cycleRunning
                    ? t('printers.drying.active')
                    : dryingMode === 'now' ? t('printers.drying.start') : t('printers.drying.scheduleTitle')}
                </span>
                {popoverAmsLabel && (
                  <span className="shrink-0 text-[length:var(--pc-t11,11px)] text-bambu-gray">{popoverAmsLabel}</span>
                )}
                <button
                  type="button"
                  onClick={closePopover}
                  aria-label={t('common.close')}
                  data-hint={t('common.close')}
                  data-drying-close
                  data-testid="drying-popover-close"
                  className={`ml-auto shrink-0 p-1.5 rounded-md text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary transition-colors ${DRYING_FOCUS_RING}`}
                >
                  <X className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)]" aria-hidden />
                </button>
              </div>
              {showStatus && targetAms ? (
                <>
                  <div className="px-3 py-2.5 overflow-y-auto min-h-0">
                    <DryingStatusView
                      minutesLeft={targetAms.dry_time}
                      stalled={!!targetAms.dry_countdown_stalled}
                      targetTemp={targetAms.dry_target_temp}
                      totalHours={targetAms.dry_duration_hours ?? null}
                      filament={targetAms.dry_filament}
                      currentTemp={rackDryer ? targetAms.dryer_temp ?? null : targetAms.temp}
                      humidity={rackDryer ? targetAms.dryer_humidity ?? null : targetAms.humidity}
                      tiles={dryerTiles}
                    />
                  </div>
                  {!status?.drying_screen_only && (
                    <div className="shrink-0 flex gap-2 px-3 pt-2.5 pb-3">
                      <button
                        type="button"
                        onClick={e => changeDryingCycle(e.detail === 0)}
                        disabled={stopDryingMutation.isPending}
                        data-testid="drying-status-change"
                        data-drying-initial
                        className={sideButton}
                      >
                        {t('printers.drying.change')}
                      </button>
                      {/* Two clicks: the first turns it into "Confirm stop" for a
                          few seconds (the line under it runs out with them), the
                          second stops the cycle. */}
                      <button
                        type="button"
                        onClick={() => {
                          if (!dryingStopArmed) {
                            setDryingStopArmed(true);
                            return;
                          }
                          setDryingStopArmed(false);
                          const amsId = targetAms.id;
                          stopDryingMutation.mutate(amsId, {
                            onSuccess: () => setDryingPopoverAmsId(current => (current === amsId ? null : current)),
                          });
                        }}
                        disabled={stopDryingMutation.isPending}
                        data-testid="drying-status-stop"
                        data-armed={dryingStopArmed || undefined}
                        className={`relative overflow-hidden flex-1 min-w-0 px-2 py-1.5 border text-xs font-medium rounded-lg truncate transition-colors disabled:opacity-50 ${DRYING_TOUCH_HEIGHT} ${DRYING_FOCUS_RING} ${
                          dryingStopArmed
                            ? 'bg-red-500 border-red-500 hover:bg-red-600 text-white'
                            : 'bg-red-500/15 border-red-500/50 hover:bg-red-500/25 text-red-600 dark:text-red-300'
                        }`}
                      >
                        {stopDryingMutation.isPending
                          ? t('printers.drying.stoppingDrying')
                          : dryingStopArmed ? t('printers.drying.confirmStop') : t('printers.drying.stop')}
                        {dryingStopArmed && (
                          <span
                            aria-hidden
                            className="absolute left-0 bottom-0 h-0.5 w-full bg-white/70 origin-left animate-drying-stop-countdown motion-reduce:hidden"
                            style={{ animationDuration: `${DRYING_STOP_CONFIRM_MS}ms` }}
                          />
                        )}
                      </button>
                      {/* The label change, said aloud. */}
                      <span className="sr-only" aria-live="polite" data-testid="drying-status-stop-live">
                        {dryingStopArmed ? t('printers.drying.confirmStop') : ''}
                      </span>
                    </div>
                  )}
                </>
              ) : (<>
              {/* Body */}
              <div className="px-3 py-2.5 space-y-2.5 overflow-y-auto min-h-0">
                {/* The dryer's slots with their spools and last drying; each
                    row's hint says whether it opens the assign dialog. The
                    header's value is what Start will run. */}
                <div>
                  <DryerSlotsHeader settings={{ temp: dryingTemp, hours: dryingDuration }} />
                  <DryerSlotTiles tiles={dryerTiles} runTemp={dryingTemp} flagOver />
                  {/* The caption and warnings belong to the rows above. */}
                  {dryingPlan && (
                    <div className="mt-1 empty:hidden">
                      <DryingPlanSummary
                        plan={dryingPlan}
                        tiles={dryerTiles}
                        currentTemp={dryingTemp}
                        onUseTemp={temp => editDryingTemp(clampDryingTemp(temp))}
                      />
                    </div>
                  )}
                </div>
                {planLoading && (
                  <p className="flex items-center gap-1.5 text-[length:var(--pc-t10,10px)] text-bambu-gray" data-testid="drying-plan-loading">
                    <Loader2 className="w-3 h-3 animate-spin" aria-hidden />
                    {t('printers.drying.planLoading')}
                  </p>
                )}
                {planFailed && (
                  <p className="text-[length:var(--pc-t10,10px)] text-amber-600 dark:text-amber-300" data-testid="drying-plan-failed">
                    {t('printers.drying.planFailed')}
                  </p>
                )}
                {dryingRestartError && (
                  <p role="alert" className="text-[length:var(--pc-t10,10px)] text-red-600 dark:text-red-300" data-testid="drying-restart-error">
                    {dryingRestartError}
                  </p>
                )}
                {/* Filament type select */}
                <div>
                  <label htmlFor={fieldId('filament')} className="text-[length:var(--pc-t10,10px)] text-bambu-gray mb-1 block">{t('printers.drying.filament')}</label>
                  <select
                    id={fieldId('filament')}
                    value={dryingFilament}
                    onChange={e => {
                      const fil = e.target.value;
                      // Picking a filament also sets its preset's temperature and time.
                      dryingUserEditedRef.current.add('filament');
                      dryingUserEditedRef.current.add('temp');
                      dryingUserEditedRef.current.add('hours');
                      setDryingFilament(fil);
                      const preset = dryingPresets[fil];
                      if (preset) {
                        const key = dryingPopoverModuleType === 'n3s' ? 'n3s' : 'n3f';
                        setDryingTemp(Math.min(dryingPopoverCeiling, preset[key]));
                        setDryingDuration(dryingPopoverModuleType === 'n3s' ? preset.n3s_hours : preset.n3f_hours);
                      }
                    }}
                    className={`w-full px-2 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-xs focus:border-amber-500/50 ${DRYING_FOCUS_RING}`}
                  >
                    {[
                      ...Object.keys(dryingPresets),
                      // The plan's filament when the presets table has no row for it.
                      ...(dryingPresets[dryingFilament] ? [] : [dryingFilament]),
                    ].map(fil => (
                      <option key={fil} value={fil}>{fil}</option>
                    ))}
                  </select>
                </div>
                {/* Temperature: the slider spans exactly the dryer's range. */}
                <div>
                  <div className="flex items-center justify-between mb-1">
                    <label htmlFor={fieldId('temp')} className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.drying.temperature')}</label>
                    <div className="flex items-center gap-1">
                      <NumberInput
                        id={fieldId('temp')}
                        min={DRYING_MIN_TEMP}
                        max={maxTemp}
                        value={dryingTemp}
                        onChange={editDryingTemp}
                        fallback={DRYING_MIN_TEMP}
                        data-drying-initial
                        className="w-12 px-1 py-0.5 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-[length:var(--pc-t11,11px)] text-center focus:outline-none focus:border-amber-500/50 [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                      />
                      <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">°C</span>
                    </div>
                  </div>
                  <input
                    type="range"
                    min={DRYING_MIN_TEMP}
                    max={maxTemp}
                    value={dryingTemp}
                    onChange={e => editDryingTemp(Number(e.target.value))}
                    aria-label={t('printers.drying.temperature')}
                    aria-valuetext={`${dryingTemp}°C`}
                    className={`w-full h-1 accent-amber-500 cursor-pointer rounded-full ${DRYING_FOCUS_RING}`}
                  />
                  <div className="flex justify-between text-[length:var(--pc-t9,9px)] text-bambu-gray/50 mt-0.5">
                    <span>{DRYING_MIN_TEMP}°C</span>
                    <span>{maxTemp}°C</span>
                  </div>
                </div>
                {/* Duration */}
                <div>
                  <div className="flex items-center justify-between mb-1">
                    <label htmlFor={fieldId('hours')} className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.drying.duration')}</label>
                    <div className="flex items-center gap-1">
                      <NumberInput
                        id={fieldId('hours')}
                        min={1}
                        max={DRYING_MAX_HOURS}
                        value={dryingDuration}
                        onChange={editDryingDuration}
                        fallback={1}
                        className="w-10 px-1 py-0.5 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-[length:var(--pc-t11,11px)] text-center focus:outline-none focus:border-amber-500/50 [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                      />
                      <span className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.drying.hours')}</span>
                    </div>
                  </div>
                  <input
                    type="range"
                    min={1}
                    max={DRYING_MAX_HOURS}
                    value={dryingDuration}
                    onChange={e => editDryingDuration(Number(e.target.value))}
                    aria-label={t('printers.drying.duration')}
                    aria-valuetext={`${dryingDuration}h`}
                    className={`w-full h-1 accent-amber-500 cursor-pointer rounded-full ${DRYING_FOCUS_RING}`}
                  />
                  <div className="flex justify-between text-[length:var(--pc-t9,9px)] text-bambu-gray/50 mt-0.5">
                    <span>1h</span>
                    <span>{DRYING_MAX_HOURS}h</span>
                  </div>
                </div>
                {/* When — now, or a scheduled run / rule the backend starts later */}
                <div>
                  <label className="text-[length:var(--pc-t10,10px)] text-bambu-gray mb-1 block">{t('printers.drying.when')}</label>
                  <div className="flex flex-wrap gap-1">
                    {(['now', 'delay', 'at', 'when_free', 'repeat'] as const).map(mode => (
                      <button
                        key={mode}
                        type="button"
                        aria-pressed={dryingMode === mode}
                        disabled={mode === 'now' && !!nowBlocked}
                        data-hint={mode === 'now' && nowBlocked ? nowBlocked : undefined}
                        onClick={() => setDryingMode(mode)}
                        className={`px-1.5 py-0.5 rounded text-[length:var(--pc-t10,10px)] border transition-colors ${
                          dryingMode === mode
                            ? 'border-amber-500/60 bg-amber-500/15 text-amber-600 dark:text-amber-400'
                            : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                        } disabled:opacity-40 disabled:cursor-not-allowed`}
                      >
                        {t(`printers.drying.mode.${mode}`)}
                      </button>
                    ))}
                  </div>
                  {nowBlocked && (
                    <p className="mt-1 text-[length:var(--pc-t9,9px)] text-amber-600 dark:text-amber-400">{nowBlocked}</p>
                  )}
                  {dryingMode === 'delay' && (
                    <div className="flex items-center justify-between mt-2">
                      <label htmlFor="drying-delay-hours" className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.drying.delayHours')}</label>
                      <NumberInput
                        id="drying-delay-hours"
                        min={1}
                        max={48}
                        value={dryingDelayHours}
                        onChange={(v) => setDryingDelayHours(v)}
                        fallback={1}
                        className="w-12 px-1 py-0.5 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-[length:var(--pc-t11,11px)] text-center focus:outline-none focus:border-amber-500/50"
                      />
                    </div>
                  )}
                  {dryingMode === 'at' && (
                    <div className="mt-2">
                      <label htmlFor="drying-start-at" className="text-[length:var(--pc-t10,10px)] text-bambu-gray mb-1 block">{t('printers.drying.startAt')}</label>
                      <input
                        id="drying-start-at"
                        type="datetime-local"
                        value={dryingAt}
                        onChange={e => setDryingAt(e.target.value)}
                        className="w-full px-2 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-xs focus:outline-none focus:border-amber-500/50"
                      />
                    </div>
                  )}
                  {dryingMode === 'repeat' && (() => {
                    const serverTz = dryingSchedules?.server_timezone;
                    return (
                      <div className="mt-2 space-y-2">
                        <div className="flex items-center justify-between gap-2">
                          <label htmlFor="drying-repeat-time" className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.drying.repeatAt')}</label>
                          <input
                            id="drying-repeat-time"
                            type="time"
                            value={dryingRepeatTime}
                            onChange={e => setDryingRepeatTime(e.target.value)}
                            className="px-1.5 py-0.5 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-[length:var(--pc-t11,11px)] focus:outline-none focus:border-amber-500/50"
                          />
                        </div>
                        <div className="flex gap-0.5">
                          {WEEKDAY_BITS.map((bit, index) => (
                            <button
                              key={bit}
                              type="button"
                              aria-pressed={(dryingWeekdays & bit) !== 0}
                              onClick={() => setDryingWeekdays(mask => mask ^ bit)}
                              className={`flex-1 py-0.5 rounded text-[length:var(--pc-t9,9px)] border transition-colors ${
                                dryingWeekdays & bit
                                  ? 'border-amber-500/60 bg-amber-500/15 text-amber-600 dark:text-amber-400'
                                  : 'border-bambu-dark-tertiary text-bambu-gray/60 hover:text-white'
                              }`}
                            >
                              {t(`printers.drying.weekdayShort.${WEEKDAY_NAMES[index]}`)}
                            </button>
                          ))}
                        </div>
                        <div className="flex items-center justify-between gap-2">
                          <label htmlFor="drying-latest" className="text-[length:var(--pc-t10,10px)] text-bambu-gray">{t('printers.drying.notLaterThan')}</label>
                          <input
                            id="drying-latest"
                            type="time"
                            value={dryingLatest}
                            onChange={e => setDryingLatest(e.target.value)}
                            className="px-1.5 py-0.5 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-[length:var(--pc-t11,11px)] focus:outline-none focus:border-amber-500/50"
                          />
                        </div>
                        {farmZoneDiffers(serverTz) && (
                          <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray/70">{t('printers.drying.farmTime', { tz: serverTz })}</p>
                        )}
                      </div>
                    );
                  })()}
                </div>
                {/* Rotate tray — unavailable while a tray in this AMS is loaded;
                    why is said under the switch, where it is read out with it. */}
                <div>
                  <div className={`flex items-center justify-between gap-2 ${DRYING_TOUCH_HEIGHT}`}>
                    <label htmlFor={fieldId('rotate')} className={`text-[length:var(--pc-t11,11px)] text-bambu-gray ${anyTrayLoaded ? 'opacity-50' : 'cursor-pointer'}`}>
                      {t('printers.drying.rotateTray')}
                    </label>
                    <Toggle
                      id={fieldId('rotate')}
                      checked={dryingRotateTray && !anyTrayLoaded}
                      onChange={setDryingRotateTray}
                      disabled={anyTrayLoaded}
                      describedBy={anyTrayLoaded ? fieldId('rotate-reason') : undefined}
                    />
                  </div>
                  {anyTrayLoaded && (
                    <p id={fieldId('rotate-reason')} className="mt-1 text-[length:var(--pc-t10,10px)] text-bambu-gray" data-testid="drying-rotate-reason">
                      {t('printers.drying.rotateDisabledLoaded')}
                    </p>
                  )}
                </div>
              </div>
              {/* Footer; a running cycle's settings get Back to its status, laid
                  out as its Change | Stop. */}
              <div className="shrink-0 flex gap-2 px-3 pt-2.5 pb-3">
                {restarting && (
                  <button
                    type="button"
                    onClick={e => backToDryingStatus(e.detail === 0)}
                    disabled={dryingRestartRunning}
                    data-testid="drying-change-back"
                    className={sideButton}
                  >
                    {t('common.back')}
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => {
                    if (dryingPopoverAmsId === null) return;
                    const rotateTray = dryingRotateTray && !anyTrayLoaded;
                    if (dryingMode === 'now') {
                      const params = { amsId: dryingPopoverAmsId, temp: dryingTemp, duration: dryingDuration, filament: dryingFilament, rotateTray };
                      if (restarting) {
                        setDryingRestartError(null);
                        restartDryingMutation.mutate(params);
                      } else {
                        startDryingMutation.mutate({ ...params, standing: targetAms?.dry_time ?? 0 });
                      }
                      return;
                    }
                    const target = {
                      printer_id: printer.id,
                      ams_id: dryingPopoverAmsId,
                      temp: dryingTemp,
                      duration_hours: dryingDuration,
                      filament: dryingFilament,
                      rotate_tray: rotateTray,
                    };
                    if (dryingMode === 'repeat') {
                      createDryingRuleMutation.mutate({
                        ...target,
                        start_time: dryingRepeatTime,
                        weekdays: dryingWeekdays,
                        latest_start: dryingLatest || null,
                        enabled: true,
                      });
                      return;
                    }
                    scheduleDryingMutation.mutate({
                      ...target,
                      start_after: computeStartAfter(dryingMode, { delayHours: dryingDelayHours, at: dryingAt }, new Date()) ?? null,
                    });
                  }}
                  disabled={
                    planLoading
                    || unassigningSpool
                    || startPending
                    || scheduleDryingMutation.isPending
                    || createDryingRuleMutation.isPending
                    || (dryingMode === 'now' && !!nowBlocked)
                    // An empty "At time" would otherwise go out as "when free".
                    || (dryingMode === 'at' && !dryingAt)
                    || (dryingMode === 'repeat' && (!dryingRepeatTime || dryingWeekdays === 0))
                  }
                  data-testid="drying-start-confirm"
                  className={`flex-1 min-w-0 px-2 py-1.5 truncate bg-amber-500 hover:bg-amber-400 text-white text-xs font-medium rounded-lg transition-colors disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-white/70 ${DRYING_TOUCH_HEIGHT}`}
                >
                  {dryingMode === 'now'
                    ? (startPending
                        ? t('printers.drying.startingDrying')
                        : restarting ? t('printers.drying.restartWithSettings') : t('printers.drying.start'))
                    : dryingMode === 'repeat'
                      ? t('printers.drying.createSchedule')
                      : t('printers.drying.schedule')}
                </button>
              </div>
              </>)}
            </div>
          </>,
          document.body,
        );
      })()}
    </Card>
  );
});

function MacrosPanel({
  printer,
  macroExecuting,
  onClose,
}: {
  printer: Printer;
  macroExecuting: string | null;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();

  const { data: macros, isLoading } = useQuery({
    queryKey: ['macros'],
    queryFn: macrosApi.getMacros,
  });

  const executeMutation = useMutation({
    mutationFn: (macroId: number) => macrosApi.executeMacro(macroId, printer.id),
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  // Filter macros: match printer model + swap_mode requirement + swap_profile binding.
  const filteredMacros = (macros || []).filter((macro: Macro) => {
    if (!macro.enabled) return false;
    if (!macro.gcode || !macro.gcode.trim()) return false;
    const models = macro.printer_models;
    if (!models.includes('*') && (!printer.model || !models.includes(printer.model))) return false;
    if (macro.swap_mode_only && !printer.swap_mode_enabled) return false;
    // Profile-bound macro → only for printers with the same profile selected.
    // Generic (null) macros stay visible on every printer.
    if (macro.swap_profile && macro.swap_profile !== printer.swap_profile) return false;
    return true;
  });

  const isBusy = executeMutation.isPending || !!macroExecuting;

  return (
    <Modal onClose={onClose} title={`${t('printers.macros')} - ${printer.name}`} size="sm">
      <div className="p-3 max-h-64 overflow-y-auto">
        {isLoading ? (
          <div className="flex justify-center py-4">
            <Loader2 className="w-5 h-5 animate-spin text-bambu-gray" />
          </div>
        ) : filteredMacros.length === 0 ? (
          <p className="text-sm text-bambu-gray text-center py-4">{t('printers.noMacros')}</p>
        ) : (
          <div className="space-y-1">
            {filteredMacros.map((macro: Macro) => {
              const isSending = executeMutation.isPending && executeMutation.variables === macro.id;
              const isRunning = macroExecuting === macro.name;
              return (
                <button
                  key={macro.id}
                  className="w-full px-3 py-2 text-left text-sm text-white hover:bg-bambu-dark-tertiary rounded-lg flex items-center justify-between gap-2 disabled:opacity-50"
                  onClick={() => executeMutation.mutate(macro.id)}
                  disabled={isBusy}
                >
                  <div>
                    <div className="font-medium">{macro.name}</div>
                    <div className="text-xs text-bambu-gray">
                      {isRunning
                        ? t('printers.macroAwaitingResponse')
                        : `${macro.gcode.split('\n').length} ${t('printers.macroLines')}`}
                    </div>
                  </div>
                  {isSending || isRunning ? (
                    <Loader2 className="w-4 h-4 animate-spin text-bambu-green flex-shrink-0" />
                  ) : (
                    <Play className="w-4 h-4 text-bambu-gray flex-shrink-0" />
                  )}
                </button>
              );
            })}
          </div>
        )}
      </div>
    </Modal>
  );
}


// A diagnostic applies only to the connection settings checked by that request.
function usePrinterPreflight(onPassed: () => void) {
  const revision = useRef(0);
  const save = useRef(onPassed);
  const [checkingSave, setCheckingSave] = useState(false);
  const [saveWarning, setSaveWarning] = useState<PrinterDiagnosticResult | null>(null);

  useLayoutEffect(() => {
    save.current = onPassed;
  }, [onPassed]);
  useLayoutEffect(() => () => { revision.current += 1; }, []);

  const reset = () => {
    revision.current += 1;
    setCheckingSave(false);
    setSaveWarning(null);
  };

  const check = async (connection: Parameters<typeof api.diagnoseConnection>[0]) => {
    const request = ++revision.current;
    setCheckingSave(true);
    setSaveWarning(null);
    let warning: PrinterDiagnosticResult | null = null;
    try {
      const result = await api.diagnoseConnection(connection);
      if (result.checks.some((item) => item.status === 'fail')) warning = result;
    } catch {
      // Diagnostic infrastructure failed. Keep the save available.
    }
    if (request !== revision.current) return;
    setCheckingSave(false);
    if (warning) {
      setSaveWarning(warning);
      return;
    }
    save.current();
  };

  return { checkingSave, saveWarning, reset, check };
}

/** Whether AutoQueue may place jobs on the printer. */
function AutoQueueField({ checked, onChange, disabled }: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <div>
      <label className={`flex items-center gap-2 ${disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}`}>
        <input
          type="checkbox"
          checked={checked}
          disabled={disabled}
          onChange={(e) => onChange(e.target.checked)}
          className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
        />
        <span className="text-sm text-white">{t('printers.modal.takesAutoQueue')}</span>
      </label>
      <p className="text-xs text-bambu-gray mt-1 ml-6">{t('printers.modal.takesAutoQueueHint')}</p>
    </div>
  );
}

export function AddPrinterModal({
  onClose,
  onAdd,
  existingSerials,
}: {
  onClose: () => void;
  onAdd: (data: PrinterCreate) => void;
  existingSerials: string[];
}) {
  const { t } = useTranslation();
  const [form, setForm] = useState<PrinterCreate>({
    name: '',
    serial_number: '',
    ip_address: '',
    access_code: '',
    model: '',
    location_id: null as number | null,
    tag_ids: [] as number[],
    cleanup_after_print: false,
    // 0 = disabled, matching the backend default. Recycling a live MQTT link
    // on a timer is what broke swap-macro waits and blanked skip-objects state.
    mqtt_connection_timeout: 0,
    wear_cost_per_hour: null as number | null,
    stagger_interval_minutes: 0,
    stagger_load: null as number | null,
    swap_mode_enabled: false,
    swap_profile: null,
    require_plate_clear: true,
    auto_distribute_eligible: true,
  });

  // Swap profile catalog for dropdowns in the form.
  const { data: swapProfiles } = useQuery({
    queryKey: ['macros', 'swap-profiles'],
    queryFn: macrosApi.getSwapProfiles,
    staleTime: Infinity,
  });

  const [showAccessCode, setShowAccessCode] = useState(false);

  // Discovery state
  const [discovering, setDiscovering] = useState(false);
  const [discovered, setDiscovered] = useState<DiscoveredPrinter[]>([]);
  const [discoveryError, setDiscoveryError] = useState('');
  const [hasScanned, setHasScanned] = useState(false);
  const [isDocker, setIsDocker] = useState(false);
  const [detectedSubnets, setDetectedSubnets] = useState<string[]>([]);
  const [subnet, setSubnet] = useState('');
  // Custom subnet — `__custom__` sentinel in the dropdown reveals a CIDR text
  // input so users can scan a subnet BamDude isn't directly on (printer behind
  // a router on a different L3 segment — SSDP multicast won't cross that
  // boundary, only an active unicast scan will). #1564
  const [customSubnet, setCustomSubnet] = useState('');
  const [useCustomSubnet, setUseCustomSubnet] = useState(false);
  const [scanProgress, setScanProgress] = useState({ scanned: 0, total: 0 });
  const [showDiagnostic, setShowDiagnostic] = useState(false);

  const preflight = usePrinterPreflight(() => onAdd(form));

  const handleAddSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void preflight.check({
      ip_address: form.ip_address.trim(),
      serial_number: form.serial_number.trim() || undefined,
      access_code: form.access_code || undefined,
      model: form.model || undefined,
    });
  };

  // Fetch discovery info on mount + restore the last custom CIDR the user
  // typed (kept in localStorage so they don't retype `10.1.1.0/24` every time
  // they open this modal).
  useEffect(() => {
    discoveryApi.getInfo().then(info => {
      setIsDocker(info.is_docker);
      if (info.subnets.length > 0) {
        setDetectedSubnets(info.subnets);
        setSubnet(info.subnets[0]);
      }
    }).catch(() => {
      // Ignore errors, assume not Docker
    });
    try {
      const saved = localStorage.getItem('bamdude.discovery.customSubnet');
      if (saved) setCustomSubnet(saved);
    } catch {
      // localStorage unavailable (private mode, quota); recall is opportunistic
    }
  }, []);

  // Filter out already-added printers
  const newPrinters = discovered.filter(p => !existingSerials.includes(p.serial));

  const startDiscovery = async () => {
    setDiscoveryError('');
    setDiscovered([]);
    setDiscovering(true);
    setHasScanned(false);
    setScanProgress({ scanned: 0, total: 0 });

    // Native installs fall back to subnet scanning when the user picks
    // "Custom" — SSDP can't reach a printer on a different L3 segment (#1564).
    // Docker mode always uses subnet scan (multicast unavailable).
    const scanCidr = useCustomSubnet ? customSubnet.trim() : subnet;
    const wantsSubnetScan = isDocker || useCustomSubnet;

    if (wantsSubnetScan && useCustomSubnet) {
      try {
        localStorage.setItem('bamdude.discovery.customSubnet', scanCidr);
      } catch {
        // localStorage write best-effort; user just retypes next time
      }
    }

    try {
      if (wantsSubnetScan) {
        await discoveryApi.startSubnetScan(scanCidr);

        // Poll for scan status and results
        const pollInterval = setInterval(async () => {
          try {
            const status = await discoveryApi.getScanStatus();
            setScanProgress({ scanned: status.scanned, total: status.total });

            const printers = await discoveryApi.getDiscoveredPrinters();
            setDiscovered(printers);

            if (!status.running) {
              clearInterval(pollInterval);
              setDiscovering(false);
              setHasScanned(true);
            }
          } catch (e) {
            console.error('Failed to get scan status:', e);
          }
        }, 500);
      } else {
        // Use SSDP discovery for native installs
        await discoveryApi.startDiscovery(10);

        // Poll for discovered printers every second
        const pollInterval = setInterval(async () => {
          try {
            const printers = await discoveryApi.getDiscoveredPrinters();
            setDiscovered(printers);
          } catch (e) {
            console.error('Failed to get discovered printers:', e);
          }
        }, 1000);

        // Stop after 10 seconds
        setTimeout(async () => {
          clearInterval(pollInterval);
          try {
            await discoveryApi.stopDiscovery();
          } catch {
            // Ignore stop errors
          }
          setDiscovering(false);
          setHasScanned(true);
          // Final fetch
          try {
            const printers = await discoveryApi.getDiscoveredPrinters();
            setDiscovered(printers);
          } catch (e) {
            console.error('Failed to get final discovered printers:', e);
          }
        }, 10000);
      }
    } catch (e) {
      console.error('Failed to start discovery:', e);
      setDiscoveryError(e instanceof Error ? e.message : t('printers.discovery.failedToStart'));
      setDiscovering(false);
      setHasScanned(true);
    }
  };

  const selectPrinter = (printer: DiscoveredPrinter) => {
    // Don't pre-fill serial if it's a placeholder (unknown-*) - user needs to enter actual serial
    const serialNumber = printer.serial.startsWith('unknown-') ? '' : printer.serial;
    preflight.reset();
    setForm({
      ...form,
      name: printer.name || '',
      serial_number: serialNumber,
      ip_address: printer.ip_address,
      model: mapModelCode(printer.model),
    });
    // Clear discovery results after selection
    setDiscovered([]);
  };

  // Cleanup discovery on unmount
  useEffect(() => {
    return () => {
      discoveryApi.stopDiscovery().catch(() => {});
      discoveryApi.stopSubnetScan().catch(() => {});
    };
  }, []);

  return (
    <Modal onClose={onClose} title={t('printers.addPrinter')} size="2xl">
      <div className="p-4">
        {/* Discovery Section - full width */}
        <div className="mb-4 pb-4 border-b border-bambu-dark-tertiary">
          {/* Subnet picker — always visible. The dropdown lists detected
              interface subnets and a "Custom..." sentinel that reveals a
              CIDR text input for printers on a different L3 segment (router,
              VLAN, etc.). #1564 */}
          <div className="mb-3">
            <label className="block text-sm text-bambu-gray mb-1">
              {t('printers.discovery.subnetToScan')}
            </label>
            {detectedSubnets.length > 0 ? (
              <Select
                size="sm"
                className="w-full"
                value={useCustomSubnet ? '__custom__' : subnet}
                onChange={(e) => {
                  if (e.target.value === '__custom__') {
                    setUseCustomSubnet(true);
                  } else {
                    setUseCustomSubnet(false);
                    setSubnet(e.target.value);
                  }
                }}
                disabled={discovering}
              >
                {detectedSubnets.map(s => (
                  <option key={s} value={s}>{s}</option>
                ))}
                <option value="__custom__">{t('printers.discovery.customSubnetOption')}</option>
              </Select>
            ) : (
              <input
                type="text"
                className="w-full px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-sm"
                value={subnet}
                onChange={(e) => setSubnet(e.target.value)}
                placeholder="192.168.1.0/24"
                disabled={discovering}
              />
            )}
            {useCustomSubnet && (
              <input
                type="text"
                aria-label={t('printers.discovery.customSubnetLabel')}
                className="mt-2 w-full px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-sm"
                value={customSubnet}
                onChange={(e) => setCustomSubnet(e.target.value)}
                placeholder="10.1.1.0/24"
                disabled={discovering}
              />
            )}
            <p className="mt-1 text-xs text-bambu-gray">
              {isDocker
                ? t('printers.discovery.dockerNote')
                : t('printers.discovery.customSubnetNote')}
            </p>
          </div>

          <Button
            type="button"
            variant="secondary"
            onClick={startDiscovery}
            disabled={discovering}
            className="w-full"
          >
            {discovering ? (
              <>
                <Loader2 className="w-4 h-4 animate-spin" />
                {(isDocker || useCustomSubnet) && scanProgress.total > 0
                  ? t('printers.discovery.scanProgress', { scanned: scanProgress.scanned, total: scanProgress.total })
                  : t('printers.discovery.scanning')}
              </>
            ) : (
              <>
                <Search className="w-4 h-4" />
                {(isDocker || useCustomSubnet) ? t('printers.discovery.scanSubnet') : t('printers.discovery.discoverNetwork')}
              </>
            )}
          </Button>

          {discoveryError && (
            <div className="mt-2 text-sm text-red-700 dark:text-red-400">{discoveryError}</div>
          )}

          {newPrinters.length > 0 && (
            <div className="mt-3 space-y-2 max-h-40 overflow-y-auto">
              {newPrinters.map((printer) => (
                <div
                  key={printer.serial}
                  className="flex items-center justify-between p-2 bg-bambu-dark rounded-lg hover:bg-bambu-dark-secondary cursor-pointer transition-colors"
                  onClick={() => selectPrinter(printer)}
                >
                  <div className="min-w-0 flex-1">
                    <p className="font-medium text-white text-sm truncate">
                      {printer.name || printer.serial}
                    </p>
                    <p className="text-xs text-bambu-gray truncate">
                      {mapModelCode(printer.model) || t('printers.discovery.unknown')} • {printer.ip_address}
                      {printer.serial.startsWith('unknown-') && (
                        <span className="text-yellow-500"> • {t('printers.discovery.serialRequired')}</span>
                      )}
                    </p>
                  </div>
                  <ChevronDown className="w-4 h-4 text-bambu-gray -rotate-90 flex-shrink-0 ml-2" />
                </div>
              ))}
            </div>
          )}

          {discovering && (
            <p className="mt-2 text-sm text-bambu-gray text-center">
              {(isDocker || useCustomSubnet) ? t('printers.discovery.scanningSubnet') : t('printers.discovery.scanningNetwork')}
            </p>
          )}

          {hasScanned && !discovering && discovered.length === 0 && (
            <p className="mt-2 text-sm text-bambu-gray text-center">
              {(isDocker || useCustomSubnet) ? t('printers.discovery.noPrintersFoundSubnet') : t('printers.discovery.noPrintersFoundNetwork')}
            </p>
          )}

          {hasScanned && !discovering && discovered.length > 0 && newPrinters.length === 0 && (
            <p className="mt-2 text-sm text-bambu-gray text-center">
              {t('printers.discovery.allConfigured')}
            </p>
          )}
        </div>
        <form onSubmit={handleAddSubmit}>
          {/* Two-column grid */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {/* Left column - Connection */}
            <div className="space-y-3">
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.name')}</label>
                <input
                  type="text"
                  required
                  className="w-full px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  placeholder={t('printers.modal.myPrinter')}
                />
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.ipAddress')}</label>
                <input
                  {...NO_AUTOFILL}
                  type="text"
                  required
                  pattern="(\d{1,3}(\.\d{1,3}){3}|[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*)"
                  className="w-full px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  value={form.ip_address}
                  onChange={(e) => {
                    preflight.reset();
                    setForm({ ...form, ip_address: e.target.value });
                  }}
                  placeholder="192.168.1.100 or printer.local"
                />
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.serialNumber')}</label>
                <input
                  {...NO_AUTOFILL}
                  type="text"
                  required
                  className="w-full px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  value={form.serial_number}
                  onChange={(e) => {
                    preflight.reset();
                    setForm({ ...form, serial_number: e.target.value });
                  }}
                  placeholder="01P00A000000000"
                />
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.accessCode')}</label>
                <div className="relative">
                  <input
                    {...NO_AUTOFILL_SECRET}
                    type={showAccessCode ? 'text' : 'password'}
                    required
                    className="w-full px-3 py-1.5 pr-10 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    value={form.access_code}
                    onChange={(e) => {
                      preflight.reset();
                      setForm({ ...form, access_code: e.target.value });
                    }}
                    placeholder={t('printers.modal.fromPrinterSettings')}
                  />
                  <button
                    type="button"
                    onClick={() => setShowAccessCode(!showAccessCode)}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 text-bambu-gray hover:text-white transition-colors"
                    aria-label={showAccessCode ? t('virtualPrinter.accessCode.hide') : t('virtualPrinter.accessCode.reveal')}
                  >
                    {showAccessCode ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                  </button>
                </div>
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.modal.modelOptional')}</label>
                <Select
                  size="sm"
                  className="w-full"
                  value={form.model || ''}
                  onChange={(e) => setForm({ ...form, model: e.target.value })}
                >
                  <option value="">{t('printers.modal.selectModel')}</option>
                  <optgroup label={t('printers.modal.series', { name: 'H3' })}>
                    <option value="H3C">H3C</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'H2' })}>
                    <option value="H2C">H2C</option>
                    <option value="H2D">H2D</option>
                    <option value="H2D Pro">H2D Pro</option>
                    <option value="H2S">H2S</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'X2' })}>
                    <option value="X2D">X2D</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'X1' })}>
                    <option value="X1E">X1E</option>
                    <option value="X1C">X1 Carbon</option>
                    <option value="X1">X1</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'P' })}>
                    <option value="P3C">P3C</option>
                    <option value="P2S">P2S</option>
                    <option value="P1S">P1S</option>
                    <option value="P1P">P1P</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'A1' })}>
                    <option value="A1">A1</option>
                    <option value="A1 Mini">A1 Mini</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'A2' })}>
                    <option value="A2L">A2L</option>
                  </optgroup>
                </Select>
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.modal.locationGroup')}</label>
                <PrinterLocationSelect
                  value={form.location_id ?? null}
                  onChange={(id) => setForm({ ...form, location_id: id })}
                  allowCreate
                />
                <p className="text-xs text-bambu-gray mt-1">{t('printers.locationHelp')}</p>
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.modal.tags')}</label>
                <PrinterTagsSelect
                  value={form.tag_ids ?? []}
                  onChange={(ids) => setForm({ ...form, tag_ids: ids })}
                  allowCreate
                />
              </div>
            </div>

            {/* Right column - Settings */}
            <div className="space-y-3">
              <div>
                <div className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    id="cleanup_after_print"
                    checked={form.cleanup_after_print}
                    onChange={(e) => setForm({ ...form, cleanup_after_print: e.target.checked })}
                    className="accent-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <label htmlFor="cleanup_after_print" className="text-sm text-bambu-gray">
                    {t('printers.modal.cleanupAfterPrintLabel')}
                  </label>
                </div>
                <p className="text-xs text-bambu-gray mt-1 ml-6">{t('printers.modal.cleanupAfterPrintHint')}</p>
              </div>
              <div>
                <label className="block text-sm font-medium text-bambu-gray mb-1">
                  {t('printers.modal.mqttConnectionTimeoutLabel')}
                </label>
                <div className="flex items-center gap-2">
                  <NumberInput
                    min={0}
                    max={3600}
                    value={form.mqtt_connection_timeout}
                    onChange={(v) => setForm({ ...form, mqtt_connection_timeout: v })}
                    integer
                    fallback={0}
                    className="w-24 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green"
                  />
                  <span className="text-xs text-bambu-gray">{t('printers.modal.mqttConnectionTimeoutHint')}</span>
                </div>
              </div>
              <div>
                <label className="block text-sm font-medium text-bambu-gray mb-1">
                  {t('printers.modal.wearCostPerHourLabel')}
                </label>
                <NumberInput
                  allowEmpty
                  min={0}
                  max={100000}
                  step="any"
                  value={form.wear_cost_per_hour}
                  onChange={(v) => setForm({ ...form, wear_cost_per_hour: v })}
                  className="w-32 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green"
                />
                <p className="text-xs text-bambu-gray mt-1">{t('printers.modal.wearCostPerHourHint')}</p>
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.modal.staggerInterval')}</label>
                <div className="flex items-center gap-2">
                  <NumberInput
                    min={0}
                    max={60}
                    value={form.stagger_interval_minutes ?? 0}
                    onChange={(v) => setForm({ ...form, stagger_interval_minutes: v })}
                    integer
                    fallback={0}
                    className="w-24 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green"
                  />
                  <span className="text-xs text-bambu-gray">{t('printers.modal.staggerIntervalHint')}</span>
                </div>
              </div>
              <StaggerLoadField model={form.model} value={form.stagger_load} onChange={(v) => setForm({ ...form, stagger_load: v })} />
              {(() => {
                const modelProfiles = (swapProfiles ?? []).filter((p) =>
                  form.model ? p.models.includes(form.model) : false
                );
                if (modelProfiles.length === 0) return null;
                return (
                  <>
                    <div>
                      <label className="flex items-center gap-2 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={form.swap_mode_enabled ?? false}
                          onChange={(e) => {
                            const enabled = e.target.checked;
                            setForm({
                              ...form,
                              swap_mode_enabled: enabled,
                              swap_profile: enabled
                                ? (form.swap_profile ?? modelProfiles[0]?.id ?? null)
                                : null,
                              ...(enabled ? { require_plate_clear: false } : {}),
                            });
                          }}
                          className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                        />
                        <span className="text-sm text-white">{t('printers.modal.swapMode')}</span>
                      </label>
                      <p className="text-xs text-bambu-gray mt-1 ml-6">{t('printers.modal.swapModeHint')}</p>
                    </div>
                    {form.swap_mode_enabled && (
                      <div className="ml-6">
                        <label className="block text-xs text-bambu-gray mb-1">
                          {t('printers.modal.swapProfile')}
                        </label>
                        <Select
                          className="w-full"
                          value={form.swap_profile ?? ''}
                          onChange={(e) => setForm({ ...form, swap_profile: e.target.value || null })}
                        >
                          {modelProfiles.map((p) => (
                            <option key={p.id} value={p.id}>{p.label}</option>
                          ))}
                        </Select>
                        {form.swap_profile && (
                          <p className="text-xs text-bambu-gray mt-1">
                            {modelProfiles.find((p) => p.id === form.swap_profile)?.description}
                          </p>
                        )}
                      </div>
                    )}
                  </>
                );
              })()}
              <AutoQueueField checked={form.auto_distribute_eligible ?? true}
                onChange={(auto_distribute_eligible) => setForm({ ...form, auto_distribute_eligible })} />
              {!form.swap_mode_enabled && (
              <div>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={form.require_plate_clear ?? true}
                    onChange={(e) => setForm({ ...form, require_plate_clear: e.target.checked })}
                    className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <span className="text-sm text-white">{t('printers.modal.requirePlateClear')}</span>
                </label>
                <p className="text-xs text-bambu-gray mt-1 ml-6">{t('printers.modal.requirePlateClearHint')}</p>
              </div>
              )}
            </div>
          </div>

          {/* Manual connection diagnostic — run it against the entered
              connection before saving (e.g. to debug a discovery miss). */}
          <button
            type="button"
            onClick={() => setShowDiagnostic(true)}
            className="mt-4 w-full flex items-center justify-center gap-2 px-3 py-2 text-sm bg-bambu-dark border border-bambu-dark-tertiary hover:bg-bambu-dark-tertiary text-white rounded-lg transition-colors"
          >
            <Stethoscope className="w-4 h-4" />
            {t('diagnostic.runButton')}
          </button>
          {/* Buttons - full width. On a failed pre-flight, swap in a warning
              with the failing checks + an explicit "save anyway". */}
          {preflight.saveWarning ? (
            <div className="mt-3 rounded-lg bg-amber-50 dark:bg-amber-500/10 border border-amber-300 dark:border-amber-500/30 p-3 space-y-3">
              <div className="flex items-start gap-2">
                <AlertTriangle className="w-4 h-4 mt-0.5 flex-shrink-0 text-amber-600 dark:text-amber-400" />
                <p className="text-sm text-amber-700 dark:text-amber-300">{t('printers.addPreflight.warning')}</p>
              </div>
              <DiagnosticChecklist result={preflight.saveWarning} />
              <div className="flex gap-3">
                <Button type="submit" variant="secondary" className="flex-1">
                  {t('printers.addPreflight.checkAgain')}
                </Button>
                <Button type="button" onClick={() => onAdd(form)} className="flex-1">
                  {t('printers.addPreflight.saveAnyway')}
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex gap-3 pt-4">
              <Button type="button" variant="secondary" onClick={onClose} className="flex-1">
                {t('common.cancel')}
              </Button>
              <Button type="submit" disabled={preflight.checkingSave} className="flex-1">
                {preflight.checkingSave ? t('printers.addPreflight.checking') : t('printers.addPrinter')}
              </Button>
            </div>
          )}
        </form>
        {showDiagnostic && (
          <ConnectionDiagnosticModal
            connection={{
              ip_address: form.ip_address.trim(),
              serial_number: form.serial_number.trim() || undefined,
              access_code: form.access_code || undefined,
              model: form.model || undefined,
            }}
            printerName={form.name || null}
            onClose={() => setShowDiagnostic(false)}
          />
        )}
      </div>
    </Modal>
  );
}

function FirmwareUpdateModal({
  printer,
  firmwareInfo,
  printerIdle,
  onClose,
}: {
  printer: Printer;
  firmwareInfo: FirmwareUpdateInfo;
  // The live card state: a firmware file is written only to a printer seen idle.
  printerIdle: boolean;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const canUpdate = hasPermission('firmware:update');
  const [uploadStatus, setUploadStatus] = useState<FirmwareUploadStatus | null>(null);
  const [isUploading, setIsUploading] = useState(false);
  const [pollInterval, setPollInterval] = useState<NodeJS.Timeout | null>(null);
  const [selectedVersion, setSelectedVersion] = useState<string | null>(
    firmwareInfo.update_available ? firmwareInfo.latest_version : null,
  );

  // Prepare check query — runs when a version is selected and user can update.
  // Keying on selectedVersion so switching targets re-runs the pre-flight.
  const { data: prepareInfo, isLoading: isPreparing } = useQuery({
    // ...and on idleness, so a job that starts (or ends) while the dialog is
    // open re-runs the pre-flight instead of leaving a 30 s old answer on screen.
    queryKey: ['firmwarePrepare', printer.id, selectedVersion, printerIdle],
    queryFn: () => firmwareApi.prepareUpload(printer.id, selectedVersion ?? undefined),
    staleTime: 30000,
    enabled: !!selectedVersion && canUpdate && !isUploading,
  });

  // Start upload mutation
  const uploadMutation = useMutation({
    mutationFn: () => firmwareApi.startUpload(printer.id, selectedVersion ?? undefined),
    onSuccess: () => {
      setIsUploading(true);
      // Start polling for status
      const interval = setInterval(async () => {
        try {
          const status = await firmwareApi.getUploadStatus(printer.id);
          setUploadStatus(status);
          if (status.status === 'complete' || status.status === 'error') {
            clearInterval(interval);
            setPollInterval(null);
            setIsUploading(false);
            if (status.status === 'complete') {
              showToast(t('printers.firmwareModal.uploadedToast'), 'success');
              queryClient.invalidateQueries({ queryKey: ['firmwareUpdate', printer.id] });
            }
          }
        } catch {
          // Ignore errors during polling
        }
      }, 2000);
      setPollInterval(interval);
    },
    onError: (error: Error) => {
      showToast(t('printers.firmwareModal.uploadFailed', { error: error.message }), 'error');
      setIsUploading(false);
    },
  });

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      if (pollInterval) clearInterval(pollInterval);
    };
  }, [pollInterval]);

  const handleStartUpload = () => {
    setUploadStatus(null);
    uploadMutation.mutate();
  };

  return (
    <Modal
      onClose={onClose}
      hideClose
      ariaLabel={firmwareInfo.update_available ? t('printers.firmwareModal.title') : t('printers.firmwareModal.titleUpToDate')}
      size="md"
    >
      <div className="p-4">
        <div className="flex items-start gap-3 mb-4">
          <div className={`p-2 rounded-full ${firmwareInfo.update_available ? 'bg-orange-100 dark:bg-orange-500/20' : 'bg-status-ok/20'}`}>
            {firmwareInfo.update_available
              ? <Download className="w-5 h-5 text-orange-600 dark:text-orange-400" />
              : <CheckCircle className="w-5 h-5 text-status-ok" />}
          </div>
          <div className="flex-1">
            <h3 className="text-lg font-semibold text-white">
              {firmwareInfo.update_available ? t('printers.firmwareModal.title') : t('printers.firmwareModal.titleUpToDate')}
            </h3>
            <p className="text-sm text-bambu-gray mt-1">
              {printer.name}
            </p>
          </div>
        </div>

        {/* Version Info — displays the currently-selected target's release notes,
            or the latest version's when nothing is selected. */}
        {(() => {
          const selectedEntry = selectedVersion
            ? firmwareInfo.available_versions?.find((v) => v.version === selectedVersion)
            : null;
          const displayVersion = selectedVersion ?? firmwareInfo.latest_version;
          const displayNotes = selectedEntry?.release_notes ?? firmwareInfo.release_notes;
          const showSecondLine = !!displayVersion && displayVersion !== firmwareInfo.current_version;
          return (
            <div className="bg-bambu-dark rounded-lg p-3 mb-4">
              <div className="flex justify-between items-center text-sm">
                <span className="text-bambu-gray">{t('printers.firmwareModal.currentVersion')}</span>
                <span className={`font-mono ${showSecondLine ? 'text-white' : 'text-status-ok'}`}>
                  {firmwareInfo.current_version || t('common.unknown')}
                </span>
              </div>
              {showSecondLine && (
                <div className="flex justify-between items-center text-sm mt-1">
                  <span className="text-bambu-gray">{t('printers.firmwareModal.latestVersion')}</span>
                  <span className="text-orange-700 dark:text-orange-400 font-mono">{displayVersion}</span>
                </div>
              )}
              {displayNotes && (
                <details className="mt-3 text-sm" open={!showSecondLine} key={displayVersion ?? 'none'}>
                  <summary className={`cursor-pointer hover:underline ${showSecondLine ? 'text-orange-700 dark:text-orange-400' : 'text-status-ok'}`}>
                    {t('printers.firmwareModal.releaseNotes')}
                  </summary>
                  <div className="mt-2 text-bambu-gray text-xs max-h-40 overflow-y-auto whitespace-pre-wrap">
                    {displayNotes}
                  </div>
                </details>
              )}
            </div>
          );
        })()}

        {/* Available versions list — newest-first picker supporting rollback.
            Hidden once upload is running or completed. */}
        {firmwareInfo.available_versions && firmwareInfo.available_versions.length > 0 && !isUploading && uploadStatus?.status !== 'complete' && (
          <div className="mb-4">
            <div className="text-xs text-bambu-gray mb-2">{t('printers.firmwareModal.availableVersions')}</div>
            <div className="max-h-56 overflow-y-auto border border-bambu-dark-tertiary rounded-lg divide-y divide-bambu-dark-tertiary">
              {firmwareInfo.available_versions.map((v) => {
                const isCurrent = firmwareInfo.current_version === v.version;
                const isSelected = selectedVersion === v.version;
                const cmp = firmwareInfo.current_version
                  ? compareFwVersions(v.version, firmwareInfo.current_version)
                  : 0;
                const relLabel = isCurrent
                  ? t('printers.firmwareModal.currentBadge')
                  : cmp > 0
                    ? t('printers.firmwareModal.newerBadge')
                    : t('printers.firmwareModal.olderBadge');
                const relClass = isCurrent
                  ? 'text-bambu-gray'
                  : cmp > 0
                    ? 'text-orange-700 dark:text-orange-400'
                    : 'text-blue-700 dark:text-blue-400';
                return (
                  <button
                    key={v.version}
                    type="button"
                    disabled={!v.file_available || !canUpdate || isCurrent}
                    onClick={() => setSelectedVersion(v.version)}
                    className={`w-full text-left px-3 py-2 text-sm flex items-center justify-between gap-2 transition-colors ${
                      isSelected ? 'bg-orange-50 dark:bg-orange-500/10' : 'hover:bg-bambu-dark'
                    } ${!v.file_available || !canUpdate || isCurrent ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer'}`}
                  >
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="font-mono text-white">{v.version}</span>
                      <span className={`text-xs ${relClass}`}>{relLabel}</span>
                    </div>
                    <span className={`text-xs px-2 py-0.5 rounded-full ${
                      isCurrent
                        ? 'bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-400 border border-blue-300 dark:border-blue-500/30'
                        : v.file_available
                          ? 'bg-bambu-green/15 text-bambu-green border border-bambu-green/30'
                          : 'bg-bambu-gray/10 text-bambu-gray border border-bambu-gray/30'
                    }`}>
                      {isCurrent
                        ? t('printers.firmwareModal.installed')
                        : v.file_available
                        ? t('printers.firmwareModal.usable')
                        : t('printers.firmwareModal.unavailable')}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {/* Status / Progress (only when a version is selected) */}
        {!selectedVersion ? null : isPreparing ? (
          <div className="flex items-center gap-2 text-bambu-gray text-sm mb-4">
            <Loader2 className="w-4 h-4 animate-spin" />
            {t('printers.firmwareModal.checkingPrereqs')}
          </div>
        ) : prepareInfo && !isUploading && !uploadStatus ? (
          <div className="mb-4">
            {prepareInfo.can_proceed ? (
              <div className="flex items-center gap-2 text-bambu-green text-sm">
                <Box className="w-4 h-4" />
                {t('printers.firmwareModal.sdCardReady')}
              </div>
            ) : (
              <div className="space-y-1">
                {prepareInfo.errors.map((error, i) => (
                  <div key={i} className="flex items-center gap-2 text-red-700 dark:text-red-400 text-sm">
                    <AlertCircle className="w-4 h-4 flex-shrink-0" />
                    {error}
                  </div>
                ))}
              </div>
            )}
          </div>
        ) : null}

        {/* Upload Progress */}
        {(isUploading || uploadStatus) && uploadStatus && (
          <div className="mb-4">
            <div className="flex items-center justify-between text-sm mb-1">
              <span className="text-bambu-gray capitalize">{uploadStatus.status}</span>
              <span className="text-white">{uploadStatus.progress}%</span>
            </div>
            <div className="w-full bg-bambu-dark-tertiary rounded-full h-2">
              <div
                className={`h-2 rounded-full transition-all ${
                  uploadStatus.status === 'error' ? 'bg-status-error' :
                  uploadStatus.status === 'complete' ? 'bg-status-ok' : 'bg-orange-500'
                } ${uploadStatus.status === 'uploading' ? 'animate-pulse' : ''}`}
                style={{ width: `${uploadStatus.progress}%` }}
              />
            </div>
            <p className="text-xs text-bambu-gray mt-1">{uploadStatus.message}</p>
            {uploadStatus.error && (
              <p className="text-xs text-red-700 dark:text-red-400 mt-1">{uploadStatus.error}</p>
            )}
          </div>
        )}

        {/* Success Message */}
        {uploadStatus?.status === 'complete' && (
          <div className="bg-bambu-green/10 border border-bambu-green/30 rounded-lg p-3 mb-4">
            <p className="text-sm text-bambu-green font-medium mb-2">
              {t('printers.firmwareModal.uploadedSuccess')}
            </p>
            <p className="text-xs text-bambu-gray">
              {t('printers.firmwareModal.applyInstructions')}
            </p>
            <ol className="text-xs text-bambu-gray mt-1 list-decimal list-inside space-y-1">
              <li dangerouslySetInnerHTML={{ __html: t('printers.firmwareModal.step1') }} />
              <li dangerouslySetInnerHTML={{ __html: t('printers.firmwareModal.step2') }} />
              <li dangerouslySetInnerHTML={{ __html: t('printers.firmwareModal.step3') }} />
              <li>{t('printers.firmwareModal.step4')}</li>
            </ol>
          </div>
        )}

        {/* Buttons */}
        <div className="flex gap-2 justify-end">
          <Button variant="secondary" onClick={onClose}>
            {uploadStatus?.status === 'complete' ? t('printers.firmwareModal.done') : t('common.cancel')}
          </Button>
          {prepareInfo?.can_proceed && printerIdle && !isUploading && uploadStatus?.status !== 'complete' && canUpdate && (
            <Button
              onClick={handleStartUpload}
              disabled={uploadMutation.isPending}
            >
              {uploadMutation.isPending ? (
                <>
                  <Loader2 className="w-4 h-4 animate-spin mr-2" />
                  {t('printers.firmwareModal.starting')}
                </>
              ) : (
                <>
                  <Download className="w-4 h-4 mr-2" />
                  {t('printers.firmwareModal.uploadFirmware')}
                </>
              )}
            </Button>
          )}
        </div>
      </div>
    </Modal>
  );
}

// Exported for the same reason AddPrinterModal is: the dialog is mounted
// directly in a test (PrintersPageEditAmsCompat), which is the only way to
// exercise what it PATCHes without driving the whole page.
export function EditPrinterModal({
  printer,
  onClose,
}: {
  printer: Printer;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const fromAfar = useFromAfar();
  const [form, setForm] = useState({
    name: printer.name,
    ip_address: printer.ip_address,
    access_code: '',
    model: printer.model || '',
    location_id: printer.location?.id ?? null,
    tag_ids: printer.tags?.map((tag) => tag.id) ?? [],
    is_active: printer.is_active,
    cleanup_after_print: printer.cleanup_after_print ?? false,
    mqtt_connection_timeout: printer.mqtt_connection_timeout ?? 0,
    wear_cost_per_hour: (printer.wear_cost_per_hour ?? null) as number | null,
    dispatch_priority: (printer.dispatch_priority ?? null) as number | null,
    stagger_interval_minutes: printer.stagger_interval_minutes ?? 0,
    stagger_load: (printer.stagger_load ?? null) as number | null,
    swap_mode_enabled: printer.swap_mode_enabled ?? false,
    swap_profile: (printer.swap_profile ?? null) as string | null,
    require_plate_clear: printer.require_plate_clear ?? true,
    plate_capacity: (printer.plate_capacity ?? null) as number | null,
    plate_changer_show_count: printer.plate_changer_show_count ?? true,
    // An older backend sends no `ams_policies` at all, hence the optional read.
    ams_compat: printer.ams_policies?.backup_compatibility ?? DEFAULT_BACKUP_COMPATIBILITY,
    auto_stock_spool: printer.ams_policies?.auto_stock_spool ?? DEFAULT_AUTO_STOCK_SPOOL,
  });

  // Swap profile catalog for the dropdown (same query as add-form).
  const { data: swapProfiles } = useQuery({
    queryKey: ['macros', 'swap-profiles'],
    queryFn: macrosApi.getSwapProfiles,
    staleTime: Infinity,
  });
  const { data: uiPreferences } = useUiPreferences();
  const currency = getCurrencySymbol(uiPreferences?.currency || 'USD');

  const [showAccessCode, setShowAccessCode] = useState(false);

  // AutoQueue is the printer's queue's own fact, not the printer's: read and written there. Null = untouched.
  const { hasPermission } = useAuth();
  const { data: queues } = useQuery({
    queryKey: ['queues'],
    queryFn: ({ signal }) => api.getQueues({ signal }),
  });
  const queue = queues?.find((q) => q.printer_id === printer.id);
  const [takesAutoQueue, setTakesAutoQueue] = useState<boolean | null>(null);

  const saveInProgress = useRef(false);
  const updateMutation = useMutation({
    mutationFn: async (data: Partial<PrinterCreate>) => {
      // Out of AutoQueue before the printer is saved, into it only after: never placed on with the old settings.
      const saveQueue = async (takes: boolean) => {
        if (!queue || takesAutoQueue !== takes) return;
        await api.updateQueue(queue.id, { auto_distribute_eligible: takes });
        invalidateQueueViews(queryClient);
      };
      await saveQueue(false);
      await api.updatePrinter(printer.id, data);
      // Saved from here on, whatever becomes of the queue below.
      void invalidatePrinterFleet(queryClient);
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printer.id] });
      await saveQueue(true);
    },
    onSuccess: onClose,
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToUpdate'), 'error'),
    onSettled: () => { saveInProgress.current = false; },
  });

  const doSave = () => {
    if (saveInProgress.current) return;
    const data: Partial<PrinterCreate> = {
      name: form.name,
      ip_address: form.ip_address,
      model: form.model || undefined,
      location_id: form.location_id,
      tag_ids: form.tag_ids,
      is_active: form.is_active,
      cleanup_after_print: form.cleanup_after_print,
      mqtt_connection_timeout: form.mqtt_connection_timeout,
      // An emptied field is sent as null: it clears the rate.
      wear_cost_per_hour: form.wear_cost_per_hour,
      // As upstream's form (#2915): empty clears it, 0 is a real first place, anything else a whole number >= 0.
      dispatch_priority:
        form.dispatch_priority === null ? null : Math.max(0, Math.round(form.dispatch_priority) || 0),
      stagger_interval_minutes: form.stagger_interval_minutes,
      // An emptied field is sent as null: the printer weighs what its model does.
      stagger_load: form.stagger_load,
      swap_mode_enabled: form.swap_mode_enabled,
      swap_profile: form.swap_mode_enabled ? form.swap_profile : null,
      require_plate_clear: form.swap_mode_enabled ? false : form.require_plate_clear,
      // PATCH replaces the whole namespace, so the policy always travels in full.
      ams_policies: { ...backupCompatibilityPatch(form.ams_compat), auto_stock_spool: form.auto_stock_spool },
    };
    // The plate changer (upstream #3575): sent only when changed, so a save never resets the count.
    // Empty or 0 turns counting off.
    const capacity = form.plate_capacity == null || form.plate_capacity < 1 ? null : Math.min(999, Math.round(form.plate_capacity));
    if (capacity !== (printer.plate_capacity ?? null)) {
      data.plate_capacity = capacity;
    }
    if (form.plate_changer_show_count !== (printer.plate_changer_show_count ?? true)) {
      data.plate_changer_show_count = form.plate_changer_show_count;
    }
    // Only include access_code if it was changed
    if (form.access_code) {
      data.access_code = form.access_code;
    }
    saveInProgress.current = true;
    updateMutation.mutate(data);
  };

  const preflight = usePrinterPreflight(doSave);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (saveInProgress.current) return;
    void preflight.check({
      ip_address: form.ip_address.trim(),
      serial_number: printer.serial_number,
      access_code: form.access_code || undefined,
      model: form.model || undefined,
    });
  };

  return (
    <Modal onClose={onClose} title={t('printers.editPrinter')} size="2xl">
      <div className="p-4">
        <form onSubmit={handleSubmit}>
          {/* Two-column grid */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {/* Left column - Connection */}
            <div className="space-y-3">
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.name')}</label>
                <input
                  type="text"
                  required
                  className="w-full px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  placeholder={t('printers.modal.myPrinter')}
                />
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.ipAddress')}</label>
                <input
                  {...NO_AUTOFILL}
                  type="text"
                  required
                  disabled={fromAfar}
                  pattern="(\d{1,3}(\.\d{1,3}){3}|[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*)"
                  className="w-full px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none disabled:text-bambu-gray disabled:cursor-not-allowed"
                  value={form.ip_address}
                  onChange={(e) => {
                    preflight.reset();
                    setForm({ ...form, ip_address: e.target.value });
                  }}
                  placeholder="192.168.1.100 or printer.local"
                />
                {fromAfar && <p className="text-xs text-bambu-gray mt-1">{t('remote.printerAddress')}</p>}
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.serialNumber')}</label>
                <input
                  type="text"
                  disabled
                  className="w-full px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-bambu-gray cursor-not-allowed"
                  value={printer.serial_number}
                />
                <p className="text-xs text-bambu-gray mt-1">{t('printers.serialCannotBeChanged')}</p>
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.accessCode')}</label>
                <div className="relative">
                  <input
                    {...NO_AUTOFILL_SECRET}
                    type={showAccessCode ? 'text' : 'password'}
                    className="w-full px-3 py-1.5 pr-10 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    value={form.access_code}
                    onChange={(e) => {
                      preflight.reset();
                      setForm({ ...form, access_code: e.target.value });
                    }}
                    placeholder={t('printers.accessCodePlaceholder')}
                  />
                  <button
                    type="button"
                    onClick={() => setShowAccessCode(!showAccessCode)}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 text-bambu-gray hover:text-white transition-colors"
                    aria-label={showAccessCode ? t('virtualPrinter.accessCode.hide') : t('virtualPrinter.accessCode.reveal')}
                  >
                    {showAccessCode ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                  </button>
                </div>
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.model')}</label>
                <Select
                  size="sm"
                  className="w-full"
                  value={form.model}
                  onChange={(e) => setForm({ ...form, model: e.target.value })}
                >
                  <option value="">{t('printers.modal.selectModel')}</option>
                  <optgroup label={t('printers.modal.series', { name: 'H3' })}>
                    <option value="H3C">H3C</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'H2' })}>
                    <option value="H2C">H2C</option>
                    <option value="H2D">H2D</option>
                    <option value="H2D Pro">H2D Pro</option>
                    <option value="H2S">H2S</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'X2' })}>
                    <option value="X2D">X2D</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'X1' })}>
                    <option value="X1E">X1E</option>
                    <option value="X1C">X1 Carbon</option>
                    <option value="X1">X1</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'P' })}>
                    <option value="P3C">P3C</option>
                    <option value="P2S">P2S</option>
                    <option value="P1S">P1S</option>
                    <option value="P1P">P1P</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'A1' })}>
                    <option value="A1">A1</option>
                    <option value="A1 Mini">A1 Mini</option>
                  </optgroup>
                  <optgroup label={t('printers.modal.series', { name: 'A2' })}>
                    <option value="A2L">A2L</option>
                  </optgroup>
                </Select>
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.modal.locationGroup')}</label>
                <PrinterLocationSelect
                  value={form.location_id}
                  onChange={(id) => setForm({ ...form, location_id: id })}
                  allowCreate
                />
                <p className="text-xs text-bambu-gray mt-1">{t('printers.locationHelp')}</p>
                <LocationAccessNote from={printer.location?.id ?? null} to={form.location_id ?? null} />
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('printers.modal.tags')}</label>
                <PrinterTagsSelect
                  value={form.tag_ids ?? []}
                  onChange={(ids) => setForm({ ...form, tag_ids: ids })}
                  allowCreate
                />
              </div>
            </div>

            {/* Right column - Settings */}
            <div className="space-y-3">
              <div className="flex items-center gap-2">
                <input
                  type="checkbox"
                  id="edit_cleanup_after_print"
                  checked={form.cleanup_after_print}
                  onChange={(e) => setForm({ ...form, cleanup_after_print: e.target.checked })}
                  className="accent-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                />
                <label htmlFor="edit_cleanup_after_print" className="text-sm text-bambu-gray">
                  {t('printers.modal.cleanupAfterPrintLabel')}
                </label>
              </div>
              {/* Maintenance Mode (#1476) — checkbox is the inverse of is_active
                  because the user-facing concept is "is this printer in
                  maintenance", not "is it active". */}
              <div className="flex items-center gap-2">
                <input
                  type="checkbox"
                  id="edit_maintenance_mode"
                  checked={form.is_active === false}
                  onChange={(e) => setForm({ ...form, is_active: !e.target.checked })}
                  className="rounded border-bambu-dark-tertiary bg-bambu-dark text-amber-500 focus:ring-amber-500"
                />
                <label htmlFor="edit_maintenance_mode" className="text-sm text-bambu-gray">
                  {t('printers.maintenance.editFieldLabel')}
                </label>
              </div>
              <p className="text-xs text-bambu-gray/70 -mt-1 ml-6">
                {t('printers.maintenance.editFieldHelp')}
              </p>
              <div>
                <label className="block text-sm font-medium text-bambu-gray mb-1">
                  {t('printers.modal.mqttConnectionTimeoutLabel')}
                </label>
                <div className="flex items-center gap-2">
                  <NumberInput
                    min={0}
                    max={3600}
                    value={form.mqtt_connection_timeout}
                    onChange={(v) => setForm({ ...form, mqtt_connection_timeout: v })}
                    integer
                    fallback={0}
                    className="w-24 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green"
                  />
                  <span className="text-xs text-bambu-gray">{t('printers.modal.mqttConnectionTimeoutHint')}</span>
                </div>
              </div>
              <div>
                <label className="block text-sm font-medium text-bambu-gray mb-1">
                  {t('printers.modal.wearCostPerHourLabel')}
                </label>
                <NumberInput
                  allowEmpty
                  min={0}
                  max={100000}
                  step="any"
                  value={form.wear_cost_per_hour}
                  onChange={(v) => setForm({ ...form, wear_cost_per_hour: v })}
                  className="w-32 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green"
                />
                <p className="text-xs text-bambu-gray mt-1">{t('printers.modal.wearCostPerHourHint')}</p>
              </div>
              <ValuationSection subject={{ kind: 'printer', id: printer.id }} currency={currency} />
              <div>
                <label htmlFor="edit_dispatch_priority" className="block text-sm font-medium text-bambu-gray mb-1">
                  {t('printers.modal.dispatchPriorityLabel')}
                </label>
                <NumberInput
                  id="edit_dispatch_priority"
                  allowEmpty
                  min={0}
                  max={100000}
                  step="any"
                  inputMode="numeric"
                  placeholder="–"
                  value={form.dispatch_priority}
                  onChange={(v) => setForm({ ...form, dispatch_priority: v })}
                  className="w-32 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green"
                />
                <p className="text-xs text-bambu-gray mt-1">{t('printers.modal.dispatchPriorityHelp')}</p>
              </div>
              <div>
                <label className="block text-sm font-medium text-bambu-gray mb-1">{t('printers.modal.staggerInterval')}</label>
                <div className="flex items-center gap-2">
                  <NumberInput
                    min={0}
                    max={60}
                    value={form.stagger_interval_minutes ?? 0}
                    onChange={(v) => setForm({ ...form, stagger_interval_minutes: v })}
                    integer
                    fallback={0}
                    className="w-24 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green"
                  />
                  <span className="text-xs text-bambu-gray">{t('printers.modal.staggerIntervalHint')}</span>
                </div>
              </div>
              <StaggerLoadField model={form.model} value={form.stagger_load} onChange={(v) => setForm({ ...form, stagger_load: v })} />
              <div className="border-t border-bambu-dark-tertiary pt-3">
                <div className="text-sm text-white mb-1">{t('printers.modal.amsCompat.title')}</div>
                <p className="text-xs text-bambu-gray mb-2">{t('printers.modal.amsCompat.warning')}</p>
                <label className="flex items-center gap-2 cursor-pointer mb-2">
                  <input type="checkbox" checked={form.ams_compat.normalize_color}
                    onChange={(e) => setForm({ ...form, ams_compat: { ...form.ams_compat, normalize_color: e.target.checked } })}
                    className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green" />
                  <span className="text-sm text-white">{t('printers.modal.amsCompat.normalizeColor')}</span>
                </label>
                {form.ams_compat.normalize_color && (
                  <div className="flex items-center gap-2 mb-2 pl-6">
                    {/* The picker's own `#rrggbb` is stored raw: `backupCompatibilityPatch`
                        is the ONE normaliser (a second one here is a second answer to
                        the same question), so this must read back both that and the
                        `RRGGBBFF` the server persists. */}
                    <input type="color" aria-label={t('printers.modal.amsCompat.canonicalColorHint')}
                      value={`#${form.ams_compat.canonical_color_rgba.replace('#', '').slice(0, 6).padEnd(6, '0')}`}
                      onChange={(e) => setForm({ ...form, ams_compat: { ...form.ams_compat, canonical_color_rgba: e.target.value } })}
                      className="w-7 h-6 bg-transparent" />
                    <span className="text-xs text-bambu-gray">{t('printers.modal.amsCompat.canonicalColorHint')}</span>
                  </div>
                )}
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={form.ams_compat.generic_base_material}
                    onChange={(e) => setForm({ ...form, ams_compat: { ...form.ams_compat, generic_base_material: e.target.checked } })}
                    className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green" />
                  <span className="text-sm text-white">{t('printers.modal.amsCompat.genericBaseMaterial')}</span>
                </label>
                <p className="text-xs text-bambu-gray mt-2">{t('printers.modal.amsCompat.applyHint')}</p>
              </div>
              {(() => {
                const modelProfiles = (swapProfiles ?? []).filter((p) =>
                  form.model ? p.models.includes(form.model) : false
                );
                if (modelProfiles.length === 0) return null;
                return (
                  <>
                    <div>
                      <label className="flex items-center gap-2 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={form.swap_mode_enabled ?? false}
                          onChange={(e) => {
                            const enabled = e.target.checked;
                            setForm({
                              ...form,
                              swap_mode_enabled: enabled,
                              swap_profile: enabled
                                ? (form.swap_profile ?? modelProfiles[0]?.id ?? null)
                                : null,
                              ...(enabled ? { require_plate_clear: false } : {}),
                            });
                          }}
                          className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                        />
                        <span className="text-sm text-white">{t('printers.modal.swapMode')}</span>
                      </label>
                      <p className="text-xs text-bambu-gray mt-1 ml-6">{t('printers.modal.swapModeHint')}</p>
                    </div>
                    {form.swap_mode_enabled && (
                      <div className="ml-6">
                        <label className="block text-xs text-bambu-gray mb-1">
                          {t('printers.modal.swapProfile')}
                        </label>
                        <Select
                          className="w-full"
                          value={form.swap_profile ?? ''}
                          onChange={(e) => setForm({ ...form, swap_profile: e.target.value || null })}
                        >
                          {modelProfiles.map((p) => (
                            <option key={p.id} value={p.id}>{p.label}</option>
                          ))}
                        </Select>
                        {form.swap_profile && (
                          <p className="text-xs text-bambu-gray mt-1">
                            {modelProfiles.find((p) => p.id === form.swap_profile)?.description}
                          </p>
                        )}
                        <label htmlFor="edit_plate_capacity" className="block text-xs text-bambu-gray mt-3 mb-1">
                          {t('printers.modal.plateCapacityLabel')}
                        </label>
                        <NumberInput
                          id="edit_plate_capacity"
                          allowEmpty
                          integer
                          min={0}
                          max={999}
                          inputMode="numeric"
                          placeholder={t('printers.modal.plateCapacityPlaceholder')}
                          value={form.plate_capacity}
                          onChange={(v) => setForm({ ...form, plate_capacity: v })}
                          className="w-24 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green"
                        />
                        <p className="text-xs text-bambu-gray mt-1">{t('printers.modal.plateCapacityHelp')}</p>
                        {form.plate_capacity != null && form.plate_capacity > 0 && (
                          <>
                            <label className="flex items-center gap-2 cursor-pointer mt-2">
                              <input
                                type="checkbox"
                                checked={form.plate_changer_show_count}
                                onChange={(e) => setForm({ ...form, plate_changer_show_count: e.target.checked })}
                                className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                              />
                              <span className="text-sm text-white">{t('printers.modal.plateChangerShowCount')}</span>
                            </label>
                            <p className="text-xs text-bambu-gray mt-1 ml-6">{t('printers.modal.plateChangerShowCountHelp')}</p>
                          </>
                        )}
                      </div>
                    )}
                  </>
                );
              })()}
              <AutoStockSpoolFields value={form.auto_stock_spool}
                onChange={auto_stock_spool => setForm({ ...form, auto_stock_spool })} />
              {queue && (
                <AutoQueueField checked={takesAutoQueue ?? queue.auto_distribute_eligible} onChange={setTakesAutoQueue}
                  disabled={!hasPermission('queue:update_all')} />
              )}
              {!form.swap_mode_enabled && (
              <div>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={form.require_plate_clear ?? true}
                    onChange={(e) => setForm({ ...form, require_plate_clear: e.target.checked })}
                    className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <span className="text-sm text-white">{t('printers.modal.requirePlateClear')}</span>
                </label>
                <p className="text-xs text-bambu-gray mt-1 ml-6">{t('printers.modal.requirePlateClearHint')}</p>
              </div>
              )}
            </div>
          </div>

          {/* Buttons - full width. On a failed pre-flight, swap in a warning
              with the failing checks + an explicit "save anyway". */}
          {preflight.saveWarning ? (
            <div className="rounded-lg bg-amber-50 dark:bg-amber-500/10 border border-amber-300 dark:border-amber-500/30 p-3 space-y-3">
              <div className="flex items-start gap-2">
                <AlertTriangle className="w-4 h-4 mt-0.5 flex-shrink-0 text-amber-600 dark:text-amber-400" />
                <p className="text-sm text-amber-700 dark:text-amber-300">{t('printers.addPreflight.warning')}</p>
              </div>
              <DiagnosticChecklist result={preflight.saveWarning} />
              <div className="flex gap-3">
                <Button type="submit" variant="secondary" className="flex-1" disabled={updateMutation.isPending}>
                  {t('printers.addPreflight.checkAgain')}
                </Button>
                <Button type="button" onClick={doSave} className="flex-1" disabled={updateMutation.isPending}>
                  {t('printers.addPreflight.saveAnyway')}
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex gap-3 pt-4">
              <Button type="button" variant="secondary" onClick={onClose} className="flex-1">
                {t('common.cancel')}
              </Button>
              <Button type="submit" className="flex-1" disabled={updateMutation.isPending || preflight.checkingSave}>
                {preflight.checkingSave
                  ? t('printers.addPreflight.checking')
                  : updateMutation.isPending
                    ? t('common.saving')
                    : t('printers.modal.saveChanges')}
              </Button>
            </div>
          )}
        </form>
      </div>
    </Modal>
  );
}

// Component to check if a printer is offline (for power dropdown)
function usePrinterOfflineStatus(printerId: number) {
  const { data: status } = useQuery({
    queryKey: ['printerStatus', printerId],
    queryFn: ({ signal }) => api.getPrinterStatus(printerId, signal),
    refetchInterval: query => farmStatusPollInterval(30_000, query),
  });
  return !status?.connected;
}

// Power dropdown item for an offline printer
function PowerDropdownItem({
  printer,
  plug,
  onPowerOn,
  isPowering,
}: {
  printer: Printer;
  plug: { id: number; name: string };
  onPowerOn: (plugId: number) => void;
  isPowering: boolean;
}) {
  const isOffline = usePrinterOfflineStatus(printer.id);

  // Fetch plug status
  const { data: plugStatus } = useQuery({
    queryKey: ['smartPlugStatus', plug.id],
    queryFn: () => api.getSmartPlugStatus(plug.id),
    refetchInterval: 10000,
  });

  // Only show if printer is offline
  if (!isOffline) {
    return null;
  }

  return (
    <div className="flex items-center justify-between px-3 py-2 hover:bg-gray-100 dark:hover:bg-bambu-dark-tertiary">
      <div className="flex items-center gap-2 min-w-0">
        <span className="text-sm text-white truncate">{printer.name}</span>
        {plugStatus && (
          <span
            className={`text-xs px-1.5 py-0.5 rounded ${
              plugStatus.state === 'ON'
                ? 'bg-bambu-green/20 text-bambu-green'
                : 'bg-red-100 dark:bg-red-500/20 text-red-700 dark:text-red-400'
            }`}
          >
            {plugStatus.state || '?'}
          </span>
        )}
      </div>
      <button
        onClick={() => onPowerOn(plug.id)}
        disabled={isPowering || plugStatus?.state === 'ON'}
        className={`px-2 py-1 text-xs rounded transition-colors flex items-center gap-1 ${
          plugStatus?.state === 'ON'
            ? 'bg-bambu-green/20 text-bambu-green cursor-default'
            : 'bg-bambu-green/20 text-bambu-green hover:bg-bambu-green hover:text-white'
        }`}
      >
        <Power className="w-3 h-3" />
        {isPowering ? '...' : 'On'}
      </button>
    </div>
  );
}

export function PrintersPage() {
  useMountedPrinterPriority('printers');
  const { t } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const [monitorTarget, clearMonitorTarget] = useMonitorTarget();
  const [showAddModal, setShowAddModal] = useState(false);
  const [hideDisconnected, setHideDisconnected] = useState(() => {
    return localStorage.getItem('hideDisconnectedPrinters') === 'true';
  });
  const [showPowerDropdown, setShowPowerDropdown] = useState(false);
  const powerDropdownRef = useRef<HTMLDivElement>(null);
  const powerDropdownId = useId();
  const [poweringOn, setPoweringOn] = useState<number | null>(null);
  const [sortBy, setSortBy] = useState<SortOption>(() => {
    // Validated on read, as the status filter is: a cast would take whatever
    // string storage happens to hold.
    const saved = localStorage.getItem('printerSortBy');
    return isKnownSortOption(saved) ? saved : 'name';
  });
  const [sortAsc, setSortAsc] = useState<boolean>(() => {
    return localStorage.getItem('printerSortAsc') !== 'false';
  });
  // Card size: 1=small, 2=medium, 3=large, 4=xl
  const [cardSize, setCardSize] = useState<number>(() => readStoredCardSize('printerCardSize'));
  const [viewportWidth, setViewportWidth] = useState(() => window.innerWidth);
  // Page view: 'cards' = printer cards (default), 'camwall' = camera overview.
  // `view=camwall` preserves the wall behind an M-card opened from /camwall.
  const [pageView, setPageView] = useState<PrintersPageView>(() =>
    searchParams.get('view') === 'camwall'
      ? 'camwall'
      : (parsePrintersPageView(localStorage.getItem('printerPageView') ?? '') ?? 'cards')
  );
  // The wall's own S / M / L / XL, apart from the card size: the same switch
  // sizes whichever view is on screen.
  const [camWallTileSize, setCamWallTileSize] = useState<number>(() =>
    readStoredCardSize(CAM_WALL_TILE_SIZE_KEY, DEFAULT_CAM_WALL_TILE_SIZE));
  const [camWallSnapshotSec, setCamWallSnapshotSec] = useState<number>(() => {
    const saved = parseInt(localStorage.getItem('camWallSnapshotSec') || '', 10);
    return Number.isFinite(saved) && saved > 0 ? saved : 8;
  });
  // 'off' hides the printer-state overlay; 'compact' shows only a state chip; 'full' adds
  // progress, layer, and time-left on printing/paused tiles. Default 'full' — cards already
  // show this, so cam-wall users still want to glance the same details.
  const [camWallStatusMode, setCamWallStatusMode] = useState<'off' | 'compact' | 'full'>(() => {
    const saved = localStorage.getItem('camWallStatusMode');
    return saved === 'off' || saved === 'compact' || saved === 'full' ? saved : 'full';
  });
  // When a tile shows its pause / stop / light buttons (upstream #3479), per browser.
  const [camWallControlsMode, setCamWallControlsMode] = useState<CamWallControlsMode>(savedCamWallControlsMode);
  // Derive viewMode from cardSize: S=compact, M/L/XL=expanded
  const viewMode: ViewMode = cardSize === 1 ? 'compact' : 'expanded';
  // Search/filter state (upstream #852)
  const [search, setSearch] = useState('');
  // Both filters persist like every other preference on this page — sort
  // order, card size, view mode, collapsed sections and hide-disconnected all
  // already did, and these two were the only ones that did not. ⚠️ `search`
  // deliberately still does not: a box that silently refills itself on return
  // is a surprise rather than a convenience.
  const [statusFilter, setStatusFilter] = useState<string>(() => {
    // Validated on read: a value the dropdown no longer offers would filter
    // every printer out, and nothing on screen would explain why.
    const saved = localStorage.getItem('printerStatusFilter');
    return isKnownStatusFilter(saved) ? (saved as string) : 'all';
  });
  const [locationFilter, setLocationFilter] = useState<string>(
    () => localStorage.getItem('printerLocationFilter') || 'all',
  );
  // Tag filter: ALL selected tags must be worn. Persisted like the other two
  // filters and validated against the loaded tag list below — a tag deleted
  // since the last visit must not strand the page on an empty grid.
  const [tagFilter, setTagFilter] = useState<number[]>(() => parseIdList(localStorage.getItem('printerTagFilter')));
  // Stable: the pruning effect below lists it, and TagFilterMenu takes it as a prop.
  const handleTagFilterChange = useCallback((ids: number[]) => {
    setTagFilter(ids);
    localStorage.setItem('printerTagFilter', JSON.stringify(ids));
  }, []);
  const { data: tagRows } = useQuery({ queryKey: ['printer-tags'], queryFn: api.getPrinterTags });
  useEffect(() => {
    // Waits for the query, as the location effect does: acting on an empty
    // in-flight list would throw the saved filter away on every load.
    if (!tagRows || tagFilter.length === 0) return;
    const known = new Set(tagRows.tags.map((tag) => tag.id));
    const kept = tagFilter.filter((id) => known.has(id));
    if (kept.length !== tagFilter.length) handleTagFilterChange(kept);
  }, [tagRows, tagFilter, handleTagFilterChange]);
  const [statusCacheVersion, setStatusCacheVersion] = useState(0);
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission, loading: authLoading, user } = useAuth();
  // N62 §12.4: a person limited to printers cannot add one — they would not see it, or an
  // administrator has to place it where their group reaches anyway.
  const addRestricted = user?.printers_restricted ?? false;
  const canAddPrinter = hasPermission('printers:create') && !addRestricted;
  const addPrinterTitle = !hasPermission('printers:create')
    ? t('printers.permission.noAdd')
    : addRestricted
      ? t('printers.addRestricted')
      : undefined;
  const fromAfar = useFromAfar();
  const canSeeWall = !authLoading && !fromAfar && hasPermission('camera:view');
  const displayedPageView = shownView(pageView, (mode) => mode !== 'camwall' || canSeeWall, 'cards');
  const { data: activeFirmwareBatches } = useActiveFirmwareBatches(!authLoading && hasPermission('firmware:read'));
  const activeFirmwareItems = useMemo(() => {
    const byPrinter = new Map<number, FirmwareBatchItem>();
    for (const run of activeFirmwareBatches ?? []) {
      if (run.status !== 'running') continue;
      for (const item of run.items) {
        if (!byPrinter.has(item.printer_id) && ['pending', 'uploading', 'applying'].includes(item.status)) {
          byPrinter.set(item.printer_id, item);
        }
      }
    }
    return byPrinter;
  }, [activeFirmwareBatches]);

  // Bulk printer selection
  const [selectedPrinterIds, setSelectedPrinterIds] = useState<Set<number>>(new Set());
  // Anchor for Shift-click range selection — the last id the user clicked
  // without a Shift modifier. Standard file-manager pattern: Shift-click
  // selects every card from the anchor through the just-clicked card in
  // the current visual order; plain Ctrl/Cmd-click both selects and updates
  // the anchor. Cleared whenever the selection set is emptied.
  const [lastSelectedId, setLastSelectedId] = useState<number | null>(null);
  const [bulkSelection, setBulkSelection] = useState<{ action: BulkAction; printers: Printer[] } | null>(null);

  const selectionMode = selectedPrinterIds.size > 0;
  // Compact-card "expand into popup" — single printer id, null = closed.
  // The popup re-mounts <PrinterCard> with viewMode='expanded' cardSize=2
  // for the picked printer so all M-card affordances work identically.
  const [expandedPrinterId, setExpandedPrinterId] = useState<number | null>(null);

  // The one floating camera is the app shell's (contexts/EmbeddedCameraContext):
  // this page only asks for it, so the window outlives the page. Opening
  // another camera replaces the one it shows.
  const { open: openEmbeddedCamera } = useEmbeddedCamera();

  const { data: printers, isLoading } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });

  // One owner for the AI badge across the whole grid. Fifty badges with the
  // same query key were still fifty independently scheduled 30 s intervals.
  useQuery({
    queryKey: ['obicoPrinterStatus'],
    queryFn: api.getObicoPrinterStatus,
    enabled: (printers?.length ?? 0) > 0,
    staleTime: 10_000,
    refetchInterval: 30_000,
    retry: false,
  });
  // OctoEverywhere: ask once whether it is on, then poll only while it is (upstream Bambuddy);
  // saving its settings invalidates this query.
  useQuery({
    queryKey: ['octoEverywherePrinterStatus'],
    queryFn: api.getOctoEverywherePrinterStatus,
    enabled: (printers?.length ?? 0) > 0,
    staleTime: 10_000,
    refetchInterval: (query) => (query.state.data?.enabled ? 30_000 : false),
    retry: false,
  });

  // Cameras that belong to no printer. Shared cache key with the location
  // header's buttons and with Settings, so the three ask once between them.
  const { data: allCameras } = useQuery({
    queryKey: ['cameras'],
    queryFn: api.getCameras,
  });
  const wallCameras = useMemo(
    () => (allCameras ?? []).filter((camera) => camera.enabled),
    [allCameras],
  );

  // `/camwall` uses this one-shot route handoff to reuse the exact M-card
  // popup below. Remove the id immediately: closing it must not reopen it on
  // a status update, while `view=camwall` stays to preserve the overview.
  useEffect(() => {
    const rawPrinterId = searchParams.get('expandPrinter');
    if (!rawPrinterId || !printers) return;
    const printerId = Number(rawPrinterId);
    if (Number.isInteger(printerId) && printers.some((printer) => printer.id === printerId)) {
      setExpandedPrinterId(printerId);
    }
    setSearchParams((current) => {
      const next = new URLSearchParams(current);
      next.delete('expandPrinter');
      return next;
    }, { replace: true });
  }, [printers, searchParams, setSearchParams]);

  // Hash-scroll: links from other pages (queue card / project detail /
  // archives "printing" badge) hit /#printer-<id> — the printers list lives
  // at the index route, so the path stays "/" with a hash anchor pointing
  // at the target card's id={`printer-${id}`}. The card only mounts once
  // `printers` is loaded, so re-run this when the data arrives.
  useEffect(() => {
    if (!printers?.length) return;
    const hash = window.location.hash;
    if (!hash || !hash.startsWith('#printer-')) return;
    // Defer one tick so the freshly-mounted card exists in the DOM.
    const handle = window.setTimeout(() => {
      document.getElementById(hash.slice(1))?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 50);
    return () => window.clearTimeout(handle);
  }, [printers]);

  // Fetch curated UI-rendering settings (AMS thresholds, camera view mode,
  // time/date format, drying presets, …). Uses the no-SETTINGS_READ
  // /ui-preferences endpoint so non-admin operators don't 403 and silently
  // lose these UI features (#1293). Separate cache key from the admin-gated
  // full settings query.
  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
  });

  // Compute drying presets: user-configured (from settings) merged over built-in defaults
  const effectiveDryingPresets = useMemo(() => {
    if (settings?.drying_presets) {
      try {
        const userPresets = JSON.parse(settings.drying_presets);
        if (typeof userPresets === 'object' && userPresets !== null && Object.keys(userPresets).length > 0) {
          return { ...DRYING_PRESETS, ...userPresets };
        }
      } catch { /* ignore parse errors, use defaults */ }
    }
    return DRYING_PRESETS;
  }, [settings?.drying_presets]);

  // Same value for every card — hoisted out of renderRegularPrinterCard so it
  // isn't rebuilt as a fresh object on every render of every printer, which
  // would defeat PrinterCard's React.memo for all of them at once.
  const amsThresholds = useMemo(() => settings ? {
    humidityGood: Number(settings.ams_humidity_good) || 40,
    humidityFair: Number(settings.ams_humidity_fair) || 60,
    tempGood: Number(settings.ams_temp_good) || 28,
    tempFair: Number(settings.ams_temp_fair) || 35,
  } : undefined, [settings]);

  // How this browser opens a camera: its own pick on a camera button's caret,
  // else the farm default from Settings (audit D9 b). No effect closes an open
  // overlay when the default is "window" any more — with the choice made per
  // click, that would shut what the operator just opened on purpose.
  const [pickedCameraViewMode, setPickedCameraViewMode] = useState<CameraViewMode | null>(storedCameraViewMode);
  const cameraViewMode: CameraViewMode = resolveCameraViewMode(pickedCameraViewMode, settings?.camera_view_mode);
  const chooseCameraViewMode = useCallback((mode: CameraViewMode) => {
    rememberCameraViewMode(mode);
    setPickedCameraViewMode(mode);
  }, []);

  // Fetch all smart plugs to know which printers have them
  const { data: smartPlugs } = useQuery({
    queryKey: ['smart-plugs'],
    queryFn: api.getSmartPlugs,
  });

  // Fetch maintenance overview for all printers to show badges
  const { data: maintenanceOverview } = useQuery({
    queryKey: ['maintenanceOverview'],
    queryFn: api.getMaintenanceOverview,
    staleTime: 60 * 1000, // 1 minute
  });

  // Fetch Spoolman status to enable link spool feature
  const { data: spoolmanStatus } = useQuery({
    queryKey: ['spoolman-status'],
    queryFn: api.getSpoolmanStatus,
    staleTime: 60 * 1000, // 1 minute
  });
  const spoolmanEnabled = spoolmanStatus?.enabled && spoolmanStatus?.connected;
  // On-but-unreachable is NOT the built-in inventory (upstream 62fad59fd): the
  // card must not fall back to the built-in ledger or its Assign dialog.
  const inventoryMode = slotInventoryMode(spoolmanStatus);
  const spoolmanUnreachable = inventoryMode === 'spoolman-unreachable';
  const inventoryModeUnknown = inventoryMode === 'unknown';

  // Fetch Spoolman settings to get sync mode
  const { data: spoolmanSettings } = useQuery({
    queryKey: ['spoolman-settings'],
    queryFn: api.getSpoolmanSettings,
    enabled: !!spoolmanEnabled,
    staleTime: 60 * 1000, // 1 minute
  });
  const spoolmanSyncMode = spoolmanSettings?.spoolman_sync_mode;

  // Fetch unlinked spools to know if link button should be enabled
  const { data: unlinkedSpools } = useQuery({
    queryKey: ['unlinked-spools'],
    queryFn: api.getUnlinkedSpools,
    enabled: !!spoolmanEnabled,
    staleTime: 30 * 1000, // 30 seconds
  });
  const hasUnlinkedSpools = unlinkedSpools && unlinkedSpools.length > 0;

  // Fetch linked spools map (tag -> spool_id) to know which spools are already in Spoolman
  const { data: linkedSpoolsData } = useQuery({
    queryKey: ['linked-spools'],
    queryFn: api.getLinkedSpools,
    enabled: !!spoolmanEnabled,
    staleTime: 30 * 1000, // 30 seconds
  });
  const linkedSpools = linkedSpoolsData?.linked;

  // Fetch spool assignments for inventory feature
  const { data: spoolAssignments, isSuccess: assignmentsReady } = useQuery({
    queryKey: ['spool-assignments'],
    queryFn: () => api.getAssignments(),
    enabled: hasPermission('inventory:view_assignments'),
    staleTime: 30 * 1000,
  });
  // A tag is linked in the built-in inventory only, and only where the card
  // knows which slots are taken (upstream #3658).
  const rfidActionsReady = inventoryMode === 'builtin' && assignmentsReady &&
    hasPermission('inventory:view_assignments') && hasPermission('inventory:read') && hasPermission('inventory:update');

  const unassignMutation = useMutation({
    mutationFn: ({ printerId, amsId, trayId }: { printerId: number; amsId: number; trayId: number }) =>
      api.unassignSpool(printerId, amsId, trayId),
    onSuccess: (_data, { printerId }) => {
      queryClient.invalidateQueries({ queryKey: ['spoolman-slot-assignments'] });
      // The drying plan counts a spool assigned to a blank slot, and its key
      // follows only what the printer reports (upstream #3975).
      queryClient.invalidateQueries({ queryKey: ['drying-plan', printerId] });
      // Returned, so it stays pending until the slot no longer shows the spool.
      return queryClient.invalidateQueries({ queryKey: ['spool-assignments'] });
    },
    onError: (error: Error) => {
      showToast(error.message || t('inventory.unassignFailed'), 'error');
    },
  });

  // Spoolman inventory feed (upstream PR #1241): the bulk Spoolman spool list +
  // slot-assignment table drive the per-slot fill bar / linked-spool name /
  // Assign/Unassign buttons on the printer card. Gated only on
  // ``spoolmanEnabled`` (matches upstream Bambuddy applied/PrintersPage.tsx).
  // An earlier port iteration introduced an extra ``=== 'inventory'`` check
  // describing an "iframe-mode deployment" — that mode does not exist in
  // BamDude (and didn't exist upstream either), and ``spoolman_sync_mode``
  // only ever takes ``'auto' | 'manual'`` from SpoolmanSettings.tsx, so the
  // gate was permanently closed for every install — the inventory queries
  // never fired and the printer-card Spoolman controls never rendered.
  const { data: spoolmanSpoolsData, isLoading: spoolmanSpoolsLoading } = useQuery({
    queryKey: ['spoolman-inventory-spools'],
    queryFn: () => api.getSpoolmanInventorySpools(false),
    enabled: !!spoolmanEnabled,
    staleTime: 30 * 1000,
  });
  const { data: spoolmanSlotAssignmentsData, isLoading: spoolmanSlotsLoading } = useQuery({
    queryKey: ['spoolman-slot-assignments'],
    queryFn: () => api.getSpoolmanSlotAssignments(),
    enabled: !!spoolmanEnabled,
    staleTime: 30 * 1000,
  });
  const spoolmanLoading = !!spoolmanEnabled && (spoolmanSpoolsLoading || spoolmanSlotsLoading);
  const spoolmanSlotAssignments: SpoolmanSlotAssignmentRow[] | undefined = useMemo(
    () => spoolmanSlotAssignmentsData?.map((row) => ({
      printer_id: row.printer_id,
      ams_id: row.ams_id,
      tray_id: row.tray_id,
      spoolman_spool_id: row.spoolman_spool_id,
    })),
    [spoolmanSlotAssignmentsData],
  );

  const unassignSpoolmanMutation = useMutation({
    mutationFn: (spoolmanSpoolId: number) => api.unassignSpoolmanSlot(spoolmanSpoolId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['spoolman-inventory-spools'] });
      // Only the spool is known here, so every printer's drying plan is asked again.
      queryClient.invalidateQueries({ queryKey: ['drying-plan'] });
      return queryClient.invalidateQueries({ queryKey: ['spoolman-slot-assignments'] });
    },
    onError: (error: Error) => {
      showToast(error.message || t('inventory.unassignFailed'), 'error');
    },
  });

  // Stable handler identities for PrinterCard's callback props — an inline
  // arrow at the JSX call site would be a fresh function every render and
  // defeat the card's React.memo.
  const { mutate: unassignSpoolman } = unassignSpoolmanMutation;
  const { mutate: unassignSpool } = unassignMutation;
  const unassigningSpool = unassignMutation.isPending || unassignSpoolmanMutation.isPending;
  const handleUnassignSpoolmanSpool = useCallback(
    (spoolId: number) => unassignSpoolman(spoolId),
    [unassignSpoolman],
  );
  const handleUnassignSpool = useCallback(
    (pid: number, aid: number, tid: number) =>
      unassignSpool({ printerId: pid, amsId: aid, trayId: tid }),
    [unassignSpool],
  );
  const handleOpenEmbeddedCamera = useCallback(
    (id: number, name: string) => openEmbeddedCamera({ kind: 'printer', id, name }),
    [openEmbeddedCamera],
  );
  const handleExpandPrinter = useCallback((id: number) => setExpandedPrinterId(id), []);

  // Helper to find assignment for a specific slot. Memoised (rather than a
  // plain function) so it has a stable identity across renders — it's handed
  // to every PrinterCard as the onGetAssignment prop, and a fresh function
  // every render would defeat that card's React.memo.
  const getAssignment = useCallback((printerId: number, amsId: number | string, trayId: number | string): SpoolAssignment | undefined => {
    return builtinAssignments(inventoryMode !== 'builtin', spoolAssignments)?.find(
      (a) => a.printer_id === printerId && a.ams_id === Number(amsId) && a.tray_id === Number(trayId)
    );
  }, [spoolAssignments, inventoryMode]);

  // Create a map of printer_id -> maintenance info for quick lookup. Memoised
  // for the same reason as ``smartPlugByPrinter`` below — without this, the
  // fallback ``|| {}`` allocates a fresh object every render, which defeats
  // PrinterCard's React.memo for every printer that has a maintenance entry.
  const maintenanceByPrinter = useMemo(
    () =>
      maintenanceOverview?.reduce(
        (acc, overview) => {
          acc[overview.printer_id] = {
            due_count: overview.due_count,
            warning_count: overview.warning_count,
            total_print_hours: overview.total_print_hours,
          };
          return acc;
        },
        {} as Record<number, PrinterMaintenanceInfo>
      ) || {},
    [maintenanceOverview],
  );

  // Create a map of printer_id -> smart plug. Memoised so the reference is
  // stable across renders when ``smartPlugs`` doesn't change — without this,
  // the fallback ``|| {}`` allocates a fresh object every render and would
  // trigger downstream effects/memos that depend on the map identity.
  // ⚠️ The plug the BACKEND calls this printer's power, not whichever row came
  // last. This map feeds the "power on the offline printers" list, which sends
  // a real on/off command — so picking arbitrarily could switch an enclosure
  // fan instead of the printer, or aim at an MQTT plug that cannot be switched
  // at all. `is_main_plug` is ranked server-side by the same code the card's
  // Power row uses; a second ranking here would be a second answer.
  const smartPlugByPrinter = useMemo(
    () =>
      smartPlugs?.reduce(
        (acc, plug) => {
          if (plug.printer_id && plug.is_main_plug) {
            acc[plug.printer_id] = plug;
          }
          return acc;
        },
        {} as Record<number, typeof smartPlugs[0]>,
      ) || {},
    [smartPlugs],
  );

  const addMutation = useMutation({
    mutationFn: api.createPrinter,
    onSuccess: () => {
      void invalidatePrinterFleet(queryClient);
      queryClient.invalidateQueries({ queryKey: ['maintenanceOverview'] });
      queryClient.invalidateQueries({ queryKey: ['queues'] });
      setShowAddModal(false);
    },
    onError: (error: Error) => showToast(error.message || t('printers.toast.failedToAdd'), 'error'),
  });

  const powerOnMutation = useMutation({
    mutationFn: (plugId: number) => api.controlSmartPlug(plugId, 'on'),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['smart-plugs'] });
      setPoweringOn(null);
    },
    onError: () => {
      setPoweringOn(null);
    },
  });

  const toggleHideDisconnected = () => {
    const newValue = !hideDisconnected;
    setHideDisconnected(newValue);
    localStorage.setItem('hideDisconnectedPrinters', String(newValue));
  };

  const handleSortChange = (newSort: SortOption) => {
    setSortBy(newSort);
    localStorage.setItem('printerSortBy', newSort);
  };

  const handleStatusFilterChange = (value: string) => {
    setStatusFilter(value);
    localStorage.setItem('printerStatusFilter', value);
  };

  const handleLocationFilterChange = (value: string) => {
    setLocationFilter(value);
    localStorage.setItem('printerLocationFilter', value);
  };

  const toggleSortDirection = () => {
    const newAsc = !sortAsc;
    setSortAsc(newAsc);
    localStorage.setItem('printerSortAsc', String(newAsc));
  };

  // Grid classes based on card size (1=small, 2=medium, 3=large, 4=xl)
  const getGridClasses = () => {
    switch (cardSize) {
      // S: 1 → 2 → 3 → 4 columns at sm / lg / xl — four at 1280+, not five,
      // so a card keeps ~300 px for its name, chips and the queue strip
      // (owner's grid from the 2026-09-09 redesign).
      case 1: return 'grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4';
      case 2: return 'grid-cols-1 md:grid-cols-2 xl:grid-cols-3'; // M: medium cards
      case 3: return 'grid-cols-1 lg:grid-cols-2'; // L: large cards, 2 columns max
      case 4: return 'grid-cols-1'; // XL: single column, full width
      default: return 'grid-cols-1 md:grid-cols-2 xl:grid-cols-3';
    }
  };


  // Responsive toolbar state (upstream PR #1203). When the inline expanded
  // controls overflow the available width, collapse them under three
  // overflow menus (Filters / View / Actions). The decision is reactive
  // via ResizeObserver on the toolbar wrapper + a hidden mirror of the
  // expanded control row that we measure off-screen so we always know its
  // natural width regardless of the active layout.
  const toolbarRef = useRef<HTMLDivElement | null>(null);
  const expandedToolbarControlsRef = useRef<HTMLDivElement | null>(null);
  const [compactToolbar, setCompactToolbar] = useState(false);

  useEffect(() => {
    setShowPowerDropdown(false);
  }, [compactToolbar]);

  useEffect(() => {
    if (!showPowerDropdown) return;
    const closeOutside = (event: MouseEvent) => {
      if (!powerDropdownRef.current?.contains(event.target as Node)) setShowPowerDropdown(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || powerDropdownRef.current?.contains(event.target as Node)) return;
      event.stopPropagation();
      event.preventDefault();
      setShowPowerDropdown(false);
      powerDropdownRef.current?.querySelector('button')?.focus();
    };
    document.addEventListener('mousedown', closeOutside);
    document.addEventListener('keydown', closeOnEscape);
    return () => {
      document.removeEventListener('mousedown', closeOutside);
      document.removeEventListener('keydown', closeOnEscape);
    };
  }, [showPowerDropdown]);

  const measureToolbar = useCallback(() => {
    const toolbar = toolbarRef.current;
    const expanded = expandedToolbarControlsRef.current;
    if (!toolbar || !expanded) return;
    // Reserve some room for the search input on the same row (min 240 px)
    // before deciding whether the inline controls fit.
    const available = toolbar.clientWidth - 240;
    const needed = expanded.scrollWidth;
    setCompactToolbar(needed > available);
  }, []);

  // Sort printers based on selected option
  // Bulk selection helpers — modifier-aware ``handleSelectPrinter`` is
  // declared further down (after ``sortedPrinters``, which it needs for
  // range-select). The ``selectAll`` / ``selectByLocation`` / ``selectByState``
  // helpers below replace the whole set in one shot, so they don't need
  // modifier handling.

  const clearSelection = useCallback(() => {
    setSelectedPrinterIds(new Set());
    setLastSelectedId(null);
  }, []);

  const selectAll = useCallback(() => {
    if (!printers) return;
    setSelectedPrinterIds(new Set(printers.map(p => p.id)));
  }, [printers]);

  const selectByLocation = useCallback((locationId: number | null) => {
    if (!printers) return;
    // `null` is the printers that stand nowhere -- the ones a bulk placement is usually for.
    setSelectedPrinterIds(new Set(printers.filter(p => (p.location?.id ?? null) === locationId).map(p => p.id)));
  }, [printers]);

  const selectByState = useCallback((state: string) => {
    if (!printers) return;
    const ids = printers.filter(p => {
      const st = queryClient.getQueryData<{ connected: boolean; state: string | null; hms_errors?: HMSError[] }>(['printerStatus', p.id]);
      if (!st?.connected) return state === 'offline';
      const hmsErrors = st.hms_errors ? filterKnownHMSErrors(st.hms_errors) : [];
      switch (state) {
        case 'printing': return st.state === 'RUNNING';
        case 'paused': return st.state === 'PAUSE';
        // FAILED without active HMS is the post-cancel terminal state —
        // group with FINISH. Only known-HMS escalates to "error".
        case 'finished': return st.state === 'FINISH' || (st.state === 'FAILED' && hmsErrors.length === 0);
        case 'error': return hmsErrors.length > 0;
        case 'idle': return st.state === 'IDLE';
        default: return false;
      }
    }).map(p => p.id);
    setSelectedPrinterIds(new Set(ids));
  }, [printers, queryClient]);

  // The same snapshot rule as the other bulk actions: the selection is frozen at the click.
  const [placementSelection, setPlacementSelection] = useState<Printer[] | null>(null);
  const handleBulkPlacement = useCallback(() => {
    setPlacementSelection((printers ?? []).filter(p => selectedPrinterIds.has(p.id)).map(p => ({ ...p })));
  }, [printers, selectedPrinterIds]);

  const handleBulkAction = useCallback((action: BulkAction) => {
    // Snapshot names and IDs at the click: background selection changes cannot
    // add a printer to an already-open confirmation.
    setBulkSelection({ action, printers: (printers ?? []).filter(p => selectedPrinterIds.has(p.id)).map(p => ({ ...p })) });
  }, [printers, selectedPrinterIds]);
  // Increment version counter whenever a printerStatus cache entry is updated so
  // filteredPrinters re-computes reactively on WebSocket-driven status changes (#852).
  // Only the status-filter branch of filteredPrinters actually reads this
  // version (see below) — subscribing unconditionally means every printer's
  // status tick re-renders the whole page even when no status filter is
  // active, so the subscription is gated the same way.
  useEffect(() => {
    if (statusFilter === 'all') return;
    const unsubscribe = queryClient.getQueryCache().subscribe((event) => {
      if (
        event.type === 'updated' &&
        Array.isArray(event.query.queryKey) &&
        event.query.queryKey[0] === 'printerStatus'
      ) {
        setStatusCacheVersion(v => v + 1);
      }
    });
    return unsubscribe;
  }, [queryClient, statusFilter]);

  // From the locations themselves rather than from the printers on screen: a
  // parent with no printers directly on it must still be selectable.
  const { data: locationRows } = useQuery({ queryKey: ['printer-locations'], queryFn: api.getPrinterLocations });
  const locationIndex = useMemo(() => buildLocationIndex(locationRows?.locations ?? []), [locationRows]);
  const availableLocations = useMemo(
    () =>
      [...(locationRows?.locations ?? [])]
        .sort((a, b) => compareLocationNames(a.path, b.path))
        .map((row) => ({ id: row.id, label: row.name, depth: row.depth, path: row.path })),
    [locationRows],
  );

  // ⚠️ A saved location can outlive what it matched — renamed, deleted, or the
  // last printer in it moved out. The dropdown renders only while at least one
  // location exists, so a stale value would hide every printer AND the control
  // to undo it: an empty page with no way back.
  //
  // Deliberately waits for `locationRows`: it is undefined while the query is
  // in flight, and acting on the empty list that produces would throw the
  // saved filter away on every page load.
  useEffect(() => {
    if (!locationRows || locationFilter === 'all') return;
    if (availableLocations.some((loc) => String(loc.id) === locationFilter)) return;
    setLocationFilter('all');
    localStorage.setItem('printerLocationFilter', 'all');
  }, [locationRows, availableLocations, locationFilter]);

  // Filter printers by search term, status, and location (#852).
  const filteredPrinters = useMemo(() => {
    if (!printers) return [];
    if (monitorTarget) return printers.filter(p => p.id === monitorTarget);
    let result = printers;

    if (search.trim()) {
      const q = search.trim().toLowerCase();
      result = result.filter(p =>
        p.name.toLowerCase().includes(q) ||
        (p.model || '').toLowerCase().includes(q) ||
        (p.location?.name || '').toLowerCase().includes(q) ||
        (p.serial_number || '').toLowerCase().includes(q) ||
        (p.tags ?? []).some((tag) => tag.name.toLowerCase().includes(q))
      );
    }

    if (locationFilter !== 'all') {
      // By id and by subtree: picking a workshop keeps the printers on its
      // shelves, and a name is no longer an identity now that "Shelf 1" can
      // exist under two workshops.
      const wanted = locationIndex.descendantsOf(Number(locationFilter));
      result = result.filter(p => p.location != null && wanted.has(p.location.id));
    }

    if (tagFilter.length > 0) {
      result = result.filter((p) => tagFilter.every((id) => (p.tags ?? []).some((tag) => tag.id === id)));
    }

    if (statusFilter !== 'all') {
      result = result.filter(p => {
        const status = queryClient.getQueryData<{ connected: boolean; state: string | null; hms_errors?: HMSError[] }>(['printerStatus', p.id]);
        if (!status?.connected) return statusFilter === 'offline';
        const hmsErrors = status.hms_errors ? filterKnownHMSErrors(status.hms_errors) : [];
        switch (statusFilter) {
          case 'printing': return status.state === 'RUNNING';
          case 'paused':   return status.state === 'PAUSE';
          // FAILED without active HMS is the post-cancel terminal state —
          // group with FINISH. Only known-HMS escalates to "error".
          case 'finished': return status.state === 'FINISH' || (status.state === 'FAILED' && hmsErrors.length === 0);
          case 'error':    return hmsErrors.length > 0;
          case 'idle':     return status.state !== 'RUNNING' && status.state !== 'PAUSE' && status.state !== 'FINISH' && status.state !== 'FAILED' && hmsErrors.length === 0;
          case 'offline':  return false; // Connected printers are never offline
          default:         return true;
        }
      });
    }

    return result;
  // eslint-disable-next-line react-hooks/exhaustive-deps -- statusCacheVersion is intentional: it forces recompute when WebSocket updates printer status cache
  }, [printers, monitorTarget, search, statusFilter, locationFilter, tagFilter, locationIndex, queryClient, statusCacheVersion]);

  // Modifier-aware single-printer selection. Behaves like a file-manager:
  //
  //   Plain click            — no-op (selection is opt-in; plain click on
  //                            the card body must not interfere with the
  //                            buttons / hover cards inside).
  //   Ctrl/Cmd-click         — toggle this printer; update the range anchor.
  //   Shift-click            — select every printer from the anchor through
  //                            the just-clicked one, in the current sorted /
  //                            filtered order. Anchor stays put so a chain
  //                            of Shift-clicks reflows the same range.
  //   Plain checkbox click   — toggle this printer (fast path for one-off
  //                            picks; equivalent to Ctrl-click).
  //

  // The server's per-printer «free at» (running print + queue + staged work,
  // as the queue page's stats bar simulates it) — fetched only while that
  // order is picked; nothing else on this page reads it.
  const { data: farmForecast } = useQuery({
    ...farmQueryResumeOptions,
    queryKey: ['queue-forecast'],
    queryFn: ({ signal }) => farmRead('queue-forecast', signal, owned => api.getQueueForecast(owned)),
    refetchInterval: query => farmPollInterval(30_000, query),
    enabled: sortBy === 'freeAt',
    retry: farmReadRetry,
    retryDelay: farmReadRetryDelay,
  });
  const forecastRows = useMemo(() => forecastById(farmForecast), [farmForecast]);

  // Preload every status before progressively mounting the heavy cards. The
  // shared batcher therefore still makes one fleet request instead of one
  // request per 8-card mount slice. These observers also make status-dependent
  // sort orders rerun as their data arrives; a cache read alone cannot do that
  // because `queryClient` itself never changes identity.
  const orderReadsStatus = sortBy === 'status' || sortBy === 'eta' || sortBy === 'freeAt';
  // The queries themselves stay unconditional (every printer, every render):
  // this is what preloads the whole fleet's status through the shared batcher
  // (api/printerStatusBatch.ts) in one request, including printers not yet
  // progressively mounted as cards, and what the status filter's direct cache
  // reads rely on staying warm. What must NOT be unconditional is reacting to
  // it: without `combine`, this page-level useQueries re-renders the whole
  // page (recomputing sortedPrinters/groupedPrinters) on every single
  // printer's WebSocket status tick, even when nothing sorts by status.
  // `combine` returns a value react-query deep-equality-compares against the
  // previous one (queriesObserver's replaceEqualDeep) and only re-renders the
  // component when that comparison actually differs — returning the same
  // `null` every time some sort other than status/eta/freeAt is active makes
  // this observer inert for render purposes while the underlying per-printer
  // queries keep fetching and updating the QueryClient cache exactly as
  // before.
  const statusQueries = useQueries({
    queries: (printers ?? []).map((printer) => ({
      queryKey: ['printerStatus', printer.id],
      queryFn: ({ signal }) => api.getPrinterStatus(printer.id, signal),
      refetchInterval: (query: Parameters<typeof farmStatusPollInterval>[1]) => farmStatusPollInterval(30_000, query),
    })),
    combine: (results) => (orderReadsStatus ? results.map((r) => r.data as EtaStatus | undefined) : null),
  });
  const statusByPrinter = useMemo(() => {
    const map = new Map<number, EtaStatus | undefined>();
    if (!orderReadsStatus || !statusQueries) return map;
    printers?.forEach((printer, i) => {
      map.set(printer.id, statusQueries[i]);
    });
    return map;
  }, [orderReadsStatus, printers, statusQueries]);

  const sortedPrinters = useMemo(() => {
    const sorted = [...filteredPrinters];
    const byName = (a: Printer, b: Printer) => comparePrinterNames(a.name, b.name);
    const statusOf = (printer: Printer) => statusByPrinter.get(printer.id);

    switch (sortBy) {
      case 'name':
        sorted.sort(byName);
        break;
      case 'model':
        sorted.sort((a, b) => (a.model || '').localeCompare(b.model || ''));
        break;
      case 'location':
        // Sort by location, with ungrouped printers last
        sorted.sort((a, b) => {
          const locA = a.location?.path || '';
          const locB = b.location?.path || '';
          if (!locA && locB) return 1;
          if (locA && !locB) return -1;
          return compareLocationNames(locA, locB) || byName(a, b);
        });
        break;
      case 'tag': {
        // By the alphabetically-first tag a printer wears, untagged last. The
        // grouped view below lists a multi-tagged printer under each of its
        // tags; this flat order is what the ungrouped fallback and the
        // Shift-range selection read.
        const firstTag = (p: Printer) => [...(p.tags ?? [])].map((tag) => tag.name).sort((a, b) => a.localeCompare(b))[0] ?? '';
        sorted.sort((a, b) => {
          const ta = firstTag(a);
          const tb = firstTag(b);
          if (!ta && tb) return 1;
          if (ta && !tb) return -1;
          return ta.localeCompare(tb) || byName(a, b);
        });
        break;
      }
      case 'status':
        // Sort by status: HMS errors > printing > idle > offline
        sorted.sort((a, b) => {
          const statusA = statusOf(a) as { connected: boolean; state: string | null; hms_errors?: HMSError[] } | undefined;
          const statusB = statusOf(b) as { connected: boolean; state: string | null; hms_errors?: HMSError[] } | undefined;

          const getPriority = (s: typeof statusA) => {
            if (!s?.connected) return 3; // offline
            const hmsErrors = s.hms_errors ? filterKnownHMSErrors(s.hms_errors) : [];
            if (hmsErrors.length > 0) return 0; // HMS errors - top priority
            if (s.state === 'RUNNING') return 1; // printing
            return 2; // idle
          };

          return getPriority(statusA) - getPriority(statusB);
        });
        break;
      case 'eta':
        // The printer finishing its CURRENT job next on top (stage the next
        // job's filament ahead); the queue behind it does not count. Tiers:
        // printing-with-ETA (asc by remaining minutes) > printing-without-ETA-
        // yet > idle > offline, from the cached remaining_time the per-card ETA
        // label already reads — no new backend round-trip. The comparator is
        // shared with the queue page so the two orders never drift apart.
        sorted.sort((a, b) => compareCurrentJobEta(statusOf(a), statusOf(b)) || byName(a, b));
        break;
      case 'freeAt':
        // The printer free SOONEST on top — its running print plus everything
        // queued behind it, as the server's forecast simulates it. Same tiers
        // as the current-job order, so the two read as a pair.
        sorted.sort(
          (a, b) =>
            compareFreeAt(forecastRows.get(a.id), forecastRows.get(b.id), statusOf(a), statusOf(b)) ||
            byName(a, b),
        );
        break;
    }

    // Apply ascending/descending
    if (!sortAsc) {
      sorted.reverse();
    }

    return sorted;
  }, [filteredPrinters, sortBy, sortAsc, statusByPrinter, forecastRows]);

  // A fleet view owns one active-row read per status. A filtered single card
  // keeps scoped reads so it does not transfer an entire large farm's rows.
  const ownsFarmQueueRows = displayedPageView === 'cards' && !monitorTarget && sortedPrinters.length >= 5;
  const { data: farmPendingRows } = usePendingQueueItems(ownsFarmQueueRows);
  const { data: farmPrintingRows } = usePrintingQueueItems(ownsFarmQueueRows);

  // Modifier-aware single-printer selection. Behaves like a file-manager:
  //
  //   Plain click            — no-op (selection is opt-in; plain click on
  //                            the card body must not interfere with the
  //                            buttons / hover cards inside).
  //   Ctrl/Cmd-click         — toggle this printer; update the range anchor.
  //   Shift-click            — select every printer from the anchor through
  //                            the just-clicked one, in the current sorted /
  //                            filtered order. Anchor stays put so a chain
  //                            of Shift-clicks reflows the same range.
  //   Plain checkbox click   — toggle this printer (fast path for one-off
  //                            picks; equivalent to Ctrl-click).
  //
  // Defined HERE — after both ``filteredPrinters`` and ``sortedPrinters``
  // — because Shift-range needs the current visible order. Hoisting up
  // would trip a temporal-dead-zone (`Cannot access 'sortedPrinters'
  // before initialization`).
  const handleSelectPrinter = useCallback(
    (id: number, e: React.MouseEvent) => {
      const ids = sortedPrinters.map((p) => p.id);
      setSelectedPrinterIds((prev) => {
        const next = new Set(prev);
        if (e.shiftKey && lastSelectedId !== null && lastSelectedId !== id) {
          const fromIdx = ids.indexOf(lastSelectedId);
          const toIdx = ids.indexOf(id);
          if (fromIdx >= 0 && toIdx >= 0) {
            const [start, end] = fromIdx <= toIdx ? [fromIdx, toIdx] : [toIdx, fromIdx];
            for (let i = start; i <= end; i++) next.add(ids[i]);
            return next;
          }
        }
        if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
      // Anchor advances on every non-Shift action so the next Shift-click
      // ranges from the just-clicked id, not from some forgotten earlier pick.
      if (!e.shiftKey) setLastSelectedId(id);
    },
    [lastSelectedId, sortedPrinters],
  );

  // Group printers by location when sorted by location, by tag when sorted by
  // tag. Keyed on the location ID, which is what the header's sensors are
  // matched against — an object keyed by that id would be reordered by the
  // engine into ascending numeric order and would throw away the name sort
  // applied above, hence an array. Both shapes are normalised to one so the
  // renderer below stays a single block; `locationId` is left `undefined` for
  // tag groups, which is how the renderer knows not to ask for sensors.
  const groupedPrinters = useMemo(() => {
    if (sortBy === 'location') {
      return groupByLocation(sortedPrinters, (printer) => printer.location, t('printers.ungrouped')).map((g) => ({
        key: `location:${g.locationId ?? 'none'}`,
        label: g.label,
        color: null as string | null,
        locationId: g.locationId as number | null | undefined,
        items: g.items,
      }));
    }
    if (sortBy === 'tag') {
      const groups = groupByTag(sortedPrinters, (printer) => printer.tags, t('printers.noTag')).map((g) => ({
        key: `tag:${g.tagId ?? 'none'}`,
        label: g.label,
        color: g.color,
        locationId: undefined as number | null | undefined,
        items: g.items,
      }));
      // `groupByTag` always orders its groups by name with «No tag» last, so
      // the direction toggle has to be applied here — the location branch gets
      // it for free, because its groups follow the item order that
      // `sortedPrinters` has already reversed. Without this, descending would
      // show headers A→Z with the printers inside them Z→A.
      if (!sortAsc) groups.reverse();
      return groups;
    }
    return null;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- t is stable; listing it re-groups on every i18n tick
  }, [sortBy, sortedPrinters, sortAsc]);
  const progressivelyMountedCardCount = useProgressiveListLength(sortedPrinters.length);
  const progressivelyMountedPrinterIds = useMemo(
    () => new Set(sortedPrinters.slice(0, progressivelyMountedCardCount).map((printer) => printer.id)),
    [sortedPrinters, progressivelyMountedCardCount],
  );
  const mountedRegularPrinters = useMemo(
    () => sortedPrinters.slice(0, progressivelyMountedCardCount),
    [sortedPrinters, progressivelyMountedCardCount],
  );
  const regularGridColumns = printerGridColumnCount(cardSize, viewportWidth);
  const regularGridGap = cardSize >= 3 ? 24 : 16;

  useEffect(() => {
    const onResize = () => setViewportWidth(window.innerWidth);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  // ResizeObserver for the responsive toolbar: re-measure on layout changes
  // (window resize, printer list grows/shrinks, smart-plug power dropdown
  // appears/disappears, an extra location filter shows up).
  useLayoutEffect(() => {
    measureToolbar();
  });

  // ESLint react-hooks/exhaustive-deps cannot statically check expressions in
  // the deps array, so we hoist the smart-plug count into a memo before the
  // useEffect — same trigger semantics, no warning.
  const smartPlugCount = useMemo(() => Object.keys(smartPlugByPrinter).length, [smartPlugByPrinter]);
  useEffect(() => {
    const toolbar = toolbarRef.current;
    if (!toolbar) return;

    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measureToolbar);
      return () => window.removeEventListener('resize', measureToolbar);
    }

    const resizeObserver = new ResizeObserver(() => measureToolbar());
    resizeObserver.observe(toolbar);
    window.addEventListener('resize', measureToolbar);

    return () => {
      resizeObserver.disconnect();
      window.removeEventListener('resize', measureToolbar);
    };
  }, [
    measureToolbar,
    printers?.length,
    availableLocations.length,
    // The tag filter appears with the farm's first tag and grows a count badge
    // as tags are picked — both change the width the inline row needs.
    tagRows?.tags.length,
    tagFilter.length,
    hideDisconnected,
    smartPlugCount,
  ]);

  // Toolbar control sections — render the same control set inline on wide
  // viewports and grouped under 3 overflow menus on narrow viewports. The
  // ``inMenu`` flag flips per-control styling so dropdowns and buttons go
  // full-width inside the menu but stay compact in the inline ribbon.
  const renderFilterControls = (inMenu = false, onComplete?: () => void) => (
    <>
      <OpenMonitorButton view="printers" sort={sortBy} onOpened={onComplete} />
      {/* Status filter */}
      {printers && printers.length > 0 && (
        <ToolbarDropdown
          value={statusFilter}
          onChange={handleStatusFilterChange}
          hint={t('common.filterHint.status')}
          fullWidth={inMenu}
          inactive={!inMenu && compactToolbar}
          options={STATUS_FILTER_OPTIONS.map((option) => ({ value: option.value, label: t(option.labelKey) }))}
        />
      )}

      {/* Location filter — only shown when at least one printer has a location */}
      {printers && printers.length > 0 && availableLocations.length > 0 && (
        <ToolbarDropdown
          value={locationFilter}
          onChange={handleLocationFilterChange}
          hint={t('common.filterHint.location')}
          fullWidth={inMenu}
          inactive={!inMenu && compactToolbar}
          options={[
            { value: 'all', label: t('printers.filter.allLocations') },
            ...availableLocations.map((loc) => ({
              value: String(loc.id),
              label: ' '.repeat((loc.depth - 1) * 3) + loc.label,
            })),
          ]}
        />
      )}

      {/* Tag filter — only shown once the farm has at least one tag. Gated on
          the printers too, like the two filters above it: with none on screen
          the search box and both dropdowns go away, and a lone Tags button
          left standing over "No printers configured yet" filters nothing. */}
      {printers && printers.length > 0 && (tagRows?.tags.length ?? 0) > 0 && (
        <TagFilterMenu tags={tagRows!.tags} selected={tagFilter} onChange={handleTagFilterChange} fullWidth={inMenu} inactive={!inMenu && compactToolbar} />
      )}

      <button
        type="button"
        onClick={toggleHideDisconnected}
        aria-pressed={hideDisconnected}
        data-hint={t('common.filterHint.hideOffline')}
        className={`h-8 px-2 rounded-lg border text-sm font-medium transition-colors ${inMenu ? 'w-full' : ''} ${
          hideDisconnected
            ? 'bg-bambu-green border-bambu-green text-white'
            : 'bg-bambu-dark border-bambu-dark-tertiary text-white hover:bg-bambu-dark-tertiary'
        }`}
      >
        {t('printers.hideOffline')}
      </button>
    </>
  );

  const renderViewControls = (inMenu = false) => (
    <>
      {/* Sort dropdown + direction */}
      <div className={`flex items-center gap-1 ${inMenu ? 'w-full' : ''}`}>
        <ToolbarDropdown<SortOption>
          value={sortBy}
          onChange={handleSortChange}
          hint={t('common.filterHint.sortBy')}
          fullWidth={inMenu}
          inactive={!inMenu && compactToolbar}
          options={SORT_OPTIONS.map((option) => ({ value: option.value, label: t(option.labelKey) }))}
        />
        <button
          type="button"
          onClick={toggleSortDirection}
          className="h-8 shrink-0 px-2 rounded-lg border bg-bambu-dark border-bambu-dark-tertiary text-white hover:bg-bambu-dark-tertiary transition-colors flex items-center justify-center"
          aria-label={sortAsc ? t('printers.sort.descending') : t('printers.sort.ascending')} data-hint={sortAsc ? t('printers.sort.descending') : t('printers.sort.ascending')}
        >
          {sortAsc ? (
            <ArrowUpNarrowWide className="w-4 h-4 text-white" />
          ) : (
            <ArrowDownWideNarrow className="w-4 h-4 text-white" />
          )}
        </button>
      </div>

      <ListViewToggle
        value={displayedPageView}
        inMenu={inMenu}
        onChange={(mode) => {
          setPageView(mode);
          localStorage.setItem('printerPageView', mode);
        }}
        options={[
          { value: 'cards', icon: LayoutGrid, label: t('printers.pageView.cards') },
          { value: 'camwall', icon: MonitorPlay, label: t('printers.pageView.camWall'), disabled: !canSeeWall, hint: t(fromAfar ? 'remote.camera.wall' : 'printers.permission.noCamera') },
        ]}
      />

      {/* Size selector: the cards' in card view, the wall's tiles in wall
          view — each remembered under its own key. */}
      {displayedPageView === 'camwall' ? (
        <CardSizeSwitch
          kind="tiles"
          value={camWallTileSize}
          onChange={(size) => {
            setCamWallTileSize(size);
            storeCardSize(CAM_WALL_TILE_SIZE_KEY, size);
          }}
          fullWidth={inMenu}
        />
      ) : (
        <CardSizeSwitch
          value={cardSize}
          onChange={(size) => {
            setCardSize(size);
            localStorage.setItem('printerCardSize', String(size));
          }}
          fullWidth={inMenu}
        />
      )}
    </>
  );

  const renderActionControls = (inMenu = false, onComplete?: () => void) => (
    <>
      {/* Bulk select — BamDude 2-stage flow: "Select all" → "N selected" + clearSelection.
          Only shown when more than one printer exists (single-printer farms have no use for bulk). */}
      {printers && printers.length > 1 && (
        selectionMode ? (
          <Button
            variant="outline"
            size="sm"
            onClick={() => { clearSelection(); onComplete?.(); }}
            className={`!h-8 !min-h-8 !bg-bambu-green/20 !border-bambu-green/50 !text-bambu-green ${inMenu ? 'w-full' : ''}`}
          >
            {t('printers.bulk.selected', { count: selectedPrinterIds.size })}
          </Button>
        ) : (
          <Button
            variant="outline"
            size="sm"
            onClick={() => { if (printers) setSelectedPrinterIds(new Set(printers.map((p) => p.id))); onComplete?.(); }}
            disabled={!hasPermission('printers:control')}
            className={`!h-8 !min-h-8 ${inMenu ? 'w-full' : ''}`}
          >
            {t('printers.bulk.selectAll')}
          </Button>
        )
      )}

      {/* Power dropdown — only shown when offline printers with smart plugs are filtered out */}
      {hideDisconnected && Object.keys(smartPlugByPrinter).length > 0 && (
        <div
          ref={inMenu || !compactToolbar ? powerDropdownRef : undefined}
          data-toolbar-nested-open={(showPowerDropdown && (inMenu || !compactToolbar)) || undefined}
          className={`relative ${inMenu ? 'w-full' : ''}`}
          onKeyDown={(event) => {
            if (event.key !== 'Escape' || !showPowerDropdown) return;
            event.stopPropagation();
            event.preventDefault();
            setShowPowerDropdown(false);
            powerDropdownRef.current?.querySelector('button')?.focus();
          }}
        >
          <Button
            variant="outline"
            size="sm"
            onClick={() => setShowPowerDropdown(!showPowerDropdown)}
            // Every entry switches a plug on, which the server refuses without
            // smart_plugs:control.
            {...refusedBy(hasPermission('smart_plugs:control') ? null : t('printers.permission.noSmartPlugControl'))}
            aria-expanded={showPowerDropdown && (inMenu || !compactToolbar)}
            aria-controls={showPowerDropdown && (inMenu || !compactToolbar) ? powerDropdownId : undefined}
            className={`!h-8 !min-h-8 ${inMenu ? 'w-full justify-between' : ''}`}
          >
            <Power className="w-4 h-4" />
            {t('printers.powerOn')}
            <ChevronDown className={`w-3 h-3 transition-transform ${showPowerDropdown ? 'rotate-180' : ''}`} />
          </Button>
          {showPowerDropdown && (inMenu || !compactToolbar) && (
            <>
              {/* not-a-modal: menu */}
              {!inMenu && <div className="fixed inset-0 z-10" onClick={() => setShowPowerDropdown(false)} />}
              <div id={powerDropdownId} className="absolute right-0 mt-2 w-56 bg-white dark:bg-bambu-dark-secondary border border-gray-200 dark:border-bambu-dark-tertiary rounded-lg shadow-lg z-20 py-1">
                <div className="px-3 py-2 text-xs text-gray-500 dark:text-bambu-gray border-b border-gray-200 dark:border-bambu-dark-tertiary">
                  {t('printers.offlinePrintersWithPlugs')}
                </div>
                {printers?.filter((p) => smartPlugByPrinter[p.id]).map((printer) => (
                  <PowerDropdownItem
                    key={printer.id}
                    printer={printer}
                    plug={smartPlugByPrinter[printer.id]}
                    onPowerOn={(plugId) => {
                      setPoweringOn(plugId);
                      powerOnMutation.mutate(plugId);
                      setShowPowerDropdown(false);
                      onComplete?.();
                    }}
                    isPowering={poweringOn === smartPlugByPrinter[printer.id]?.id}
                  />
                ))}
                {printers?.filter((p) => smartPlugByPrinter[p.id]).length === 0 && (
                  <div className="px-3 py-2 text-sm text-bambu-gray">
                    {t('printers.noPrintersWithPlugs')}
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      )}

      <Button
        onClick={() => { onComplete?.(); setShowAddModal(true); }}
        disabled={!canAddPrinter}
        data-hint={addPrinterTitle}
        className={`!h-8 !min-h-8 px-2 py-0 ${inMenu ? 'w-full' : ''}`}
      >
        <Plus className="w-4 h-4" />
        {t('printers.addPrinter')}
      </Button>
    </>
  );

  const renderRegularPrinterCard = (printer: Printer, virtualized = false) => (
    <PrinterCard
      key={printer.id}
      printer={printer}
      hideIfDisconnected={hideDisconnected && !monitorTarget}
      maintenanceInfo={maintenanceByPrinter[printer.id]}
      viewMode={viewMode}
      cardSize={cardSize}
      spoolmanEnabled={spoolmanEnabled}
      spoolmanUnreachable={spoolmanUnreachable}
      inventoryModeUnknown={inventoryModeUnknown}
      rfidActionsReady={rfidActionsReady}
      hasUnlinkedSpools={hasUnlinkedSpools}
      linkedSpools={linkedSpools}
      spoolmanUrl={spoolmanStatus?.url}
      spoolmanSyncMode={spoolmanSyncMode}
      spoolmanSpools={spoolmanSpoolsData}
      spoolmanSlotAssignments={spoolmanSlotAssignments}
      spoolmanLoading={spoolmanLoading}
      onUnassignSpoolmanSpool={handleUnassignSpoolmanSpool}
      onGetAssignment={getAssignment}
      onUnassignSpool={handleUnassignSpool}
      unassigningSpool={unassigningSpool}
      amsThresholds={amsThresholds}
      timeFormat={settings?.time_format || 'system'}
      dateFormat={settings?.date_format || 'system'}
      cameraViewMode={cameraViewMode}
      onCameraViewModeChange={chooseCameraViewMode}
      onOpenEmbeddedCamera={handleOpenEmbeddedCamera}
      checkPrinterFirmware={settings !== undefined && settings.check_printer_firmware !== false}
      firmwareBatchItem={hasPermission('firmware:read') ? activeFirmwareItems.get(printer.id) : undefined}
      useSlicerApi={settings?.use_slicer_api ?? false}
      dryingPresets={effectiveDryingPresets}
      isSelected={selectedPrinterIds.has(printer.id)}
      onSelect={handleSelectPrinter}
      onExpand={handleExpandPrinter}
      spoolDisplayTemplate={settings?.spool_display_template || undefined}
      virtualized={virtualized}
    />
  );

  return (
    <FarmQueueScope rows={ownsFarmQueueRows ? { pending: farmPendingRows, printing: farmPrintingRows } : null}>
    <div className="p-4">
      {/* Header section: title with PrinterIcon + StatusSummaryBar (upstream PR #1203). */}
      {monitorTarget && <Button size="sm" variant="outline" onClick={clearMonitorTarget}>{t('monitor.clearTarget', { id: monitorTarget })}</Button>}
      <div className="space-y-3 mb-4">
        <div>
          <h1 className="text-2xl font-bold text-white flex items-center gap-3">
            <PrinterIcon className="w-6 h-6 text-bambu-green" />
            {t('printers.title')}
          </h1>
          <StatusSummaryBar printers={printers} />
        </div>

        {/* Responsive toolbar: search input + filter/view/action controls
            inline on wide viewports, grouped under 3 overflow menus on narrow.
            ResizeObserver decides which layout fits at any given width. */}
        <div ref={toolbarRef} className="relative flex items-center gap-2">
          {/* Search bar (always inline; takes remaining space) */}
          {printers && printers.length > 0 && (
            <div className="relative min-w-0 flex-1">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray/50" />
              <input
                {...NO_AUTOFILL}
                type="text"
                name="printer-search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={t('printers.search')}
                aria-label={t('printers.search')}
                className="w-full h-8 pl-9 pr-8 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green"
              />
              {search && (
                <button
                  type="button"
                  aria-label={t('common.clear')}
                  onClick={() => setSearch('')}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-bambu-gray hover:text-white"
                >
                  <X className="w-4 h-4" />
                </button>
              )}
            </div>
          )}

          {/* Expanded inline controls (visible when wide enough) — also kept
              mounted off-screen when ``compactToolbar`` is true so we can
              measure its scrollWidth on every layout pass without race
              conditions. ``inert`` keeps it out of the focus/AT tree. */}
          <div
            ref={expandedToolbarControlsRef}
            aria-hidden={compactToolbar}
            inert={compactToolbar}
            className={`${compactToolbar ? 'absolute -left-[9999px] top-0 flex w-max pointer-events-none opacity-0' : 'flex'} ml-auto items-center justify-end gap-2 flex-nowrap [&>*]:shrink-0`}
          >
            <div className="h-6 w-px bg-bambu-dark-tertiary" />
            <div className="flex items-center gap-2">{renderFilterControls()}</div>
            <div className="h-6 w-px bg-bambu-dark-tertiary" />
            <div className="flex items-center gap-2">{renderViewControls()}</div>
            <div className="h-6 w-px bg-bambu-dark-tertiary" />
            <div className="flex items-center gap-2">{renderActionControls()}</div>
          </div>

          {/* Compact overflow menus (visible only when measureToolbar decides
              the inline ribbon overflows). 3 grouped icons: Filters / View /
              Actions, each opening a panel with the same controls re-rendered
              with ``inMenu=true`` so they go full-width inside the panel. */}
          {compactToolbar && (
            <div className="ml-auto flex items-center justify-end gap-1">
              <ToolbarMenu label={t('printers.toolbar.filters')} icon={<Filter className="w-4 h-4" />}>
                {(close) => <div className="flex w-48 flex-col gap-2">{renderFilterControls(true, close)}</div>}
              </ToolbarMenu>
              <ToolbarMenu label={t('printers.toolbar.view')} icon={<SlidersHorizontal className="w-4 h-4" />}>
                {() => <div className="flex w-48 flex-col gap-2">{renderViewControls(true)}</div>}
              </ToolbarMenu>
              <ToolbarMenu label={t('printers.toolbar.actions')} icon={<MoreHorizontal className="w-4 h-4" />} onClose={() => setShowPowerDropdown(false)}>
                {(close) => <div className="flex w-48 flex-col gap-2">{renderActionControls(true, close)}</div>}
              </ToolbarMenu>
            </div>
          )}
        </div>
      </div>


      {isLoading ? (
        <LoadingBlock label={t('common.loading')} className="py-12 text-bambu-gray" />
      ) : printers?.length === 0 ? (
        <Card>
          <CardContent className="text-center py-12">
            <p className="text-bambu-gray mb-4">{t('printers.noPrintersConfigured')}</p>
            <Button
              onClick={() => setShowAddModal(true)}
              disabled={!canAddPrinter}
              data-hint={addPrinterTitle}
            >
              <Plus className="w-4 h-4" />
              {t('printers.addPrinter')}
            </Button>
          </CardContent>
        </Card>
      ) : sortedPrinters.length === 0 && (monitorTarget || search.trim() || statusFilter !== 'all' || locationFilter !== 'all' || tagFilter.length > 0) ? (
        <Card>
          <CardContent className="text-center py-12">
            <p className="text-bambu-gray">{t('printers.noSearchResults')}</p>
          </CardContent>
        </Card>
      ) : displayedPageView === 'camwall' && !monitorTarget ? (
        <CameraWall
          printers={sortedPrinters}
          cameras={wallCameras}
          snapshotIntervalSec={camWallSnapshotSec}
          statusMode={camWallStatusMode}
          tileSize={camWallTileSize}
          onOpenPrinterCard={(id) => setExpandedPrinterId(id)}
          onChangeSnapshotIntervalSec={(next) => {
            setCamWallSnapshotSec(next);
            localStorage.setItem('camWallSnapshotSec', String(next));
          }}
          onChangeStatusMode={(next) => {
            setCamWallStatusMode(next);
            localStorage.setItem('camWallStatusMode', next);
          }}
          // The tile asks printers:control itself; an offline printer gets none.
          showControls
          controlsMode={camWallControlsMode}
          onChangeControlsMode={(next) => {
            setCamWallControlsMode(next);
            saveCamWallControlsMode(next);
          }}
          timeFormat={settings?.time_format || 'system'}
        />
      ) : groupedPrinters ? (
        /* Grouped by location or by tag */
        <div className="space-y-4">
          {groupedPrinters.map((group) => {
            const visibleItems = group.items.filter((printer) => progressivelyMountedPrinterIds.has(printer.id));
            if (visibleItems.length === 0) return null;
            return (
            <div key={group.key}>
              <h2
                className="text-lg font-semibold text-white mb-3 flex items-center gap-2 flex-wrap"
                data-hint={sortBy === 'tag' ? t('printers.tagGroupHint') : undefined}
              >
                <span className="w-2 h-2 rounded-full bg-bambu-green" style={group.color ? { backgroundColor: group.color } : undefined} />
                {group.label}
                <span className="text-sm font-normal text-bambu-gray">({group.items.length})</span>
                {group.locationId !== undefined && <LocationConditions locationId={group.locationId} />}
                {group.locationId !== undefined && (
                  <LocationCameras
                    locationId={group.locationId}
                    onOpenEmbedded={
                      cameraViewMode === 'embedded'
                        ? (id, name) => openEmbeddedCamera({ kind: 'camera', id, name })
                        : undefined
                    }
                  />
                )}
              </h2>
              <WindowVirtualGrid
                items={visibleItems}
                columns={regularGridColumns}
                estimateRowHeight={CARD_ROW_HEIGHT_ESTIMATE[cardSize] ?? CARD_ROW_HEIGHT_ESTIMATE[2]}
                rowGap={regularGridGap}
                className={`grid gap-4 items-start ${cardSize >= 3 ? 'gap-4' : ''} ${getGridClasses()}`}
                rowClassName={`grid items-start gap-x-4 ${cardSize >= 3 ? 'gap-x-6' : ''} ${getGridClasses()}`}
                getItemKey={(printer) => printer.id}
                renderItem={renderRegularPrinterCard}
                forceVirtualized={progressivelyMountedCardCount > 18}
                baseOverscan={cardSize === 1 ? 1 : 2}
                debugId={`printers-group-${group.key}`}
              />
            </div>
            );
          })}
        </div>
      ) : (
        /* Regular grid view */
        <WindowVirtualGrid
          items={mountedRegularPrinters}
          columns={regularGridColumns}
          estimateRowHeight={CARD_ROW_HEIGHT_ESTIMATE[cardSize] ?? CARD_ROW_HEIGHT_ESTIMATE[2]}
          rowGap={regularGridGap}
          className={`grid gap-4 items-start ${cardSize >= 3 ? 'gap-4' : ''} ${getGridClasses()}`}
          rowClassName={`grid items-start gap-x-4 ${cardSize >= 3 ? 'gap-x-6' : ''} ${getGridClasses()}`}
          getItemKey={(printer) => printer.id}
          renderItem={renderRegularPrinterCard}
          baseOverscan={cardSize === 1 ? 1 : 2}
          testId="printer-card-grid"
          debugId="printers"
        />
      )}

      {showAddModal && (
        <AddPrinterModal
          onClose={() => setShowAddModal(false)}
          onAdd={(data) => addMutation.mutate(data)}
          existingSerials={printers?.map(p => p.serial_number) || []}
        />
      )}

      {bulkSelection && (
        <BulkPrinterActionDialog
          action={bulkSelection.action}
          printers={bulkSelection.printers}
          onClose={() => setBulkSelection(null)}
        />
      )}
      {placementSelection && placementSelection.length > 0 && (
        <BulkPrinterPlacementDialog printers={placementSelection} onClose={() => setPlacementSelection(null)} />
      )}
      {/* Compact-card "expand into popup": re-mount the same PrinterCard
          with M-size sizing for the picked printer. The shell draws no
          header (``hideClose`` + no title): the card already shows the
          printer's name and carries the popup's X in its own button
          cluster (``onCollapse``), so a title bar above it repeated both.
          Closes through that X or Esc — a tap beside the card does not
          dismiss it. The popup card itself does NOT receive ``onExpand``
          (no nested popup) and is forced to ``viewMode='expanded'`` /
          ``cardSize=2`` regardless of the page's current sizing.

          Why a re-mount instead of cloning: the outer page still has the
          live-updating React-Query subscriptions for printer status,
          smart-plug state, AMS data etc. — re-using PrinterCard piggybacks
          on those subscriptions automatically, no extra wiring. */}
      {expandedPrinterId !== null && (() => {
        const expandedPrinter = sortedPrinters.find((p) => p.id === expandedPrinterId);
        if (!expandedPrinter) return null;
        return (
          // modal-body: card
          <Modal
            onClose={() => setExpandedPrinterId(null)}
            hideClose
            ariaLabel={expandedPrinter.name}
            size="xl"
            panelStyle={{ backgroundColor: 'transparent', border: 0, boxShadow: 'none' }}
            bodyClassName="my-4"
          >
            <PrinterCard
              printer={expandedPrinter}
              hideIfDisconnected={false}
              maintenanceInfo={maintenanceByPrinter[expandedPrinter.id]}
              viewMode="expanded"
              cardSize={2}
              onCollapse={() => setExpandedPrinterId(null)}
              spoolmanEnabled={spoolmanEnabled}
              spoolmanUnreachable={spoolmanUnreachable}
              inventoryModeUnknown={inventoryModeUnknown}
              rfidActionsReady={rfidActionsReady}
              hasUnlinkedSpools={hasUnlinkedSpools}
              linkedSpools={linkedSpools}
              spoolmanUrl={spoolmanStatus?.url}
              spoolmanSyncMode={spoolmanSyncMode}
              spoolmanSpools={spoolmanSpoolsData}
              spoolmanSlotAssignments={spoolmanSlotAssignments}
              spoolmanLoading={spoolmanLoading}
              onUnassignSpoolmanSpool={(spoolId) => unassignSpoolmanMutation.mutate(spoolId)}
              onGetAssignment={getAssignment}
              onUnassignSpool={(pid, aid, tid) => unassignMutation.mutate({ printerId: pid, amsId: aid, trayId: tid })}
              unassigningSpool={unassigningSpool}
              amsThresholds={settings ? {
                humidityGood: Number(settings.ams_humidity_good) || 40,
                humidityFair: Number(settings.ams_humidity_fair) || 60,
                tempGood: Number(settings.ams_temp_good) || 28,
                tempFair: Number(settings.ams_temp_fair) || 35,
              } : undefined}
              timeFormat={settings?.time_format || 'system'}
              dateFormat={settings?.date_format || 'system'}
              cameraViewMode={cameraViewMode}
              onCameraViewModeChange={chooseCameraViewMode}
              onOpenEmbeddedCamera={(id, name) => openEmbeddedCamera({ kind: 'printer', id, name })}
              checkPrinterFirmware={settings !== undefined && settings.check_printer_firmware !== false}
              firmwareBatchItem={hasPermission('firmware:read') ? activeFirmwareItems.get(expandedPrinter.id) : undefined}
              useSlicerApi={settings?.use_slicer_api ?? false}
              dryingPresets={effectiveDryingPresets}
              isSelected={selectedPrinterIds.has(expandedPrinter.id)}
              onSelect={handleSelectPrinter}
              spoolDisplayTemplate={settings?.spool_display_template || undefined}
            />
          </Modal>
        );
      })()}

      {/* Bulk Printer Toolbar */}
      {selectionMode && printers && (
        <BulkPrinterToolbar
          selectedIds={selectedPrinterIds}
          printers={printers}
          onClose={clearSelection}
          onSelectAll={selectAll}
          onSelectByLocation={selectByLocation}
          onSelectByState={selectByState}
          onAction={handleBulkAction}
          onPlacement={handleBulkPlacement}
          actionPending={bulkSelection !== null || placementSelection !== null}
        />
      )}
    </div>
    </FarmQueueScope>
  );
}
