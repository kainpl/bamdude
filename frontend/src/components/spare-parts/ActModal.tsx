/**
 * One act of the stock, as the server keeps it: when, who, for which printer and downtime record,
 * its lines (item, part, batch, signed quantity and money) and the act it reverses or that
 * reversed it. An act is never edited: a person who may manage the stock reverses it, with a note,
 * while the server still finds its effect there (`reversible`); otherwise nothing is offered. A
 * move reads as one, with the printer the part came from. A reversal changes the stock and the
 * downtime record the act belongs to: both are read again.
 */
import { useState } from 'react';
import { Link } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { FileText, Undo2 } from 'lucide-react';
import { api } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatMoney } from '../../utils/currency';
import { formatDateOnly, formatDateTime } from '../../utils/date';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { DOWNTIME_FIELD } from '../downtime/causes';
import { actKindLabel, formatQuantity } from './stockFormat';

export function ActModal({ actId, onClose }: { actId: number; onClose: () => void }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const { data: settings } = useUiPreferences();
  const currency = settings?.currency;
  const timeFormat = settings?.time_format || 'system';
  const dateFormat = settings?.date_format || 'system';
  // The act shown can move to the one it reverses or that reversed it.
  const [shownId, setShownId] = useState(actId);
  const [reversing, setReversing] = useState(false);
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | null>(null);

  const { data: act, isLoading } = useQuery({
    queryKey: ['spare-parts', 'act', shownId],
    queryFn: () => api.getSparePartAct(shownId),
  });

  const reverse = useMutation({
    mutationFn: () => api.reverseSparePartAct(shownId, note.trim() || null),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
      void queryClient.invalidateQueries({ queryKey: ['downtime'] });
      showToast(t('spareParts.act.reversed', { code: result.acts[0].code }), 'success');
      onClose();
    },
    onError: (e: Error) => setError(e.message),
  });

  const open = (id: number) => {
    setShownId(id);
    setReversing(false);
    setNote('');
    setError(null);
  };

  const canReverse = !!act && hasPermission('spare_parts:manage') && act.reversible;

  return (
    <Modal bodyClassName="p-4"
      title={act ? `${act.code} · ${actKindLabel(act, t)}` : t('spareParts.act.title')}
      icon={<FileText className="w-5 h-5 text-bambu-green" />}
      onClose={onClose}
      size="3xl"
    >
      {isLoading || !act ? (
        <p className="text-sm text-bambu-gray">{t('common.loading')}</p>
      ) : (
        <div className="space-y-4">
          <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
            <div>
              <dt className="text-xs text-bambu-gray">{t('spareParts.act.occurredAt')}</dt>
              <dd className="text-white">{formatDateTime(act.occurred_at, timeFormat, dateFormat)}</dd>
            </div>
            <div>
              <dt className="text-xs text-bambu-gray">{t('spareParts.act.who')}</dt>
              <dd className="text-white">{act.created_by_name ?? '–'}</dd>
            </div>
            {act.moved && (
              <div>
                <dt className="text-xs text-bambu-gray">{t('spareParts.act.movedFrom')}</dt>
                <dd className="text-white">{act.moved_from ?? t('spareParts.act.outsidePrinter')}</dd>
              </div>
            )}
            {act.printer_name && (
              <div>
                <dt className="text-xs text-bambu-gray">{t('spareParts.act.printer')}</dt>
                <dd className="text-white">{act.printer_name}</dd>
              </div>
            )}
            {act.downtime_record_id !== null && (
              <div>
                <dt className="text-xs text-bambu-gray">{t('spareParts.act.record')}</dt>
                <dd>
                  <Link to={`/maintenance/downtime/${act.downtime_record_id}`} className="text-bambu-green hover:underline">
                    {t('spareParts.act.recordLink', { id: act.downtime_record_id })}
                  </Link>
                </dd>
              </div>
            )}
            {act.supplier && (
              <div>
                <dt className="text-xs text-bambu-gray">{t('spareParts.act.supplier')}</dt>
                <dd className="text-white">{act.supplier}</dd>
              </div>
            )}
            {act.recipient && (
              <div>
                <dt className="text-xs text-bambu-gray">{t('spareParts.act.recipient')}</dt>
                <dd className="text-white">{act.recipient}</dd>
              </div>
            )}
            {act.amount !== null && (
              <div>
                <dt className="text-xs text-bambu-gray">{t('spareParts.act.amount')}</dt>
                <dd className="text-white tabular-nums">{formatMoney(act.amount, currency)}</dd>
              </div>
            )}
            {act.note && (
              <div className="sm:col-span-2">
                <dt className="text-xs text-bambu-gray">{t('spareParts.act.note')}</dt>
                <dd className="whitespace-pre-wrap text-white">{act.note}</dd>
              </div>
            )}
          </dl>

          {(act.reverses_act_id !== null || act.reversed_by_id !== null) && (
            <p className="text-sm text-bambu-gray">
              {act.reverses_act_id !== null && (
                <>
                  {t('spareParts.act.reverses')}{' '}
                  <button type="button" onClick={() => open(act.reverses_act_id!)} className="text-bambu-green hover:underline">
                    {act.reverses_code}
                  </button>
                </>
              )}
              {act.reversed_by_id !== null && (
                <>
                  {t('spareParts.act.reversedBy')}{' '}
                  <button type="button" onClick={() => open(act.reversed_by_id!)} className="text-bambu-green hover:underline">
                    {act.reversed_by_code}
                  </button>
                </>
              )}
            </p>
          )}

          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                  <th className="px-3 py-2 font-medium">{t('spareParts.act.item')}</th>
                  <th className="px-3 py-2 font-medium">{t('spareParts.act.part')}</th>
                  <th className="px-3 py-2 font-medium">{t('spareParts.act.batch')}</th>
                  <th className="px-3 py-2 font-medium text-right">{t('spareParts.act.quantity')}</th>
                  <th className="px-3 py-2 font-medium text-right">{t('spareParts.act.lineAmount')}</th>
                </tr>
              </thead>
              <tbody>
                {act.lines.map((line) => (
                  <tr key={line.id} data-testid={`spare-part-act-line-${line.id}`} className="border-b border-bambu-dark-tertiary/50">
                    <td className="px-3 py-2">
                      <Link to={`/maintenance/spare-parts/items/${line.item_id}`} className="text-white hover:text-bambu-green">
                        {line.item_name}
                      </Link>
                    </td>
                    <td className="px-3 py-2 text-bambu-gray">
                      {line.instance_code ?? '–'}
                      {line.condition && <span className="ml-1 text-xs">{t(`spareParts.instanceState.${line.condition}`)}</span>}
                    </td>
                    <td className="px-3 py-2 text-bambu-gray">
                      {line.batch_received_at ? formatDateOnly(line.batch_received_at, undefined, dateFormat) : '–'}
                    </td>
                    <td className={`px-3 py-2 text-right tabular-nums ${line.quantity < 0 ? 'text-red-400' : 'text-white'}`}>
                      {line.quantity > 0 ? '+' : ''}
                      {formatQuantity(line.quantity)} {line.unit}
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums text-bambu-gray">
                      {line.amount !== null ? formatMoney(line.amount, currency) : '–'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {canReverse &&
            (reversing ? (
              <div className="space-y-2 rounded-lg border border-bambu-dark-tertiary p-3">
                <label htmlFor="act-reverse-note" className="block text-xs text-bambu-gray">{t('spareParts.act.reverseNote')}</label>
                <textarea
                  id="act-reverse-note"
                  rows={2}
                  maxLength={4000}
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  className={DOWNTIME_FIELD}
                />
                <p className="text-xs text-bambu-gray">{t('spareParts.act.reverseHint')}</p>
                <div className="flex justify-end gap-2">
                  <Button type="button" variant="secondary" onClick={() => setReversing(false)} disabled={reverse.isPending}>
                    {t('common.cancel')}
                  </Button>
                  <Button type="button" variant="danger" onClick={() => reverse.mutate()} disabled={reverse.isPending}>
                    {t('spareParts.act.reverseConfirm')}
                  </Button>
                </div>
              </div>
            ) : (
              <div className="flex justify-end">
                <Button type="button" variant="secondary" onClick={() => setReversing(true)}>
                  <Undo2 className="w-4 h-4" />
                  {t('spareParts.act.reverse')}
                </Button>
              </div>
            ))}
          {error && (
            <p role="alert" className="text-sm text-red-400">
              {error}
            </p>
          )}
        </div>
      )}
    </Modal>
  );
}
