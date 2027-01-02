import { Select } from '../../Select';
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { api, type BoxGroup, type NpRoute } from '../../../api/client';
import { useAuth } from '../../../contexts/AuthContext';
import { NpLookup } from '../../Origins';
import { Button } from '../../Button';
import { validPacking } from './packing';

export function NpPreview({ boxes, units }: { boxes: BoxGroup[]; units: number }) {
  const { t } = useTranslation();
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState<string>();
  const [chosen, setChosen] = useState('');
  const [city, setCity] = useState('');
  const [branch, setBranch] = useState('');
  const settings = useQuery({ queryKey: ['np-origins', user?.id], queryFn: () => api.npOrigins(),
    enabled: open && !!user, retry: false, gcTime: 0 });
  const locations = settings.data?.origins ?? [];
  const origin = locations.find(o => o.name === (chosen || locations[0]?.name));
  const amount = value ?? String(origin?.declared_uah ?? '');
  const declared = Number(amount);
  const validValue = /^\d+$/.test(amount) && declared >= 1 && declared <= 1000000;
  const route: NpRoute = { declared_uah: declared, origin: origin?.name ?? '', city, branch, units, packing: { groups: boxes } };
  // A new route or weight has a different cache key. Never display the previous price.
  const preview = useQuery({ queryKey: ['np-price', user?.id, route, origin], queryFn: () => api.npQuote(route),
    enabled: false, retry: false, gcTime: 0 });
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
          <NpLookup kind="cities" value={city} choose={value => { setCity(value); setBranch(''); }} />
          {city && <NpLookup key={city} kind="branches" parent={city} value={branch} choose={setBranch} />}
        </div>
        <Button size="sm" variant="secondary" type="button" disabled={!validValue || !origin || !branch || !validPacking(boxes, units) || preview.isFetching}
          onClick={() => void preview.refetch()}>{t('npQuote.price')}</Button>
        <div aria-live="polite">
          {preview.isError ? <p>{t('npQuote.Unverified')}</p> : info && !preview.isFetching && <>
            <p>{t('npQuote.result', { places: info.places, gross: info.gross_g / 1000, volume: info.volume_g / 1000, value: info.declared_uah })}</p>
            {info.issues.map(reason => <p className="text-amber-700 dark:text-amber-400" key={reason}>{t(`npQuote.${reason}`, { defaultValue: t('npQuote.Unverified') })}</p>)}
            {info.cost_uah !== null && <strong>{t('npQuote.estimate', { price: info.cost_uah })} · {t(`npOrigin.${info.payer}`)}</strong>}
          </>}
        </div>
      </>}
    </details>
  );
}
