import { useTranslation } from 'react-i18next';
import type { PartPrintParams as Params } from '../../../api/client';
import { formatDuration } from '../../../utils/date';
import { formatWeight } from '../../../utils/weight';
import { useLabels } from '../../drukarmy/requestText';

/** How a part is printed, as its source says: what the slicer is set to in one line, the rest in its
 *  hint. A value nobody could read stands as it came. Nothing for a part without any. */
export function PartPrintParams({ params }: { params: Params | null | undefined }) {
  const { t } = useTranslation();
  const label = useLabels();
  if (!params) return null;

  const named = (name: string, value: string) =>
    t('products.partParams.fact', { name: t(`products.partParams.${name}`), value });
  const said = <K extends keyof Params>(key: K, name: string, word: (value: NonNullable<Params[K]>) => string) => {
    const value = params[key];
    if (value !== null && value !== undefined) return word(value);
    return key in params.unread ? named(name, params.unread[key]) : null;
  };
  const plain = (name: string) => (value: string | number) => named(name, String(value));
  const grams = (name: string) => (value: number) => (value > 0 ? named(name, formatWeight(value, t)) : null) as string;

  const slicer = [
    said('layer_height', 'layerHeight', (value) => t('products.partParams.mm', { value })),
    said('wall_loops', 'walls', (count) => t('products.partParams.wallCount', { count })),
    said('infill_percent', 'infill', (value) => t('products.partParams.infillPercent', { value })),
    params.materials?.join(', '),
  ].filter(Boolean);
  const rest = [
    said('top_layers', 'topLayers', plain('topLayers')),
    said('bottom_layers', 'bottomLayers', plain('bottomLayers')),
    said('infill_type', 'infillType', plain('infillType')),
    said('supports', 'supports', (value) => named('supports', t(value ? 'common.yes' : 'common.no'))),
    params.nozzles && named('nozzle', params.nozzles.join(', ')),
    said('color', 'color', (value) => named('color', label.color(value))),
    said('print_minutes', 'printTime', (value) => named('printTime', formatDuration(value * 60, t))),
    said('weight_g', 'weight', grams('weight')),
    said('supports_g', 'supportsWeight', grams('supportsWeight')),
    params.notes,
  ].filter(Boolean);
  if (slicer.length + rest.length === 0) return null;
  return (
    <small
      data-testid="part-print-params"
      data-hint={slicer.length > 0 && rest.length > 0 ? rest.join('\n') : undefined}
      className="block text-xs text-bambu-gray break-words"
    >
      {(slicer.length > 0 ? slicer : rest).join(' · ')}
    </small>
  );
}
