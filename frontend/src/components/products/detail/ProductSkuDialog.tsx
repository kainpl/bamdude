import { useId, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';
import { api, ApiError } from '../../../api/client';
import type { Product, ProductSku } from '../../../api/client';
import { invalidateProductSkus } from '../../../utils/queryInvalidation';
import { Button } from '../../Button';
import { Select } from '../../Select';
import { WorkshopDialog } from '../../workshop/WorkshopDialog';

const FIELD_CLASS =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none aria-[invalid=true]:border-red-500';
const SKU_MAX = 64;

/**
 * A SKU of a combination (spec workshop-variant-skus, rule 15): the SKU and one choice per
 * group, «Any» first — a group left at «Any» takes every value. A refusal reads by its code,
 * never by its sentence, and stands under the SKU field.
 */
export function ProductSkuDialog({
  product,
  sku,
  onClose,
}: {
  product: Product;
  /** `null` — a new SKU. */
  sku: ProductSku | null;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const formId = useId();
  const fieldId = useId();
  const errorId = useId();
  const groups = product.variant_groups ?? [];
  const [text, setText] = useState(sku?.sku ?? '');
  const [picked, setPicked] = useState<Record<number, number | null>>(() =>
    Object.fromEntries(groups.map((g) => [g.id, sku?.options.find((o) => o.group_id === g.id)?.option_id ?? null])),
  );
  const [problem, setProblem] = useState<string | null>(null);

  const optionIds = groups.map((g) => picked[g.id]).filter((id): id is number => id != null);
  const save = useMutation({
    mutationFn: () => {
      const body = { sku: text.trim(), option_ids: optionIds };
      return sku ? api.updateProductSku(product.id, sku.id, body) : api.createProductSku(product.id, body);
    },
    onSuccess: (next) => {
      queryClient.setQueryData(['product', product.id], next);
      invalidateProductSkus(queryClient, product.id);
      onClose();
    },
    onError: (e: Error) => {
      if (e instanceof ApiError && e.code === 'sku_ambiguous' && e.skuWith) {
        setProblem(t('products.skus.overlaps', { sku: e.skuWith.sku }));
      } else if (e instanceof ApiError && e.code === 'sku_set_taken' && e.skuHolder) {
        setProblem(t('products.skus.setTaken', { sku: e.skuHolder }));
      } else {
        setProblem(e.message);
      }
    },
  });

  const submit = () => {
    if (optionIds.length === 0) {
      setProblem(t('products.skus.needOption'));
      return;
    }
    setProblem(null);
    save.mutate();
  };

  return (
    <WorkshopDialog
      onClose={onClose}
      title={sku ? t('products.skus.editTitle', { sku: sku.sku }) : t('products.skus.newTitle')}
      subtitle={`${product.code} · ${product.name}`}
      pending={save.isPending}
      footer={
        <>
          <Button type="button" variant="secondary" onClick={onClose} disabled={save.isPending}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" form={formId} disabled={save.isPending || text.trim() === ''}>
            {save.isPending && <Loader2 className="w-4 h-4 animate-spin" />}
            {save.isPending ? t('products.skus.saving') : t('products.skus.save')}
          </Button>
        </>
      }
    >
      <form
        id={formId}
        noValidate
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <div className="flex flex-col gap-1">
          <label htmlFor={fieldId} className="text-sm text-bambu-gray-light">
            {t('products.skus.field')}
          </label>
          <input
            id={fieldId}
            type="text"
            value={text}
            maxLength={SKU_MAX}
            onChange={(e) => {
              setText(e.target.value);
              setProblem(null);
            }}
            aria-invalid={problem ? true : undefined}
            aria-describedby={problem ? errorId : undefined}
            className={FIELD_CLASS}
            disabled={save.isPending}
          />
          {problem && (
            <p id={errorId} role="alert" className="text-xs text-red-700 dark:text-red-400">
              {problem}
            </p>
          )}
        </div>
        {groups.map((group) => (
          <div key={group.id} className="flex flex-col gap-1">
            <label htmlFor={`${formId}-g${group.id}`} className="text-sm text-bambu-gray-light">
              {group.name}
            </label>
            <Select
              id={`${formId}-g${group.id}`}
              value={picked[group.id] == null ? '' : String(picked[group.id])}
              onChange={(e) => {
                setPicked((p) => ({ ...p, [group.id]: e.target.value ? Number(e.target.value) : null }));
                setProblem(null);
              }}
              disabled={save.isPending}
              className="w-full"
            >
              <option value="">{t('products.skus.any')}</option>
              {group.options.map((option) => (
                <option key={option.id} value={option.id}>
                  {option.name}
                </option>
              ))}
            </Select>
          </div>
        ))}
      </form>
    </WorkshopDialog>
  );
}
