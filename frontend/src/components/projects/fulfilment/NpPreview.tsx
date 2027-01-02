import { Link } from 'react-router';
import { newOperationId } from '../../../utils/swapCompatibility';
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, type BoxGroup, type DrukArmyRecipient, type FulfilmentRecipient, type NpCreate, type NpRoute } from '../../../api/client';
import { Select } from '../../Select';
import { deliveryHints, useDirectoryMatch } from './useDirectoryMatch';
import { useAuth } from '../../../contexts/AuthContext';
import { NpLookup } from '../../Origins';
import { Button } from '../../Button';
import { validPacking } from './packing';
import { useParcelDescription } from './useParcelDescription';

function DirectoryField({ field, reset }: {
  field: ReturnType<typeof useDirectoryMatch>; reset?: () => void;
}) {
  const { t } = useTranslation();
  const { kind, parent, value, rows, loading, manual } = field;
  const choose = (ref: string) => { field.choose(ref); reset?.(); };
  const title = t(`npOrigin.${kind}`);
  if (loading) return <p role="status">{title} · {t('npOrigin.loading')}</p>;
  if (manual || !rows.length) {
    return <NpLookup kind={kind} parent={parent} value={value} choose={choose} />;
  }
  return (
    <div className="min-w-0 space-y-1">
      <label className="block">
        {title}
        <Select aria-label={title} value={value} onChange={e => choose(e.target.value)} className="w-full">
          <option value="" disabled>{t('npOrigin.choose')}</option>
          {rows.map(item => <option key={item.ref} value={item.ref}>
            {[item.name, item.phone].filter(Boolean).join(' · ')}
          </option>)}
        </Select>
      </label>
      <button type="button" className="text-bambu-green" onClick={() => choose('')}>{t('npOrigin.search')}</button>
    </div>
  );
}

