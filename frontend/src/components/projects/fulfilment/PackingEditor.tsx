import { Select } from '../../Select';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { api, type BoxGroup } from '../../../api/client';
import { Button } from '../../Button';
import { NumberInput } from '../../NumberInput';
import { splitLast, validPacking } from './packing';

const field = 'w-full rounded border border-bambu-gray/40 bg-bambu-dark p-2 text-sm text-white';
type Props = { boxes: BoxGroup[]; onChange: (boxes: BoxGroup[]) => void; units: number; disabled: boolean };

export function PackingEditor({ boxes, onChange, units, disabled }: Props) {
  const { t } = useTranslation();
  const sizes = useQuery({ queryKey: ['shipping-boxes'], queryFn: () => api.shippingBoxes(), enabled: !!boxes.length });
  const custom = { name: t('packing.custom'), length_mm: 0, width_mm: 0, height_mm: 0, tare_g: 0 };
  const presets = sizes.data ?? [];
  const places = boxes.reduce((sum, g) => sum + g.count, 0);
  const grams = boxes.reduce((sum, g) => sum + g.gross_g * g.count, 0);
  return (
    <fieldset disabled={disabled} className="space-y-3">
      {boxes.map((g, i) => {
        const set = (patch: Partial<BoxGroup>) => onChange(boxes.map((row, n) => n === i ? { ...row, ...patch } : row));
        const selected = presets.findIndex(p => p.name === g.name && p.length_mm === g.length_mm &&
          p.width_mm === g.width_mm && p.height_mm === g.height_mm && p.tare_g === g.tare_g);
        return (
          <fieldset key={i} className="space-y-2 rounded-lg border border-bambu-gray/30 p-3 text-xs">
            <legend>{t('packing.group', { number: i + 1 })}</legend>
            <Select aria-label={t('packing.size')} className={field} value={selected}
              onChange={e => set({ ...(presets[Number(e.target.value)] ?? custom), remember: false })}>
              <option value={-1}>{t('packing.custom')}</option>
              {presets.map((p, n) => <option value={n} key={n}>
                {p.name} · {p.length_mm / 10} × {p.width_mm / 10} × {p.height_mm / 10} {t('packing.cm')}
              </option>)}
            </Select>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
              {(['length_mm', 'width_mm', 'height_mm'] as const).map(k => (
                <label key={k}>{t(`packing.${k}`)}
                  <NumberInput value={g[k] / 10 || null} step={0.1} min={0} max={1000} fallback={0}
                    className={field} onChange={v => set({ [k]: Math.round(v * 10) })} />
                </label>
              ))}
              <label>{t('packing.count')}
                <NumberInput integer min={1} max={1000} value={g.count} className={field} onChange={count => set({ count })} />
              </label>
              <label>{t('packing.gross')}
                <NumberInput min={0} max={10000} step={0.001} value={g.gross_g / 1000 || null} fallback={0}
                  className={field} onChange={v => set({ gross_g: Math.round(v * 1000) })} />
              </label>
              <label>{t('packing.units')}
                <NumberInput allowEmpty integer min={1} max={10000000} value={g.units} className={field} onChange={value => set({ units: value })} />
              </label>
              <label>{t('packing.tare')}
                <NumberInput integer min={0} max={100000} value={g.tare_g} fallback={0} className={field} onChange={tare_g => set({ tare_g })} />
              </label>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <label><input type="checkbox" checked={!!g.remember} onChange={e => set({ remember: e.target.checked })} /> {t('packing.save')}</label>
              {g.remember && <input aria-label={t('packing.name')} className={field} maxLength={80} value={g.name}
                onChange={e => set({ name: e.target.value })} />}
              {g.count > 1 && boxes.length < 100 && <Button type="button" size="sm" variant="secondary"
                onClick={() => onChange(splitLast(boxes, i))}>{t('packing.split')}</Button>}
              <Button type="button" size="sm" variant="secondary"
                onClick={() => onChange(boxes.filter((_, n) => n !== i))}>{t('packing.remove')}</Button>
            </div>
          </fieldset>
        );
      })}
      {!!boxes.length && <p aria-live="polite">
        {t('packing.total', { places, weight: grams / 1000 })}
        {!validPacking(boxes, units) && <span className="block text-sm text-amber-500">{t('packing.check', { units })}</span>}
        {sizes.isError && <span className="block text-sm">{t('packing.unavailable')}</span>}
      </p>}
      <Button type="button" size="sm" variant="secondary" disabled={disabled || boxes.length >= 100 || places >= 1000}
        onClick={() => onChange([...boxes, { ...custom, count: 1, gross_g: 0, units: null }])}>{t('packing.add')}</Button>
    </fieldset>
  );
}
