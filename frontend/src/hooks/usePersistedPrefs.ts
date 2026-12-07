import { useCallback, useRef, useState } from 'react';

/** One parser per field: the stored value, whatever it is, to the field's type — or `undefined` to drop it. */
export type PrefsSchema<T> = { [K in keyof T]: (raw: unknown) => T[K] | undefined };

type Stored = Record<string, unknown>;

function readStored(storageKey: string): Stored {
  try {
    const raw = localStorage.getItem(storageKey);
    if (raw == null) return {};
    const parsed: unknown = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as Stored) : {};
  } catch {
    return {};
  }
}

/**
 * A page's display preferences as ONE object in localStorage — a view, a toggle, whatever the page
 * adds next — kept per viewer, like `usePersistedState`. Never the place in a list (that is the URL's).
 *
 * Each field is read through its own parser and falls back to its own default: a field the stored
 * object lacks (added since), holds garbage or an old value, does not reset the others. A field the
 * page does not know (written by a newer build, or since retired) stays in storage untouched, so
 * switching builds loses nothing. Storage can be missing or throw; the defaults always render.
 *
 * `update` takes a patch: only the fields it names change.
 */
export function usePersistedPrefs<T extends Record<string, unknown>>(
  storageKey: string,
  defaults: T,
  schema: PrefsSchema<T>,
): [T, (patch: Partial<T>) => void] {
  const [prefs, setPrefs] = useState<T>(() => {
    const stored = readStored(storageKey);
    const out = { ...defaults };
    for (const key of Object.keys(schema) as (keyof T)[]) {
      const value = schema[key](stored[key as string]);
      if (value !== undefined) out[key] = value;
    }
    return out;
  });
  // The value the next patch applies to, so two patches in one tick both land.
  const current = useRef(prefs);

  const update = useCallback((patch: Partial<T>) => {
    const next = { ...current.current, ...patch };
    current.current = next;
    setPrefs(next);
    try {
      localStorage.setItem(storageKey, JSON.stringify({ ...readStored(storageKey), ...next }));
    } catch {
      // A preference that cannot be remembered still applies for this visit.
    }
  }, [storageKey]);

  return [prefs, update];
}

/** A field parser that takes only the given values. */
export function oneOf<V extends string>(values: readonly V[]): (raw: unknown) => V | undefined {
  return (raw) => (typeof raw === 'string' && (values as readonly string[]).includes(raw) ? (raw as V) : undefined);
}

/** A field parser for an on/off switch. */
export function aBoolean(raw: unknown): boolean | undefined {
  return typeof raw === 'boolean' ? raw : undefined;
}

/** A field parser for a list of names: what is not a string is dropped, a non-list is no value. */
export function aStringList(raw: unknown): string[] | undefined {
  return Array.isArray(raw) ? raw.filter((value): value is string => typeof value === 'string') : undefined;
}
