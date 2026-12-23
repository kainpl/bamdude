import { useTranslation } from 'react-i18next';
import { InfoCard, StateDot, type Tone } from './parts';
import type { SupportBundle } from './useSupportBundle';

/** One line about the bundle on every tab but its own: a ready or a failed one would otherwise wait unseen. */
export function SupportBundleNotice({ bundle, onOpen }: { bundle: SupportBundle; onOpen: () => void }) {
  const { t } = useTranslation();
  const { job, lost, building, error, saveError } = bundle;
  const said: [Tone, string] | null = error || saveError || lost || job?.phase === 'failed' || job?.phase === 'expired'
    ? ['bad', t('support.noticeFailed')]
    : building
      ? ['idle', t('support.bundleGenerating')]
      : job?.phase === 'ready'
        ? ['ok', t('support.noticeReady')]
        : null;
  if (!said) return null;
  // A ready bundle that could not be saved is still there: it is let go on its own tab, beside «Save».
  const over = said[0] === 'bad' && (Boolean(error) || lost || job?.phase !== 'ready');
  const link = 'shrink-0 text-bambu-green hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green';
  return (
    <InfoCard className="mt-4">
      <div role="status" className="flex items-baseline justify-between gap-4">
        <StateDot tone={said[0]}>{said[1]}</StateDot>
        <span className="flex shrink-0 gap-4">
          {over && <button type="button" onClick={bundle.acknowledge} className={link}>{t('common.dismiss')}</button>}
          <button type="button" onClick={onOpen} className={link}>{t('system.tabs.support')}</button>
        </span>
      </div>
    </InfoCard>
  );
}
