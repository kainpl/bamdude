import { useState } from 'react';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import { api, ApiError, type DrukArmyFileChange, type DrukArmyFileChanges, type DrukArmyFileResult, type DrukArmyMovedLine } from '../../api/client';
import { invalidateDrukarmyFiles, invalidateStock } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { FailureNote } from '../FailureNote';
import { PartPrintParams } from '../products/detail/PartPrintParams';
import { WorkshopDialog } from '../workshop/WorkshopDialog';
import { contentChanges, useParamChanges } from './fileChangeWords';
import { keepOrderBlock, orderBlockQuery } from './orderBlock';

/** What was shown is not how it is any more: the list has to be read again. */
const isOutdated = (error: Error) =>
  error instanceof ApiError && (error.code === 'drukarmy_files_changed' || error.code === 'drukarmy_line_moved');
const same = (one: string[], other: string[]) => one.length === other.length && one.every((id, index) => id === other[index]);

function ChangeWords({ change }: { change: DrukArmyFileChange }) {
  const { t } = useTranslation();
  const paramChanges = useParamChanges();
  const { kind, name, was, now, params, contents, ours } = change;
  const counts = kind === 'count' ? ` ×${was} → ×${now}` : kind === 'added' ? ` ×${now}` : '';
  const small = 'block text-xs text-bambu-gray break-words';
  return (
    <>
      <span className="block break-words text-white">
        {name}
        <span className="text-bambu-gray">{counts}</span>
      </span>
      {kind === 'added' && <PartPrintParams params={params?.now} />}
      {kind === 'params' && <span className={small}>{paramChanges(params?.was, params?.now).join(' · ')}</span>}
      {contents && <span className={small}>{contentChanges(contents.was, contents.now)}</span>}
      {ours !== null && <span className={small}>{t('drukarmyChanges.ours', { number: ours })}</span>}
    </>
  );
}

/** One change; without `onToggle` it is only told. */
function ChangeRow({ change, checked, locked, disabled, onToggle }: {
  change: DrukArmyFileChange;
  checked: boolean;
  locked: boolean;
  disabled: boolean;
  onToggle?: () => void;
}) {
  const { t } = useTranslation();
  const row = (
    <>
      {onToggle && (
        <input
          type="checkbox"
          className="mt-0.5 h-4 w-4 shrink-0 accent-bambu-green"
          checked={checked}
          disabled={disabled || locked}
          onChange={onToggle}
        />
      )}
      <span className="min-w-0 flex-1 gap-x-3 sm:grid sm:grid-cols-[6.5rem_minmax(0,1fr)]">
        <span className="block text-bambu-gray">{t(`drukarmyChanges.kind.${change.kind}`)}</span>
        <span className="block min-w-0">
          <ChangeWords change={change} />
          {locked && <span className="block text-xs text-amber-700 dark:text-amber-400">{t('drukarmyChanges.lastPart')}</span>}
        </span>
      </span>
    </>
  );
  const layout = 'flex items-start gap-3 py-2 text-sm';
  return <li>{onToggle ? <label className={layout}>{row}</label> : <div className={layout}>{row}</div>}</li>;
}

/** What the ticks would make of the order. */
function Result({ result, isOld }: { result: DrukArmyFileResult; isOld: boolean }) {
  const { t } = useTranslation();
  const { before, after, printed, missing, surplus } = result;
  const kits = before === after ? 'kitsSame' : missing.length > 0 ? 'kitsMissing' : 'kits';
  return (
    <div aria-busy={isOld} className={`space-y-1 text-sm text-white ${isOld ? 'opacity-60' : ''}`}>
      <p>{t(`drukarmyChanges.${kits}`, { before, after, names: missing.join(', ') })}</p>
      {printed !== null && <p>{t('drukarmyChanges.printed', { number: printed })}</p>}
      {surplus.length > 0 && (
        <p>{t('drukarmyChanges.surplus', { parts: surplus.map(({ name, count }) => `${name} × ${count}`).join(', ') })}</p>
      )}
    </div>
  );
}

/** Units have moved with the old parts: why the order keeps them, and how the rest is printed by the new list. */
function Moved({ line }: { line: DrukArmyMovedLine }) {
  const { t } = useTranslation();
  const { issued, ready, left, open } = line;
  const why = issued > 0 ? (ready > 0 ? 'both' : 'issued') : ready > 0 ? 'ready' : 'parts';
  return (
    <div className="space-y-2 text-sm text-white">
      <p>{t(`drukarmyChanges.moved.${why}`, { issued, ready })}</p>
      {ready > 0 && <p>{t('drukarmyChanges.moved.ship', { ready })}</p>}
      {left > 0 && <p>{t(open ? 'drukarmyChanges.moved.again' : 'drukarmyChanges.moved.full', { left })}</p>}
    </div>
  );
}

/**
 * How PrintArmy's list of files differs from the order, read when the window opens. What is ticked is made of the
 * order, its product and the library in one go; the rest is declined. Which ticks are offered, and what they would do,
 * is the server's to say.
 */
