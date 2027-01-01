import { useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, type NpOrigin, type NpDirectory } from '../api/client';
import { NumberInput } from './NumberInput';
import { Button } from './Button';

const field = 'block w-full rounded border border-bambu-gray/40 bg-bambu-dark p-2 text-sm text-white';
const blank: NpOrigin = { name: '', sender: '', contact: '', phone: '', city: '', address: '',
  kind: 'Warehouse', payer: 'Sender', payment: 'Cash', declared_per_unit: 1 };

type LookupProps = { kind: NpDirectory; parent?: string; value: string; choose: (ref: string) => void };

export function NpLookup({ kind, parent, value, choose }: LookupProps) {
  const { t } = useTranslation();
  const [term, setTerm] = useState('');
  const lookup = useMutation({
    mutationFn: (page: number) => api.npDirectory(kind, parent, term.trim(), page),
    retry: false,
  });
  return (
    <div className="space-y-1">
      <label>{t(`npOrigin.${kind}`)}
        <input value={term} className={field} maxLength={100}
          onChange={e => { setTerm(e.target.value); lookup.reset(); choose(''); }} />
      </label>
      <Button size="sm" variant="secondary" type="button" disabled={lookup.isPending || (kind === 'cities' && term.trim().length < 2)}
        onClick={() => { choose(''); lookup.mutate(1); }}>{t('npOrigin.search')}</Button>
      {lookup.isError && <p role="alert">{t('npOrigin.failed')}</p>}
      {lookup.data?.length === 0 && <p>{t('npOrigin.empty')}</p>}
      {!!lookup.data?.length && <select aria-label={t(`npOrigin.${kind}`)} className={field} value={value} onChange={e => choose(e.target.value)}>
        <option value="">{t('npOrigin.choose')}</option>
        {lookup.data.map(item => <option key={item.ref} value={item.ref}>{item.name}</option>)}
      </select>}
      {lookup.data?.length === 50 && <Button type="button" size="sm" variant="secondary"
        onClick={() => { choose(''); lookup.mutate((lookup.variables ?? 1) + 1); }}>{t('npOrigin.more')}</Button>}
    </div>
  );
}

