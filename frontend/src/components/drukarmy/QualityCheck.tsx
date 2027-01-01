import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import type { DrukArmyCheck, DrukArmyOrder, DrukArmySample, Order } from '../../api/client';
import { Button } from '../Button';
import { Collapsible } from '../Collapsible';
import { useAnswered } from './requestText';
import { SampleDialog } from './SampleDialog';
import { Answer, SampleActions, SampleContents, SampleHistory } from './SampleHistory';
import type { VideoUpload } from './useVideoUpload';

const WARNING = 'text-amber-700 dark:text-amber-400';

/** How far a test print on its way is. `byItself` – BamDude looks after it. */
function Progress({ sample, byItself }: { sample: DrukArmySample; byItself: boolean }) {
  const { t } = useTranslation();
  const { state, going, number, of, reason, files, waits_for_video: waits } = sample;
  const moves = going !== null || waits || (reason === null && files.length > 0 && files.every(({ arrived }) => arrived));
  const words =
    state === 'refused' ? t('drukarmyCheck.refused', { reason })
      : waits ? t('drukarmyCheck.waitsForVideo')
        : moves ? t(`drukarmyCheck.going.${going ?? 'rest'}`, { number, of })
          : byItself && reason ? t('drukarmyCheck.later', { reason })
            : [t('drukarmyCheck.unsent'), reason].filter(Boolean).join(' ');
  return (
    <p role="status" className={`flex items-start gap-2 ${moves && state !== 'refused' ? 'text-bambu-gray' : WARNING}`}>
      {moves && state !== 'refused' && <Loader2 className="mt-0.5 h-3.5 w-3.5 shrink-0 animate-spin" />}
      <span className="min-w-0 break-words">{words}</span>
    </p>
  );
}

/**
 * The quality check of an order's take: the test print PrintArmy asks for before the batch, where it is, what the
 * curator said of it, and the earlier tries. The state, the reasons and what this reader may do are the server's word.
 */
export function QualityCheck({ order, block, check, video, canEdit }: {
  order: Order;
  block: DrukArmyOrder;
  check: DrukArmyCheck;
  video: VideoUpload;
  canEdit: boolean;
}) {
  const { t } = useTranslation();
  const answered = useAnswered();
  /** The window: for a test print on its way – of that one, as it stood when it opened. */
  const [open, setOpen] = useState<{ sample: DrukArmySample | null } | null>(null);
  const { state, sample, photos_there: photos, videos_there: videos } = check;
  const contents = sample && <SampleContents sample={sample} canEdit={canEdit} />;
  const has = [photos > 0 && t('drukarmyCheck.photos', { count: photos }), videos > 0 && t('drukarmyCheck.videos', { count: videos })]
    .filter(Boolean)
    .join(', ');
  const shown: Record<DrukArmyCheck['state'], () => ReactNode> = {
    needed: () => <p className="text-bambu-gray-light">{t('drukarmyCheck.asks')}</p>,
    going: () => sample && (
      <>
        <Progress sample={sample} byItself={!block.sync_held && block.take.connected} />
        {contents}
        <SampleActions sample={sample} onChange={() => setOpen({ sample })} />
      </>
    ),
    curator: () => (
      <>
        <p className="text-white">{t('drukarmyCheck.curatorHas', { files: has })}</p>
        {contents}
      </>
    ),
    rejected: () => (
      <>
        <p className={WARNING}>{answered('rejected', sample?.answered_at)}</p>
        <Answer reasons={check.reasons} words={check.words} />
        {contents}
        <p className="text-bambu-gray-light">{t('drukarmyCheck.defects')}</p>
      </>
    ),
    accepted: () => sample && (
      <>
        <Collapsible summary={<span className="text-white">{answered('accepted', sample.answered_at)}</span>}>
          <div className="space-y-2">{contents}</div>
        </Collapsible>
        <Answer reasons={[]} words={sample.words} />
      </>
    ),
    over: () => null,
  };
  const press = check.actions.includes('more') ? 'more' : state === 'rejected' ? 'again' : 'send';
  return (
    <section aria-label={t('drukarmyCheck.title')} className="space-y-2 text-sm">
      <p className="font-medium text-white">{t('drukarmyCheck.title')}</p>
      {shown[state]()}
      {check.actions.length > 0 && (
        <Button size="sm" variant={press === 'more' ? 'secondary' : 'primary'} onClick={() => setOpen({ sample: null })}>
          {t(`drukarmyCheck.${press}`)}
        </Button>
      )}
      <SampleHistory samples={check.earlier} canEdit={canEdit} />
      {open && <SampleDialog order={order} block={block} check={check} sample={open.sample} video={video} onClose={() => setOpen(null)} />}
    </section>
  );
}
