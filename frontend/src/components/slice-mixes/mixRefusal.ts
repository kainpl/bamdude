import type { TFunction } from 'i18next';

/** What a mix's refusal names: its slot IN THE FILE, why it is broken, the field an edit was refused for. */
export interface MixRefusalFacts {
  slot?: unknown;
  reason?: unknown;
  field?: unknown;
}

/**
 * Why Bambu Studio would not slice a mix, said with the number the dialog shows for it (G01·Н §9);
 * `null` for a reason this dialog does not know.
 */
export function brokenMixText(t: TFunction, reason: unknown, slot: number): string | null {
  switch (reason) {
    case 'component_missing':
      return t('slice.mixes.broken.componentMissing', { slot });
    case 'component_not_physical':
      return t('slice.mixes.broken.componentNotPhysical', { slot });
    case 'types_differ':
      return t('slice.mixes.broken.typesDiffer', { slot });
    case 'diameters_differ':
      return t('slice.mixes.broken.diametersDiffer', { slot });
    default:
      return null;
  }
}

/**
 * A refusal about the project's mixes said again from its code and facts, with the number the dialog
 * shows for the mix (`shown` takes the slot IN THE FILE, G01·Н §10) – never the server's sentence,
 * which names the slot in the file. `null` for any other refusal, or facts this dialog cannot say.
 */
export function mixRefusalText(
  t: TFunction,
  code: string | null | undefined,
  facts: MixRefusalFacts,
  shown: (fileSlot: number) => number,
): string | null {
  if (code === 'mixed_filament_order') return t('slice.mixes.order');
  const slot = typeof facts.slot === 'number' && Number.isSafeInteger(facts.slot) ? shown(facts.slot) : null;
  if (slot === null) return null;
  if (code === 'mixed_filament_broken') return brokenMixText(t, facts.reason, slot);
  if (code !== 'mixed_filament_edit_invalid') return null;
  switch (facts.field) {
    case 'ratios':
      return t('slice.mixes.editInvalid.ratios', { slot });
    case 'gradient':
      return t('slice.mixes.editInvalid.gradient', { slot });
    case 'curve':
      return t('slice.mixes.editInvalid.curve', { slot });
    case 'per_part':
      return t('slice.mixes.editInvalid.perPart', { slot });
    case 'slot':
      return t('slice.mixes.editInvalid.slot', { slot });
    default:
      return null;
  }
}
