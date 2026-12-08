import { useEffect, useLayoutEffect, useRef, useState, useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import { CardSizeSwitch } from '../CardSizeSwitch';
import { ListViewToggle } from '../ListViewToggle';
import {
  Search, X, ArrowUpNarrowWide, ArrowDownWideNarrow,
  LayoutGrid, List, Activity, Filter, SlidersHorizontal,
} from 'lucide-react';
import { QUEUE_SORT_OPTIONS, type QueueSortOption as SortOption } from '../../utils/queueOrder';
import { Select } from '../Select';

type ViewMode = 'expanded' | 'all' | 'timeline';

interface QueueToolbarProps<S extends string = SortOption> {
  search: string;
  onSearchChange: (value: string) => void;
  /** What the search looks through, when the page offers a choice; drawn before the field. */
  searchMode?: React.ReactNode;
  /** The field's hint; the queues' when not given. */
  searchPlaceholder?: string;

  statusFilter: string;
  onStatusFilterChange: (value: string) => void;

  locationFilter: string;
  onLocationFilterChange: (value: string) => void;
  /** The tree, flattened: `depth` drives the indent and `path` the title.
   *  Ids, not names — a name stopped being an identity when "Shelf 1"
   *  became possible under two workshops. */
  availableLocations: { id: number; label: string; depth: number; path: string }[];

  sortBy: S;
  onSortByChange: (value: S) => void;
  /** The sort's choices; the printers' orders (name, status, model, …) when not given. */
  sortOptions?: readonly { value: S; label: string }[];
  sortAsc: boolean;
  onSortDirectionToggle: () => void;

  /** The view switch and the card size: a page that switches its views elsewhere leaves them out. */
  viewMode?: ViewMode;
  onViewModeChange?: (value: ViewMode) => void;

  /** S · M · L · XL — how many cards share a row in the cards view. */
  cardSize?: number;
  onCardSizeChange?: (size: number) => void;

  hideOffline: boolean;
  onHideOfflineToggle: () => void;
}

const VIEW_BUTTONS: { mode: ViewMode; labelKey: string; icon: typeof List }[] = [
  { mode: 'expanded', labelKey: 'queue.view.cards', icon: LayoutGrid },
  { mode: 'all', labelKey: 'queue.view.list', icon: List },
  { mode: 'timeline', labelKey: 'queue.view.timeline', icon: Activity },
];

/** Local overflow popover (same shell as PrintersPage's ToolbarMenu). */
function OverflowMenu({
  label,
  icon,
  children,
}: {
  label: string;
  icon: React.ReactNode;
  children: React.ReactNode;
}) {
  const [isOpen, setIsOpen] = useState(false);
  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setIsOpen((v) => !v)}
        className="h-8 w-8 rounded-lg border bg-bambu-dark border-bambu-dark-tertiary text-white hover:bg-bambu-dark-tertiary transition-colors flex items-center justify-center"
        aria-label={label}
        data-hint={label}
      >
        {icon}
      </button>
      {isOpen && (
        <>
          {/* not-a-modal: menu */}
          <div className="fixed inset-0 z-10" onClick={() => setIsOpen(false)} />
          <div
            className="absolute right-0 top-full z-20 mt-1 min-w-48 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary p-2 shadow-xl"
            onClick={() => setIsOpen(false)}
          >
            {children}
          </div>
        </>
      )}
    </div>
  );
}

/**
 * In-header toolbar for the Queue page — same single-row inline pattern PrintersPage
 * uses (search input takes remaining space, control groups separated by thin
 * vertical dividers on the right). On narrow viewports, the inline ribbon
 * collapses to two overflow icon menus (Filters / View) decided by a
 * ResizeObserver against a hidden mirror of the expanded controls.
 *
 * Hosts: search, status filter, location filter, hide-offline toggle, sort
 * dropdown + direction, view modes (Cards / List / Timeline). Location filter
 * auto-collapses when no queue has a location set.
 */
