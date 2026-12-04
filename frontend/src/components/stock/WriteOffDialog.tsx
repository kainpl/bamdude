import { useEffect, useId, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { FileText, Loader2 } from 'lucide-react';
import { api, ApiError } from '../../api/client';
import type { StockChangedRow, WriteOffBody, WriteOffCreated } from '../../api/client';
import { invalidateStock } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { WorkshopDialog } from '../workshop/WorkshopDialog';
import { WorkshopField, WorkshopFormGrid } from '../workshop/WorkshopFormGrid';
import { StockPicker } from './StockPicker';
import { applyChangedRows, qtyValid } from './stockPick';
import type { PickedRow } from './stockPick';

const FIELD_CLASS =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:outline-none';
const NOTE_MAX = 500;

/** «Акт оформлено» — the act's code, «Close» and «Open». */
function WriteOffDone({ created, onClose }: { created: WriteOffCreated; onClose: () => void }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const openId = useId();
  useEffect(() => {
    document.getElementById(openId)?.focus();
  }, [openId]);
  return (
    <WorkshopDialog
      onClose={onClose}
      title={t('stock.writeOff.createdTitle')}
      subtitle={t('stock.writeOff.created', { code: created.code })}
      size="sm"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            {t('common.close')}
          </Button>
          <Button
            id={openId}
            onClick={() => {
              onClose();
              navigate(`/stock/write-offs/${created.id}`);
            }}
          >
            <FileText className="w-4 h-4" />
            {t('stock.writeOff.open')}
          </Button>
        </>
      }
    >
      <p className="text-sm text-bambu-gray-light">{t('stock.writeOff.createdBody', { count: created.units })}</p>
    </WorkshopDialog>
  );
}

/**
 * «Списати» (spec workshop-write-offs-and-manual-issue, items 12–17, 22): tick finished goods
 * and loose parts — a whole product ticks all its rows, each at everything there — say why
 * once, and they leave the stock for good under one act `WO-…`. Reserves are untouched.
 *
 * ⚠️ All or nothing: a shelf that changed since the picker read it refuses the whole request;
 * the dialog stays open with the draft, marks the changed rows and takes their new figures.
 */
export function WriteOffDialog({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const uid = useId();
  const noteId = `${uid}-note`;
  const formId = `${uid}-form`;
  const [selection, setSelection] = useState<Map<string, PickedRow>>(new Map());
  const [changed, setChanged] = useState<Map<string, StockChangedRow>>(new Map());
  const [note, setNote] = useState('');
  const [created, setCreated] = useState<WriteOffCreated | null>(null);
  const sent = useRef(false);

  const save = useMutation({
    mutationFn: (body: WriteOffBody) => api.createWriteOff(body),
    onSuccess: (result) => {
      invalidateStock(queryClient);
      void queryClient.invalidateQueries({ queryKey: ['stock-write-offs'] });
      setCreated(result);
    },
    onError: (error) => {
      sent.current = false;
      if (error instanceof ApiError && error.code === 'stock_changed' && error.stockRows) {
        const after = applyChangedRows(selection, error.stockRows, 'write_off');
        setSelection(after.selection);
        setChanged(after.changed);
      }
      invalidateStock(queryClient);
      void queryClient.invalidateQueries({ queryKey: ['stock-pickable'] });
    },
  });
  const pending = save.isPending;

  const rows = [...selection.values()];
  const noteOk = note.trim() !== '';
  const why =
    rows.length === 0
      ? t('stock.batch.noneYet')
      : !rows.every(qtyValid)
        ? t('stock.batch.qtyInvalid')
        : !noteOk
          ? t('stock.writeOff.noteRequired')
          : null;
  const canSubmit = !pending && why == null;

  const submit = () => {
    if (sent.current || !canSubmit) return;
    sent.current = true;
    save.mutate({
      note: note.trim(),
      lines: rows.map((row) => ({
        ...(row.kind === 'item' ? { item_id: row.id } : { part_id: row.id }),
        qty: row.qty as number,
        expected: row.expected,
      })),
    });
  };
  const close = () => {
    if (!sent.current) onClose();
  };

  if (created) return <WriteOffDone created={created} onClose={onClose} />;

  return (
    <WorkshopDialog
      size="lg"
      onClose={close}
      title={t('stock.writeOff.title')}
      subtitle={t('stock.writeOff.subtitle')}
      pending={pending}
      error={save.isError ? (save.error as Error).message : undefined}
      footer={
        <>
          <Button type="button" variant="secondary" onClick={close} disabled={pending}>
            {t('common.cancel')}
          </Button>
          <Button
            type="submit"
            form={formId}
            disabled={!canSubmit}
            aria-describedby={why ? `${uid}-why` : undefined}
            data-testid="write-off-submit"
          >
            {pending && <Loader2 className="w-4 h-4 animate-spin" />}
            {t('stock.writeOff.submit')}
          </Button>
        </>
      }
    >
      <form
        id={formId}
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <WorkshopFormGrid>
          <StockPicker
            purpose="write_off"
            selection={selection}
            onChange={setSelection}
            defaultQty="free"
            changed={changed}
            disabled={pending}
          />
          <WorkshopField label={t('stock.writeOff.note')} htmlFor={noteId} full>
            <input
              id={noteId}
              type="text"
              maxLength={NOTE_MAX}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={t('stock.writeOff.notePlaceholder')}
              className={FIELD_CLASS}
            />
          </WorkshopField>
        </WorkshopFormGrid>
        {why && (
          <p id={`${uid}-why`} className="mb-2 text-sm text-bambu-gray">
            {why}
          </p>
        )}
        <p className="text-xs text-bambu-gray">{t('stock.writeOff.hint')}</p>
      </form>
    </WorkshopDialog>
  );
}
