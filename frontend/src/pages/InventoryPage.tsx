import { useState, useMemo, useEffect, useRef, useCallback, type CSSProperties, type ReactNode } from 'react';
import { useSearchParams } from 'react-router';
import { buildFilamentBackground } from '../components/filamentSwatchHelpers';
import { SpoolTableSkeleton } from '../components/SpoolTableSkeleton';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { formatInventoryWeight as formatWeight, gramsShort } from '../utils/weight';
import {
  Plus, Trash2, Archive, RotateCcw, Edit2, Package,
  Search,
  TrendingDown, Layers, Printer, AlertTriangle, X, Clock, LayoutGrid, TableProperties, Columns,
  ArrowUp, ArrowDown, ArrowUpDown, Group, ChevronDown, Check, RefreshCw, Disc3, Copy, Eraser,
  TrendingUp, Lock, Sparkles, Upload, Download, MapPin, History, ExternalLink, Store,
} from 'lucide-react';
import { ForecastPanel } from '../components/ForecastPanel';
import { ListViewToggle } from '../components/ListViewToggle';
import { shownView } from '../utils/viewModes';
import { builtinAssignments } from '../utils/slotInventoryMode';
import { SpoolUsageHistoryPanel } from '../components/SpoolUsageHistoryPanel';
import { api, ApiError } from '../api/client';
import type {
  InventorySpool,
  SpoolAssignment,
  SpoolCatalogEntry,
  SpoolGroupItem,
  SpoolListItem,
  SpoolListParams,
  SpoolmanDeleteResult,
} from '../api/client';
import { Button } from '../components/Button';
import { Select } from '../components/Select';
import { PaginationBar } from '../components/PaginationBar';
import { SpoolFormModal, type SpoolFormMode } from '../components/SpoolFormModal';
import { SpoolCsvImportModal } from '../components/SpoolCsvImportModal';
import { TableExportModal } from '../components/TableExportModal';
import { ConfirmModal } from '../components/ConfirmModal';
import { ColumnConfigModal, type ColumnConfig } from '../components/ColumnConfigModal';
import { LabelTemplatePickerModal } from '../components/LabelTemplatePickerModal';
import { BulkEditSpoolsModal } from '../components/BulkEditSpoolsModal';
import { LocationsModal } from '../components/LocationsModal';
import { KotushkinPricesModal } from '../components/KotushkinPricesModal';
import { StorageLocationConditions } from '../components/zigbee/StorageLocationConditions';
import { StorageConditionCell } from '../components/StorageConditionCell';
import { useToast } from '../contexts/ToastContext';
import { useAuth } from '../contexts/AuthContext';
import { resolveSpoolColorName } from '../utils/colors';
import { useColorCatalogVersion } from '../hooks/useColorCatalogVersion';
import { getCurrencySymbol } from '../utils/currency';
import { formatDateInput, parseUTCDate, type DateFormat } from '../utils/date';
import { formatSlotLabel, isAmsHtUnit } from '../utils/amsHelpers';
import { aggregateGroupSpool, spoolColorStockRow, stockByColor } from '../utils/inventoryGrouping';
import { StockByColorPanel } from '../components/StockByColorPanel';
import { parseSpoolLabel } from '../utils/spoolLabel';
import {
  loadFilters,
  saveFilters,
  withCurrentValue,
  withCurrentId,
  type ArchiveFilter,
  type UsageFilter,
  type StockFilter,
  type AssignedFilter,
  type ViewMode,
} from '../utils/inventoryFilters';
import {
  inventoryLocationsQueryKey,
  invalidateSpoolAndLocationQueries,
} from '../utils/inventoryQueries';
import {
  DEFAULT_SPOOL_DISPLAY_TEMPLATE,
  formatSpoolDisplayName,
  spoolDisplayNameMatches,
  templateShowsSpoolId,
} from '../utils/spoolName';
import { compareByOrder, parseSpoolSortOrder } from '../utils/spoolSort';
import { bulkResetOutcome } from '../utils/bulkResetOutcome';
import { shownCostPerKg } from '../utils/spoolCost';
// filterSpoolsByQuery — imported from utils/inventorySearch by Spoolman-mode upstream PR #1241; reserved for future Spoolman-side filtering paths.

type SortDirection = 'asc' | 'desc';
type SortState = { column: string; direction: SortDirection } | null;

type DisplayItem =
  | { type: 'single'; spool: InventorySpool }
  // `ids` is always the complete member list. `spools` carries the member
  // objects when the source has them inline (Spoolman mode's client-side
  // grouping); in server mode (task 4) it stays undefined and the members
  // are fetched lazily on expansion via their ids — and the server's exact
  // sums ride along instead, because members may be started (only a spool
  // loaded in a printer stays out of a group) and so do not share one
  // remaining weight.
  | {
      type: 'group';
      key: string;
      ids: number[];
      representative: InventorySpool;
      spools?: InventorySpool[];
      remainingTotal?: number;
      weightUsedTotal?: number;
      coreWeightTotal?: number;
      scaleWeightTotal?: number | null;
    };

/**
 * B.1 / A.17 — render the swatch as a layered CSS background composed by the
 * shared `buildFilamentBackground` helper: effect-overlay (sparkle / glow /
 * etc.) on top of the colour layer (solid / 135° gradient / hard-split bars
 * for dual-color · tri-color / conic for multicolor), with a fixed-tile
 * checkerboard underlayer so transparent spools render visibly. Same
 * helper drives the form preview and the `<FilamentSwatch>` component, so
 * the inventory list, group banner, and edit form can never disagree.
 */
function spoolSwatchStyle(s: InventorySpool): CSSProperties {
  return buildFilamentBackground({
    rgba: s.rgba,
    extraColors: s.extra_colors,
    effectType: s.effect_type,
    subtype: s.subtype,
  });
}

function spoolGroupKey(s: InventorySpool): string {
  // ⚠️ NO lot (operator ruling 2026-09-07). It used to be part of the key so a
  // purchase bundle's sequential lots stayed distinct — but an operator who
  // numbers every spool's lot individually then had a key unique per spool, and
  // grouping did nothing: every group held exactly one. The server dropped it
  // from its own key at the same time; the two modes must agree.
  // ⚠️ Spoolman-mode only since task 4 — the local inventory groups
  // server-side by the same 6-column key (see serverGroupKey below).
  return `${s.material}|${s.subtype || ''}|${s.brand || ''}|${s.color_name || ''}|${s.rgba || ''}|${s.label_weight}`;
}

/**
 * Stable client key for a SERVER group row (task 4): built from the row's
 * own key fields, which arrive already coalesced (`''`, never null), so it
 * matches `spoolGroupKey`'s shape and survives paging/refetches — the
 * `expandedGroups` set stays valid across both.
 */
function serverGroupKey(g: SpoolGroupItem): string {
  return `${g.material}|${g.subtype}|${g.brand}|${g.color_name}|${g.rgba}|${g.label_weight}`;
}

/**
 * Debounces a rapidly-changing value (300ms, same as FileManagerPage /
 * ArchivesPage) — the search box is a free-text field that would otherwise
 * fire one server round-trip per keystroke.
 */
function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

/**
 * The sort keys grouped mode accepts server-side (task 3's
 * `GROUP_SORT_KEYS`) — anything else is a 400, so the page must sanitize
 * BEFORE sending: a header click outside this set is ignored while grouped,
 * and toggling Group ON resets an incompatible sort (never fire the 400).
 */
const GROUP_SORT_COLUMNS = new Set([
  'display_name', 'material', 'brand', 'color_name',
  'id', 'lot', 'purchase_date', 'location', 'label_weight', 'net', 'remaining',
]);
const CONDITION_SORT_COLUMNS = new Set(['temperature', 'humidity', 'battery']);

/**
 * Map a table column id to its server sort key.
 *
 * OPERATOR RULING (2026-08-29, plan B): the swatch columns (`rgba` /
 * `color_combined`) REMAP to the colour-NAME sort — the server has no rgba
 * sort key and never learns one; the perceptual-hue client order is
 * superseded. Every other sortable column id matches its server key 1:1.
 */
function mapServerSortColumn(colId: string): string {
  return colId === 'rgba' || colId === 'color_combined' ? 'color_name' : colId;
}

// Column definitions for the inventory table
const COLUMN_CONFIG_KEY = 'bamdude-inventory-columns';
// How many member ids a grouped row prints before it says "+N". The rest are
// one chevron away; printing them all is what broke the grouped layout.
const GROUP_ID_PREVIEW = 5;
// Marks that loadColumnConfig has applied the 2026-09-07 default change once.
const COLUMN_DEFAULTS_APPLIED_KEY = 'bamdude-inventory-column-defaults-v2';

const DEFAULT_COLUMNS: ColumnConfig[] = [
  { id: 'id', label: '#', visible: true },
  { id: 'display_name', label: 'Name', visible: true },
  // Next to the name and visible: the lot is how the operator tells two
  // otherwise identical spools apart, now that it no longer splits groups.
  { id: 'lot', label: 'Lot', visible: true },
  { id: 'purchase_date', label: 'Date of purchase', visible: true },
  { id: 'added_time', label: 'Added', visible: false },
  { id: 'encode_time', label: 'Encoded', visible: false },
  { id: 'last_used_time', label: 'Last Used', visible: false },
  // Hidden by default (owner, 2026-11-15): the default table is dense already.
  { id: 'last_dried', label: 'Last dried', visible: false },
  { id: 'rgba', label: 'Color', visible: true },
  { id: 'material', label: 'Material', visible: true },
  { id: 'subtype', label: 'Subtype', visible: false },
  // On by default WITH the swatch: the two merge into one column (swatch +
  // name), which is the only colour column whose header may offer a sort — the
  // order is alphabetical by name, so the name has to be visible.
  { id: 'color_name', label: 'Color Name', visible: true },
  { id: 'brand', label: 'Brand', visible: true },
  { id: 'slicer_filament', label: 'Slicer Filament', visible: false },
  { id: 'location', label: 'Location', visible: true },
  { id: 'storage_location', label: 'Storage Location', visible: false },
  { id: 'temperature', label: 'Temperature', visible: false },
  { id: 'humidity', label: 'Humidity', visible: false },
  { id: 'battery', label: 'Battery', visible: false },
  { id: 'purchase_location', label: 'Purchase Location', visible: false },
  { id: 'material_number', label: 'Material number', visible: false },
  { id: 'label_weight', label: 'Label', visible: true },
  { id: 'net', label: 'Net', visible: true },
  { id: 'gross', label: 'Gross', visible: false },
  { id: 'added_full', label: 'Full', visible: false },
  { id: 'used', label: 'Used', visible: false },
  { id: 'printed_total', label: 'Printed Total', visible: false },
  { id: 'printed_since_weight', label: 'Printed Since Weight', visible: false },
  { id: 'note', label: 'Note', visible: false },
  { id: 'pa_k', label: 'PA(K)', visible: true },
  { id: 'tag_id', label: 'Tag ID', visible: false },
  { id: 'data_origin', label: 'Data Origin', visible: false },
  { id: 'tag_type', label: 'Linked Tag Type', visible: false },
  { id: 'stock', label: 'Stock', visible: false },
  { id: 'remaining', label: 'Remaining', visible: true },
  { id: 'spool_name', label: 'Spool', visible: false },
  { id: 'cost_per_kg', label: 'Cost/kg', visible: false },
  { id: 'weight_check', label: 'Weight Check', visible: false },
  { id: 'filament_diameter', label: 'Diameter', visible: false },
];

function loadColumnConfig(): ColumnConfig[] {
  try {
    const stored = localStorage.getItem(COLUMN_CONFIG_KEY);
    if (stored) {
      const parsed = JSON.parse(stored) as ColumnConfig[];
      const defaultIds = new Set(DEFAULT_COLUMNS.map((c) => c.id));
      const storedIds = new Set(parsed.map((c) => c.id));
      // Keep stored columns that still exist in defaults — preserves user's
      // own column order.
      const validStored = parsed.filter((c) => defaultIds.has(c.id));
      // Splice NEW default columns back at their default positions instead
      // of appending to the end (old behaviour buried newly-added defaults
      // like ``display_name`` past the right edge for existing users).
      const result = [...validStored];
      DEFAULT_COLUMNS.forEach((def, idx) => {
        if (!storedIds.has(def.id)) {
          const insertAt = Math.min(idx, result.length);
          result.splice(insertAt, 0, { ...def });
        }
      });
      // One-time: bring an existing config up to the 2026-09-07 defaults. A
      // saved config wins over DEFAULT_COLUMNS forever, so without this an
      // operator who has ever touched the column settings would see none of
      // the change — and would silently LOSE colour sorting, since the swatch
      // alone is no longer sortable (the order is alphabetical by name, so the
      // name has to be on screen). Runs once; change any of it back afterwards
      // and it stays changed.
      try {
        if (!localStorage.getItem(COLUMN_DEFAULTS_APPLIED_KEY)) {
          localStorage.setItem(COLUMN_DEFAULTS_APPLIED_KEY, '1');
          const colorName = result.find((c) => c.id === 'color_name');
          if (colorName) colorName.visible = true;
          const subtype = result.find((c) => c.id === 'subtype');
          if (subtype) subtype.visible = false;
          // Lot moves next to the name and comes on: it is how two otherwise
          // identical spools are told apart now that it no longer splits groups.
          const lotIdx = result.findIndex((c) => c.id === 'lot');
          if (lotIdx !== -1) {
            const [lot] = result.splice(lotIdx, 1);
            lot.visible = true;
            const nameIdx = result.findIndex((c) => c.id === 'display_name');
            result.splice(nameIdx === -1 ? result.length : nameIdx + 1, 0, lot);
          }
          saveColumnConfig(result);
        }
      } catch {
        // Storage unavailable — the defaults below are already correct.
      }
      return result;
    }
  } catch {
    // Ignore errors
  }
  return DEFAULT_COLUMNS.map((c) => ({ ...c }));
}

function saveColumnConfig(config: ColumnConfig[]) {
  try {
    localStorage.setItem(COLUMN_CONFIG_KEY, JSON.stringify(config));
  } catch {
    // Ignore errors
  }
}

/**
 * Translate the user-visible column list into what the table actually
 * renders. When both ``rgba`` (swatch) and ``color_name`` are visible,
 * they collapse into one ``color_combined`` pseudo-column at whichever
 * slot comes first in the user's order. The visibility/order settings
 * panel keeps the two separate so the user can toggle them independently.
 */
function toRenderColumns(visible: string[]): string[] {
  const idxRgba = visible.indexOf('rgba');
  const idxName = visible.indexOf('color_name');
  if (idxRgba === -1 || idxName === -1) return visible;
  const firstIdx = Math.min(idxRgba, idxName);
  const out: string[] = [];
  visible.forEach((c, i) => {
    if (c === 'rgba' || c === 'color_name') {
      if (i === firstIdx) out.push('color_combined');
    } else {
      out.push(c);
    }
  });
  return out;
}

// Material color mapping for pills
const MATERIAL_COLORS: Record<string, string> = {
  PLA: 'bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-400',
  ABS: 'bg-red-100 dark:bg-red-500/20 text-red-700 dark:text-red-400',
  PETG: 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-400',
  TPU: 'bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-400',
  ASA: 'bg-orange-100 dark:bg-orange-500/20 text-orange-700 dark:text-orange-400',
  PA: 'bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400',
  PC: 'bg-cyan-100 dark:bg-cyan-500/20 text-cyan-700 dark:text-cyan-400',
  PET: 'bg-sky-100 dark:bg-sky-500/20 text-sky-700 dark:text-sky-400',
};

type TFn = (key: string, opts?: Record<string, unknown>) => string;

// «55 °C · 8 h» of the last drying; empty when neither is known — a date set
// by hand, or a cycle BamDude neither started nor watched from its start.
function formatLastDriedDetails(spool: InventorySpool, t: TFn): string {
  const parts: string[] = [];
  if (spool.last_dried_temp != null) parts.push(t('inventory.lastDriedTemp', { temp: spool.last_dried_temp }));
  if (spool.last_dried_hours != null) {
    parts.push(t('inventory.lastDriedHours', { hours: Number(spool.last_dried_hours.toFixed(1)) }));
  }
  return parts.join(' · ');
}

function formatInventoryDate(dateStr: string | null, dateFormat: DateFormat = 'system'): string {
  if (!dateStr) return '–';
  const date = parseUTCDate(dateStr);
  if (!date) return '–';
  return formatDateInput(date, dateFormat);
}

// Slim shape for the LOCATION column — only the fields actually rendered.
// Sourced from either local SpoolAssignment (lokal) or SpoolmanSlotAssignment
// (Spoolman mode), so we can't reuse SpoolAssignment without dummy values.
type LocationDisplay = {
  printer_id: number;
  printer_name: string | null;
  ams_id: number;
  tray_id: number;
  ams_label: string | null;
};

type CellCtx = {
  spool: InventorySpool;
  isGroup?: boolean;
  remaining: number;
  pct: number;
  assignmentMap: Record<number, LocationDisplay>;
  catalogMap: Record<number, SpoolCatalogEntry>;
  currencySymbol: string;
  dateFormat: DateFormat;
  t: TFn;
  onSyncWeight?: (spool: InventorySpool) => void;
  spoolDisplayTemplate?: string;
};

// Column header labels (25 columns)
const columnHeaders: Record<string, (t: TFn) => string> = {
  id: (t) => t('inventory.columns.id'),
  display_name: (t) => t('inventory.columns.display_name'),
  purchase_date: (t) => t('inventory.columns.purchase_date'),
  added_time: (t) => t('inventory.columns.added_time'),
  encode_time: (t) => t('inventory.columns.encode_time'),
  last_used_time: (t) => t('inventory.columns.last_used_time'),
  last_dried: (t) => t('inventory.columns.last_dried'),
  rgba: (t) => t('inventory.columns.rgba'),
  material: (t) => t('inventory.columns.material'),
  subtype: (t) => t('inventory.columns.subtype'),
  color_name: (t) => t('inventory.columns.color_name'),
  // Same label as ``rgba`` — pseudo-column inserted by toRenderColumns()
  // when both swatch and name are visible.
  color_combined: (t) => t('inventory.columns.rgba'),
  brand: (t) => t('inventory.columns.brand'),
  slicer_filament: (t) => t('inventory.columns.slicer_filament'),
  location: (t) => t('inventory.columns.location'),
  storage_location: (t) => t('inventory.storageLocation'),
  temperature: (t) => t('inventory.temperature'),
  humidity: (t) => t('inventory.humidity'),
  battery: (t) => t('inventory.battery'),
  purchase_location: (t) => t('inventory.purchaseLocation'),
  material_number: (t) => t('inventory.materialNumber'),
  label_weight: (t) => t('inventory.columns.label_weight'),
  net: (t) => t('inventory.columns.net'),
  gross: (t) => t('inventory.columns.gross'),
  added_full: (t) => t('inventory.columns.added_full'),
  used: (t) => t('inventory.columns.used'),
  printed_total: (t) => t('inventory.columns.printed_total'),
  printed_since_weight: (t) => t('inventory.columns.printed_since_weight'),
  note: (t) => t('inventory.columns.note'),
  pa_k: (t) => t('inventory.columns.pa_k'),
  tag_id: (t) => t('inventory.columns.tag_id'),
  data_origin: (t) => t('inventory.columns.data_origin'),
  tag_type: (t) => t('inventory.columns.tag_type'),
  stock: (t) => t('inventory.columns.stock'),
  remaining: (t) => t('inventory.columns.remaining'),
  spool_name: (t) => t('inventory.columns.spool_name'),
  cost_per_kg: (t) => t('inventory.columns.cost_per_kg'),
  weight_check: (t) => t('inventory.columns.weight_check'),
  filament_diameter: (t) => t('inventory.columns.filament_diameter'),
  lot: (t) => t('inventory.columns.lot'),
};

