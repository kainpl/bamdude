import { useEffect, useRef, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { AlertTriangle, Check, CircleSlash, Clock, Download, ExternalLink, HelpCircle, Loader2, RotateCcw, Send } from 'lucide-react';

import { api, type DrukArmyNote, type DrukArmyOrder, type DrukArmyOrderFile, type Order } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { invalidateOrderViews, invalidateProductCatalog, PRODUCT_FILE_KEYS } from '../../utils/queryInvalidation';
import { DrukarmyIcon } from '../BrandIcons';
import { Button } from '../Button';
import { FailureNote } from '../FailureNote';
import { PARAM_KEYS, useParamWords, type ParamKey } from '../products/detail/paramWords';
import { PartPrintParams } from '../products/detail/PartPrintParams';
import { WorkshopPanel } from '../workshop/WorkshopPanel';
import { keepOrderBlock, orderBlockQuery } from './orderBlock';
import { NextPhotos } from './NextPhotos';
import { OrderTake } from './OrderTake';
import { goesNow } from './parcels';
import { useVariantWords } from './requestText';
import { Shipments } from './Shipments';
import type { SiteParcel } from './useShipReport';

/** Our own server is asked, and only while files, our number or a report are on their way. */
const POLL_MS = 3000;
const onTheWay = ({ state, updating }: DrukArmyOrderFile) => updating || state === 'waiting' || state === 'loading';
const moves = ({ take, files, shipments, sync_held }: DrukArmyOrder) =>
  take.sending !== null || files.some(onTheWay) || (!sync_held && shipments.some(goesNow));

const STATE_ICON = {
  waiting: <Clock className="w-3.5 h-3.5 text-bambu-gray" />,
  loading: <Loader2 className="w-3.5 h-3.5 animate-spin text-bambu-gray" />,
  ready: <Check className="w-3.5 h-3.5 text-bambu-green" />,
  failed: <AlertTriangle className="w-3.5 h-3.5 text-red-600 dark:text-red-400" />,
  withheld: <CircleSlash className="w-3.5 h-3.5 text-bambu-gray" />,
  unknown: <HelpCircle className="w-3.5 h-3.5 text-bambu-gray" />,
};

const wordsTone = ({ state, newer, updating }: DrukArmyOrderFile) => {
  if (state === 'failed') return 'text-red-600 dark:text-red-400';
  return newer && !updating ? 'text-amber-700 dark:text-amber-400' : 'text-bambu-gray';
};

/** How a file stands, in words; null – it is here and there is nothing to add. */
function useFileWords() {
  const { t } = useTranslation();
  return ({ state, error, newer, updating }: DrukArmyOrderFile): string | null => {
    const why = error && t(`drukarmyOrder.why.${error}`, { defaultValue: error });
    if (state === 'unknown') return null;
    if (state !== 'ready') return state === 'failed' && why ? t('drukarmyOrder.failed', { why }) : t(`drukarmyOrder.state.${state}`);
    if (updating) return t('drukarmyOrder.updating');
    if (newer) return why ? t('drukarmyOrder.newerFailed', { why }) : t('drukarmyOrder.newer');
    // Any other reason was of a version that is not there any more.
    return error === 'unlisted' ? why : null;
  };
}

function FileRow({ file }: { file: DrukArmyOrderFile }) {
  const words = useFileWords()(file);
  return (
    <li className="flex items-start gap-2 text-sm">
      <span className="mt-0.5 shrink-0">{STATE_ICON[file.updating ? 'loading' : file.state]}</span>
      <div className="min-w-0">
        <p className="break-words text-white">
          {file.library_file_id !== null ? (
            <Link to={`/files?selected=${file.library_file_id}`} className="hover:text-bambu-green hover:underline">{file.name}</Link>
          ) : (
            file.name
          )}{' '}
          <span className="text-bambu-gray">×{file.qty}</span>
        </p>
        {words && <p className={`text-xs ${wordsTone(file)}`}>{words}</p>}
        <PartPrintParams params={file.params} />
      </div>
    </li>
  );
}

/** The parameters DrukArmy changed and the product did not: "Walls: 3 → 4; Infill: 15 → 20". */
function useChangeWords() {
  const { t } = useTranslation();
  const words = useParamWords();
  // What nobody could read stands apart from the rest, under the same names.
  const flat = (said: unknown) => {
    const { unread, ...read } = (said ?? {}) as Record<string, unknown>;
    return { ...read, ...(unread as Record<string, unknown> | undefined) };
  };
  return ({ ours, theirs }: DrukArmyNote) => {
    const [before, after] = [flat(ours), flat(theirs)];
    const value = (key: ParamKey, said: unknown) => (said === null || said === undefined ? '–' : words.value(key, said));
    return PARAM_KEYS.filter((key) => key in before || key in after)
      .map((key) => t('drukarmyOrder.note.change', { name: words.name(key), ours: value(key, before[key]), theirs: value(key, after[key]) }))
      .join('; ');
  };
}

function NoteText({ note }: { note: DrukArmyNote }) {
  const { t } = useTranslation();
  const changes = useChangeWords();
  // A code this build does not know is still worth reading.
  const unknown = [note.code, note.file].filter(Boolean).join(': ');
  return t(`drukarmyOrder.note.${note.code}`, {
    defaultValue: unknown,
    file: note.file,
    ours: note.ours,
    theirs: note.theirs,
    changes: note.code === 'params_kept' ? changes(note) : undefined,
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
    refetchInterval: ({ state: { data: kept } }) => (kept && moves(kept) ? POLL_MS : false),
  });
  const load = useMutation({
    mutationFn: (newer: boolean) => api.drukarmyLoadFiles(orderId, newer),
    onSuccess: (answer) => keepOrderBlock(queryClient, orderId, answer),
  });

  // A file that has come, or its new version, is a part's source and stands in the library: the page and the
  // product show it.
  const current = data?.files.filter(({ state, newer }) => state === 'ready' && !newer).length;
  const seen = useRef(current);
  useEffect(() => {
    if (seen.current !== undefined && current !== undefined && current > seen.current) {
      invalidateOrderViews(queryClient);
      invalidateProductCatalog(queryClient);
      for (const key of ['library-files', 'library-file', 'library-version', ...PRODUCT_FILE_KEYS]) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
    }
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
  const mayLoad = hasPermission('drukarmy:auth') && hasPermission('library:upload');
  const active = order.status === 'active';
  const ready = data.files.filter(({ state }) => state === 'ready').length;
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
        {data.shipments.length > 0 && (
          <section>
            <p className="text-sm font-medium text-white">{t('drukarmyShip.parcels')}</p>
            <Shipments shipments={data.shipments} of={{ orderId, block: data, onIssue: (there) => onOrderAction('fulfil', there) }} />
          </section>
        )}
        <NextPhotos orderId={orderId} photos={data.photos} ships={data.shipping !== null} active={active} />
        {data.files.length > 0 && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p role="status" className="text-sm text-white">
                {data.files.some(({ state }) => state === 'unknown')
                  ? t('drukarmyOrder.takerGone')
                  : t('drukarmyOrder.loaded', { ready, total: data.files.length })}
              </p>
              {mayLoad && (data.can_retry || data.can_update) && (
                <div className="flex flex-wrap gap-2">
                  {data.can_update && loadButton(true, <Download className="w-3.5 h-3.5" />, t('drukarmyOrder.loadNewer'))}
                  {data.can_retry && loadButton(false, <RotateCcw className="w-3.5 h-3.5" />, t('common.retry'))}
                </div>
              )}
            </div>
            {load.error && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{load.error.message}</p>}
            <ul className="grid gap-x-6 gap-y-2 sm:grid-cols-2">
              {data.files.map((file, index) => (
                <FileRow key={index} file={file} />
              ))}
            </ul>
          </>
        )}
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
    </WorkshopPanel>
  );
}
