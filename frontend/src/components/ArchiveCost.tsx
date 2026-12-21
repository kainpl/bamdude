import { useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Coins } from 'lucide-react';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { api, type Archive } from '../api/client';
import { hasCostFact, type ArchiveCostBreakdownFields, type ArchiveCostFields } from '../utils/archiveCost';
import type { ArchiveEnergyFields } from '../utils/archiveEnergy';
import { wearHint } from '../utils/archiveWear';
import { formatMoney } from '../utils/currency';
import { ArchiveWearBreakdown } from './ArchiveWear';
import { Modal } from './Modal';

/** The archive's filament cost. While the print runs it is the start
 *  placeholder (grams at the default price), marked `~` and explained; the
 *  figure itself is the server's, never recomputed here. */
export function ArchiveCostFigure({ archive, currency }: {
  archive: Pick<Archive, 'cost'> & Partial<Pick<Archive, 'cost_is_estimate' | 'cost_is_full_print'>>;
  currency: string;
}) {
  const { t } = useTranslation();
  if (archive.cost == null) return null;
  const amount = `${currency}${archive.cost.toFixed(2)}`;
  // A print that did not finish and was never measured keeps one full print's figure.
  if (archive.cost_is_full_print) return <span data-hint={t('archives.costFullPrint')}>{amount}</span>;
  if (!archive.cost_is_estimate) return <span>{amount}</span>;
  return <span data-hint={t('archives.costEstimate')}>~{amount}</span>;
}

const KNOWN_ENERGY_REASONS = new Set([
  'insufficient_history',
  'unknown_end',
  'source_changed',
  'clock_before_source',
  'insufficient_budget',
  'end_not_read',
]);

/**
 * A print's whole cost (spec archive-total-cost): one figure where the archive showed three — the
 * server's sum of filament, energy and wear as far as they are known, «≈» when the server says it
 * is not exact (a running print, a full-plate filament figure, an estimated, approximate or unknown
 * energy). Never added up here. A click opens what it is made of; «–» opens parts with no money.
 * `iconClassName` draws the coin; the facts line leaves it out (the currency names the figure).
 */
