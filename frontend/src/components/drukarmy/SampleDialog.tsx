import { useId, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ExternalLink } from 'lucide-react';

import { api, ApiError, type DrukArmyCheck, type DrukArmyOrder, type DrukArmyPhoto, type DrukArmySample, type Order } from '../../api/client';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { FailureNote } from '../FailureNote';
import { WorkshopDialog } from '../workshop/WorkshopDialog';
import { AddVideo } from './AddVideo';
import { AddPhotos } from './BatchPhotos';
import { orderBlockQuery, sampleKitQuery } from './orderBlock';
import { PhotoTile } from './PhotoTile';
import { useVariantWords } from './requestText';
import { useBatchUpload } from './useBatchUpload';
import type { VideoUpload } from './useVideoUpload';
import { VideoNotes } from './VideoTile';

/** As the server caps them. */
const PHOTOS_MAX = 10;
const COMMENT_MAX = 2000;

const ids = (files: DrukArmyPhoto[]) => files.map(({ id }) => id);

/**
 * Which files go: every photo of no test print and no parcel, as many as may, and the video added last. What comes
 * while the window is open, from a telephone too, goes as well; what a person took off or chose stays so. Of a test
 * print that is changed its own files go, and the others are the person's to add.
 */
function useChosen(own: DrukArmyPhoto[], free: DrukArmyPhoto[], changes: boolean) {
  const files = [...own, ...free];
  const photos = files.filter(({ video }) => video === null);
  const videos = files.filter(({ video }) => video !== null);
  const made = videos.filter(({ arrived, video }) => !arrived && video!.state !== 'failed');
  const newest = Math.max(0, ...ids(made));
  const [off, setOff] = useState(() => new Set(changes ? ids(free) : []));
  const [said, setSaid] = useState<{ video: number | null; newest: number }>(() =>
    changes ? { video: made.find(({ id }) => ids(own).includes(id))?.id ?? null, newest } : { video: null, newest: 0 },
  );
  const going = ids(photos.filter(({ id, arrived }) => !arrived && !off.has(id))).slice(0, PHOTOS_MAX);
  const video = newest > said.newest ? newest : made.find(({ id }) => id === said.video)?.id ?? null;
  const toggle = ({ id, video: isVideo }: DrukArmyPhoto) => {
    if (isVideo) return setSaid({ video: video === id ? null : id, newest });
    // What did not fit stays out, rather than taking the place of the one taken off.
    setOff(new Set(ids(photos).filter((one) => (one === id ? going.includes(id) : !going.includes(one)))));
  };
  return { photos, videos, going, video, toggle, full: going.length >= PHOTOS_MAX };
}

/**
 * The test print for the curator: photos of one kit, a video if there is one, how long it prints and a comment.
 * «Send» writes it down and the window closes: it goes by itself. With `sample` it is that one, not with the curator
 * yet, said anew. The take is read once, on opening: what is written on the site is replaced by what the window says.
 */
