import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ExternalLink, FileText } from 'lucide-react';

import { api, type DrukArmyRequestDetail, type DrukArmyText } from '../../api/client';
import { formatDateOnly, type DateFormat } from '../../utils/date';
import { formatFileSize } from '../../utils/file';
import { formatWeight } from '../../utils/weight';
import { FailureNote } from '../FailureNote';
import { LoadingBlock } from '../LoadingBlock';
import { Modal } from '../Modal';
import { RequestBadges, RequestDeadline } from './RequestCard';
import { RequestProgress } from './RequestProgress';
import { RequestPicture } from './RequestPicture';
import { cleanMarkup, useLabels, usePick, useSize } from './requestText';

const siteUrl = (id: number) => `https://app.drukarmy.org.ua/print-tasks/${id}`;

function Gallery({ pictures, name }: { pictures: DrukArmyRequestDetail['pictures']; name: string }) {
  const { t } = useTranslation();
  const [shown, setShown] = useState(0);
  return (
    <div className="space-y-2">
      <RequestPicture picture={pictures[shown]?.large ?? null} className="w-full h-72 object-contain rounded-lg" alt={name} />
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
                <RequestPicture picture={picture.small} className="w-16 h-16 object-cover" />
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

function Details({ request, dateFormat }: { request: DrukArmyRequestDetail; dateFormat: DateFormat }) {
  const { t } = useTranslation();
  const pick = usePick();
  const label = useLabels();
  const size = useSize();
  const nozzles = request.nozzles.join(', ');
  const facts: [string, string | null][] = [
    ...request.options.map((option): [string, string | null] => [pick(option.name) ?? '', pick(option.value)]),
    [t('drukarmyRequests.facts.material'), request.materials.join(', ')],
    [t('drukarmyRequests.facts.color'), request.colors.map(label.color).join(', ')],
    [t('drukarmyRequests.facts.nozzle'), nozzles && t('drukarmyRequests.size', { size: nozzles })],
    [t('drukarmyRequests.facts.dimensions'), size(request)],
    [t('drukarmyRequests.facts.weight'), request.weight ? formatWeight(request.weight, t) : null],
    [t('drukarmyRequests.facts.supports'), request.supports === null ? null : t(request.supports ? 'common.yes' : 'common.no')],
    [t('drukarmyRequests.facts.supportsWeight'), request.supports_weight ? formatWeight(request.supports_weight, t) : null],
    [t('drukarmyRequests.facts.infill'), [request.infill, request.infill_type].filter(Boolean).join(', ')],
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
      <Gallery pictures={request.pictures} name={pick(request.name) ?? ''} />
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
        <dl className="text-sm grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
          {facts
            .filter(([, value]) => value)
            .map(([name, value]) => (
              <div key={name} className="contents">
                <dt className="text-bambu-gray">{name}</dt>
                <dd className="text-white break-words min-w-0">{value}</dd>
              </div>
            ))}
        </dl>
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

/** One request with everything DrukArmy shows of it. It is taken on DrukArmy's own site. */
export function RequestModal({ id, dateFormat, onClose }: { id: number; dateFormat: DateFormat; onClose: () => void }) {
  const { t } = useTranslation();
  const pick = usePick();
  const { data, error, isFetching, refetch } = useQuery({
    queryKey: ['drukarmyRequest', id],
    queryFn: () => api.drukarmyRequest(id),
    retry: false,
  });
  const number = [data?.code, `#${id}`].filter(Boolean).join(' · ');
  return (
    <Modal
      onClose={onClose}
      size="5xl"
      title={(data && pick(data.name)) ?? t('drukarmyRequests.request')}
      subheader={<p className="px-4 py-3 text-sm text-bambu-gray">{number}</p>}
      bodyClassName="px-4 pb-4"
      footer={
        <a href={siteUrl(id)} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-bambu-green hover:bg-bambu-green-light text-white text-sm font-medium">
          <ExternalLink className="w-4 h-4" />
          {t('drukarmyRequests.openOnSite')}
        </a>
      }
    >
      {data ? (
        <Details request={data} dateFormat={dateFormat} />
      ) : isFetching ? (
        <LoadingBlock label={t('common.loading')} />
      ) : (
        <FailureNote text={error?.message ?? ''} onRetry={() => void refetch()} />
      )}
    </Modal>
  );
}
