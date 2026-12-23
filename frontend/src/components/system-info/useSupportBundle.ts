import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { supportApi } from '../../api/client';
import { isTerminal, useDownloadJob, type DownloadJobApi } from '../downloads/useDownloadJob';

/**
 * The support bundle, held by the page and not by its tab. It is built by a download job on the server: a
 * day of DEBUG log can take minutes to pack, longer than a reverse proxy keeps one request open. The page
 * follows the job and saves the ready ZIP through the browser's own download, whichever tab is open by then;
 * the file never passes through JavaScript.
 */
export function useSupportBundle(allowed: boolean) {
  const { t } = useTranslation();
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  // Printers whose MQTT recording the operator ticked. Empty by default: those files are the only raw
  // thing this ZIP can carry.
  const [recordings, setRecordings] = useState<number[]>([]);

  const jobApi = useMemo<DownloadJobApi>(
    () => ({
      get: supportApi.getSupportBundleJob,
      cancel: supportApi.cancelSupportBundleJob,
      mint: supportApi.mintSupportBundleUrl,
    }),
    [],
  );
  const download = useDownloadJob(jobApi);
  const { job, lost, adopt } = download;

  // A bundle started before the page was left is found again — shown, never saved by itself.
  useEffect(() => {
    if (!allowed) return;
    let ignore = false;
    supportApi
      .listSupportBundleJobs()
      .then(({ jobs }) => {
        if (ignore) return;
        const current = [...jobs]
          .reverse()
          .find((found) => ['queued', 'preparing', 'cancelling', 'ready'].includes(found.phase));
        if (current) adopt(current);
      })
      .catch(() => {
        // Nothing to pick up.
      });
    return () => {
      ignore = true;
    };
  }, [adopt, allowed]);

  const start = async () => {
    setError(null);
    setStarting(true);
    try {
      adopt(await supportApi.createSupportBundleJob(recordings), { autoSave: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : t('support.bundleStartFailed'));
    } finally {
      setStarting(false);
    }
  };

  const dismiss = () => {
    if (job && job.phase === 'ready' && !lost) {
      void supportApi.cancelSupportBundleJob(job.job_id).catch(() => {});
    }
    adopt(null);
  };

  /** The failure was read: a refused start and a bundle that came to nothing go together, one still being built or ready stays. */
  const acknowledge = () => {
    setError(null);
    if (!error || lost || (isTerminal(job) && job?.phase !== 'ready')) dismiss();
  };

  const building = starting || (job !== null && !lost && !isTerminal(job));
  return { ...download, building, error, start, dismiss, acknowledge, recordings, setRecordings };
}

export type SupportBundle = ReturnType<typeof useSupportBundle>;
