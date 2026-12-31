import { useTranslation } from 'react-i18next';
import type { PartPrintParams as Params } from '../../../api/client';
import { formatDuration } from '../../../utils/date';
import { formatWeight } from '../../../utils/weight';
import { useLabels } from '../../drukarmy/requestText';

/** The print parameters by the names of their texts. */
const NAMES: Record<Exclude<keyof Params, 'unread' | 'source'>, string> = {
  layer_height: 'layerHeight',
  wall_loops: 'walls',
  top_layers: 'topLayers',
  bottom_layers: 'bottomLayers',
  infill_percent: 'infill',
  infill_type: 'infillType',
  supports: 'supports',
  materials: 'materials',
  nozzles: 'nozzle',
  color: 'color',
  print_minutes: 'printTime',
  weight_g: 'weight',
  supports_g: 'supportsWeight',
  notes: 'notes',
};
export type ParamKey = keyof typeof NAMES;
export const PARAM_KEYS = Object.keys(NAMES) as ParamKey[];

/** A print parameter in words: its name, and its value. A value nobody could read stands as it came. */
export function useParamWords() {
  const { t } = useTranslation();
  const label = useLabels();
  const value = (key: ParamKey, said: unknown): string => {
    if (Array.isArray(said)) return said.join(', ');
    if (typeof said === 'boolean') return t(said ? 'common.yes' : 'common.no');
    if (key === 'color') return label.color(String(said));
    if (typeof said === 'number' && key === 'print_minutes') return formatDuration(said * 60, t);
    if (typeof said === 'number' && (key === 'weight_g' || key === 'supports_g')) return formatWeight(said, t);
    return String(said);
  };
  const name = (key: ParamKey) => t(`products.partParams.${NAMES[key]}`);
  return { name, value, fact: (key: ParamKey, said: unknown) => t('products.partParams.fact', { name: name(key), value: value(key, said) }) };
}

/** What was read, in the words given; else what nobody could read, under its name. */
export function useSaid() {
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

/** The time and the weight a source gave with the parameters, in words. */
export function usePrintEstimate() {
  const { facts } = useSaid();
  return (params: Params | null | undefined) =>
    params ? facts(params, ['print_minutes', 'weight_g', 'supports_g']).filter((fact) => fact !== null && fact !== '') : [];
}

/** The same names over the fields a person types them in, with their units. */
export function useParamLabel() {
  const { t } = useTranslation();
  const words = useParamWords();
  return (key: ParamKey) => {
    if (key === 'layer_height') return t('products.partDialog.params.layerHeight');
    if (key === 'infill_percent') return t('products.partDialog.params.infill');
    if (key === 'nozzles') return t('products.partDialog.params.nozzles');
    return words.name(key);
  };
}
