/**
 * The maintenance page's «Service life» (spec equipment-wear §6): every printer, accessory and
 * part on the caller's printers against its own life, as the server lists and orders them — what
 * is used of the life and what is left, in its basis; «soon» at 10 % left, «life reached» at the
 * end; «needs action» where a price waits on it for a life or a valuation. With the right to value
 * (``spare_parts:manage``) a row opens its subject's valuation – a life and a price set there take
 * its waiting prices – or lets them go into the repair costs. Every figure is the server's.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Hourglass, Landmark, Undo2 } from 'lucide-react';
import { api, type LifeRow } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatMoney } from '../../utils/currency';
import { Card, CardContent } from '../Card';
import { Modal } from '../Modal';
import { ValuationSection } from '../ValuationSection';

const ICON_BUTTON =
  'inline-flex rounded p-1 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white disabled:opacity-50';

/** Units as the server rounds them: up to two decimals, no trailing zeros. */
function units(value: number): string {
  return String(Math.round(value * 100) / 100);
}

const LEVEL_CLASS: Record<LifeRow['level'], string> = {
  ok: '',
  soon: 'bg-amber-500/15 text-amber-700 dark:text-amber-300',
  due: 'bg-red-500/15 text-red-600 dark:text-red-400',
};

export function LifeSection() {
  const { t } = useTranslation();
  const { data: settings } = useUiPreferences();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const canValue = hasPermission('spare_parts:manage');
  const [valuing, setValuing] = useState<LifeRow | null>(null);
  // Each waiting price is its own decision on the server; one that went meanwhile is no error here.
  const letGo = useMutation({
    mutationFn: async (row: LifeRow) => {
      for (const id of row.pending_ids) await api.discardPendingPrice(id);
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ['spare-parts', 'life'] }),
    onError: (e: Error) => showToast(e.message, 'error'),
  });
  // One item row is enough: this section reads the subjects only.
  const { data } = useQuery({
    queryKey: ['spare-parts', 'life', 'subjects'],
    queryFn: () => api.getSparePartLife({ limit: 1 }),
  });
  const subjects = data?.subjects ?? [];

  return (
    <Card>
      <CardContent className="space-y-3">
        <div>
          <h2 className="flex items-center gap-2 text-lg font-semibold text-white">
            <Hourglass className="h-4 w-4 text-bambu-green" />
            {t('spareParts.lifeSection.title')}
          </h2>
          <p className="mt-1 text-xs text-bambu-gray">{t('spareParts.lifeSection.intro')}</p>
        </div>
        {data && subjects.length === 0 && <p className="text-sm text-bambu-gray">{t('spareParts.lifeSection.empty')}</p>}
        {subjects.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-bambu-gray">
                  <th className="py-1.5 pr-3 font-normal">{t('spareParts.lifeSection.subject')}</th>
                  <th className="py-1.5 pr-3 font-normal">{t('spareParts.lifeSection.used')}</th>
                  <th className="py-1.5 pr-3 font-normal">{t('spareParts.lifeSection.left')}</th>
                  <th className="py-1.5 font-normal" />
                </tr>
              </thead>
              <tbody>
                {subjects.map((row) => {
                  const unit = t(`spareParts.valuation.units.${row.basis}`);
                  return (
                    <tr
                      key={`${row.subject.kind}-${row.subject.id}`}
                      data-testid={`life-row-${row.subject.kind}-${row.subject.id}`}
                      className="border-t border-bambu-dark-tertiary"
                    >
                      <td className="py-1.5 pr-3 text-white">{row.label}</td>
                      <td className="py-1.5 pr-3 tabular-nums text-bambu-gray">
                        {row.life == null
                          ? t('spareParts.lifeSection.noLife')
                          : t('spareParts.lifeSection.ofLife', { used: units(row.used ?? 0), life: units(row.life), unit })}
                      </td>
                      <td className="py-1.5 pr-3 tabular-nums text-bambu-gray">
                        {row.left == null ? '–' : t('spareParts.lifeSection.leftValue', { left: units(row.left), unit })}
                      </td>
                      <td className="py-1.5">
                        <div className="flex flex-wrap gap-1.5">
                          {row.level !== 'ok' && (
                            <span className={`rounded px-1.5 py-0.5 text-xs ${LEVEL_CLASS[row.level]}`}>
                              {row.level === 'soon' ? t('spareParts.lifeSection.soon') : t('spareParts.lifeSection.due')}
                            </span>
                          )}
                          {row.needs_action && (
                            <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-xs text-amber-700 dark:text-amber-300">
                              {t('spareParts.lifeSection.needsAction')}
                              {row.pending_amount != null &&
                                ` · ${t('spareParts.lifeSection.waiting', {
                                  amount: formatMoney(row.pending_amount, settings?.currency),
                                })}`}
                            </span>
                          )}
                          {canValue && (
                            <button
                              type="button"
                              onClick={() => setValuing(row)}
                              aria-label={t('spareParts.lifeSection.value', { label: row.label })}
                              data-hint={t('spareParts.lifeSection.value', { label: row.label })}
                              className={ICON_BUTTON}
                            >
                              <Landmark className="h-3.5 w-3.5" />
                            </button>
                          )}
                          {canValue && row.pending_ids.length > 0 && row.pending_amount != null && (
                            <button
                              type="button"
                              onClick={() => letGo.mutate(row)}
                              disabled={letGo.isPending}
                              aria-label={t('spareParts.lifeSection.letGo', {
                                amount: formatMoney(row.pending_amount, settings?.currency),
                              })}
                              data-hint={t('spareParts.lifeSection.letGoHint')}
                              className={ICON_BUTTON}
                            >
                              <Undo2 className="h-3.5 w-3.5" />
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
      {valuing && (
        <Modal bodyClassName="p-4"
          title={t('spareParts.lifeSection.valueTitle', { label: valuing.label })}
          icon={<Landmark className="w-5 h-5 text-bambu-green" />}
          onClose={() => setValuing(null)}
          size="2xl"
        >
          <ValuationSection subject={valuing.subject} currency={settings?.currency ?? ''} standalone />
        </Modal>
      )}
    </Card>
  );
}
