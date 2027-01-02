import { useEffect, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, CheckCircle2, Loader2, RefreshCw, XCircle } from 'lucide-react';
import { api, type InstalledSlicer, type SlicerSource } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useSlicerHealth, type SlicerKind } from '../hooks/useSlicerHealth';
import { useSettingsDraft } from '../pages/settings/settingsDraftContext';
import { formatFileSize } from '../utils/file';
import { checkedWithAnother, isPassing, PASSING_POLL_MS } from '../utils/installedSlicer';
import { SidecarIdentity } from './SidecarIdentity';
import { SlicerHealthIndicator } from './SlicerHealthIndicator';
import { SlicerOutdatedNote } from './SlicerOutdatedNote';

const SLICERS = {
  bambu_studio: {
    name: 'Bambu Studio',
    source: 'slicer_source_bambu_studio',
    address: 'bambu_studio_api_url',
    placeholder: 'http://localhost:3001',
    label: 'settings.bambuStudioApiUrl',
    fallback: 'settings.bambuStudioApiUrlDescription',
  },
  orcaslicer: {
    name: 'OrcaSlicer',
    source: 'slicer_source_orcaslicer',
    address: 'orcaslicer_api_url',
    placeholder: 'http://localhost:3003',
    label: 'settings.orcaslicerApiUrl',
    fallback: 'settings.orcaslicerApiUrlDescription',
  },
} as const;

const SOURCES_KEY = ['slicerSources'];

/** What a person cannot use as it is; `available` and the states of a running service are not among them. */
const UNUSABLE = ['not_found', 'unsafe_location', 'too_old', 'unsupported_here'];

/**
 * Where one slicer runs: the program installed on BamDude's computer, or the sidecar at an address. The choice is
 * the settings draft's and is saved like the rest of the page; what the installed one is doing comes from the
 * server, asked again every two seconds only while that changes by itself.
 */
