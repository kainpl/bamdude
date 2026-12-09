/**
 * One downtime record: its times (a person's correction beside what the
 * triggers saw), its cause, its description, «Close» and «Not downtime», the
 * events that opened and joined it, the maintenance tasks done in it, the
 * parts used and the photos.
 *
 * Every write answers with the record as it now is; the page shows that answer
 * and refreshes the journal and the menu's badge behind it.
 */
import { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ArrowLeft, Ban, CheckSquare, RotateCcw, Tag, Timer, Trash2 } from 'lucide-react';
import { api, type DowntimeRecordDetail, type DowntimeRecordUpdate } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import {
  formatDateTime,
  formatDuration,
  parseUTCDate,
  toDateTimeLocalValue,
  type DateFormat,
  type TimeFormat,
} from '../utils/date';
import { Card, CardContent } from '../components/Card';
import { Button } from '../components/Button';
import { ConfirmModal } from '../components/ConfirmModal';
import { ImagePreviewModal } from '../components/ImagePreviewModal';
import { LoadingBlock } from '../components/LoadingBlock';
import { CausePicker } from '../components/downtime/CausePicker';
import { DOWNTIME_FIELD } from '../components/downtime/causes';
import { RecordEvents } from '../components/downtime/RecordEvents';
import { RecordTasks } from '../components/downtime/RecordTasks';
import { RecordPhotos } from '../components/downtime/RecordPhotos';

const QUICK_TEXTS = ['scheduled', 'nozzleClog', 'hotendSwap', 'belt', 'bedCleaning', 'amsJam', 'firmware', 'investigation'] as const;

function localValue(iso: string | null): string {
  const date = parseUTCDate(iso);
  return date ? toDateTimeLocalValue(date) : '';
}

/** The auto value differs from the record's own by a minute or more. */
function moved(own: string | null, auto: string | null): boolean {
  const a = parseUTCDate(own);
  const b = parseUTCDate(auto);
  return a !== null && b !== null && Math.abs(a.getTime() - b.getTime()) >= 60_000;
}

interface CardProps {
  record: DowntimeRecordDetail;
  canEdit: boolean;
  timeFormat: TimeFormat;
  dateFormat: DateFormat;
  onChanged: (record: DowntimeRecordDetail) => void;
}

