import { useState, useEffect, useMemo, useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import { useSearchParams, Link } from 'react-router';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { comparePrinterNames } from '../utils/printerLabel';
import { byLocationName, compareLocationNames } from '../utils/locationOrder';
import { buildLocationIndex, readStoredLocationFilter } from '../utils/locationTree';
import { groupByLocation } from '../utils/locationGroups';
import {
  Wrench,
  Check,
  AlertTriangle,
  Clock,
  Trash2,
  ChevronDown,
  ChevronUp,
  Edit3,
  RotateCcw,
  Calendar,
  Timer,
  ExternalLink,
  History,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  Download,
  BellRing,
} from 'lucide-react';
import { api, macrosApi, getAuthToken } from '../api/client';
import type { MaintenanceStatus, PrinterMaintenanceOverview, MaintenanceType, MaintenanceIntervalType, MaintenanceHistoryEntry, Permission, MacroMeta } from '../api/client';
import { Card, CardContent } from '../components/Card';
import { LoadingBlock } from '../components/LoadingBlock';
import { Button } from '../components/Button';
import { Select } from '../components/Select';
import { Toggle } from '../components/Toggle';
import { ConfirmModal } from '../components/ConfirmModal';
import { useToast } from '../contexts/ToastContext';
import { formatDateTime } from '../utils/date';
import { useAuth } from '../contexts/AuthContext';
import { getMaintenanceWikiUrl } from '../utils/maintenanceWikiUrls';
import { MaintenanceToolbar } from '../components/Maintenance/MaintenanceToolbar';
import { PerformMaintenanceModal } from '../components/Maintenance/PerformMaintenanceModal';
import { ClearHistoryModal } from '../components/Maintenance/ClearHistoryModal';
import { InstalledParts } from '../components/spare-parts/InstalledParts';
import { PrinterReminders } from '../components/Maintenance/PrinterReminders';
import { LifeSection } from '../components/spare-parts/LifeSection';
import { IntervalIcon } from '../components/Maintenance/maintenanceIcons';
import { formatCount, getIcon, isCountedType } from '../components/Maintenance/maintenanceTypes';

type TFunction = (key: string, options?: Record<string, unknown>) => string;

function formatDuration(value: number, type: MaintenanceIntervalType, t: TFunction): string {
  if (isCountedType(type)) return formatCount(value, type, t);
  if (type === 'days') {
    if (value < 1) return t('common.today');
    if (value === 1) return t('maintenance.day');
    if (value < 7) return t('maintenance.days', { count: Math.round(value) });
    // Show weeks for anything under 6 months for better precision
    if (value < 180) {
      const weeks = Math.round(value / 7);
      if (weeks === 1) return t('maintenance.week');
      return t('maintenance.weeks', { count: weeks });
    }
    // 6+ months show as months
    const months = Math.round(value / 30);
    if (months === 1) return t('maintenance.month');
    return t('maintenance.months', { count: months });
  }
  // Print hours - convert to readable units
  if (value < 1) return t('maintenance.short.minutes', { value: Math.round(value * 60) });
  if (value < 24) return t('maintenance.short.hours', { value: value < 10 ? value.toFixed(1) : Math.round(value) });
  // 24+ hours: show as days of print time
  const days = value / 24;
  if (days < 7) return t('maintenance.short.days', { value: days < 2 ? days.toFixed(1) : Math.round(days) });
  // 7+ days: show as weeks of print time
  const weeks = days / 7;
  if (weeks < 12) return t('maintenance.short.weeks', { value: weeks < 2 ? weeks.toFixed(1) : Math.round(weeks) });
  // 12+ weeks: show as months of print time
  return t('maintenance.short.months', { value: Math.round(weeks / 4) });
}

// Maintenance item card - cleaner, more visual design
function MaintenanceCard({
  item,
  types,
  macroMeta,
  onPerform,
  onToggle,
  hasPermission,
  t,
}: {
  item: MaintenanceStatus;
  types: MaintenanceType[];
  macroMeta: MacroMeta | undefined;
  onPerform: (id: number) => void;
  onToggle: (id: number, enabled: boolean) => void;
  hasPermission: (permission: Permission) => boolean;
  t: TFunction;
}) {
  const Icon = getIcon(item.maintenance_type_icon);
  const intervalType = item.interval_type || 'hours';
  const typeInfo = types.find(t => t.id === item.maintenance_type_id);
  const printerModels = typeInfo?.printer_models;
  const hasModelFilter = printerModels && !(printerModels.length === 1 && printerModels[0] === '*');

  // Calculate progress based on interval type
  const getProgress = () => {
    if (isCountedType(intervalType)) {
      const since = item.count_since_maintenance ?? 0;
      return Math.max(0, Math.min(100, (since / item.interval_hours) * 100));
    }
    if (intervalType === 'days') {
      const daysSince = item.days_since_maintenance ?? 0;
      return Math.max(0, Math.min(100, (daysSince / item.interval_hours) * 100));
    }
    return Math.max(0, Math.min(100,
      ((item.interval_hours - item.hours_until_due) / item.interval_hours) * 100
    ));
  };

  const progressPercent = getProgress();

  const getStatusColor = () => {
    if (!item.enabled) return 'text-bambu-gray';
    if (item.is_due) return 'text-red-700 dark:text-red-400';
    if (item.is_warning) return 'text-amber-700 dark:text-amber-400';
    return 'text-bambu-green';
  };

  const getProgressColor = () => {
    if (!item.enabled) return 'bg-bambu-gray/30';
    if (item.is_due) return 'bg-red-500';
    if (item.is_warning) return 'bg-amber-500';
    return 'bg-bambu-green';
  };

  const getBgColor = () => {
    if (!item.enabled) return 'bg-bambu-dark-secondary/50';
    if (item.is_due) return 'bg-red-500/5 border-red-500/20';
    if (item.is_warning) return 'bg-amber-500/5 border-amber-500/20';
    return 'bg-bambu-dark-secondary border-bambu-dark-tertiary';
  };

  const getStatusText = () => {
    if (!item.enabled) return t('common.disabled');

    if (isCountedType(intervalType)) {
      const left = item.count_until_due ?? 0;
      if (item.is_due) return t('maintenance.overdueBy', { duration: formatCount(Math.abs(left), intervalType, t) });
      if (item.is_warning) return t('maintenance.dueIn', { duration: formatCount(left, intervalType, t) });
      return t('maintenance.timeLeft', { duration: formatCount(left, intervalType, t) });
    }
    if (intervalType === 'days') {
      const daysUntil = item.days_until_due ?? 0;
      if (item.is_due) return t('maintenance.overdueBy', { duration: formatDuration(Math.abs(daysUntil), 'days', t) });
      if (item.is_warning) return t('maintenance.dueIn', { duration: formatDuration(daysUntil, 'days', t) });
      return t('maintenance.timeLeft', { duration: formatDuration(daysUntil, 'days', t) });
    } else {
      if (item.is_due) return t('maintenance.overdueBy', { duration: formatDuration(Math.abs(item.hours_until_due), 'hours', t) });
      if (item.is_warning) return t('maintenance.dueIn', { duration: formatDuration(item.hours_until_due, 'hours', t) });
      return t('maintenance.timeLeft', { duration: formatDuration(item.hours_until_due, 'hours', t) });
    }
  };

  return (
    <div className={`rounded-xl border p-4 transition-all ${getBgColor()}`}>
      {/* ⚠️ Container, not viewport. This said `max-[550px]:` and therefore
          never fired: the card lives in a 3-column grid, so it is ~400px wide
          on a 1536px screen and full-width on a 500px one — the wrap protection
          was armed for exactly the case that does not need it. */}
      <div className="flex items-start gap-3 @max-[34rem]:flex-wrap">
        {/* Icon with status indicator */}
        <div className={`relative p-2.5 rounded-lg shrink-0 ${
          item.is_due ? 'bg-red-100 dark:bg-red-500/20' :
          item.is_warning ? 'bg-amber-500/20' :
          item.enabled ? 'bg-bambu-dark' : 'bg-bambu-dark/50'
        }`}>
          <Icon className={`w-5 h-5 ${getStatusColor()}`} />
          {item.enabled && (item.is_due || item.is_warning) && (
            <span className={`absolute -top-1 -right-1 w-2.5 h-2.5 rounded-full ${
              item.is_due ? 'bg-red-500' : 'bg-amber-500'
            } animate-pulse`} />
          )}
        </div>

        {/* Content */}
        <div className="flex-1 min-w-0">
          {/* ⚠️ Wraps. The models badge is `shrink-0` and can be as long as
              "X1 Carbon, X1, X1E, P1P, P1S", so on one line it took the width
              the name needed AND still ran off the card: the name collapsed to
              "Очис…" beside a badge that was itself clipped. Flex breaks lines
              on the items' own widths before it shrinks anything, so the badge
              drops to its own line exactly when it does not fit, and the name
              gets the whole first line. */}
          <div className="flex flex-wrap items-center gap-2">
            <h3
              className={`font-medium truncate ${item.enabled ? 'text-white' : 'text-bambu-gray'}`}
              data-hint={item.maintenance_type_name}
            >
              {item.maintenance_type_name}
            </h3>
            {intervalType === 'days' && (
              <span data-hint={t('maintenance.timeBasedInterval')}>
                <Calendar className="w-3.5 h-3.5 text-bambu-gray shrink-0" />
              </span>
            )}
            {isCountedType(intervalType) && (
              <span
                data-testid={`counted-interval-${item.id}`}
                data-hint={t(intervalType === 'prints' ? 'maintenance.printCountInterval' : 'maintenance.filamentInterval')}
              >
                <IntervalIcon type={intervalType} className="w-3.5 h-3.5 text-bambu-gray shrink-0" />
              </span>
            )}
            {/* Wiki link - next to name */}
            {(() => {
              // Use custom wiki_url from type if available, otherwise use computed URL
              const wikiUrl = item.maintenance_type_wiki_url || getMaintenanceWikiUrl(item.maintenance_type_code, item.printer_model);
              return wikiUrl ? (
                <a
                  href={wikiUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-bambu-gray hover:text-bambu-green transition-colors shrink-0"
                  aria-label={t('maintenance.viewDocumentation')} data-hint={t('maintenance.viewDocumentation')}
                  onClick={(e) => e.stopPropagation()}
                >
                  <ExternalLink className="w-3.5 h-3.5" />
                </a>
              ) : null;
            })()}
            {hasModelFilter && (
              // `max-w-full` alongside `shrink-0`: the badge keeps its full
              // width whenever it has one, but a list longer than the card
              // itself wraps inside the badge instead of running off it.
              <span className="px-1.5 py-0.5 bg-bambu-dark-tertiary text-bambu-gray text-[10px] rounded shrink-0 max-w-full">
                {printerModels.map(code => macroMeta?.printer_models?.[code] || code).join(', ')}
              </span>
            )}
            {/* The printer itself asks for this task (its HMS reminder); the hint names what it says. */}
            {(item.printer_asks ?? []).length > 0 && (
              <span
                data-testid={`printer-asks-${item.id}`}
                data-hint={(item.printer_asks ?? []).map((reminder) => reminder.text ?? reminder.code).join('\n')}
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] shrink-0 bg-amber-500/15 text-amber-700 dark:text-amber-300"
              >
                <BellRing className="w-3 h-3" />
                {t('maintenance.reminders.chip')}
              </span>
            )}
          </div>

          {/* Progress bar */}
          <div className="mt-2 mb-1.5">
            <div className="w-full h-1.5 bg-bambu-dark rounded-full overflow-hidden">
              <div
                className={`h-full rounded-full transition-all duration-500 ${getProgressColor()}`}
                style={{ width: `${progressPercent}%` }}
              />
            </div>
          </div>

          {/* Status text */}
          <div className={`text-xs flex items-center gap-1 ${getStatusColor()}`}>
            {item.is_due && <AlertTriangle className="w-3 h-3" />}
            {item.is_warning && !item.is_due && <Clock className="w-3 h-3" />}
            {!item.is_due && !item.is_warning && item.enabled && <Check className="w-3 h-3" />}
            {getStatusText()}
          </div>
        </div>

        {/* Actions */}
        <div className="flex items-center gap-2 shrink-0 @max-[34rem]:w-full @max-[34rem]:justify-end @max-[34rem]:mt-1">
          <span data-hint={!hasPermission('maintenance:update') ? t('maintenance.noPermissionUpdate') : undefined}>
            <Toggle
              checked={item.enabled}
              onChange={(checked) => onToggle(item.id, checked)}
              disabled={!hasPermission('maintenance:update')}
            />
          </span>
          <Button
            size="sm"
            variant={item.is_due ? 'primary' : 'secondary'}
            onClick={() => onPerform(item.id)}
            disabled={!item.enabled || !hasPermission('maintenance:update')}
            data-hint={!hasPermission('maintenance:update') ? t('maintenance.noPermissionPerform') : undefined}
            className="!px-3"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            {t('common.reset')}
          </Button>
        </div>
      </div>
    </div>
  );
}

// Printer section with improved visual hierarchy
function PrinterSection({
  overview,
  types,
  macroMeta,
  onPerform,
  onToggle,
  onSetHours,
  hasPermission,
  showParts,
  t,
}: {
  overview: PrinterMaintenanceOverview;
  types: MaintenanceType[];
  macroMeta: MacroMeta | undefined;
  onPerform: (id: number) => void;
  onToggle: (id: number, enabled: boolean) => void;
  onSetHours: (printerId: number, hours: number) => void;
  hasPermission: (permission: Permission) => boolean;
  /** «Extended maintenance» is on and the person reads the spare parts: the parts on the printer. */
  showParts: boolean;
  t: TFunction;
}) {
  const [expanded, setExpanded] = useState(false);
  const [editingHours, setEditingHours] = useState(false);
  const [hoursInput, setHoursInput] = useState(overview.total_print_hours.toFixed(1));

  const sortedItems = [...overview.maintenance_items].sort((a, b) => {
    // Sort by urgency first, then by type
    if (a.is_due && !b.is_due) return -1;
    if (!a.is_due && b.is_due) return 1;
    if (a.is_warning && !b.is_warning) return -1;
    if (!a.is_warning && b.is_warning) return 1;
    return a.maintenance_type_id - b.maintenance_type_id;
  });

  const nextTask = sortedItems.find(item => item.enabled && (item.is_due || item.is_warning));

  const handleSaveHours = () => {
    const hours = parseFloat(hoursInput);
    if (!isNaN(hours) && hours >= 0) {
      onSetHours(overview.printer_id, hours);
      setEditingHours(false);
    }
  };

  return (
    // ⚠️ `@container`, and every width rule below reads it rather than the
    // viewport. These cards sit in `xl:grid-cols-3`, so on a WIDE screen each
    // one is ~400px — the opposite of what a viewport breakpoint assumes. That
    // is why the header ran together on a 1080p laptop at 125% scaling while
    // looking fine on a narrow window, where the grid is one column and the
    // card is the full width.
    <Card className="overflow-hidden @container">
      {/* Header */}
      <div className="p-4">
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
          <div className="flex items-center gap-3 min-w-0">
            <h2 className="text-xl font-semibold text-white truncate" data-hint={overview.printer_name}>{overview.printer_name}</h2>
            <Link to={`/maintenance?printer=${overview.printer_id}`} className="p-1 rounded hover:bg-bambu-dark-tertiary text-bambu-gray hover:text-white transition-colors shrink-0" aria-label={t('maintenance.viewHistory')} data-hint={t('maintenance.viewHistory')}>
              <History className="w-4 h-4" />
            </Link>
            {/* The badge is the one thing here that must stay legible whole —
                a clipped "2 overdue" is worse than a clipped printer name,
                which the operator already knows. */}
            <div className="flex items-center gap-2 shrink-0">
              {overview.due_count > 0 && (
                <span className="px-2.5 py-1 bg-red-100 text-red-700 dark:bg-red-500/20 dark:text-red-400 text-xs font-medium rounded-full flex items-center gap-1.5">
                  <AlertTriangle className="w-3 h-3" />
                  {t('maintenance.overdueCount', { count: overview.due_count })}
                </span>
              )}
              {overview.warning_count > 0 && (
                <span className="px-2.5 py-1 bg-amber-100 text-amber-700 dark:bg-amber-500/20 dark:text-amber-400 text-xs font-medium rounded-full flex items-center gap-1.5">
                  <Clock className="w-3 h-3" />
                  {t('maintenance.dueSoonCount', { count: overview.warning_count })}
                </span>
              )}
              {overview.due_count === 0 && overview.warning_count === 0 && (
                <span className="px-2.5 py-1 bg-bambu-green/20 text-bambu-green text-xs font-medium rounded-full flex items-center gap-1.5">
                  <Check className="w-3 h-3" />
                  {t('maintenance.allGood')}
                </span>
              )}
            </div>
          </div>
          <button
            onClick={() => setExpanded(!expanded)}
            className="flex items-center gap-1.5 px-3 py-1.5 text-sm text-bambu-gray hover:text-white hover:bg-bambu-dark rounded-lg transition-colors shrink-0 ml-auto"
          >
            {expanded ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
            {expanded ? t('common.collapse') : t('common.expand')}
          </button>
        </div>

        {/* Quick stats row */}
        <div className="flex flex-wrap items-center gap-x-6 gap-y-3 mt-4">
          {/* Print Hours */}
          <div className="flex items-center gap-3 shrink-0">
            <div className="p-2 bg-bambu-dark/50 rounded-lg">
              <Timer className="w-4 h-4 text-bambu-gray" />
            </div>
            {editingHours ? (
              <div className="flex items-center gap-2">
                <input
                  type="number"
                  value={hoursInput}
                  onChange={(e) => setHoursInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') handleSaveHours();
                    if (e.key === 'Escape') setEditingHours(false);
                  }}
                  className="w-24 px-2 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-sm"
                  min="0"
                  step="1"
                  autoFocus
                />
                <span className="text-xs text-bambu-gray">{t('common.hours')}</span>
                <Button size="sm" onClick={handleSaveHours}>{t('common.save')}</Button>
                <Button size="sm" variant="secondary" onClick={() => setEditingHours(false)}>{t('common.cancel')}</Button>
              </div>
            ) : (
              <button
                onClick={() => {
                  if (!hasPermission('maintenance:update')) return;
                  setHoursInput(Math.round(overview.total_print_hours).toString());
                  setEditingHours(true);
                }}
                className={`group ${!hasPermission('maintenance:update') ? 'cursor-not-allowed opacity-60' : ''}`}
                data-hint={!hasPermission('maintenance:update') ? t('maintenance.noPermissionEditHours') : undefined}
              >
                <div className={`text-sm font-medium text-white ${hasPermission('maintenance:update') ? 'group-hover:text-bambu-green' : ''} transition-colors flex items-center gap-1`}>
                  {Math.round(overview.total_print_hours)} {t('common.hours')}
                  <Edit3 className={`w-3 h-3 text-bambu-gray ${hasPermission('maintenance:update') ? 'group-hover:text-bambu-green' : ''}`} />
                </div>
                <div className="text-xs text-bambu-gray">{t('maintenance.totalPrintTime')}</div>
              </button>
            )}
          </div>

          {/* Divider. Goes as soon as the row can wrap: once the two blocks sit
              on separate lines it is a vertical rule dangling off the end of the
              first one, pointing at nothing. */}
          <div className="w-px h-10 bg-bambu-dark-tertiary shrink-0 @max-[26rem]:hidden" />

          {/* Next Maintenance. Takes its own line in a narrow card rather than
              being left to truncate: with `min-w-0` the name would shrink to a
              few characters instead of wrapping, and "Замі…" answers nothing.
              Same threshold as the divider above, so the two decisions cannot
              disagree and leave a rule pointing at a line break. */}
          {nextTask && (
            <div className="flex items-center gap-3 min-w-0 @max-[26rem]:w-full">
              <div className={`p-2 rounded-lg shrink-0 ${
                nextTask.is_due ? 'bg-red-100 dark:bg-red-500/20' : 'bg-amber-500/20'
              }`}>
                {(() => {
                  const Icon = getIcon(nextTask.maintenance_type_icon);
                  return <Icon className={`w-4 h-4 ${nextTask.is_due ? 'text-red-600 dark:text-red-400' : 'text-amber-600 dark:text-amber-400'}`} />;
                })()}
              </div>
              <div className="min-w-0">
                {/* The name is the long one and the only one that can be
                    recovered — its status sits right under it, and the full
                    text is one click away in the expanded list. */}
                <div className={`text-sm font-medium truncate ${nextTask.is_due ? 'text-red-700 dark:text-red-400' : 'text-amber-700 dark:text-amber-400'}`} data-hint={nextTask.maintenance_type_name}>
                  {nextTask.maintenance_type_name}
                </div>
                <div className={`text-xs ${nextTask.is_due ? 'text-red-700/80 dark:text-red-400/70' : 'text-amber-700/80 dark:text-amber-400/70'}`}>
                  {nextTask.is_due ? t('common.overdue') : t('maintenance.dueSoon')}
                </div>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Maintenance items */}
      {expanded && (
        <CardContent className="pt-0 border-t border-bambu-dark-tertiary">
          <PrinterReminders overview={overview} />
          <div className="space-y-3 pt-4">
            {sortedItems.map((item) => (
              <MaintenanceCard
                key={item.id}
                item={item}
                types={types}
                macroMeta={macroMeta}
                onPerform={onPerform}
                onToggle={onToggle}
                hasPermission={hasPermission}
                t={t}
              />
            ))}
          </div>
          {showParts && (
            <div className="mt-4 border-t border-bambu-dark-tertiary pt-4">
              <InstalledParts
                printerId={overview.printer_id}
                printerModel={overview.printer_model}
                totalHours={overview.total_print_hours}
              />
            </div>
          )}
        </CardContent>
      )}
    </Card>
  );
}

// --- History Section ---
type HistorySortField = 'date' | 'user';
type HistorySortDir = 'asc' | 'desc';

function HistorySection({ t, printerId }: { t: (key: string, opts?: Record<string, unknown>) => string; printerId?: number }) {
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(25);
  const [sortField, setSortField] = useState<HistorySortField>('date');
  const [sortDir, setSortDir] = useState<HistorySortDir>('desc');
  const [filterPrinterId, setFilterPrinterId] = useState<number | undefined>(printerId);

  useEffect(() => {
    setFilterPrinterId(printerId);
  }, [printerId]);

  const { data: printers } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });

  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
  });

  const { data, isLoading } = useQuery({
    queryKey: ['maintenanceHistory', page, perPage, sortField, sortDir, filterPrinterId],
    queryFn: () => api.getAllMaintenanceHistory(page, perPage, sortField, sortDir, filterPrinterId),
  });

  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const lastPage = data?.last_page ?? 1;
  // A reset done in a downtime record links to it while the farm keeps the journal.
  const extendedMaintenance = settings?.extended_maintenance_enabled === true;

  // The name kept at the reset (N09): it outlives the user and the chat.
  const getPerformedBy = useCallback((entry: MaintenanceHistoryEntry): string => entry.performed_by_name || '-', []);

  // N09: cleanup by age and one entry at a time, with maintenance:delete.
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const canDelete = hasPermission('maintenance:delete');
  const [clearing, setClearing] = useState(false);
  const [deleting, setDeleting] = useState<MaintenanceHistoryEntry | null>(null);
  const refreshHistory = () => queryClient.invalidateQueries({ queryKey: ['maintenanceHistory'] });
  const clearMutation = useMutation({
    mutationFn: (days: number) => api.clearMaintenanceHistory(days, filterPrinterId),
    onSuccess: (result) => {
      setClearing(false);
      setPage(1);
      refreshHistory();
      showToast(t('maintenance.clearHistory.done', { count: result.deleted }));
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });
  const deleteMutation = useMutation({
    mutationFn: (entryId: number) => api.deleteMaintenanceHistoryEntry(entryId),
    onSuccess: () => {
      setDeleting(null);
      refreshHistory();
      showToast(t('maintenance.historyEntryDeleted'));
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });
  const filterPrinterName = filterPrinterId ? printers?.find((printer) => printer.id === filterPrinterId)?.name : undefined;

  const downloadExport = async (format: 'xlsx' | 'csv') => {
    try {
      const token = getAuthToken();
      const params = new URLSearchParams({ format });
      if (filterPrinterId) params.set('printer_id', String(filterPrinterId));
      const res = await fetch(`/api/v1/maintenance/history/export?${params}`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) throw new Error('Export failed');
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = res.headers.get('content-disposition')?.match(/filename="(.+)"/)?.[1] || `maintenance_history.${format}`;
      a.click();
      URL.revokeObjectURL(url);
    } catch { /* ignore */ }
  };

  const toggleSort = (field: HistorySortField) => {
    if (sortField === field) {
      setSortDir(d => d === 'asc' ? 'desc' : 'asc');
    } else {
      setSortField(field);
      setSortDir(field === 'date' ? 'desc' : 'asc');
    }
    setPage(1);
  };

  const SortIcon = ({ field }: { field: HistorySortField }) => {
    if (sortField !== field) return null;
    return sortDir === 'asc'
      ? <ChevronUp className="w-3 h-3 inline ml-0.5" />
      : <ChevronDown className="w-3 h-3 inline ml-0.5" />;
  };

  if (isLoading) {
    return (
      <Card>
        <CardContent>
          <LoadingBlock label={t('common.loading')} />
        </CardContent>
      </Card>
    );
  }

  if (items.length === 0 && page === 1) {
    return (
      <Card>
        <CardContent className="text-center py-16">
          <History className="w-16 h-16 mx-auto mb-4 text-bambu-gray/30" />
          <p className="text-lg font-medium text-white mb-2">{t('maintenance.historyEmpty')}</p>
        </CardContent>
      </Card>
    );
  }

  return (
    <div className="space-y-4">
      {/* Toolbar: printer filter + per-page + pagination */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-sm text-bambu-gray">
          <Select
            size="sm"
            value={filterPrinterId ?? ''}
            onChange={(e) => { setFilterPrinterId(e.target.value ? Number(e.target.value) : undefined); setPage(1); }}
            aria-label={t('maintenance.filterByPrinter')}
            data-hint={t('maintenance.filterByPrinter')}
          >
            <option value="">{t('maintenance.allPrinters')}</option>
            {[...(printers || [])]
              .sort((a, b) => comparePrinterNames(a.name, b.name))
              .map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </Select>
          <span className="hidden sm:inline">{t('common.show')}:</span>
          <Select aria-label={t('common.filterHint.perPage')} data-hint={t('common.filterHint.perPage')}
            size="sm"
            className="w-16 text-center"
            value={perPage}
            onChange={(e) => { setPerPage(Number(e.target.value)); setPage(1); }}
          >
            <option value={10}>10</option>
            <option value={25}>25</option>
            <option value={50}>50</option>
          </Select>
          <span>{total} {t('common.total')}</span>
          <button
            onClick={() => void downloadExport('xlsx')}
            className="p-1.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary transition-colors"
            data-hint={t('maintenance.historyExport')}
            aria-label={t('maintenance.historyExport')}
          >
            <Download className="w-4 h-4" />
          </button>
          <button
            onClick={() => void downloadExport('csv')}
            className="px-1.5 py-1 rounded text-xs font-medium text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary transition-colors"
            data-hint={t('maintenance.historyExportCsv')}
          >
            CSV
          </button>
          {canDelete && (
            <button
              onClick={() => setClearing(true)}
              className="flex items-center gap-1 px-1.5 py-1 rounded text-xs text-bambu-gray hover:text-red-400 hover:bg-bambu-dark-tertiary transition-colors"
              data-hint={t('maintenance.clearHistory.title')}
            >
              <Trash2 className="w-4 h-4" />
              {t('maintenance.clearHistory.button')}
            </button>
          )}
        </div>
        {lastPage > 1 && (
          <div className="flex items-center gap-1">
            <button onClick={() => setPage(1)} disabled={page <= 1} className="p-1.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary disabled:opacity-30">
              <ChevronsLeft className="w-4 h-4" />
            </button>
            <button onClick={() => setPage(p => Math.max(1, p - 1))} disabled={page <= 1} className="p-1.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary disabled:opacity-30">
              <ChevronLeft className="w-4 h-4" />
            </button>
            <span className="text-sm text-bambu-gray px-2">{page} / {lastPage}</span>
            <button onClick={() => setPage(p => Math.min(lastPage, p + 1))} disabled={page >= lastPage} className="p-1.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary disabled:opacity-30">
              <ChevronRight className="w-4 h-4" />
            </button>
            <button onClick={() => setPage(lastPage)} disabled={page >= lastPage} className="p-1.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary disabled:opacity-30">
              <ChevronsRight className="w-4 h-4" />
            </button>
          </div>
        )}
      </div>

      {/* Table */}
      <Card>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-bambu-dark-tertiary text-bambu-gray text-left">
                  <th className="px-4 py-3 font-medium cursor-pointer hover:text-white select-none" onClick={() => toggleSort('date')}>
                    {t('maintenance.historyDate')}<SortIcon field="date" />
                  </th>
                  <th className="px-4 py-3 font-medium">{t('maintenance.historyPrinter')}</th>
                  <th className="px-4 py-3 font-medium">{t('maintenance.historyType')}</th>
                  <th className="px-4 py-3 font-medium">{t('maintenance.historyHours')}</th>
                  <th className="px-4 py-3 font-medium cursor-pointer hover:text-white select-none" onClick={() => toggleSort('user')}>
                    {t('maintenance.historyPerformedBy')}<SortIcon field="user" />
                  </th>
                  <th className="px-4 py-3 font-medium">{t('maintenance.historyNotes')}</th>
                  {canDelete && <th className="px-4 py-3" aria-label={t('common.actions')} />}
                </tr>
              </thead>
              <tbody>
                {items.map((entry) => (
                  <tr key={entry.id} className="border-b border-bambu-dark-tertiary/50 hover:bg-bambu-dark-tertiary/30">
                    <td className="px-4 py-3 text-white whitespace-nowrap">
                      {formatDateTime(entry.performed_at, settings?.time_format || 'system', settings?.date_format || 'system')}
                    </td>
                    <td className="px-4 py-3 text-white">{entry.printer_name ?? '-'}</td>
                    <td className="px-4 py-3 text-white">
                      {entry.maintenance_type_name ?? '-'}
                      {extendedMaintenance && entry.downtime_record_id !== null && (
                        <Link
                          to={`/maintenance/downtime/${entry.downtime_record_id}`}
                          className="block text-xs text-bambu-green hover:underline"
                        >
                          {t('maintenance.historyDowntimeRecord')}
                        </Link>
                      )}
                    </td>
                    <td className="px-4 py-3 text-bambu-gray">{entry.hours_at_maintenance.toFixed(1)}h</td>
                    <td className="px-4 py-3 text-bambu-gray">{getPerformedBy(entry)}</td>
                    <td className="px-4 py-3 text-bambu-gray max-w-[200px]">
                      {entry.notes ? <span className="truncate block" data-hint={entry.notes}>{entry.notes}</span> : '-'}
                    </td>
                    {canDelete && (
                      <td className="px-2 py-3 text-right">
                        <button
                          onClick={() => setDeleting(entry)}
                          className="p-1.5 rounded text-bambu-gray hover:text-red-400 hover:bg-bambu-dark-tertiary transition-colors"
                          data-hint={t('maintenance.deleteHistoryEntry')}
                          aria-label={t('maintenance.deleteHistoryEntry')}
                        >
                          <Trash2 className="w-4 h-4" />
                        </button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>
      {clearing && (
        <ClearHistoryModal
          printerName={filterPrinterName}
          busy={clearMutation.isPending}
          onConfirm={(days) => clearMutation.mutate(days)}
          onCancel={() => setClearing(false)}
        />
      )}
      {deleting && (
        <ConfirmModal
          title={t('maintenance.deleteHistoryEntry')}
          message={t('maintenance.deleteHistoryEntryMessage', {
            task: deleting.maintenance_type_name ?? '-',
            printer: deleting.printer_name ?? '-',
          })}
          confirmText={t('common.delete')}
          variant="danger"
          isLoading={deleteMutation.isPending}
          onConfirm={() => deleteMutation.mutate(deleting.id)}
          onCancel={() => setDeleting(null)}
        />
      )}
    </div>
  );
}

type TabType = 'status' | 'history';

export function MaintenancePage() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const [searchParams] = useSearchParams();
  const printerIdParam = searchParams.get('printer') ? Number(searchParams.get('printer')) : undefined;
  const [activeTab, setActiveTab] = useState<TabType>('status');

  // Status-tab filters / sort, persisted in localStorage.
  type StatusFilter = 'all' | 'due' | 'warning' | 'ok';
  type SortOption = 'upcoming' | 'name' | 'hours' | 'location';
  const [search, setSearch] = useState<string>(() => localStorage.getItem('maintenanceSearch') || '');
  const [statusFilter, setStatusFilter] = useState<StatusFilter>(() => (localStorage.getItem('maintenanceStatusFilter') as StatusFilter) || 'all');
  const [locationFilter, setLocationFilter] = useState<string>(() => readStoredLocationFilter(localStorage.getItem('maintenanceLocationFilter')));
  const [sortBy, setSortBy] = useState<SortOption>(() => (localStorage.getItem('maintenanceSortBy') as SortOption) || 'upcoming');
  const [sortAsc, setSortAsc] = useState<boolean>(() => localStorage.getItem('maintenanceSortAsc') === 'true');
  const [hideOffline, setHideOffline] = useState<boolean>(() => localStorage.getItem('maintenanceHideOffline') === 'true');
  const [statusCacheVersion, setStatusCacheVersion] = useState(0);

  useEffect(() => { localStorage.setItem('maintenanceSearch', search); }, [search]);
  useEffect(() => { localStorage.setItem('maintenanceStatusFilter', statusFilter); }, [statusFilter]);
  useEffect(() => { localStorage.setItem('maintenanceLocationFilter', locationFilter); }, [locationFilter]);
  useEffect(() => { localStorage.setItem('maintenanceSortBy', sortBy); }, [sortBy]);
  useEffect(() => { localStorage.setItem('maintenanceSortAsc', String(sortAsc)); }, [sortAsc]);

  const toggleHideOffline = () => {
    setHideOffline(prev => {
      const next = !prev;
      localStorage.setItem('maintenanceHideOffline', String(next));
      return next;
    });
  };

  // Bump statusCacheVersion when printerStatus cache updates so the offline
  // filter recomputes when WebSocket / poll data lands. Same pattern as
  // PrintersPage + the Queue page.
  useEffect(() => {
    const cache = queryClient.getQueryCache();
    return cache.subscribe((event) => {
      if (
        event.type === 'updated' &&
        Array.isArray(event.query.queryKey) &&
        event.query.queryKey[0] === 'printerStatus'
      ) {
        setStatusCacheVersion(v => v + 1);
      }
    });
  }, [queryClient]);

  useEffect(() => {
    if (printerIdParam && activeTab !== 'history') {
      setActiveTab('history');
    }
  }, [printerIdParam]); // eslint-disable-line react-hooks/exhaustive-deps

  const { data: overview, isLoading } = useQuery({
    queryKey: ['maintenanceOverview'],
    queryFn: api.getMaintenanceOverview,
  });

  // From the locations themselves rather than from the rows on screen: a parent
  // with no printers directly on it must still be selectable.
  const { data: locationRows } = useQuery({ queryKey: ['printer-locations'], queryFn: api.getPrinterLocations });
  const locationIndex = useMemo(() => buildLocationIndex(locationRows?.locations ?? []), [locationRows]);

  const { data: types } = useQuery({
    queryKey: ['maintenanceTypes'],
    queryFn: api.getMaintenanceTypes,
  });

  const { data: macroMeta } = useQuery({
    queryKey: ['macroMeta'],
    queryFn: macrosApi.getMacroMeta,
  });

  // N09: a reset asks first and takes an optional comment — unless the farm switched the
  // dialog off (maintenance_confirm_reset), then it resets at once with no comment. Read
  // through ui-preferences: whoever resets tasks may lack settings:read. Until it is known
  // the page asks.
  const [performTarget, setPerformTarget] = useState<MaintenanceStatus | null>(null);
  const { data: uiPreferences } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
  });
  const confirmReset = uiPreferences?.maintenance_confirm_reset !== false;
  const extendedMaintenance = uiPreferences?.extended_maintenance_enabled === true;
  const showParts = extendedMaintenance && hasPermission('spare_parts:read');

  const performMutation = useMutation({
    mutationFn: ({ id, notes }: { id: number; notes?: string }) =>
      api.performMaintenance(id, notes),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['maintenanceOverview'] });
      queryClient.invalidateQueries({ queryKey: ['maintenanceSummary'] });
      queryClient.invalidateQueries({ queryKey: ['maintenanceHistory'] });
      setPerformTarget(null);
      showToast(t('maintenance.maintenanceComplete'));
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: { custom_interval_hours?: number | null; custom_interval_type?: MaintenanceIntervalType | null; enabled?: boolean } }) =>
      api.updateMaintenanceItem(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['maintenanceOverview'] });
      queryClient.invalidateQueries({ queryKey: ['maintenanceSummary'] });
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const setHoursMutation = useMutation({
    mutationFn: ({ printerId, hours }: { printerId: number; hours: number }) =>
      api.setPrinterHours(printerId, hours),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['maintenanceOverview'] });
      queryClient.invalidateQueries({ queryKey: ['maintenanceSummary'] });
      showToast(t('maintenance.printHoursUpdated'));
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const handlePerform = (id: number) => {
    const item = overview?.flatMap((printer) => printer.maintenance_items).find((candidate) => candidate.id === id);
    if (!item) return;
    if (confirmReset) setPerformTarget(item);
    else performMutation.mutate({ id: item.id });
  };

  const handleToggle = (id: number, enabled: boolean) => {
    updateMutation.mutate({ id, data: { enabled } });
  };

  const handleSetHours = (printerId: number, hours: number) => {
    setHoursMutation.mutate({ printerId, hours });
  };

  const totalDue = overview?.reduce((sum, p) => sum + p.due_count, 0) || 0;
  const totalWarning = overview?.reduce((sum, p) => sum + p.warning_count, 0) || 0;

  const availableLocations = [...(locationRows?.locations ?? [])]
    .sort((a, b) => compareLocationNames(a.path, b.path))
    .map((row) => ({ id: row.id, label: row.name, depth: row.depth, path: row.path }));

  // Filter + sort the Status-tab overviews.
  const visibleOverviews = (() => {
    if (!overview) return [];
    const term = search.trim().toLowerCase();
    const filtered = overview.filter(p => {
      if (term) {
        const name = (p.printer_name || '').toLowerCase();
        const model = (p.printer_model || '').toLowerCase();
        const loc = (p.printer_location?.name || '').toLowerCase();
        if (!name.includes(term) && !model.includes(term) && !loc.includes(term)) return false;
      }
      // By id and by subtree, so picking a workshop keeps its shelves.
      if (locationFilter !== 'all') {
        const wanted = locationIndex.descendantsOf(Number(locationFilter));
        if (!p.printer_location || !wanted.has(p.printer_location.id)) return false;
      }
      if (statusFilter !== 'all') {
        if (statusFilter === 'due' && p.due_count === 0) return false;
        if (statusFilter === 'warning' && p.warning_count === 0) return false;
        if (statusFilter === 'ok' && (p.due_count > 0 || p.warning_count > 0)) return false;
      }
      if (hideOffline) {
        const status = queryClient.getQueryData<{ connected: boolean }>(['printerStatus', p.printer_id]);
        if (!status?.connected) return false;
      }
      return true;
    });

    const sorted = [...filtered];
    switch (sortBy) {
      case 'upcoming':
        sorted.sort((a, b) => {
          const aScore = a.due_count * 10 + a.warning_count;
          const bScore = b.due_count * 10 + b.warning_count;
          if (aScore !== bScore) return bScore - aScore;
          return comparePrinterNames(a.printer_name, b.printer_name);
        });
        break;
      case 'name':
        sorted.sort((a, b) => comparePrinterNames(a.printer_name, b.printer_name));
        break;
      case 'hours':
        sorted.sort((a, b) => b.total_print_hours - a.total_print_hours);
        break;
      case 'location':
        sorted.sort(byLocationName(p => p.printer_location?.path));
        break;
    }
    if (!sortAsc && sortBy !== 'upcoming') sorted.reverse();
    if (sortAsc && sortBy === 'upcoming') sorted.reverse();
    return sorted;
  })();

  // Group by location when sortBy === 'location' (echoes the PrintersPage
  // shape). An array: an object keyed by location id would be reordered into
  // ascending numeric order by the engine, discarding the name sort above.
  const groupedOverviews = (() => {
    if (sortBy !== 'location' || availableLocations.length === 0) return null;
    return groupByLocation(visibleOverviews, p => p.printer_location, t('printers.ungrouped'));
  })();

  // statusCacheVersion is read so the filter recomputes when WS updates land
  // (the offline-filter branch above reads from the QueryClient cache).
  void statusCacheVersion;

  return (
    <div className="p-4 space-y-4">
      {performTarget && (
        <PerformMaintenanceModal
          taskName={performTarget.maintenance_type_name}
          printerName={performTarget.printer_name}
          busy={performMutation.isPending}
          onConfirm={(notes) => performMutation.mutate({ id: performTarget.id, notes })}
          onCancel={() => setPerformTarget(null)}
        />
      )}
      {/* Header */}
      <div className="space-y-3">
        <div>
          <h1 className="text-2xl font-bold text-white flex items-center gap-3">
            <Wrench className="w-6 h-6 text-bambu-green" />
            {t('maintenance.title')}
          </h1>
          <p className="text-sm text-bambu-gray mt-1">
            {/* Zeros would read as "nothing due", which is an answer we do
                not have while the overview is still coming. */}
            {isLoading ? null : activeTab === 'status' ? (
                <>
                  {totalDue > 0 && <span className="text-red-700 dark:text-red-400">{t('maintenance.dueCount', { count: totalDue })}</span>}
                  {totalDue > 0 && totalWarning > 0 && ' · '}
                  {totalWarning > 0 && <span className="text-amber-700 dark:text-amber-400">{t('maintenance.warningCount', { count: totalWarning })}</span>}
                  {totalDue === 0 && totalWarning === 0 && <span className="text-bambu-green">{t('maintenance.allOk')}</span>}
                </>
            ) : null}
          </p>
        </div>

        <MaintenanceToolbar
          activeTab={activeTab}
          onTabChange={setActiveTab}
          search={search}
          onSearchChange={setSearch}
          statusFilter={statusFilter}
          onStatusFilterChange={setStatusFilter}
          locationFilter={locationFilter}
          onLocationFilterChange={setLocationFilter}
          availableLocations={availableLocations}
          sortBy={sortBy}
          onSortByChange={setSortBy}
          sortAsc={sortAsc}
          onSortDirectionToggle={() => setSortAsc(v => !v)}
          hideOffline={hideOffline}
          onHideOfflineToggle={toggleHideOffline}
        />
      </div>

      {/* Tab content */}
      {/* ⚠️ Only the tabs' content waits. The title and the whole toolbar —
          search, status filter, location filter, sort, hide-offline — are local
          state and a separate query, so they stay usable while the overview is
          still coming. This was an early return that replaced all of it, which
          meant the filters able to narrow the very request being waited on were
          the part you could not reach. */}
      {isLoading ? (
        <LoadingBlock label={t('common.loading')} />
      ) : (
        <>
        {activeTab === 'status' ? (
          <div className="space-y-4">
            {showParts && <LifeSection />}
            {overview && overview.length > 0 ? (
              visibleOverviews.length === 0 ? (
                <Card>
                  <CardContent className="text-center py-12">
                    <p className="text-bambu-gray">{t('printers.noSearchResults')}</p>
                  </CardContent>
                </Card>
              ) : groupedOverviews ? (
                groupedOverviews.map((group) => (
                  <div key={group.locationId ?? 'ungrouped'} className="space-y-3">
                    <h2 className="text-lg font-semibold text-white flex items-center gap-2 flex-wrap">
                      <span className="w-2 h-2 rounded-full bg-bambu-green" />
                      {group.label}
                      <span className="text-bambu-gray text-sm font-normal">({group.items.length})</span>
                    </h2>
                    <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4 items-start">
                      {group.items.map((printerOverview) => (
                        <PrinterSection
                          key={printerOverview.printer_id}
                          overview={printerOverview}
                          types={types || []}
                          macroMeta={macroMeta}
                          onPerform={handlePerform}
                          onToggle={handleToggle}
                          onSetHours={handleSetHours}
                          hasPermission={hasPermission}
                          showParts={showParts}
                          t={t}
                        />
                      ))}
                    </div>
                  </div>
                ))
              ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4 items-start">
                  {visibleOverviews.map((printerOverview) => (
                    <PrinterSection
                      key={printerOverview.printer_id}
                      overview={printerOverview}
                      types={types || []}
                      macroMeta={macroMeta}
                      onPerform={handlePerform}
                      onToggle={handleToggle}
                      onSetHours={handleSetHours}
                      hasPermission={hasPermission}
                      showParts={showParts}
                      t={t}
                    />
                  ))}
                </div>
              )
            ) : (
              <Card>
                <CardContent className="text-center py-16">
                  <Wrench className="w-16 h-16 mx-auto mb-4 text-bambu-gray/30" />
                  <p className="text-lg font-medium text-white mb-2">{t('common.noPrinters')}</p>
                  <p className="text-bambu-gray">{t('maintenance.configureSettings')}</p>
                </CardContent>
              </Card>
            )}
          </div>
        ) : (
          <HistorySection t={t} printerId={printerIdParam} />
        )}
        </>
      )}
    </div>
  );
}