export function SampleDialog({ order, block, check, sample, video, onClose }: {
  order: Order;
  block: DrukArmyOrder;
  check: DrukArmyCheck;
  sample: DrukArmySample | null;
  video: VideoUpload;
  onClose: () => void;
}) {
  const orderId = order.id;
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const variantWords = useVariantWords();
  const titleId = useId();
  const sent = useRef(false);
  const once = { retry: false, staleTime: Infinity, gcTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false };
  const opened = useQuery({
    queryKey: ['drukarmySampleWindow', orderId],
    queryFn: async () => {
      try {
        return await api.drukarmySampleWindow(orderId);
      } finally {
        // The take was read for it: the page shows what came of that.
        void queryClient.invalidateQueries({ queryKey: orderBlockQuery(orderId).queryKey });
      }
    },
    ...once,
  });
  const kit = useQuery({ ...sampleKitQuery(orderId), ...once });

  // Its files as they are now: one may have got there since the window opened.
  const live = check.sample?.id === sample?.id ? check.sample : sample;
  const own = useMemo(() => live?.files ?? [], [live]);
  const files = useChosen(sample ? own : [], block.photos, sample !== null);
  const [uploading, setUploading] = useState(false);
  const photosUpload = useBatchUpload(orderId, { uploading: setUploading });

  // Nothing typed – what the window suggests.
  const [minutes, setMinutes] = useState<string | null>(null);
  const [comment, setComment] = useState<string | null>(null);
  const { data: window } = opened;
  const sliced = kit.data?.minutes ?? null;
  const there = window?.minutes ?? null;
  // More of a kit the curator has keeps the time it was sent with; a new kit is printed as it is sliced now.
  const suggested = sample ? sample.minutes : check.actions.includes('more') ? there ?? sliced : sliced ?? there;
  const time = minutes ?? (suggested === null ? '' : String(suggested));
  const printer = window?.printer ? t('drukarmyCheck.printer', { model: window.printer }) : '';
  const words = comment ?? (sample ? sample.comment : window?.comment || printer);

  const least = window?.at_least ?? 2;
  const counted = files.going.length + (sample ? own.filter(({ arrived, video: film }) => arrived && film === null).length : 0);
  const enough = least > 1 ? counted >= least : counted > 0 || files.video !== null || own.some(({ arrived }) => arrived);
  const busy = uploading || video.percent !== null;
  const ready = window !== undefined && !kit.isPending && enough && !busy;
  const send = useMutation<unknown, Error>({
    mutationFn: () => {
      const body = {
        photos: [...files.going, ...(files.video === null ? [] : [files.video])],
        minutes: Number(time) || null,
        comment: words.trim(),
      };
      return sample ? api.drukarmySampleChange(sample.id, body) : api.drukarmySample(orderId, body);
    },
    onSuccess: () => {
      video.forget(); // it went without the one that did not come
      onClose();
    },
    onSettled: () => {
      sent.current = false;
      invalidateOrderViews(queryClient);
    },
  });

  const line = order.lines.find(({ id }) => id === block.line_id);
  const notWanted = opened.error instanceof ApiError && opened.error.code === 'drukarmy_sample_not_needed';
  const chosen = files.videos.find(({ id }) => id === files.video);
  const warning = 'text-amber-700 dark:text-amber-400';
  const input = 'rounded border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2 text-white';
  const tiles = (shown: DrukArmyPhoto[], isChosen: (id: number) => boolean, full: boolean) =>
    shown.length > 0 && (
      <ul className="flex flex-wrap gap-2">
        {shown.map((file, index) => {
          const checked = file.arrived || isChosen(file.id);
          return (
            <PhotoTile key={file.id} photo={file} index={index} dimmed={!checked} mark={file.arrived ? t('drukarmyCheck.arrived') : null}>
              {(name) => (
                <input
                  type="checkbox"
                  className="absolute left-1.5 top-1.5 h-5 w-5 accent-bambu-green"
                  aria-label={name}
                  checked={checked}
                  disabled={file.arrived || file.video?.state === 'failed' || (!checked && full)}
                  onChange={() => files.toggle(file)}
                />
              )}
            </PhotoTile>
          );
        })}
      </ul>
    );
  return (
    <WorkshopDialog
      onClose={onClose}
      title={<span id={titleId}>{t('drukarmyCheck.window')}</span>}
      subtitle={[order.code, line?.product_name, variantWords(block.options)].filter(Boolean).join(' · ')}
      pending={send.isPending}
      error={notWanted ? opened.error?.message : send.error?.message}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={send.isPending}>{t('common.cancel')}</Button>
          <Button
            disabled={!ready || send.isPending}
            onClick={() => {
              if (sent.current) return;
              sent.current = true;
              send.mutate();
            }}
          >
            {t('drukarmyCheck.submit')}
            {send.isPending && '…'}
          </Button>
        </>
      }
    >
      {opened.isPending ? (
        <p role="status" className="text-sm text-bambu-gray">{t('drukarmyCheck.reading')}</p>
      ) : opened.error ? (
        !notWanted && <FailureNote text={opened.error.message} onRetry={() => void opened.refetch()} />
      ) : (
        <div className="space-y-4 text-sm">
          <div className="space-y-1">
            <p className="text-bambu-gray-light">{t('drukarmyCheck.howTo')}</p>
            {check.has_video && block.take_url && (
              <a
                href={block.take_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-bambu-green hover:underline"
              >
                {t('drukarmyCheck.checkVideo')}
                <ExternalLink className="w-3.5 h-3.5" />
              </a>
            )}
          </div>
          {window!.passed && least === 1 && <p className={warning}>{t('drukarmyCheck.passed')}</p>}
          <div role="group" aria-label={t('drukarmyCheck.photosLabel')} className="space-y-2">
            <p className="text-bambu-gray">{t('drukarmyCheck.photosLabel')}</p>
            {tiles(files.photos, (id) => files.going.includes(id), files.full)}
            <AddPhotos {...photosUpload} />
            {!enough && !busy && (
              <p className={`text-xs ${warning}`}>{least > 1 ? t('drukarmyCheck.needPhotos', { least }) : t('drukarmyCheck.needFile')}</p>
            )}
            {files.full && <p className="text-xs text-bambu-gray">{t('drukarmyCheck.most', { most: PHOTOS_MAX })}</p>}
          </div>
          <div role="group" aria-label={t('drukarmyCheck.video.label')} className="space-y-2">
            <p className="text-bambu-gray">
              {t('drukarmyCheck.video.label')} <span className="text-xs">{t('drukarmyCheck.video.limits')}</span>
            </p>
            {tiles(files.videos, (id) => files.video === id, false)}
            <VideoNotes files={files.videos} />
            <AddVideo video={video} room={check.videos} />
            {chosen && (
              <>
                {chosen.video?.state === 'processing' && <p className="text-xs text-bambu-gray">{t('drukarmyCheck.waitsForVideo')}</p>}
                <p className="text-xs text-bambu-gray">{t('drukarmyCheck.video.shown')}</p>
                {block.take.state === 'application' && check.photos_there > 0 && (
                  <p className={`text-xs ${warning}`}>{t('drukarmyCheck.video.after')}</p>
                )}
              </>
            )}
          </div>
          <div className="flex flex-wrap items-end gap-x-3 gap-y-1">
            <label className="block space-y-1">
              <span className="block text-bambu-gray">{t('drukarmyCheck.minutes')}</span>
              <input
                value={time}
                inputMode="numeric"
                maxLength={5}
                onChange={(event) => setMinutes(event.target.value.replace(/\D/g, ''))}
                className={`w-28 tabular-nums ${input}`}
              />
            </label>
            {sliced !== null && <span className="pb-2 text-xs text-bambu-gray">{t('drukarmyCheck.sliced', { minutes: sliced })}</span>}
          </div>
          <div className="space-y-1">
            <label className="block space-y-1">
              <span className="text-bambu-gray">{t('drukarmyShip.comment')}</span>
              <textarea
                rows={3}
                value={words}
                maxLength={COMMENT_MAX}
                onChange={(event) => setComment(event.target.value)}
                aria-label={t('drukarmyShip.comment')}
                className={`w-full ${input}`}
              />
            </label>
            <p className="text-right text-xs text-bambu-gray tabular-nums">{words.length} / {COMMENT_MAX}</p>
            {window!.not_read && <p className={`text-xs ${warning}`}>{t(`drukarmyCheck.notRead.${window!.not_read}`)}</p>}
          </div>
          {!block.mine && block.taken_by && <p className="text-bambu-gray-light">{t('drukarmyCheck.inNameOf', { name: block.taken_by })}</p>}
        </div>
      )}
    </WorkshopDialog>
  );
}
