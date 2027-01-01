import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Download, ExternalLink, FileText, Loader2, RotateCcw, Send } from 'lucide-react';

import { api, type DrukArmyNote, type DrukArmyOrder, type DrukArmyOrderFile, type DrukArmyPhoto, type Order } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import type { DateFormat } from '../../utils/date';
import { invalidateDrukarmyFiles, invalidateOrderViews } from '../../utils/queryInvalidation';
import { DrukarmyIcon } from '../BrandIcons';
import { Button } from '../Button';
import { FailureNote } from '../FailureNote';
import { WorkshopPanel } from '../workshop/WorkshopPanel';
import { connectionOf } from './connection';
import { CheckFiles, FileChanges } from './FileChanges';
import { FileChangesDialog } from './FileChangesDialog';
import { useParamChanges } from './fileChangeWords';
import { keepOrderBlock, orderBlockQuery } from './orderBlock';
import { NextPhotos } from './NextPhotos';
import { OrderFiles } from './OrderFiles';
import { OrderTake } from './OrderTake';
import { goesNow } from './parcels';
import { QualityCheck } from './QualityCheck';
import { RequestModal } from './RequestModal';
import { useVariantWords } from './requestText';
import { Shipments } from './Shipments';
import type { SiteParcel } from './useShipReport';
import { useVideoUpload } from './useVideoUpload';

/** Our own server is asked, and only while something is on its way: files, our number, a report, a test print. */
const POLL_MS = 3000;
/** DrukArmy does not answer: BamDude itself asks it again in some minutes. */
const NO_ANSWER_POLL_MS = 30_000;
const onTheWay = ({ state, updating, left }: DrukArmyOrderFile) => !left && (updating || state === 'waiting' || state === 'loading');
const isProcessed = ({ video }: DrukArmyPhoto) => video?.state === 'processing';
/** How often a page asks how far the test print is; false – nothing of it changes by itself. */
const pollCheck = ({ check, photos, take, sync_held }: DrukArmyOrder) => {
  const sample = check?.sample;
  if (photos.some(isProcessed) || sample?.files.some(isProcessed)) return POLL_MS;
  if (check?.state !== 'going' || sample?.state !== 'waiting') return false;
  if (sample.going !== null) return POLL_MS;
  // It is looked after all the same: the last file has just got there, or a better time is waited for.
  return !sync_held && take.connected && (sample.reason === null ? POLL_MS : NO_ANSWER_POLL_MS);
};
const pollEvery = (block: DrukArmyOrder) => {
  const { take, files, shipments, sync_held } = block;
  const check = pollCheck(block);
  if (files.some(onTheWay) || (!sync_held && shipments.some(goesNow)) || check === POLL_MS) return POLL_MS;
  if (take.sending === null) return check;
  return take.no_answer ? NO_ANSWER_POLL_MS : POLL_MS;
};

function NoteText({ note }: { note: DrukArmyNote }) {
  const { t } = useTranslation();
  const paramChanges = useParamChanges();
  // A code this build does not know is still worth reading.
  const unknown = [note.code, note.file].filter(Boolean).join(': ');
  return t(`drukarmyOrder.note.${note.code}`, {
    defaultValue: unknown,
    file: note.file,
    ours: note.ours,
    theirs: note.theirs,
    changes: note.code === 'params_kept' ? paramChanges(note.ours, note.theirs).join('; ') : undefined,
  });
}

/**
 * The DrukArmy request an order was made of: how its take stands, what became of its parcels, how far its
 * files are, and what a person should know of how the order was made.
 */
