/**
 * The downtime lists' pager: the total the server counted and, past one page, first · previous ·
 * page of pages · next · last. The page is the caller's; the server pages.
 */
import { useTranslation } from 'react-i18next';
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from 'lucide-react';

interface Props {
  /** The total line, already worded by the caller. */
  totalLabel: string;
  page: number;
  lastPage: number;
  onPage: (page: number) => void;
}

const BUTTON = 'p-1.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary disabled:opacity-30';

export function Pager({ totalLabel, page, lastPage, onPage }: Props) {
  const { t } = useTranslation();
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-bambu-gray">
      <span>{totalLabel}</span>
      {lastPage > 0 && (
        <div className="flex items-center gap-1">
          <button type="button" onClick={() => onPage(0)} disabled={page <= 0} className={BUTTON} aria-label={t('downtime.journal.pages.first')} data-hint={t('downtime.journal.pages.first')}>
            <ChevronsLeft className="w-4 h-4" />
          </button>
          <button type="button" onClick={() => onPage(Math.max(0, page - 1))} disabled={page <= 0} className={BUTTON} aria-label={t('downtime.journal.pages.previous')} data-hint={t('downtime.journal.pages.previous')}>
            <ChevronLeft className="w-4 h-4" />
          </button>
          <span className="px-2">{page + 1} / {lastPage + 1}</span>
          <button type="button" onClick={() => onPage(Math.min(lastPage, page + 1))} disabled={page >= lastPage} className={BUTTON} aria-label={t('downtime.journal.pages.next')} data-hint={t('downtime.journal.pages.next')}>
            <ChevronRight className="w-4 h-4" />
          </button>
          <button type="button" onClick={() => onPage(lastPage)} disabled={page >= lastPage} className={BUTTON} aria-label={t('downtime.journal.pages.last')} data-hint={t('downtime.journal.pages.last')}>
            <ChevronsRight className="w-4 h-4" />
          </button>
        </div>
      )}
    </div>
  );
}
