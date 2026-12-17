import type { MixedFilament } from '../types/plates';

/** A plate filament as a mix reads its component's colour from (the plate's or the requirements' list). */
export interface MixSourceFilament {
  slot_id?: number;
  color: string;
  type?: string;
}

/**
 * One component of a mix as the plate lists show it (G01·Н §8). `share` is its whole percent of
 * a mix of fixed shares; `bottom` / `top` its percent at either end of a gradient; all `null`
 * when the file gives none. `colour` is `#rrggbb`, or `null` when the plate does not list the slot.
 */
export interface MixPart {
  slot: number;
  colour: string | null;
  share: number | null;
  bottom: number | null;
  top: number | null;
}

function hex6(colour: string | null | undefined): string | null {
  const match = /^#?([0-9a-f]{6})(?:[0-9a-f]{2})?$/i.exec((colour ?? '').trim());
  return match ? `#${match[1].toLowerCase()}` : null;
}

/** Whole percents of `fractions` that add up to what they round to together (largest remainder). */
export function wholePercents(fractions: number[]): number[] {
  const exact = fractions.map((fraction) => Math.max(0, fraction) * 100);
  const floors = exact.map(Math.floor);
  let left = Math.round(exact.reduce((sum, value) => sum + value, 0)) - floors.reduce((sum, value) => sum + value, 0);
  const order = exact.map((value, index) => ({ index, rest: value - floors[index] })).sort((a, b) => b.rest - a.rest);
  for (const { index } of order) {
    if (left <= 0) break;
    floors[index] += 1;
    left -= 1;
  }
  return floors;
}

function isGradient(mix: MixedFilament): mix is MixedFilament & { gradient: [number, number] } {
  return mix.gradient != null && mix.components.length === 2;
}

/** The components of `mix` with their colours from `filaments` and their shares. */
export function mixParts(mix: MixedFilament, filaments: MixSourceFilament[] | null | undefined): MixPart[] {
  const colourOf = (slot: number) => hex6(filaments?.find((filament) => filament.slot_id === slot)?.color);
  const shares = !isGradient(mix) && mix.ratios && mix.ratios.length === mix.components.length
    ? wholePercents(mix.ratios)
    : null;
  return mix.components.map((slot, index) => {
    if (isGradient(mix)) {
      const [bottom, top] = mix.gradient.map((first) => Math.round((index === 0 ? first : 1 - first) * 100));
      return { slot, colour: colourOf(slot), share: null, bottom, top };
    }
    return { slot, colour: colourOf(slot), share: shares ? shares[index] : null, bottom: null, top: null };
  });
}

function blend(colours: string[], weights: number[]): string {
  const channel = (offset: number) => Math.round(
    colours.reduce((sum, colour, index) => sum + parseInt(colour.slice(offset, offset + 2), 16) * weights[index], 0),
  );
  return `#${[1, 3, 5].map((offset) => channel(offset).toString(16).padStart(2, '0')).join('')}`;
}

/**
 * The CSS background of a mix's swatch: the mix's own colour, or for a gradient one that runs
 * from the colour it starts with at the bottom to the one it ends with at the top (the two
 * components blended by their shares there). A gradient whose component colours the plate does
 * not list falls back to the mix's colour.
 */
export function mixSwatch(mix: MixedFilament, filaments: MixSourceFilament[] | null | undefined): string {
  const own = hex6(mix.colour) ?? '#888888';
  if (!isGradient(mix)) return own;
  const parts = mixParts(mix, filaments);
  const colours = parts.map((part) => part.colour);
  if (colours.some((colour) => colour == null)) return own;
  const [bottom, top] = mix.gradient.map((first) => blend(colours as string[], [first, 1 - first]));
  return `linear-gradient(to top, ${bottom}, ${top})`;
}
