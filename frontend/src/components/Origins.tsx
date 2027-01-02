import { Select } from './Select';
import { NO_AUTOFILL_SECRET } from '../utils/noAutofill';
import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError, type NpOrigin, type NpDirectory } from '../api/client';
import { NumberInput } from './NumberInput';
import { Button } from './Button';

const field = 'block w-full rounded border border-bambu-gray/40 bg-bambu-dark p-2 text-sm text-white';
const blank: NpOrigin = { name: '', sender: '', contact: '', phone: '', city: '', address: '',
  kind: 'Warehouse', payer: 'Sender', payment: 'Cash', declared_uah: 500 };

type LookupProps = { kind: NpDirectory; parent?: string; value: string; choose: (ref: string, phone?: string) => void; city?: string };

export function NpLookup({ kind, parent, value, choose, city }: LookupProps) {
  const { t } = useTranslation();
  const [term, setTerm] = useState('');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const directory = kind === 'senders' || kind === 'contacts' || kind === 'addresses';
  const required = ['cities', 'recipients'].includes(kind);
  const trimmed = term.trim();
  useEffect(() => {
    const timer = setTimeout(() => setSearch(trimmed), 350);
    return () => clearTimeout(timer);
  }, [trimmed]);
  const ready = directory || (search === trimmed && (!required || search.length >= 2));
  const lookup = useQuery({
    queryKey: ['np-options', kind, parent, directory ? '' : search, page],
    queryFn: () => api.npDirectory(kind, parent, directory ? '' : search, page),
    enabled: ready, retry: false, gcTime: 0, refetchOnWindowFocus: false,
  });
  const title = t(`npOrigin.${kind}`);
  const rows = ready ? lookup.data?.entries.filter(item => !city || item.city === city) : undefined;
  const selected = rows?.find(item => item.ref === value);
  const buttons = directory || kind === 'cities';
  return (
    <div className="min-w-0 space-y-2">
      <div className="font-medium">{title}</div>
      {selected ? <div className="flex items-center justify-between gap-2 rounded-lg border border-bambu-green/50 bg-bambu-green/10 p-3">
        <span className="break-words">{selected.name}</span>
        <Button type="button" size="sm" variant="secondary" onClick={() => choose('')}>{t('npOrigin.change')}</Button>
      </div> : <>
        {!directory && <input type="text" aria-label={title} placeholder={t(required ? 'npOrigin.type' : 'npOrigin.filter')}
          value={term} className={field} maxLength={100}
          onChange={e => { setTerm(e.target.value); setPage(1); choose(''); }} />}
        {(lookup.isFetching || (!ready && trimmed.length >= 2)) && <p role="status">{t('npOrigin.loading')}</p>}
        {ready && lookup.isError && <p role="alert">{t('npOrigin.failed')} <button type="button" className="text-bambu-green" onClick={() => void lookup.refetch()}>{t('npOrigin.search')}</button></p>}
        {rows?.length === 0 && <p>{t('npOrigin.empty')}</p>}
        {!!rows?.length && (buttons ? <div className="max-h-48 space-y-1 overflow-auto">{rows.map(item =>
          <button type="button" key={item.ref} className="flex w-full items-center justify-between gap-2 rounded-lg border border-bambu-gray/40 bg-bambu-dark p-3 text-left hover:border-bambu-green focus:border-bambu-green"
            onClick={() => choose(item.ref, item.phone ?? undefined)}>
            <span>{item.name}{item.phone && <small className="block">{item.phone}</small>}</span><span className="text-bambu-green">{t('npOrigin.pick')}</span>
          </button>)}</div> :
          <Select aria-label={title} className={field} value={value} onChange={e => choose(e.target.value)}>
            <option value="">{t('npOrigin.choose')}</option>
            {rows.map(item => <option key={item.ref} value={item.ref}>{item.name}</option>)}
          </Select>)}
        {page > 1 && <Button type="button" size="sm" variant="secondary" onClick={() => setPage(page-1)}>{t('npOrigin.back')}</Button>}
        {ready && lookup.data?.has_more && page < 1000 && <Button type="button" size="sm" variant="secondary" onClick={() => setPage(page+1)}>{t('npOrigin.more')}</Button>}
      </>}
    </div>
  );
}