// Column cell renderers (25 columns)
const columnCells: Record<string, (ctx: CellCtx) => ReactNode> = {
  id: ({ spool }) => (
    <span className="text-sm font-medium text-white">{spool.id}</span>
  ),
  display_name: ({ spool, spoolDisplayTemplate }) => (
    <span className="text-sm text-white truncate">
      {formatSpoolDisplayName(spool, spoolDisplayTemplate)}
    </span>
  ),
  added_time: ({ spool, dateFormat }) => (
    <span className="text-sm text-bambu-gray">{formatInventoryDate(spool.created_at, dateFormat)}</span>
  ),
  purchase_date: ({ spool, dateFormat }) => (
    <span className="text-sm text-bambu-gray">{spool.purchase_date ? formatInventoryDate(spool.purchase_date, dateFormat) : '–'}</span>
  ),
  encode_time: ({ spool, dateFormat }) => (
    <span className="text-sm text-bambu-gray">{formatInventoryDate(spool.encode_time, dateFormat)}</span>
  ),
  last_used_time: ({ spool, dateFormat, t }) => (
    <span className="text-sm text-bambu-gray">{spool.last_used ? formatInventoryDate(spool.last_used, dateFormat) : t('common.never')}</span>
  ),
  last_dried: ({ spool, dateFormat, t }) => {
    if (!spool.last_dried_at) return <span className="text-sm text-bambu-gray">–</span>;
    const details = formatLastDriedDetails(spool, t);
    return (
      <div className="text-sm text-bambu-gray">
        <div>{formatInventoryDate(spool.last_dried_at, dateFormat)}</div>
        {details && <div className="text-xs text-bambu-gray/60">{details}</div>}
      </div>
    );
  },
  rgba: ({ spool }) => (
    <div className="flex items-center justify-center">
      <span
        className="w-5 h-5 rounded-full border border-black/20 flex-shrink-0"
        style={spoolSwatchStyle(spool)}
        data-hint={spool.rgba ? `#${spool.rgba.substring(0, 6)}` : undefined}
      />
    </div>
  ),
  material: ({ spool }) => (
    <span className="text-sm text-white">{spool.material}</span>
  ),
  subtype: ({ spool }) => (
    <span className="text-sm text-bambu-gray">{spool.subtype || '–'}</span>
  ),
  color_name: ({ spool }) => (
    <span className="text-sm text-bambu-gray">{resolveSpoolColorName(spool.color_name, spool.rgba, spool.color_name_is_synthesized) || '–'}</span>
  ),
  // Merged cell for when both "rgba" swatch and "color_name" are visible —
  // see toRenderColumns(). Settings panel keeps the two separate entries so
  // the user can still hide one independently.
  color_combined: ({ spool }) => (
    <div className="flex items-center gap-2">
      <span
        className="w-5 h-5 rounded-full border border-black/20 flex-shrink-0"
        style={spoolSwatchStyle(spool)}
        data-hint={spool.rgba ? `#${spool.rgba.substring(0, 6)}` : undefined}
      />
      <span className="text-sm text-bambu-gray truncate">
        {resolveSpoolColorName(spool.color_name, spool.rgba, spool.color_name_is_synthesized) || '–'}
      </span>
    </div>
  ),
  brand: ({ spool }) => (
    <span className="text-sm text-bambu-gray">{spool.brand || '–'}</span>
  ),
  slicer_filament: ({ spool }) => (
    <span className="text-sm text-bambu-gray" data-hint={spool.slicer_filament || undefined}>
      {spool.slicer_filament_name || spool.slicer_filament || '–'}
    </span>
  ),
  location: ({ spool, assignmentMap, t }) => {
    const assignment = assignmentMap[spool.id];
    if (!assignment) return <span className="text-sm text-bambu-gray">–</span>;
    const printerLabel = assignment.printer_name || t('common.printerNumber', { id: assignment.printer_id });
    const isExternal = assignment.ams_id === 254 || assignment.ams_id === 255;
    const isHt = !isExternal && isAmsHtUnit(assignment.ams_id);
    const slotLabel = formatSlotLabel(assignment.ams_id, assignment.tray_id, isHt, isExternal);
    return (
      <span className="inline-flex items-center px-1.5 py-0.5 rounded text-xs font-medium bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-400">
        {printerLabel} {slotLabel}{assignment.ams_label ? ` (${assignment.ams_label})` : ''}
      </span>
    );
  },
  storage_location: ({ spool }) => {
    if (!spool.storage_location) return <span className="text-sm text-bambu-gray">–</span>;
    return (
      <span className="inline-flex flex-wrap items-center gap-1">
        <span className="inline-flex items-center px-1.5 py-0.5 rounded text-xs font-medium bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-400">
          {spool.storage_location}
        </span>
        {spool.location_id != null && <StorageLocationConditions locationId={spool.location_id} />}
      </span>
    );
  },
  temperature: ({ spool }) => spool.location_id != null
    ? <StorageConditionCell locationId={spool.location_id} category="temperature" /> : '–',
  humidity: ({ spool }) => spool.location_id != null
    ? <StorageConditionCell locationId={spool.location_id} category="humidity" /> : '–',
  battery: ({ spool }) => spool.location_id != null
    ? <StorageConditionCell locationId={spool.location_id} category="battery" /> : '–',
  purchase_location: ({ spool }) => {
    if (!spool.purchase_location) return <span className="text-sm text-bambu-gray">–</span>;
    return (
      <span className="inline-flex items-center px-1.5 py-0.5 rounded text-xs font-medium bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-400">
        {spool.purchase_location}
      </span>
    );
  },
  material_number: ({ spool }) => (
    spool.material_number
      ? <span className="text-sm font-mono text-white">{spool.material_number}</span>
      : <span className="text-sm text-bambu-gray">–</span>
  ),
  label_weight: ({ spool, t }) => (
    <span className="text-sm text-white">{formatWeight(spool.label_weight, t)}</span>
  ),
  net: ({ remaining, t }) => (
    <span className="text-sm text-white">{formatWeight(remaining, t)}</span>
  ),
  gross: ({ spool, remaining, t }) => (
    <span className="text-sm text-bambu-gray">{formatWeight(remaining + spool.core_weight, t)}</span>
  ),
  added_full: ({ spool, t }) => (
    <span className="text-sm text-bambu-gray">{spool.added_full == null ? '–' : spool.added_full ? t('common.yes') : t('common.no')}</span>
  ),
  used: ({ spool, t }) => (
    <span className="text-sm text-bambu-gray">{spool.weight_used > 0 ? formatWeight(spool.weight_used, t) : '–'}</span>
  ),
  printed_total: () => (
    <span className="text-sm text-bambu-gray/50">–</span>
  ),
  printed_since_weight: () => (
    <span className="text-sm text-bambu-gray/50">–</span>
  ),
  note: ({ spool }) => (
    <span className="text-sm text-bambu-gray max-w-[150px] truncate block" data-hint={spool.note || undefined}>{spool.note || '–'}</span>
  ),
  pa_k: ({ spool }) => {
    // Server-driven list rows are slim: `k_profiles` is null and the scalar
    // `k_profile_count` (SpoolListItem, task 1) carries the presence answer;
    // Spoolman/legacy shapes keep the array.
    const count = (spool as Partial<SpoolListItem>).k_profile_count ?? spool.k_profiles?.length ?? 0;
    if (count === 0) return <span className="text-sm text-bambu-gray">–</span>;
    return (
      <span className="inline-flex items-center px-1.5 py-0.5 rounded text-xs font-medium bg-bambu-green/20 text-bambu-green">
        K
      </span>
    );
  },
  tag_id: ({ spool }) => {
    const tag = spool.tag_uid || spool.tray_uuid;
    if (!tag) return <span className="text-sm text-bambu-gray/50">–</span>;
    return (
      <span className="text-sm text-bambu-gray font-mono" data-hint={tag}>
        {tag.length > 12 ? `${tag.slice(0, 6)}...${tag.slice(-4)}` : tag}
      </span>
    );
  },
  data_origin: ({ spool }) => (
    <span className="text-sm text-bambu-gray">{spool.data_origin || '–'}</span>
  ),
  tag_type: ({ spool }) => (
    <span className="text-sm text-bambu-gray">{spool.tag_type || '–'}</span>
  ),
  stock: ({ spool, t }) => {
    if (!spool.slicer_filament) {
      return (
        <span className="inline-flex items-center px-1.5 py-0.5 rounded text-xs font-medium bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400">
          {t('inventory.stock')}
        </span>
      );
    }
    return <span className="text-sm text-bambu-gray">–</span>;
  },
  remaining: ({ remaining, pct, t }) => (
    <div className="flex items-center gap-2">
      <div className="flex-1 h-2 bg-bambu-dark-tertiary rounded-full overflow-hidden">
        <div
          className={`h-full rounded-full ${pct > 50 ? 'bg-bambu-green' : pct > 20 ? 'bg-yellow-500' : 'bg-red-500'}`}
          style={{ width: `${Math.min(pct, 100)}%` }}
        />
      </div>
      <span className="text-xs text-bambu-gray min-w-[40px] text-right">{formatWeight(remaining, t)}</span>
    </div>
  ),
  spool_name: ({ spool, catalogMap }) => {
    const entry = spool.core_weight_catalog_id != null ? catalogMap[spool.core_weight_catalog_id] : undefined;
    return <span className="text-sm text-bambu-gray">{entry?.name || '–'}</span>;
  },
  cost_per_kg: ({ spool, currencySymbol, t }) => {
    // The rate a print is charged: a Spoolman spool without a price of its
    // own pays its filament's, shown here and marked as such.
    const { rate, fromFilament } = shownCostPerKg(spool);
    return (
      <span className="text-sm text-bambu-gray">
        {rate != null ? `${currencySymbol}${rate.toFixed(2)}` : '–'}
        {fromFilament && <span className="ml-1 text-xs opacity-70">{t('inventory.costFromFilament')}</span>}
      </span>
    );
  },
  weight_check: ({ spool, remaining, onSyncWeight, isGroup, t }) => {
    const scaleWeight = spool.last_scale_weight;
    if (scaleWeight == null) return <span className="text-sm text-bambu-gray/50" data-hint={t('inventory.noScaleMeasurement')}>–</span>;

    const coreWeight = spool.core_weight || 0;
    const calculatedWeight = remaining + coreWeight;

    // An individual reading below tare can mean the spool is off the scale.
    // A group always compares its measured total with its calculated total.
    let difference: number;
    let isMatch: boolean;
    if (!isGroup && scaleWeight < coreWeight) {
      difference = scaleWeight - coreWeight;
      isMatch = true;
    } else {
      difference = scaleWeight - calculatedWeight;
      isMatch = Math.abs(difference) <= 50;
    }

    const diffStr = difference > 0 ? `+${Math.round(difference)}` : `${Math.round(difference)}`;
    const tooltip = t('inventory.scaleCheckHint', {
      scale: Math.round(scaleWeight),
      calculated: Math.round(calculatedWeight),
      difference: diffStr,
      verdict: isMatch ? t('inventory.scaleWithinTolerance') : t('inventory.scaleMismatch'),
    });

    return (
      <div
        className={`flex items-center gap-1 text-sm font-medium ${isMatch ? 'text-green-700 dark:text-green-400' : 'text-yellow-700 dark:text-yellow-400'}`}
        data-hint={tooltip}
      >
        <span>{gramsShort(Math.round(scaleWeight), t)}</span>
        {isMatch ? (
          <Check className="w-3 h-3" />
        ) : (
          <>
            <AlertTriangle className="w-3 h-3" />
            {onSyncWeight && (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  e.preventDefault();
                  onSyncWeight(spool);
                }}
                className="p-1 hover:bg-bambu-green/20 rounded transition-colors text-bambu-green"
                aria-label={t('inventory.syncScaleWeight')} data-hint={t('inventory.syncScaleWeight')}
              >
                <RefreshCw className="w-3.5 h-3.5" />
              </button>
            )}
          </>
        )}
      </div>
    );
  },
  filament_diameter: ({ spool, t }) => (
    <span className="text-sm text-bambu-gray font-mono">
      {spool.filament_diameter ? t('units.millimetres', { value: spool.filament_diameter }) : '–'}
    </span>
  ),
  lot: ({ spool }) => (
    <span className="text-sm text-bambu-gray font-mono">{spool.lot ?? '–'}</span>
  ),
};

// Sort value extractors - return a comparable value for each sortable column
// LocationDisplay (Spoolman-mode) augments the legacy SpoolAssignment shape (BamDude PR #1241 port).
const columnSortValues: Record<string, (spool: InventorySpool, assignmentMap: Record<number, SpoolAssignment | LocationDisplay>) => string | number> = {
  id: (s) => s.id,
  // display_name is sortable — the real comparison lives in the sortedSpools
  // memo (it needs the user's configurable template which module scope can't
  // see). This stub only marks the column as sortable so handleSort accepts
  // header clicks and the ArrowUpDown affordance renders.
  display_name: () => 0,
  added_time: (s) => s.created_at || '',
  purchase_date: (s) => s.purchase_date || '',
  encode_time: (s) => s.encode_time || '',
  last_used_time: (s) => s.last_used || '',
  last_dried: (s) => s.last_dried_at || '',
  material: (s) => (s.material || '').toLowerCase(),
  subtype: (s) => (s.subtype || '').toLowerCase(),
  // The NAME column sorts by name — alphabetical is what it says on the header.
  color_name: (s) => (s.color_name || '').toLowerCase(),
  // ⚠️ Colour sorts by NAME, and only where the name is on screen.
  //
  // It used to sort by perceptual hue (`colorSortKey`), on the reasoning that
  // alphabetical order files a titanium grey under T and a burgundy under B,
  // which nobody reading a row of swatches can follow. That reasoning lost to a
  // worse problem: the SERVER has no rgba sort key and never will, so a
  // swatch-header click was already remapped to `color_name`. The two modes
  // therefore ordered the same column differently — hue here, alphabet on the
  // server — and the operator, seeing the server's order under a column of
  // swatches, read it as not sorting at all (2026-09-07 ruling).
  //
  // `rgba` deliberately has NO extractor, which is what makes `isColumnSortable`
  // refuse it: a rendered `rgba` column only ever exists when `color_name` is
  // hidden (with both on they merge into `color_combined`), so its header would
  // offer an alphabetical order whose key is nowhere on the row. The combined
  // column carries the name, so it sorts.
  color_combined: (s) => (s.color_name || '').toLowerCase(),
  brand: (s) => (s.brand || '').toLowerCase(),
  slicer_filament: (s) => (s.slicer_filament_name || s.slicer_filament || '').toLowerCase(),
  location: (s, am) => {
    const a = am[s.id];
    if (!a) return '';
    const isExt = a.ams_id === 254 || a.ams_id === 255;
    const isHt = !isExt && isAmsHtUnit(a.ams_id);
    const label = a.ams_label ? ` (${a.ams_label})` : '';
    return `${a.printer_name || ''} ${formatSlotLabel(a.ams_id, a.tray_id, isHt, isExt)}${label}`;
  },
  storage_location: (s) => (s.storage_location || '').toLowerCase(),
  purchase_location: (s) => (s.purchase_location || '').toLowerCase(),
  material_number: (s) => (s.material_number || '').toLowerCase(),
  label_weight: (s) => s.label_weight,
  net: (s) => Math.max(0, s.label_weight - s.weight_used),
  gross: (s) => Math.max(0, s.label_weight - s.weight_used) + s.core_weight,
  used: (s) => s.weight_used,
  remaining: (s) => s.label_weight > 0 ? Math.max(0, s.label_weight - s.weight_used) / s.label_weight : 0,
  note: (s) => (s.note || '').toLowerCase(),
  data_origin: (s) => (s.data_origin || '').toLowerCase(),
  tag_type: (s) => (s.tag_type || '').toLowerCase(),
  stock: (s) => s.slicer_filament ? 1 : 0,
  spool_name: (s) => s.core_weight_catalog_id ?? 0,
  cost_per_kg: (s) => shownCostPerKg(s).rate ?? 0,
  filament_diameter: (s) => s.filament_diameter || '',
  lot: (s) => s.lot ?? 0,
  weight_check: (s) => {
    if (s.last_scale_weight == null) return -1;
    const expectedGross = Math.max(0, s.label_weight - s.weight_used) + s.core_weight;
    return Math.abs(s.last_scale_weight - expectedGross);
  },
  // These markers enable the server sort; current storage values are resolved
  // at request time, before pagination. They are deliberately disabled in
  // client/Spoolman mode below, where this extractor cannot read sensor data.
  temperature: () => 0,
  humidity: () => 0,
  battery: () => 0,
};

const SORT_STATE_KEY = 'bamdude-inventory-sort';

/**
 * The list's default order, spelled out rather than implied.
 *
 * It used to start with no sort state at all: the server applied its own
 * default ordering and no header carried an arrow, so the one question a
 * sorted table must answer — "sorted by what?" — had no answer on screen.
 * By spool number, ascending (operator ruling 2026-09-08).
 */
const DEFAULT_SORT: SortState = { column: 'id', direction: 'asc' };

function loadSortState(): SortState {
  try {
    const stored = localStorage.getItem(SORT_STATE_KEY);
    if (stored) return JSON.parse(stored);
  } catch { /* ignore */ }
  return DEFAULT_SORT;
}

function saveSortState(state: SortState) {
  try {
    if (state) {
      localStorage.setItem(SORT_STATE_KEY, JSON.stringify(state));
    } else {
      localStorage.removeItem(SORT_STATE_KEY);
    }
  } catch { /* ignore */ }
}

// Wrapper: detects Spoolman mode and passes it to the shared inventory UI
export default function InventoryPageRouter() {
  const { data: spoolmanSettings, isLoading: spoolmanSettingsLoading } = useQuery({
    queryKey: ['spoolman-settings'],
    queryFn: api.getSpoolmanSettings,
    staleTime: 5 * 60 * 1000,
  });
  const spoolmanMode = spoolmanSettings?.spoolman_enabled === 'true';
  const spoolmanModeReady = !spoolmanSettingsLoading;

  // Spoolman mode renders OUR page, with or without an address (the owner's
  // decision, as upstream): History, Forecast, the cost column and the spool
  // form all live here. Spoolman's own interface is one link away, in a new
  // tab — which no mixed-content rule blocks, unlike the iframe this replaced.
  const spoolmanUrl = spoolmanMode ? (spoolmanSettings?.spoolman_url ?? '').trim().replace(/\/+$/, '') : '';

  return <InventoryPage spoolmanMode={spoolmanMode} spoolmanModeReady={spoolmanModeReady} spoolmanUrl={spoolmanUrl} />;
}