function TimesCard({ record, canEdit, timeFormat, dateFormat, onChanged }: CardProps) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const initialStart = localValue(record.started_at);
  const initialEnd = localValue(record.ended_at);
  const [start, setStart] = useState(initialStart);
  const [end, setEnd] = useState(initialEnd);
  const [error, setError] = useState<string | null>(null);
  const isOpen = record.ended_at === null;

  const save = useMutation({
    mutationFn: (data: DowntimeRecordUpdate) => api.updateDowntimeRecord(record.id, data),
    onSuccess: (next) => {
      onChanged(next);
      showToast(t('downtime.record.timesSaved'), 'success');
    },
    onError: (e: Error) => setError(e.message),
  });
  const close = useMutation({
    mutationFn: () => api.closeDowntimeRecord(record.id),
    onSuccess: (next) => {
      onChanged(next);
      showToast(t('downtime.record.closed'), 'success');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  const changes: DowntimeRecordUpdate = {};
  if (start && start !== initialStart) changes.started_at = new Date(start).toISOString();
  if (!isOpen && end && end !== initialEnd) changes.ended_at = new Date(end).toISOString();
  const changed = Object.keys(changes).length > 0;

  const submit = () => {
    const effectiveEnd = isOpen ? null : end || initialEnd;
    if (effectiveEnd && new Date(effectiveEnd) < new Date(start)) {
      setError(t('downtime.record.endBeforeStart'));
      return;
    }
    setError(null);
    save.mutate(changes);
  };

  return (
    <Card>
      <CardContent className="space-y-4">
        <h2 className="text-lg font-semibold text-white">{t('downtime.record.times')}</h2>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <label htmlFor="downtime-record-start" className="block text-sm text-bambu-gray">{t('downtime.record.start')}</label>
            <input
              id="downtime-record-start"
              type="datetime-local"
              value={start}
              disabled={!canEdit}
              onChange={(e) => setStart(e.target.value)}
              className={DOWNTIME_FIELD}
            />
            {moved(record.started_at, record.auto_started_at) && (
              <p data-testid="downtime-auto-start" className="text-xs text-bambu-gray">
                {t('downtime.record.autoStart', { time: formatDateTime(record.auto_started_at, timeFormat, dateFormat) })}
              </p>
            )}
          </div>
          {!isOpen && (
            <div className="space-y-1">
              <label htmlFor="downtime-record-end" className="block text-sm text-bambu-gray">{t('downtime.record.end')}</label>
              <input
                id="downtime-record-end"
                type="datetime-local"
                value={end}
                disabled={!canEdit}
                onChange={(e) => setEnd(e.target.value)}
                className={DOWNTIME_FIELD}
              />
              {moved(record.ended_at, record.auto_ended_at) && (
                <p data-testid="downtime-auto-end" className="text-xs text-bambu-gray">
                  {t('downtime.record.autoEnd', { time: formatDateTime(record.auto_ended_at, timeFormat, dateFormat) })}
                </p>
              )}
            </div>
          )}
        </div>
        {error && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{error}</p>}
        {canEdit && (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" onClick={submit} disabled={!changed || save.isPending}>
              {t('downtime.record.saveTimes')}
            </Button>
            {isOpen && (
              <Button size="sm" onClick={() => close.mutate()} disabled={close.isPending}>
                <CheckSquare className="w-4 h-4" />
                {t('downtime.record.close')}
              </Button>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function DescriptionCard({ record, canEdit, onChanged }: CardProps) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const [draft, setDraft] = useState(record.description ?? '');
  const save = useMutation({
    mutationFn: () => api.updateDowntimeRecord(record.id, { description: draft.trim() || null }),
    onSuccess: (next) => {
      onChanged(next);
      showToast(t('downtime.record.descriptionSaved'), 'success');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });
  const add = (text: string) => setDraft((current) => (current.trim() ? `${current.trimEnd()}\n${text}` : text));
  const changed = (draft.trim() || null) !== (record.description ?? null);

  return (
    <Card>
      <CardContent className="space-y-3">
        <label htmlFor="downtime-record-description" className="block text-lg font-semibold text-white">
          {t('downtime.record.description')}
        </label>
        <textarea
          id="downtime-record-description"
          rows={4}
          maxLength={4000}
          value={draft}
          disabled={!canEdit}
          placeholder={t('downtime.record.descriptionPlaceholder')}
          onChange={(e) => setDraft(e.target.value)}
          className={DOWNTIME_FIELD}
        />
        {canEdit && (
          <>
            <div className="flex flex-wrap gap-1.5" aria-label={t('downtime.record.quickTextHint')} role="group">
              {QUICK_TEXTS.map((key) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => add(t(`downtime.quickText.${key}`))}
                  data-hint={t('downtime.record.quickTextHint')}
                  className="rounded-full border border-bambu-dark-tertiary px-2.5 py-1 text-xs text-bambu-gray transition-colors hover:border-bambu-green/60 hover:text-white"
                >
                  {t(`downtime.quickText.${key}`)}
                </button>
              ))}
            </div>
            <Button size="sm" variant="secondary" onClick={() => save.mutate()} disabled={!changed || save.isPending}>
              {t('downtime.record.saveDescription')}
            </Button>
          </>
        )}
      </CardContent>
    </Card>
  );
}

export function DowntimeRecordPage() {
  const { t } = useTranslation();
  const { recordId } = useParams();
  const id = Number(recordId);
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const navigate = useNavigate();
  const canEdit = hasPermission('maintenance:update');
  const canDelete = hasPermission('maintenance:delete');
  const [picking, setPicking] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [dismissing, setDismissing] = useState(false);
  const [excludeHms, setExcludeHms] = useState(false);
  const [viewing, setViewing] = useState<number | null>(null);

  const key = ['downtime', 'record', id];
  const { data: record, isLoading, isError } = useQuery({
    queryKey: key,
    queryFn: () => api.getDowntimeRecord(id),
    enabled: Number.isInteger(id) && id > 0,
  });
  const { data: settings } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences });
  const timeFormat = settings?.time_format || 'system';
  const dateFormat = settings?.date_format || 'system';

  const show = (next: DowntimeRecordDetail) => {
    queryClient.setQueryData(key, next);
    void queryClient.invalidateQueries({ queryKey: ['downtime', 'records'] });
    void queryClient.invalidateQueries({ queryKey: ['downtime', 'summary'] });
  };
  const refetch = () => void queryClient.invalidateQueries({ queryKey: key });

  const cause = useMutation({
    mutationFn: (causeId: number) => api.updateDowntimeRecord(id, { cause_id: causeId }),
    onSuccess: (next) => {
      setPicking(false);
      show(next);
      showToast(t('downtime.picker.saved'), 'success');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });
  const dismiss = useMutation({
    mutationFn: ({ value, exclude }: { value: boolean; exclude: boolean }) => api.markNotDowntime(id, value, exclude),
    onSuccess: (result, { value }) => {
      setDismissing(false);
      setExcludeHms(false);
      show(result.record);
      showToast(value ? t('downtime.record.dismissed') : t('downtime.record.restored'), 'success');
      if (result.excluded_pattern) showToast(t('downtime.record.excluded', { pattern: result.excluded_pattern }), 'info');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  const remove = useMutation({
    mutationFn: () => api.deleteDowntimeRecord(id),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: key });
      void queryClient.invalidateQueries({ queryKey: ['downtime'] });
      showToast(t('downtime.record.deleted'), 'success');
      navigate('/maintenance/downtime');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  if (isLoading) return <LoadingBlock label={t('common.loading')} />;
  if (isError || !record) {
    return (
      <div className="p-4 space-y-4">
        <Link to="/maintenance/downtime" className="inline-flex items-center gap-1 text-sm text-bambu-gray hover:text-white">
          <ArrowLeft className="w-4 h-4" />
          {t('downtime.record.back')}
        </Link>
        <p className="text-bambu-gray">{t('downtime.record.loadFailed')}</p>
      </div>
    );
  }

  const hmsCode = record.events.find((event) => event.kind === 'hms' && event.hms_code)?.hms_code ?? null;
  const duration =
    record.duration_seconds != null
      ? formatDuration(record.duration_seconds, t)
      : formatDuration(Math.max(0, (Date.now() - (parseUTCDate(record.started_at)?.getTime() ?? Date.now())) / 1000), t);
  const stateLabel = record.not_downtime
    ? t('downtime.record.stateDismissed')
    : record.ended_at === null
      ? t('downtime.record.stateOpen')
      : t('downtime.record.stateClosed');
  const photoIndex = viewing === null ? -1 : record.photos.findIndex((photo) => photo.id === viewing);
  const viewed = photoIndex >= 0 ? record.photos[photoIndex] : null;

  return (
    <div className="p-4 space-y-4">
      <Link to="/maintenance/downtime" className="inline-flex items-center gap-1 text-sm text-bambu-gray hover:text-white">
        <ArrowLeft className="w-4 h-4" />
        {t('downtime.record.back')}
      </Link>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <h1 className="flex flex-wrap items-center gap-3 text-2xl font-bold text-white">
            <Timer className="w-6 h-6 text-bambu-green" />
            {t('downtime.record.title', { printer: record.printer_name })}
            <span
              className={`rounded px-2 py-0.5 text-xs font-medium ${
                record.ended_at === null && !record.not_downtime
                  ? 'bg-amber-500/20 text-amber-700 dark:text-amber-400'
                  : 'bg-bambu-dark-tertiary text-bambu-gray'
              }`}
            >
              {stateLabel}
            </span>
          </h1>
          <p className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-bambu-gray">
            {record.printer_model && <span>{record.printer_model}</span>}
            <span>
              {t('downtime.record.duration')}: {duration}
            </span>
            {record.hours_at_start != null && (
              <span>
                {t('downtime.record.printHours')}: {record.hours_at_start.toFixed(1)}
              </span>
            )}
            {record.opened_by === 'system' && (
              <span>
                {t('downtime.record.openedBy')}: {t('downtime.record.openedBySystem')}
              </span>
            )}
            {record.handled_by_name && (
              <span>
                {t('downtime.record.handledBy')}: {record.handled_by_name}
              </span>
            )}
          </p>
        </div>
        {(canEdit || canDelete) && (
          <div className="flex flex-wrap gap-2">
            {!canEdit ? null : record.not_downtime ? (
              <Button variant="secondary" size="sm" onClick={() => dismiss.mutate({ value: false, exclude: false })} disabled={dismiss.isPending}>
                <RotateCcw className="w-4 h-4" />
                {t('downtime.record.restore')}
              </Button>
            ) : (
              <Button variant="secondary" size="sm" onClick={() => setDismissing(true)}>
                <Ban className="w-4 h-4" />
                {t('downtime.record.notDowntime')}
              </Button>
            )}
            {canDelete && (
              <Button variant="danger" size="sm" onClick={() => setDeleting(true)}>
                <Trash2 className="w-4 h-4" />
                {t('downtime.record.delete')}
              </Button>
            )}
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2 items-start">
        <div className="space-y-4">
          <TimesCard
            key={`${record.started_at}|${record.ended_at}`}
            record={record}
            canEdit={canEdit}
            timeFormat={timeFormat}
            dateFormat={dateFormat}
            onChanged={show}
          />
          <Card>
            <CardContent className="space-y-3">
              <h2 className="text-lg font-semibold text-white">{t('downtime.record.cause')}</h2>
              <div className="flex flex-wrap items-center gap-3">
                {record.cause_name ? (
                  <span className="text-white">
                    {record.cause_name}
                    {record.cause_category && (
                      <span className="ml-2 text-sm text-bambu-gray">{t(`downtime.categories.${record.cause_category}`)}</span>
                    )}
                  </span>
                ) : (
                  <span className="text-amber-700 dark:text-amber-400">{t('downtime.record.noCause')}</span>
                )}
                {canEdit && (
                  <Button size="sm" variant="secondary" onClick={() => setPicking(true)}>
                    <Tag className="w-4 h-4" />
                    {record.cause_id ? t('downtime.record.changeCause') : t('downtime.record.setCause')}
                  </Button>
                )}
              </div>
            </CardContent>
          </Card>
          <DescriptionCard
            key={record.description ?? ''}
            record={record}
            canEdit={canEdit}
            timeFormat={timeFormat}
            dateFormat={dateFormat}
            onChanged={show}
          />
        </div>
        <div className="space-y-4">
          <Card>
            <CardContent>
              <RecordEvents
                recordId={record.id}
                events={record.events}
                timeFormat={timeFormat}
                dateFormat={dateFormat}
                onOpenPhoto={setViewing}
              />
            </CardContent>
          </Card>
          <Card>
            <CardContent>
              <RecordTasks record={record} canEdit={canEdit} timeFormat={timeFormat} dateFormat={dateFormat} onChanged={show} />
            </CardContent>
          </Card>
          <Card>
            <CardContent className="space-y-3">
              <h2 className="text-lg font-semibold text-white">{t('downtime.parts.title')}</h2>
              {record.parts.length === 0 ? (
                <p className="text-sm text-bambu-gray">{t('downtime.parts.none')}</p>
              ) : (
                <ul className="space-y-1 text-sm">
                  {record.parts.map((part) => (
                    <li key={part.id} className="flex flex-wrap gap-x-3">
                      <span className="text-white">{part.item_name}</span>
                      <span className="text-bambu-gray tabular-nums">
                        {part.quantity} {part.unit}
                      </span>
                      {part.note && <span className="text-bambu-gray">{part.note}</span>}
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
          <Card>
            <CardContent>
              <RecordPhotos recordId={record.id} photos={record.photos} canEdit={canEdit} onChanged={refetch} onOpen={setViewing} />
            </CardContent>
          </Card>
        </div>
      </div>

      {picking && (
        <CausePicker
          title={t('downtime.picker.titleRecord')}
          currentId={record.cause_id}
          busy={cause.isPending}
          dismissLabel={t('common.cancel')}
          onPick={(causeId) => cause.mutate(causeId)}
          onDismiss={() => setPicking(false)}
        />
      )}
      {dismissing && (
        <ConfirmModal
          title={t('downtime.record.notDowntimeTitle')}
          message={t('downtime.record.notDowntimeMessage')}
          confirmText={t('downtime.record.markNotDowntime')}
          isLoading={dismiss.isPending}
          onConfirm={() => dismiss.mutate({ value: true, exclude: hmsCode !== null && excludeHms })}
          onCancel={() => {
            setDismissing(false);
            setExcludeHms(false);
          }}
        >
          {hmsCode && (
            <div className="space-y-1">
              <label className="flex items-center gap-2 text-sm text-white">
                <input
                  type="checkbox"
                  checked={excludeHms}
                  onChange={(e) => setExcludeHms(e.target.checked)}
                  className="accent-bambu-green"
                />
                {t('downtime.record.excludeHms')}
              </label>
              <p className="text-xs text-bambu-gray">{t('downtime.record.excludeHmsHint', { code: hmsCode })}</p>
            </div>
          )}
        </ConfirmModal>
      )}
      {deleting && (
        <ConfirmModal
          title={t('downtime.record.deleteTitle')}
          message={t('downtime.record.deleteMessage', { printer: record.printer_name })}
          confirmText={t('common.delete')}
          variant="danger"
          isLoading={remove.isPending}
          onConfirm={() => remove.mutate()}
          onCancel={() => setDeleting(false)}
        />
      )}
      {viewed && (
        <ImagePreviewModal
          src={api.getDowntimePhotoUrl(record.id, viewed.id)}
          title={viewed.caption || viewed.original_name || t('downtime.photos.unnamed', { n: photoIndex + 1 })}
          fileSize={viewed.size_bytes}
          onClose={() => setViewing(null)}
        />
      )}
    </div>
  );
}
