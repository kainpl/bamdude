import type { ReactNode } from 'react';
import type { UseQueryResult } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { SlicerHealth, SystemInfo, ZigbeeDevice, ZigbeeStatus } from '../../api/client';
import { isPassing } from '../../utils/installedSlicer';
import { SidecarIdentity } from '../SidecarIdentity';
import { StepPreviewComponentRow } from '../StepPreviewComponentRow';
import { serviceStates, type ServiceId } from './attention';
import { Code, InfoCard, ServiceRow, type Tone } from './parts';
import { SERVICE_KEYS } from './serviceKeys';

const TROUBLESHOOTING = 'reference/troubleshooting/';
/** A block of background services: thin lines between its rows, a stronger one between the blocks. */
const BLOCK = 'divide-y divide-bambu-dark-tertiary py-3 first:pt-0 last:pb-0';

function DocsLink({ anchor, children }: { anchor: string; children: string }) {
  const { i18n } = useTranslation();
  const lang = i18n.resolvedLanguage?.startsWith('uk') ? 'uk/' : '';
  return (
    <p>
      <a
        href={`https://docs.bamdude.top/${lang}${TROUBLESHOOTING}#${anchor}`}
        target="_blank"
        rel="noopener noreferrer"
        className="text-bambu-green hover:underline"
      >
        {children}
      </a>
    </p>
  );
}

const time = (iso: string) => new Date(iso).toLocaleTimeString();

function SlicerRow({ name, query, other }: { name: string; query: UseQueryResult<SlicerHealth>; other: UseQueryResult<SlicerHealth> }) {
  const { t } = useTranslation();
  const { data, isError } = query;
  // The query itself failing (no answer from BamDude) is not the slicer's state.
  const error = data?.error ?? (isError ? 'request_failed' : null);
  const installed = data?.source === 'installed';
  const [tone, state]: [Tone, string] = !data && !isError
    ? ['idle', t('slicerHealth.statusChecking')]
    : data?.healthy
      ? ['ok', t('slicerHealth.cardReady', { version: data.version ?? '?' })]
      : installed
        ? [isPassing(data.state) ? 'idle' : 'bad', t(`slicerSource.states.${data.state}`)]
        : ['bad', t('slicerHealth.cardOffline')];
  // One that answers is enough (`attention`): the other may never have been installed.
  const alone = other.isError || other.data?.healthy === false;
  return (
    <ServiceRow
      name={name}
      summary={installed ? t('slicerSource.installed') : (data?.url ?? undefined)}
      tone={tone}
      state={state}
      problem={tone === 'bad' && alone}
    >
      {data?.url && <p>{t('slicerHealth.address')}: <Code>{data.url}</Code></p>}
      {!data?.healthy && error && <p className="text-red-700 dark:text-red-400 [overflow-wrap:anywhere]">{error}</p>}
      <SidecarIdentity health={data} />
      {installed && !!data.restarts && <p>{t('slicerSource.restarts')}: {data.restarts}</p>}
      <p className="text-xs">{t(installed ? 'slicerSource.description' : 'slicerHealth.sectionDescription')}</p>
    </ServiceRow>
  );
}

/**
 * Everything that works beside the server itself. A row says what the service is for and how it is; opened –
 * every fact there is about it. The broken ones are open already.
 */
