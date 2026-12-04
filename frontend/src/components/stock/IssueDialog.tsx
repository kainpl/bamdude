import { useId, useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';
import { api, ApiError } from '../../api/client';
import type { ManualIssueBody, StockChangedRow, StockItem } from '../../api/client';
import { invalidateStock } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { lineConfigLabel } from '../projects/lineConfigLabel';
import { WorkshopDialog } from '../workshop/WorkshopDialog';
import { WorkshopField, WorkshopFormGrid } from '../workshop/WorkshopFormGrid';
import { DispatchNoteCreated } from './DispatchNoteCreated';
import { IssueRecipientFields } from './IssueRecipient';
import { StockPicker } from './StockPicker';
import { applyChangedRows, pickKey, qtyValid } from './stockPick';
import type { PickedRow } from './stockPick';
import { useIssueRecipient } from './useIssueRecipient';

const FIELD_CLASS =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:outline-none';
const NOTE_MAX = 500;

/**
 * «Видати» (spec workshop-write-offs-and-manual-issue, items 18–19, 22): several finished-goods
 * positions and loose parts to one customer — one dispatch note `DN-…`, all rows or none. A
 * position held by hand may be issued «from the manual reservation» as a row of its own.
 *
 * Opened from a position, that position starts picked; a row whose quantity is left empty is
 * not sent. ⚠️ A shelf that changed since the picker read it refuses the whole request: the
 * dialog stays open with the draft and marks the changed rows.
 */
export function IssueDialog({ initialItem, onClose }: { initialItem?: StockItem; onClose: () => void }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const uid = useId();
  const ids = { form: `${uid}-form`, customer: `${uid}-customer`, waybill: `${uid}-waybill`, note: `${uid}-note` };
  const [selection, setSelection] = useState<Map<string, PickedRow>>(() => {
    const start = new Map<string, PickedRow>();
    if (initialItem && initialItem.available > 0) {
      const caption = lineConfigLabel(initialItem.configuration, 'product', t);
      start.set(pickKey('item', initialItem.id, false), {
        kind: 'item',
        id: initialItem.id,
        label: [initialItem.code, caption].filter(Boolean).join(' · '),
        productName: initialItem.product.name,
        qty: '',
        expected: initialItem.available,
        fromReserve: false,
      });
    }
    return start;
  });
  const [changed, setChanged] = useState<Map<string, StockChangedRow>>(new Map());
  const [note, setNote] = useState('');
  const recipient = useIssueRecipient();
  const [created, setCreated] = useState<{ id: number; code: string; units: number } | null>(null);
  const sent = useRef(false);

  const save = useMutation({
    mutationFn: (body: ManualIssueBody) => api.createManualIssue(body),
    onSuccess: (result) => {
      invalidateStock(queryClient);
      setCreated({ id: result.issue_id, code: result.issue_code, units: result.units });
    },
    onError: (error) => {
      sent.current = false;
      if (error instanceof ApiError && error.code === 'stock_changed' && error.stockRows) {
        const after = applyChangedRows(selection, error.stockRows, 'issue');
        setSelection(after.selection);
        setChanged(after.changed);
      }
      invalidateStock(queryClient);
      void queryClient.invalidateQueries({ queryKey: ['stock-pickable'] });
    },
  });
  const pending = save.isPending;

  const rows = [...selection.values()];
  const sending = rows.filter((row) => row.qty !== '');
  const why =
    recipient.customerId == null
      ? t('stock.move.customerRequired')
      : sending.length === 0
        ? t('stock.issue.noRows')
        : !sending.every(qtyValid)
          ? t('stock.batch.qtyInvalid')
          : null;
  const canSubmit = !pending && why == null;

  const submit = () => {
    if (sent.current || !canSubmit || recipient.customerId == null) return;
    sent.current = true;
    save.mutate({
      customer_id: recipient.customerId,
      recipient: recipient.recipient,
      waybill: recipient.waybill.trim() || null,
      ...(note.trim() ? { note: note.trim() } : {}),
      lines: sending.map((row) => ({
        ...(row.kind === 'item' ? { item_id: row.id } : { part_id: row.id }),
        qty: row.qty as number,
        expected: row.expected,
        ...(row.fromReserve ? { from_reserve: true } : {}),
      })),
    });
  };
  const close = () => {
    if (!sent.current) onClose();
  };

  if (created)
    return <DispatchNoteCreated id={created.id} code={created.code} units={created.units} fromOrder={false} onClose={onClose} />;

  return (
    <WorkshopDialog
      size="lg"
      onClose={close}
      title={t('stock.issue.title')}
      subtitle={t('stock.issue.subtitle')}
      pending={pending}
      error={save.isError ? (save.error as Error).message : undefined}
      footer={
        <>
          <Button type="button" variant="secondary" onClick={close} disabled={pending}>
            {t('common.cancel')}
          </Button>
          <Button
            type="submit"
            form={ids.form}
            disabled={!canSubmit}
            aria-describedby={why ? `${uid}-why` : undefined}
            data-testid="issue-submit"
          >
            {pending && <Loader2 className="w-4 h-4 animate-spin" />}
            {t('stock.issue.submit')}
          </Button>
        </>
      }
    >
      <form
        id={ids.form}
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <WorkshopFormGrid>
          <StockPicker
            purpose="issue"
            selection={selection}
            onChange={setSelection}
            defaultQty="empty"
            changed={changed}
            disabled={pending}
          />
          <IssueRecipientFields state={recipient} customerInputId={ids.customer} waybillInputId={ids.waybill} />
          <WorkshopField label={t('stock.move.note')} htmlFor={ids.note} full>
            <input
              id={ids.note}
              type="text"
              maxLength={NOTE_MAX}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={t('stock.move.placeholder.issue')}
              className={FIELD_CLASS}
            />
          </WorkshopField>
        </WorkshopFormGrid>
        {why && (
          <p id={`${uid}-why`} className="mb-2 text-sm text-bambu-gray">
            {why}
          </p>
        )}
        <p className="text-xs text-bambu-gray">{t('stock.issue.hint')}</p>
      </form>
    </WorkshopDialog>
  );
}
