import { useTranslation } from 'react-i18next';
import type { PartPrintParams as Params } from '../../../api/client';
import { useParamWords, type ParamKey } from './paramWords';

/** What does not fit the line of the slicer's settings. The colour is a wish, the times and weights an estimate. */
const REST = [
  'top_layers', 'bottom_layers', 'infill_type', 'supports', 'nozzles', 'color', 'print_minutes', 'weight_g', 'supports_g',
] as const satisfies readonly ParamKey[];

/** What was read, in the words given; else what nobody could read, under its name. */
function useSaid() {
  const words = useParamWords();
  const said = <K extends ParamKey>(params: Params, key: K, word: (value: NonNullable<Params[K]>) => string) => {
    const value = params[key];
    if (value !== null && value !== undefined) return word(value);
    return key in params.unread ? words.fact(key, params.unread[key]) : null;
  };
  return {
    said,
    // A weight of nothing is a weight nobody gave.
    facts: (params: Params, keys: readonly ParamKey[]) =>
      keys.map((key) => said(params, key, (value) => (value === 0 && key.endsWith('_g') ? '' : words.fact(key, value)))),
  };
}

/** How a part is printed, as its source says: what the slicer is set to in one line, the rest in its
 *  hint. A value nobody could read stands as it came. Nothing for a part without any. */
export function PartPrintParams({ params }: { params: Params | null | undefined }) {
  const { t } = useTranslation();
  const { said, facts } = useSaid();
  if (!params) return null;

  const slicer = [
    said(params, 'layer_height', (value) => t('products.partParams.mm', { value })),
    said(params, 'wall_loops', (count) => t('products.partParams.wallCount', { count })),
    said(params, 'infill_percent', (value) => t('products.partParams.infillPercent', { value })),
    said(params, 'materials', (value) => value.join(', ')),
  ].filter(Boolean);
  const rest = [...facts(params, REST), params.notes].filter(Boolean);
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

/** What one file takes and what its source says of it: beside a group that has said how it is printed. */
export function PartPrintEstimate({ params }: { params: Params | null }) {
  const { facts } = useSaid();
  if (!params) return null;
  const said = [...facts(params, ['print_minutes', 'weight_g', 'supports_g']), params.notes].filter(Boolean);
  return said.length > 0 && <small className="block text-xs text-bambu-gray break-words">{said.join(' · ')}</small>;
}
