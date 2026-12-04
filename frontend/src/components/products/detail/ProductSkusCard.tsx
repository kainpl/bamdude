import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Pencil, Plus, Trash2 } from 'lucide-react';
import { api, ApiError } from '../../../api/client';
import type { Product, ProductSku } from '../../../api/client';
import { useAuth } from '../../../contexts/AuthContext';
import { invalidateProductSkus } from '../../../utils/queryInvalidation';
import { Button } from '../../Button';
import { CardActionMenu, CardActionMenuItem } from '../../CardActionMenu';
import { ActionConfirm } from '../../workshop/ActionConfirm';
import { ProductSkuDialog } from './ProductSkuDialog';

/**
 * «SKUs» — the SKUs of combinations of a product's variants (spec workshop-variant-skus,
 * rules 13 and 15). Each row: the SKU and the options it names; a group it leaves out takes
 * any value. The product's own SKU stays in the product's form. Only a product with variant
 * groups has this card.
 */
export function ProductSkusCard({ product }: { product: Product }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const canEdit = hasPermission('products:update');
  const queryClient = useQueryClient();
  const [dialog, setDialog] = useState<{ sku: ProductSku | null } | null>(null);
  const [deleting, setDeleting] = useState<ProductSku | null>(null);
  const skus = product.skus ?? [];

  return (
    <div data-testid="composition-skus" className="space-y-2 rounded-xl border border-bambu-dark-tertiary p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm">
          <b className="font-semibold text-white">{t('products.skus.title')}</b>{' '}
          <small className="text-xs text-bambu-gray">{t('products.skus.hint')}</small>
        </p>
        {canEdit && (
          <Button size="sm" variant="ghost" onClick={() => setDialog({ sku: null })}>
            <Plus className="h-4 w-4" />
            {t('products.skus.add')}
          </Button>
        )}
      </div>
      {skus.length === 0 ? (
        <small className="text-xs text-bambu-gray">{t('products.skus.empty')}</small>
      ) : (
        <ul className="space-y-1">
          {skus.map((sku) => (
            <li key={sku.id} data-testid={`sku-row-${sku.id}`} className="flex flex-wrap items-center gap-2 text-sm">
              <b className="font-mono font-semibold text-white">{sku.sku}</b>
              {sku.options.map((option) => (
                <span
                  key={option.option_id}
                  className="inline-flex items-center rounded-full border border-bambu-dark-tertiary px-2 py-0.5 text-xs text-bambu-gray-light"
                >
                  {option.group}: {option.option}
                </span>
              ))}
              {canEdit && (
                <span className="ml-auto">
                  <CardActionMenu label={t('common.actions')} width="max-content">
                    {(close) => (
                      <>
                        <CardActionMenuItem
                          onSelect={() => {
                            close();
                            setDialog({ sku });
                          }}
                        >
                          <Pencil className="h-4 w-4" />
                          {t('common.edit')}
                        </CardActionMenuItem>
                        <CardActionMenuItem
                          danger
                          onSelect={() => {
                            close();
                            setDeleting(sku);
                          }}
                        >
                          <Trash2 className="h-4 w-4" />
                          {t('common.delete')}
                        </CardActionMenuItem>
                      </>
                    )}
                  </CardActionMenu>
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {dialog && <ProductSkuDialog product={product} sku={dialog.sku} onClose={() => setDialog(null)} />}
      {deleting && (
        <ActionConfirm
          title={t('products.skus.deleteTitle', { sku: deleting.sku })}
          body={<p className="text-sm">{t('products.skus.deleteBody')}</p>}
          primaryLabel={t('common.delete')}
          danger
          send={async () => {
            const next = await api.deleteProductSku(product.id, deleting.id).catch((e: Error) => {
              // Read by its code: without this SKU two others would be equally specific.
              if (e instanceof ApiError && e.code === 'sku_ambiguous' && e.skuWith) {
                throw new Error(t('products.skus.deleteOverlaps', { sku: e.skuWith.sku }));
              }
              throw e;
            });
            queryClient.setQueryData(['product', product.id], next);
            invalidateProductSkus(queryClient, product.id);
          }}
          onClose={() => setDeleting(null)}
        />
      )}
    </div>
  );
}
