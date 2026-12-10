/**
 * A downtime record's parts, through the stock: the lines of the acts linked to the record — what
 * went on the printer, what was written off for the repair, a reversed act marked so — and the
 * cost the server counts (a reversed act counts nothing). «Install» and «Write off for a repair»
 * act for the record's printer and the record. The parts noted before the stock stay as history:
 * read, and removable to correct the record, never added to.
 */
import { useState } from 'react';
import { Link } from 'react-router';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { PackageMinus, Trash2, Wrench } from 'lucide-react';
import { api, type DowntimeRecordDetail } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatMoney } from '../../utils/currency';
import { Button } from '../Button';
import { ActModal } from '../spare-parts/ActModal';
import { InstallModal } from '../spare-parts/InstallModal';
import { WriteOffModal } from '../spare-parts/WriteOffModal';
import { formatQuantity } from '../spare-parts/stockFormat';

interface Props {
  record: DowntimeRecordDetail;
  /** `maintenance:update` and `spare_parts:update`. */
  canEdit: boolean;
  onChanged: (record: DowntimeRecordDetail) => void;
  /** The record is read again after a stock write. */
  onStockChanged: () => void;
}

export function RecordStockActs({ record, canEdit, onChanged, onStockChanged }: Props) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { data: settings } = useUiPreferences();
  const currency = settings?.currency;
  const [installing, setInstalling] = useState(false);
  const [writingOff, setWritingOff] = useState(false);
  const [openAct, setOpenAct] = useState<number | null>(null);

  const removeNoted = useMutation({
    mutationFn: (partId: number) => api.removeDowntimeUsedPart(record.id, partId),
    onSuccess: onChanged,
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  return (
    <section className="space-y-3" data-testid="downtime-parts">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold text-white">{t('downtime.parts.title')}</h2>
        {canEdit && record.printer_id !== null && (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" onClick={() => setWritingOff(true)}>
              <PackageMinus className="w-4 h-4" />
              {t('downtime.parts.writeOffRepair')}
            </Button>
            <Button size="sm" onClick={() => setInstalling(true)}>
              <Wrench className="w-4 h-4" />
              {t('downtime.parts.install')}
            </Button>
          </div>
        )}
      </div>

      {record.acts.length === 0 && record.parts.length === 0 ? (
        <p className="text-sm text-bambu-gray">{t('downtime.parts.none')}</p>
      ) : (
        record.acts.length > 0 && (
          <ul className="divide-y divide-bambu-dark-tertiary/50 text-sm">
            {record.acts.map((line) => (
              <li
                key={line.id}
                data-testid={`record-stock-line-${line.id}`}
                className={`flex flex-wrap items-center gap-x-3 gap-y-1 py-1.5 ${line.reversed ? 'opacity-60' : ''}`}
              >
                <button type="button" onClick={() => setOpenAct(line.act_id)} className="text-bambu-green hover:underline">
                  {line.act_code}
                </button>
                <span className="text-xs text-bambu-gray">{t(`spareParts.actKind.${line.act_kind}`)}</span>
                <Link
                  to={`/maintenance/spare-parts/items/${line.item_id}`}
                  className={`text-white hover:text-bambu-green ${line.reversed ? 'line-through' : ''}`}
                >
                  {line.item_name}
                </Link>
                {line.instance_code && <span className="text-bambu-gray">{line.instance_code}</span>}
                <span className="text-bambu-gray tabular-nums">
                  {formatQuantity(Math.abs(line.quantity))} {line.unit}
                </span>
                {line.amount !== null && (
                  <span className="ml-auto text-bambu-gray tabular-nums">{formatMoney(Math.abs(line.amount), currency)}</span>
                )}
                {line.reversed && <span className="text-xs text-amber-400">{t('downtime.parts.reversed')}</span>}
              </li>
            ))}
          </ul>
        )
      )}
      {record.acts.length > 0 && (
        <p className="flex justify-between border-t border-bambu-dark-tertiary pt-2 text-sm">
          <span className="text-bambu-gray">{t('downtime.parts.cost')}</span>
          <span data-testid="record-parts-cost" className="font-medium text-white tabular-nums">
            {formatMoney(record.parts_cost, currency)}
          </span>
        </p>
      )}

      {record.parts.length > 0 && (
        <div className="space-y-1">
          <h3 className="text-xs uppercase tracking-wide text-bambu-gray">{t('downtime.parts.noted')}</h3>
          <ul className="divide-y divide-bambu-dark-tertiary/50 text-sm">
            {record.parts.map((part) => (
              <li key={part.id} data-testid={`used-part-${part.id}`} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-1.5">
                <span className="text-white">{part.item_name}</span>
                <span className="text-bambu-gray tabular-nums">
                  {part.quantity} {part.unit}
                </span>
                {part.note && <span className="min-w-0 flex-1 break-words text-bambu-gray">{part.note}</span>}
                {canEdit && (
                  <button
                    type="button"
                    onClick={() => removeNoted.mutate(part.id)}
                    disabled={removeNoted.isPending}
                    aria-label={t('downtime.parts.remove', { name: part.item_name })}
                    data-hint={t('downtime.parts.remove', { name: part.item_name })}
                    className="ml-auto rounded p-1.5 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-red-400 disabled:opacity-50"
                  >
                    <Trash2 className="w-4 h-4" />
                  </button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {installing && record.printer_id !== null && (
        <InstallModal
          printerId={record.printer_id}
          printerModel={record.printer_model}
          downtimeRecordId={record.id}
          onClose={() => setInstalling(false)}
          onDone={onStockChanged}
        />
      )}
      {writingOff && (
        <WriteOffModal
          record={{ id: record.id, printerModel: record.printer_model }}
          onClose={() => setWritingOff(false)}
          onDone={onStockChanged}
        />
      )}
      {openAct !== null && <ActModal key={openAct} actId={openAct} onClose={() => setOpenAct(null)} />}
    </section>
  );
}
