import { compareNames } from './nameOrder';

export const compareLocationNames = compareNames;

/** The same rule for whatever carries a name — a location row, a printer, a queue. */
export function byLocationName<T>(name: (item: T) => string | null | undefined) {
  return (a: T, b: T) => compareLocationNames(name(a) || '', name(b) || '');
}
