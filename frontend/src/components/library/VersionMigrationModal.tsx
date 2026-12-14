import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { api, ApiError } from '../../api/client';
import type { MigrationDecision, MigrationJob, MigrationPreview } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { formatDuration } from '../../utils/date';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { Select } from '../Select';

/** The refusals the wizard explains in its own words (never the server's prose, which is branched on by code only). */
const REFUSALS = ['version_preview_changed', 'version_folder_linked', 'version_migration_too_large'] as const;
type Refusal = (typeof REFUSALS)[number];

const jobKey = (job: MigrationJob) => `${job.table}:${job.id}`;

/**
 * Move a library file's waiting work to its new version in one step (spec library-file-new-version r3, §3–§4).
 *
 * The preview is the server's: the plates of the new bytes, the order lines (what each still needs, what is added
 * or removed), the jobs that move one to one, the ones that wait for the operator's decision (default «keep»), the
 * ones left alone and why, the printers that will wait. «Apply» sends the revision the operator saw; a queue that
 * changed since answers 409 and the wizard shows the new preview with an explanation. Option II moves the work to
 * another file instead. Closes only by its buttons or Esc (``Modal``).
 */
export function VersionMigrationModal({
  fileId,
  fileName,
  onClose,
  initialReplacementId = null,
  focusReplacement = false,
}: {
  fileId: number;
  fileName: string;
  onClose: () => void;
  initialReplacementId?: number | null;
  /** Opened as «Move jobs to another file»: the file ID box takes the focus. */
  focusReplacement?: boolean;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  // «Move jobs to another file» opens with the file ID box focused. In an
  // effect of this component, after the Modal shell has focused its panel;
  // `autoFocus` lost that race and also became the place focus returns to.
  const replacementRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (focusReplacement) replacementRef.current?.focus();
  }, [focusReplacement]);
  const queryClient = useQueryClient();
  const [decide, setDecide] = useState<Record<string, MigrationDecision>>({});
  const [replacementInput, setReplacementInput] = useState(initialReplacementId ? String(initialReplacementId) : '');
  const [replacementId, setReplacementId] = useState<number | null>(initialReplacementId);
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [applying, setApplying] = useState(false);

  const preview = useQuery({
    queryKey: ['version-migration', fileId, replacementId, decide],
    queryFn: () => api.previewVersionMigration(fileId, { replacement_file_id: replacementId, decide }),
    placeholderData: (previous) => previous,
    retry: false,
  });
  const data: MigrationPreview | undefined = preview.data;
  const previewRefusal = preview.error instanceof ApiError ? (preview.error.code as Refusal | undefined) : undefined;
  // A refusal the wizard has no words of its own for (a mistyped file ID, a lost file) is still said, never swallowed.
  const previewFailure =
    preview.error && !(previewRefusal && (REFUSALS as readonly string[]).includes(previewRefusal))
      ? preview.error.message
      : null;

  const decisionOf = (job: MigrationJob): MigrationDecision => decide[jobKey(job)] ?? job.options[0] ?? 'keep';

  const apply = async () => {
    if (!data) return;
    setApplying(true);
    setRefusal(null);
    const decisions: Record<string, MigrationDecision> = {};
    for (const job of data.jobs) if (job.action === 'decide') decisions[jobKey(job)] = decisionOf(job);
    try {
      const result = await api.applyVersionMigration(fileId, {
        revision: data.revision,
        decide: decisions,
        replacement_file_id: replacementId,
      });
      showToast(t('versionMigration.done', { ...result }), 'success');
      for (const key of [['library-file'], ['library-files'], ['queue'], ['auto-queue'], ['products'], ['projects']]) {
        void queryClient.invalidateQueries({ queryKey: key });
      }
      onClose();
    } catch (err) {
      const code = err instanceof ApiError ? err.code : undefined;
      if (code && (REFUSALS as readonly string[]).includes(code)) {
        setRefusal(code as Refusal);
        if (code === 'version_preview_changed') void preview.refetch();
      } else {
        showToast(err instanceof Error ? err.message : t('versionMigration.failed'), 'error');
      }
    } finally {
      setApplying(false);
    }
  };

  const jobs = data?.jobs ?? [];
  const moving = jobs.filter((job) => job.action === 'move');
  const deciding = jobs.filter((job) => job.action === 'decide');
  const untouched = jobs.filter((job) => job.action === 'untouched');
  const removed = jobs.filter((job) => job.action === 'remove');
  const shownRefusal = refusal ?? previewRefusal ?? null;

  return (
    <Modal
      onClose={onClose}
      closeDisabled={applying}
      title={t('versionMigration.title', { name: fileName })}
      size="lg"
      alert={
        shownRefusal ? (
          <p className="px-4 py-2 text-sm text-amber-800 dark:text-amber-300 bg-amber-50 dark:bg-amber-500/10">
            {t(`versionMigration.refusal.${shownRefusal}`)}
          </p>
        ) : undefined
      }
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose} disabled={applying}>
            {t('common.cancel')}
          </Button>
          <Button onClick={apply} disabled={!data || applying || preview.isFetching}>
            {applying && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
            {t('versionMigration.apply')}
          </Button>
        </div>
      }
    >
      <div className="p-4 space-y-4 text-sm">
        <div className="flex items-end gap-2 flex-wrap">
          <div>
            <label htmlFor="version-migration-replacement" className="block text-xs text-bambu-gray">
              {t('versionMigration.replacement')}
            </label>
            <input
              id="version-migration-replacement"
              inputMode="numeric"
              ref={replacementRef}
              value={replacementInput}
              onChange={(e) => setReplacementInput(e.target.value.replace(/\D/g, ''))}
              className="bg-bambu-dark border border-bambu-dark-tertiary rounded px-2 py-1 text-white w-32"
            />
          </div>
          <Button
            variant="secondary"
            onClick={() => {
              setRefusal(null);
              setReplacementId(replacementInput ? Number(replacementInput) : null);
            }}
          >
            {t('versionMigration.show')}
          </Button>
        </div>

        {!data && preview.isLoading && <Loader2 className="w-5 h-5 animate-spin text-bambu-gray" />}
        {previewFailure && (
          <p role="alert" className="text-amber-700 dark:text-amber-400">
            {t('versionMigration.previewFailed', { message: previewFailure })}
          </p>
        )}

        {data && (
          <>
            <Section title={t('versionMigration.plates')}>
              {data.plates.map((plate) => (
                <li key={plate.index}>
                  {t('fileManager.version.pairing.plate', { n: plate.index || 1 })}
                  {' – '}
                  {[
                    plate.grams !== null ? t('fileManager.version.pairing.grams', { grams: Math.round(plate.grams * 10) / 10 }) : null,
                    plate.time_seconds !== null ? formatDuration(plate.time_seconds, t) : null,
                    plate.model,
                    plate.sliced ? t('fileManager.version.pairing.sliced') : t('fileManager.version.pairing.unsliced'),
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </li>
              ))}
            </Section>

            {data.lines.length > 0 && (
              <Section title={t('versionMigration.lines')}>
                {data.lines.map((line) => (
                  <li key={line.line_id}>
                    {t('versionMigration.line', {
                      id: line.line_id,
                      need: line.need,
                      add: line.add.reduce((sum, add) => sum + add.quantity, 0),
                      remove: line.remove.length,
                    })}
                  </li>
                ))}
              </Section>
            )}

            {moving.length > 0 && (
              <Section title={t('versionMigration.moving', { count: moving.length })}>
                {moving.map((job) => (
                  <li key={jobKey(job)}>
                    {jobName(t, job)} · {t('versionMigration.platePair', { old: job.old_plate || 1, new: job.new_plate || 1 })}
                    <JobChanges job={job} />
                  </li>
                ))}
              </Section>
            )}

            {deciding.length > 0 && (
              <Section title={t('versionMigration.deciding', { count: deciding.length })}>
                {deciding.map((job) => (
                  <li key={jobKey(job)} className="flex items-center justify-between gap-2 flex-wrap">
                    <span>
                      <label htmlFor={`decide-${jobKey(job)}`}>{jobName(t, job)}</label>
                      <span className="block text-xs text-bambu-gray">{t(`versionMigration.reason.${job.reason ?? 'unknown'}`)}</span>
                      <JobChanges job={job} />
                    </span>
                    <Select
                      size="sm"
                      id={`decide-${jobKey(job)}`}
                      value={decisionOf(job)}
                      onChange={(e) => setDecide((prev) => ({ ...prev, [jobKey(job)]: e.target.value as MigrationDecision }))}
                    >
                      {job.options.map((option) => (
                        <option key={option} value={option}>
                          {t(`versionMigration.decision.${option}`)}
                        </option>
                      ))}
                    </Select>
                  </li>
                ))}
              </Section>
            )}

            {removed.length > 0 && (
              <Section title={t('versionMigration.removed', { count: removed.length })}>
                {removed.map((job) => (
                  <li key={jobKey(job)}>
                    {jobName(t, job)} · {t('versionMigration.reason.line_covered')}
                  </li>
                ))}
              </Section>
            )}

            {untouched.length > 0 && (
              <Section title={t('versionMigration.untouched', { count: untouched.length })}>
                {untouched.map((job) => (
                  <li key={jobKey(job)}>
                    {jobName(t, job)} · {t(`versionMigration.reason.${job.reason ?? 'unknown'}`)}
                  </li>
                ))}
              </Section>
            )}

            {data.hidden_jobs > 0 && (
              <p className="text-xs text-bambu-gray">{t('versionMigration.hiddenJobs', { count: data.hidden_jobs })}</p>
            )}

            {data.held_printers.length > 0 && (
              <p className="text-xs text-bambu-gray">
                {t('versionMigration.heldPrinters', { count: data.held_printers.length, ids: data.held_printers.join(', ') })}
              </p>
            )}

            {jobs.length === 0 && <p className="text-bambu-gray">{t('versionMigration.nothing')}</p>}
          </>
        )}
      </div>
    </Modal>
  );
}

