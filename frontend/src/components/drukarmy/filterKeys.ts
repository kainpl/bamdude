import { DRUKARMY_COLORS, DRUKARMY_DIFFICULTIES, DRUKARMY_NOZZLES } from './requestText';

/** The address parameters a filter lives in: the server takes them under the same names. */
export const FILTER_KEYS = [
  'quality_passed',
  'no_post_processing',
  'material',
  'batch_weight_max',
  'size_min',
  'size_max',
  'printer_model',
  'difficulty',
  'nozzle',
  'color',
  'region',
] as const;
export type FilterKey = (typeof FILTER_KEYS)[number];
export type ChosenFilters = Record<FilterKey, string[]>;

/** Millimetres. */
export const SIZE_MAX = 10000;
/** Grams. */
export const WEIGHT_MAX = 1_000_000;

const oneOf = (values: readonly string[]) => (value: string) => values.includes(value);
const size = (value: string) => /^[0-9]{1,5}$/.test(value) && Number(value) <= SIZE_MAX;
/** What the server takes under each name; anything else in an address is no filter. */
const TAKES: Record<FilterKey, (value: string) => boolean> = {
  quality_passed: oneOf(['true']),
  no_post_processing: oneOf(['true']),
  material: (value) => /^[0-9]{1,9}$/.test(value),
  batch_weight_max: (value) => /^[1-9][0-9]{0,6}$/.test(value) && Number(value) <= WEIGHT_MAX,
  size_min: size,
  size_max: size,
  printer_model: (value) => /^[\w -]{1,50}$/.test(value),
  difficulty: oneOf(DRUKARMY_DIFFICULTIES),
  nozzle: oneOf(DRUKARMY_NOZZLES),
  color: oneOf(DRUKARMY_COLORS),
  region: (value) => value.trim() !== '' && value.length <= 100 && !value.includes(','),
};
const ONE_VALUE: FilterKey[] = ['quality_passed', 'no_post_processing', 'batch_weight_max', 'size_min', 'size_max'];
/** The server's own cap on a list. */
const MOST = 50;

/** The filters an address asks for, typed by hand or kept from another day included. */
export function chosenFilters(address: URLSearchParams): ChosenFilters {
  return Object.fromEntries(
    FILTER_KEYS.map((key) => [
      key,
      [...new Set(address.getAll(key).filter(TAKES[key]))].slice(0, ONE_VALUE.includes(key) ? 1 : MOST),
    ]),
  ) as ChosenFilters;
}