export function Origins({ userId }: { userId: number }) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(true);
  const [form, setForm] = useState<NpOrigin | null>(null);
  const qc = useQueryClient();
  const status = useQuery({ queryKey: ['np-origins', userId], queryFn: () => api.npOrigins(), enabled: opened, retry: false, gcTime: 0 });
  const save = useMutation({
    mutationFn: api.saveNpOrigins, retry: false,
    onSuccess: result => { qc.setQueryData(['np-origins', userId], result); setForm(null); },
  });
  const keyInput = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [keyError, setKeyError] = useState('');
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
    setKeyError('');
    check.mutate();
  }
  async function changeKey(remove: boolean) {
    if (!keyInput.current || busy || check.isPending) return;
    const key = keyInput.current.value.trim();
    keyInput.current.value = '';
    check.reset();
    setEdited(false);
    setBusy(true);
    setKeyError('');
    try {
      if (remove) await api.removeNpKey();
      else await api.setNpKey(key);
      setRemoving(false);
      setForm(null);
      await status.refetch();
     } catch (error) {
      const code = error instanceof ApiError ? error.status : 0;
      setKeyError(code === 409 ? t('npOrigin.mismatch') : status.data?.configured && !remove ? t('npOrigin.kept') : t('npOrigin.keyError'));
    } finally {
      setBusy(false);
    }
  }
  const list = status.data?.origins ?? [];
  const set = (patch: Partial<NpOrigin>) => setForm(prev => prev && { ...prev, ...patch });
  return (
    <details open className="mt-4 space-y-3 rounded-lg border border-bambu-gray/30 p-4 text-sm"
      onToggle={e => {
        setOpened(e.currentTarget.open);
        if (!e.currentTarget.open) { check.reset(); setEdited(false); setRemoving(false); }
      }}>
      <summary className="cursor-pointer font-semibold">{t('npOrigin.title')}</summary>
      {status.isError && <p role="alert">{t('npOrigin.failed')}</p>}
      {opened && status.data && <fieldset className="flex flex-wrap items-center gap-2" disabled={!!form || busy || save.isPending || check.isPending}>
        <label className="grow">{t('npOrigin.key')}
          <input ref={keyInput} type="password" {...NO_AUTOFILL_SECRET} className={field}
            onChange={e => { setEdited(!!e.currentTarget.value.trim()); setKeyError(''); check.reset(); }}
            maxLength={256} />
        </label>
        <Button type="button" size="sm" disabled={busy || !edited}
          onClick={() => void changeKey(false)}>{busy ? t('npOrigin.checking') : t(status.data.configured ? 'npOrigin.replace' : 'npOrigin.saveKey')}</Button>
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
          <p role="status" className={checked.senders ? 'w-full text-bambu-green' : 'w-full text-amber-700 dark:text-amber-400'}>
            {checked.senders === 0 ? t('npOrigin.noSenders')
              : t('npOrigin.connected', { total: String(checked.senders) + (checked.at_least ? '+' : '') })}
          </p>
        )}
        {checked && checked.status !== 'ok' && <p role="alert" className="w-full text-amber-700 dark:text-amber-400">{labels[checked.status]}</p>}
        {check.isError && <p role="alert" className="w-full text-amber-700 dark:text-amber-400">{t('npOrigin.checkError')}</p>}
        {!window.isSecureContext && <p>{t('npOrigin.tls')}</p>}
        {keyError && <p role="alert">{keyError}</p>}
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
      {!form && status.data?.configured && <Button type="button" size="sm" disabled={busy || removing || edited || list.length >= 32 || save.isPending}
        onClick={() => setForm(blank)}>{t('npOrigin.add')}</Button>}
      {form && <fieldset className="max-w-3xl space-y-4 rounded-xl border border-bambu-gray/30 p-4" disabled={save.isPending}>
        <legend className="px-2 text-base font-semibold">{t('npOrigin.add')}</legend>
        <h3 className="font-semibold text-bambu-green">1 · {t('npOrigin.who')}</h3>
        <NpLookup kind="senders" value={form.sender} choose={sender => set({ sender, contact: '', phone: '', city: '', address: '' })} />
        {form.sender && <NpLookup key={form.sender} kind="contacts" parent={form.sender} value={form.contact}
          choose={(contact, phone) => set({ contact, phone: phone ?? '', city: '', address: '' })} />}
        {form.contact && <>
          <label className="block">{t('npOrigin.phone')}<input value={form.phone} type="tel" className={field}
            placeholder={t('npOrigin.phoneExample')} onChange={e => set({ phone: e.target.value.replace(/[^0-9]/g,'').replace(/^0/,'380') })} /></label>
          <h3 className="border-t border-bambu-gray/30 pt-3 font-semibold text-bambu-green">2 · {t('npOrigin.service')}</h3>
          <div className="grid gap-2 sm:grid-cols-2">{(['Warehouse','Doors'] as const).map(kind =>
            <button type="button" key={kind} aria-pressed={kind===form.kind}
              className={kind===form.kind ? 'rounded-lg bg-bambu-green/20 p-2 text-bambu-green' : 'rounded-lg bg-bambu-dark p-2'}
              onClick={() => {if (form.kind!==kind) set({kind, address:''});}}>{t(`npOrigin.${kind}`)}</button>)}</div>
          <NpLookup kind="cities" value={form.city} choose={city => set({ city, address: '' })} />
          {form.city && <NpLookup key={form.kind + form.city + form.sender} kind={form.kind === 'Doors' ? 'addresses' : 'branches'}
            city={form.city} parent={form.kind === 'Doors' ? form.sender : form.city} value={form.address} choose={address => set({ address })} />}
        </>}
        {form.contact && form.address && <>
          <h3 className="border-t border-bambu-gray/30 pt-3 font-semibold text-bambu-green">3 · {t('npOrigin.defaults')}</h3>
          <div className="grid gap-3 md:grid-cols-2">
          <label>{t('npOrigin.name')}<input value={form.name} placeholder={t('npOrigin.example')} maxLength={80} className={field} onChange={e => set({ name: e.target.value })} /></label>
        <label>{t('npOrigin.value')}<NumberInput className={field} integer min={1} max={1000000} value={form.declared_uah}
          onChange={declared_uah => set({ declared_uah })} /></label>
        <label>{t('npOrigin.payer')}<Select className={field} value={form.payer} onChange={e => set({ payer: e.target.value as NpOrigin['payer'] })}>
          <option value="Sender">{t('npOrigin.Sender')}</option><option value="Recipient">{t('npOrigin.Recipient')}</option>
        </Select></label>
        <label>{t('npOrigin.payment')}<Select className={field} value={form.payment} onChange={e => set({ payment: e.target.value as NpOrigin['payment'] })}>
          <option value="Cash">{t('npOrigin.Cash')}</option><option value="NonCash">{t('npOrigin.NonCash')}</option>
        </Select></label>
          </div>
        </>}
        <div className="flex flex-wrap items-center gap-3">
        <Button type="button" size="sm" variant="secondary" onClick={() => setForm(null)}>{t('npOrigin.close')}</Button>
        <Button type="button" size="sm" disabled={!form.name.trim() || list.some(o => o.name.toLowerCase() === form.name.trim().toLowerCase()) || !/^380[0-9]{9}$/.test(form.phone) || !form.contact || !form.address}
          onClick={() => save.mutate([...list, form])}>{t('npOrigin.save')}</Button>
        {form.contact && form.address && (!form.name.trim() || !/^380[0-9]{9}$/.test(form.phone) || list.some(o => o.name.toLowerCase() === form.name.trim().toLowerCase())) && <p>{t('npOrigin.required')}</p>}
        </div>
      </fieldset>}
      {save.isError && <p role="alert">{t('npOrigin.failed')}</p>}
    </details>
  );
}