function jobName(t: (key: string, options?: Record<string, unknown>) => string, job: MigrationJob): string {
  return job.table === 'print_queue'
    ? t('versionMigration.printerJob', { id: job.id })
    : t('versionMigration.autoJob', { id: job.id });
}

/** «Was → becomes» for one job: its parts against its own snapshot (changed ones only), whether that output could be
 * checked, and what the new plate prints (spec §4.1). */
function JobChanges({ job }: { job: MigrationJob }) {
  const { t } = useTranslation();
  const changed = job.parts.filter((part) => part.kind !== 'same');
  const seconds = job.recomputed.print_time_seconds;
  const slots = job.recomputed.filament_slots as Record<string, string> | undefined;
  const prints = [
    typeof seconds === 'number' ? formatDuration(seconds, t) : null,
    slots && Object.keys(slots).length > 0 ? Object.values(slots).join(', ') : null,
  ].filter(Boolean);
  if (changed.length === 0 && job.checked && prints.length === 0) return null;
  return (
    <span className="block text-xs text-bambu-gray space-y-0.5">
      {!job.checked && (
        <span className="inline-block mr-2 px-1.5 rounded bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-300">
          {t('versionMigration.notChecked')}
        </span>
      )}
      {changed.map((part) => (
        <span key={part.key} className="block text-amber-700 dark:text-amber-400">
          {t('versionMigration.partChange', {
            name: part.name,
            change:
              part.kind === 'count_changed'
                ? `${part.old} → ${part.new}`
                : t(`fileManager.version.pairing.part.${part.kind}`),
          })}
        </span>
      ))}
      {prints.length > 0 && <span className="block">{t('versionMigration.prints', { what: prints.join(' · ') })}</span>}
    </span>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-1">
      <h3 className="text-white font-medium">{title}</h3>
      <ul className="space-y-1 text-bambu-gray">{children}</ul>
    </section>
  );
}
