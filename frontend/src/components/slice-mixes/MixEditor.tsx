import { useTranslation } from 'react-i18next';

import type { MixedFilament } from '../../types/plates';
import { wholePercents } from '../../utils/mixedFilaments';

/** A mix tuned for one slice (G01·Н §10): a field left out stays as the file has it. */
export interface MixEditValue {
  /** Whole percents, one per component, adding up to 100. */
  ratios?: number[];
  /** The first component's share at the bottom and at the top, as fractions of 1. */
  gradient?: [number, number];
  /** Bambu Studio's gradient curve; `""` removes it. */
  curve?: string;
  per_part?: boolean;
}

/** Bambu Studio's least share of a component (`MIN_COMPONENT_RATIO`), in whole percents. */
const MIN_SHARE = 10;
/** A gradient's ends and a curve's shares, in whole percents of the first component. */
const END_MIN = 10;
const END_MAX = 90;

const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));

/** A mix of two components with a range is a gradient; anything else is a mix of shares. */
function isGradientMix(mix: MixedFilament): mix is MixedFilament & { gradient: [number, number] } {
  return mix.gradient != null && mix.components.length === 2;
}

/** The file's shares in whole percents adding up to 100; equal ones when the file's do not fit its components. */
function fileShares(mix: MixedFilament): number[] {
  const n = mix.components.length;
  if (n === 0) return [];
  if (mix.ratios && mix.ratios.length === n) {
    const total = mix.ratios.reduce((sum, ratio) => sum + Math.max(0, ratio), 0);
    if (total > 0) {
      const shares = wholePercents(mix.ratios.map((ratio) => Math.max(0, ratio) / total));
      shares[n - 1] += 100 - shares.reduce((sum, share) => sum + share, 0);
      return shares;
    }
  }
  const even = Math.floor(100 / n);
  return mix.components.map((_, i) => (i === n - 1 ? 100 - even * (n - 1) : even));
}

interface CurvePoint {
  x: number;
  y: number;
  in: number | null;
  out: number | null;
}

function tangent(token: string): number | null {
  if (!token || token.trim().toLowerCase() === 'nan') return null;
  const value = Number(token);
  return Number.isFinite(value) ? value : null;
}

/** Bambu Studio's `parse_gradient_curve`: `x,y` or `x,y,in,out` segments split by `|`; `null` when unreadable. */
function parseCurve(text: string): CurvePoint[] | null {
  const points: CurvePoint[] = [];
  for (const segment of text.split('|')) {
    if (!segment) continue;
    const fields = segment.split(',');
    if (fields.length !== 2 && fields.length !== 4) return null;
    const x = Number(fields[0]);
    const y = Number(fields[1]);
    if (!fields[0].trim() || !fields[1].trim() || !Number.isFinite(x) || !Number.isFinite(y)) return null;
    points.push({
      x: clamp(x, 0, 1),
      y,
      in: fields.length === 4 ? tangent(fields[2]) : null,
      out: fields.length === 4 ? tangent(fields[3]) : null,
    });
  }
  return points.length >= 2 ? points.sort((a, b) => a.x - b.x) : null;
}

/** Bambu Studio's `serialize_gradient_curve`: two fields a point, four when a tangent is set. */
function serialiseCurve(points: CurvePoint[]): string {
  return [...points]
    .sort((a, b) => a.x - b.x)
    .map((p) =>
      p.in === null && p.out === null
        ? `${p.x.toFixed(4)},${p.y.toFixed(4)}`
        : `${p.x.toFixed(4)},${p.y.toFixed(4)},${p.in?.toFixed(4) ?? ''},${p.out?.toFixed(4) ?? ''}`,
    )
    .join('|');
}

interface MixEditorProps {
  /** The mix as the file has it. */
  mix: MixedFilament;
  /** The dialog's edit of it; `null` – the file's. */
  edit: MixEditValue | null;
  /** A component's name, by its slot. */
  name: (slot: number) => string;
  onChange: (edit: MixEditValue | null) => void;
  disabled?: boolean;
}

const SLIDER = 'w-full accent-bambu-green disabled:opacity-40';
const NUMBER =
  'w-14 rounded border border-bambu-dark-tertiary bg-bambu-dark px-1 py-0.5 text-xs text-white focus:border-bambu-green focus:outline-none disabled:opacity-40';
