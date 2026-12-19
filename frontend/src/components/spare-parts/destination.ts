/**
 * A removed part's destination as the dialogs hold it, what it still lacks, and what is sent.
 * Nothing is chosen for the person: a fresh draft has no kind.
 */
import type { SparePartDestination } from '../../api/client';

export interface DestinationDraft {
  kind: SparePartDestination['kind'] | null;
  printerId: string;
  place: string;
  shelf: string;
  /** Retired: its remainder written off as a loss rather than to its carrier. Never assumed. */
  asLoss: boolean;
}

export const EMPTY_DESTINATION: DestinationDraft = { kind: null, printerId: '', place: '', shelf: '', asLoss: false };

/** What is missing before a destination can be sent, as a locale key — or null. */
export function destinationProblem(draft: DestinationDraft): string | null {
  if (draft.kind === null) return 'spareParts.destination.choose';
  if (draft.kind === 'printer' && !draft.printerId) return 'spareParts.destination.choosePrinter';
  return null;
}

export function destinationOut(draft: DestinationDraft, reason: string): SparePartDestination {
  return {
    kind: draft.kind!,
    printer_id: draft.kind === 'printer' ? Number(draft.printerId) : null,
    place: draft.kind === 'printer' ? draft.place.trim() || null : null,
    shelf_location: draft.kind === 'stock' ? draft.shelf.trim() || null : null,
    reason: reason.trim() || null,
    as_loss: draft.kind === 'retired' && draft.asLoss,
  };
}
