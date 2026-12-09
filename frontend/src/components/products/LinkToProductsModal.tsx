import { useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link2, Loader2, Search } from 'lucide-react';
import { api } from '../../api/client';
import { invalidateProductCatalog, invalidateProductFiles } from '../../utils/queryInvalidation';
import type { ProductListItem, ProductRef } from '../../api/client';
import { Button } from '../Button';
import { ConfirmModal } from '../ConfirmModal';
import { Modal } from '../Modal';
import { Select } from '../Select';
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

type ProductChoice = ProductRef & Partial<Pick<ProductListItem, 'code' | 'sku' | 'category'>>;

/**
 * Link one library file or folder to the products it is a design for.
 *
 * The selection is saved in full. Search and categories change the visible
 * rows only. Removing the last link requires an explicit confirmation.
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

  const initialIds = useBoundIds(item.products?.map((p) => p.id) ?? item.product_ids);
  const [selectedIds, setSelectedIds] = useState(() => new Set(initialIds));
  const [search, setSearch] = useState('');
  const [category, setCategory] = useState('');
  const [selectedOnly, setSelectedOnly] = useState(false);
  const [confirmUnlink, setConfirmUnlink] = useState(false);
  // A refusal stays here, in the server's words, with the picks intact (WS-13 E13 G04);
  // one press is one request — a second press in the same tick finds the ref set.
  const [error, setError] = useState<string | null>(null);
  const sent = useRef(false);
  // The pickers share the complete, unpaginated catalog query. Filter that
  // set before rendering, so a result cannot be lost beyond a page boundary.
  const catalog = useQuery({
    queryKey: ['products', {}],
    queryFn: () => api.getProducts({}),
  });
  const file = useQuery({
    queryKey: ['library-file', item.id],
    queryFn: () => api.getLibraryFile(item.id),
    enabled: kind === 'file' && item.products === undefined && catalog.isSuccess
      && [...initialIds].some((id) => !catalog.data?.some((product) => product.id === id)),
  });

  const products = useMemo(() => {
    // Keep existing retired and one-off links available even after unticking
    // them. File-list rows carry ids only, so fill in missing refs if needed.
    const rows = new Map<number, ProductChoice>();
    for (const id of [...initialIds, ...selectedIds]) rows.set(id, { id, name: '', is_active: true });
    for (const ref of item.products ?? file.data?.products ?? []) {
      if (initialIds.has(ref.id)) rows.set(ref.id, ref);
    }
    for (const product of selectableProducts(catalog.data, new Set(rows.keys()))) rows.set(product.id, product);
    return [...rows.values()];
  }, [catalog.data, file.data, initialIds, item.products, selectedIds]);

  const categories = new Map<number, string>();
  let uncategorized = false;
  for (const { category: entry } of products) {
    if (entry) categories.set(entry.id, entry.name);
    else uncategorized = true;
  }
  const terms = search.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const visible = products.filter((product) => {
    if (selectedOnly) return selectedIds.has(product.id);
    const fields = [product.name, product.code ?? `#${product.id}`, product.sku ?? ''];
    return (!category || category === String(product.category?.id ?? 'none'))
      && terms.every((term) => fields.some((field) => field.toLocaleLowerCase().includes(term)));
  });
  const added = [...selectedIds].filter((id) => !initialIds.has(id)).length;
  const removed = [...initialIds].filter((id) => !selectedIds.has(id)).length;
  const unlinkAll = removed > 0 && selectedIds.size === 0;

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
      queryClient.invalidateQueries({ queryKey: ['library-file'] });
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
      setConfirmUnlink(false);
      setError(e.message);
    },
  });

  // `||`, not `??` — an empty `print_name` is as absent as a null one, which
  // is exactly what the file modal this replaced did with `print_name ||
  // filename`. A folder has neither field and falls through to its name.
  const label = item.print_name || item.name || item.filename || '';
  const submit = () => {
    if (sent.current) return;
    sent.current = true;
    save.mutate([...selectedIds]);
  };
  const searchLabel = t('fileManager.productLinks.search');

  return (
    <Modal
      onClose={onClose}
      closeDisabled={save.isPending}
      title={kind === 'folder' ? t('fileManager.linkFolder') : t('fileManager.linkFile')}
      icon={<Link2 className="w-5 h-5 text-bambu-green" />}
      size="lg"
      footer={(
        <div className="flex w-full flex-wrap items-center justify-between gap-3">
          <p role="status" className="text-sm text-bambu-gray">
            {[
              added > 0 && t('fileManager.productLinks.added', { count: added }),
              removed > 0 && t('fileManager.productLinks.removed', { count: removed }),
            ].filter(Boolean).join(' · ') || t('fileManager.productLinks.unchanged')}
          </p>
          <div className="ml-auto flex flex-wrap justify-end gap-2">
            <Button variant="secondary" onClick={onClose} disabled={save.isPending}>{t('common.cancel')}</Button>
            <Button
              onClick={() => unlinkAll ? setConfirmUnlink(true) : submit()}
              disabled={save.isPending || (!added && !removed)}
            >
              {save.isPending && <Loader2 aria-hidden="true" className="size-4 animate-spin" />}
              {unlinkAll ? t('fileManager.productLinks.unlinkAll') : t('common.save')}
            </Button>
          </div>
        </div>
      )}
    >
      <div className="p-4 space-y-3">
        <p className="text-sm text-bambu-gray [overflow-wrap:anywhere]">
          {kind === 'folder'
            ? t('fileManager.linkFolderDescription', { name: label })
            : t('fileManager.linkFileDescription', { name: label })}
        </p>
        {!selectedOnly && (
          <div className="flex flex-col gap-2 sm:flex-row">
            <div className="relative min-w-0 flex-1">
              <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-bambu-gray" />
              <input
                type="search"
                aria-label={searchLabel}
                placeholder={searchLabel}
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                className="min-h-[44px] w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark py-2 pl-9 pr-3 text-base text-white focus:border-bambu-green focus:outline-none sm:text-sm"
              />
            </div>
            {categories.size > 0 && (
              <Select
                aria-label={t('fileManager.productLinks.category')}
                data-hint={t('fileManager.productLinks.category')}
                value={category}
                onChange={(event) => setCategory(event.target.value)}
                className="min-w-0 sm:max-w-[45%] sm:h-11"
              >
                <option value="">{t('fileManager.productLinks.allCategories')}</option>
                {[...categories].sort((a, b) => a[1].localeCompare(b[1])).map(([id, name]) => (
                  <option key={id} value={String(id)}>{name}</option>
                ))}
                {uncategorized && <option value="none">{t('products.catalog.uncategorized')}</option>}
              </Select>
            )}
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div role="group" aria-label={t('fileManager.productLinks.view')} className="flex flex-wrap gap-2">
            <Button type="button" size="sm" variant={selectedOnly ? 'ghost' : 'secondary'} aria-pressed={!selectedOnly} onClick={() => setSelectedOnly(false)}>
              {t('products.catalog.all')}
            </Button>
            <Button type="button" size="sm" variant={selectedOnly ? 'secondary' : 'ghost'} aria-pressed={selectedOnly} onClick={() => setSelectedOnly(true)}>
              {t('fileManager.productLinks.selected', { count: selectedIds.size })}
            </Button>
          </div>
          {!selectedOnly && (terms.length > 0 || category) && catalog.isSuccess && (
            <span role="status" className="text-xs text-bambu-gray">{t('fileManager.productLinks.matches', { count: visible.length })}</span>
          )}
        </div>

        {!selectedOnly && catalog.isError && (
          <div className="flex flex-wrap items-center gap-2 text-sm" role="alert">
            <span>{t('fileManager.productLinks.loadError')}</span>
            <Button type="button" size="sm" variant="secondary" onClick={() => void catalog.refetch()}>{t('common.retry')}</Button>
          </div>
        )}
        <div className="max-h-80 overflow-y-auto rounded-lg border border-bambu-dark-tertiary bg-bambu-dark divide-y divide-bambu-dark-tertiary">
          {visible.map((product) => {
            const code = product.code ?? `#${product.id}`;
            const meta = [product.name && code, product.sku, product.category?.name, product.is_active === false && t('pickers.notInCatalog')].filter(Boolean);
            return (
              <label key={product.id} className="flex min-h-11 cursor-pointer items-center gap-3 px-3 py-2 hover:bg-bambu-dark-tertiary/60">
                <input
                  type="checkbox"
                  checked={selectedIds.has(product.id)}
                  disabled={save.isPending}
                  onChange={() => toggle(product.id)}
                  className="size-4 shrink-0 accent-bambu-green"
                />
                <span className="min-w-0 [overflow-wrap:anywhere]">
                  <span className="block text-sm font-medium text-white">{product.name || code}</span>
                  {meta.length > 0 && <span className="block text-xs text-bambu-gray">{meta.join(' · ')}</span>}
                </span>
              </label>
            );
          })}
          {visible.length === 0 && (
            <p className="px-3 py-4 text-center text-sm text-bambu-gray">
              {selectedOnly ? t('fileManager.productLinks.emptySelection') : catalog.isPending ? t('common.loading') : t('fileManager.noProductsFound')}
            </p>
          )}
        </div>
        {error && (
          <p role="alert" className="text-sm text-red-600 dark:text-red-400 [overflow-wrap:anywhere]">
            {error}
          </p>
        )}
      </div>

      {confirmUnlink && (
        <ConfirmModal
          title={t('fileManager.productLinks.unlinkAll')}
          message={kind === 'folder' ? t('fileManager.productLinks.unlinkFolder', { name: label }) : t('fileManager.productLinks.unlinkFile', { name: label })}
          confirmText={t('fileManager.productLinks.unlinkAll')}
          variant="warning"
          onCancel={() => setConfirmUnlink(false)}
          onConfirm={submit}
          isLoading={save.isPending}
        />
      )}
    </Modal>
  );
}
