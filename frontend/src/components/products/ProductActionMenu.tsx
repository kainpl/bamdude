import { useTranslation } from 'react-i18next';
import { BookPlus, ClipboardPlus, Copy, Download, Eye, EyeOff, Merge, Pencil, RefreshCw, Trash2 } from 'lucide-react';
import type { ReactNode } from 'react';
import { CardActionMenu, CardActionMenuItem } from '../CardActionMenu';
import type { ProductAction, ProductActionsHost, ProductRef } from './productActions/useProductActions';

const ICON: Record<ProductAction, ReactNode> = {
  edit: <Pencil className="w-4 h-4" />,
  toOrder: <ClipboardPlus className="w-4 h-4" />,
  duplicate: <Copy className="w-4 h-4" />,
  export: <Download className="w-4 h-4" />,
  hide: <EyeOff className="w-4 h-4" />,
  show: <Eye className="w-4 h-4" />,
  promote: <BookPlus className="w-4 h-4" />,
  merge: <Merge className="w-4 h-4" />,
  delete: <Trash2 className="w-4 h-4" />,
};

/** The actions that are one request with no dialog — while one runs, none of them is sent. */
const REQUESTS: ReadonlySet<ProductAction> = new Set(['duplicate', 'export', 'hide', 'show']);

/** The product page's own «Re-read…» goes before these (the mockup's order, WS-13 E9 B02). */
const AFTER_REREAD: ReadonlySet<ProductAction> = new Set(['hide', 'show', 'promote', 'merge', 'delete']);

/**
 * The one menu of a catalog product (WS-13 E8 F02) — the card and the table row both
 * render THIS, and every item is the page's action host (`useProductActions`): which
 * items a product offers to this user, what each does, and that a request still running
 * makes its item say so and send nothing more.
 *
 * The product page (WS-13 E9 B02) shows «Edit» and «Add to order» as buttons, so its menu
 * leaves them out (`exclude`), and adds its own «Re-read the card from a file…» (`reread`,
 * given only to somebody who may change the product) after «Export ZIP».
 */
export function ProductActionMenu<P extends ProductRef>({
  product,
  actions,
  testId = 'product-menu',
  exclude = [],
  reread,
}: {
  product: P;
  actions: ProductActionsHost<P>;
  testId?: string;
  exclude?: readonly ProductAction[];
  reread?: () => void;
}) {
  const { t } = useTranslation();
  const pending = actions.pending(product);
  const label = (action: ProductAction) => {
    if (action === 'duplicate' && pending === 'duplicate') return t('products.actions.duplicating');
    return t(`products.card.menu.${action}`);
  };

  const offered = actions.available(product).filter((action) => !exclude.includes(action));
  // One ordered list: «Re-read…» before the first of hide / show / promote / merge / delete — or
  // last, when none of them is offered.
  const items: (ProductAction | 'reread')[] = [...offered];
  if (reread) {
    const firstAfter = offered.findIndex((action) => AFTER_REREAD.has(action));
    items.splice(firstAfter === -1 ? offered.length : firstAfter, 0, 'reread');
  }

  return (
    // «Re-read the card from a file…» and «Merge into another…» are longer than the usual 180 px:
    // a fixed width clipped them and squeezed the icon away (WS-13 E9 runner, 1440).
    <CardActionMenu label={t('common.actions')} testId={testId} width={reread || offered.includes('merge') ? 'max-content' : undefined}>
      {(close) => (
        <>
          {items.map((action) =>
            action === 'reread' ? (
              <CardActionMenuItem
                key="reread"
                onSelect={() => {
                  close();
                  reread?.();
                }}
              >
                <RefreshCw className="w-4 h-4" />
                {t('products.detail.menu.reread')}
              </CardActionMenuItem>
            ) : (
              <CardActionMenuItem
                key={action}
                danger={action === 'delete'}
                // A request of this product's still running: the request items wait (F03, F04).
                disabled={pending != null && REQUESTS.has(action)}
                onSelect={() => {
                  close();
                  actions.run(action, product);
                }}
              >
                {ICON[action]}
                {label(action)}
              </CardActionMenuItem>
            ),
          )}
        </>
      )}
    </CardActionMenu>
  );
}