export function QueueToolbar<S extends string = SortOption>({
  search,
  onSearchChange,
  searchMode,
  searchPlaceholder,
  statusFilter,
  onStatusFilterChange,
  locationFilter,
  onLocationFilterChange,
  availableLocations,
  sortBy,
  onSortByChange,
  sortOptions,
  sortAsc,
  onSortDirectionToggle,
  viewMode,
  onViewModeChange,
  cardSize,
  onCardSizeChange,
  hideOffline,
  onHideOfflineToggle,
}: QueueToolbarProps<S>) {
  const { t } = useTranslation();
  const sortChoices = sortOptions
    ?? QUEUE_SORT_OPTIONS.map((value) => ({ value: value as string as S, label: t(`printers.sort.${value}`) }));

  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const expandedRef = useRef<HTMLDivElement | null>(null);
  const [compact, setCompact] = useState(false);

  const measure = useCallback(() => {
    const wrap = wrapperRef.current;
    const expanded = expandedRef.current;
    if (!wrap || !expanded) return;
    // Reserve ~240 px for the search input (the only flex-1 element); the
    // remainder is what the right-side controls have to fit into.
    const needed = expanded.scrollWidth;
    const available = wrap.clientWidth - 240;
    setCompact(needed > available);
  }, []);

  useLayoutEffect(() => {
    measure();
  }, [measure, availableLocations.length]);

  useEffect(() => {
    const wrap = wrapperRef.current;
    if (!wrap) return;
    const ro = new ResizeObserver(() => measure());
    ro.observe(wrap);
    window.addEventListener('resize', measure);
    return () => {
      ro.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, [measure]);

  const renderFilterControls = (inMenu = false) => {
    const fullWidth = inMenu ? 'w-full' : '';
    return (
      <>
        <Select aria-label={t('common.filterHint.status')} data-hint={t('common.filterHint.status')}
          size="sm"
          className={fullWidth}
          value={statusFilter}
          onChange={(e) => onStatusFilterChange(e.target.value)}
        >
          <option value="all">{t('printers.filter.allStatuses')}</option>
          <option value="printing">{t('printers.status.printing')}</option>
          <option value="paused">{t('printers.status.paused')}</option>
          <option value="idle">{t('printers.status.idle')}</option>
          <option value="error">{t('printers.status.error')}</option>
        </Select>

        {availableLocations.length > 0 && (
          <Select aria-label={t('common.filterHint.location')} data-hint={t('common.filterHint.location')}
            size="sm"
            className={fullWidth}
            value={locationFilter}
            onChange={(e) => onLocationFilterChange(e.target.value)}
          >
            <option value="all">{t('printers.filter.allLocations')}</option>
            {availableLocations.map((loc) => (
              <option key={loc.id} value={String(loc.id)} title={loc.path}>
                {' '.repeat((loc.depth - 1) * 3)}
                {loc.label}
              </option>
            ))}
          </Select>
        )}

        <button
          type="button"
          onClick={onHideOfflineToggle}
          aria-pressed={hideOffline} data-hint={t('common.filterHint.hideOffline')}
          className={`h-8 px-2 rounded-lg border text-sm font-medium transition-colors ${fullWidth} ${
            hideOffline
              ? 'bg-bambu-green border-bambu-green text-white'
              : 'bg-bambu-dark border-bambu-dark-tertiary text-white hover:bg-bambu-dark-tertiary'
          }`}
        >
          {t('queue.hideOffline')}
        </button>
      </>
    );
  };

  const renderViewControls = (inMenu = false) => {
    const fullWidth = inMenu ? 'w-full' : '';
    return (
      <>
        <div className={`flex items-center gap-1 ${fullWidth}`}>
          <Select aria-label={t('common.filterHint.sortBy')} data-hint={t('common.filterHint.sortBy')}
            size="sm"
            className={inMenu ? 'flex-1' : ''}
            value={sortBy}
            onChange={(e) => onSortByChange(e.target.value as S)}
          >
            {sortChoices.map((choice) => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
          </Select>
          <button
            type="button"
            onClick={onSortDirectionToggle}
            className="h-8 w-8 shrink-0 flex items-center justify-center bg-bambu-dark border border-bambu-dark-tertiary rounded-lg hover:border-bambu-green transition-colors"
            data-hint={sortAsc ? t('printers.sort.descending') : t('printers.sort.ascending')} aria-label={sortAsc ? t('printers.sort.descending') : t('printers.sort.ascending')}
          >
            {sortAsc
              ? <ArrowUpNarrowWide className="w-4 h-4 text-white" />
              : <ArrowDownWideNarrow className="w-4 h-4 text-white" />}
          </button>
        </div>

        {viewMode !== undefined && onViewModeChange && (
          <ListViewToggle
            value={viewMode}
            onChange={onViewModeChange}
            inMenu={inMenu}
            options={VIEW_BUTTONS.map(({ mode, labelKey, icon }) => ({ value: mode, icon, label: t(labelKey) }))}
          />
        )}

        {/* Card size — only the cards view has a grid to size, so the list
            and timeline views do not show the control at all. */}
        {viewMode === 'expanded' && cardSize !== undefined && onCardSizeChange && (
          <CardSizeSwitch value={cardSize} onChange={onCardSizeChange} fullWidth={inMenu} />
        )}
      </>
    );
  };

  return (
    <div ref={wrapperRef} className="relative flex items-center gap-2">
      {/* Search — always inline, takes remaining width. With a choice of what it looks through, the
          field is a frame holding the input, its clear button and that choice at its right end. */}
      {searchMode ? (
        <div className="flex h-8 min-w-0 flex-1 items-center rounded-lg border border-bambu-dark-tertiary bg-bambu-dark focus-within:border-bambu-green">
          <Search className="ml-3 h-4 w-4 shrink-0 text-bambu-gray/50" />
          <input
            type="text"
            autoComplete="off"
            value={search}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder={searchPlaceholder ?? t('queue.search.placeholder')}
            aria-label={searchPlaceholder ?? t('queue.search.placeholder')}
            className="h-full min-w-0 flex-1 border-0 bg-transparent px-2 text-sm text-white placeholder:text-bambu-gray/50 focus:outline-none"
          />
          {search && (
            <button
              type="button"
              aria-label={t('common.clear')}
              onClick={() => onSearchChange('')}
              className="mr-1 shrink-0 text-bambu-gray hover:text-white"
            >
              <X className="w-4 h-4" />
            </button>
          )}
          <div className="mr-0.5 shrink-0">{searchMode}</div>
        </div>
      ) : (
      <div className="relative min-w-0 flex-1">
        <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray/50" />
        <input
          type="text"
          autoComplete="off"
          value={search}
          onChange={(e) => onSearchChange(e.target.value)}
          placeholder={searchPlaceholder ?? t('queue.search.placeholder')}
          aria-label={searchPlaceholder ?? t('queue.search.placeholder')}
          className="w-full h-8 pl-9 pr-8 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green"
        />
        {search && (
          <button
            type="button"
            aria-label={t('common.clear')}
            onClick={() => onSearchChange('')}
            className="absolute right-2 top-1/2 -translate-y-1/2 text-bambu-gray hover:text-white"
          >
            <X className="w-4 h-4" />
          </button>
        )}
      </div>
      )}

      {/* Expanded inline controls — visible when wide enough; otherwise kept
          mounted off-screen so its scrollWidth stays measurable. ``inert``
          keeps it out of the focus / AT tree when hidden. */}
      <div
        ref={expandedRef}
        aria-hidden={compact}
        // @ts-expect-error -- `inert` is a valid HTML attribute (DOM-level), TS lib.dom hasn't picked it up universally
        inert={compact ? '' : undefined}
        className={`${compact ? 'absolute -left-[9999px] top-0 flex w-max pointer-events-none opacity-0' : 'flex'} ml-auto items-center gap-2 flex-nowrap [&>*]:shrink-0`}
      >
        <div className="flex items-center gap-2">{renderFilterControls()}</div>
        <div className="h-6 w-px bg-bambu-dark-tertiary" />
        <div className="flex items-center gap-2">{renderViewControls()}</div>
      </div>

      {/* Compact overflow menus — shown when measure() flagged the inline
          ribbon as too wide. Two grouped icons: Filters, View. Each opens
          a popover with the same controls re-rendered full-width. */}
      {compact && (
        <div className="ml-auto flex items-center gap-1">
          <OverflowMenu label={t('queue.toolbar.filters')} icon={<Filter className="w-4 h-4" />}>
            <div className="flex w-48 flex-col gap-2">{renderFilterControls(true)}</div>
          </OverflowMenu>
          <OverflowMenu label={t('queue.toolbar.view')} icon={<SlidersHorizontal className="w-4 h-4" />}>
            <div className="flex w-48 flex-col gap-2">{renderViewControls(true)}</div>
          </OverflowMenu>
        </div>
      )}
    </div>
  );
}