export function FileChangesDialog({ order, requestId, onClose }: {
  order: { id: number; code: string };
  requestId: number;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const orderId = order.id;
  const listKey = ['drukarmyFileChanges', orderId];
  const reading = useQuery({
    queryKey: listKey,
    queryFn: async () => {
      const said = await api.drukarmyReadFileChanges(orderId);
      // The order's page says how the lists differ too.
      void queryClient.invalidateQueries({ queryKey: orderBlockQuery(orderId).queryKey });
      return said;
    },
    // Every reading is a list of its own, and the ticks belong to one.
    structuralSharing: false,
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  });
  const said = reading.isFetching || reading.error ? undefined : reading.data;
  const [picked, setPicked] = useState<{ of: DrukArmyFileChanges; ids: string[] } | null>(null);
  const [isAnew, setIsAnew] = useState(false);

  const offered = (said?.changes ?? []).filter(({ ticked }) => ticked).map(({ id }) => id);
  const chosen = picked !== null && picked.of === said ? picked.ids : offered;
  const ticked = (said?.changes ?? []).filter(({ id }) => chosen.includes(id)).map(({ id }) => id);
  const isOffered = same(ticked, offered);
  // What the offered ticks do came with the list, unless the line refuses them: then the preview says why.
  const isTold = isOffered && said?.result != null;

  /** `of` – the list that turned out to be old. Another one may be here by now. */
  const readAnew = (error: Error, of: DrukArmyFileChanges) => {
    if (!isOutdated(error) || queryClient.getQueryData(listKey) !== of) return;
    setIsAnew(true);
    void reading.refetch();
  };
  const preview = useQuery({
    queryKey: ['drukarmyFileResult', orderId, said?.digest, said?.base, ticked],
    queryFn: async () => {
      const of = said!;
      try {
        return await api.drukarmyPreviewFileChanges(orderId, { digest: of.digest, base: of.base, ticked });
      } catch (error) {
        readAnew(error as Error, of);
        throw error;
      }
    },
    enabled: !!said && !said.moved && said.changes.length > 0 && !isTold,
    placeholderData: (previous) => keepPreviousData(previous) ?? said?.result ?? undefined,
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
  });
  const apply = useMutation({
    mutationFn: ({ digest, base }: DrukArmyFileChanges) => api.drukarmyApplyFileChanges(orderId, { digest, base, ticked }),
    onSuccess: async (answer) => {
      await keepOrderBlock(queryClient, orderId, answer);
      invalidateDrukarmyFiles(queryClient);
      invalidateStock(queryClient);
      onClose();
    },
    onError: readAnew,
  });

  const isAsking = !isTold && preview.isFetching;
  const result = isTold ? said?.result : preview.data;
  const refused = isTold ? null : preview.error;
  const refusal = [apply.error, refused].find((error) => error && !isOutdated(error));
  const isNothing = said?.changes.length === 0;
  const toggle = (id: string) => {
    apply.reset();
    setPicked({ of: said!, ids: chosen.includes(id) ? chosen.filter((one) => one !== id) : [...chosen, id] });
  };
  // One removal has to stay out while all the others are in: with them there would be nothing to print.
  const isLocked = ({ id, locked }: DrukArmyFileChange) =>
    locked !== null && !chosen.includes(id) &&
    said!.changes.every((one) => one.kind !== 'removed' || !one.ticked || chosen.includes(one.id));

  let footer;
  if (isNothing) footer = <Button onClick={onClose}>{t('drukarmyChanges.gotIt')}</Button>;
  else if (said) {
    const word = said.moved ? 'gotIt' : ticked.length > 0 ? 'apply' : 'leave';
    footer = (
      <>
        {!said.moved && (
          <Button variant="secondary" onClick={onClose} disabled={apply.isPending}>{t('common.cancel')}</Button>
        )}
        <Button onClick={() => apply.mutate(said)} disabled={apply.isPending || isAsking || !!refused}>
          {apply.isPending && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
          {t(`drukarmyChanges.${word}`)}
        </Button>
      </>
    );
  }
  return (
    <WorkshopDialog
      onClose={onClose}
      title={t('drukarmyChanges.title')}
      subtitle={t('drukarmyChanges.of', { order: order.code, request: requestId })}
      pending={apply.isPending}
      error={refusal?.message}
      footer={footer}
    >
      <div className="space-y-3">
        {reading.isFetching && (
          <p role="status" aria-label={t('drukarmyChanges.reading')} className="flex items-center gap-2 text-sm text-bambu-gray">
            <Loader2 className="w-4 h-4 animate-spin" />
            {t('drukarmyChanges.reading')}
          </p>
        )}
        {reading.error && !reading.isFetching && <FailureNote text={reading.error.message} onRetry={() => void reading.refetch()} />}
        {said && isAnew && <p role="status" className="text-sm text-amber-700 dark:text-amber-400">{t('drukarmyChanges.anew')}</p>}
        {isNothing && <p className="text-sm text-white">{t('drukarmyChanges.same')}</p>}
        {said && !isNothing && (
          <>
            <ul aria-label={t('drukarmyChanges.title')} className="divide-y divide-bambu-dark-tertiary border-b border-bambu-dark-tertiary">
              {said.changes.map((change) => (
                <ChangeRow
                  key={change.id}
                  change={change}
                  checked={chosen.includes(change.id)}
                  locked={isLocked(change)}
                  disabled={apply.isPending}
                  onToggle={said.moved ? undefined : () => toggle(change.id)}
                />
              ))}
            </ul>
            {said.moved && <Moved line={said.moved} />}
            {result && <Result result={result} isOld={isAsking} />}
            {!said.moved && ticked.length < said.changes.length && (
              <p className="text-xs text-bambu-gray">{t('drukarmyChanges.unticked')}</p>
            )}
          </>
        )}
      </div>
    </WorkshopDialog>
  );
}