export function SlicerSourceCard({ kind }: { kind: SlicerKind }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { isAdmin, hasPermission } = useAuth();
  const { localSettings, updateSetting } = useSettingsDraft();
  const slicer = SLICERS[kind];
  const canEdit = isAdmin && hasPermission('settings:update');
  const chosen: SlicerSource = localSettings[slicer.source] ?? 'sidecar';

  const sources = useQuery({
    queryKey: SOURCES_KEY,
    queryFn: api.getSlicerSources,
    enabled: isAdmin,
    refetchInterval: (query) => {
      const mine = query.state.data?.[kind];
      if (!mine) return false;
      // Chosen and only `available`: the choice is not saved yet, or its service is about to start.
      const settling = mine.source !== chosen || (chosen === 'installed' && mine.installed.state === 'available');
      return settling || (chosen === 'installed' && isPassing(mine.installed.state)) ? PASSING_POLL_MS : false;
    },
  });
  const health = useSlicerHealth(kind);
  const mine = sources.data?.[kind];
  // Whoever is no administrator is not told where the program lies; how it is, they are.
  const installed: Partial<InstalledSlicer> | undefined =
    mine?.installed ?? (health.data?.source === 'installed' ? { ...health.data, version: health.data.version ?? null } : undefined);

  // The slicer cards of the other pages read the health: what changed here is news there.
  const news = mine && `${mine.source} ${mine.installed.state}`;
  useEffect(() => {
    if (news) void queryClient.invalidateQueries({ queryKey: ['slicerHealth', kind] });
  }, [news, kind, queryClient]);

  const rescan = useMutation({
    mutationFn: api.rescanSlicerSources,
    onSuccess: (data) => queryClient.setQueryData(SOURCES_KEY, data),
  });
  const again = (label: string) => canEdit && (
    <button
      type="button"
      onClick={() => rescan.mutate()}
      disabled={rescan.isPending}
      className="inline-flex items-center gap-1.5 rounded border border-bambu-dark-tertiary px-2 py-1 text-xs text-white hover:border-bambu-gray disabled:opacity-50"
    >
      <RefreshCw className={`w-3.5 h-3.5 ${rescan.isPending ? 'animate-spin' : ''}`} aria-hidden />
      {label}
    </button>
  );

  const state = installed?.state === 'available' && chosen === 'installed' ? 'starting' : installed?.state;
  const unusable = state !== undefined && UNUSABLE.includes(state);
  const facts = { slicer: slicer.name, version: installed?.version ?? '?' };
  const why = (): string | null => {
    if (!state) return null;
    if (state === 'presets_failed') {
      return t([`slicerSource.why.presets_failed_${installed?.reason}`, 'slicerSource.why.presets_failed_offline'], facts);
    }
    return state === 'ready' || state === 'starting' || state === 'available' ? null : t(`slicerSource.why.${state}`, facts);
  };
  const anotherVersion = checkedWithAnother(installed);

  const option = (source: SlicerSource, title: string, words: ReactNode, disabled = false) => (
    <label
      className={`flex items-start gap-2 rounded-lg border p-3 ${
        chosen === source ? 'border-bambu-green bg-bambu-green/10' : 'border-bambu-dark-tertiary'
      } ${disabled || !canEdit ? 'cursor-not-allowed' : 'cursor-pointer hover:border-bambu-gray/50'}`}
    >
      <input
        type="radio"
        name={slicer.source}
        checked={chosen === source}
        disabled={disabled || !canEdit}
        onChange={() => updateSetting(slicer.source, source)}
        className="mt-0.5 w-4 h-4 shrink-0 accent-bambu-green"
      />
      <span className="min-w-0">
        <span className={`block text-sm ${disabled ? 'text-bambu-gray' : 'text-white'}`}>{title}</span>
        <span className="block text-xs text-bambu-gray mt-0.5 [overflow-wrap:anywhere]">{words}</span>
      </span>
    </label>
  );

  return (
    <section aria-label={slicer.name} className="rounded-lg border border-bambu-dark-tertiary p-3 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <h3 className="text-sm font-medium text-white">{slicer.name}</h3>
        {chosen === 'installed' ? (
          <InstalledState state={state} version={facts.version} downloaded={installed?.downloaded_bytes ?? null} />
        ) : (
          health.data?.source !== 'installed' && <SlicerHealthIndicator slicer={kind} variant="inline" />
        )}
      </div>

      <fieldset>
        <legend className="text-xs text-bambu-gray mb-2">{t('slicerSource.where')}</legend>
        <div className="grid sm:grid-cols-2 gap-2">
          {option(
            'installed',
            t('slicerSource.installed'),
            unusable ? t(`slicerSource.states.${state}`) : installed?.version ? t('slicerSource.found', facts) : t('slicerSource.installedHint'),
            chosen !== 'installed' && (unusable || (isAdmin && !installed)),
          )}
          {option('sidecar', t('slicerSource.sidecar'), t('slicerSource.sidecarHint'))}
        </div>
      </fieldset>

      {(chosen === 'installed' || unusable) && why() && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="min-w-0 flex-1 basis-60 text-xs text-bambu-gray">{why()}</p>
          {(state === 'not_found' || state === 'unsafe_location' || state === 'too_old') && again(t('slicerSource.searchAgain'))}
          {(state === 'presets_failed' || state === 'failed' || state === 'runtime_missing') && again(t('slicerSource.tryAgain'))}
        </div>
      )}

      {chosen === 'installed' ? (
        <div className="space-y-1 text-xs text-bambu-gray">
          {installed?.path && <p className="[overflow-wrap:anywhere]">{t('slicerSource.folder')}: {installed.path}</p>}
          {anotherVersion && !unusable && (
            <p className="flex items-start gap-1.5 text-amber-700 dark:text-amber-400">
              <AlertTriangle className="w-3.5 h-3.5 mt-px shrink-0" aria-hidden />
              <span>{t('slicerSource.anotherVersion', { version: facts.version, checked: anotherVersion })}</span>
            </p>
          )}
          {!unusable && <p>{t('slicerSource.noProgress')}</p>}
          {health.data?.source === 'installed' && <SidecarIdentity health={health.data} />}
        </div>
      ) : (
        <div className="space-y-2">
          <input
            type="text"
            aria-label={t(slicer.label)}
            disabled={!canEdit}
            value={localSettings[slicer.address] ?? ''}
            onChange={(e) => updateSetting(slicer.address, e.target.value)}
            placeholder={slicer.placeholder}
            className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
          />
          <p className="text-xs text-bambu-gray">{t(slicer.fallback)}</p>
          {health.data?.source === 'sidecar' && (
            <>
              <SidecarIdentity health={health.data} />
              <SlicerOutdatedNote kind={kind} />
            </>
          )}
          {mine?.source === 'sidecar' && mine.installed.state === 'available' && health.data?.healthy === false && (
            <p role="status" className="text-xs text-white">{t('slicerSource.offer', facts)}</p>
          )}
        </div>
      )}
    </section>
  );
}

function InstalledState({ state, version, downloaded }: {
  state: InstalledSlicer['state'] | undefined;
  version: string;
  downloaded: number | null;
}) {
  const { t } = useTranslation();
  const passing = state === undefined || isPassing(state);
  const Icon = passing ? Loader2 : state === 'ready' ? CheckCircle2 : XCircle;
  const tone = passing ? 'text-bambu-gray' : state === 'ready' ? 'text-emerald-400' : 'text-red-700 dark:text-red-400';
  return (
    <span role="status" className={`inline-flex items-center gap-1.5 text-xs ${tone}`}>
      <Icon className={`w-3.5 h-3.5 ${passing ? 'animate-spin' : ''}`} aria-hidden />
      {state === undefined
        ? t('slicerHealth.statusChecking')
        : state === 'ready'
          ? t('slicerHealth.cardReady', { version })
          : state === 'presets_downloading' && downloaded
            ? t('slicerSource.downloaded', { size: formatFileSize(downloaded) })
            : t(`slicerSource.states.${state}`)}
    </span>
  );
}
