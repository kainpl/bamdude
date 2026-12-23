import { useTranslation } from 'react-i18next';
import { CheckCircle2, Loader2, XCircle } from 'lucide-react';
import { useSlicerHealth, type SlicerKind } from '../hooks/useSlicerHealth';

const SLICER_LABELS: Record<SlicerKind, string> = {
  orcaslicer: 'OrcaSlicer',
  bambu_studio: 'BambuStudio',
};

interface CommonProps {
  slicer: SlicerKind;
  // Optional auto-refresh cadence. Default = no polling beyond React
  // Query's standard refetch-on-mount/focus.
  pollMs?: number;
}

interface DotProps extends CommonProps {
  variant: 'dot';
}

interface InlineProps extends CommonProps {
  variant: 'inline';
  // When true, render the slicer name even on offline/unknown state.
  // SettingsPage uses this so the user always sees which slicer the dot
  // refers to — SliceModal can omit it because the surrounding context
  // already names the slicer.
  showLabel?: boolean;
}

export type SlicerHealthIndicatorProps = DotProps | InlineProps;

export function SlicerHealthIndicator(props: SlicerHealthIndicatorProps) {
  const { t } = useTranslation();
  const { data, isLoading, isError } = useSlicerHealth(props.slicer, props.pollMs);
  const label = SLICER_LABELS[props.slicer];
  const healthy = data?.healthy === true;
  const version = data?.version ?? null;
  // Backend returns `error` on unreachable; isError on the query itself
  // means the /health endpoint call itself blew up (auth / network).
  const error = data?.error ?? (isError ? 'request_failed' : null);

  const tooltip = isLoading
    ? t('slicerHealth.checking', { label, defaultValue: 'Checking {{label}}…' })
    : healthy
      ? t('slicerHealth.ready', {
          label,
          version: version ?? '?',
          defaultValue: '{{label}} ready (v{{version}})',
        })
      : t('slicerHealth.unreachable', {
          label,
          error: error ?? '?',
          defaultValue: '{{label}} unreachable: {{error}}',
        });

  if (props.variant === 'dot') {
    return (
      <span
        className="inline-flex items-center"
        data-hint={tooltip}
        aria-label={tooltip}
      >
        {isLoading ? (
          <Loader2 className="w-3 h-3 animate-spin text-bambu-gray" />
        ) : (
          <span
            className={`w-2.5 h-2.5 rounded-full ${
              healthy ? 'bg-emerald-500' : 'bg-red-500'
            }`}
            aria-hidden
          />
        )}
      </span>
    );
  }

  // variant === 'inline'
  const Icon = isLoading ? Loader2 : healthy ? CheckCircle2 : XCircle;
  const tone = isLoading
    ? 'text-bambu-gray'
    : healthy
      ? 'text-emerald-400'
      : 'text-red-700 dark:text-red-400';
  return (
    <span className={`inline-flex items-center gap-1.5 text-xs ${tone}`} data-hint={tooltip}>
      <Icon className={`w-3.5 h-3.5 ${isLoading ? 'animate-spin' : ''}`} />
      {props.showLabel ? (
        <span className="text-white">{label}</span>
      ) : null}
      <span>
        {isLoading
          ? t('slicerHealth.statusChecking', 'checking…')
          : healthy
            ? t('slicerHealth.statusReady', {
                version: version ?? '?',
                defaultValue: 'ready · v{{version}}',
              })
            : t('slicerHealth.statusOffline', 'offline')}
      </span>
    </span>
  );
}
