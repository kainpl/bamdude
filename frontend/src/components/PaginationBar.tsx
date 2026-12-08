import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Select } from './Select';

export interface PaginationBarProps {
  /** Current page, 1-based — the number the bar itself shows. */
  page: number;
  totalPages: number;
  /** Rows per page; `-1` means "all", which hides the page controls. */
  perPage: number;
  /** Rows across every page, not on this one. */
  total: number;
  onPageChange: (page: number) => void;
  onPerPageChange: (perPage: number) => void;
  /** The noun for the count ("spools", "archives"), already pluralised by the
   *  caller — only the caller knows which i18n key names its own rows. */
  items: string;
  /** `card` — a footer inside a bordered card, for table views. `bare` — under
   *  a grid of cards, which has no card of its own to sit in. */
  variant?: 'card' | 'bare' | 'panel';
  perPageOptions?: number[];
  /** Offer «All» among the sizes (the default). A list whose server refuses the whole
   *  list — the parts picker (WS-13 E1 K7) — turns it off. */
  allowAll?: boolean;
  /** The rows are what was LOADED of a larger set the caller could not read whole
   *  (WS-13 E4 F02): the count says «of N loaded», never «of N», which would name a
   *  partial set as the whole. */
  partial?: boolean;
}

const DEFAULT_PER_PAGE_OPTIONS = [12, 24, 48, 96];

/**
 * How many rows per page, and which page — in one control, under the rows.
 *
 * The two questions were separate on more than one page: page size up in the
 * filters and the arrows somewhere near the title, so changing one meant
 * looking in the other place to see what it did. They are the same question
 * asked twice, so they get one bar, and the bar sits where the rows end —
 * which is where you are looking when you run out of them.
 *
 * **The bar stays when there is only one page**, showing the count and the size
 * selector without the arrows. Hiding it whole is what makes "24 of 24" a dead
 * end: the only control that could ask for more is the one that just
 * disappeared.
 */
export function PaginationBar({
  page,
  totalPages,
  perPage,
  total,
  onPageChange,
  onPerPageChange,
  items,
  variant = 'card',
  perPageOptions = DEFAULT_PER_PAGE_OPTIONS,
  allowAll = true,
  partial = false,
}: PaginationBarProps) {
  const { t } = useTranslation();

  // Nothing to page through and nothing to count — the empty state says it.
  if (total === 0) return null;

  const isShowAll = perPage === -1;
  const from = isShowAll ? 1 : (page - 1) * perPage + 1;
  const to = isShowAll ? total : Math.min(page * perPage, total);
  const atFirst = page <= 1;
  const atLast = page >= totalPages;

  // Extra right padding keeps the last-page button clear of the fixed
  // bottom-right bug-report bubble (BugReportBubble, ~64px corner footprint).
  // A `panel` is a narrow column the bubble never covers (the orders workspace list).
  const wrapper =
    variant === 'card'
      ? 'py-3 pl-4 pr-14 bg-bambu-dark-tertiary/50 border-t border-bambu-dark-tertiary'
      : variant === 'panel'
        ? 'py-3 px-4 bg-bambu-dark-tertiary/50 border-t border-bambu-dark-tertiary'
        : 'pt-2 pr-14';

  const arrow =
    'p-1.5 rounded text-bambu-gray hover:text-white disabled:opacity-30 disabled:cursor-not-allowed transition-colors';

  return (
    <div data-pagination className={`flex flex-wrap items-center justify-between gap-2 text-sm ${wrapper}`}>
      <span className="text-bambu-gray">
        {isShowAll
          ? partial
            ? t('common.loadedItems', { total, items })
            : `${total} ${items}`
          : t(partial ? 'common.showingRangeLoaded' : 'common.showingRangeItems', { from, to, total, items })}
      </span>

      {/* ⚠️ The right block wraps too (WS-13 E2 E06): at 390 px its one line — size
          select, four arrows, «page N of M» — was wider than the bar, and the last
          two arrows sat clipped behind the card's edge, on every list. */}
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="text-bambu-gray">{t('common.show')}</span>
        <Select
          size="sm"
          tone="raised"
          value={perPage}
          onChange={(e) => onPerPageChange(Number(e.target.value))}
          aria-label={t('common.show')} data-hint={t('common.filterHint.perPage')}
        >
          {perPageOptions.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
          {allowAll && <option value={-1}>{t('common.all')}</option>}
        </Select>

        {!isShowAll && totalPages > 1 && (
          <>
            <button
              type="button"
              onClick={() => onPageChange(1)}
              disabled={atFirst}
              className={arrow}
              data-hint={t('common.firstPage')}
              aria-label={t('common.firstPage')}
            >
              <ChevronsLeft className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => onPageChange(Math.max(1, page - 1))}
              disabled={atFirst}
              className={arrow}
              data-hint={t('common.previousPage')}
              aria-label={t('common.previousPage')}
            >
              <ChevronLeft className="w-4 h-4" />
            </button>
            <span className="text-bambu-gray px-2 whitespace-nowrap">
              {t('common.pageOf', { page, total: totalPages })}
            </span>
            <button
              type="button"
              onClick={() => onPageChange(Math.min(totalPages, page + 1))}
              disabled={atLast}
              className={arrow}
              data-hint={t('common.nextPage')}
              aria-label={t('common.nextPage')}
            >
              <ChevronRight className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => onPageChange(totalPages)}
              disabled={atLast}
              className={arrow}
              data-hint={t('common.lastPage')}
              aria-label={t('common.lastPage')}
            >
              <ChevronsRight className="w-4 h-4" />
            </button>
          </>
        )}
      </div>
    </div>
  );
}