export function OrderDrukarmy({ order, canEdit, onOrderAction, headingLevel = 2 }: {
  order: Order;
  canEdit: boolean;
  /** Opens the page's own window; `there` – the goods are a parcel reported on the PrintArmy site already. */
  onOrderAction: (action: 'cancel' | 'reopen' | 'fulfil', there?: SiteParcel) => void;
  headingLevel?: 2 | 3;
}) {
  const orderId = order.id;
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const variantWords = useVariantWords();
  const { data, error, isFetching, refetch } = useQuery({
    ...orderBlockQuery(orderId),
    staleTime: 0,
    refetchInterval: ({ state: { data: kept } }) => (kept ? pollEvery(kept) : false),
  });
  const status = useQuery({ queryKey: ['drukarmyStatus'], queryFn: api.drukarmyStatus, enabled: !!data && hasPermission('drukarmy:auth') });
  const preferences = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences });
  const [cardOpen, setCardOpen] = useState(false);
  const [changesOpen, setChangesOpen] = useState(false);
  const video = useVideoUpload(orderId);
  const load = useMutation({
    mutationFn: (newer: boolean) => api.drukarmyLoadFiles(orderId, newer),
    onSuccess: (answer) => keepOrderBlock(queryClient, orderId, answer),
  });

  // A file that has come, or its new version, is a part's source and stands in the library: the page and the
  // product show it.
  const current = data?.files.filter(({ state, newer }) => state === 'ready' && !newer).length;
  const seen = useRef(current);
  useEffect(() => {
    if (seen.current !== undefined && current !== undefined && current > seen.current) invalidateDrukarmyFiles(queryClient);
    seen.current = current;
  }, [current, queryClient]);
  // The line follows DrukArmy by itself, a reading included: the rest of the page shows it too.
  const ours = data?.take.ours;
  const seenOurs = useRef(ours);
  useEffect(() => {
    if (seenOurs.current !== undefined && ours !== seenOurs.current) invalidateOrderViews(queryClient);
    seenOurs.current = ours;
  }, [ours, queryClient]);

  if (!data) return error && !isFetching ? <FailureNote text={error.message} onRetry={() => void refetch()} /> : null;
  const connection = connectionOf(status.data);
  const mayLoad = hasPermission('drukarmy:auth') && hasPermission('library:upload');
  const active = order.status === 'active';
  const needed = data.files.filter(({ left }) => !left);
  const ready = needed.filter(({ state }) => state === 'ready').length;
  const loadButton = (newer: boolean, icon: ReactNode, label: string) => (
    <Button size="sm" variant="secondary" onClick={() => load.mutate(newer)} disabled={load.isPending}>
      {load.isPending && load.variables === newer ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : icon}
      {label}
    </Button>
  );
  return (
    <WorkshopPanel
      data-testid="order-drukarmy"
      headingLevel={headingLevel}
      title={
        <span className="flex items-center gap-2">
          <DrukarmyIcon className="w-5 h-5 shrink-0" />
          <span className="min-w-0 break-words">
            {[t('drukarmyOrder.title', { request: data.request_id }), variantWords(data.options)].filter(Boolean).join(' · ')}
          </span>
        </span>
      }
      actions={
        <>
          {!data.mine && data.taken_by && <span className="text-sm text-bambu-gray">{t('drukarmyOrder.takenBy', { name: data.taken_by })}</span>}
          {connection !== null && (
            <Button size="sm" variant="secondary" onClick={() => setCardOpen(true)}>
              <FileText className="w-3.5 h-3.5" />
              {t('drukarmyOrder.card')}
            </Button>
          )}
          {active && data.shipping && (
            <Button size="sm" variant="secondary" onClick={() => onOrderAction('fulfil')}>
              <Send className="w-3.5 h-3.5" />
              {t('drukarmyShip.send')}
            </Button>
          )}
          <a
            href={data.url}
            target="_blank"
            rel="noopener noreferrer"
            aria-label={t('drukarmyOrder.open')}
            data-hint={t('drukarmyOrder.open')}
            className="text-bambu-gray hover:text-white"
          >
            <ExternalLink className="w-4 h-4" />
          </a>
        </>
      }
    >
      <div className="space-y-3">
        <OrderTake orderId={orderId} active={active} block={data} canEdit={canEdit} onOrderAction={onOrderAction} />
        {data.check && <QualityCheck order={order} block={data} check={data.check} video={video} canEdit={canEdit} />}
        {data.shipments.length > 0 && (
          <section>
            <p className="text-sm font-medium text-white">{t('drukarmyShip.parcels')}</p>
            <Shipments shipments={data.shipments} of={{ orderId, block: data, onIssue: (there) => onOrderAction('fulfil', there) }} />
          </section>
        )}
        <NextPhotos orderId={orderId} block={data} video={video} canEdit={canEdit} active={active} />
        {data.files.length > 0 && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p role="status" className="text-sm text-white">
                {data.files.some(({ state }) => state === 'unknown')
                  ? t('drukarmyOrder.takerGone')
                  : t('drukarmyOrder.loaded', { ready, total: needed.length })}
              </p>
              <div className="flex flex-wrap gap-2 empty:hidden">
                {mayLoad && data.can_update && loadButton(true, <Download className="w-3.5 h-3.5" />, t('drukarmyOrder.loadNewer'))}
                {mayLoad && data.can_retry && loadButton(false, <RotateCcw className="w-3.5 h-3.5" />, t('common.retry'))}
                <CheckFiles block={data} active={active} onOpen={() => setChangesOpen(true)} />
              </div>
            </div>
            {load.error && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{load.error.message}</p>}
          </>
        )}
        {data.changes && <FileChanges changes={data.changes} onOpen={() => setChangesOpen(true)} />}
        {data.files.length > 0 && <OrderFiles order={order} files={data.files} lineId={canEdit && active ? data.line_id : null} />}
        {data.notes.length > 0 && (
          <section>
            <p id={`drukarmy-notes-${orderId}`} className="text-sm font-medium text-white">{t('drukarmyOrder.notes')}</p>
            <ul aria-labelledby={`drukarmy-notes-${orderId}`} className="mt-1 list-disc space-y-1 pl-5 text-sm text-bambu-gray-light break-words">
              {data.notes.map((note, index) => (
                <li key={index}><NoteText note={note} /></li>
              ))}
            </ul>
          </section>
        )}
      </div>
      {changesOpen && <FileChangesDialog order={order} requestId={data.request_id} onClose={() => setChangesOpen(false)} />}
      {cardOpen && connection !== null && (
        <RequestModal
          id={data.request_id}
          connection={connection}
          order={{ projectId: orderId }}
          dateFormat={(preferences.data?.date_format ?? 'system') as DateFormat}
          onClose={() => setCardOpen(false)}
        />
      )}
    </WorkshopPanel>
  );
}
