import { useEffect, useId, useRef, useState } from 'react';
import { skipToken, useMutation, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ArrowLeftRight, Loader2 } from 'lucide-react';
import { api, ApiError, type MergeAnswers, type Product } from '../../../api/client';
import { Button } from '../../Button';
import { ProductPicker } from '../../pickers/ProductPicker';
import { WorkshopDialog } from '../../workshop/WorkshopDialog';
import type { ProductRef } from '../productActions/productRef';
import { MergeChanges } from './MergeChanges';
import { MergeQuestions } from './MergeQuestions';
import { answer, type MergePoint } from './mergeAnswers';

/** A name is asked about when it has been typed. */
const TYPING_MS = 300;

/** BamDude said no in words. After a broken connection or a proxy's page nobody knows. */
const isRefusal = (error: Error) => error instanceof ApiError && (error.code !== undefined || error.status < 500);

/**
 * One product goes into another one (spec workshop-product-merge). The one this was opened on goes, unless they
 * are swapped; everything that is asked and everything that will change is on one screen, as the server's
 * preview has it, and «Merge» sends exactly what is on it: these answers and the preview's own revision.
 */
export function MergeProductDialog({
  product,
  onMerged,
  onClose,
}: {
  product: Pick<ProductRef, 'id' | 'code' | 'name'>;
  /** The product that stays, and the number of the one that is gone. */
  onMerged: (kept: Product, goneId: number) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [pair, setPair] = useState<{ first: number; second: number } | null>(null);
  /** What the person has said, and what of it the server has been asked about. */
  const [said, setSaid] = useState<Partial<MergeAnswers>>({});
  const [asked, setAsked] = useState(said);
  const typing = useRef<number>(undefined);
  useEffect(() => () => window.clearTimeout(typing.current), []);
  const pickerId = useId();
  const primaryId = useId();

  const preview = useQuery({
    queryKey: ['product-merge-preview', pair, asked],
    queryFn: pair ? () => api.previewProductMerge(pair.first, pair.second, asked) : skipToken,
    // The picture stays while the next one is on its way – of these two products only.
    placeholderData: (shown) => (shown?.first.id === pair?.first && shown?.second.id === pair?.second ? shown : undefined),
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  const shown = preview.data;
  const isSettled = said === asked && !preview.isFetching && !preview.isError;

  const merge = useMutation({
    mutationFn: ({ first, second, revision }: { first: number; second: number; revision: string }) =>
      api.mergeProducts(first, { source_id: second, answers: asked, revision }),
    onSuccess: (kept, { second }) => {
      onMerged(kept, second);
      onClose();
    },
    // Whatever was refused, the window shows both products as they are now.
    onError: () => void preview.refetch(),
  });
  // A disabled button is drawn after the press: a second one may come before that.
  const sending = useRef(false);
  const press = () => {
    if (sending.current || !pair || !shown) return;
    sending.current = true;
    merge.mutate({ ...pair, revision: shown.revision }, { onSettled: () => (sending.current = false) });
  };
  // The button was shut under the focus while both were read again.
  const isBack = merge.isError && isSettled;
  useEffect(() => {
    if (isBack && document.activeElement === document.body) document.getElementById(primaryId)?.focus();
  }, [isBack, primaryId]);

  const begin = (next: typeof pair) => {
    window.clearTimeout(typing.current);
    const nothing = {};
    setPair(next);
    setSaid(nothing);
    setAsked(nothing);
    merge.reset();
  };
  const say = <P extends MergePoint>(point: P, id: number, value: MergeAnswers[P][number], isTyped = false) => {
    if (!shown) return;
    window.clearTimeout(typing.current);
    const next = answer(said, shown, point, id, value);
    setSaid(next);
    if (isTyped) typing.current = window.setTimeout(() => setAsked(next), TYPING_MS);
    else setAsked(next);
    merge.reset();
  };

  const isPending = merge.isPending;
  const told = new Set<string>();
  if (merge.error) {
    told.add(isRefusal(merge.error) ? merge.error.message : t('products.mergeProduct.lost', { name: shown?.first.name }));
  }
  if (preview.error) told.add(preview.error.message);
  for (const { message } of shown?.refusals ?? []) told.add(message);
  const isAnswered = shown !== undefined && shown.problems.length === 0 && shown.refusals.length === 0;
  const needs = [
    shown?.needs.includes('orders:update') && t('products.mergeProduct.needsOrders'),
    shown?.needs.includes('stock:move') && t('products.mergeProduct.needsStock'),
  ].filter(Boolean);

  return (
    <WorkshopDialog
      size={pair ? 'lg' : 'md'}
      onClose={onClose}
      title={t('products.mergeProduct.title')}
      subtitle={pair ? undefined : `${product.code} · ${product.name}`}
      pending={isPending}
      error={told.size > 0 && [...told].map((text) => <p key={text} className="break-words">{text}</p>)}
      summary={needs.length > 0 ? needs.join(' ') : undefined}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={isPending}>
            {t('common.cancel')}
          </Button>
          {pair && (
            <Button id={primaryId} onClick={press} disabled={isPending || !isSettled || !shown?.can_merge}>
              {isPending && <Loader2 className="w-4 h-4 animate-spin" />}
              {t('products.mergeProduct.merge')}
            </Button>
          )}
        </>
      }
    >
      {!pair && (
        <div className="space-y-2">
          <label htmlFor={pickerId} className="block text-sm text-bambu-gray-light break-words">
            {t('products.mergeProduct.into', { name: product.name })}
          </label>
          <ProductPicker
            inputId={pickerId}
            value={null}
            without={product.id}
            onChange={(id) => id !== null && begin({ first: id, second: product.id })}
          />
        </div>
      )}
      {pair && !shown && !preview.isError && (
        <p className="flex items-center gap-2 text-sm text-bambu-gray" role="status">
          <Loader2 className="w-4 h-4 animate-spin" />
          {t('products.mergeProduct.reading')}
        </p>
      )}
      {pair && (
        <div className="mb-4 space-y-2 text-sm">
          {shown && (
            <>
              <p className="text-white break-words">{t('products.mergeProduct.pair', { first: shown.first.name, second: shown.second.name })}</p>
              <p className="text-bambu-gray break-words">
                {t('products.mergeProduct.fate', { first: shown.first.name, second: shown.second.name })}
              </p>
            </>
          )}
          <div className="flex flex-wrap gap-2">
            {preview.isError && (
              <Button size="sm" variant="secondary" onClick={() => void preview.refetch()}>
                {t('common.retry')}
              </Button>
            )}
            <Button size="sm" variant="secondary" disabled={isPending} onClick={() => begin({ first: pair.second, second: pair.first })}>
              <ArrowLeftRight className="w-4 h-4" />
              {t('products.mergeProduct.swap')}
            </Button>
            <Button size="sm" variant="secondary" disabled={isPending} onClick={() => begin(null)}>
              {t('products.mergeProduct.another')}
            </Button>
          </div>
        </div>
      )}
      {shown && <MergeQuestions shown={shown} said={said} isSettled={isSettled} disabled={isPending} onAnswer={say} />}
      {shown && isAnswered && <MergeChanges shown={shown} />}
    </WorkshopDialog>
  );
}
