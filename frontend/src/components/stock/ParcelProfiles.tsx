import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api, type ParcelProfile, type ParcelRule } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { Button } from '../Button';

const field = 'rounded border border-bambu-gray/40 bg-bambu-dark p-2 text-white';
const blank: ParcelProfile = { name: '', rules: [] };

export function ParcelProfiles({ id, waybill }: { id: number; waybill: string }) {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [edit, change] = useState<ParcelProfile | null>(null);
  const [place, setPlace] = useState('');
  const { t } = useTranslation();
  const client = useQueryClient();
  const queryKey = ['parcel-profiles', user?.id];
  const prefs = useQuery({queryKey, queryFn: api.parcelProfiles, enabled: open && !!user, retry: false, gcTime: 0});
  const list = prefs.data?.profiles ?? [];
  const profile = edit ?? list[0] ?? blank;
  const save = useMutation({mutationFn: api.saveParcelProfiles, retry: false,
    onSuccess: data => { client.setQueryData(queryKey, data); change(null); }});
  const download = useMutation({
    retry: false,
    mutationFn: async (rule: ParcelRule) => {
      const pdf = await api.parcelSheet(id, rule, waybill, place ? Number(place) : undefined);
      const a = document.createElement('a');
      a.href = URL.createObjectURL(pdf);
      a.download = `dispatch-${id}-${rule.kind}-${rule.sheet}.pdf`;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(a.href), 30000);
    },
  });
  function update(index: number, patch?: Partial<ParcelRule>) {
    const rules = [...profile.rules];
    if (patch) rules[index] = { ...rules[index], ...patch };
    else rules.splice(index, 1);
    change({ ...profile, rules });
  }
  const rest = list.filter(p => p.name.toLowerCase() !== profile.name.trim().toLowerCase());
  return <details className="my-3 space-y-2 text-sm" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold">{t('pp.title')}</summary>
    {prefs.data && <>
      <div className="flex flex-wrap gap-2">
        {list.map((p, i) => <Button type="button" size="sm" variant="secondary" key={p.name} onClick={() => change(p)}>{i === 0 ? '★ ' : ''}{p.name}</Button>)}
        <Button type="button" size="sm" variant="secondary" onClick={() => change(blank)}>{t('pp.new')}</Button>
      </div>
      <div className="flex flex-wrap gap-2">
        <input className={field} maxLength={60} placeholder={t('pp.name')} value={profile.name} onChange={e => change({ ...profile, name: e.target.value })} />
        <input className={field} inputMode="numeric" placeholder={t('pp.place')} value={place}
          onChange={e => { if (/^([1-9]\d{0,2}|1000)?$/.test(e.target.value)) setPlace(e.target.value); }} />
      </div>
      {!profile.rules.length && <p>{t('pp.none')}</p>}
      {profile.rules.map((rule, i) => <div key={i} className="flex flex-wrap items-center gap-2 rounded-lg bg-bambu-dark/50 p-2">
        <strong>{rule.kind === 'drukarmy' ? t('pp.da') : t('pp.np')}</strong>
        <label>{t('pp.copies')} <select className={field} value={rule.copies} onChange={e => update(i,{ copies: Number(e.target.value) })}>
          {Array.from({length:10}, (_, j) => <option key={j}>{j+1}</option>)}
        </select></label>
        <select aria-label={t('pp.sheet')} className={field} value={rule.sheet} onChange={e => update(i,{sheet: e.target.value as ParcelRule['sheet']})}>
          <option value="101">101 × 101 mm</option><option>A4</option><option>A3</option>
        </select>
        {rule.kind === 'drukarmy' && <label><input type="checkbox" checked={rule.per_place} onChange={e => update(i,{per_place:e.target.checked})} /> {t('pp.each')}</label>}
        {rule.sheet !== '101' && <>
          <label><input type="checkbox" checked={rule.landscape} onChange={e => update(i,{landscape:e.target.checked})} /> {t('pp.wide')}</label>
          <label><input type="checkbox" checked={rule.grid} onChange={e => update(i,{grid:e.target.checked})} /> {t('pp.grid')}</label>
        </>}
        <Button type="button" size="sm" disabled={download.isPending} onClick={() => download.mutate(rule)}>PDF</Button>
        <Button type="button" size="sm" variant="secondary" onClick={() => update(i)}>{t('pp.remove')}</Button>
      </div>)}
      <div className="flex flex-wrap gap-2">
        {(['drukarmy','nova_poshta'] as const).map(kind => <Button key={kind} type="button" size="sm" variant="secondary"
          disabled={profile.rules.length >= 10} onClick={() => change({ ...profile, rules: [...profile.rules,
            {kind, copies:1, sheet:'101', per_place:true, landscape:false, grid:true, destination:'PDF'}] })}>
          ＋ {t(kind === 'drukarmy' ? 'pp.da' : 'pp.np')}
        </Button>)}
        <Button type="button" size="sm" disabled={!profile.name.trim() || save.isPending || rest.length >= 20}
          onClick={() => save.mutate([profile,...rest])}>{t('pp.save')}</Button>
        {rest.length < list.length && <Button type="button" size="sm" variant="secondary" disabled={save.isPending}
          onClick={() => save.mutate(rest)}>{t('pp.delete')}</Button>}
      </div>
    </>}
    {(prefs.isError || save.isError || download.isError) && <p role="alert">{t('pp.error')}</p>}
  </details>;
}
