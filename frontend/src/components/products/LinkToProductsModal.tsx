import { useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link2, Loader2, Package, X } from 'lucide-react';
import { api } from '../../api/client';
import { invalidateProductCatalog, invalidateProductFiles } from '../../utils/queryInvalidation';
import type { ProductRef } from '../../api/client';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { useToast } from '../../contexts/ToastContext';
import { selectableProducts } from '../../utils/projects';
import { useBoundIds } from '../../hooks/useBoundIds';

/** What the modal needs of the row it was opened from. A file and a folder
 *  differ only in which name field they carry and which update call saves
 *  them — everything else about the question is identical, which is why the
 *  File Manager's two nearly identical inline modals are one component now. */
export interface LinkToProductsItem {
  id: number;
  /** Folders. */
  name?: string;
  /** Files. */
  filename?: string;
  /** Files again, and the one the operator actually reads: the name out of the
   *  3MF. A row shown as "Flask lid v3" must not turn into
   *  `20260901_154302_lid.gcode.3mf` in the dialog that asks about it. */
  print_name?: string | null;
  /** Folders and the single-file response carry full refs… */
  products?: ProductRef[];
  /** …the FILE LIST carries ids only. ⚠️ Both are read when seeding the
   *  selection: a file opened from the list has `product_ids` and no
   *  `products`, and reading only the latter would open the dialog with
   *  nothing ticked — then save that emptiness over the real links. */
  product_ids?: number[];
}

interface LinkToProductsModalProps {
  kind: 'file' | 'folder';
  item: LinkToProductsItem;
  onClose: () => void;
}

/**
 * Link one library file or folder to the products it is a design for.
 *
 * ⚠️ **The chip set IS the answer.** Saving with nothing selected is the
 * explicit "unlink from everything" path — `product_ids: []` — not a no-op, so
 * there is no separate red "wipe all" button to disagree with the chips.
 *
 * ⚠️ **A folder link cascades to its files server-side**, so the file list has
 * to be invalidated after a folder save as well; the product side is what the
 * product page's «Plates and files» tab reads (`product-file-groups`, with the
 * linked folders in the same answer — one of `invalidateProductFiles`' keys).
 */
export function LinkToProductsModal({ kind, item, onClose }: LinkToProductsModalProps) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();

  const initialIds = useMemo(
    () => new Set(item.products?.map((p) => p.id) ?? item.product_ids ?? []),
    [item.products, item.product_ids],
  );
  const [selectedIds, setSelectedIds] = useState<Set<number>>(initialIds);
  // A refusal stays here, in the server's words, with the picks intact (WS-13 E13 G04);
  // one press is one request — a second press in the same tick finds the ref set.
  const [error, setError] = useState<string | null>(null);
  const sent = useRef(false);
  // ⚠️ Frozen at mount, deliberately — one rule, one hook, shared with
  // `ProductPicker`. `selectableProducts` keeps an INACTIVE product on offer
  // only because something is linked to it, so keying that off the live
  // selection made unticking an inactive chip delete the chip itself, and the
  // operator could not change their mind without reopening the dialog. What
  // the item arrived linked to stays offered for the whole session of this
  // dialog, ticked or not.
  const keepOffered = useBoundIds(initialIds);

  const { data: allProducts } = useQuery({
    queryKey: ['products', {}],
    queryFn: () => api.getProducts({}),
  });

  // Whatever this item ARRIVED linked to stays offered, in the catalog or
  // not — see `selectableProducts`.
  // `keepOffered` is frozen at mount, so it is in the deps for the linter's
  // sake and never changes the answer.
  const products = useMemo(
    () => selectableProducts(allProducts, keepOffered),
    [allProducts, keepOffered],
  );

  const toggle = (id: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const save = useMutation({
    onMutate: () => setError(null),
    mutationFn: async (productIds: number[]) => {
      if (kind === 'folder') await api.updateLibraryFolder(item.id, { product_ids: productIds });
      else await api.updateLibraryFile(item.id, { product_ids: productIds });
    },
    onSuccess: (_, productIds) => {
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      queryClient.invalidateQueries({ queryKey: ['library-stats'] });
      invalidateProductCatalog(queryClient);
      // The products gained or lost this file's plates — all of them, by prefix.
      invalidateProductFiles(queryClient);
      // Literal keys, one per outcome: the i18n guard only sees keys spelled
      // out at a `t(` call, and a ternary inside one hides them from it.
      const unlinked = productIds.length === 0;
      if (kind === 'folder') {
        showToast(
          unlinked ? t('fileManager.toast.folderUnlinked') : t('fileManager.toast.folderLinked'),
          'success',
        );
      } else {
        showToast(
          unlinked ? t('fileManager.toast.fileUnlinked') : t('fileManager.toast.fileLinked'),
          'success',
        );
      }
      onClose();
    },
    onError: (e: Error) => {
      sent.current = false;
      setError(e.message);
    },
  });

  // `||`, not `??` — an empty `print_name` is as absent as a null one, which
  // is exactly what the file modal this replaced did with `print_name ||
  // filename`. A folder has neither field and falls through to its name.
  const label = item.print_name || item.name || item.filename || '';

  return (
    <Modal
      onClose={onClose}
      title={kind === 'folder' ? t('fileManager.linkFolder') : t('fileManager.linkFile')}
      icon={<Link2 className="w-5 h-5 text-bambu-green" />}
      size="md"
    >
      <div className="p-4 space-y-4">
        <p className="text-sm text-bambu-gray">
          {kind === 'folder'
            ? t('fileManager.linkFolderDescription', { name: label })
            : t('fileManager.linkFileDescription', { name: label })}
        </p>

        {/* Chip multi-select. Selected = filled + ×, unselected = outline. */}
        <div className="bg-bambu-dark rounded-lg p-3">
          {products.length > 0 ? (
            <div className="flex flex-wrap gap-1.5">
              {products.map((product) => {
                const selected = selectedIds.has(product.id);
                return (
                  <button
                    key={product.id}
                    type="button"
                    onClick={() => toggle(product.id)}
                    data-hint={
                      selected ? t('fileManager.removeFromProduct', { name: product.name }) : product.name
                    }
                    className={`flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border transition-colors ${
                      selected
                        ? 'border-transparent bg-bambu-green text-white'
                        : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white hover:border-bambu-gray'
                    } ${product.is_active === false ? 'opacity-60 italic' : ''}`}
                  >
                    <Package className="w-3 h-3" />
                    {product.name}
                    {selected && <X className="w-3 h-3 ml-0.5 opacity-80" />}
                  </button>
                );
              })}
            </div>
          ) : (
            <p className="text-sm text-bambu-gray text-center py-4">{t('fileManager.noProductsFound')}</p>
          )}
          {selectedIds.size === 0 && (
            <p className="text-xs text-bambu-gray italic mt-2">{t('fileManager.noProductsSelected')}</p>
          )}
        </div>
        {error && (
          <p role="alert" className="text-sm text-red-600 dark:text-red-400 [overflow-wrap:anywhere]">
            {error}
          </p>
        )}
      </div>

      <div className="p-4 border-t border-bambu-dark-tertiary flex justify-end gap-2">
        <Button variant="secondary" onClick={onClose}>
          {t('common.cancel')}
        </Button>
        <Button
          onClick={() => {
            if (sent.current) return;
            sent.current = true;
            save.mutate([...selectedIds]);
          }}
          disabled={save.isPending}
        >
          {save.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : t('common.save')}
        </Button>
      </div>
    </Modal>
  );
}
