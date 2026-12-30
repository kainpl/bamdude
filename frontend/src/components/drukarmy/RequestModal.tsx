import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ExternalLink, FileText, Printer } from 'lucide-react';

import { api, ApiError, type DrukArmyRequestDetail, type DrukArmyText } from '../../api/client';
import { formatDateOnly, type DateFormat } from '../../utils/date';
import { formatFileSize } from '../../utils/file';
import { formatWeight } from '../../utils/weight';
import { useAuth } from '../../contexts/AuthContext';
import { canTakeFromDrukarmy } from '../../utils/workshopRights';
import { Button } from '../Button';
import { FailureNote } from '../FailureNote';
import { LoadingBlock } from '../LoadingBlock';
import { Modal } from '../Modal';
import { RequestBadges, RequestDeadline } from './RequestCard';
import { RequestProgress } from './RequestProgress';
import { RequestPicture } from './RequestPicture';
import { TakeDialog } from './TakeDialog';
import { cleanMarkup, useLabels, useOptionWords, usePick, useSize } from './requestText';

const siteUrl = (id: number) => `https://app.drukarmy.org.ua/print-tasks/${id}`;

function Gallery({ pictures, readAt, name }: { pictures: DrukArmyRequestDetail['pictures']; readAt: number; name: string }) {
  const { t } = useTranslation();
  const [shown, setShown] = useState(0);
  return (
    <div className="space-y-2">
      <RequestPicture picture={pictures[shown]?.large ?? null} readAt={readAt} className="w-full h-72 object-contain rounded-lg" alt={name} />
      {pictures.length > 1 && (
        <ul className="flex flex-wrap gap-2">
          {pictures.map((picture, index) => (
            <li key={picture.large}>
              <button
                type="button"
                onClick={() => setShown(index)}
                aria-pressed={index === shown}
                aria-label={t('drukarmyRequests.showPicture', { number: index + 1 })}
                className={`block rounded overflow-hidden border-2 ${index === shown ? 'border-bambu-green' : 'border-transparent'}`}
              >
                <RequestPicture picture={picture.small} readAt={readAt} className="w-16 h-16 object-cover" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** One of DrukArmy's own texts, when it says anything. */
function Markup({ title, text }: { title: string; text: DrukArmyText }) {
  const html = cleanMarkup(usePick()(text));
  if (!html) return null;
  return (
    <section>
      <h3 className="text-sm font-medium text-white mb-1">{title}</h3>
      <div className="text-sm prose break-words" dangerouslySetInnerHTML={{ __html: html }} />
    </section>
  );
}

/** Names and values; a value there is none of has no row. */
function Rows({ rows }: { rows: [string, string | null][] }) {
  return (
    <dl className="text-sm grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 empty:hidden">
      {rows.map(
        ([name, value], index) =>
          value && (
            <div key={index} className="contents">
              <dt className="text-bambu-gray">{name}</dt>
              <dd className="text-white break-words min-w-0">{value}</dd>
            </div>
          ),
      )}
    </dl>
  );
}

function Details({ request, readAt, dateFormat }: { request: DrukArmyRequestDetail; readAt: number; dateFormat: DateFormat }) {
  const { t } = useTranslation();
  const pick = usePick();
  const optionWords = useOptionWords();
  const label = useLabels();
  const size = useSize();
  const nozzles = request.nozzles.join(', ');
  // DrukArmy keeps the infill as a bare number of percent.
  const infill = request.infill && (/^[0-9]+([.,][0-9]+)?$/.test(request.infill) ? `${request.infill}%` : request.infill);
  const facts: [string, string | null][] = [
    [t('drukarmyRequests.facts.material'), request.materials.join(', ')],
    [t('drukarmyRequests.facts.color'), request.colors.map(label.color).join(', ')],
    [t('drukarmyRequests.facts.nozzle'), nozzles && t('drukarmyRequests.size', { size: nozzles })],
    [t('drukarmyRequests.facts.dimensions'), size(request)],
    [t('drukarmyRequests.facts.weight'), request.weight ? formatWeight(request.weight, t) : null],
    [t('drukarmyRequests.facts.supports'), request.supports === null ? null : t(request.supports ? 'common.yes' : 'common.no')],
    [t('drukarmyRequests.facts.supportsWeight'), request.supports_weight ? formatWeight(request.supports_weight, t) : null],
    [t('drukarmyRequests.facts.infill'), [infill, pick(request.infill_type)].filter(Boolean).join(', ')],
    [t('drukarmyRequests.facts.layerHeight'), request.layer_height && t('drukarmyRequests.size', { size: request.layer_height })],
    [t('drukarmyRequests.facts.walls'), request.walls],
    [t('drukarmyRequests.facts.topLayers'), request.top_layers],
    [t('drukarmyRequests.facts.bottomLayers'), request.bottom_layers],
    [t('drukarmyRequests.facts.difficulty'), request.difficulty && label.difficulty(request.difficulty)],
    [t('drukarmyRequests.facts.postProcessing'), request.post_processing ? t('drukarmyRequests.needed') : null],
    [t('drukarmyRequests.facts.plasticReturn'), request.plastic_return ? t('common.yes') : null],
    [t('drukarmyRequests.facts.shipTo'), [request.locality, request.region].filter(Boolean).join(', ')],
    [t('drukarmyRequests.facts.created'), formatDateOnly(request.created_at, undefined, dateFormat)],
  ];
  return (
    <div className="grid md:grid-cols-2 md:grid-rows-[auto_1fr] gap-4">
      <Gallery pictures={request.pictures} readAt={readAt} name={pick(request.name) ?? ''} />
      <div className="space-y-3 min-w-0 md:col-start-2 md:row-start-1 md:row-span-2">
        <div className="flex flex-wrap gap-1 empty:hidden">
          <RequestBadges request={request} />
          {request.optimized && (
            <span className="px-2 py-0.5 rounded text-xs bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-400">
              {t('drukarmyRequests.optimized')}
            </span>
          )}
          {request.has_check_video && (
            <span className="px-2 py-0.5 rounded text-xs bg-bambu-dark text-bambu-gray">{t('drukarmyRequests.checkVideo')}</span>
          )}
        </div>
        <RequestProgress request={request} />
        <p className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-bambu-gray">
          {request.deadline && <RequestDeadline deadline={request.deadline} dateFormat={dateFormat} />}
          {request.quantity !== null && <span>{t('drukarmyRequests.total', { count: request.quantity })}</span>}
          {request.minimum !== null && <span>{t('drukarmyRequests.minimum', { count: request.minimum })}</span>}
        </p>
        {/* What this variant is, apart from what it may be printed in: both can speak of a colour. */}
        <Rows rows={request.options.map(optionWords)} />
        <Rows rows={facts} />
        {request.files.length > 0 && (
          <section>
            <h3 className="text-sm font-medium text-white mb-1">{t('drukarmyRequests.files')}</h3>
            <ul className="space-y-1 text-sm">
              {request.files.map((file) => (
                <li key={file.url}>
                  <a href={file.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1.5 text-bambu-green hover:underline break-all">
                    <FileText className="w-3.5 h-3.5 shrink-0" />
                    {file.name}
                    {file.size !== null && <span className="text-bambu-gray whitespace-nowrap">{formatFileSize(file.size)}</span>}
                  </a>
                </li>
              ))}
            </ul>
            <p className="mt-1 text-xs text-bambu-gray">{t('drukarmyRequests.filesNote')}</p>
          </section>
        )}
      </div>
      <div className="space-y-4 min-w-0">
        <Markup title={t('drukarmyRequests.description')} text={request.description_html} />
        <Markup title={t('drukarmyRequests.variant')} text={request.variant_html} />
        <Markup title={t('drukarmyRequests.facts.postProcessing')} text={request.post_processing_html} />
        <Markup title={t('drukarmyRequests.product')} text={request.product_html} />
        <Markup title={t('drukarmyRequests.contribution')} text={request.contribution_html} />
      </div>
    </div>
  );
}

/**
 * One request with everything DrukArmy shows of it, and the way to take it: here, for who may, or on its own site.
 * Opened from an order it is the request the order was made of: that is taken already.
 */
export function RequestModal({
  id,
  connection,
  forAbroad = false,
  order,
  dateFormat,
  onClose,
}: {
  id: number;
  /** Whose eyes the request is seen with: another connection is another answer. */
  connection: string;
  /** Opened in the international section: its requests are taken on DrukArmy's own site only. */
  forAbroad?: boolean;
  order?: { projectId: number };
  dateFormat: DateFormat;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const pick = usePick();
  const [taking, setTaking] = useState(false);
  const { data, dataUpdatedAt, error, isFetching, refetch } = useQuery({
    queryKey: ['drukarmyRequest', connection, id, order?.projectId ?? null],
    queryFn: () => (order ? api.drukarmyOrderRequest(order.projectId) : api.drukarmyRequest(id)),
    retry: false,
  });
  // Closed meanwhile: what was read before is no longer a request.
  const gone = error instanceof ApiError && error.code === 'drukarmy_request_gone';
  const number = [data?.code, `#${id}`].filter(Boolean).join(' · ');
  return (
    <Modal
      onClose={onClose}
      size="5xl"
      title={(data && pick(data.name)) ?? t('drukarmyRequests.request')}
      subheader={<p className="px-4 py-3 text-sm text-bambu-gray">{number}</p>}
      bodyClassName="px-4 pb-4"
      footer={
        <>
          <a
            href={siteUrl(id)}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center justify-center gap-2 px-4 py-2 min-h-[44px] md:min-h-0 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-tertiary hover:bg-bambu-gray-dark text-white text-sm font-medium"
          >
            <ExternalLink className="w-4 h-4" />
            {t('drukarmyRequests.openOnSite')}
          </a>
          {data && !gone && !forAbroad && !order && canTakeFromDrukarmy(hasPermission) && (
            <Button onClick={() => setTaking(true)}>
              <Printer className="w-4 h-4" />
              {t('drukarmyTake.title')}
            </Button>
          )}
        </>
      }
    >
      {data && !gone ? (
        <Details request={data} readAt={dataUpdatedAt} dateFormat={dateFormat} />
      ) : isFetching ? (
        <LoadingBlock label={t('common.loading')} />
      ) : (
        <FailureNote text={error?.message ?? ''} onRetry={() => void refetch()} />
      )}
      {taking && data && <TakeDialog of={data} onClose={() => setTaking(false)} />}
    </Modal>
  );
}
