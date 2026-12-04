import type { StockItem } from '../../api/client';
import { AssembleDialog } from './AssembleDialog';
import type { FinishedAction } from './FinishedGoodsTable';
import { IssueDialog } from './IssueDialog';
import { StockMoveDialog } from './StockMoveDialog';
import { StockParamsDialog } from './StockParamsDialog';
import { WriteOffDialog } from './WriteOffDialog';

/** Which dialog is open, and for which position — none for the header's product-first flows;
 *  `productId` alone for a product whose configuration is chosen in the dialog (a free-parts
 *  row's «Assemble», WS-13 E12 D03 / R01). `write_off` is the header's batch write-off. */
export type StockDialogState =
  | { kind: Exclude<FinishedAction, 'open'> | 'write_off'; item?: StockItem; productId?: number }
  | null;

/** The finished-goods dialogs, one at a time — shared by the Stock page and the position page. */
export function StockDialogs({ dialog, onClose }: { dialog: StockDialogState; onClose: () => void }) {
  if (!dialog) return null;
  if (dialog.kind === 'assemble') return <AssembleDialog item={dialog.item} productId={dialog.productId} onClose={onClose} />;
  if (dialog.kind === 'params') return dialog.item ? <StockParamsDialog item={dialog.item} onClose={onClose} /> : null;
  // Several rows, one dispatch note — a position's «Issue» starts with that position picked.
  if (dialog.kind === 'issue') return <IssueDialog initialItem={dialog.item} onClose={onClose} />;
  if (dialog.kind === 'write_off') return <WriteOffDialog onClose={onClose} />;
  return <StockMoveDialog kind={dialog.kind} item={dialog.item} onClose={onClose} />;
}
