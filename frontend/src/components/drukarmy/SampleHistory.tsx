import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ExternalLink } from 'lucide-react';

import { api, type DrukArmyReason, type DrukArmySample } from '../../api/client';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatDateTime } from '../../utils/date';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { Collapsible } from '../Collapsible';
import { BatchPhotoList } from './BatchPhotoList';
import { useAnswered, usePick } from './requestText';

/** Why a test print was returned, each reason with PrintArmy's article on it, and what the curator wrote. */
export function Answer({ reasons, words }: { reasons: DrukArmyReason[]; words: string | null }) {
  const { t } = useTranslation();
  const pick = usePick();
  return (
    <>
      {reasons.length > 0 && (
        <ul aria-label={t('drukarmyCheck.why')} className="list-disc space-y-1 pl-5 text-bambu-gray-light break-words">
          {reasons.map(({ text, article }, index) => {
            const link = pick(article);
            return (
              <li key={index}>
                {pick(text)}
                {link && (
                  <a
                    href={link}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="ml-2 inline-flex items-center gap-1 text-bambu-green hover:underline"
                  >
                    {t('drukarmyCheck.howToFix')}
                    <ExternalLink className="w-3.5 h-3.5" />
                  </a>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {words && <p className="whitespace-pre-line break-words text-white">{t('drukarmyCheck.curatorSays', { words })}</p>}
    </>
  );
}

/** What may be done about one that is not with the curator. */
export function SampleActions({ sample, onChange }: { sample: DrukArmySample; onChange?: () => void }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const press = useMutation({
    mutationFn: (what: 'retry' | 'drop') => (what === 'retry' ? api.drukarmySampleRetry(sample.id) : api.drukarmySampleDrop(sample.id)),
    // Refused too: it may have gone meanwhile.
    onSettled: () => invalidateOrderViews(queryClient),
  });
  if (sample.actions.length === 0) return null;
  const labels = { retry: t('common.retry'), change: t('drukarmyShip.action.change'), drop: t('drukarmyCheck.drop') };
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        {sample.actions.map((action) => (
          <Button
            key={action}
            size="sm"
            variant="secondary"
            disabled={press.isPending}
            onClick={() => (action === 'change' ? onChange?.() : press.mutate(action))}
          >
            {labels[action]}
          </Button>
        ))}
      </div>
      {press.error && <p role="alert" className="text-red-600 dark:text-red-400">{press.error.message}</p>}
    </div>
  );
}

/** What was sent: its time, its comment and its files, with those that did not go. */
export function SampleContents({ sample, canEdit }: { sample: DrukArmySample; canEdit: boolean }) {
  const { t } = useTranslation();
  const over = sample.state === 'there' || sample.state === 'ended';
  return (
    <>
      {sample.minutes !== null && <p className="text-bambu-gray-light">{t('drukarmyCheck.kitTime', { minutes: sample.minutes })}</p>}
      {sample.comment && <p className="whitespace-pre-line break-words text-bambu-gray-light">{sample.comment}</p>}
      <BatchPhotoList
        photos={sample.files}
        canDelete={canEdit}
        mark={({ arrived }) => (over && !arrived ? t('drukarmyCheck.notSent') : null)}
      />
    </>
  );
}

/** The tries before the one the check is about now, each with what became of it. */
export function SampleHistory({ samples, canEdit }: { samples: DrukArmySample[]; canEdit: boolean }) {
  const { t } = useTranslation();
  const { data: preferences } = useUiPreferences();
  const answered = useAnswered();
  if (samples.length === 0) return null;
  const became = ({ verdict, answered_at: at, state, files }: DrukArmySample) => {
    if (verdict) return answered(verdict, at);
    if (state === 'there') return t('drukarmyCheck.sent');
    return t(files.some(({ arrived }) => arrived) ? 'drukarmyCheck.cut' : 'drukarmyCheck.stopped');
  };
  return (
    <Collapsible summary={<span className="text-bambu-gray">{t('drukarmyCheck.earlier')}: {samples.length}</span>}>
      <ul aria-label={t('drukarmyCheck.earlier')} className="divide-y divide-bambu-dark-tertiary">
        {samples.map((sample) => (
          <li key={sample.id} data-testid="sample" className="space-y-2 py-2.5">
            <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="text-white">{became(sample)}</span>
              <span className="text-xs text-bambu-gray">
                {[formatDateTime(sample.created_at, preferences?.time_format, preferences?.date_format), sample.created_by].filter(Boolean).join(' · ')}
              </span>
            </p>
            <Answer reasons={sample.reasons} words={sample.words} />
            <SampleContents sample={sample} canEdit={canEdit} />
            <SampleActions sample={sample} />
          </li>
        ))}
      </ul>
    </Collapsible>
  );
}