export function Origins({ userId }: { userId: number }) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  const [form, setForm] = useState<NpOrigin | null>(null);
  const qc = useQueryClient();
  const status = useQuery({ queryKey: ['np-origins', userId], queryFn: () => api.npOrigins(), enabled: opened, retry: false, gcTime: 0 });
  const save = useMutation({
    mutationFn: api.saveNpOrigins, retry: false,
    onSuccess: result => { qc.setQueryData(['np-origins', userId], result); setForm(null); },
  });
  const keyInput = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [keyError, setKeyError] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [edited, setEdited] = useState(false);
  const check = useMutation({ mutationFn: () => api.checkNpKey(), retry: false, gcTime: 0 });
  const checked = check.data;
  const labels = {
    missing: t('npOrigin.off'), unreadable: t('npOrigin.unreadable'), denied: t('npOrigin.denied'),
    refused: t('npOrigin.refused'), unavailable: t('npOrigin.unavailable'),
  };
  function checkSavedKey() {
    if (busy || check.isPending) return;
    if (keyInput.current?.value.trim()) {
      setEdited(true);
      return;
    }
    setKeyError(false);
    check.mutate();
  }
  async function changeKey(remove: boolean) {
    if (!keyInput.current || busy || check.isPending) return;
    const key = keyInput.current.value.trim();
    keyInput.current.value = '';
    check.reset();
    setEdited(false);
    setBusy(true);
    setKeyError(false);
    try {
      if (remove) await api.removeNpKey();
      else await api.setNpKey(key);
      setRemoving(false);
      setForm(null);
      await status.refetch();
    } catch {
      setKeyError(true);
    } finally {
      setBusy(false);
    }
  }
  const list = status.data?.origins ?? [];
  const set = (patch: Partial<NpOrigin>) => setForm(prev => prev && { ...prev, ...patch });
  return (
    <details className="mt-4 space-y-3 rounded-lg border border-bambu-gray/30 p-4 text-sm"
      onToggle={e => {
        setOpened(e.currentTarget.open);
        if (!e.currentTarget.open) { check.reset(); setEdited(false); setRemoving(false); }
      }}>
      <summary className="cursor-pointer font-semibold">{t('npOrigin.title')}</summary>
      {status.isError && <p role="alert">{t('npOrigin.failed')}</p>}
      {opened && status.data && <fieldset className="flex flex-wrap items-center gap-2" disabled={busy || save.isPending || check.isPending}>
        <label className="grow">{t('npOrigin.key')}
          <input ref={keyInput} type="password" autoComplete="new-password" className={field}
            onChange={e => { setEdited(!!e.currentTarget.value.trim()); setKeyError(false); check.reset(); }}
            maxLength={256} />
        </label>
        <Button type="button" size="sm" disabled={busy}
          onClick={() => void changeKey(false)}>{t(status.data.configured ? 'npOrigin.replace' : 'npOrigin.saveKey')}</Button>
        {status.data.configured && !removing && <Button type="button" size="sm" variant="secondary"
          disabled={edited || check.isPending || status.isFetching} onClick={checkSavedKey}>
          {check.isPending ? t('npOrigin.checking') : t('npOrigin.check')}
        </Button>}
        {status.data.configured && (removing ? <>
          <Button type="button" size="sm" onClick={() => void changeKey(true)}>{t('npOrigin.confirm')}</Button>
          <Button type="button" size="sm" variant="secondary" onClick={() => setRemoving(false)}>{t('npOrigin.close')}</Button>
        </> : <Button type="button" size="sm" variant="secondary" onClick={() => setRemoving(true)}>{t('npOrigin.deleteKey')}</Button>)}
        <p className="w-full" role="status">{t(status.data.configured ? 'npOrigin.stored' : 'npOrigin.off')}</p>
        {status.data.configured && edited && <p className="w-full">{t('npOrigin.unsaved')}</p>}
        {status.data.configured && !edited && checked?.status === 'ok' && (
          <p role="status" className={checked.senders ? 'w-full text-bambu-green' : 'w-full text-amber-500'}>
            {checked.senders === 0 ? t('npOrigin.noSenders')
              : t('npOrigin.connected', { total: String(checked.senders) + (checked.at_least ? '+' : '') })}
          </p>
        )}
        {checked && checked.status !== 'ok' && <p role="alert" className="w-full text-amber-500">{labels[checked.status]}</p>}
        {check.isError && <p role="alert" className="w-full text-amber-500">{t('npOrigin.checkError')}</p>}
        {!window.isSecureContext && <p>{t('npOrigin.tls')}</p>}
        {keyError && <p role="alert">{t('npOrigin.keyError')}</p>}
      </fieldset>}
      {list.map((origin, i) => (
        <div key={origin.name} className="flex flex-wrap items-center gap-2">
          <strong>{origin.name}</strong> · {t(`npOrigin.${origin.kind}`)} · {t(`npOrigin.${origin.payer}`)}
          {!i ? <span>{t('npOrigin.default')}</span> :
            <Button type="button" size="sm" variant="secondary" disabled={save.isPending || !!form}
              onClick={() => save.mutate([origin, ...list.filter(o => o !== origin)])}>{t('npOrigin.first')}</Button>}
          <Button type="button" size="sm" variant="secondary" disabled={save.isPending || !!form}
            onClick={() => save.mutate(list.filter(o => o !== origin))}>{t('npOrigin.remove')}</Button>
        </div>
      ))}
      {!form && status.data?.configured && <Button type="button" size="sm" disabled={list.length >= 32 || save.isPending}
        onClick={() => setForm(blank)}>{t('npOrigin.add')}</Button>}
      {form && <fieldset className="grid gap-3 md:grid-cols-2" disabled={save.isPending}>
        <label>{t('npOrigin.name')}<input value={form.name} maxLength={80} className={field} onChange={e => set({ name: e.target.value })} /></label>
        <label>{t('npOrigin.phone')}<input value={form.phone} type="tel" maxLength={12} className={field} onChange={e => set({ phone: e.target.value })} /></label>
        <NpLookup kind="senders" value={form.sender} choose={sender => set({ sender, contact: '', address: '' })} />
        {form.sender && <NpLookup key={form.sender} kind="contacts" parent={form.sender} value={form.contact} choose={contact => set({ contact })} />}
        <NpLookup kind="cities" value={form.city} choose={city => set({ city, address: '' })} />
        <label>{t('npOrigin.service')}<select className={field} value={form.kind}
          onChange={e => set({ kind: e.target.value as NpOrigin['kind'], address: '' })}>
          <option value="Warehouse">{t('npOrigin.Warehouse')}</option><option value="Doors">{t('npOrigin.Doors')}</option>
        </select></label>
        {form.city && form.sender && <NpLookup key={form.kind + form.city + form.sender} kind={form.kind === 'Doors' ? 'addresses' : 'branches'}
          parent={form.kind === 'Doors' ? form.sender : form.city} value={form.address} choose={address => set({ address })} />}
        <label>{t('npOrigin.value')}<NumberInput className={field} integer min={1} max={1000000} value={form.declared_per_unit}
          onChange={declared_per_unit => set({ declared_per_unit })} /></label>
        <label>{t('npOrigin.payer')}<select className={field} value={form.payer} onChange={e => set({ payer: e.target.value as NpOrigin['payer'] })}>
          <option value="Sender">{t('npOrigin.Sender')}</option><option value="Recipient">{t('npOrigin.Recipient')}</option>
        </select></label>
        <label>{t('npOrigin.payment')}<select className={field} value={form.payment} onChange={e => set({ payment: e.target.value as NpOrigin['payment'] })}>
          <option value="Cash">{t('npOrigin.Cash')}</option><option value="NonCash">{t('npOrigin.NonCash')}</option>
        </select></label>
        <Button type="button" size="sm" variant="secondary" onClick={() => setForm(null)}>{t('npOrigin.close')}</Button>
        <Button type="button" size="sm" disabled={!form.name.trim() || !/^380[0-9]{9}$/.test(form.phone) || !form.contact || !form.address}
          onClick={() => save.mutate([...list, form])}>{t('npOrigin.save')}</Button>
      </fieldset>}
      {save.isError && <p role="alert">{t('npOrigin.failed')}</p>}
    </details>
  );
}
