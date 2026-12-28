import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { AlertCircle, AlertTriangle, ExternalLink, Link2, Loader2, LogOut } from 'lucide-react';

import { api, ApiError } from '../api/client';
import { formatDateOnly, parseUTCDate, type DateFormat } from '../utils/date';
import { DrukarmyIcon } from './BrandIcons';
import { Card, CardContent, CardHeader } from './Card';
import { Button } from './Button';
import { ConfirmModal } from './ConfirmModal';
import { FolderSetting } from './drukarmy/FolderSetting';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';

const SECURITY_PAGE = 'https://app.drukarmy.org.ua/profile/security';
/** Our own server is asked; it keeps DrukArmy's pace itself. */
const POLL_MS = 3000;
const WARN_MS = 14 * 24 * 3600 * 1000;

const codeOf = (err: unknown) => (err instanceof ApiError ? err.code : undefined);

/**
 * A person's own DrukArmy account, connected by a device code (RFC 8628): the
 * card shows a code and a link, the person approves it in their DrukArmy
 * account, and BamDude's server collects the connection.
 *
 * Everything shown comes from the stored status, the running code included, so
 * a reload or a second page shows the same.
 */
export function DrukarmySettings({ dateFormat }: { dateFormat?: DateFormat }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const canManage = hasPermission('drukarmy:auth');
  const mayResume = hasPermission('settings:update');

  const [error, setError] = useState<string | null>(null);
  const [notRevoked, setNotRevoked] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  const {
    data: status,
    error: statusError,
    dataUpdatedAt,
  } = useQuery({
    queryKey: ['drukarmyStatus'],
    queryFn: api.drukarmyStatus,
    enabled: canManage,
  });
  const refreshStatus = () => queryClient.invalidateQueries({ queryKey: ['drukarmyStatus'] });
  const connected = !!status?.connected;
  const pairing = connected ? null : status?.pairing ?? null;
  // A code that ran out while nobody looked is polled once more: the poll says so and removes it.
  const polling = !!pairing || !!status?.pairing_expired;

  // Who this is, asked whenever the card opens and whenever the person comes back to the page:
  // they may have just revoked BamDude in their DrukArmy account.
  const { data: account, error: accountError } = useQuery({
    queryKey: ['drukarmyAccount', status?.connected_at],
    queryFn: api.drukarmyAccount,
    enabled: canManage && connected && !status?.sync_held,
    retry: false,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
  });
  const gone = ['drukarmy_ended', 'drukarmy_not_connected'].includes(codeOf(accountError) ?? '');
  // The stored status is what is shown: the answer may have changed the name or ended the connection.
  useEffect(() => {
    if (account || gone) queryClient.invalidateQueries({ queryKey: ['drukarmyStatus'] });
  }, [account, gone, queryClient]);

  const start = useMutation({
    mutationFn: api.drukarmyDeviceStart,
    onMutate: () => {
      setError(null);
      setNotRevoked(false);
    },
    onError: (err: Error) => {
      // Connected in another page meanwhile: the status says it all.
      if (codeOf(err) !== 'drukarmy_already_connected') setError(err.message || t('drukarmy.errors.failed'));
    },
    onSettled: refreshStatus,
  });
  const cancel = useMutation({
    mutationFn: api.drukarmyDeviceCancel,
    onMutate: () => setError(null),
    onError: (err: Error) => setError(err.message || t('drukarmy.errors.failed')),
    onSettled: refreshStatus,
  });
  const disconnect = useMutation({
    mutationFn: api.drukarmyDisconnect,
    onSuccess: ({ revoked }) => {
      setNotRevoked(!revoked);
      showToast(t('drukarmy.toast.disconnected'));
    },
    onError: (err: Error) => showToast(err.message || t('drukarmy.errors.failed'), 'error'),
    onSettled: () => {
      setConfirming(false);
      refreshStatus();
    },
  });

  const resume = useMutation({ mutationFn: api.drukarmyResumeSync, onSettled: refreshStatus });

  // Also in the background: the person is on DrukArmy's page while the code is approved.
  const {
    data: poll,
    error: pollError,
    dataUpdatedAt: polledAt,
    errorUpdatedAt: pollFailedAt,
  } = useQuery({
    queryKey: ['drukarmyPoll', pairing?.user_code ?? 'expired'],
    queryFn: api.drukarmyDevicePoll,
    enabled: canManage && polling,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    refetchInterval: POLL_MS,
    refetchIntervalInBackground: true,
  });
  const cancelledElsewhere = codeOf(pollError) === 'drukarmy_no_pairing';
  const over = cancelledElsewhere || (!!poll && poll.status !== 'authorization_pending');
  // After every such answer, not only the first: one failed read of the status would leave the code on screen.
  useEffect(() => {
    if (over) queryClient.invalidateQueries({ queryKey: ['drukarmyStatus'] });
  }, [over, polledAt, pollFailedAt, queryClient]);
  useEffect(() => {
    const state = poll?.status;
    if (state === 'complete') showToast(t('drukarmy.toast.connected'));
    else if (state === 'access_denied') setError(t('drukarmy.errors.denied'));
    else if (state === 'expired_token') setError(t('drukarmy.errors.expired'));
    else if (state === 'invalid_scope') setError(t('drukarmy.errors.scope'));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [poll]);

  // An error of an earlier attempt says nothing about a new code or a working connection.
  const settled = connected ? 'connected' : pairing?.user_code;
  useEffect(() => {
    if (settled) setError(null);
  }, [settled]);

  // The countdown only informs: the server says when the code is over.
  useEffect(() => {
    if (!pairing) return;
    setNow(Date.now());
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [pairing]);

  if (!canManage) return null;

  const left = pairing ? Math.max(0, Math.round(pairing.expires_in - Math.max(0, now - dataUpdatedAt) / 1000)) : 0;
  const validUntil = formatDateOnly(status?.valid_until, undefined, dateFormat);
  const endsSoon = !!status?.valid_until && (parseUTCDate(status.valid_until)?.getTime() ?? 0) - now < WARN_MS;
  const shownError =
    error ??
    (pairing && pollError && !cancelledElsewhere ? pollError.message : null) ??
    (connected && accountError && !gone ? accountError.message : null) ??
    (statusError ? statusError.message : null);

  return (
    <Card id="card-drukarmy">
      <CardHeader>
        <h2 className="text-lg font-semibold text-white flex items-center gap-2">
          <DrukarmyIcon className="w-5 h-5" />
          {t('drukarmy.title')}
        </h2>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-sm text-bambu-gray">{t('drukarmy.description')}</p>

        {status?.sync_held && (
          <div className="space-y-2">
            <p className="text-sm text-amber-700 dark:text-amber-400">
              {t('drukarmy.held')} {t(mayResume ? 'drukarmy.heldResume' : 'drukarmy.heldWait')}
            </p>
            {mayResume && (
              <Button size="sm" onClick={() => resume.mutate()} disabled={resume.isPending}>
                {resume.isPending && <Loader2 className="w-4 h-4 animate-spin" />}
                {t('drukarmy.resume')}
              </Button>
            )}
            {resume.error && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{resume.error.message}</p>}
          </div>
        )}

        {!status ? (
          !statusError && <Loader2 className="w-5 h-5 text-bambu-green animate-spin" />
        ) : connected ? (
          <>
            <div className="flex flex-wrap items-center justify-between gap-3 p-3 bg-bambu-dark rounded-lg border border-bambu-dark-tertiary">
              <div className="flex items-center gap-3 min-w-0">
                <div className="w-2 h-2 rounded-full bg-bambu-green flex-shrink-0" />
                <div className="text-sm min-w-0">
                  <div className="text-white break-words">
                    {status.name ? t('drukarmy.connectedAs', { name: status.name }) : t('drukarmy.connected')}
                  </div>
                  {status.code && status.code !== status.name && (
                    <div className="text-bambu-gray break-words">{t('drukarmy.accountCode', { code: status.code })}</div>
                  )}
                  {validUntil && !endsSoon && (
                    <div className="text-bambu-gray">{t('drukarmy.validUntil', { date: validUntil })}</div>
                  )}
                </div>
              </div>
              <Button variant="secondary" size="sm" onClick={() => setConfirming(true)}>
                <LogOut className="w-4 h-4" />
                {t('drukarmy.disconnect')}
              </Button>
            </div>
            {endsSoon && (
              <p className="text-sm text-amber-700 dark:text-amber-400 flex items-start gap-2">
                <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" />
                {t('drukarmy.endsSoon', { date: validUntil })}
              </p>
            )}
            <FolderSetting />
          </>
        ) : pairing ? (
          <div className="max-w-lg p-4 bg-bambu-dark rounded-lg border border-bambu-dark-tertiary space-y-3">
            <p className="text-sm text-bambu-gray">{t('drukarmy.pairing.instruction')}</p>
            <div className="py-2 px-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-center">
              <span className="text-xl font-mono font-bold tracking-[0.2em] text-white select-all break-all">
                {pairing.user_code}
              </span>
            </div>
            <a
              href={pairing.verification_uri}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex w-full items-center justify-center gap-2 rounded-lg border border-bambu-dark-tertiary bg-bambu-green hover:bg-bambu-green-light text-white text-sm font-medium px-4 py-2 min-h-[44px] md:min-h-0"
            >
              <ExternalLink className="w-4 h-4" />
              {t('drukarmy.pairing.open')}
            </a>
            <div className="flex items-center justify-between gap-3">
              <span className="flex items-center gap-2 text-sm text-bambu-gray">
                <Loader2 className="w-4 h-4 animate-spin text-bambu-green flex-shrink-0" />
                {t('drukarmy.pairing.waiting', { time: `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}` })}
              </span>
              <button
                type="button"
                onClick={() => cancel.mutate()}
                disabled={cancel.isPending}
                className="text-sm text-bambu-gray hover:text-white"
              >
                {t('common.cancel')}
              </button>
            </div>
          </div>
        ) : (
          <>
            {status.ended && (
              <p className="text-sm text-amber-700 dark:text-amber-400 flex items-start gap-2">
                <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" />
                {status.name ? t('drukarmy.endedNamed', { name: status.name }) : t('drukarmy.ended')}
              </p>
            )}
            {notRevoked && (
              <p className="text-sm text-amber-700 dark:text-amber-400">
                {t('drukarmy.notRevoked')}{' '}
                <a href={SECURITY_PAGE} target="_blank" rel="noopener noreferrer" className="underline">
                  {t('drukarmy.openSecurity')}
                </a>
              </p>
            )}
            <Button onClick={() => start.mutate()} disabled={start.isPending}>
              {start.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Link2 className="w-4 h-4" />}
              {t(status.ended ? 'drukarmy.reconnect' : 'drukarmy.connect')}
            </Button>
          </>
        )}

        {shownError && (
          <p className="text-sm text-red-700 dark:text-red-400 flex items-start gap-2">
            <AlertCircle className="w-4 h-4 flex-shrink-0 mt-0.5" />
            {shownError}
          </p>
        )}
      </CardContent>

      {confirming && (
        <ConfirmModal
          title={t('drukarmy.disconnectTitle')}
          message={t('drukarmy.disconnectMessage')}
          confirmText={t('drukarmy.disconnect')}
          variant="danger"
          isLoading={disconnect.isPending}
          onConfirm={() => disconnect.mutate()}
          onCancel={() => setConfirming(false)}
        />
      )}
    </Card>
  );
}