export function ServicesTab({ info, slicers, zigbee, zigbeeDevices }: {
  info: SystemInfo | undefined;
  /** `null` – no right to ask; `enabled: undefined` – the setting is not known yet. */
  slicers: { enabled: boolean | undefined; orcaslicer: UseQueryResult<SlicerHealth>; bambuStudio: UseQueryResult<SlicerHealth> } | null;
  zigbee: ZigbeeStatus | undefined;
  zigbeeDevices: ZigbeeDevice[] | undefined;
}) {
  const { t } = useTranslation();
  const states = info && serviceStates(info);

  /** The part every background service has in common: name, purpose, state, scope, its reason as a code. */
  const row = (id: ServiceId, reason: string | null | undefined, children?: ReactNode, lead?: ReactNode) => {
    const key = `system.${SERVICE_KEYS[id]}`;
    const { state, problem } = states![id];
    return (
      <ServiceRow
        key={id}
        name={t(`${key}.title`)}
        summary={t(`${key}.summary`)}
        tone={state === 'ready' ? (problem ? 'warn' : 'ok') : 'warn'}
        state={t(`${key}.states.${state}`)}
        problem={problem}
      >
        {lead}
        <p>{t(`${key}.scope`)}</p>
        {reason && <p>{t(`${key}.reason`)}: <Code>{reason}</Code></p>}
        {children}
      </ServiceRow>
    );
  };

  const preview = info?.preview;
  const camera = info?.camera_worker;
  const broker = info?.worker_broker;
  const render = info?.part_render_worker;
  const renderReason = render?.reason && t(`system.partRenderWorker.reasons.${render.reason}`, { defaultValue: '' });

  return (
    <div className="space-y-4">
      {slicers && slicers.enabled !== undefined && (
        <InfoCard title={t('slicerHealth.sectionTitle')}>
          {slicers.enabled ? (
            <div className="divide-y divide-bambu-dark-tertiary">
              <SlicerRow name="OrcaSlicer" query={slicers.orcaslicer} other={slicers.bambuStudio} />
              <SlicerRow name="Bambu Studio" query={slicers.bambuStudio} other={slicers.orcaslicer} />
            </div>
          ) : (
            <p className="text-bambu-gray">{t('slicerHealth.notEnabled')}</p>
          )}
        </InfoCard>
      )}

      {info && states && (
        <InfoCard title={t('system.backgroundServices')}>
          <div className="divide-y-2 divide-bambu-gray/40">
            {/* First: five of the workers below stand on it. */}
            <div className={BLOCK}>
              {row('broker', broker?.reason, (
                <>
                  {broker?.restarts !== undefined && <p>{t('system.workerBroker.restarts')}: {broker.restarts}</p>}
                  {broker?.reason === 'restarting' && broker.next_attempt_at && (
                    <p>{t('system.workerBroker.nextAttempt')}: {time(broker.next_attempt_at)}</p>
                  )}
                  {broker?.reason === 'restart_paused' && broker.until && (
                    <p>{t('system.workerBroker.pausedUntil')}: {time(broker.until)}</p>
                  )}
                  {broker?.reason === 'restart_blocked' && (
                    <p className="text-amber-700 dark:text-amber-400">{t('system.workerBroker.blockedBroker')}</p>
                  )}
                  {(broker?.blocked?.length ?? 0) > 0 && (
                    <p className="text-amber-700 dark:text-amber-400">
                      {t('system.workerBroker.blocked')}:{' '}
                      {broker!.blocked!.map((name, index) => (
                        <span key={name}>
                          {index > 0 && ', '}
                          <Code>{name}</Code>
                        </span>
                      ))}
                    </p>
                  )}
                </>
              ))}
            </div>
            <div className={BLOCK}>
              <ServiceRow
                name={t('system.preview.title')}
                summary={t('system.preview.summary')}
                tone={states.preview.state === 'ready' ? 'ok' : 'warn'}
                state={t(`system.preview.states.${states.preview.state}`)}
                problem={states.preview.problem}
              >
                {preview?.reason && <p>{t(`system.preview.reasons.${preview.reason}`)}</p>}
                <p>{t('system.preview.scope')}</p>
                {preview?.state !== 'ready' && (
                  <>
                    <p>{t(preview?.recovery_required ? 'system.preview.manualRecovery' : 'system.preview.checkLogs')}</p>
                    {preview?.error_type && <p>{t('system.preview.error')}: <Code>{preview.error_type}</Code></p>}
                    {preview?.runtime_dir && <p>{t('system.preview.directory')}: <Code>{preview.runtime_dir}</Code></p>}
                    <DocsLink anchor="local-preview-service">{t('system.preview.guide')}</DocsLink>
                  </>
                )}
              </ServiceRow>
              {row('camera', camera?.reason, (
                <>
                  {camera?.next_retry_at && <p>{t('system.cameraWorker.nextRetry')}: {time(camera.next_retry_at)}</p>}
                  {camera?.restart_count !== undefined && <p>{t('system.cameraWorker.restarts')}: {camera.restart_count}</p>}
                </>
              ))}
              {row('analysis', info.analysis_worker?.reason)}
              {row('assembly', info.assembly_worker?.reason)}
              {row('libraryFile', info.library_file_worker?.reason)}
              {row('partRender', render?.reason, (
                <>
                  {render?.runtime && (
                    <p>{t('system.partRenderWorker.runtime', { version: render.runtime.version, pinnedAt: render.runtime.pinned_at ?? '–' })}</p>
                  )}
                  {render?.queue && (
                    <p>{t('system.partRenderWorker.queue', { pending: render.queue.pending, failed: render.queue.failed })}</p>
                  )}
                  {render?.last && (
                    <p>
                      {t('system.partRenderWorker.last', {
                        outcome: t(`system.partRenderWorker.outcomes.${render.last.outcome}`, { defaultValue: render.last.outcome }),
                        seconds: (render.last.elapsed_ms / 1000).toFixed(1),
                      })}
                    </p>
                  )}
                  {render?.state !== 'ready' && (
                    <DocsLink anchor="part-thumbnail-worker">{t('system.partRenderWorker.guide')}</DocsLink>
                  )}
                </>
              ), renderReason && <p>{renderReason}</p>)}
            </div>
            {info.step_preview && (
              <div className={BLOCK}>
                <StepPreviewComponentRow state={info.step_preview} />
              </div>
            )}
          </div>
        </InfoCard>
      )}

      {/* Only while Zigbee is in use: a diagnostics page should not carry a permanent entry about a feature
          the install has switched off. */}
      {zigbee && zigbee.state !== 'disabled' && (
        <InfoCard title="Zigbee">
          <ServiceRow
            name={t('system.zigbeeCoordinator')}
            summary={[zigbee.coordinator?.manufacturer, zigbee.coordinator?.model].filter(Boolean).join(' ') || undefined}
            tone={zigbee.state === 'up' ? 'ok' : zigbee.state === 'error' ? 'bad' : 'warn'}
            state={t(`settings.zigbee.state.${zigbee.state}`)}
            problem={zigbee.state === 'error'}
          >
            {/* Verbatim: the reason is the only part that says what to do. */}
            {zigbee.reason && <p className="text-white [overflow-wrap:anywhere]">{zigbee.reason}</p>}
            <p>{t('system.zigbeePairedDevices')}: {zigbeeDevices?.length ?? '–'}</p>
            {zigbee.coordinator && (
              <>
                <p>
                  {t('system.zigbeeRadio')}:{' '}
                  {[zigbee.coordinator.manufacturer, zigbee.coordinator.model].filter(Boolean).join(' ') || '–'}
                  {zigbee.coordinator.version && `, v${zigbee.coordinator.version}`}
                </p>
                <p>{t('system.zigbeeAddress')}: <Code>{zigbee.coordinator.ieee}</Code></p>
                {zigbee.network && (
                  <p>{t('settings.zigbee.channel')}: {zigbee.network.channel}, PAN: {zigbee.network.pan_id}</p>
                )}
              </>
            )}
          </ServiceRow>
        </InfoCard>
      )}
    </div>
  );
}
