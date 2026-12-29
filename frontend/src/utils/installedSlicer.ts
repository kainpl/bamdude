import type { InstalledSlicerState, SlicerHealth } from '../api/client';

const PASSING: readonly InstalledSlicerState[] = ['starting', 'restarting', 'presets_downloading'];

/** The state changes by itself soon: the slicer is starting, or its presets are on their way. */
export function isPassing(state: InstalledSlicerState | undefined): boolean {
  return state !== undefined && PASSING.includes(state);
}

/** How often to ask again about a slicer in such a state. */
export const PASSING_POLL_MS = 2_000;

const numbers = (version: string) => version.split('.').map(Number).join('.');

/** The version this BamDude was checked with, when the installed slicer is of another one. */
export function checkedWithAnother(
  slicer: Pick<SlicerHealth, 'version' | 'checked_version'> | undefined,
): string | null {
  if (!slicer?.version || !slicer.checked_version) return null;
  return numbers(slicer.version) === numbers(slicer.checked_version) ? null : slicer.checked_version;
}