const LINK = 'text-bambu-green hover:underline disabled:opacity-40 disabled:no-underline';

/**
 * Tunes one mix for this slice, within the bounds Bambu Studio keeps (G01·Н §10): shares by sliders
 * in steps of 1 %, each at least 10 % and always adding up to 100 (the last component takes the
 * rest); a gradient's ends and direction, each end between 10 and 90 %; a curve's points, each
 * share between 10 and 90 % – while a curve exists it sets the shares, and the range is shown as
 * secondary; a gradient per part only on a gradient. What a mix is made of is Studio's to change.
 */
export function MixEditor({ mix, edit, name, onChange, disabled = false }: MixEditorProps) {
  const { t } = useTranslation();
  const change = (next: MixEditValue) => onChange({ ...(edit ?? {}), ...next });
  const back = edit ? (
    <button type="button" onClick={() => onChange(null)} disabled={disabled} className={`${LINK} text-xs`}>
      {t('slice.mixes.backToFile')}
    </button>
  ) : null;

  if (!isGradientMix(mix)) {
    const shares = edit?.ratios ?? fileShares(mix);
    const last = mix.components.length - 1;
    const setShare = (index: number, raw: number) => {
      const others = shares.slice(0, last).reduce((sum, share, i) => (i === index ? sum : sum + share), 0);
      const value = clamp(Math.round(raw), MIN_SHARE, 100 - MIN_SHARE - others);
      const next = shares.slice(0, last).map((share, i) => (i === index ? value : share));
      change({ ratios: [...next, 100 - next.reduce((sum, share) => sum + share, 0)] });
    };
    return (
      <div className="mt-2 space-y-2 text-xs" data-testid="mix-editor">
        {mix.components.slice(0, last).map((slot, index) => {
          const others = shares.slice(0, last).reduce((sum, share, i) => (i === index ? sum : sum + share), 0);
          return (
            <label key={slot} className="flex items-center gap-2">
              <span className="w-32 shrink-0 truncate text-white">{`${name(slot)} ${shares[index]}%`}</span>
              <input
                type="range"
                min={MIN_SHARE}
                max={100 - MIN_SHARE - others}
                step={1}
                value={shares[index]}
                onChange={(e) => setShare(index, Number(e.target.value))}
                disabled={disabled}
                aria-label={t('slice.mixes.shareOf', { name: name(slot) })}
                className={SLIDER}
              />
            </label>
          );
        })}
        <p className="text-bambu-gray">
          {t('slice.mixes.remainder', { name: name(mix.components[last]), percent: shares[last] })}
        </p>
        <div className="flex items-center justify-between gap-2">
          <span className="text-bambu-gray">{t('slice.mixes.minShare')}</span>
          {back}
        </div>
      </div>
    );
  }

  const first = name(mix.components[0]);
  const range = edit?.gradient ?? mix.gradient;
  const ends = range.map((end) => clamp(Math.round(end * 100), END_MIN, END_MAX)) as [number, number];
  const setEnds = ([bottom, top]: [number, number]) =>
    change({ gradient: [clamp(Math.round(bottom), END_MIN, END_MAX) / 100, clamp(Math.round(top), END_MIN, END_MAX) / 100] });
  const curveText = edit?.curve ?? mix.curve;
  const points = curveText ? parseCurve(curveText) : null;
  const hasCurve = curveText !== '';
  const setPoints = (next: CurvePoint[]) => change({ curve: serialiseCurve(next) });
  const setPoint = (index: number, patch: Partial<CurvePoint>) =>
    points && setPoints(points.map((point, i) => (i === index ? { ...point, ...patch } : point)));
  const addPoint = () => {
    if (!points) return;
    let at = 0;
    for (let i = 1; i < points.length - 1; i++) {
      if (points[i + 1].x - points[i].x > points[at + 1].x - points[at].x) at = i;
    }
    const [a, b] = [points[at], points[at + 1]];
    const point = { x: (a.x + b.x) / 2, y: clamp((a.y + b.y) / 2, END_MIN / 100, END_MAX / 100), in: null, out: null };
    setPoints([...points.slice(0, at + 1), point, ...points.slice(at + 1)]);
  };

  return (
    <div className="mt-2 space-y-2 text-xs" data-testid="mix-editor">
      <div className={hasCurve ? 'opacity-60' : undefined}>
        {(['gradientBottom', 'gradientTop'] as const).map((key, index) => (
          <label key={key} className="flex items-center gap-2">
            <span className="w-32 shrink-0 truncate text-white">
              {`${t(key === 'gradientBottom' ? 'slice.mixes.gradientBottom' : 'slice.mixes.gradientTop', { name: first })} ${ends[index]}%`}
            </span>
            <input
              type="range"
              min={END_MIN}
              max={END_MAX}
              step={1}
              value={ends[index]}
              onChange={(e) => {
                const next: [number, number] = [...ends];
                next[index] = Number(e.target.value);
                setEnds(next);
              }}
              disabled={disabled || hasCurve}
              aria-label={t(key === 'gradientBottom' ? 'slice.mixes.gradientBottom' : 'slice.mixes.gradientTop', { name: first })}
              className={SLIDER}
            />
          </label>
        ))}
        <button
          type="button"
          onClick={() => setEnds([ends[1], ends[0]])}
          disabled={disabled || hasCurve}
          className={LINK}
        >
          {t('slice.mixes.reverse')}
        </button>
      </div>
      {hasCurve && <p className="text-bambu-gray">{t('slice.mixes.rangeUnderCurve')}</p>}

      <div className="space-y-1">
        <p className="text-white">{t('slice.mixes.curve')}</p>
        {hasCurve && points === null && <p className="text-bambu-gray">{t('slice.mixes.curveUnreadable')}</p>}
        {points?.map((point, index) => (
          <div key={index} className="flex items-center gap-2">
            <input
              type="number"
              min={0}
              max={100}
              step={1}
              value={Math.round(point.x * 100)}
              onChange={(e) => setPoint(index, { x: clamp(Math.round(Number(e.target.value)), 0, 100) / 100 })}
              disabled={disabled}
              aria-label={t('slice.mixes.pointHeight', { index: index + 1 })}
              className={NUMBER}
            />
            <input
              type="number"
              min={END_MIN}
              max={END_MAX}
              step={1}
              value={Math.round(point.y * 100)}
              onChange={(e) => setPoint(index, { y: clamp(Math.round(Number(e.target.value)), END_MIN, END_MAX) / 100 })}
              disabled={disabled}
              aria-label={t('slice.mixes.pointShare', { name: first, index: index + 1 })}
              className={NUMBER}
            />
            {points.length > 2 && (
              <button
                type="button"
                onClick={() => setPoints(points.filter((_, i) => i !== index))}
                disabled={disabled}
                className={LINK}
              >
                {t('slice.mixes.removePoint', { index: index + 1 })}
              </button>
            )}
          </div>
        ))}
        <div className="flex flex-wrap items-center gap-3">
          {!hasCurve && (
            <button
              type="button"
              onClick={() =>
                setPoints([
                  { x: 0, y: ends[0] / 100, in: null, out: null },
                  { x: 1, y: ends[1] / 100, in: null, out: null },
                ])
              }
              disabled={disabled}
              className={LINK}
            >
              {t('slice.mixes.addCurve')}
            </button>
          )}
          {points && (
            <button type="button" onClick={addPoint} disabled={disabled} className={LINK}>
              {t('slice.mixes.addPoint')}
            </button>
          )}
          {hasCurve && (
            <button type="button" onClick={() => change({ curve: '' })} disabled={disabled} className={LINK}>
              {t('slice.mixes.removeCurve')}
            </button>
          )}
        </div>
      </div>

      <div className="flex items-center justify-between gap-2">
        <label className="flex items-center gap-2 text-white">
          <input
            type="checkbox"
            checked={edit?.per_part ?? mix.per_part}
            onChange={(e) => change({ per_part: e.target.checked })}
            disabled={disabled}
            className="accent-bambu-green w-3.5 h-3.5 disabled:opacity-40"
          />
          {t('slice.mixes.perPart')}
        </label>
        {back}
      </div>
    </div>
  );
}
