/**
 * Parts out of the stock. From an item's page: an issue says to whom and why, a loss its reason;
 * a repair (a consumable only — a part installed in a printer goes on by an installation) may
 * name the printer. From a downtime record: a repair for the record, the item picked here. A
 * consumable goes by quantity, oldest batch first on the server; a part installed in a printer by
 * ticking the parts on the shelf, never one on a printer. A shortage the server finds says how
 * much there is.
 */
import { comparePrinterNames } from '../../utils/printerLabel';
import { useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { PackageMinus } from 'lucide-react';
import { api, ApiError, type SparePartItem, type SparePartItemStock, type SparePartWriteOff } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { Select } from '../Select';
import { DOWNTIME_FIELD } from '../downtime/causes';
import { ItemPicker } from './ItemPicker';
import { formatQuantity } from './stockFormat';

const LABEL = 'block text-xs text-bambu-gray';
type Kind = SparePartWriteOff['kind'];

export function WriteOffModal({
  stock: givenStock,
  record,
  onClose,
  onDone,
}: {
  /** The item's page: its stock. */
  stock?: SparePartItemStock;
  /** A downtime record: a repair for it, the item picked in the dialog. */
  record?: { id: number; printerModel: string | null };
  onClose: () => void;
  onDone?: () => void;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [picked, setPicked] = useState<SparePartItem | null>(null);
  const { data: pickedStock } = useQuery({
    queryKey: ['spare-parts', 'item-stock', picked?.id],
    queryFn: () => api.getSparePartItemStock(picked!.id),
    enabled: !givenStock && !!picked && !picked.installable,
  });
  const stock = givenStock ?? (picked && !picked.installable ? pickedStock : undefined);
  const installable = stock?.item.installable === true;
  const kinds: Kind[] = record ? ['repair'] : installable ? ['issue', 'loss'] : ['repair', 'issue', 'loss'];
  const [kind, setKind] = useState<Kind>(kinds[0]);
  const [quantity, setQuantity] = useState('');
  const [chosen, setChosen] = useState<number[]>([]);
  const [recipient, setRecipient] = useState('');
  const [note, setNote] = useState('');
  const [printerId, setPrinterId] = useState('');
  const [error, setError] = useState<string | null>(null);

  const { data: printers } = useQuery({ queryKey: ['printers'], queryFn: api.getPrinters, enabled: kind === 'repair' && !record });
  const sortedPrinters = [...(printers ?? [])].sort((a, b) => comparePrinterNames(a.name, b.name));
  const onShelf = (stock?.instances ?? []).filter((instance) => instance.state === 'new' || instance.state === 'used');

  const save = useMutation({
    mutationFn: () =>
      api.writeOffSpareParts({
        kind,
        recipient: kind === 'issue' ? recipient.trim() : null,
        note: note.trim() || null,
        printer_id: !record && kind === 'repair' && printerId ? Number(printerId) : null,
        downtime_record_id: record?.id ?? null,
        lines: [installable ? { item_id: stock!.item.id, instance_ids: chosen } : { item_id: stock!.item.id, quantity: Number(quantity) }],
      }),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
      showToast(t('spareParts.writeOff.saved', { code: result.acts[0].code }), 'success');
      onDone?.();
      onClose();
    },
    onError: (e: Error) => {
      if (e instanceof ApiError && e.code === 'not_enough_stock' && e.available) {
        setError(t('spareParts.writeOff.notEnough', { quantity: formatQuantity(e.available.quantity), unit: e.available.unit }));
        return;
      }
      setError(e.message);
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    let problem: string | null = null;
    if (!stock) problem = picked?.installable ? 'useInstall' : 'chooseItem';
    else if (installable) {
      if (chosen.length === 0) problem = 'choosePart';
    } else {
      const amount = Number(quantity);
      if (!quantity.trim() || !Number.isFinite(amount) || amount <= 0) problem = 'quantityAboveZero';
    }
    if (!problem && kind === 'issue' && !recipient.trim()) problem = 'recipientRequired';
    if (!problem && kind !== 'repair' && !note.trim()) problem = kind === 'loss' ? 'reasonRequired' : 'whyRequired';
    if (problem) {
      setError(t(`spareParts.writeOff.${problem}`));
      return;
    }
    setError(null);
    save.mutate();
  };

  return (
    <Modal bodyClassName="p-4"
      title={stock ? t('spareParts.writeOff.title', { name: stock.item.name }) : t('spareParts.writeOff.titleRepair')}
      icon={<PackageMinus className="w-5 h-5 text-bambu-green" />}
      onClose={onClose}
      size="lg"
    >
      <form className="space-y-4" onSubmit={submit} noValidate>
        {!givenStock && (
          <>
            <ItemPicker printerModel={record?.printerModel ?? null} chosen={picked} onChoose={setPicked} disabled={save.isPending} />
            {picked?.installable && (
              <p role="status" className="text-sm text-amber-700 dark:text-amber-300">{t('spareParts.writeOff.useInstall')}</p>
            )}
          </>
        )}
        {!record && (
        <div className="space-y-1">
          <label htmlFor="write-off-kind" className={LABEL}>{t('spareParts.writeOff.kind')}</label>
          <Select id="write-off-kind" value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
            {kinds.map((value) => (
              <option key={value} value={value}>{t(`spareParts.writeOff.kinds.${value}`)}</option>
            ))}
          </Select>
        </div>
        )}

        {!stock ? null : installable ? (
          onShelf.length === 0 ? (
            <p className="text-sm text-bambu-gray">{t('spareParts.writeOff.nothingOnShelf')}</p>
          ) : (
            <fieldset className="space-y-1">
              <legend className={LABEL}>{t('spareParts.writeOff.parts')}</legend>
              <ul className="space-y-1">
                {onShelf.map((instance) => (
                  <li key={instance.id}>
                    <label className="flex items-center gap-2 text-sm text-white">
                      <input
                        type="checkbox"
                        className="accent-bambu-green"
                        checked={chosen.includes(instance.id)}
                        onChange={(e) =>
                          setChosen((list) => (e.target.checked ? [...list, instance.id] : list.filter((id) => id !== instance.id)))
                        }
                      />
                      {instance.code}
                      {instance.label && <span className="text-bambu-gray">{instance.label}</span>}
                      <span className="text-xs text-bambu-gray">{t(`spareParts.instanceState.${instance.state}`)}</span>
                    </label>
                  </li>
                ))}
              </ul>
            </fieldset>
          )
        ) : (
          <div className="space-y-1">
            <label htmlFor="write-off-quantity" className={LABEL}>{t('spareParts.writeOff.quantity')}</label>
            <div className="flex items-center gap-1.5">
              <input
                id="write-off-quantity"
                type="number"
                min={0}
                step="any"
                value={quantity}
                onChange={(e) => setQuantity(e.target.value)}
                className={`${DOWNTIME_FIELD} w-32`}
              />
              <span className="text-xs text-bambu-gray">
                {stock.item.unit} · {t('spareParts.writeOff.inStock', { quantity: formatQuantity(stock.new), unit: stock.item.unit })}
              </span>
            </div>
          </div>
        )}

        {kind === 'issue' && (
          <div className="space-y-1">
            <label htmlFor="write-off-recipient" className={LABEL}>{t('spareParts.writeOff.recipient')}</label>
            <input
              id="write-off-recipient"
              type="text"
              maxLength={200}
              value={recipient}
              onChange={(e) => setRecipient(e.target.value)}
              className={DOWNTIME_FIELD}
            />
          </div>
        )}
        {kind === 'repair' && !record && (
          <div className="space-y-1">
            <label htmlFor="write-off-printer" className={LABEL}>{t('spareParts.writeOff.printer')}</label>
            <Select id="write-off-printer" value={printerId} onChange={(e) => setPrinterId(e.target.value)}>
              <option value="">{t('spareParts.writeOff.noPrinter')}</option>
              {sortedPrinters.map((printer) => (
                <option key={printer.id} value={printer.id}>{printer.name}</option>
              ))}
            </Select>
          </div>
        )}
        <div className="space-y-1">
          <label htmlFor="write-off-note" className={LABEL}>
            {t(kind === 'loss' ? 'spareParts.writeOff.reason' : kind === 'issue' ? 'spareParts.writeOff.why' : 'spareParts.writeOff.note')}
          </label>
          <textarea id="write-off-note" rows={2} maxLength={4000} value={note} onChange={(e) => setNote(e.target.value)} className={DOWNTIME_FIELD} />
        </div>

        {error && (
          <p role="alert" className="text-sm text-red-400">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose} disabled={save.isPending}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" variant="danger" disabled={save.isPending}>
            {t('spareParts.writeOff.save')}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
