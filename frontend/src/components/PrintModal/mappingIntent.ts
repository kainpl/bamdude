import type { PerPrinterConfig } from '../../hooks/useMultiPrinterFilamentMapping';

/** A rejected display match must not erase the physical choice before validation. */
export function mappingWithManualChoices(mapping: number[] | undefined, manual: Record<number, number>): number[] | undefined {
  const slots = Object.keys(manual).map(Number).filter(slot => slot > 0);
  if (!slots.length) return mapping;
  const result = Array.from({ length: Math.max(mapping?.length ?? 0, ...slots) }, (_, i) => mapping?.[i] ?? -1);
  for (const slot of slots) result[slot - 1] = manual[slot];
  return result;
}

/** What a person's slot choice starts from (G03 R6-M1).
 *
 * The first slot set by hand pins the whole target, so the slots nobody touched
 * take what the panel showed for them -- the server's plan once it has answered,
 * never this dialog's own provisional match, which ranks differently. Until then
 * the panel shows nothing of the server's and the touched slot is pinned alone;
 * the provisional match fills the rest at submit, as it is what was shown. Slots
 * already set by hand are kept as they are. A slot the plan left unmapped (-1) is
 * not pinned.
 */
export function handSetStart(
  manual: Record<number, number>, shown: number[] | null | undefined,
  fromShown: boolean = Object.keys(manual).length === 0,
): Record<number, number> {
  if (!fromShown) return { ...manual };
  return Object.fromEntries((shown ?? []).flatMap((tray, index) => tray >= 0 ? [[index + 1, tray]] : []));
}

/** Physical tray IDs have meaning only inside the target where they were picked. */
export function targetHasManualMapping(input: {
  printerCount: number; multiPlate: boolean; plateId: number | null;
  manual: Record<number, number>; byPlate: Record<number, Record<number, number>>;
  config?: PerPrinterConfig; storedPinned: boolean;
}): boolean {
  if (input.printerCount > 1) {
    return !input.multiPlate && !!input.config && !input.config.useDefault && !input.config.autoConfigured;
  }
  if (input.multiPlate) return input.plateId !== null && Object.keys(input.byPlate[input.plateId] ?? {}).length > 0;
  return Object.keys(input.manual).length > 0 || input.storedPinned;
}
