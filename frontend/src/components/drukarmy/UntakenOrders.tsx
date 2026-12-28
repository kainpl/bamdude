import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import { api, type DrukArmyUnorderedTake } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { canTakeFromDrukarmy } from '../../utils/workshopRights';
import { Button } from '../Button';
import { FailureNote } from '../FailureNote';
import { RefuseTake } from './RefuseTake';
import { TakeDialog } from './TakeDialog';
import { takenWords, usePick, useVariantWords } from './requestText';

/** What the person has taken at DrukArmy and made no order of, on their site or here. Nothing for
 *  who may not make one, and nothing when there is no such take. */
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
  });

  if (!takes) return error && !isFetching && !silent ? <FailureNote text={error.message} onRetry={() => void refetch()} /> : null;
  return (
    <>
      {takes.length > 0 && (
        <section aria-labelledby="drukarmy-untaken" className="rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary p-3">
          <h2 id="drukarmy-untaken" className="text-white font-medium">{t('drukarmyTake.untaken', { count: takes.length })}</h2>
          <ul className="mt-1 divide-y divide-bambu-dark-tertiary">
            {takes.map((take) => (
              <li key={take.take_id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2 text-sm">
                <span className="min-w-0 flex-1 basis-60 break-words text-white">
                  {[[take.code, pick(take.name)].filter(Boolean).join(' '), variantWords(take.options)].filter(Boolean).join(' · ')}
                </span>
                <span className="text-bambu-gray">{takenWords(take, t)}</span>
                <Button size="sm" variant="secondary" onClick={() => setChosen(take)}>
                  {t('drukarmyTake.createOrder')}
                </Button>
                <RefuseTake takeId={take.take_id} left={take.reserved - take.shipped} />
              </li>
            ))}
          </ul>
        </section>
      )}
      {chosen && <TakeDialog of={chosen} onClose={() => setChosen(null)} />}
    </>
  );
}
