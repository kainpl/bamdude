/**
 * The spare parts used in a repair: a catalog item, a quantity and a note.
 * Stage A records the use only — no stock moves, no money. The quantity is
 * checked here before it is sent; the server checks it again.
 */
import { useState, type FormEvent } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Plus, Trash2 } from 'lucide-react';
import { api, type DowntimeRecordDetail, type SparePartItem } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { Button } from '../Button';
import { ItemPicker } from '../spare-parts/ItemPicker';
import { DOWNTIME_FIELD } from './causes';

interface Props {
  record: DowntimeRecordDetail;
  canEdit: boolean;
  onChanged: (record: DowntimeRecordDetail) => void;
}

export function UsedPartsEditor({ record, canEdit, onChanged }: Props) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const [chosen, setChosen] = useState<SparePartItem | null>(null);
  const [quantity, setQuantity] = useState('1');
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | null>(null);

  const add = useMutation({
    mutationFn: () =>
      api.addDowntimeUsedPart(record.id, { item_id: chosen!.id, quantity: Number(quantity), note: note.trim() || null }),
    onSuccess: (next) => {
      setChosen(null);
      setQuantity('1');
      setNote('');
      onChanged(next);
      showToast(t('downtime.parts.added'), 'success');
    },
    onError: (e: Error) => setError(e.message),
  });
  const remove = useMutation({
    mutationFn: (partId: number) => api.removeDowntimeUsedPart(record.id, partId),
    onSuccess: onChanged,
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!chosen) {
      setError(t('downtime.parts.chooseFirst'));
      return;
    }
    const amount = Number(quantity);
    if (!Number.isFinite(amount) || amount <= 0) {
      setError(t('downtime.parts.quantityAboveZero'));
      return;
    }
    setError(null);
    add.mutate();
  };

  return (
    <section className="space-y-3" data-testid="downtime-parts">
      <h2 className="text-lg font-semibold text-white">{t('downtime.parts.title')}</h2>
      {record.parts.length === 0 ? (
        <p className="text-sm text-bambu-gray">{t('downtime.parts.none')}</p>
      ) : (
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
                  onClick={() => remove.mutate(part.id)}
                  disabled={remove.isPending}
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
      )}

      {canEdit && (
        <form className="space-y-3 rounded-lg border border-bambu-dark-tertiary p-3" onSubmit={submit}>
          <ItemPicker printerModel={record.printer_model} chosen={chosen} onChoose={setChosen} disabled={add.isPending} />
          <div className="flex flex-wrap items-end gap-2">
            <div className="space-y-1">
              <label htmlFor="used-part-quantity" className="block text-xs text-bambu-gray">{t('downtime.parts.quantity')}</label>
              <div className="flex items-center gap-1.5">
                <div className="w-24">
                  <input
                    id="used-part-quantity"
                    type="number"
                    min={0}
                    step="any"
                    value={quantity}
                    onChange={(e) => setQuantity(e.target.value)}
                    className={DOWNTIME_FIELD}
                  />
                </div>
                {chosen && <span className="text-xs text-bambu-gray">{chosen.unit}</span>}
              </div>
            </div>
            <div className="min-w-[10rem] flex-1 space-y-1">
              <label htmlFor="used-part-note" className="block text-xs text-bambu-gray">{t('downtime.parts.note')}</label>
              <input id="used-part-note" type="text" maxLength={255} value={note} onChange={(e) => setNote(e.target.value)} className={DOWNTIME_FIELD} />
            </div>
            <Button type="submit" size="sm" disabled={add.isPending}>
              <Plus className="w-4 h-4" />
              {t('downtime.parts.add')}
            </Button>
          </div>
          {error && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{error}</p>}
        </form>
      )}
    </section>
  );
}