export function ArchiveCostTotal({
  archive,
  currency,
  className,
  iconClassName,
}: {
  archive: ArchiveCostFields;
  currency: string;
  className: string;
  iconClassName?: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  if (!hasCostFact(archive)) return null;
  const estimate = archive.total_cost != null && archive.total_cost_is_estimate;
  const figure =
    archive.total_cost == null ? t('archives.cost.none') : `${estimate ? '≈ ' : ''}${formatMoney(archive.total_cost, currency)}`;
  const hint = estimate ? t('archives.cost.estimateHint') : t('archives.cost.hint');
  return (
    <>
      <button
        type="button"
        className={`${className} hover:text-white`}
        data-hint={`${hint} · ${t('archives.cost.open')}`}
        onClick={(event) => {
          // The chip sits in a card and a row that open their own things on a click.
          event.stopPropagation();
          setOpen(true);
        }}
      >
        {iconClassName && <Coins className={iconClassName} />}
        {figure}
      </button>
      {open && <ArchiveCostModal archiveId={archive.id} currency={currency} onClose={() => setOpen(false)} />}
    </>
  );
}

/** The archive's own record carries the wear rows: the lists do not. */
function ArchiveCostModal({ archiveId, currency, onClose }: { archiveId: number; currency: string; onClose: () => void }) {
  const { t } = useTranslation();
  const { data } = useQuery({ queryKey: ['archive-detail', archiveId], queryFn: () => api.getArchive(archiveId) });
  return (
    <Modal title={t('archives.cost.title')} icon={<Coins className="w-5 h-5 text-bambu-green" />} onClose={onClose} size="lg">
      {data ? (
        <ArchiveCostBreakdown archive={data} currency={currency} />
      ) : (
        <p className="text-sm text-bambu-gray">{t('archives.cost.loading')}</p>
      )}
    </Modal>
  );
}

/** How the print's energy was obtained, in words, and its money as the energy chip showed it. */
function energyPart(archive: ArchiveEnergyFields, currency: string, t: TFunction): { note: string | null; amount: string; warn: boolean } {
  if (archive.energy_status === 'unavailable') {
    const reason = archive.energy_reason && KNOWN_ENERGY_REASONS.has(archive.energy_reason) ? archive.energy_reason : 'other';
    return { note: `${t('archives.energy.unknown')}: ${t(`archives.energy.reasons.${reason}`)}`, amount: t('archives.cost.none'), warn: true };
  }
  if (archive.energy_cost == null) return { note: null, amount: t('archives.cost.none'), warn: false };
  const kwh = archive.energy_kwh?.toFixed(3) ?? 'N/A';
  const approximate = archive.energy_status === 'estimated' || archive.energy_status === 'approximate';
  const note =
    archive.energy_status === 'estimated'
      ? t('archives.energy.estimated', { kwh, coverage: Math.round((archive.energy_coverage ?? 0) * 100) })
      : archive.energy_status === 'approximate'
        ? t('archives.energy.approximate', { kwh })
        : t('archives.energy.measured', { kwh });
  return { note, amount: `${approximate ? '≈ ' : ''}${formatMoney(archive.energy_cost, currency)}`, warn: approximate };
}

function PartRow({ testId, label, note, children, warn = false }: {
  testId: string;
  label: string;
  note: string | null;
  children: ReactNode;
  warn?: boolean;
}) {
  return (
    <tr data-testid={testId} className="border-b border-bambu-dark-tertiary align-top">
      <td className="py-1.5 pr-3">
        <div className="text-white">{label}</div>
        {note && <div className={`text-xs ${warn ? 'text-status-warning' : 'text-bambu-gray'}`}>{note}</div>}
      </td>
      <td className={`py-1.5 text-right tabular-nums whitespace-nowrap ${warn ? 'text-status-warning' : 'text-white'}`}>{children}</td>
    </tr>
  );
}

/**
 * What a print cost: its filament (with the note of an estimate or a full-plate figure), its
 * energy (how it was obtained), its wear (what it is made of) and the server's total, then what
 * the print wore, row by row. «–» is a part that is not counted, never a zero. Every figure is the
 * server's.
 */
export function ArchiveCostBreakdown({ archive, currency }: { archive: ArchiveCostBreakdownFields; currency: string }) {
  const { t } = useTranslation();
  const none = t('archives.cost.none');
  const filamentNote = archive.cost == null
    ? null
    : archive.cost_is_full_print
      ? t('archives.costFullPrint')
      : archive.cost_is_estimate
        ? t('archives.costEstimate')
        : null;
  const energy = energyPart(archive, currency, t);
  const wearRows = archive.wear_rows ?? [];
  const hasWear = archive.wear_cost != null || wearRows.length > 0;
  const estimate = archive.total_cost != null && archive.total_cost_is_estimate;
  return (
    <div className="space-y-4">
      <table className="w-full text-sm">
        <tbody>
          <PartRow testId="cost-filament" label={t('archives.cost.filament')} note={filamentNote}>
            {archive.cost == null ? none : <ArchiveCostFigure archive={archive} currency={currency} />}
          </PartRow>
          <PartRow testId="cost-energy" label={t('archives.cost.energy')} note={energy.note} warn={energy.warn}>
            {energy.amount}
          </PartRow>
          <PartRow testId="cost-wear" label={t('archives.cost.wear')} note={hasWear ? wearHint(archive, currency, t) : null}>
            {archive.wear_cost == null ? none : formatMoney(archive.wear_cost, currency)}
          </PartRow>
          <tr data-testid="cost-total">
            <td className="pt-2 text-bambu-gray">{t('archives.cost.total')}</td>
            <td className="pt-2 text-right tabular-nums font-medium text-white whitespace-nowrap">
              {archive.total_cost == null ? none : `${estimate ? '≈ ' : ''}${formatMoney(archive.total_cost, currency)}`}
            </td>
          </tr>
        </tbody>
      </table>
      {estimate && (
        <p data-testid="cost-total-note" className="text-xs text-bambu-gray">
          {t('archives.cost.estimateNote')}
        </p>
      )}
      {hasWear && (
        <div>
          <h3 className="text-sm font-medium text-white mb-1">{t('archives.wear.breakdownTitle')}</h3>
          <ArchiveWearBreakdown archive={archive} currency={currency} />
        </div>
      )}
    </div>
  );
}