function InventoryPage({ spoolmanMode = false, spoolmanModeReady = true, spoolmanUrl = '' }: { spoolmanMode?: boolean; spoolmanModeReady?: boolean; spoolmanUrl?: string }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission, loading: authLoading } = useAuth();
  // Forecast tab gated on the permission, in both inventories: the server's
  // engine forecasts the Spoolman spools in Spoolman mode and the built-in ones
  // otherwise. `spoolmanModeReady` keeps the answer NO until the mode is
  // actually known — on a cold load spoolmanMode reads false while the settings
  // are still in flight, and the panel must not mount (and ask the built-in
  // spool lookups) in a session that turns out to be Spoolman.
  const canViewForecast =
    !authLoading && spoolmanModeReady && hasPermission('inventory:forecast_read');
  const [searchParams, setSearchParams] = useSearchParams();
  const [formModal, setFormModal] = useState<{ spool?: InventorySpool | null; mode: SpoolFormMode; labelKey?: string } | null>(null);
  const deepLinkHandled = useRef(false);
  const [confirmAction, setConfirmAction] = useState<
    | { type: 'delete' | 'archive' | 'reset-consumed-counter'; spoolId: number }
    | { type: 'reset-all-consumed-counters' }
    | null
  >(null);
  // Label printing (B.1 #809). null = closed; an id list pre-checks exactly
  // those; 'all' pre-checks the whole filtered set (resolved at render —
  // from `filteredSpools` in Spoolman mode, from the label-set fetch in
  // server mode).
  const [labelPickerSpoolIds, setLabelPickerSpoolIds] = useState<number[] | 'all' | null>(null);
  const [showBulkEdit, setShowBulkEdit] = useState(false);

  // Filter state
  // --- Bulk selection (#1795) -------------------------------------------
  //
  // Row checkboxes drive every bulk action. The previous behaviour — "edit
  // whatever the filter currently shows" — is preserved as an explicit
  // toolbar action ("select all matching the filter"), so nothing is lost,
  // but Delete and Archive can no longer fire against a set the user never
  // looked at.
  //
  // The selection is cleared whenever the visible set changes underneath it
  // (filter, search, tab, grouping), because a count in the toolbar that no
  // longer matches what is on screen is worse than no selection at all.
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set());
  const [bulkPending, setBulkPending] = useState(false);
  // Destructive bulk actions go through a confirmation — deleting a selection
  // is not undoable and the count can be large.
  const [confirmBulk, setConfirmBulk] = useState<'archive' | 'restore' | 'delete' | null>(null);

  const toggleSelected = (id: number) =>
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const setManySelected = (ids: number[], selected: boolean) =>
    setSelectedIds((prev) => {
      const next = new Set(prev);
      for (const id of ids) {
        if (selected) next.add(id);
        else next.delete(id);
      }
      return next;
    });

  const clearSelection = () => setSelectedIds(new Set());

  // Filters are restored from localStorage — see `loadFilters`. Read ONCE into
  // the initialisers rather than pushed in by an effect: a later write would be
  // a second render with a different list, and the selection-clearing effect
  // below would fire on it.
  const [storedFilters] = useState(loadFilters);

  const [archiveFilter, setArchiveFilter] = useState<ArchiveFilter>(storedFilters.archiveFilter);
  const [usageFilter, setUsageFilter] = useState<UsageFilter>(storedFilters.usageFilter);
  const [materialFilter, setMaterialFilter] = useState(storedFilters.materialFilter);
  const [brandFilter, setBrandFilter] = useState(storedFilters.brandFilter);
  // Filter by resolved colour NAME (single source of truth via the colour
  // catalog), with options drawn from existing (non-archived) spools only.
  const [colorFilter, setColorFilter] = useState(storedFilters.colorFilter);
  // Re-resolve colour-name options once the colour catalog finishes loading.
  const colorCatalogVersion = useColorCatalogVersion();
  const [categoryFilter, setCategoryFilter] = useState(storedFilters.categoryFilter);
  const [materialNumberFilter, setMaterialNumberFilter] = useState(storedFilters.materialNumberFilter);
  const [spoolFilter, setSpoolFilter] = useState(storedFilters.spoolFilter);
  const [stockFilter, setStockFilter] = useState<StockFilter>(storedFilters.stockFilter);
  const [assignedFilter, setAssignedFilter] = useState<AssignedFilter>(storedFilters.assignedFilter);
  const [search, setSearch] = useState(storedFilters.search);
  const [viewMode, setViewMode] = useState<ViewMode>(storedFilters.viewMode);
  const [rawSortState, setSortState] = useState<SortState>(loadSortState);
  const [columnConfig, setColumnConfig] = useState<ColumnConfig[]>(loadColumnConfig);
  const [showColumnModal, setShowColumnModal] = useState(false);
  const [groupSimilar, setGroupSimilar] = useState(() => {
    try {
      return localStorage.getItem('bamdude-inventory-group') === 'true';
    } catch { return false; }
  });
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(new Set());

  // Pagination state (pageSize persisted to localStorage)
  const [pageIndex, setPageIndex] = useState(0);
  const [pageSize, setPageSize] = useState(() => {
    try {
      const stored = localStorage.getItem('bamdude-inventory-pageSize');
      if (stored) {
        const n = Number(stored);
        if ([12, 24, 48, 96, -1].includes(n)) return n;
      }
    } catch { /* ignore */ }
    return 24;
  });

  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
  });

  const dateFormat: DateFormat = settings?.date_format || 'system';
  const spoolDisplayTemplate = settings?.spool_display_template || DEFAULT_SPOOL_DISPLAY_TEMPLATE;

  // CSV import/export (#1576). Local inventory only — disabled in Spoolman mode
  // (Spoolman owns the data store and has its own CSV import/export there).
  const [csvImportOpen, setCsvImportOpen] = useState(false);
  // Export goes through a small options dialog (encoding / delimiter /
  // decimal mark) — the next stop is usually a locale-bound spreadsheet.
  const [csvExportOpen, setCsvExportOpen] = useState(false);
  // Structured storage-location catalog manager (upstream #1505).
  const [locationsModalOpen, setLocationsModalOpen] = useState(false);
  const [pricesOpen, setPricesOpen] = useState(false);
  // Kotushkin (filament prices in Ukrainian shops): the button shows only once
  // an administrator has connected it in Settings → Filament.
  const { data: kotushkinStatus } = useQuery({
    queryKey: ['kotushkinStatus'],
    queryFn: api.kotushkinStatus,
    enabled: hasPermission('inventory:read'),
    retry: false,
    staleTime: 60 * 1000,
  });
  // Tooltip on both CSV buttons when they're disabled in Spoolman mode.
  const spoolmanCsvHint = spoolmanMode
    ? t('inventory.csv.spoolmanHint', 'In Spoolman mode, use Spoolman\'s built-in CSV import/export.')
    : undefined;

  // Query key PREFIX per data source. In local mode every server-driven
  // sub-query below (paged list, grouped list, facets, stats, group
  // members, label set, full set) is keyed UNDER ['inventory-spools'], so the existing
  // mutation invalidations — this helper, and SpoolFormModal's own
  // invalidation of `spoolsQueryKey` — refresh all of them by prefix without
  // touching a single mutation.
  const spoolsQueryKey = spoolmanMode ? ['spoolman-inventory-spools'] : ['inventory-spools'];
  const refreshSpoolQueries = () => invalidateSpoolAndLocationQueries(queryClient, spoolsQueryKey);
  // LEGACY full-array query — Spoolman mode ONLY (the plan keeps its whole
  // client-side pipeline untouched). The local mode is server-driven (task 4)
  // and never downloads the full inventory for the list again.
  const { data: spools, isLoading } = useQuery({
    queryKey: ['spoolman-inventory-spools'],
    queryFn: () => api.getSpoolmanInventorySpools(true),
    refetchInterval: 30000,
    enabled: spoolmanMode,
  });

  // Structured storage-location catalog + spool counts (upstream #1505).
  const { data: storageLocations = [] } = useQuery({
    queryKey: inventoryLocationsQueryKey,
    queryFn: api.getLocations,
  });

  // Storage-location filter is deep-linkable via ?location_id=<id> (or the
  // sentinel ``__none__`` for spools with no location set), same pattern as the
  // ?spool=<id> edit deep-link below.
  const _rawLocationParam = searchParams.get('location_id');
  const storageLocationFilter =
    _rawLocationParam === '__none__'
      ? '__none__'
      : _rawLocationParam && /^\d+$/.test(_rawLocationParam) && Number(_rawLocationParam) > 0
        ? _rawLocationParam
        : '';

  // ── Server-driven local mode (task 4, 2026-08-29 server-driven-lists) ────
  // Every filter/sort/search/page state becomes request params → queryKey →
  // server (the archives pattern); the client filter/sort/group/slice
  // pipeline below survives ONLY for Spoolman mode.
  const serverMode = !spoolmanMode;

  // The operator's own order (Settings → Filament) is this list's order while
  // no column is chosen: the built-in default (by spool number) steps aside
  // for it, the request carries no sort key and the server applies the chain —
  // Spoolman's whole list is ordered by the same chain in `compareSpools`.
  // The server's grouped list has orders of its own and is left alone.
  const spoolSortLevels = useMemo(
    () => parseSpoolSortOrder(settings?.spool_sort_order),
    [settings?.spool_sort_order],
  );
  const usesSettingsOrder = spoolSortLevels.length > 0
    && !(serverMode && groupSimilar)
    && (rawSortState === null || rawSortState === DEFAULT_SORT);
  const sortState: SortState = usesSettingsOrder ? null : rawSortState;

  // Search goes to the server as `q` — debounced so it doesn't fire one
  // request per keystroke. Spoolman mode keeps filtering on the raw value.
  const debouncedSearch = useDebouncedValue(search, 300);

  // Dropdown options come from the facets endpoint under the ACTIVE tab
  // (spec §3.6 — all five dimensions uniformly tab-scoped; the old client's
  // colour list skipped archived rows on both tabs, a quirk deliberately
  // normalized in task 2).
  const { data: facets } = useQuery({
    queryKey: ['inventory-spools', 'facets', archiveFilter],
    queryFn: () => api.getSpoolFacets(archiveFilter),
    enabled: serverMode,
  });

  // The colour dropdown groups the facets' RAW (color_name, rgba) pairs by
  // RESOLVED display name (the colour catalog lives client-side — plan
  // architecture); picking a name sends the group's raw lists back as the
  // filter. `colorCatalogVersion` re-groups once the catalog loads.
  const colorFacetGroups = useMemo(() => {
    void colorCatalogVersion;
    const map = new Map<string, { names: Set<string>; rgbas: Set<string> }>();
    for (const pair of facets?.colors ?? []) {
      const resolved = resolveSpoolColorName(pair.color_name, pair.rgba);
      if (!resolved) continue;
      let entry = map.get(resolved);
      if (!entry) {
        entry = { names: new Set(), rgbas: new Set() };
        map.set(resolved, entry);
      }
      if (pair.color_name != null) entry.names.add(pair.color_name);
      else if (pair.rgba != null) entry.rgbas.add(pair.rgba);
    }
    return map;
  }, [facets, colorCatalogVersion]);

  // Any filter/sort/scope change invalidates the current page AND the
  // selection — adjusted right here during render (the FileManagerPage
  // pattern): a `useEffect` would land one render late and let a stale-page
  // request fire first with {newFilter, oldPage}. The selection clear is the
  // bulk invariant's teeth — the library cycle twice shipped a page change
  // that skipped it and left the bulk bar armed over invisible rows.
  const listResetSignature = JSON.stringify([
    archiveFilter, usageFilter, materialFilter, brandFilter, colorFilter, categoryFilter,
    materialNumberFilter, spoolFilter, storageLocationFilter, stockFilter, assignedFilter,
    serverMode ? debouncedSearch : search, groupSimilar, spoolmanMode, sortState,
  ]);
  const [prevListResetSignature, setPrevListResetSignature] = useState(listResetSignature);
  let effectivePageIndex = pageIndex;
  if (listResetSignature !== prevListResetSignature) {
    setPrevListResetSignature(listResetSignature);
    setPageIndex(0);
    effectivePageIndex = 0;
    if (selectedIds.size > 0) setSelectedIds(new Set());
  }

  // Sort state → server sort key, sanitized: swatch columns remap to
  // color_name (operator ruling — see mapServerSortColumn), and grouped mode
  // drops anything outside its allowed subset instead of firing a 400.
  const serverSortBy = useMemo(() => {
    if (!sortState) return undefined;
    const key = mapServerSortColumn(sortState.column);
    if (groupSimilar && !GROUP_SORT_COLUMNS.has(key)) return undefined;
    if (CONDITION_SORT_COLUMNS.has(key) && !hasPermission('smart_sensors:read')) return undefined;
    return `${key}_${sortState.direction}`;
  }, [sortState, groupSimilar, hasPermission]);

  // The filter params shared by the list, ids and label-set queries.
  // ⚠️ `archived` is ALWAYS sent: the paged branch ignores the legacy
  // `include_archived` entirely, and omitting `archived` would mean "both
  // tabs at once" — a view the tabs never show (T1 review finding 6).
  const filterParams = useMemo(() => {
    const p: SpoolListParams = { archived: archiveFilter };
    if (usageFilter !== 'all') p.usage = usageFilter;
    if (materialFilter) p.material = materialFilter;
    if (brandFilter) p.brand = brandFilter;
    if (colorFilter) {
      const entry = colorFacetGroups.get(colorFilter);
      if (entry && (entry.names.size > 0 || entry.rgbas.size > 0)) {
        if (entry.names.size > 0) p.colors = [...entry.names].sort();
        if (entry.rgbas.size > 0) p.color_rgbas = [...entry.rgbas].sort();
      } else {
        // Facets not loaded yet, or a stale persisted name: send the chosen
        // name itself. Readable stored names resolve to themselves, so this
        // matches exactly those rows; a truly stale name yields zero rows —
        // the same answer the old client-side filter gave.
        p.colors = [colorFilter];
      }
    }
    if (categoryFilter) p.category = categoryFilter;
    if (materialNumberFilter) p.material_number = materialNumberFilter;
    if (spoolFilter) p.catalog_id = Number(spoolFilter);
    if (storageLocationFilter) p.location_id = storageLocationFilter;
    if (stockFilter !== 'all') p.stock = stockFilter;
    if (assignedFilter !== 'all') p.assigned = assignedFilter;
    if (debouncedSearch.trim()) p.q = debouncedSearch.trim();
    return p;
  }, [archiveFilter, usageFilter, materialFilter, brandFilter, colorFilter, colorFacetGroups,
      categoryFilter, materialNumberFilter, spoolFilter, storageLocationFilter, stockFilter, assignedFilter,
      debouncedSearch]);

  const displayedView = shownView(viewMode, (mode) => {
    if (mode === 'forecast') return canViewForecast;
    // Both inventories have a ledger; which one is shown waits for the mode.
    if (mode === 'history') return spoolmanModeReady;
    return true;
  }, 'table');

  const listParams = useMemo((): SpoolListParams => ({
    ...filterParams,
    ...(serverSortBy ? { sort_by: serverSortBy } : {}),
    page: effectivePageIndex + 1,
    ...(pageSize === -1 ? { all: true } : { per_page: pageSize }),
    // The cards view renders per-profile chips (the T1 projection gap) — the
    // opt-in fills `k_profiles` on each row; the table needs only the count.
    ...(displayedView === 'cards' ? { include_k_profiles: true } : {}),
  }), [filterParams, serverSortBy, effectivePageIndex, pageSize, displayedView]);

  // The Forecast tab renders <ForecastPanel/> INSTEAD of the list (:2630), so
  // the list's own feed buys nothing there — and it does not merely idle: it
  // 30 s-polls a page of spool rows nobody paints, and gates the panel's first
  // paint behind its own resolution.
  //
  // ⚠️ Sharper than waste: `pageSize` is PERSISTED and accepts -1 → `all:true`
  // (:811-820, :985). A user who once picked "All" in the spools pager was
  // firing a full-table download every 30 seconds while sitting on the
  // Forecast tab — the exact fetch this cycle exists to have deleted,
  // resurrected through a stored preference, on the one tab that was rewritten
  // to avoid it.
  //
  // The condition mirrors the render branch EXACTLY: a `canViewForecast` of
  // false falls back to the table, which does need the feed.
  const forecastViewActive = displayedView === 'forecast';
  // ⚠️ And the verdict is NOT in on the first tick — `canViewForecast` reads
  // false while auth and the Spoolman mode are still resolving. Fetching the
  // list "just in case" during that window is not a saved millisecond, it is
  // the whole full-table download happening anyway, once per visit; the
  // persisted "All" case makes that the exact cost this cycle removed. So the
  // feed WAITS for the answer whenever the stored view is the forecast, and
  // starts only if the answer comes back "no panel".
  const forecastVerdictPending = viewMode === 'forecast' && (authLoading || !spoolmanModeReady);
  // The History view (2026-09-01) is the same shape of thing as the forecast:
  // its own server-driven feed rendered INSTEAD of the list, so the list must
  // not keep polling behind it — a persisted "All" page size would otherwise
  // make that a full-table download every 30 s under a tab that never reads it.
  // It waits for the Spoolman mode to be known: each inventory has its own
  // ledger and its own feed, and the panel must never ask the wrong one.
  const historyViewActive = displayedView === 'history';
  const historyVerdictPending = viewMode === 'history' && !spoolmanModeReady;
  const listFeedSuppressed =
    forecastViewActive || forecastVerdictPending || historyViewActive || historyVerdictPending;

  // The paged list — flat or grouped, one enabled at a time. The 30s poll
  // the full-array query used to run now refetches the CURRENT PAGE only.
  const flatPageQuery = useQuery({
    queryKey: ['inventory-spools', 'page', listParams],
    queryFn: () => api.getSpoolsPaged(listParams),
    enabled: serverMode && !listFeedSuppressed && !groupSimilar,
    refetchInterval: 30000,
    placeholderData: (prev) => prev,
  });
  const groupPageQuery = useQuery({
    queryKey: ['inventory-spools', 'grouped', listParams],
    queryFn: () => api.getSpoolGroupsPaged(listParams),
    enabled: serverMode && !listFeedSuppressed && groupSimilar,
    refetchInterval: 30000,
    placeholderData: (prev) => prev,
  });
  const serverMeta = groupSimilar ? groupPageQuery.data?.meta : flatPageQuery.data?.meta;

  // Out-of-range page (rows deleted under us, per-page grown): clamp to the
  // last real page, and drop the selection with it — a page mutation the
  // user never asked for still must not leave the bulk bar armed over rows
  // that are no longer on screen. Render-phase like the signature reset
  // above; the inequality guard makes it settle in one extra render.
  if (serverMode && serverMeta && pageSize !== -1 && effectivePageIndex > serverMeta.last_page - 1) {
    setPageIndex(serverMeta.last_page - 1);
    if (selectedIds.size > 0) setSelectedIds(new Set());
  }

  // The stats cards, aggregated server-side (task 5, forecast-server-side).
  // This replaced the page's LAST full-table `all=true` fetch: five cards used
  // to be a client memo over every spool row. Keyed UNDER the
  // ['inventory-spools'] prefix so every spool-mutation invalidation refreshes
  // it exactly as it refreshed the feed it replaces. Deliberately NO
  // refetchInterval — same as that feed: once per visit, then on window focus
  // and on mutations. Spoolman mode never calls it (the endpoint aggregates
  // OUR table; that mode computes from the array it already holds).
  const { data: serverStats, isLoading: serverStatsLoading } = useQuery({
    queryKey: ['inventory-spools', 'stats'],
    queryFn: api.getInventoryStats,
    enabled: serverMode,
  });

  // What is left of each color, opened from the By Material card (upstream
  // #3284). Under the spool prefix, so whatever refreshes the card refreshes it.
  const [showStockByColor, setShowStockByColor] = useState(false);
  const stockByColorQuery = useQuery({
    queryKey: ['inventory-spools', 'stock-by-color'],
    queryFn: api.getStockByColor,
    enabled: serverMode && showStockByColor,
  });

  // The full spool SET — every row, both tabs, slim (no k_profiles fat).
  // Fetched ONLY while a surface that needs every spool OBJECT is open, never
  // on a plain visit:
  //
  //   • bulk edit — its selection can span pages ("Select all N matching"), so
  //     the visible page is not enough, and its autocomplete pool is
  //     deliberately "the system at large", not the current filter;
  //   • "Reset all usage" — the bulk mutation takes explicit ids, and the
  //     action resets ARCHIVED spools too (#1390 follow-up).
  //
  // Both are modal-gated, the `labelSetQuery` idiom below. The COUNTS those
  // surfaces show come from `serverStats`, so nothing is fetched merely to
  // decide whether to offer the action.
  const resetAllArmed = confirmAction?.type === 'reset-all-consumed-counters';
  const fullSpoolSetQuery = useQuery({
    queryKey: ['inventory-spools', 'full-set'],
    queryFn: async () => (await api.getSpoolsPaged({ page: 1, all: true })).items,
    enabled: serverMode && (showBulkEdit || resetAllArmed),
  });

  // Bulk edit renders nothing until the set arrives, so a FAILED fetch would
  // leave the button silently dead — clicking it again re-sets `showBulkEdit`
  // to the value it already holds, which re-renders nothing and refetches
  // nothing. Say so and close: dropping `showBulkEdit` disables the query, so
  // the next click re-enables it and TanStack starts a fresh attempt. ("Error
  // is not loading" — the twin of the loading guards above.)
  useEffect(() => {
    if (showBulkEdit && fullSpoolSetQuery.isError) {
      showToast(t('inventory.bulk.failedGeneric'), 'error');
      setShowBulkEdit(false);
    }
  }, [showBulkEdit, fullSpoolSetQuery.isError, showToast, t]);

  // The label picker's candidate pool: the CURRENT FILTERED SET (every page
  // of it), fetched once when the picker opens — so "print labels for
  // everything matching my filter" still spans pages, exactly what the old
  // full-array `filteredSpools` handed it.
  const labelSetQuery = useQuery({
    queryKey: ['inventory-spools', 'label-set', filterParams],
    queryFn: async () => (await api.getSpoolsPaged({ ...filterParams, page: 1, all: true })).items,
    enabled: serverMode && labelPickerSpoolIds !== null,
  });

  // Deep-link: open edit modal for ?spool=<id>
  // Prefer the already-loaded spool list (no extra API call); fall back to a
  // targeted fetch for the rare case where the full list hasn't arrived yet.
  const _rawSpoolParam = searchParams.get('spool');
  const isVersionedSpoolLink = searchParams.has('v') || searchParams.has('key');
  const versionedSpoolLabel = isVersionedSpoolLink ? parseSpoolLabel(searchParams) : null;
  const invalidSpoolLabel = isVersionedSpoolLink && (!versionedSpoolLabel || spoolmanMode);
  // Only accept strings of digits representing a positive integer — guards against
  // NaN (Number('abc')), 0, negatives, and floats like '1.5' that would produce
  // an invalid path parameter and trigger unnecessary 422 responses from the API.
  const deepLinkSpoolId =
    _rawSpoolParam && /^\d+$/.test(_rawSpoolParam) && Number(_rawSpoolParam) > 0
      ? Number(_rawSpoolParam)
      : null;
  // Spoolman mode still prefers the already-loaded full list; local mode
  // always takes the targeted fetch below — its paged rows are slim (no
  // k_profiles), and the edit dialog initializes its K-profile links from
  // the spool it is handed (spec §3.2: dialogs ride the detail fetch).
  const deepLinkInList = spoolmanMode && !isVersionedSpoolLink ? (spools?.find((s) => s.id === deepLinkSpoolId) ?? null) : null;

  const clearDeepLinkParam = useCallback(() => {
    deepLinkHandled.current = true;
    setSearchParams((prev) => {
      ['spool', 'src', 'v', 'key'].forEach((field) => prev.delete(field));
      return prev;
    }, { replace: true });
  }, [setSearchParams]);

  // Targeted fetch — only fires when mode is known and spool isn't in the list yet
  const {
    data: deepLinkSpool, isFetching: deepLinkFetching, isError: deepLinkFetchFailed, error: deepLinkError,
  } = useQuery({
    queryKey: spoolmanMode
      ? ['spoolman-inventory-spool', deepLinkSpoolId]
      : ['inventory-spool', deepLinkSpoolId, versionedSpoolLabel?.key],
    queryFn: () =>
      spoolmanMode
        ? api.getSpoolmanInventorySpool(deepLinkSpoolId!)
        : versionedSpoolLabel
          ? api.getSpool(versionedSpoolLabel.spoolId, versionedSpoolLabel.key)
          : api.getSpool(deepLinkSpoolId!),
    enabled: spoolmanModeReady && deepLinkSpoolId !== null && deepLinkInList === null && !invalidSpoolLabel,
    staleTime: versionedSpoolLabel ? 0 : Infinity,
    retry: (failureCount, error) =>
      failureCount < 2 && !(error instanceof ApiError && [404, 409].includes(error.status)),
  });

  useEffect(() => {
    if (deepLinkHandled.current) return;
    if (spoolmanModeReady && _rawSpoolParam !== null && invalidSpoolLabel) {
      clearDeepLinkParam();
      showToast(t('inventory.qrScan.missingSpool'), 'error');
      return;
    }

    // Case 1: spool is already in the fetched list
    if (spoolmanModeReady && deepLinkSpoolId && deepLinkInList) {
      clearDeepLinkParam();
      setFormModal({ spool: deepLinkInList, mode: 'edit' });
      return;
    }

    // Case 2: spool was fetched individually
    if (deepLinkSpool && (!isVersionedSpoolLink || (!deepLinkFetching && !deepLinkFetchFailed))) {
      clearDeepLinkParam();
      setFormModal({ spool: deepLinkSpool, mode: 'edit', labelKey: versionedSpoolLabel?.key });
      return;
    }

    // Case 3: fetch failed
    if (deepLinkFetchFailed) {
      clearDeepLinkParam();
      const status = deepLinkError instanceof ApiError ? deepLinkError.status : undefined;
      const message = status === 409 ? 'inventory.qrScan.missingSpool'
        : status === 404 ? 'inventory.deepLinkSpoolNotFound' : 'inventory.deepLinkFetchFailed';
      showToast(t(message), 'error');
    }
  }, [
    spoolmanModeReady,
    deepLinkSpoolId,
    deepLinkInList,
    deepLinkSpool,
    versionedSpoolLabel?.key,
    isVersionedSpoolLink,
    deepLinkFetching,
    deepLinkFetchFailed,
    deepLinkError,
    invalidSpoolLabel,
    _rawSpoolParam,
    clearDeepLinkParam,
    showToast,
    t,
  ]);

  /**
   * Open the edit/copy dialog with a FULL spool. Paged local-mode rows are
   * slim (`k_profiles: null`), and SpoolFormModal initializes its K-profile
   * link state from the spool it is handed at open — so local mode fetches
   * the detail shape first (spec §3.2: dialogs ride `GET /spools/{id}`).
   * Spoolman rows, and shapes that already carry `k_profiles` (a cards-view
   * row under the include opt-in, a deep-link fetch), open directly.
   */
  const openSpoolEditor = useCallback(
    async (spool: InventorySpool, mode: SpoolFormMode) => {
      if (spoolmanMode || spool.k_profiles != null) {
        setFormModal({ spool, mode });
        return;
      }
      try {
        const full = await api.getSpool(spool.id);
        setFormModal({ spool: full, mode });
      } catch {
        showToast(t('inventory.deepLinkFetchFailed'), 'error');
      }
    },
    [spoolmanMode, showToast, t],
  );

  /** A history row names a spool by id only — the ledger outlives the list,
   *  so the row cannot borrow an object from a page that may not be showing
   *  that spool at all (archived, filtered out, on another page). */
  const openSpoolById = useCallback(
    async (spoolId: number) => {
      try {
        const full = await api.getSpool(spoolId);
        setFormModal({ spool: full, mode: 'edit' });
      } catch {
        showToast(t('inventory.deepLinkFetchFailed'), 'error');
      }
    },
    [showToast, t],
  );

  // Built-in slot rows are neither fetched nor used in Spoolman mode: their
  // spool ids collide with Spoolman's and put a slot badge on an unrelated
  // spool (upstream 62fad59fd, issue #3430).
  const { data: fetchedAssignments } = useQuery({
    queryKey: ['spool-assignments'],
    queryFn: () => api.getAssignments(),
    enabled: !spoolmanMode,
    refetchInterval: 30000,
  });
  const assignments = builtinAssignments(spoolmanMode, fetchedAssignments);

  // Spoolman-mode slot assignments. spool.id IS the spoolman_spool_id, so this
  // feeds into the same assignmentMap that the LOCATION column reads.
  const {
    data: spoolmanSlotAssignments = [],
    isError: spoolmanSlotAssignmentsError,
  } = useQuery({
    queryKey: ['spoolman-slot-assignments', 'all'],
    queryFn: () => api.getSpoolmanSlotAssignments(),
    enabled: spoolmanMode,
    refetchInterval: 30000,
    staleTime: 10000,
    retry: 1,
  });

  // Surface a single toast when the slot-assignment endpoint goes down — the
  // LOCATION column would otherwise silently show "-" for every Spoolman spool.
  // useRef guard prevents repeated toasts during refetchInterval polls.
  const slotErrorToastShown = useRef(false);
  useEffect(() => {
    if (spoolmanSlotAssignmentsError && !slotErrorToastShown.current) {
      slotErrorToastShown.current = true;
      showToast(t('inventory.spoolmanUnreachable'), 'error');
    } else if (!spoolmanSlotAssignmentsError) {
      slotErrorToastShown.current = false;
    }
  }, [spoolmanSlotAssignmentsError, showToast, t]);

  const { data: catalogEntries } = useQuery({
    queryKey: ['spool-catalog'],
    queryFn: () => api.getSpoolCatalog(),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) =>
      spoolmanMode ? api.deleteSpoolmanInventorySpool(id) : api.deleteSpool(id),
    onSuccess: (result) => {
      refreshSpoolQueries();
      const warning = (result as SpoolmanDeleteResult).warning;
      if (warning) {
        // Deleted in Spoolman; its local cleanup has something to say (C047 §C7).
        showToast(t(`inventory.spoolmanDeleteWarning.${warning.code}`), 'warning');
        return;
      }
      showToast(t('inventory.spoolDeleted'), 'success');
    },
    onError: (error: Error) => {
      if (error instanceof ApiError && error.code === 'spool_in_use') {
        // A spool that has been used, or sits in a slot, is archived — never deleted.
        showToast(t('inventory.spoolDeleteInUse'), 'warning');
      } else if (error instanceof ApiError && error.code === 'spool_feeds_print') {
        showToast(t('inventory.spoolDeleteFeedsPrint'), 'warning');
      } else if (error instanceof ApiError && error.code === 'print_closing') {
        showToast(t('inventory.spoolDeletePrintClosing'), 'warning');
      } else if (
        error instanceof ApiError &&
        (error.code === 'spool_state_changed' ||
          error.code === 'spoolman_source_changed' ||
          error.code === 'spool_being_deleted')
      ) {
        showToast(t('inventory.spoolDeleteRetry'), 'warning');
      } else if (error instanceof ApiError && error.code === 'spoolman_outcome_unknown') {
        // Spoolman did not confirm: the list may be out of date either way.
        refreshSpoolQueries();
        showToast(t('inventory.spoolmanDeleteOutcomeUnknown'), 'error');
      } else if (error instanceof ApiError && error.status === 404) {
        showToast(t('inventory.deleteSpoolNotFound'), 'error');
      } else if (error instanceof ApiError && error.status === 503) {
        showToast(t('inventory.spoolmanUnreachable'), 'error');
      } else {
        showToast(t('inventory.deleteFailed'), 'error');
      }
    },
  });

  const archiveMutation = useMutation({
    mutationFn: (id: number) =>
      spoolmanMode ? api.archiveSpoolmanInventorySpool(id) : api.archiveSpool(id),
    onSuccess: () => {
      refreshSpoolQueries();
      showToast(t('inventory.spoolArchived'), 'success');
    },
    onError: (error: Error) => {
      if (error instanceof ApiError && error.status === 409) {
        // The spool feeds a running print: the server's own sentence says so.
        showToast(error.message || t('inventory.archiveFailed'), 'warning');
      } else if (error instanceof ApiError && error.status === 404) {
        showToast(t('inventory.archiveSpoolNotFound'), 'error');
      } else if (error instanceof ApiError && error.status === 503) {
        showToast(t('inventory.spoolmanUnreachable'), 'error');
      } else {
        showToast(t('inventory.archiveFailed'), 'error');
      }
    },
  });

  const restoreMutation = useMutation({
    mutationFn: (id: number) =>
      spoolmanMode ? api.restoreSpoolmanInventorySpool(id) : api.restoreSpool(id),
    onSuccess: () => {
      refreshSpoolQueries();
      showToast(t('inventory.spoolRestored'), 'success');
    },
    onError: (error: Error) => {
      if (error instanceof ApiError && error.status === 404) {
        showToast(t('inventory.restoreSpoolNotFound'), 'error');
      } else if (error instanceof ApiError && error.status === 503) {
        showToast(t('inventory.spoolmanUnreachable'), 'error');
      } else {
        showToast(t('inventory.restoreFailed'), 'error');
      }
    },
  });

  const resetConsumedCounterMutation = useMutation({
    mutationFn: (id: number) =>
      spoolmanMode ? api.resetSpoolmanInventorySpoolConsumedCounter(id) : api.resetSpoolConsumedCounter(id),
    onSuccess: () => {
      // Resetting usage flips whole spools out of the engine's history rate
      // tier — the forecast must move with the list, not on the next refocus.
      refreshSpoolQueries();
      showToast(t('inventory.consumedCounterReset'), 'success');
    },
    onError: () => {
      showToast(t('inventory.resetConsumedCounterFailed'), 'error');
    },
  });

  const bulkResetConsumedCounterMutation = useMutation({
    mutationFn: (ids: number[]) =>
      spoolmanMode
        ? api.bulkResetSpoolmanInventorySpoolConsumedCounter(ids)
        : api.bulkResetSpoolConsumedCounter(ids),
    onSuccess: (data) => {
      refreshSpoolQueries();
      // A spool Spoolman refused is not a reset one: say all / some / none,
      // as the other bulk actions do, and never a green "0 reset".
      const { kind, ok, failed } = bulkResetOutcome(data);
      const action = t('inventory.resetConsumedCounter');
      if (kind === 'ok') {
        showToast(t('inventory.allConsumedCountersReset', { count: ok }), 'success');
      } else if (kind === 'partial') {
        showToast(t('inventory.bulk.partial', { action, ok, failed }), 'warning');
      } else {
        showToast(t('inventory.bulk.failed', { action, count: failed }), 'error');
      }
    },
    onError: () => {
      showToast(t('inventory.resetConsumedCounterFailed'), 'error');
    },
  });

  // Bulk archive / restore / delete over the current selection (#1795).
  //
  // Both inventory modes are wired: Spoolman had none of these endpoints at
  // all, so mass actions there used to be impossible. The two backends report
  // differently — built-in returns counts plus `not_found`, Spoolman returns
  // counts plus a per-row `errors` list, because it is a remote service where
  // individual rows can fail — so the toast branches on all-succeeded /
  // partial / all-failed rather than always claiming success.
  const runBulk = async (
    kind: 'archive' | 'restore' | 'delete',
    ids: number[],
  ): Promise<{ ok: number; failed: number; refused: number; warned?: number }> => {
    if (spoolmanMode) {
      const res =
        kind === 'archive'
          ? await api.bulkArchiveSpoolmanInventorySpools(ids)
          : kind === 'restore'
            ? await api.bulkRestoreSpoolmanInventorySpools(ids)
            : await api.bulkDeleteSpoolmanInventorySpools(ids);
      const ok = res.archived ?? res.restored ?? res.deleted ?? 0;
      // An archive Spoolman never saw: the spool's slot feeds a running print (409); a delete
      // of a used or in-use spool (409, C047). A refusal with a reason, not a failure —
      // counted apart, as the built-in route reports it.
      const refused =
        kind === 'restore' ? 0 : (res.errors ?? []).filter((e) => e.status === 409).length;
      return { ok, failed: (res.errors?.length ?? 0) - refused, refused, warned: res.warnings?.length ?? 0 };
    }
    const res =
      kind === 'archive'
        ? await api.bulkArchiveSpools(ids)
        : kind === 'restore'
          ? await api.bulkRestoreSpools(ids)
          : await api.bulkDeleteSpools(ids);
    const ok = res.archived ?? res.restored ?? res.deleted ?? 0;
    return { ok, failed: res.not_found?.length ?? 0, refused: res.refused?.length ?? 0 };
  };

  const bulkActionMutation = useMutation({
    mutationFn: ({ kind, ids }: { kind: 'archive' | 'restore' | 'delete'; ids: number[] }) =>
      runBulk(kind, ids),
    onMutate: () => setBulkPending(true),
    onSettled: () => setBulkPending(false),
    onSuccess: ({ ok, failed, refused, warned }, { kind }) => {
      refreshSpoolQueries();
      const label = t(`inventory.bulk.action.${kind}`);
      if (warned) {
        // Deleted in Spoolman, with a local cleanup to look at (C047 §C7) — said beside the rest.
        showToast(t('inventory.bulk.deleteWarnings', { count: warned }), 'warning');
      }
      if (refused > 0) {
        // Used / in-use spools are never deleted, and a spool feeding a running
        // print is never archived: say how many stayed and why, and KEEP the
        // selection so the rest can be handled in the next click.
        showToast(
          t(kind === 'archive' ? 'inventory.bulk.archiveRefused' : 'inventory.bulk.deleteRefused', {
            ok,
            count: refused,
          }),
          'warning',
        );
        return;
      }
      if (ok > 0 && failed === 0) {
        showToast(t('inventory.bulk.done', { action: label, count: ok }), 'success');
        clearSelection();
      } else if (ok > 0) {
        // Partial: say so, and KEEP the selection so the user can retry the rest.
        showToast(t('inventory.bulk.partial', { action: label, ok, failed }), 'warning');
      } else {
        showToast(t('inventory.bulk.failed', { action: label, count: failed }), 'error');
      }
    },
    onError: (error: Error) => showToast(error.message || t('inventory.bulk.failedGeneric'), 'error'),
  });

  // The full-spool source for "Reset all usage" and the bulk-edit modal:
  // Spoolman's legacy array, or the modal-gated full set in local mode
  // (task 5). The stats cards no longer read from here at all.
  const fullSpoolSet = spoolmanMode ? spools : fullSpoolSetQuery.data;

  // ``resetableSpoolIds`` is the target of the "Reset all usage" bulk
  // action. Includes archived spools so a one-click "clear the lifetime
  // counter" actually clears the lifetime counter — archived consumed
  // weight now counts in Total Consumed too (#1390 follow-up).
  const resetableSpoolIds = useMemo(() => (fullSpoolSet ?? []).map((s) => s.id), [fullSpoolSet]);
  // The ids arrive only once the confirmation is armed — the dialog stays in
  // its loading state until then, so a fast click cannot fire the mutation
  // with an empty id list and report "0 reset".
  //
  // ⚠️ `isError` MUST stay in this condition. ConfirmModal treats `isLoading`
  // as modal-WIDE: it disables Cancel as well as Confirm, swallows Escape and
  // nulls the backdrop click. A failed fetch settles with `data === undefined`
  // forever, so without the error edge the dialog becomes undismissable and
  // the page needs a reload. The empty-list refusal in `onConfirm` below is
  // what keeps the "never fire []" property once the buttons come back.
  const resetAllIdsPending =
    resetAllArmed && serverMode && fullSpoolSetQuery.data === undefined && !fullSpoolSetQuery.isError;

  // Low stock threshold from backend settings
  const lowStockThreshold = settings?.low_stock_threshold ?? 20;
  const [showThresholdInput, setShowThresholdInput] = useState(false);
  const [thresholdInput, setThresholdInput] = useState(lowStockThreshold.toString());

  // Sync thresholdInput when lowStockThreshold changes and input is not shown
  useEffect(() => {
    if (!showThresholdInput) {
      setThresholdInput(lowStockThreshold.toString());
    }
  }, [lowStockThreshold, showThresholdInput]);

  const updateThresholdMutation = useMutation({
    mutationFn: (threshold: number) => api.updateSettings({ low_stock_threshold: threshold }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['ui-preferences'] });
      // The low-stock COUNT is served now (task 5), so the threshold is no
      // longer a memo dependency that recomputes it for free — this is the one
      // mutation on the page that changes what the server would answer without
      // touching a spool, so it must invalidate the spool prefix like every
      // other one. Without it the card reads "3" under a caption saying
      // "< 60%", which is exactly when the number is being read. The prefix
      // also carries the `usage=lowstock` LIST filter, whose query key has no
      // threshold in it either.
      queryClient.invalidateQueries({ queryKey: spoolsQueryKey });
      showToast(t('common.saved'), 'success');
      setShowThresholdInput(false);
    },
    onError: () => {
      showToast(t('inventory.lowStockThresholdError'), 'error');
    },
  });

  // Stats calculation (active spools only) — SPOOLMAN MODE ONLY since task 5
  // (2026-08-29 forecast-server-side). Local mode reads GET /inventory/stats,
  // which is this loop ported to SQL (the port is quoted line-for-line in
  // ``backend/tests/test_inventory_stats.py``); Spoolman proxies an external
  // system whose spool array the page already holds, so aggregating it here
  // costs nothing and our stats endpoint knows nothing about it.
  const spoolmanStats = useMemo(() => {
    const rows = spoolmanMode ? spools : null;
    if (!rows) return null;
    let totalWeight = 0;
    let totalConsumed = 0;
    let lowStock = 0;
    let activeCount = 0;
    const byMaterial: Record<string, { count: number; weight: number }> = {};
    for (const s of rows) {
      // "Total Consumed" is the resettable lifetime counter
      // (``weight_used - baseline``). Past consumption of an archived
      // spool is real history and must stay in the running total — so
      // this aggregation happens BEFORE the archived-skip below
      // (#1390 follow-up). Pre-m075 servers don't send the baseline
      // field — ``?? 0`` falls back to the old "raw weight_used" displayed value.
      totalConsumed += Math.max(0, s.weight_used - (s.weight_used_baseline ?? 0));
      if (s.archived_at) continue;
      activeCount++;
      const remaining = Math.max(0, s.label_weight - s.weight_used);
      totalWeight += remaining;
      const pct = s.label_weight > 0 ? (remaining / s.label_weight) * 100 : 0;
      // B.8 — per-spool override falls back to the global setting when NULL.
      const threshold = s.low_stock_threshold_pct ?? lowStockThreshold;
      if (pct < threshold) lowStock++;
      const mat = s.material || 'Unknown';
      if (!byMaterial[mat]) byMaterial[mat] = { count: 0, weight: 0 };
      byMaterial[mat].count++;
      byMaterial[mat].weight += remaining;
    }
    return {
      totalWeight,
      totalConsumed,
      lowStock,
      byMaterial,
      totalSpools: activeCount,
      // Every row, archived included — what "Reset all usage" acts on.
      allRows: rows.length,
    };
  }, [spoolmanMode, spools, lowStockThreshold]);

  // One shape for both backends, so every card below stays backend-blind.
  const stats = useMemo(() => {
    if (spoolmanMode) return spoolmanStats;
    if (!serverStats) return null;
    const byMaterial: Record<string, { count: number; weight: number }> = {};
    // Served heaviest-first; object key order preserves it through
    // `topMaterials`' stable sort.
    for (const b of serverStats.by_material) byMaterial[b.material] = { count: b.count, weight: b.remaining_g };
    return {
      totalWeight: serverStats.total_weight_g,
      totalConsumed: serverStats.total_consumed_g,
      lowStock: serverStats.low_stock_count,
      byMaterial,
      totalSpools: serverStats.active_spools,
      allRows: serverStats.total_spools,
    };
  }, [spoolmanMode, spoolmanStats, serverStats]);

  const inPrinterCount =
    (assignments?.length ?? 0) + (spoolmanMode ? spoolmanSlotAssignments.length : 0);

  const currencySymbol = getCurrencySymbol(settings?.currency || 'USD');

  // Map spool_id -> location display data for the LOCATION column.
  // Local SpoolAssignment entries first, then Spoolman SlotAssignment fills in
  // remaining IDs. Local wins on collision (defensive — modes are exclusive in
  // practice, but a stray pair with the same numeric id would otherwise be
  // unpredictable). spool.id IS the spoolman_spool_id in Spoolman mode.
  const assignmentMap = useMemo<Record<number, LocationDisplay>>(() => {
    const map: Record<number, LocationDisplay> = {};
    for (const a of assignments || []) {
      map[a.spool_id] = {
        printer_id: a.printer_id,
        printer_name: a.printer_name,
        ams_id: a.ams_id,
        tray_id: a.tray_id,
        ams_label: a.ams_label ?? null,
      };
    }
    for (const a of spoolmanSlotAssignments) {
      // Defensive: skip malformed entries (missing or invalid spool id, ams id,
      // tray id). The Pydantic response model on the backend should already
      // reject these, but MITM proxies and stale CDN responses can drop fields.
      if (
        typeof a?.spoolman_spool_id !== 'number' ||
        a.spoolman_spool_id <= 0 ||
        typeof a.printer_id !== 'number' ||
        typeof a.ams_id !== 'number' ||
        typeof a.tray_id !== 'number'
      ) continue;
      if (!map[a.spoolman_spool_id]) {
        map[a.spoolman_spool_id] = {
          printer_id: a.printer_id,
          printer_name: a.printer_name ?? null,
          ams_id: a.ams_id,
          tray_id: a.tray_id,
          ams_label: a.ams_label ?? null,
        };
      }
    }
    return map;
  }, [assignments, spoolmanSlotAssignments]);

  // Map catalog_id -> catalog entry for spool name column
  const catalogMap = useMemo(() => {
    const map: Record<number, SpoolCatalogEntry> = {};
    for (const e of catalogEntries || []) {
      map[e.id] = e;
    }
    return map;
  }, [catalogEntries]);

  // Materials by weight for the "By Material" stat card. Sorted heaviest
  // first so the dominant material lands at the top of the chip list.
  // No slice cap — operators with many materials (PLA / PETG / ABS / ASA /
  // TPU / PC / PA / Wood / etc.) need to see them all on the dashboard;
  // the card flex-wraps chips so it just grows in height when the list is
  // long, and the other 4 stat cards in the row stretch to match.
  const topMaterials = useMemo(() => {
    if (!stats) return [];
    return Object.entries(stats.byMaterial).sort((a, b) => b[1].weight - a[1].weight);
  }, [stats]);

  const colorStock = useMemo(() => {
    // Names come from the color catalog, which the linter cannot follow (#3090).
    void colorCatalogVersion;
    if (!showStockByColor) return null;
    const rows = spoolmanMode
      ? spools?.filter((s) => !s.archived_at).map(spoolColorStockRow)
      : stockByColorQuery.data;
    // A synthesized name is the spool's subtype, not a color: as a key it would
    // add up every matte spool whose hex the catalog does not know.
    return rows
      ? stockByColor(rows, (row) => resolveSpoolColorName(row.color_name_is_synthesized ? null : row.color_name, row.rgba))
      : null;
  }, [showStockByColor, spoolmanMode, spools, stockByColorQuery.data, colorCatalogVersion]);

  // Filtering pipeline — SPOOLMAN MODE ONLY since task 4 (2026-08-29): the
  // local inventory sends every one of these predicates to the server as
  // params (see filterParams above; the deleted client chain was ported to
  // SQL as the behavioral spec in task 1). Spoolman proxies an external
  // system with its own API shape and deliberately keeps this path.
  const filteredSpools = useMemo(() => {
    // The search below resolves colour names through the catalogue, which the
    // linter cannot follow — named so the memo recomputes once it loads (#3090).
    void colorCatalogVersion;
    let filtered = spoolmanMode ? spools || [] : [];

    // Archive filter
    if (archiveFilter === 'active') {
      filtered = filtered.filter((s) => !s.archived_at);
    } else {
      filtered = filtered.filter((s) => !!s.archived_at);
    }

    // Usage filter
    if (usageFilter === 'used') {
      filtered = filtered.filter((s) => s.weight_used > 0);
    } else if (usageFilter === 'new') {
      filtered = filtered.filter((s) => s.weight_used === 0);
    } else if (usageFilter === 'lowstock') {
      filtered = filtered.filter((s) => {
        const remaining = Math.max(0, s.label_weight - s.weight_used);
        const pct = s.label_weight > 0 ? (remaining / s.label_weight) * 100 : 0;
        // B.8 — per-spool override falls back to the global setting.
        const threshold = s.low_stock_threshold_pct ?? lowStockThreshold;
        return pct < threshold;
      });
    }

    // Material dropdown
    if (materialFilter) {
      filtered = filtered.filter((s) => s.material === materialFilter);
    }

    // Brand dropdown
    if (brandFilter) {
      filtered = filtered.filter((s) => s.brand === brandFilter);
    }

    // Colour dropdown — matches the resolved colour NAME (catalog single
    // source of truth), so two near-identical hexes that map to the same
    // name (e.g. both "Black") filter together.
    if (colorFilter) {
      filtered = filtered.filter((s) => resolveSpoolColorName(s.color_name, s.rgba, s.color_name_is_synthesized) === colorFilter);
    }

    // Category dropdown (#729) — '__none__' picks uncategorised spools.
    if (categoryFilter) {
      if (categoryFilter === '__none__') {
        filtered = filtered.filter((s) => !s.category);
      } else {
        filtered = filtered.filter((s) => s.category === categoryFilter);
      }
    }

    // Material number — '__none__' picks spools without one.
    if (materialNumberFilter) {
      filtered = materialNumberFilter === '__none__'
        ? filtered.filter((s) => !s.material_number)
        : filtered.filter((s) => s.material_number === materialNumberFilter);
    }

    // Spool name dropdown
    if (spoolFilter) {
      const catalogId = Number(spoolFilter);
      filtered = filtered.filter((s) => s.core_weight_catalog_id === catalogId);
    }

    // Storage location dropdown (upstream #1505 catalog). ``__none__`` lets the
    // user find spools with no location. Match on the FK when present; fall back
    // to the denormalized free-text string (legacy rows not yet re-saved).
    if (storageLocationFilter) {
      if (storageLocationFilter === '__none__') {
        filtered = filtered.filter((s) => !s.location_id && !s.storage_location?.trim());
      } else {
        const locId = Number(storageLocationFilter);
        const locName = storageLocations.find((l) => l.id === locId)?.name?.trim().toLowerCase();
        filtered = filtered.filter((s) => {
          if (s.location_id != null) return s.location_id === locId;
          if (locName) return (s.storage_location || '').trim().toLowerCase() === locName;
          return false;
        });
      }
    }

    // Stock filter
    if (stockFilter === 'stock') {
      filtered = filtered.filter((s) => !s.slicer_filament);
    } else if (stockFilter === 'configured') {
      filtered = filtered.filter((s) => !!s.slicer_filament);
    }

    // Loaded in a printer, or on the shelf. Reads the same `assignmentMap` the
    // Location column renders from, so the filter and the column can never
    // disagree — and so it answers for BOTH inventory backends: the map is
    // already merged from local assignments and Spoolman's slot assignments.
    if (assignedFilter === 'assigned') {
      filtered = filtered.filter((s) => !!assignmentMap[s.id]);
    } else if (assignedFilter === 'unassigned') {
      filtered = filtered.filter((s) => !assignmentMap[s.id]);
    }

    // Global search — tokenised substring match against the synthesised display
    // name so queries like "SUN Bl" find "SUNLU PETG Black". Also keeps the
    // prior per-column fallbacks so a free-text search still hits note /
    // slicer_filament_name / subtype fields that aren't always folded into
    // the template.
    if (search) {
      const q = search.toLowerCase();
      filtered = filtered.filter((s) => {
        const displayName = formatSpoolDisplayName(s, spoolDisplayTemplate);
        if (spoolDisplayNameMatches(displayName, search)) return true;
        return (
          s.brand?.toLowerCase().includes(q) ||
          s.material.toLowerCase().includes(q) ||
          s.color_name?.toLowerCase().includes(q) ||
          // The name the list shows, not only the stored one (#3090).
          resolveSpoolColorName(s.color_name, s.rgba, s.color_name_is_synthesized)?.toLowerCase().includes(q) ||
          s.subtype?.toLowerCase().includes(q) ||
          s.note?.toLowerCase().includes(q) ||
          s.slicer_filament_name?.toLowerCase().includes(q)
        );
      });
    }

    return filtered;
  }, [spoolmanMode, spools, archiveFilter, usageFilter, materialFilter, brandFilter, colorFilter, categoryFilter, materialNumberFilter, spoolFilter, storageLocationFilter, stockFilter, assignedFilter, assignmentMap, search, spoolDisplayTemplate, lowStockThreshold, storageLocations, colorCatalogVersion]);

  // Reset page on filter changes
  const resetPage = () => setPageIndex(0);

  // Storage-location filter writes to the URL (?location_id=<id>|__none__) so
  // the current view is shareable/deep-linkable, mirroring the ?spool= pattern.
  const setStorageLocationFilter = useCallback((value: string) => {
    setSearchParams((prev) => {
      prev.delete('location_id');
      if (value) {
        prev.set('location_id', value);
      }
      return prev;
    }, { replace: true });
    resetPage();
  }, [setSearchParams]);

  // Unique values for filter dropdowns. Server mode reads the facets
  // endpoint (tab-scoped distincts, task 2); Spoolman mode keeps deriving
  // from its full client array.
  const uniqueMaterials = spoolmanMode
    ? [...new Set(spools?.map((s) => s.material) || [])].sort()
    : [...(facets?.materials ?? [])].sort();
  const uniqueBrands = spoolmanMode
    ? ([...new Set(spools?.map((s) => s.brand).filter(Boolean) || [])].sort() as string[])
    : [...(facets?.brands ?? [])].sort();
  // Colour options by RESOLVED colour name. Server mode groups the facets'
  // raw pairs (colorFacetGroups above); Spoolman keeps the array walk.
  // ``colorCatalogVersion`` is referenced so the list re-resolves once the
  // colour catalog loads.
  const uniqueColors = useMemo(() => {
    void colorCatalogVersion;
    if (!spoolmanMode) return [...colorFacetGroups.keys()].sort((a, b) => a.localeCompare(b));
    const set = new Set<string>();
    for (const s of spools || []) {
      if (s.archived_at) continue;
      const name = resolveSpoolColorName(s.color_name, s.rgba, s.color_name_is_synthesized);
      if (name) set.add(name);
    }
    return [...set].sort((a, b) => a.localeCompare(b));
  }, [spoolmanMode, spools, colorFacetGroups, colorCatalogVersion]);
  const uniqueSpoolCatalogIds = (
    spoolmanMode
      ? [...new Set(spools?.map((s) => s.core_weight_catalog_id).filter((id): id is number => id != null) || [])]
      : [...(facets?.catalog_ids ?? [])]
  ).sort((a, b) => {
    const nameA = (catalogMap[a]?.name || '').toLowerCase();
    const nameB = (catalogMap[b]?.name || '').toLowerCase();
    return nameA.localeCompare(nameB);
  });
  const uniqueCategories = spoolmanMode
    ? [...new Set((spools?.map((s) => s.category?.trim()).filter(Boolean) as string[]) || [])].sort()
    : [...(facets?.categories ?? [])].sort();
  const uniqueMaterialNumbers = spoolmanMode
    ? [...new Set((spools?.map((s) => s.material_number?.trim()).filter(Boolean) as string[]) || [])].sort()
    : [...(facets?.material_numbers ?? [])].sort();
  // The "None"/"Unfiled" bucket options: the facets contract carries exactly
  // five keys — hasUncategorized/hasUnsetStorageLocation are deliberately
  // NOT in it (task 2 ruling), so server mode offers both buckets
  // UNCONDITIONALLY: a bucket that matches zero rows is harmless, a missing
  // one strands the rows it names. Spoolman keeps the derived booleans.
  const hasUncategorized = spoolmanMode ? (spools ?? []).some((s) => !s.category) : true;
  // Storage-location options now come from the catalog query (upstream #1505);
  // the chip only needs to know whether an "unfiled" bucket should be offered.
  const hasUnsetStorageLocation = spoolmanMode
    ? (spools ?? []).some((s) => !s.location_id && !s.storage_location?.trim())
    : true;

  // Check if any filters are non-default
  const hasActiveFilters = archiveFilter !== 'active' || usageFilter !== 'all' || !!materialFilter || !!brandFilter || !!colorFilter || !!categoryFilter || !!materialNumberFilter || !!spoolFilter || !!storageLocationFilter || stockFilter !== 'all' || assignedFilter !== 'all' || !!search;

  const handleColumnConfigSave = (config: ColumnConfig[]) => {
    setColumnConfig(config);
    saveColumnConfig(config);
  };

  // Visible column IDs in order
  const visibleColumns = useMemo(
    () => columnConfig.filter((c) => c.visible).map((c) => c.id),
    [columnConfig]
  );

  // Rendered columns: settings still expose ``rgba`` and ``color_name`` as
  // two independent toggles, but the table merges them into a single
  // "Колір" column when both are on so the swatch + name read as one thing.
  // When only ``color_name`` is visible it still renders as plain text, just
  // with the "Колір" header via getHeaderLabel() below.
  const renderColumns = useMemo(() => toRenderColumns(visibleColumns), [visibleColumns]);

  const getHeaderLabel = (colId: string): string => {
    // Header override: when only ``color_name`` is visible, label it "Колір"
    // too so the table is consistent regardless of which toggle is on.
    if (colId === 'color_name' && !visibleColumns.includes('rgba')) {
      return t('inventory.columns.rgba');
    }
    return columnHeaders[colId]?.(t) ?? colId;
  };

  /**
   * Whether a column header sorts right now. Server-driven grouped mode
   * accepts only GROUP_SORT_COLUMNS (400s on anything else) — the
   * header must not offer what a click cannot deliver. Spoolman mode keeps
   * sorting everything client-side.
   */
  const isColumnSortable = (colId: string): boolean => {
    if (!columnSortValues[colId]) return false;
    if (CONDITION_SORT_COLUMNS.has(colId)) return serverMode && !groupSimilar && hasPermission('smart_sensors:read');
    if (serverMode && groupSimilar) return GROUP_SORT_COLUMNS.has(mapServerSortColumn(colId));
    return true;
  };

  const handleSort = (colId: string) => {
    if (!isColumnSortable(colId)) return; // Not sortable (here and now)
    // Decided from the sort the table SHOWS: under the settings order no
    // header is active, so a first click on any column sorts it ascending.
    let next: SortState;
    if (sortState?.column === colId) {
      // Toggle direction, and on the third click go back to the DEFAULT
      // order rather than to no order at all: the table is always sorted by
      // something, so leaving every header arrowless would just hide which.
      next = sortState.direction === 'asc' ? { column: colId, direction: 'desc' } : DEFAULT_SORT;
    } else {
      next = { column: colId, direction: 'asc' };
    }
    // The default is remembered as «nothing chosen», so it stays the default
    // when the settings order is added or removed later.
    saveSortState(next === DEFAULT_SORT ? null : next);
    setSortState(next);
    resetPage();
  };

  const settingsOrderCompare = useMemo(
    () => compareByOrder(spoolSortLevels, spoolDisplayTemplate),
    [spoolSortLevels, spoolDisplayTemplate],
  );

  const nameShowsSpoolId = useMemo(() => templateShowsSpoolId(spoolDisplayTemplate), [spoolDisplayTemplate]);

  // Shared by the flat client list, group headers and expanded group members.
  const compareSpools = useCallback((a: InventorySpool, b: InventorySpool): number => {
    if (!sortState) {
      return usesSettingsOrder ? settingsOrderCompare(a, b) : 0;
    }
    // display_name sorts via the synthesised name (user-configurable template)
    // rather than any raw column — locale-aware so "Ясен" sorts cyrillically
    // and digits within a name (e.g. "100% PLA") compare numerically where
    // numeric flag is available.
    const nameFor = (s: InventorySpool) =>
      formatSpoolDisplayName(s, spoolDisplayTemplate).toLowerCase();
    const byName = () => nameFor(a).localeCompare(nameFor(b), undefined, { numeric: true });
    // What the column leaves equal goes ascending: by the name when it shows
    // the spool number, otherwise by the number — the server's
    // `inventory_service.spool_tiebreak` (owner, 2026-11-27).
    const tieBreak = () => (nameShowsSpoolId && byName()) || a.id - b.id;
    if (sortState.column === 'display_name') {
      const cmp = byName();
      return (sortState.direction === 'asc' ? cmp : -cmp) || tieBreak();
    }
    const extractor = columnSortValues[sortState.column];
    if (!extractor) return 0;
    const va = extractor(a, assignmentMap);
    const vb = extractor(b, assignmentMap);
    if (va < vb) return sortState.direction === 'asc' ? -1 : 1;
    if (va > vb) return sortState.direction === 'asc' ? 1 : -1;
    return tieBreak();
  }, [sortState, assignmentMap, spoolDisplayTemplate, nameShowsSpoolId, usesSettingsOrder, settingsOrderCompare]);
  const sortedSpools = useMemo(() => [...filteredSpools].sort(compareSpools), [filteredSpools, compareSpools]);

  // Group similar spools when toggle is active — Spoolman's CLIENT-side
  // grouping; the local mode receives ready-made group rows from the server
  // (`group_similar=true`, task 3) and never runs this walk.
  const clientDisplayItems = useMemo((): DisplayItem[] => {
    if (!spoolmanMode) return [];
    if (!groupSimilar) return sortedSpools.map((s) => ({ type: 'single' as const, spool: s }));

    const groups = new Map<string, InventorySpool[]>();

    for (const spool of sortedSpools) {
      // Only a spool loaded in a printer stays out of a group (2026-09-10 —
      // `weight_used > 0` used to exclude as well; a started spool on the
      // shelf now groups with its twins). Same rule as the server's
      // `_spool_group_single_id_expr`; the two modes must agree.
      if (assignmentMap[spool.id]) {
        // Will be added as singles in the walk below
      } else {
        const key = spoolGroupKey(spool);
        const arr = groups.get(key);
        if (arr) arr.push(spool);
        else groups.set(key, [spool]);
      }
    }

    const items: DisplayItem[] = [];
    const processedKeys = new Set<string>();

    // Build groups from the sorted members; supported header sorts apply below.
    for (const spool of sortedSpools) {
      if (assignmentMap[spool.id]) {
        items.push({ type: 'single', spool });
        continue;
      }
      const key = spoolGroupKey(spool);
      if (processedKeys.has(key)) continue;
      processedKeys.add(key);
      const members = groups.get(key)!;
      if (members.length === 1) {
        items.push({ type: 'single', spool: members[0] });
      } else {
        items.push({
          type: 'group',
          key,
          ids: members.map((m) => m.id),
          representative: members.reduce((first, spool) => spool.id < first.id ? spool : first),
          spools: members,
        });
      }
    }
    if (sortState && GROUP_SORT_COLUMNS.has(mapServerSortColumn(sortState.column))) {
      const headers = new Map<DisplayItem, InventorySpool>(items.map((item) => {
        if (item.type === 'single') return [item, item.spool] as const;
        const header = aggregateGroupSpool(item.spools!);
        const remaining = item.spools!.reduce((sum, s) => sum + Math.max(0, s.label_weight - s.weight_used), 0);
        return [item, { ...header, weight_used: header.label_weight - remaining }] as const;
      }));
      items.sort((a, b) => compareSpools(headers.get(a)!, headers.get(b)!));
    }
    return items;
  }, [spoolmanMode, sortedSpools, groupSimilar, assignmentMap, sortState, compareSpools]);

  // Server rows → DisplayItems. A `group_count === 1` row renders as a
  // single — exactly how the old client rendered singleton groups, which is
  // also how every used/assigned spool arrives (the ported eligibility rule
  // keeps them singletons, task 3). Multi-member group rows carry ids only;
  // members are fetched lazily on expansion.
  const serverDisplayItems = useMemo((): DisplayItem[] => {
    if (spoolmanMode) return [];
    if (groupSimilar) {
      return (groupPageQuery.data?.items ?? []).map((g): DisplayItem => {
        if (g.group_count === 1) return { type: 'single', spool: g.representative };
        return {
          type: 'group',
          key: serverGroupKey(g),
          ids: g.ids,
          representative: g.representative,
          remainingTotal: g.remaining_total,
          weightUsedTotal: g.weight_used_total,
          coreWeightTotal: g.core_weight_total,
          scaleWeightTotal: g.scale_weight_total,
        };
      });
    }
    return (flatPageQuery.data?.items ?? []).map((s): DisplayItem => ({ type: 'single', spool: s }));
  }, [spoolmanMode, groupSimilar, groupPageQuery.data, flatPageQuery.data]);

  // Pagination. Spoolman still slices client-side (pageSize -1 = "All");
  // in server mode the fetched rows ARE the page and `meta` carries the
  // arithmetic (PaginationBar off meta — the archives pattern).
  const showAll = pageSize === -1;
  const clientTotalRows = clientDisplayItems.length;
  const clientEffectivePageSize = showAll ? clientTotalRows || 1 : pageSize;
  const clientTotalPages = Math.max(1, Math.ceil(clientTotalRows / clientEffectivePageSize));
  const clientSafePageIndex = showAll ? 0 : Math.min(pageIndex, clientTotalPages - 1);
  const pagedItems = spoolmanMode
    ? showAll
      ? clientDisplayItems
      : clientDisplayItems.slice(
          clientSafePageIndex * clientEffectivePageSize,
          (clientSafePageIndex + 1) * clientEffectivePageSize,
        )
    : serverDisplayItems;
  // ⚠️ In grouped server mode `totalRows` counts GROUPS (meta.total counts
  // what the list pages over) — the flat spool total is deliberately not
  // fetched twice.
  // Under the History tab there is no spool-list meta, so its count reads the
  // already-fetched stats. Forecast deliberately has no list-scoped controls:
  // its rows are SKU forecasts (including recently archived history), not the
  // Active/Archived spool table the parent filter controls.
  const totalRows = spoolmanMode
    ? clientTotalRows
    : historyViewActive
      ? (serverStats?.active_spools ?? 0)
      : (serverMeta?.total ?? 0);
  const totalPages = spoolmanMode ? clientTotalPages : (serverMeta?.last_page ?? 1);
  const currentPage = spoolmanMode
    ? clientSafePageIndex + 1
    : showAll
      ? 1
      : Math.min(effectivePageIndex + 1, totalPages);
  // The skeleton should be the size of the table it stands in for, so a cold
  // load and a "Group similar" flip do not jump the page.
  const lastRowCount = useRef(10);
  useEffect(() => {
    if (pagedItems.length > 0) lastRowCount.current = pagedItems.length;
  }, [pagedItems.length]);
  const skeletonRows = Math.min(Math.max(lastRowCount.current, 5), pageSize === -1 ? 25 : pageSize);

  // Ids on screen right now — what the header checkbox ticks. Groups are
  // flattened, because a collapsed group still represents its members.
  const visibleSpoolIds = useMemo(
    () => pagedItems.flatMap((item) => (item.type === 'group' ? item.ids : [item.spool.id])),
    [pagedItems],
  );

  // Remember the filters. One effect rather than a write in each of the ~20
  // places a filter changes — including `clearAllFilters`, which is how a clear
  // becomes a cleared key without a second code path to keep in step.
  useEffect(() => {
    saveFilters({
      archiveFilter, usageFilter, materialFilter, brandFilter, colorFilter,
      categoryFilter, materialNumberFilter, spoolFilter, stockFilter, assignedFilter, search, viewMode,
    });
  }, [archiveFilter, usageFilter, materialFilter, brandFilter, colorFilter,
      categoryFilter, materialNumberFilter, spoolFilter, stockFilter, assignedFilter, search, viewMode]);

  // (The selection-clearing effect that lived here moved into the
  // render-phase `listResetSignature` block above — an effect landed one
  // render late, which is exactly the window the reset pattern closes.)

  // The FULL spool objects behind the current selection. Server mode
  // materializes them from the modal-gated full set — the selection can span
  // pages ("Select all N matching"), and filtering only the visible page would
  // silently shrink what the bulk-edit modal is handed.
  const selectedSpools = useMemo(
    () => (spoolmanMode ? filteredSpools : (fullSpoolSet ?? [])).filter((sp) => selectedIds.has(sp.id)),
    [spoolmanMode, filteredSpools, fullSpoolSet, selectedIds],
  );

  const toggleGroupSimilar = () => {
    const next = !groupSimilar;
    // Grouped server mode accepts only GROUP_SORT_COLUMNS (400s on
    // the rest) — turning Group ON with an incompatible sort active RESETS
    // it to the default order rather than letting the page fire a 400. The
    // header indicator follows, so the UI never claims a sort that is not
    // applied.
    if (next && serverMode && sortState && !GROUP_SORT_COLUMNS.has(mapServerSortColumn(sortState.column))) {
      setSortState(null);
      saveSortState(null);
    }
    setGroupSimilar(next);
    setExpandedGroups(new Set());
    resetPage();
    try { localStorage.setItem('bamdude-inventory-group', String(next)); } catch { /* ignore */ }
  };

  const toggleGroupExpand = (key: string) => {
    setExpandedGroups((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const handlePageSizeChange = (size: number) => {
    setPageSize(size);
    setPageIndex(0);
    // Every page mutation drops the selection in server mode (the bulk
    // invariant's page-clear rule — see the listResetSignature comment).
    if (serverMode) clearSelection();
    try { localStorage.setItem('bamdude-inventory-pageSize', String(size)); } catch { /* ignore */ }
  };

  // Initial-load gate for the list area. `placeholderData` keeps it false
  // across page/filter transitions, so only the very first fetch blanks the
  // list — same feel the archives list has.
  // ⚠️ The forecast branch never waits on the list feed — that feed is
  // DISABLED there (see forecastViewActive), and gating the panel's paint on
  // a query that will never resolve is how a whole tab renders as a spinner.
  const listLoading = forecastViewActive || historyViewActive
    ? false
    : forecastVerdictPending || historyVerdictPending
      // The stored view is the forecast and we do not yet know whether the
      // panel is allowed: neither surface can be painted honestly, and the
      // table's empty state is a claim ("no spools") we have not earned.
      ? true
      : spoolmanMode
        ? isLoading
        : groupSimilar
          ? groupPageQuery.isLoading
          : flatPageQuery.isLoading;

  // ⚠️ The farm summary has its own query and its own data — it must not wait
  // for a page of rows it does not depend on. It used to be gated on
  // `listLoading`, so the number an operator actually looks at first was held
  // hostage by the slower half of the page. In Spoolman mode the list IS the
  // stats, so there it keeps the single flag honestly.
  const statsLoading = spoolmanMode ? isLoading : serverStatsLoading;

  // A refetch behind `placeholderData` shows stale rows with no cue; on a big
  // farm that is a second or more of wrong numbers under a correct filter bar.
  const activeListQuery = groupSimilar ? groupPageQuery : flatPageQuery;
  const isRefetching = !spoolmanMode && activeListQuery.isFetching && !activeListQuery.isLoading;

  /**
   * "Select all N matching the filter" — the EXPLICIT cross-page action the
   * bulk invariant allows (CLAUDE.md): it materializes an id set from the
   * ids endpoint under the SAME filter params the list rides, so bulk
   * actions stay selection-scoped, never filter-scoped. 400 = the server's
   * 50k sanity cap.
   */
  const selectAllMatching = async () => {
    try {
      const { ids } = await api.getSpoolIds(filterParams);
      setSelectedIds(new Set(ids));
    } catch {
      showToast(t('inventory.bulk.selectAllFailed'), 'error');
    }
  };

  /**
   * The table and the cards used to carry two copies of this control, already
   * drifted apart (one had button tooltips, the other didn't) — now one shared
   * component, the same one the archives page uses. `pageIndex` is 0-based here
   * and the bar counts from 1, like the number it puts on screen; the two
   * conversions live here so nothing downstream has to remember which is which.
   */
  const paginationBar = (variant: 'card' | 'bare') => (
    <PaginationBar
      page={currentPage}
      totalPages={totalPages}
      perPage={pageSize}
      total={totalRows}
      items={
        serverMode && groupSimilar
          ? t('inventory.groupedRows')
          : totalRows !== 1
            ? t('inventory.spools')
            : t('inventory.spool')
      }
      variant={variant}
      onPageChange={(p) => {
        setPageIndex(p - 1);
        // A page change swaps out the rows under any selection made before
        // it — same page-clear rule as handlePageSizeChange above.
        if (serverMode) clearSelection();
      }}
      onPerPageChange={handlePageSizeChange}
    />
  );

  const clearAllFilters = () => {
    setArchiveFilter('active');
    setUsageFilter('all');
    setMaterialFilter('');
    setBrandFilter('');
    setColorFilter('');
    setCategoryFilter('');
    setMaterialNumberFilter('');
    setSpoolFilter('');
    setStorageLocationFilter('');
    setStockFilter('all');
    setAssignedFilter('all');
    setSearch('');
    resetPage();
  };

  return (
    <div className="p-4 space-y-4">
      {/* Header. ⚠️ Stacks below sm and the actions wrap: the buttons side by
          side are ~600px and nothing in that row can shrink, so on a phone the
          header pushed past the viewport and took the WHOLE PAGE with it —
          <main> is the scroll container, so everything inside it panned
          sideways. Identical at >=640px. Same pattern the Statistics, Settings
          and Archives headers use, and the filter bar further down this page. */}
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
            <h1 className="text-2xl font-bold text-white flex items-center gap-3"><Disc3 className="w-6 h-6 text-bambu-green" />{t('inventory.title')}</h1>
            <p className="text-sm text-bambu-gray">{t('inventory.noSpools').split('.')[0] ? '' : ''}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ListViewToggle value={displayedView} onChange={setViewMode} options={[
            { value: 'table', icon: TableProperties, label: t('inventory.table') },
            { value: 'cards', icon: LayoutGrid, label: t('inventory.cards') },
            ...(spoolmanModeReady ? [
              { value: 'history' as const, icon: History, label: t('inventory.usageHistoryTab') },
              { value: 'forecast' as const, icon: canViewForecast ? TrendingUp : Lock, label: t('forecast.title'), disabled: !canViewForecast, hint: t('forecast.noReadAccess') },
            ] : []),
          ]} />
          {/* Bulk edit — internal inventory only (not Spoolman mode). Opens a
              modal that lets the user pick which of the filtered spools to edit
              and which fields to change. */}
          {!forecastViewActive && !historyViewActive && !spoolmanMode && hasPermission('inventory:update') && (
            <Button
              variant="outline"
              size="sm"
              disabled={totalRows === 0}
              onClick={() => setShowBulkEdit(true)}
              data-hint={t('inventory.bulkEdit.title')}
            >
              <Layers className="w-4 h-4" />
              {t('inventory.bulkEdit.button')}
            </Button>
          )}
          {!forecastViewActive && !historyViewActive && <Button
            variant="outline"
            size="sm"
            disabled={spoolmanMode ? filteredSpools.length === 0 : totalRows === 0}
            // Pre-select every MATCHING spool so the user lands in "all
            // checked", then refines downward in the modal. Per-card icon
            // pre-selects only that spool — both flows share the same picker.
            // 'all' resolves at render: Spoolman from its client array, the
            // server mode from the label-set fetch (every page of the filter).
            onClick={() => setLabelPickerSpoolIds('all')}
            data-hint={
              (spoolmanMode ? filteredSpools.length === 0 : totalRows === 0)
                ? t('inventory.labels.noSpoolsTitle')
                : spoolmanMode
                  ? t('inventory.labels.bulkTitle', { count: filteredSpools.length })
                  : groupSimilar
                    ? // Grouped meta counts GROUPS — a spool count would need
                      // a second query for a tooltip; the plain label is honest.
                      t('inventory.labels.printLabels')
                    : t('inventory.labels.bulkTitle', { count: totalRows })
            }
          >
            <Printer className="w-4 h-4" />
            {t('inventory.labels.printLabels')}
          </Button>}
          {/* CSV import/export (#1576). Operates on BamDude's local inventory.
              In Spoolman mode the buttons stay visible (feature parity) but are
              disabled with a hint pointing at Spoolman's own CSV export, since
              Spoolman owns the data store in that mode. */}
          {!forecastViewActive && !historyViewActive && <>
            <Button variant="outline" size="sm" disabled={spoolmanMode} onClick={() => setCsvImportOpen(true)} data-hint={spoolmanCsvHint}>
              <Upload className="w-4 h-4" />
              {t('inventory.csv.importButton', 'Import CSV')}
            </Button>
            <Button variant="outline" size="sm" disabled={spoolmanMode} onClick={() => setCsvExportOpen(true)} data-hint={spoolmanCsvHint}>
              <Download className="w-4 h-4" />
              {t('inventory.csv.exportButton')}
            </Button>
          </>}
          {/* Spoolman's own interface, for people used to it: a link, in a new
              tab. Only in Spoolman mode with an address set. */}
          {spoolmanMode && spoolmanUrl && (
            <a
              href={spoolmanUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center justify-center font-medium rounded-lg transition-colors focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-offset-bambu-dark bg-bambu-dark-secondary border border-bambu-dark-tertiary text-bambu-gray hover:text-white hover:border-bambu-gray focus:ring-bambu-gray px-3 py-1.5 text-sm gap-1.5 min-h-[44px] md:min-h-0"
            >
              <ExternalLink className="w-4 h-4" />
              {t('inventory.openSpoolman')}
            </a>
          )}
          {kotushkinStatus?.connected && (
            <Button variant="outline" size="sm" onClick={() => setPricesOpen(true)} data-hint={t('kotushkin.prices.title')}>
              <Store className="w-4 h-4" />
              {t('kotushkin.prices.button')}
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={() => setLocationsModalOpen(true)}>
            <MapPin className="w-4 h-4" />
            {t('locations.manage')}
          </Button>
          <Button variant="primary" size="sm" onClick={() => setFormModal({ spool: null, mode: 'create' })}>
            <Plus className="w-4 h-4" />
            {t('inventory.addSpool')}
          </Button>
        </div>
      </div>

      {/* Stats Bar */}
      {statsLoading ? (
        <div data-testid="inventory-stats-skeleton" className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-5 gap-3">
          {[0, 1, 2, 3, 4].map((i) => (
            <div key={i} className="h-[88px] rounded-lg bg-bambu-dark-secondary border border-bambu-dark-tertiary animate-pulse" />
          ))}
        </div>
      ) : null}
      {stats && !statsLoading && (
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-5 gap-3">
          {/* Total Inventory */}
          <div className="bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg p-4">
            <div className="flex items-center gap-2 mb-1">
              <Package className="w-4 h-4 text-bambu-green" />
              <span className="text-xs text-bambu-gray font-medium uppercase tracking-wide">{t('inventory.totalInventory')}</span>
            </div>
            <div className="text-xl font-bold text-white">{formatWeight(stats.totalWeight, t, true)}</div>
            <div className="text-xs text-bambu-gray mt-1">{stats.totalSpools} {stats.totalSpools !== 1 ? t('inventory.spools') : t('inventory.spool')}</div>
          </div>

          {/* By Material */}
          <div className="bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg p-4">
            <div className="flex items-center gap-2 mb-1">
              <Layers className="w-4 h-4 text-green-600 dark:text-green-400" />
              <span className="text-xs text-bambu-gray font-medium uppercase tracking-wide">{t('inventory.byMaterial')}</span>
            </div>
            <div className="flex flex-wrap gap-1.5 mt-1">
              {topMaterials.map(([mat, data]) => (
                <span
                  key={mat}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium ${MATERIAL_COLORS[mat] || 'bg-bambu-dark-tertiary text-bambu-gray'}`}
                >
                  {mat} <span className="opacity-70">{formatWeight(data.weight, t, true)}</span>
                </span>
              ))}
            </div>
            {stats.totalSpools > 0 && (
              <button
                type="button"
                onClick={() => setShowStockByColor((open) => !open)}
                aria-expanded={showStockByColor}
                aria-controls="stock-by-color"
                className="text-xs text-bambu-green hover:underline mt-2"
              >
                {t('inventory.stockByColor.open')}
              </button>
            )}
          </div>

          {/* Total Consumed */}
          <div className="bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg p-4">
            <div className="flex items-center justify-between gap-2 mb-1">
              <div className="flex items-center gap-2">
                <TrendingDown className="w-4 h-4 text-blue-600 dark:text-blue-400" />
                <span className="text-xs text-bambu-gray font-medium uppercase tracking-wide">{t('inventory.totalConsumed')}</span>
              </div>
              {/* The gate reads the served COUNT, not a fetched id list — the
                  ids arrive only once the confirmation is armed (task 5). */}
              {stats.totalConsumed > 0 && stats.allRows > 0 && (
                <button
                  onClick={() => setConfirmAction({ type: 'reset-all-consumed-counters' })}
                  className="p-1 text-bambu-gray hover:text-red-600 dark:hover:text-red-400 rounded transition-colors"
                  data-hint={t('inventory.resetAllConsumedCountersTooltip')}
                  aria-label={t('inventory.resetAllConsumedCounters')}
                >
                  <Eraser className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
            <div className="text-xl font-bold text-white">{formatWeight(stats.totalConsumed, t, true)}</div>
            <div className="text-xs text-bambu-gray mt-1">{t('inventory.sinceTracking')}</div>
          </div>

          {/* In Printer */}
          <div className="bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg p-4">
            <div className="flex items-center gap-2 mb-1">
              <Printer className="w-4 h-4 text-purple-600 dark:text-purple-400" />
              <span className="text-xs text-bambu-gray font-medium uppercase tracking-wide">{t('inventory.inPrinter')}</span>
            </div>
            <div className="text-xl font-bold text-white">{inPrinterCount}</div>
            <div className="text-xs text-bambu-gray mt-1">{t('inventory.loadedInAms')}</div>
          </div>

          {/* Low Stock */}
          <div className="bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg p-4">
            <div className="flex items-center gap-2 mb-1">
              <AlertTriangle className="w-4 h-4 text-yellow-600 dark:text-yellow-400" />
              <span className="text-xs text-bambu-gray font-medium uppercase tracking-wide">{t('inventory.lowStock')}</span>
            </div>
            <div className={`text-xl font-bold ${stats.lowStock > 0 ? 'text-yellow-700 dark:text-yellow-400' : 'text-white'}`}>{stats.lowStock}</div>
            <div className="text-xs text-bambu-gray mt-1 flex items-center gap-2">
              {showThresholdInput ? (
                <form
                  onSubmit={e => {
                    e.preventDefault();
                    const val = parseFloat(thresholdInput);
                    if (!isNaN(val) && val >= 0.1 && val <= 99.9) {
                      updateThresholdMutation.mutate(val);
                    } else {
                      showToast(t('inventory.lowStockThresholdError'), 'error');
                    }
                  }}
                  className="flex items-center gap-2"
                >
                  <span className="text-xs text-bambu-gray">{'<'}</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    pattern="^\d{0,2}(\.\d?)?$"
                    maxLength={4}
                    value={thresholdInput}
                    onChange={e => {
                      // Only allow up to 2 digits before decimal and 1 after
                      const val = e.target.value.replace(/[^\d.]/g, '');
                      if (/^\d{0,2}(\.\d?)?$/.test(val)) {
                        setThresholdInput(val);
                      }
                    }}
                    className="px-1.5 py-1 rounded border border-bambu-dark-tertiary text-xs text-white bg-bambu-dark-secondary focus:outline-none focus:border-bambu-green w-14 text-center"
                    onWheel={e => e.currentTarget.blur()}
                    disabled={updateThresholdMutation.isPending}
                  />

                  <span className="text-xs text-bambu-gray">%</span>
                  <Button type="submit" size="sm" disabled={updateThresholdMutation.isPending}>{t('common.save')}</Button>
                  <Button type="button" size="sm" variant="ghost" onClick={() => setShowThresholdInput(false)} disabled={updateThresholdMutation.isPending}>{t('common.cancel')}</Button>
                </form>
              ) : (
                <>
                  <span className="text-bambu-gray">{'< '}{lowStockThreshold}%</span>
                  <button
                    className="p-1.5 text-bambu-gray hover:text-white rounded transition-colors"
                    aria-label={t('common.edit')} data-hint={t('common.edit')}
                    onClick={() => {
                      setThresholdInput(lowStockThreshold.toString());
                      setShowThresholdInput(true);
                    }}
                  >
                    <Edit2 className="w-4 h-4" />
                  </button>
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {stats && !statsLoading && showStockByColor && (
        <StockByColorPanel
          id="stock-by-color"
          rows={colorStock}
          failed={!spoolmanMode && !stockByColorQuery.data && stockByColorQuery.isError}
          onClose={() => setShowStockByColor(false)}
        />
      )}

      {/* Toolbar: list/history search + view toggle. Forecast owns its own
          SKU filters, so the spool-list search is hidden there. */}
      <div className={`flex flex-col sm:flex-row gap-3 items-start sm:items-center ${forecastViewActive ? 'justify-end' : 'justify-between'}`}>
        {/* One search box for the views it actually filters: the spool list
            and History. Forecast owns its server-side SKU filters instead. */}
        {!forecastViewActive && <div className="relative flex-1 max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray/50" />
          <input
            type="text"
            value={search}
            onChange={(e) => { setSearch(e.target.value); resetPage(); }}
            placeholder={historyViewActive ? t('inventory.usageView.searchPlaceholder') : t('inventory.search')}
            className="w-full pl-10 pr-8 py-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green"
          />
          {search && (
            <button
              onClick={() => { setSearch(''); resetPage(); }}
              className="absolute right-3 top-1/2 -translate-y-1/2 text-bambu-gray hover:text-white"
            >
              <X className="w-4 h-4" />
            </button>
          )}
        </div>}

        <div className="flex items-center gap-2">
          {/* Columns button (table view only) */}
          {displayedView === 'table' && (
            <button
              onClick={() => setShowColumnModal(true)}
              className="flex items-center gap-1.5 px-3 py-1.5 text-sm font-medium text-bambu-gray border border-bambu-dark-tertiary rounded-lg hover:bg-bambu-dark-tertiary transition-colors"
              data-hint={t('inventory.configureColumns')}
            >
              <Columns className="w-4 h-4" />
              <span className="hidden sm:inline">{t('inventory.columnsLabel')}</span>
            </button>
          )}
          {/* Group similar toggle. Hidden under History and Forecast: both
              views are not spool lists. */}
          {!historyViewActive && !forecastViewActive && (
          <button
            onClick={toggleGroupSimilar}
            className={`flex items-center gap-1.5 px-3 py-1.5 text-sm font-medium border rounded-lg transition-colors ${
              groupSimilar
                ? 'bg-bambu-green/20 text-bambu-green border-bambu-green/30'
                : 'text-bambu-gray border-bambu-dark-tertiary hover:bg-bambu-dark-tertiary'
            }`}
            data-hint={t('inventory.groupSimilar')}
          >
            <Group className="w-4 h-4" />
            <span className="hidden sm:inline">{t('inventory.groupSimilar')}</span>
          </button>
          )}
        </div>
      </div>

      {/* Filter chips are only for the spool list. History has consumption
          events; Forecast has SKU projections that intentionally retain recent
          archived history, so neither can honestly accept these filters. */}
      {!historyViewActive && !forecastViewActive && (
      <div className="flex flex-wrap items-center gap-2">
        {/* Active / Archived chips */}
        <div className="flex items-center rounded-lg border border-bambu-dark-tertiary overflow-hidden">
          <button
            onClick={() => { setArchiveFilter('active'); resetPage(); }}
            className={`flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium transition-colors ${
              archiveFilter === 'active'
                ? 'bg-bambu-green/20 text-bambu-green'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            <Package className="w-3.5 h-3.5" />
            {t('inventory.active')}
          </button>
          <button
            onClick={() => { setArchiveFilter('archived'); resetPage(); }}
            className={`flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium transition-colors ${
              archiveFilter === 'archived'
                ? 'bg-bambu-green/20 text-bambu-green'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            <Archive className="w-3.5 h-3.5" />
            {t('inventory.archived')}
          </button>
        </div>

        <div className="w-px h-5 bg-bambu-dark-tertiary" />

        {/* All / Used / New chips */}
        <div className="flex items-center rounded-lg border border-bambu-dark-tertiary overflow-hidden">
          <button
            onClick={() => { setUsageFilter('all'); resetPage(); }}
            className={`px-3 py-1.5 text-xs font-medium transition-colors ${
              usageFilter === 'all'
                ? 'bg-bambu-green/20 text-bambu-green'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            {t('inventory.all')}
          </button>
          <button
            onClick={() => { setUsageFilter('used'); resetPage(); }}
            className={`flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium transition-colors ${
              usageFilter === 'used'
                ? 'bg-bambu-green/20 text-bambu-green'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            <Clock className="w-3.5 h-3.5" />
            {t('inventory.used')}
          </button>
          <button
            onClick={() => { setUsageFilter('new'); resetPage(); }}
            className={`px-3 py-1.5 text-xs font-medium transition-colors ${
              usageFilter === 'new'
                ? 'bg-bambu-green/20 text-bambu-green'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            {t('inventory.new')}
          </button>
          <button
            onClick={() => { setUsageFilter('lowstock'); resetPage(); }}
            className={`flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium transition-colors ${
              usageFilter === 'lowstock'
                ? 'bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            <AlertTriangle className="w-3.5 h-3.5" />
            {t('inventory.lowStock')}
          </button>
        </div>

        {/* Stock filter chips */}
        <div className="flex items-center rounded-lg border border-bambu-dark-tertiary overflow-hidden">
          <button
            onClick={() => { setStockFilter('all'); resetPage(); }}
            className={`px-3 py-1.5 text-xs font-medium transition-colors ${
              stockFilter === 'all'
                ? 'bg-bambu-green/20 text-bambu-green'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            {t('inventory.all')}
          </button>
          <button
            onClick={() => { setStockFilter('stock'); resetPage(); }}
            className={`px-3 py-1.5 text-xs font-medium transition-colors ${
              stockFilter === 'stock'
                ? 'bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            {t('inventory.stock')}
          </button>
          <button
            onClick={() => { setStockFilter('configured'); resetPage(); }}
            className={`px-3 py-1.5 text-xs font-medium transition-colors ${
              stockFilter === 'configured'
                ? 'bg-bambu-green/20 text-bambu-green'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            {t('inventory.configured')}
          </button>
        </div>

        {/* Loaded in a printer, or on the shelf. Three states rather than a
            checkbox: "not assigned" is a question people ask as often as
            "assigned" — it is what is left to take — and a two-state tick
            cannot express it without meaning "all" in one of its positions. */}
        <div className="flex items-center rounded-lg border border-bambu-dark-tertiary overflow-hidden">
          <button
            onClick={() => { setAssignedFilter('all'); resetPage(); }}
            className={`px-3 py-1.5 text-xs font-medium transition-colors ${
              assignedFilter === 'all'
                ? 'bg-bambu-green/20 text-bambu-green'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            {t('inventory.all')}
          </button>
          <button
            onClick={() => { setAssignedFilter('assigned'); resetPage(); }}
            data-hint={t('inventory.inPrinterHint')}
            className={`px-3 py-1.5 text-xs font-medium transition-colors ${
              assignedFilter === 'assigned'
                ? 'bg-bambu-green/20 text-bambu-green'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            {t('inventory.inPrinter')}
          </button>
          <button
            onClick={() => { setAssignedFilter('unassigned'); resetPage(); }}
            data-hint={t('inventory.onShelfHint')}
            className={`px-3 py-1.5 text-xs font-medium transition-colors ${
              assignedFilter === 'unassigned'
                ? 'bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400'
                : 'text-bambu-gray hover:bg-bambu-dark-tertiary'
            }`}
          >
            {t('inventory.onShelf')}
          </button>
        </div>

        <div className="w-px h-5 bg-bambu-dark-tertiary" />

        {/* Material dropdown chip */}
        <Select aria-label={t('common.filterHint.material')} data-hint={t('common.filterHint.material')}
          value={materialFilter}
          onChange={(e) => { setMaterialFilter(e.target.value); resetPage(); }}
          tone="filter"
          active={!!materialFilter}
        >
          <option value="">{t('inventory.material')}</option>
          {withCurrentValue(uniqueMaterials, materialFilter).map((m) => (
            <option key={m} value={m}>{m}</option>
          ))}
        </Select>

        {/* Brand dropdown chip */}
        <Select aria-label={t('common.filterHint.brand')} data-hint={t('common.filterHint.brand')}
          value={brandFilter}
          onChange={(e) => { setBrandFilter(e.target.value); resetPage(); }}
          tone="filter"
          active={!!brandFilter}
        >
          <option value="">{t('inventory.brand')}</option>
          {withCurrentValue(uniqueBrands, brandFilter).map((b) => (
            <option key={b} value={b}>{b}</option>
          ))}
        </Select>

        {/* Colour dropdown chip — options from existing (non-archived) spools,
            by resolved colour name. Only render once at least one active spool
            has a resolvable colour (or a colour is already selected). */}
        {(uniqueColors.length > 0 || colorFilter) && (
          <Select aria-label={t('common.filterHint.colour')} data-hint={t('common.filterHint.colour')}
            value={colorFilter}
            onChange={(e) => { setColorFilter(e.target.value); resetPage(); }}
            tone="filter"
            active={!!colorFilter}
          >
            <option value="">{t('inventory.color')}</option>
            {withCurrentValue(uniqueColors, colorFilter).map((c) => (
              <option key={c} value={c}>{c}</option>
            ))}
          </Select>
        )}

        {/* Category dropdown chip (#729) — only render once at least one
            spool carries a category, otherwise it's noise. */}
        {(uniqueCategories.length > 0 || categoryFilter) && (
          <Select aria-label={t('common.filterHint.category')} data-hint={t('common.filterHint.category')}
            value={categoryFilter}
            onChange={(e) => { setCategoryFilter(e.target.value); resetPage(); }}
            tone="filter"
            active={!!categoryFilter}
          >
            <option value="">{t('inventory.category')}</option>
            {/* `__none__` is a real value with its own option below, so it must
                not be folded in as a literal alongside it. */}
            {withCurrentValue(uniqueCategories, categoryFilter === '__none__' ? '' : categoryFilter).map((c) => (
              <option key={c} value={c}>{c}</option>
            ))}
            {(hasUncategorized || categoryFilter === '__none__') && (
              <option value="__none__">{t('inventory.categoryNone')}</option>
            )}
          </Select>
        )}

        {/* Material number chip — only once a spool carries one. */}
        {(uniqueMaterialNumbers.length > 0 || materialNumberFilter) && (
          <Select
            value={materialNumberFilter}
            onChange={(e) => { setMaterialNumberFilter(e.target.value); resetPage(); }}
            tone="filter"
            active={!!materialNumberFilter}
            aria-label={t('inventory.materialNumber')} data-hint={t('inventory.materialNumber')}
          >
            <option value="">{t('inventory.materialNumber')}</option>
            {withCurrentValue(uniqueMaterialNumbers, materialNumberFilter === '__none__' ? '' : materialNumberFilter).map((n) => (
              <option key={n} value={n}>{n}</option>
            ))}
            <option value="__none__">{t('inventory.materialNumberNone')}</option>
          </Select>
        )}

        {/* Storage location dropdown chip (#1400) — only render once at
            least one spool carries a storage location, otherwise it's
            noise (matches the category chip pattern). */}
        {(storageLocations.length > 0 || storageLocationFilter) && (
          <Select aria-label={t('common.filterHint.storage')} data-hint={t('common.filterHint.storage')}
            value={storageLocationFilter}
            onChange={(e) => { setStorageLocationFilter(e.target.value); }}
            tone="filter"
            active={!!storageLocationFilter}
          >
            <option value="">{t('inventory.storageLocation')}</option>
            {storageLocations.map((loc) => (
              <option key={loc.id} value={String(loc.id)}>{loc.name}</option>
            ))}
            {hasUnsetStorageLocation && (
              <option value="__none__">{t('inventory.storageLocationNone')}</option>
            )}
          </Select>
        )}
        {storageLocationFilter && storageLocationFilter !== '__none__' &&
          Number.isFinite(Number(storageLocationFilter)) && (
          <span className="inline-flex items-center gap-2 text-sm text-bambu-gray">
            {t('locations.conditions')}
            <StorageLocationConditions locationId={Number(storageLocationFilter)} />
          </span>
        )}

        {/* Spool name dropdown chip */}
        {/* `|| spoolFilter` — a restored filter whose catalog entry is gone
            must still have a chip to clear it from. */}
        {(uniqueSpoolCatalogIds.length > 0 || spoolFilter) && (
          <Select aria-label={t('common.filterHint.spool')} data-hint={t('common.filterHint.spool')}
            value={spoolFilter}
            onChange={(e) => { setSpoolFilter(e.target.value); resetPage(); }}
            tone="filter"
            active={!!spoolFilter}
          >
            <option value="">{t('inventory.spoolName')}</option>
            {withCurrentId(uniqueSpoolCatalogIds, spoolFilter).map((id) => (
              <option key={id} value={id}>{catalogMap[id]?.name || `#${id}`}</option>
            ))}
          </Select>
        )}

        {/* Clear filters */}
        {hasActiveFilters && (
          <>
            <div className="w-px h-5 bg-bambu-dark-tertiary" />
            <button
              onClick={clearAllFilters}
              className="flex items-center gap-1 text-xs text-bambu-gray hover:text-bambu-green transition-colors"
            >
              <X className="w-3.5 h-3.5" />
              {t('inventory.clearFilters')}
            </button>
          </>
        )}

        {/* Results count. Grouped server mode counts GROUPS (meta.total is
            what the list pages over) — the flat spool total would be a
            second count query for one label. */}
        <span className="ml-auto text-xs text-bambu-gray flex items-center gap-1.5">
          {isRefetching && (
            <RefreshCw
              data-testid="inventory-refetching"
              className="w-3 h-3 animate-spin text-bambu-gray"
              aria-hidden
            />
          )}
          {spoolmanMode ? (
            <>
              {sortedSpools.length} {sortedSpools.length !== 1 ? t('inventory.spools') : t('inventory.spool')}
              {groupSimilar && clientTotalRows < sortedSpools.length && ` (${clientTotalRows} ${t('inventory.groupedRows')})`}
            </>
          ) : groupSimilar ? (
            <>
              {totalRows} {t('inventory.groupedRows')}
            </>
          ) : (
            <>
              {totalRows} {totalRows !== 1 ? t('inventory.spools') : t('inventory.spool')}
            </>
          )}
        </span>
      </div>
      )}

      {/* Content */}
      <div className={isRefetching ? 'opacity-60 transition-opacity' : 'transition-opacity'}>
      {listLoading ? (
        <SpoolTableSkeleton
          rows={skeletonRows}
          view={displayedView === 'cards' ? 'cards' : 'table'}
          columns={renderColumns.length}
        />
      ) : forecastViewActive ? (
        /* Forecast view (upstream #1184). Since the forecast-server-side
           rewrite (task 4) the panel renders SERVER-computed rows — it is
           mounted, and therefore fetching /inventory/forecast, only while
           this tab is open. The canViewForecast guard keeps a stale
           PERSISTED viewMode from mounting the panel where the tab itself
           is unreachable; it falls back to the table below instead. In
           Spoolman mode the same endpoints forecast the Spoolman spools
           (the server picks the inventory), and the panel's own spool
           lookups go to the Spoolman list. */
        <ForecastPanel spoolmanMode={spoolmanMode} />
      ) : historyViewActive ? (
        /* The farm-wide usage ledger. Server-driven end to end — page, order,
           filters, search and totals all decided by the active inventory's
           usage feed (the built-in one's, or the Spoolman spools' own). */
        <SpoolUsageHistoryPanel
          spoolmanMode={spoolmanMode}
          search={search}
          onClearSearch={() => { setSearch(''); resetPage(); }}
          onOpenSpool={openSpoolById}
        />
      ) : displayedView === 'cards' ? (
        /* Cards view */
        pagedItems.length > 0 ? (
          <>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
              {pagedItems.map((item) => {
                if (item.type === 'group') {
                  return (
                    <SpoolCardGroup
                      key={`group-${item.key}`}
                      item={item}
                      isExpanded={expandedGroups.has(item.key)}
                      onToggle={() => toggleGroupExpand(item.key)}
                      onEditSpool={(s) => void openSpoolEditor(s, 'edit')}
                      onCopySpool={(s) => void openSpoolEditor(s, 'copy')}
                      onPrintLabel={(id) => setLabelPickerSpoolIds([id])}
                      t={t}
                      dateFormat={dateFormat}
                    />
                  );
                }
                const spool = item.spool;
                const remaining = Math.max(0, spool.label_weight - spool.weight_used);
                const pct = spool.label_weight > 0 ? (remaining / spool.label_weight) * 100 : 0;
                const colorStyle = spool.rgba ? `#${spool.rgba.substring(0, 6)}` : '#808080';
                return (
                  <SpoolCard
                    key={spool.id}
                    spool={spool}
                    remaining={remaining}
                    pct={pct}
                    colorStyle={colorStyle}
                    onClick={() => void openSpoolEditor(spool, 'edit')}
                    onPrintLabel={() => setLabelPickerSpoolIds([spool.id])}
                    onCopy={() => void openSpoolEditor(spool, 'copy')}
                    t={t}
                    dateFormat={dateFormat}
                  />
                );
              })}
            </div>
            {/* Pagination for cards — bare, since a grid has no card of its
                own for a footer to sit in. */}
            {paginationBar('bare')}
          </>
        ) : (
          <EmptyFilterState
            hasFilters={hasActiveFilters}
            onAddSpool={() => setFormModal({ spool: null, mode: 'create' })}
            t={t}
          />
        )
      ) : (
        /* Table view */
        pagedItems.length > 0 ? (
          <>
          {/* Bulk-action toolbar (#1795). Appears only once something is
              selected, so it costs nothing until it is wanted. Sticky, because
              a selection made at the bottom of a long list must stay actionable
              without scrolling back up. */}
          {selectedIds.size > 0 && (
            <div className="sticky top-(--app-top) z-20 mb-2 flex flex-wrap items-center gap-2 rounded-lg border border-bambu-green/30 bg-bambu-dark-secondary/95 backdrop-blur-sm px-3 py-2">
              <span className="text-sm font-medium text-white">
                {t('inventory.bulk.selectedCount', { count: selectedIds.size })}
              </span>
              {/* Preserves the pre-#1795 behaviour — "act on everything the
                  filter shows" — as an explicit, visible action rather than an
                  implicit default. Server mode materializes the id set from
                  the ids endpoint under the same filter params; in grouped
                  mode the flat spool total isn't known up front (meta counts
                  groups), so the label goes uncounted rather than wrong. */}
              {(spoolmanMode
                ? selectedIds.size < filteredSpools.length
                : groupSimilar || selectedIds.size < (serverMeta?.total ?? 0)) && (
                <button
                  type="button"
                  onClick={() =>
                    spoolmanMode
                      ? setManySelected(filteredSpools.map((sp) => sp.id), true)
                      : void selectAllMatching()
                  }
                  className="px-2 py-1 text-xs rounded bg-bambu-dark text-bambu-gray hover:text-white transition-colors"
                >
                  {spoolmanMode
                    ? t('inventory.bulk.selectAllFiltered', { count: filteredSpools.length })
                    : groupSimilar
                      ? t('inventory.bulk.selectAllFilteredNoCount')
                      : t('inventory.bulk.selectAllFiltered', { count: serverMeta?.total ?? 0 })}
                </button>
              )}
              <div className="flex-1" />
              <button
                type="button"
                disabled={bulkPending}
                onClick={() => setShowBulkEdit(true)}
                className="px-3 py-1.5 text-xs font-medium rounded bg-bambu-green/20 text-bambu-green hover:bg-bambu-green/30 transition-colors disabled:opacity-50"
              >
                {t('common.edit')}
              </button>
              <button
                type="button"
                disabled={bulkPending}
                onClick={() => setLabelPickerSpoolIds([...selectedIds])}
                className="px-3 py-1.5 text-xs font-medium rounded bg-bambu-dark text-bambu-gray hover:text-white transition-colors disabled:opacity-50"
              >
                {t('inventory.labels.printSelected', { count: selectedIds.size })}
              </button>
              <button
                type="button"
                disabled={bulkPending}
                onClick={() => bulkResetConsumedCounterMutation.mutate([...selectedIds])}
                className="px-3 py-1.5 text-xs font-medium rounded bg-bambu-dark text-bambu-gray hover:text-white transition-colors disabled:opacity-50"
              >
                {t('inventory.resetConsumedCounter')}
              </button>
              {/* Archive vs Restore follows the tab you are on, mirroring the
                  per-row action — on the Archived tab the only sensible bulk
                  move is putting them back. */}
              {archiveFilter === 'archived' ? (
                <button
                  type="button"
                  disabled={bulkPending}
                  onClick={() => setConfirmBulk('restore')}
                  className="px-3 py-1.5 text-xs font-medium rounded bg-bambu-dark text-bambu-gray hover:text-white transition-colors disabled:opacity-50"
                >
                  {t('inventory.restore')}
                </button>
              ) : (
                <button
                  type="button"
                  disabled={bulkPending}
                  onClick={() => setConfirmBulk('archive')}
                  className="px-3 py-1.5 text-xs font-medium rounded bg-amber-500/15 text-amber-400 hover:bg-amber-500/25 transition-colors disabled:opacity-50"
                >
                  {t('inventory.archive')}
                </button>
              )}
              <button
                type="button"
                disabled={bulkPending}
                onClick={() => setConfirmBulk('delete')}
                className="px-3 py-1.5 text-xs font-medium rounded bg-red-500/15 text-red-400 hover:bg-red-500/25 transition-colors disabled:opacity-50"
              >
                {t('common.delete')}
              </button>
              <button
                type="button"
                onClick={clearSelection}
                className="px-2 py-1 text-xs rounded text-bambu-gray hover:text-white transition-colors"
              >
                {t('inventory.bulk.clear')}
              </button>
            </div>
          )}
          {usesSettingsOrder && (
            // No header carries an arrow under the settings order, so the
            // table says in words what it is sorted by.
            <p className="text-xs text-bambu-gray">
              {t('settings.spoolSortOrder.activeHint', {
                order: spoolSortLevels
                  .map((level) => `${t(`settings.spoolSortOrder.fields.${level.field}`)} ${level.direction === 'asc' ? '↑' : '↓'}`)
                  .join(', '),
              })}
            </p>
          )}
          <div className="bg-bambu-dark-secondary rounded-lg overflow-hidden border border-bambu-dark-tertiary">
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead>
                  <tr className="border-b border-bambu-dark-tertiary bg-bambu-dark-tertiary/30">
                    {/* Select-all-visible. Note this ticks the rows ON SCREEN;
                        "select every row matching the filter" is a separate,
                        explicit toolbar action so a paged-away row is never
                        deleted by a checkbox the user could not see. */}
                    <th className="py-3 pl-4 pr-0 w-8">
                      <input
                        type="checkbox"
                        checked={visibleSpoolIds.length > 0 && visibleSpoolIds.every((id) => selectedIds.has(id))}
                        ref={(el) => {
                          if (el) {
                            const picked = visibleSpoolIds.filter((id) => selectedIds.has(id)).length;
                            el.indeterminate = picked > 0 && picked < visibleSpoolIds.length;
                          }
                        }}
                        onChange={(e) => setManySelected(visibleSpoolIds, e.target.checked)}
                        aria-label={t('inventory.bulk.selectAllVisible')}
                        className="w-4 h-4 accent-bambu-green cursor-pointer"
                      />
                    </th>
                    {renderColumns.map((colId) => {
                      const sortable = isColumnSortable(colId);
                      // `&& sortable`: a PERSISTED sort outside grouped mode's
                      // key subset stays in state deliberately — serverSortBy
                      // already drops it from the request, and turning Group
                      // off restores the user's sort exactly; sanitizing it
                      // away on load would destroy that preference. The tint
                      // just must not claim a sort the list isn't applying
                      // (review round 2, finding 2).
                      const isActive = sortable && sortState?.column === colId;
                      return (
                        <th
                          key={colId}
                          className={`text-center py-3 px-4 text-xs font-medium uppercase tracking-wide select-none ${colId === 'remaining' ? 'min-w-[150px]' : ''} ${
                            sortable ? 'cursor-pointer hover:text-bambu-green transition-colors' : ''
                          } ${isActive ? 'text-bambu-green' : 'text-bambu-gray'}`}
                          onClick={sortable ? () => handleSort(colId) : undefined}
                        >
                          <span className="inline-flex items-center gap-1">
                            {getHeaderLabel(colId)}
                            {sortable && (
                              isActive
                                ? sortState.direction === 'asc'
                                  ? <ArrowUp className="w-3 h-3" />
                                  : <ArrowDown className="w-3 h-3" />
                                : <ArrowUpDown className="w-3 h-3 opacity-30" />
                            )}
                          </span>
                        </th>
                      );
                    })}
                    <th className="text-right py-3 px-4 text-xs font-medium text-bambu-gray uppercase tracking-wide">{t('common.actions')}</th>
                  </tr>
                </thead>
                <tbody>
                  {pagedItems.map((item) => {
                    if (item.type === 'group') {
                      return (
                        <SpoolTableGroupContainer
                          key={`group-${item.key}`}
                          item={item}
                          selectedIds={selectedIds}
                          onToggleSelected={toggleSelected}
                          onToggleGroupSelected={setManySelected}
                          isExpanded={expandedGroups.has(item.key)}
                          onToggle={() => toggleGroupExpand(item.key)}
                          onEdit={(s) => void openSpoolEditor(s, 'edit')}
                          onCopy={(s) => void openSpoolEditor(s, 'copy')}
                          onArchive={(id) => setConfirmAction({ type: 'archive', spoolId: id })}
                          onRestore={(id) => restoreMutation.mutate(id)}
                          onDelete={(id) => setConfirmAction({ type: 'delete', spoolId: id })}
                          onPrintLabel={(id) => setLabelPickerSpoolIds([id])}
                          onResetConsumedCounter={(id) => setConfirmAction({ type: 'reset-consumed-counter', spoolId: id })}
                          visibleColumns={renderColumns}
                          assignmentMap={assignmentMap}
                          catalogMap={catalogMap}
                          currencySymbol={currencySymbol}
                          dateFormat={dateFormat}
                          t={t}
                          spoolDisplayTemplate={spoolDisplayTemplate}
                          compareSpools={compareSpools}
                        />
                      );
                    }
                    const spool = item.spool;
                    const remaining = Math.max(0, spool.label_weight - spool.weight_used);
                    const pct = spool.label_weight > 0 ? (remaining / spool.label_weight) * 100 : 0;
                    return (
                      <SpoolTableRow
                        key={spool.id}
                        spool={spool}
                        remaining={remaining}
                        pct={pct}
                        isSelected={selectedIds.has(spool.id)}
                        onToggleSelected={() => toggleSelected(spool.id)}
                        onEdit={() => void openSpoolEditor(spool, 'edit')}
                        onCopy={() => void openSpoolEditor(spool, 'copy')}
                        onRestore={() => restoreMutation.mutate(spool.id)}
                        onArchive={() => setConfirmAction({ type: 'archive', spoolId: spool.id })}
                        onDelete={() => setConfirmAction({ type: 'delete', spoolId: spool.id })}
                        onPrintLabel={() => setLabelPickerSpoolIds([spool.id])}
                        onResetConsumedCounter={() => setConfirmAction({ type: 'reset-consumed-counter', spoolId: spool.id })}
                        visibleColumns={renderColumns}
                        assignmentMap={assignmentMap}
                        catalogMap={catalogMap}
                        currencySymbol={currencySymbol}
                        dateFormat={dateFormat}
                        t={t}
                        spoolDisplayTemplate={spoolDisplayTemplate}
                      />
                    );
                  })}
                </tbody>
              </table>
            </div>

            {paginationBar('card')}
          </div>
          </>
        ) : (
          <EmptyFilterState
            hasFilters={hasActiveFilters}
            onAddSpool={() => setFormModal({ spool: null, mode: 'create' })}
            t={t}
          />
        )
      )}
      </div>

      {/* Spool Form Modal */}
      {formModal !== null && (
        <SpoolFormModal
          isOpen={true}
          onClose={() => setFormModal(null)}
          spool={formModal.spool}
          mode={formModal.mode}
          labelKey={formModal.labelKey}
          currencySymbol={currencySymbol}
          spoolmanMode={spoolmanMode}
          spoolsQueryKey={spoolsQueryKey}
        />
      )}

      {/* CSV import modal (#1576) */}
      {csvExportOpen && (
        <TableExportModal
          title={t('inventory.csv.exportTitle')}
          hint={t('inventory.csv.exportHint')}
          onClose={() => setCsvExportOpen(false)}
          createLink={(options) => api.createSpoolExportLink(filterParams, options)}
        />
      )}

      {csvImportOpen && (
        <SpoolCsvImportModal
          onClose={() => setCsvImportOpen(false)}
          onImported={(created) => {
            setCsvImportOpen(false);
            refreshSpoolQueries();
            showToast(t('inventory.csv.importSuccess', '{{count}} spools imported', { count: created }), 'success');
          }}
        />
      )}

      {/* Confirm Modal (delete / archive / reset-consumed-counter / reset-all-consumed-counters) */}
      {/* Bulk confirmation (#1795). Deleting a selection is not undoable and
          the count can be large, so it never fires straight off the toolbar. */}
      {confirmBulk && (
        <ConfirmModal
          title={t(`inventory.bulk.action.${confirmBulk}`)}
          message={t(`inventory.bulk.confirm.${confirmBulk}`, { count: selectedIds.size })}
          confirmText={t(`inventory.bulk.action.${confirmBulk}`)}
          variant={confirmBulk === 'delete' ? 'danger' : 'warning'}
          onConfirm={() => {
            bulkActionMutation.mutate({ kind: confirmBulk, ids: [...selectedIds] });
            setConfirmBulk(null);
          }}
          onCancel={() => setConfirmBulk(null)}
        />
      )}

      {confirmAction && (
        <ConfirmModal
          title={
            confirmAction.type === 'delete' ? t('common.delete') :
            confirmAction.type === 'archive' ? t('inventory.archive') :
            confirmAction.type === 'reset-consumed-counter' ? t('inventory.resetConsumedCounter') :
            t('inventory.resetAllConsumedCounters')
          }
          message={
            confirmAction.type === 'delete' ? t('inventory.deleteConfirm') :
            confirmAction.type === 'archive' ? t('inventory.archiveConfirm') :
            confirmAction.type === 'reset-consumed-counter' ? t('inventory.resetConsumedCounterConfirm') :
            // The COUNT is served (`stats.allRows`); only the id list waits on
            // the fetch this dialog arms, and `isLoading` below holds the
            // confirm button until it lands (task 5).
            t('inventory.resetAllConsumedCountersConfirm', { count: stats?.allRows ?? resetableSpoolIds.length })
          }
          confirmText={
            confirmAction.type === 'delete' ? t('common.delete') :
            confirmAction.type === 'archive' ? t('inventory.archive') :
            t('inventory.resetConsumedCounter')
          }
          variant={confirmAction.type === 'archive' ? 'warning' : 'danger'}
          isLoading={resetAllIdsPending}
          onConfirm={() => {
            if (confirmAction.type === 'delete') {
              deleteMutation.mutate(confirmAction.spoolId);
            } else if (confirmAction.type === 'archive') {
              archiveMutation.mutate(confirmAction.spoolId);
            } else if (confirmAction.type === 'reset-consumed-counter') {
              resetConsumedCounterMutation.mutate(confirmAction.spoolId);
            } else {
              // The id fetch can have failed (the buttons are live again in
              // that state, deliberately — see `resetAllIdsPending`). Posting
              // an empty list would report "0 counters reset" as a success.
              if (resetableSpoolIds.length === 0) {
                showToast(t('inventory.bulk.failedGeneric'), 'error');
                setConfirmAction(null);
                return;
              }
              bulkResetConsumedCounterMutation.mutate(resetableSpoolIds);
            }
            setConfirmAction(null);
          }}
          onCancel={() => setConfirmAction(null)}
        />
      )}

      {/* Column Config Modal */}
      <ColumnConfigModal
        isOpen={showColumnModal}
        onClose={() => setShowColumnModal(false)}
        columns={columnConfig}
        defaultColumns={DEFAULT_COLUMNS}
        columnLabel={(id) => columnHeaders[id]?.(t) ?? id}
        onSave={handleColumnConfigSave}
      />

      {/* Label printing (B.1 #809). The picker routes to either the internal
          `/inventory/labels` or the `/spoolman/labels` endpoint based on the
          current inventory backend — the unified UI exposes both. */}
      {/* The candidate pool is the current FILTERED set in both modes —
          Spoolman's client array, or the label-set fetch (server mode waits
          for it before opening, so the picker never flashes empty and then
          fills). 'all' pre-checks the whole pool. */}
      <LabelTemplatePickerModal
        isOpen={labelPickerSpoolIds !== null && (spoolmanMode || labelSetQuery.data !== undefined)}
        onClose={() => setLabelPickerSpoolIds(null)}
        availableSpools={spoolmanMode ? filteredSpools : (labelSetQuery.data ?? [])}
        initialSelectedIds={
          labelPickerSpoolIds === 'all'
            ? (spoolmanMode ? filteredSpools : (labelSetQuery.data ?? [])).map((s) => s.id)
            : (labelPickerSpoolIds ?? [])
        }
        spoolmanMode={spoolmanMode}
        spoolDisplayTemplate={spoolDisplayTemplate}
      />
      {/* Server mode waits for the full set before opening — the same rule the
          label picker above follows. Without it the modal would mount with an
          empty selection and an empty suggestion pool and then fill, and a
          fast Save would write over nothing (task 5). */}
      {showBulkEdit && (spoolmanMode || fullSpoolSetQuery.data !== undefined) && (
        <BulkEditSpoolsModal
          isOpen
          spools={selectedSpools}
          allSpools={fullSpoolSet || []}
          catalogEntries={catalogEntries || []}
          spoolDisplayTemplate={spoolDisplayTemplate}
          onClose={() => setShowBulkEdit(false)}
          onSaved={() => refreshSpoolQueries()}
        />
      )}

      <LocationsModal
        open={locationsModalOpen}
        canScanSpools={spoolmanModeReady && !spoolmanMode && hasPermission('inventory:read') && hasPermission('inventory:update')}
        onClose={() => setLocationsModalOpen(false)}
        onPickLocation={(id) => setStorageLocationFilter(String(id))}
      />
      {pricesOpen && <KotushkinPricesModal onClose={() => setPricesOpen(false)} />}
    </div>
  );
}

/* Spool card for cards view */
function SpoolCard({
  spool, remaining, pct, colorStyle, onClick, onPrintLabel, onCopy, t, dateFormat,
}: {
  spool: InventorySpool;
  remaining: number;
  pct: number;
  colorStyle: string;
  onClick: () => void;
  onPrintLabel?: () => void;
  onCopy?: () => void;
  t: (key: string, opts?: Record<string, unknown>) => string;
  dateFormat: DateFormat;
}) {
  return (
    <div
      className={`bg-bambu-dark-secondary rounded-lg overflow-hidden border border-bambu-dark-tertiary hover:border-bambu-green transition-colors cursor-pointer ${spool.archived_at ? 'opacity-50' : ''}`}
      onClick={onClick}
    >
      <div className="h-14 flex items-center justify-center" style={{ backgroundColor: colorStyle }}>
        <span className="bg-white/90 text-gray-800 px-3 py-0.5 rounded-full text-sm font-medium">
          {resolveSpoolColorName(spool.color_name, spool.rgba, spool.color_name_is_synthesized) || '–'}
        </span>
      </div>
      <div className="p-4 space-y-3">
        <div className="flex items-start justify-between gap-2">
          <div>
            <h3 className="font-semibold text-white">
              {spool.material}{spool.subtype ? ` ${spool.subtype}` : ''}
            </h3>
            <p className="text-sm text-bambu-gray">{spool.brand || '–'}</p>
          </div>
          <div className="flex items-center gap-1">
            {onCopy && (
              <button
                onClick={(e) => { e.stopPropagation(); onCopy(); }}
                className="p-1 text-bambu-gray hover:text-bambu-green rounded transition-colors"
                data-hint={t('inventory.copySpool')}
                aria-label={t('inventory.copySpool')}
              >
                <Copy className="w-4 h-4" />
              </button>
            )}
            {onPrintLabel && (
              <button
                onClick={(e) => { e.stopPropagation(); onPrintLabel(); }}
                className="p-1 text-bambu-gray hover:text-white rounded transition-colors"
                data-hint={t('inventory.labels.printOne')}
                aria-label={t('inventory.labels.printOne')}
              >
                <Printer className="w-4 h-4" />
              </button>
            )}
            <span className="text-xs font-mono text-bambu-gray bg-bambu-dark-tertiary px-2 py-1 rounded">
              #{spool.id}
            </span>
          </div>
        </div>
        <div>
          <div className="flex justify-between text-xs text-bambu-gray mb-1">
            <span>{t('inventory.remaining')}</span>
            <span>{Math.round(pct)}%</span>
          </div>
          <div className="flex items-center gap-2">
            <div className="flex-1 h-2 bg-bambu-dark-tertiary rounded-full overflow-hidden">
              <div
                className={`h-full rounded-full ${pct > 50 ? 'bg-bambu-green' : pct > 20 ? 'bg-yellow-500' : 'bg-red-500'}`}
                style={{ width: `${Math.min(pct, 100)}%` }}
              />
            </div>
            <span className="text-xs text-bambu-gray min-w-[40px] text-right">
              {formatWeight(remaining, t)}
            </span>
          </div>
        </div>
        <div className="grid grid-cols-2 gap-2 text-xs">
          {spool.last_dried_at && (
            <div className="col-span-2">
              <span className="text-bambu-gray/60">{t('inventory.lastDried')}: </span>
              <span className="text-bambu-gray">
                {[formatInventoryDate(spool.last_dried_at, dateFormat), formatLastDriedDetails(spool, t)].filter(Boolean).join(' · ')}
              </span>
            </div>
          )}
          <div>
            <span className="text-bambu-gray/60">{t('inventory.labelWeight')}: </span>
            <span className="text-bambu-gray">{formatWeight(spool.label_weight, t)}</span>
          </div>
          <div>
            <span className="text-bambu-gray/60">{t('inventory.weightUsed')}: </span>
            <span className="text-bambu-gray">
              {spool.weight_used > 0 ? formatWeight(spool.weight_used, t) : '–'}
            </span>
          </div>
        </div>
        {spool.k_profiles && spool.k_profiles.length > 0 && (
          <div className="pt-2 border-t border-bambu-dark-tertiary space-y-1">
            <div className="text-[10px] uppercase tracking-wide text-bambu-gray/60">
              {t('inventory.kprofile.title')}
            </div>
            <div className="flex flex-wrap gap-1">
              {spool.k_profiles.map((kp) => {
                const flow = (kp.nozzle_type || '').toUpperCase().startsWith('HIGH') ? 'HF' : 'S';
                const k = Math.trunc((kp.k_value ?? 0) * 1000) / 1000;
                return (
                  <span
                    key={kp.id}
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[11px] bg-bambu-green/15 text-bambu-green"
                    data-hint={kp.name || undefined}
                  >
                    {kp.auto_linked && (
                      <Sparkles className="w-3 h-3 opacity-80" aria-label={t('inventory.kprofile.autoTooltip')} />
                    )}
                    <span className="max-w-[90px] truncate">{kp.name || `#${kp.id}`}</span>
                    <span className="opacity-70">· {kp.nozzle_diameter} {flow} · K{k.toFixed(3)}</span>
                  </span>
                );
              })}
            </div>
          </div>
        )}
        {spool.note && (
          <div
            className="text-xs text-bambu-gray/60 pt-2 border-t border-bambu-dark-tertiary truncate"
            data-hint={spool.note}
          >
            {spool.note}
          </div>
        )}
        {spool.location_id != null && <div className="flex flex-wrap items-center gap-2 text-xs text-bambu-gray">
          <MapPin className="w-3 h-3" />{spool.storage_location}
          <StorageLocationConditions locationId={spool.location_id} />
        </div>}
      </div>
    </div>
  );
}

/**
 * A group's member spools. Spoolman-mode groups pass them inline
 * (`preloaded`); server-mode groups (task 4) carry ids only and fetch the
 * members on FIRST expansion — full detail shapes, so expanded rows/cards
 * render everything (k_profiles chips included) exactly as before. A group
 * is a purchase bundle (tens at most, bounded by the row's own id list) and
 * the fetch fires only on the expand click — never per rendered row.
 */
function useGroupMembers(
  ids: number[],
  preloaded: InventorySpool[] | undefined,
  isExpanded: boolean,
): InventorySpool[] | undefined {
  const { data } = useQuery({
    queryKey: ['inventory-spools', 'group-members', ids.join('-')],
    queryFn: () => Promise.all(ids.map((id) => api.getSpool(id))),
    enabled: isExpanded && !preloaded,
  });
  return preloaded ?? data;
}

/**
 * Grouped card (cards view). Owns the lazy member fetch — see
 * useGroupMembers. The collapsed header renders off the representative
 * (identity fields are the group key, shared by construction).
 */
function SpoolCardGroup({
  item, isExpanded, onToggle, onEditSpool, onCopySpool, onPrintLabel, t, dateFormat,
}: {
  item: Extract<DisplayItem, { type: 'group' }>;
  isExpanded: boolean;
  onToggle: () => void;
  onEditSpool: (spool: InventorySpool) => void;
  onCopySpool: (spool: InventorySpool) => void;
  onPrintLabel: (id: number) => void;
  t: TFn;
  dateFormat: DateFormat;
}) {
  const members = useGroupMembers(item.ids, item.spools, isExpanded);
  const rep = item.representative;
  // Total remaining filament across the group (#1368) — the headline number
  // for the collapsed card. Inline members (Spoolman) sum exactly; a server
  // group carries the server's exact sum, because its members may be started
  // (only a spool loaded in a printer stays out of a group) and the
  // representative's remaining says nothing about the others'. The
  // multiplication is only the fallback for a row without the sum.
  const groupRemaining = item.spools
    ? item.spools.reduce((sum, s) => sum + Math.max(0, s.label_weight - s.weight_used), 0)
    : (item.remainingTotal ?? item.ids.length * Math.max(0, rep.label_weight - rep.weight_used));
  const colorStyle = rep.rgba ? `#${rep.rgba.substring(0, 6)}` : '#808080';
  return (
    <div className="col-span-full">
      {/* Group header card */}
      <div
        className="bg-bambu-dark-secondary rounded-lg overflow-hidden border border-bambu-green/30 hover:border-bambu-green transition-colors cursor-pointer"
        onClick={onToggle}
      >
        <div className="h-10 flex items-center px-4 gap-3" style={{ backgroundColor: colorStyle }}>
          <span className="bg-white/90 text-gray-800 px-3 py-0.5 rounded-full text-sm font-medium">
            {resolveSpoolColorName(rep.color_name, rep.rgba, rep.color_name_is_synthesized) || '–'}
          </span>
        </div>
        <div className="px-4 py-3 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <ChevronDown className={`w-4 h-4 text-bambu-gray transition-transform ${isExpanded ? '' : '-rotate-90'}`} />
            <div>
              <h3 className="font-semibold text-white">{rep.material}{rep.subtype ? ` ${rep.subtype}` : ''}</h3>
              <p className="text-sm text-bambu-gray">{rep.brand || '–'}</p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <span className="text-sm text-bambu-gray" data-hint={t('inventory.remaining')}>
              {formatWeight(groupRemaining, t)}
            </span>
            <span className="text-xs font-medium bg-bambu-green/20 text-bambu-green px-2 py-0.5 rounded-full">
              {t('inventory.groupedSpools', { count: item.ids.length })}
            </span>
          </div>
        </div>
      </div>
      {/* Expanded individual spools — fetched on demand in server mode */}
      {isExpanded &&
        (members ? (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4 mt-2 ml-4">
            {members.map((spool) => {
              const remaining = Math.max(0, spool.label_weight - spool.weight_used);
              const pct = spool.label_weight > 0 ? (remaining / spool.label_weight) * 100 : 0;
              const spoolColor = spool.rgba ? `#${spool.rgba.substring(0, 6)}` : '#808080';
              return (
                <SpoolCard
                  key={spool.id}
                  spool={spool}
                  remaining={remaining}
                  pct={pct}
                  colorStyle={spoolColor}
                  onClick={() => onEditSpool(spool)}
                  onPrintLabel={() => onPrintLabel(spool.id)}
                  onCopy={() => onCopySpool(spool)}
                  t={t}
                  dateFormat={dateFormat}
                />
              );
            })}
          </div>
        ) : (
          <div className="mt-2 ml-4 text-sm text-bambu-gray">{t('common.loading')}</div>
        ))}
    </div>
  );
}

/* Single spool row for table view */
function SpoolTableRow({
  spool, remaining, pct, onEdit, onCopy, onRestore, onArchive, onDelete, onPrintLabel, onResetConsumedCounter,
  visibleColumns, assignmentMap, catalogMap, currencySymbol, dateFormat, t, onSyncWeight,
  spoolDisplayTemplate, isSelected, onToggleSelected,
}: {
  spool: InventorySpool;
  /** Bulk selection (#1795). Omitted in contexts with no selection column. */
  isSelected?: boolean;
  onToggleSelected?: () => void;
  remaining: number;
  pct: number;
  onEdit: () => void;
  onCopy?: () => void;
  onRestore: () => void;
  onArchive: () => void;
  onDelete: () => void;
  onPrintLabel?: () => void;
  onResetConsumedCounter?: () => void;
  visibleColumns: string[];
  assignmentMap: Record<number, LocationDisplay>;
  catalogMap: Record<number, SpoolCatalogEntry>;
  currencySymbol: string;
  dateFormat: DateFormat;
  t: TFn;
  onSyncWeight?: (spool: InventorySpool) => void;
  spoolDisplayTemplate: string;
}) {
  return (
    <tr
      className={`border-b border-bambu-dark-tertiary/50 hover:bg-bambu-dark-tertiary/30 transition-colors cursor-pointer ${
        spool.archived_at ? 'opacity-50' : ''
      }`}
      onClick={onEdit}
    >
      {/* Selection checkbox (#1795). stopPropagation because the whole row
          opens the editor on click — ticking a box must not do that too. */}
      {onToggleSelected && (
        <td className="py-3 pl-4 pr-0 w-8" onClick={(e) => e.stopPropagation()}>
          <input
            type="checkbox"
            checked={!!isSelected}
            onChange={() => onToggleSelected()}
            aria-label={t('inventory.bulk.selectRow')}
            className="w-4 h-4 accent-bambu-green cursor-pointer"
          />
        </td>
      )}
      {visibleColumns.map((colId) => (
        <td key={colId} className="py-3 px-4">
          {columnCells[colId]?.({ spool, remaining, pct, assignmentMap, catalogMap, currencySymbol, dateFormat, t, onSyncWeight, spoolDisplayTemplate })}
        </td>
      ))}
      <td className="py-3 px-4">
        <div className="flex items-center justify-end gap-1" onClick={(e) => e.stopPropagation()}>
          <button onClick={onEdit} className="p-1.5 text-bambu-gray hover:text-white rounded transition-colors" aria-label={t('common.edit')} data-hint={t('common.edit')}>
            <Edit2 className="w-4 h-4" />
          </button>
          {onCopy && (
            <button onClick={onCopy} className="p-1.5 text-bambu-gray hover:text-bambu-green rounded transition-colors" aria-label={t('inventory.copySpool')} data-hint={t('inventory.copySpool')}>
              <Copy className="w-4 h-4" />
            </button>
          )}
          {onPrintLabel && (
            <button onClick={onPrintLabel} className="p-1.5 text-bambu-gray hover:text-white rounded transition-colors" aria-label={t('inventory.labels.printOne')} data-hint={t('inventory.labels.printOne')}>
              <Printer className="w-4 h-4" />
            </button>
          )}
          {/* Eraser also renders on archived spools (#1390 follow-up):
              archived consumed weight now counts in "Total Consumed", so
              the user needs a way to zero an archived spool's tracking
              counter individually without having to un-archive it first. */}
          {onResetConsumedCounter && spool.weight_used > (spool.weight_used_baseline ?? 0) && (
            <button onClick={onResetConsumedCounter} className="p-1.5 text-bambu-gray hover:text-orange-600 dark:hover:text-orange-400 rounded transition-colors" aria-label={t('inventory.resetConsumedCounterTooltip')} data-hint={t('inventory.resetConsumedCounterTooltip')}>
              <Eraser className="w-4 h-4" />
            </button>
          )}
          {spool.archived_at ? (
            <button onClick={onRestore} className="p-1.5 text-bambu-gray hover:text-bambu-green rounded transition-colors" aria-label={t('inventory.restore')} data-hint={t('inventory.restore')}>
              <RotateCcw className="w-4 h-4" />
            </button>
          ) : (
            <button onClick={onArchive} className="p-1.5 text-bambu-gray hover:text-yellow-600 dark:hover:text-yellow-400 rounded transition-colors" aria-label={t('inventory.archive')} data-hint={t('inventory.archive')}>
              <Archive className="w-4 h-4" />
            </button>
          )}
          <button onClick={onDelete} className="p-1.5 text-bambu-gray hover:text-red-600 dark:hover:text-red-400 rounded transition-colors" aria-label={t('common.delete')} data-hint={t('common.delete')}>
            <Trash2 className="w-4 h-4" />
          </button>
        </div>
      </td>
    </tr>
  );
}

/**
 * Table-view group row wrapper — owns the lazy member fetch and the header
 * aggregate. Inline members (Spoolman) aggregate exactly (#1368); server
 * groups synthesize label weight as count × representative and take used
 * weight and remaining from server totals. Only assigned spools stay single.
 * Core weight approximates by the representative's (not part of the key — divergence
 * inside a purchase bundle is rare and only cosmetic in the header sums).
 */
function SpoolTableGroupContainer({
  item, isExpanded, onToggle, selectedIds, onToggleSelected, onToggleGroupSelected,
  onEdit, onCopy, onArchive, onRestore, onDelete, onPrintLabel, onResetConsumedCounter,
  visibleColumns, assignmentMap, catalogMap, currencySymbol, dateFormat, t, spoolDisplayTemplate, compareSpools,
}: {
  item: Extract<DisplayItem, { type: 'group' }>;
  isExpanded: boolean;
  onToggle: () => void;
  selectedIds?: Set<number>;
  onToggleSelected?: (id: number) => void;
  onToggleGroupSelected?: (ids: number[], selected: boolean) => void;
  onEdit: (spool: InventorySpool) => void;
  onCopy?: (spool: InventorySpool) => void;
  onArchive: (id: number) => void;
  onRestore: (id: number) => void;
  onDelete: (id: number) => void;
  onPrintLabel?: (spoolId: number) => void;
  onResetConsumedCounter?: (id: number) => void;
  visibleColumns: string[];
  assignmentMap: Record<number, LocationDisplay>;
  catalogMap: Record<number, SpoolCatalogEntry>;
  currencySymbol: string;
  dateFormat: DateFormat;
  t: TFn;
  spoolDisplayTemplate: string;
  compareSpools: (a: InventorySpool, b: InventorySpool) => number;
}) {
  const members = useGroupMembers(item.ids, item.spools, isExpanded);
  const sortedMembers = useMemo(() => members ? [...members].sort(compareSpools) : undefined, [members, compareSpools]);
  // Label weight is a group key. The other weights are sums over the same
  // members, and the scale total is available only with complete readings.
  const headerSpool = item.spools
    ? aggregateGroupSpool(item.spools)
    : {
        ...item.representative,
        label_weight: item.representative.label_weight * item.ids.length,
        weight_used: item.weightUsedTotal ?? item.representative.weight_used * item.ids.length,
        core_weight: item.coreWeightTotal ?? item.representative.core_weight * item.ids.length,
        last_scale_weight: item.scaleWeightTotal ?? null,
        last_weighed_at: null,
      };
  const remaining = item.spools
    ? item.spools.reduce((sum, s) => sum + Math.max(0, s.label_weight - s.weight_used), 0)
    : (item.remainingTotal ?? Math.max(0, headerSpool.label_weight - headerSpool.weight_used));
  const pct = headerSpool.label_weight > 0 ? (remaining / headerSpool.label_weight) * 100 : 0;
  return (
    <SpoolTableGroup
      memberIds={item.ids}
      spools={sortedMembers}
      headerSpool={headerSpool}
      remaining={remaining}
      pct={pct}
      isExpanded={isExpanded}
      onToggle={onToggle}
      selectedIds={selectedIds}
      onToggleSelected={onToggleSelected}
      onToggleGroupSelected={onToggleGroupSelected}
      onEdit={onEdit}
      onCopy={onCopy}
      onArchive={onArchive}
      onRestore={onRestore}
      onDelete={onDelete}
      onPrintLabel={onPrintLabel}
      onResetConsumedCounter={onResetConsumedCounter}
      visibleColumns={visibleColumns}
      assignmentMap={assignmentMap}
      catalogMap={catalogMap}
      currencySymbol={currencySymbol}
      dateFormat={dateFormat}
      t={t}
      spoolDisplayTemplate={spoolDisplayTemplate}
    />
  );
}

/* Grouped spool rows for table view */
function SpoolTableGroup({
  spools, memberIds, headerSpool, remaining, pct, isExpanded, onToggle,
  onEdit, onCopy, onArchive, onRestore, onDelete, onPrintLabel, onResetConsumedCounter,
  visibleColumns, assignmentMap, catalogMap, currencySymbol, dateFormat, t, onSyncWeight,
  spoolDisplayTemplate, selectedIds, onToggleSelected, onToggleGroupSelected,
}: {
  /** Member spool objects — undefined while a server-mode group is still
   *  fetching them for expansion (the header renders without them). */
  spools?: InventorySpool[];
  /** The complete member id list — always known, drives the checkbox and
   *  the counts whether or not the objects have arrived. */
  memberIds: number[];
  /** Bulk selection (#1795). The group header ticks every member at once. */
  selectedIds?: Set<number>;
  onToggleSelected?: (id: number) => void;
  onToggleGroupSelected?: (ids: number[], selected: boolean) => void;
  // Aggregate of all members (summed quantities, shared identity) — rendered
  // in the collapsed header row so it shows group totals (#1368).
  headerSpool: InventorySpool;
  remaining: number;
  pct: number;
  isExpanded: boolean;
  onToggle: () => void;
  onEdit: (spool: InventorySpool) => void;
  onCopy?: (spool: InventorySpool) => void;
  onArchive: (id: number) => void;
  /** An archived member's Restore. It did nothing inside an expanded group (upstream 23d04c864). */
  onRestore: (id: number) => void;
  onDelete: (id: number) => void;
  onPrintLabel?: (spoolId: number) => void;
  onResetConsumedCounter?: (id: number) => void;
  visibleColumns: string[];
  assignmentMap: Record<number, LocationDisplay>;
  catalogMap: Record<number, SpoolCatalogEntry>;
  currencySymbol: string;
  dateFormat: DateFormat;
  t: TFn;
  onSyncWeight?: (spool: InventorySpool) => void;
  spoolDisplayTemplate: string;
}) {
  return (
    <>
      {/* Group header row */}
      <tr
        className="border-b border-bambu-dark-tertiary/50 hover:bg-bambu-dark-tertiary/30 transition-colors cursor-pointer bg-bambu-green/5"
        onClick={onToggle}
      >
        {/* Group checkbox — ticks or clears every member in one go. Indeterminate
            when only some are selected, so a partial group is visible at a glance. */}
        {onToggleGroupSelected && (
          <td className="py-3 pl-4 pr-0 w-8" onClick={(e) => e.stopPropagation()}>
            <input
              type="checkbox"
              checked={memberIds.every((id) => selectedIds?.has(id))}
              ref={(el) => {
                if (el) {
                  const picked = memberIds.filter((id) => selectedIds?.has(id)).length;
                  el.indeterminate = picked > 0 && picked < memberIds.length;
                }
              }}
              onChange={(e) => onToggleGroupSelected(memberIds, e.target.checked)}
              aria-label={t('inventory.bulk.selectGroup')}
              className="w-4 h-4 accent-bambu-green cursor-pointer"
            />
          </td>
        )}
        {visibleColumns.map((colId, idx) => (
          <td key={colId} className="py-3 px-4">
            {idx === 0 ? (
              <div className="flex items-center gap-2">
                <ChevronDown className={`w-4 h-4 text-bambu-gray transition-transform ${isExpanded ? '' : '-rotate-90'}`} />
                {columnCells[colId]?.({ spool: headerSpool, isGroup: true, remaining, pct, assignmentMap, catalogMap, currencySymbol, dateFormat, t, spoolDisplayTemplate })}
              </div>
            ) : colId === 'id' ? (
              <span className="text-xs font-medium bg-bambu-green/20 text-bambu-green px-2 py-0.5 rounded-full">
                {t('inventory.groupedSpools', { count: memberIds.length })}
              </span>
            ) : (
              columnCells[colId]?.({ spool: headerSpool, isGroup: true, remaining, pct, assignmentMap, catalogMap, currencySymbol, dateFormat, t, spoolDisplayTemplate })
            )}
          </td>
        ))}
        {/* ⚠️ Capped, and never wrapping. This printed every member id, so a
            group of 44 spools rendered 44 ids down a narrow column and stretched
            its own row to the height of the viewport — the grouped view fell
            apart exactly where grouping was most useful. The row is a summary:
            a handful of ids place the group, the count says how many more, and
            the chevron already expands to the real list. Full list on hover. */}
        <td className="py-3 px-4">
          <span
            className="text-xs text-bambu-gray whitespace-nowrap"
            data-hint={memberIds.map((id) => `#${id}`).join(', ')}
          >
            {memberIds.slice(0, GROUP_ID_PREVIEW).map((id) => `#${id}`).join(', ')}
            {memberIds.length > GROUP_ID_PREVIEW && ` +${memberIds.length - GROUP_ID_PREVIEW}`}
          </span>
        </td>
      </tr>
      {/* Expanded individual rows — a server-mode group shows a loading row
          until its members arrive (the fetch fires on the expand click). */}
      {isExpanded && !spools && (
        <tr className="border-b border-bambu-dark-tertiary/50">
          <td
            colSpan={visibleColumns.length + (onToggleGroupSelected ? 2 : 1)}
            className="py-3 px-4 text-sm text-bambu-gray"
          >
            {t('common.loading')}
          </td>
        </tr>
      )}
      {isExpanded && spools?.map((spool) => {
        const r = Math.max(0, spool.label_weight - spool.weight_used);
        const p = spool.label_weight > 0 ? (r / spool.label_weight) * 100 : 0;
        return (
          <SpoolTableRow
            key={spool.id}
            spool={spool}
            remaining={r}
            pct={p}
            isSelected={selectedIds?.has(spool.id)}
            onToggleSelected={onToggleSelected ? () => onToggleSelected(spool.id) : undefined}
            onEdit={() => onEdit(spool)}
            onCopy={onCopy ? () => onCopy(spool) : undefined}
            onRestore={() => onRestore(spool.id)}
            onArchive={() => onArchive(spool.id)}
            onDelete={() => onDelete(spool.id)}
            onPrintLabel={onPrintLabel ? () => onPrintLabel(spool.id) : undefined}
            onResetConsumedCounter={onResetConsumedCounter ? () => onResetConsumedCounter(spool.id) : undefined}
            visibleColumns={visibleColumns}
            assignmentMap={assignmentMap}
            catalogMap={catalogMap}
            currencySymbol={currencySymbol}
            dateFormat={dateFormat}
            t={t}
            onSyncWeight={onSyncWeight}
            spoolDisplayTemplate={spoolDisplayTemplate}
          />
        );
      })}
    </>
  );
}

/* Empty state */
function EmptyFilterState({
  hasFilters,
  onAddSpool,
  t,
}: {
  hasFilters: boolean;
  onAddSpool: () => void;
  t: (key: string) => string;
}) {
  return (
    <div className="flex flex-col items-center justify-center py-16 px-4">
      <div className="relative mb-4">
        <div className="absolute inset-0 -m-4 bg-bambu-green/5 rounded-full blur-2xl" />
        <div className="relative flex items-center justify-center w-24 h-24 rounded-2xl bg-gradient-to-br from-bambu-dark-secondary to-bambu-dark-tertiary border border-bambu-dark-tertiary shadow-lg">
          <div className="absolute -top-1 -right-1 w-3 h-3 rounded-full bg-bambu-green/30" />
          <div className="absolute -bottom-2 -left-2 w-2 h-2 rounded-full bg-bambu-green/20" />
          {hasFilters ? (
            <Search className="w-10 h-10 text-bambu-gray/40" strokeWidth={1.5} />
          ) : (
            <div className="relative">
              <div className="w-14 h-14 rounded-full border-4 border-bambu-gray/20 flex items-center justify-center">
                <div className="w-6 h-6 rounded-full bg-bambu-gray/10 border-2 border-bambu-gray/20" />
              </div>
              <div className="absolute -bottom-1 -right-1 w-6 h-6 rounded-full bg-bambu-green flex items-center justify-center shadow-md">
                <span className="text-white text-lg font-bold leading-none">+</span>
              </div>
            </div>
          )}
        </div>
      </div>
      <h3 className="text-lg font-semibold text-white mb-2 text-center">
        {hasFilters ? t('inventory.noSpoolsMatch') : t('inventory.noSpools').split('.')[0]}
      </h3>
      <p className="text-sm text-bambu-gray text-center max-w-sm mb-4">
        {hasFilters
          ? t('inventory.noSpoolsMatchDesc')
          : t('inventory.noSpools')
        }
      </p>
      {!hasFilters && (
        <Button onClick={onAddSpool}>
          <Package className="w-4 h-4" />
          {t('inventory.addSpool')}
        </Button>
      )}
    </div>
  );
}
