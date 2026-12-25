import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ClipboardCheck } from 'lucide-react';
import { api, ApiError, type OrderPartRecount } from '../../api/client';
import { Modal } from '../Modal';
import { Button } from '../Button';
import { invalidateOrderViews } from '../../utils/queryInvalidation';

export interface RecountDoor { orderId: number; lineId: number; product: string; onChanged?: () => void; onStock?: () => void }

export function OrderPartRecountDialog({ door, onClose }: { door: RecountDoor; onClose: () => void }) {
  const { t } = useTranslation();
  const client = useQueryClient();
  // Never opened on a kept read: «Stock & issue» moves the balance between two counts, and
  // the old one would ask for a write-off that is already done.
  const query = useQuery({ queryKey: ['order-part-recount', door.orderId, door.lineId], gcTime: 0,
    queryFn: () => api.getOrderPartRecount(door.orderId, door.lineId), refetchOnWindowFocus: false });
  const [draft, setDraft] = useState<{ base: OrderPartRecount; values: Record<number, string> }>();
  const [reason, setReason] = useState('');
  const [wholeBox, setWholeBox] = useState(false);
  const [review, setReview] = useState(false);
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const confirmRef = useRef<HTMLInputElement>(null);
  useEffect(() => { if (review) confirmRef.current?.focus(); }, [review]);
  const base = draft?.base ?? query.data;
  const box = wholeBox ? base?.box : null;
  type Part = OrderPartRecount['parts'][number];
  const book = (p: Part) => box?.book ?? p.book;
  const actual = (p: Part) => draft?.values[p.part_id] ?? String(book(p));
  const numeric = !!base?.parts.length && base.parts.every(p => /^\d+$/.test(actual(p)) && Number(actual(p)) <= 1_000_000);
  const loose = box && numeric ? Number(actual(base.parts[0])) - box.held : null;
  const valid = numeric && (loose === null || loose >= 0);
  const changes = base?.parts.filter(p => Number(actual(p)) !== book(p)) ?? [];
  const reversing = !!base?.parts.some(p => p.adjustment !== 0) && base.parts.every(p =>
    p.adjustment + Number(actual(p)) - p.book === 0);
  const sharedReversal = base?.blocked === 'order_recount_shared' && reversing;
  function selectScope(next: boolean) {
    setWholeBox(next);
    setDraft(base && { base, values: {} });
    setReview(false); setAck(false);
  }
  function change(id: number, value: string) {
    if (!base) return;
    setDraft({ base, values: { ...(draft?.values ?? {}), [id]: value } });
    setReview(false); setAck(false); setError(undefined);
  }
  async function save() {
    if (!base || !valid || !changes.length || !reason.trim() || !ack || !review) return;
    setBusy(true); setError(undefined);
    try {
      await api.recountOrderParts(door.orderId, door.lineId, { expected_token: base.token, reason: reason.trim(),
        ...(box ? { whole_box: true } : {}),
        parts: changes.map(p => ({ part_id: p.part_id, actual: Number(actual(p)) })) });
      invalidateOrderViews(client, { orderId: door.orderId });
      await Promise.all([
        client.invalidateQueries({ queryKey: ['project', door.orderId] }),
        client.invalidateQueries({ queryKey: ['project-plan', door.orderId] }),
      ]);
      door.onChanged?.();
      await client.invalidateQueries({ queryKey: ['order-part-recount', door.orderId] });
      onClose();
    } catch (e) {
      const code = e instanceof ApiError ? e.code : undefined;
      const known = ['order_recount_changed', 'order_recount_closed', 'order_recount_shared', 'order_recount_received', 'submission_pending'];
      setError(t(code && known.includes(code) ? `orderRecount.errors.${code}` : 'orderRecount.failed'));
      setReview(false); setAck(false);
    } finally { setBusy(false); }
  }
  return <Modal title={t('orderRecount.title')} icon={<ClipboardCheck className="h-5 w-5" />} size="3xl"
    onClose={() => { if (!busy) onClose(); }} footer={<div className="flex flex-wrap justify-end gap-2">
      <Button variant="secondary" disabled={busy} onClick={onClose}>{t('common.cancel')}</Button>
      {review ? <Button disabled={busy || !ack} onClick={() => void save()}>{t('orderRecount.confirm')}</Button>
        : <Button disabled={busy || !valid || !changes.length || !reason.trim() || (!!base?.blocked && !sharedReversal) || query.isError} onClick={() => setReview(true)}>{t('orderRecount.review')}</Button>}
    </div>}>
    <div className="p-4 space-y-4 text-white">
      <h3 className="font-semibold break-words">{door.product}</h3>
      {base?.box && !base.blocked && <fieldset className="flex flex-wrap gap-2" disabled={busy || !!error}>
        <legend className="mb-2 text-sm font-medium">{t('orderRecount.countScope')}</legend>
        {[false, true].map(all => <label key={String(all)} className={`flex items-center gap-2 rounded-lg border p-3 cursor-pointer text-sm ${wholeBox === all ? 'border-bambu-green bg-bambu-green/10' : 'border-bambu-dark-tertiary'}`}>
          <input type="radio" name="recount-scope" checked={wholeBox === all} onChange={() => selectScope(all)} />
          {t(all ? 'orderRecount.wholeBox' : 'orderRecount.loose')}
          <strong className="tabular-nums">{all ? base.box?.book : base.parts[0].book}</strong>
        </label>)}
      </fieldset>}
      <div className="rounded-lg border border-bambu-green/40 bg-bambu-green/5 p-3 text-sm space-y-2">
        {box ? <><p>{t('orderRecount.boxHelp', { held: box.held, loose: box.book - box.held })}</p>
          {box.reserved > 0 && <p className="font-medium">{t('orderRecount.boxReserved', { count: box.reserved })}</p>}</>
          : <><p>{t('orderRecount.help')}</p><p>{t('orderRecount.scope')}</p></>}
        <p>{t('orderRecount.history')}</p>
      </div>
      {query.isPending && <p>{t('common.loading')}</p>}
      {(query.isError || error || base?.blocked) && <div role="alert" className="rounded-lg border border-amber-500/50 p-3 text-sm space-y-2">
        <p>{error ?? (base?.blocked ? t(`orderRecount.errors.${base.blocked}`) : t('orderRecount.failed'))}</p>
        {base?.blocked === 'order_recount_shared' && base.parts.some(p => p.adjustment !== 0) &&
          <Button size="sm" variant="secondary" disabled={busy} onClick={() => {
            setDraft({ base, values: Object.fromEntries(base.parts.map(p => [p.part_id, String(p.book - p.adjustment)])) });
            setReview(false); setAck(false); setError(undefined);
          }}>{t('orderRecount.reverse')}</Button>}
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => { setWholeBox(false); setDraft(undefined); setReview(false); setAck(false); setError(undefined); void query.refetch(); }}>{t('orderRecount.reload')}</Button>
      </div>}
      {base && <div className="space-y-3">{base.parts.map(p => <div key={p.part_id} className="rounded-lg border border-bambu-dark-tertiary p-3 space-y-2">
        <p className="font-medium break-words">{p.name}</p>
        <div className="flex flex-wrap items-end gap-x-5 gap-y-2 text-sm">
          <p>{t('orderRecount.book')}: <strong className="tabular-nums">{book(p)}</strong></p>
          <label className="flex flex-col gap-1">{t('orderRecount.actual')}
            <input aria-label={`${t('orderRecount.actual')}: ${p.name}`} type="number" min={0} max={1_000_000} step={1}
              className="w-32 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2 tabular-nums"
              value={actual(p)} disabled={busy || !!base.blocked}
              onChange={e => change(p.part_id, e.target.value)} />
          </label>
          <p className="tabular-nums">{t('orderRecount.difference')}: <strong>{numeric ? (Number(actual(p)) - book(p) > 0 ? '+' : '') + (Number(actual(p)) - book(p)) : '–'}</strong></p>
        </div>
        {!box && <p className="text-xs text-bambu-gray">{t('orderRecount.protected', { count: p.protected })}</p>}
        {box && loose !== null && (loose < 0
          ? <div role="alert" className="space-y-2 text-sm text-amber-700 dark:text-amber-400">
            <p>{t('orderRecount.belowHeld', { held: box.held, shortage: -loose })}</p>
            {door.onStock && <Button size="sm" variant="secondary" onClick={door.onStock}>{t('orderRecount.openStock')}</Button>}
          </div>
          : <p className="text-sm tabular-nums">{t('orderRecount.boxResult', { held: box.held, before: p.book, after: loose })}</p>)}
      </div>)}</div>}
      <label className="block space-y-1 text-sm">{t('orderRecount.reason')}
        <textarea rows={2} maxLength={1000} value={reason} disabled={busy} className="block w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2"
          onChange={e => { setReason(e.target.value); setReview(false); setAck(false); }} />
      </label>
      {review && <div className="rounded-lg border border-amber-500/50 bg-amber-500/5 p-3 space-y-3 text-sm">
        <ul className="space-y-1">{changes.map(p => <li key={p.part_id} className="break-words">{p.name}: <strong>{book(p)} → {actual(p)}</strong></li>)}</ul>
        <p>{t('orderRecount.next')}</p>
        <label className="flex items-start gap-2"><input ref={confirmRef} type="checkbox" checked={ack} disabled={busy} onChange={e => setAck(e.target.checked)} /><span>{t('orderRecount.ack')}</span></label>
      </div>}
    </div>
  </Modal>;
}
