import { useEffect, useId } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  Stethoscope,
  CheckCircle2,
  XCircle,
  AlertTriangle,
  MinusCircle,
  Loader2,
  Download,
  ExternalLink,
} from 'lucide-react';
import {
  api,
  multiVirtualPrinterApi,
  type VPDiagnosticCheck,
  type VPDiagnosticStatus,
  type VPDiagnosticResult,
} from '../api/client';
import { downloadTextFile } from '../utils/clipboard';
import { formatDateTime, type DateFormat, type TimeFormat } from '../utils/date';
import { Modal } from './Modal';
import { useToast } from '../contexts/ToastContext';

function StatusIcon({ status }: { status: VPDiagnosticStatus }) {
  if (status === 'pass') return <CheckCircle2 className="w-5 h-5 text-bambu-green flex-shrink-0" />;
  if (status === 'fail') return <XCircle className="w-5 h-5 text-red-600 dark:text-red-400 flex-shrink-0" />;
  if (status === 'warn') return <AlertTriangle className="w-5 h-5 text-amber-600 dark:text-amber-400 flex-shrink-0" />;
  return <MinusCircle className="w-5 h-5 text-bambu-gray flex-shrink-0" />;
}

/** For a slicer that does not have the CA yet, or whose trust nobody has seen (upstream #4030). */
function CaCertificateActions() {
  const { t, i18n } = useTranslation();
  const { showToast } = useToast();
  const download = useMutation({
    mutationFn: multiVirtualPrinterApi.getCaCertificate,
    onSuccess: (cert) => downloadTextFile(cert.pem, 'bamdude-virtual-printer-ca.crt', 'application/x-pem-file'),
    onError: (error: Error) => showToast(error.message, 'error'),
  });
  const locale = i18n.resolvedLanguage?.startsWith('uk') ? 'uk/' : '';
  return (
    <div className="flex flex-wrap items-center gap-3 mt-2 text-xs">
      <button
        type="button"
        onClick={() => download.mutate()}
        disabled={download.isPending}
        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-bambu-dark-secondary border border-bambu-dark-tertiary text-white hover:border-bambu-gray disabled:opacity-50 transition-colors"
      >
        {download.isPending ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />}
        {t('vpDiagnostic.downloadCa')}
      </button>
      <a
        href={`https://docs.bamdude.top/${locale}features/virtual-printer/#install-script`}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex items-center gap-1 text-bambu-green hover:underline"
      >
        {t('vpDiagnostic.installGuide')}
        <ExternalLink className="w-3 h-3" />
      </a>
    </div>
  );
}

/**
 * Setup-check modal for a single virtual printer. Opens straight into the
 * check (run on mount); "Run again" re-runs it. Each row's title and fix
 * text are localized via `vpDiagnostic.check.<id>.*`.
 */
export function VirtualPrinterDiagnosticModal({
  vpId,
  vpName,
  onClose,
}: {
  vpId: number;
  vpName: string;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const headingId = useId();

  const diagnose = useMutation({
    mutationFn: (): Promise<VPDiagnosticResult> => multiVirtualPrinterApi.diagnose(vpId),
  });

  useEffect(() => {
    diagnose.mutate();
    // Run once on mount — re-running is the explicit "Run again" button.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const result = diagnose.data;

  const { data: preferences } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
    staleTime: 60_000,
  });

  const overallClass =
    result?.overall === 'ok'
      ? 'bg-bambu-green/10 border-bambu-green/30 text-bambu-green'
      : result?.overall === 'warnings'
        ? 'bg-amber-50 dark:bg-amber-500/10 border-amber-300 dark:border-amber-500/30 text-amber-700 dark:text-amber-300'
        : 'bg-red-50 dark:bg-red-500/10 border-red-300 dark:border-red-500/30 text-red-700 dark:text-red-300';

  const renderCheck = (check: VPDiagnosticCheck) => {
    const at = typeof check.params.at === 'string' && formatDateTime(
      check.params.at,
      (preferences?.time_format ?? 'system') as TimeFormat,
      (preferences?.date_format ?? 'system') as DateFormat,
    );
    const detail = t(`vpDiagnostic.check.${check.id}.${check.status}`, {
      ...check.params,
      ...(at ? { at } : {}),
      defaultValue: '',
    });
    return (
      <li
        key={check.id}
        className={`flex items-start gap-3 bg-bambu-dark rounded-lg px-4 py-2.5 ${
          check.status === 'skip' && check.id !== 'slicer_trust' ? 'opacity-60' : ''
        }`}
      >
        <div className="mt-0.5">
          <StatusIcon status={check.status} />
        </div>
        <div className="flex-1 min-w-0">
          <div className="text-sm text-white">
            {t(`vpDiagnostic.check.${check.id}.title`, check.params)}
          </div>
          {detail && <div className="text-xs text-bambu-gray mt-0.5">{detail}</div>}
          {check.id === 'slicer_trust' && check.status !== 'pass' && <CaCertificateActions />}
        </div>
      </li>
    );
  };

  return (
    <Modal
      onClose={onClose}
      labelledBy={headingId}
      size="lg"
      bodyClassName="flex flex-col"
      header={
        <>
          <Stethoscope className="w-5 h-5 text-bambu-green flex-shrink-0" />
          <h2 id={headingId} className="text-lg font-semibold text-white truncate">
            {t('vpDiagnostic.title', { name: vpName })}
          </h2>
        </>
      }
    >
      <div className="p-4 space-y-4 overflow-y-auto">
        {diagnose.isPending && (
          <div className="flex items-center gap-2 text-bambu-gray">
            <Loader2 className="w-4 h-4 animate-spin" />
            <span>{t('vpDiagnostic.running')}</span>
          </div>
        )}

        {diagnose.isError && (
          <div className="rounded-lg bg-red-50 dark:bg-red-500/10 border border-red-300 dark:border-red-500/30 px-4 py-3 text-sm text-red-700 dark:text-red-300">
            {t('vpDiagnostic.runFailed', { error: (diagnose.error as Error).message })}
          </div>
        )}

        {result && (
          <div className="space-y-4">
            <ol className="space-y-2">{result.checks.map(renderCheck)}</ol>
            <div className={`rounded-lg border px-4 py-3 text-sm ${overallClass}`}>
              {t(`vpDiagnostic.overall.${result.overall}`)}
            </div>
          </div>
        )}
      </div>

      <div className="px-4 py-4 border-t border-bambu-dark-tertiary flex justify-end gap-2">
        <button
          onClick={() => diagnose.mutate()}
          disabled={diagnose.isPending}
          className="px-4 py-2 bg-bambu-dark hover:bg-bambu-dark-tertiary disabled:opacity-50 text-white text-sm rounded-lg transition-colors"
        >
          {t('vpDiagnostic.retry')}
        </button>
        <button
          onClick={onClose}
          className="px-4 py-2 bg-bambu-green hover:bg-bambu-green/90 text-white text-sm rounded-lg transition-colors"
        >
          {t('common.close')}
        </button>
      </div>
    </Modal>
  );
}