export function NpPreview({ boxes, units, suggestedContents = '', person, source, confirm }: {
  boxes: BoxGroup[];
  units: number;
  suggestedContents?: string;
  person?: FulfilmentRecipient;
  source?: DrukArmyRecipient | null;
  confirm?: (body: NpCreate) => void;
}) {
  const { t } = useTranslation();
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [description, setDescription] = useParcelDescription(suggestedContents);
  const [value, setValue] = useState<string>();
  const [chosen, setChosen] = useState('');
  const settings = useQuery({ queryKey: ['np-origins', user?.id], queryFn: () => api.npOrigins(),
    enabled: open && !!user, retry: false, gcTime: 0 });
  const locations = settings.data?.origins ?? [];
  const origin = locations.find(o => o.name === (chosen || locations[0]?.name));
  const amount = value ?? String(origin?.declared_uah ?? '');
  const declared = Number(amount);
  const validValue = /^\d+$/.test(amount) && declared >= 1 && declared <= 1000000;
  const hints = deliveryHints(person, source);
  const enabled = open && !!origin && !!settings.data?.configured;
  const booking = enabled && !!settings.data?.creation_enabled && !!confirm;
  const cities = useDirectoryMatch(enabled, user?.id, 'cities', hints.city, hints.cities);
  const branches = useDirectoryMatch(enabled, user?.id, 'branches', hints.branch, hints.branches, cities.value);
  const recipients = useDirectoryMatch(booking && !!source, user?.id, 'recipients', hints.name, hints.recipients);
  const contacts = useDirectoryMatch(booking && !!source, user?.id, 'contacts', hints.number, hints.contacts, recipients.value);
  const city = cities.value, branch = branches.value, recipient = recipients.value, contact = contacts.value;
  const [privateChoice, setPrivateChoice] = useState('');
  const privateKey = JSON.stringify([user?.id, hints.name, hints.number]);
  const canAdd = booking && settings.data?.private_recipient_enabled && !contact;
  const add = canAdd && privateChoice === privateKey;
  const parts = person?.name?.trim().split(/\s+/) ?? [];
  const validName = parts.length >= 2 && parts.length <= 3 &&
    parts.every(p => p.length <= 64 && /^[А-ЩЬЮЯЄІЇҐа-щьюяєіїґ]+(?:[-’ʼ'][А-ЩЬЮЯЄІЇҐа-щьюяєіїґ]+)*$/u.test(p));
  const route: NpRoute = { declared_uah: declared, origin: origin?.name ?? '', city, branch, units, packing: { groups: boxes } };
  const priceKey = validValue && enabled && city && branch && boxes.length && validPacking(boxes, units)
    ? JSON.stringify(route) : '';
  const [settled, setSettled] = useState('');
  useEffect(() => {
    const timer = setTimeout(() => setSettled(priceKey), 550);
    return () => clearTimeout(timer);
  }, [priceKey]);
  // A new route or weight has a different cache key. Never display the previous price.
  const preview = useQuery({ queryKey: ['np-price', user?.id, route, origin], queryFn: () => api.npQuote(route),
    enabled: !!priceKey && priceKey === settled, retry: false, gcTime: 0, staleTime: Infinity, refetchOnWindowFocus: false });
  const info = validValue ? preview.data : undefined;
  if (!user || !boxes.length) return null;
  return (
    <details className="space-y-3 rounded-lg border border-bambu-gray/30 p-3 text-sm" onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer font-semibold">{t('npQuote.preview')}</summary>
      {settings.isError && <p role="alert">{t('npOrigin.failed')}</p>}
      {settings.data && (!settings.data.configured || !locations.length) && <Link className="text-bambu-green underline" to="/settings?tab=nova-poshta" target="_blank">{t('npQuote.none')}</Link>}
      {settings.data?.configured && !!locations.length && <>
        <label className="block">{t('npQuote.origin')}
          <Select value={origin?.name ?? ''} onChange={e => { setValue(undefined); setChosen(e.target.value); }}
            className="block w-full rounded border border-bambu-gray/40 bg-bambu-dark p-2 text-white">
            {!origin && <option value="">{t('npOrigin.choose')}</option>}
            {locations.map(o => <option key={o.name} value={o.name}>{o.name} · {t(`npOrigin.${o.payer}`)} · {t(`npOrigin.${o.payment}`)}</option>)}
          </Select>
        </label>
        <label className="block">{t('npOrigin.value')}
          <input className="block w-full rounded border border-bambu-gray/40 bg-bambu-dark p-2 text-white"
            inputMode="numeric" value={amount} onChange={e => setValue(e.target.value)} aria-invalid={!validValue} />
        </label>
        {!validValue && <p role="alert">{t('npQuote.InvalidValue')}</p>}
        <div className="grid gap-2 sm:grid-cols-2">
          <DirectoryField field={cities} reset={branches.reset} />
          {city && <DirectoryField key={city} field={branches} />}
          {booking && !add && <DirectoryField field={recipients} reset={contacts.reset} />}
          {booking && !add && recipient && <DirectoryField key={recipient} field={contacts} />}
        </div>
        {canAdd && !recipients.loading && !contacts.loading && (
          <div className="space-y-1 rounded-lg bg-bambu-dark p-3">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={!!add} onChange={event => setPrivateChoice(event.target.checked ? privateKey : '')} />
              {t('npBatch.newContact')}
            </label>
            {add && <p className="text-sm">{t('npBatch.contactDetails', { name: person?.name, phone: person?.phone })}</p>}
            {add && (!validName || !hints.number) && <p role="alert" className="text-sm text-amber-400">{t('npBatch.contactInvalid')}</p>}
          </div>
        )}
        {booking && <label className="block">{t('npBatch.contents')}
          <input className="block w-full rounded bg-bambu-dark p-2" value={description} maxLength={100}
            onChange={e => setDescription(e.target.value)} />
        </label>}
        <Button size="sm" variant="secondary" type="button" disabled={!validValue || !origin || !branch || !validPacking(boxes, units) || preview.isFetching}
          onClick={() => void preview.refetch()}>{t('npQuote.price')}</Button>
        <div aria-live="polite">
          {preview.isError ? <p>{t('npQuote.Unverified')}</p> : info && !preview.isFetching && <>
            <p>{t('npQuote.result', { places: info.places, gross: info.gross_g / 1000, volume: info.volume_g / 1000, value: info.declared_uah })}</p>
            {info.issues.map(reason => <p className="text-amber-700 dark:text-amber-400" key={reason}>{t(`npQuote.${reason}`, { defaultValue: t('npQuote.Unverified') })}</p>)}
            {info.cost_uah !== null && <strong>{t('npQuote.estimate', { price: info.cost_uah })} · {t(`npOrigin.${info.payer}`)}</strong>}
            {settings.data.creation_enabled && confirm && !info.issues.length && info.cost_uah !== null && (
              <div className="mt-2 space-y-2">
                <p>{t('npBatch.once')}</p>
                <Button type="button" variant="secondary" size="sm"
                  disabled={!priceKey || (add ? !validName || !hints.number : !recipient || !contact) || description.trim().length < 2}
                  onClick={() => confirm({ operation: newOperationId(), route, ...(add ? { private_recipient: true } : { recipient, contact }),
                    description: description.trim(), expected_uah: info.cost_uah! })}>
                  {t('npBatch.include', { price: info.cost_uah })}
                </Button>
              </div>
            )}
          </>}
        </div>
      </>}
    </details>
  );
}
