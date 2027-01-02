import { useState } from 'react';
import { useNavigate } from 'react-router';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import { api, type DrukArmyLinkOption, type DrukArmyUnorderedTake } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { canTakeFromDrukarmy } from '../../utils/workshopRights';
import { Button } from '../Button';
import { FailureNote } from '../FailureNote';
import { Select } from '../Select';
import { goesNow, unitsOnTheWay } from './parcels';
import { RefuseTake } from './RefuseTake';
import { Shipments } from './Shipments';
import { TakeDialog } from './TakeDialog';
import { takenWords, usePick, useVariantWords } from './requestText';

/** DrukArmy itself is asked for the list, so it is asked only while a report goes. */
const POLL_MS = 5000;

/** What the person has taken at DrukArmy and made no order of, on their site or here, and what is left of an
 *  order that is not there any more: a report that did not go yet. Nothing for who may not make an order, and
 *  nothing when there is no such take. */
export function UntakenOrders({ connection, silent = false }: {
  connection: string;
  /** The requests did not come either: one note says it. */
  silent?: boolean;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const pick = usePick();
  const variantWords = useVariantWords();
  const [chosen, setChosen] = useState<DrukArmyUnorderedTake | null>(null);
  const { data: takes, error, isFetching, refetch } = useQuery({
    queryKey: ['drukarmyTakes', connection],
    queryFn: api.drukarmyTakes,
    enabled: canTakeFromDrukarmy(hasPermission),
    retry: false,
    refetchInterval: ({ state: { data: kept } }) => (kept?.some(({ shipments }) => shipments.some(goesNow)) ? POLL_MS : false),
  });

  if (!takes) return error && !isFetching && !silent ? <FailureNote text={error.message} onRetry={() => void refetch()} /> : null;
  return (
    <>
      {takes.length > 0 && (
        <section aria-labelledby="drukarmy-untaken" className="rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary p-3">
          <h2 id="drukarmy-untaken" className="text-white font-medium">{t('drukarmyTake.untaken', { count: takes.length })}</h2>
          <ul className="mt-1 divide-y divide-bambu-dark-tertiary">
            {takes.map((take) => {
              const onTheWay = unitsOnTheWay(take.shipments);
              return (
                <li key={take.take_id} className="py-2 text-sm">
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
                    <span className="min-w-0 flex-1 basis-60 break-words text-white">
                      {[[take.code, pick(take.name)].filter(Boolean).join(' '), variantWords(take.options)].filter(Boolean).join(' · ')}
                    </span>
                    <span className="text-bambu-gray">{takenWords(take, t)}</span>
                    {take.can_order && (
                      <Button size="sm" variant="secondary" onClick={() => setChosen(take)}>
                        {t('drukarmyTake.createOrder')}
                      </Button>
                    )}
                    {take.can_order && hasPermission('orders:read') && hasPermission('orders:update') && (
                      <LinkExisting key={`${take.take_id}-${take.reserved}-${take.shipped}`} take={take} connection={connection} />
                    )}
                    {take.can_refuse && (
                      <RefuseTake takeId={take.take_id} left={Math.max(0, take.reserved - take.shipped - onTheWay)} onTheWay={onTheWay} />
                    )}
                  </div>
                  {take.can_refuse && !take.can_order && <p className="mt-1 text-bambu-gray-light">{t('drukarmyTake.waits')}</p>}
                  <Shipments shipments={take.shipments} />
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {chosen && <TakeDialog of={chosen} onClose={() => setChosen(null)} />}
    </>
  );
}

function LinkExisting({ take, connection }: { take: DrukArmyUnorderedTake; connection: string }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const cache = useQueryClient();
  const [open, setOpen] = useState(false);
  const [line, setLine] = useState(0);
  const choices = useQuery({
    queryKey: ['drukarmy-link', connection, take.take_id],
    enabled: open,
    queryFn: api.drukarmyLinkOptions,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const selected = choices.data?.find((option) => option.line_id === line);
  const link = useMutation({
    mutationFn: (option: DrukArmyLinkOption) => api.drukarmyLink(take, option),
    retry: false,
    onSuccess: (result) => {
      invalidateOrderViews(cache);
      void cache.invalidateQueries({ queryKey: ['drukarmyTakes'] });
      navigate(`/projects/${result.project_id}`);
    },
    onError: () => {
      setLine(0);
      void choices.refetch();
      void cache.invalidateQueries({ queryKey: ['drukarmyTakes'] });
    },
  });

  function choose(value: number) {
    link.reset();
    setLine(value);
  }

  if (!open) {
    return (
      <Button variant="secondary" size="sm" onClick={() => setOpen(true)}>
        {t('drukarmyTake.link')}
      </Button>
    );
  }

  return (
    <fieldset className="order-last my-2 w-full min-w-0 space-y-3 rounded-lg border border-bambu-gray/30 bg-bambu-dark p-4" disabled={link.isPending}>
      <legend>{t('drukarmyTake.link')}</legend>
      <Select
        aria-label={t('drukarmyTake.pick')}
        className="w-full"
        value={line}
        onChange={(event) => choose(Number(event.target.value))}
        search={{
          label: t('drukarmyTake.searchOrders'),
          placeholder: t('drukarmyTake.searchOrders'),
          noMatches: t('drukarmyTake.noMatches'),
        }}
      >
        <option value={0}>{t('drukarmyTake.pick')}</option>
        {choices.data?.map((option) => (
          <option key={option.line_id} value={option.line_id}>
            {`#${option.project_id} · ${option.name} · ${option.product} · ${option.issued}/${option.quantity}`}
          </option>
        ))}
      </Select>
      {choices.data?.length === 0 && <p>{t('drukarmyTake.noOptions')}</p>}
      {(choices.isError || link.isError) && (
        <p role="alert">{link.error?.message || choices.error?.message || t('drukarmyTake.changed')}</p>
      )}
      {selected && (
        <>
          <div className="grid gap-2 sm:grid-cols-2">
            <p>{t('drukarmyTake.localCount', {
              issued: selected.issued, total: selected.quantity, left: selected.quantity - selected.issued,
            })}</p>
            <p>{t('drukarmyTake.remoteCount', {
              issued: take.shipped, total: take.reserved, left: take.reserved - take.shipped,
            })}</p>
          </div>
          {selected.issued !== take.shipped ? (
            <p role="alert" className="text-amber-400">{t('drukarmyTake.review')}</p>
          ) : (
            <>
              {selected.quantity !== take.reserved && (
                <p className="text-amber-400">
                  {t('drukarmyTake.difference', {
                    delta: Math.abs(take.reserved - selected.quantity), local: selected.quantity, remote: take.reserved,
                  })}
                </p>
              )}
              <p>{t('drukarmyTake.preserve')}</p>
              <Button size="sm" disabled={choices.isFetching || choices.isError} onClick={() => link.mutate(selected)}>
                {t('drukarmyTake.confirmLink')}
              </Button>
            </>
          )}
        </>
      )}
      <Button size="sm" variant="secondary" onClick={() => {
        choose(0);
        setOpen(false);
      }}>
        {t('common.cancel')}
      </Button>
    </fieldset>
  );
}
