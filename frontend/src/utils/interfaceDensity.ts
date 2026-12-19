import { useSyncExternalStore } from 'react';

/**
 * How dense this browser draws the interface: the base font size and the
 * spacing step, chosen per browser (Settings → General → Appearance) and kept
 * in localStorage like the theme and the interface language — a wall display
 * and the same person's laptop want different sizes.
 *
 * Tailwind 4 draws every spacing utility as `calc(var(--spacing) * N)` and
 * every text size as `var(--text-*)`, so the whole look follows a few custom
 * properties set on <html>. Sizes written in pixels (`w-[240px]`,
 * `text-[11px]`) keep their size; the sidebar (`w-64`) narrows with the step.
 */
export interface InterfaceDensity {
  /** The base font size in px; every text size scales from it. */
  fontPx: number;
  /** The spacing step in percent of Tailwind's 0.25rem. */
  spacingPercent: number;
}

export const DENSITY_STORAGE_KEY = 'bamdude_interface_density';
export const DENSITY_STANDARD: InterfaceDensity = { fontPx: 16, spacingPercent: 100 };
export const DENSITY_COMPACT: InterfaceDensity = { fontPx: 15, spacingPercent: 80 };
export const FONT_PX_RANGE = { min: 12, max: 18, step: 0.5 } as const;
export const SPACING_PERCENT_RANGE = { min: 70, max: 110, step: 5 } as const;

/** Tailwind's own text sizes in rem, at a 16px base. */
const TEXT_REM: Record<string, number> = {
  xs: 0.75, sm: 0.875, base: 1, lg: 1.125, xl: 1.25, '2xl': 1.5, '3xl': 1.875, '4xl': 2.25,
  '5xl': 3, '6xl': 3.75, '7xl': 4.5, '8xl': 6, '9xl': 8,
};
const SPACING_REM = 0.25;
const CHANGED = 'bamdude:interface-density';

function onStep(value: unknown, range: { min: number; max: number; step: number }, fallback: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback;
  const stepped = Math.round(value / range.step) * range.step;
  return Math.min(range.max, Math.max(range.min, stepped));
}

function settled(d: Partial<InterfaceDensity> | null | undefined): InterfaceDensity {
  return {
    fontPx: onStep(d?.fontPx, FONT_PX_RANGE, DENSITY_STANDARD.fontPx),
    spacingPercent: onStep(d?.spacingPercent, SPACING_PERCENT_RANGE, DENSITY_STANDARD.spacingPercent),
  };
}

const isStandard = (d: InterfaceDensity) =>
  d.fontPx === DENSITY_STANDARD.fontPx && d.spacingPercent === DENSITY_STANDARD.spacingPercent;

const rem = (value: number) => `${Number(value.toFixed(4))}rem`;

function storedRaw(): string | null {
  try {
    return localStorage.getItem(DENSITY_STORAGE_KEY);
  } catch {
    return null;
  }
}

function parsed(raw: string | null): InterfaceDensity {
  if (!raw) return DENSITY_STANDARD;
  try {
    return settled(JSON.parse(raw));
  } catch {
    return DENSITY_STANDARD;
  }
}

/** What this browser chose, settled into range; the standard look when nothing (readable) is stored. */
export function readDensity(): InterfaceDensity {
  return parsed(storedRaw());
}

/** Draws the page at a density; the standard look removes every property again. */
export function applyDensity(d: InterfaceDensity, root: HTMLElement = document.documentElement): void {
  const names = ['--spacing', ...Object.keys(TEXT_REM).map((k) => `--text-${k}`)];
  if (isStandard(d)) {
    for (const name of names) root.style.removeProperty(name);
    return;
  }
  root.style.setProperty('--spacing', rem((SPACING_REM * d.spacingPercent) / 100));
  const scale = d.fontPx / DENSITY_STANDARD.fontPx;
  for (const [key, size] of Object.entries(TEXT_REM)) root.style.setProperty(`--text-${key}`, rem(size * scale));
}

/** Stores, applies and announces a choice; returns it as stored. */
export function saveDensity(d: InterfaceDensity): InterfaceDensity {
  const value = settled(d);
  try {
    if (isStandard(value)) localStorage.removeItem(DENSITY_STORAGE_KEY);
    else localStorage.setItem(DENSITY_STORAGE_KEY, JSON.stringify(value));
  } catch {
    // A browser that refuses storage still gets the look for this page.
  }
  applyDensity(value);
  window.dispatchEvent(new Event(CHANGED));
  return value;
}

function subscribe(onChange: () => void): () => void {
  // Another tab of this browser changed it: follow it here too.
  const stored = (e: StorageEvent) => {
    if (e.key !== DENSITY_STORAGE_KEY) return;
    applyDensity(readDensity());
    onChange();
  };
  window.addEventListener(CHANGED, onChange);
  window.addEventListener('storage', stored);
  return () => {
    window.removeEventListener(CHANGED, onChange);
    window.removeEventListener('storage', stored);
  };
}

// One object per stored string, so useSyncExternalStore sees a stable snapshot.
let cachedRaw: string | null | undefined;
let cached: InterfaceDensity = DENSITY_STANDARD;

function current(): InterfaceDensity {
  const raw = storedRaw();
  if (raw !== cachedRaw) {
    cachedRaw = raw;
    cached = parsed(raw);
  }
  return cached;
}

/** This browser's density, kept current when it is saved anywhere on the page or in another tab. */
export function useInterfaceDensity(): InterfaceDensity {
  return useSyncExternalStore(subscribe, current);
}
