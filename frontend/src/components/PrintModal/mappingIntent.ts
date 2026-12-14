import type { PerPrinterConfig } from '../../hooks/useMultiPrinterFilamentMapping';

/** A rejected display match must not erase the physical choice before validation. */
export function mappingWithManualChoices(mapping: number[] | undefined, manual: Record<number, number>): number[] | undefined {
  const slots = Object.keys(manual).map(Number).filter(slot => slot > 0);
  if (!slots.length) return mapping;
  const result = Array.from({ length: Math.max(mapping?.length ?? 0, ...slots) }, (_, i) => mapping?.[i] ?? -1);
  for (const slot of slots) result[slot - 1] = manual[slot];
  return result;
}

/** The plan a person's hand-set slots sit on (G03 R6-M1, R7-L2).
 *
 * The first slot set by hand pins the whole target, so the slots nobody touched
 * take what the panel showed for them: the server's plan once it has answered,
 * never this dialog's own provisional match, which ranks differently. That plan
 * is kept apart from the person's own choices -- `mappingWithManualChoices(seed ??
 * provisional, manual)` is what goes out -- so only the touched slots read as
 * hand-picked, and undoing the last of them makes the target automatic again.
 *
 * Captured at the first hand-set slot and kept while any is set; gone with the
 * last. Without a plan from the server (none yet, or it could not route) the seed
 * is what the panel showed instead -- a printer card its provisional match, a
 * panel nothing -- and the provisional match fills the rest; the preview of the
 * pinned mapping shows them before the submit.
 */
export function handSetSeed(
  previousManual: Record<number, number>, previousSeed: number[] | undefined,
  nextManual: Record<number, number>, shown: number[] | null | undefined,
): number[] | undefined {
  if (Object.keys(nextManual).length === 0) return undefined;
  if (Object.keys(previousManual).length > 0) return previousSeed;
  return Array.isArray(shown) ? [...shown] : undefined;
}

/** Physical tray IDs have meaning only inside the target where they were picked. */
export function targetHasManualMapping(input: {
  printerCount: number; multiPlate: boolean; plateId: number | null;
  manual: Record<number, number>; byPlate: Record<number, Record<number, number>>;
  config?: PerPrinterConfig; storedPinned: boolean;
}): boolean {
  if (input.printerCount > 1) {
    // A printer's own mapping with no slot set by hand (the last one undone) is automatic.
    return !input.multiPlate && !!input.config && !input.config.useDefault && !input.config.autoConfigured &&
      Object.keys(input.config.manualMappings ?? {}).length > 0;
  }
  if (input.multiPlate) return input.plateId !== null && Object.keys(input.byPlate[input.plateId] ?? {}).length > 0;
  return Object.keys(input.manual).length > 0 || input.storedPinned;
}
