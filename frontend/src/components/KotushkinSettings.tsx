import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { AlertCircle, ExternalLink, Link2, Loader2, LogOut, Store } from 'lucide-react';

import { api } from '../api/client';
import type { KotushkinPollStatus } from '../api/client';
import { Card, CardContent, CardHeader } from './Card';
import { Button } from './Button';
import { ConfirmModal } from './ConfirmModal';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';

/**
 * Kotushkin — filament prices in Ukrainian shops (kotushkin.com).
 *
 * One connection for the whole installation, made by an admin with the RFC 8628
 * device flow (the same shape as Orca Cloud): BamDude shows a code and a link,
 * the admin signs in on kotushkin.com and approves the code there, and this card
 * polls until the backend reports the connection. The device code and the
 * tokens stay on the server; the pairing in flight survives a reload because
 * the status returns its code to callers with settings:update.
 */
export function KotushkinSettings() {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { isAdmin, hasPermission } = useAuth();
  const canManage = isAdmin && hasPermission('settings:update');
  const [error, setError] = useState<string | null>(null);
  const [pollMs, setPollMs] = useState(5000);
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);

  const { data: status, isLoading } = useQuery({
    queryKey: ['kotushkinStatus'],
    queryFn: api.kotushkinStatus,
  });
  const pairing = status?.connected ? null : status?.pairing ?? null;

  const refreshStatus = () => queryClient.invalidateQueries({ queryKey: ['kotushkinStatus'] });

  const start = useMutation({
    mutationFn: api.kotushkinDeviceStart,
    onSuccess: (data) => {
      setError(null);
      setPollMs(Math.max(1, data.interval) * 1000);
      refreshStatus();
    },
    onError: (err: Error) => setError(err.message || t('kotushkin.errors.startFailed')),
  });

  const cancel = useMutation({ mutationFn: api.kotushkinDeviceCancel, onSettled: refreshStatus });

  const disconnect = useMutation({
    mutationFn: api.kotushkinDisconnect,
    onSuccess: () => {
      refreshStatus();
      showToast(t('kotushkin.toast.disconnected'));
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  const { data: poll, error: pollError } = useQuery({
    queryKey: ['kotushkinPoll', pairing?.user_code ?? 'none'],
    queryFn: api.kotushkinDevicePoll,
    enabled: !!pairing && canManage,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    refetchInterval: pairing && canManage ? pollMs : false,
  });

  useEffect(() => {
    if (!poll) return;
    const s: KotushkinPollStatus = poll.status;
    if (s === 'authorization_pending') return;
    if (s === 'slow_down') {
      setPollMs((poll.interval ?? pollMs / 1000 + 5) * 1000);
      return;
    }
    if (s === 'complete') {
      showToast(t('kotushkin.toast.connected'));
    } else if (s === 'access_denied') {
      setError(t('kotushkin.errors.denied'));
    } else if (s === 'expired_token') {
      setError(t('kotushkin.errors.expired'));
    }
    refreshStatus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [poll]);

  useEffect(() => {
    if (pollError) {
      setError((pollError as Error).message || t('kotushkin.errors.pollFailed'));
      refreshStatus();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pollError]);

  const date = (iso: string | null) =>
    iso ? new Date(iso).toLocaleDateString(i18n.language, { day: 'numeric', month: 'long', year: 'numeric' }) : '';

  return (
    <Card id="card-kotushkin">
      <CardHeader>
        <h2 className="text-base font-semibold text-white flex items-center gap-2">
          <Store className="w-4 h-4 text-bambu-green" />
          {t('kotushkin.title')}
        </h2>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-sm text-bambu-gray">{t('kotushkin.description')}</p>

        {isLoading ? (
          <Loader2 className="w-5 h-5 text-bambu-green animate-spin" />
        ) : status?.connected ? (
          <>
            <div className="flex flex-wrap items-center justify-between gap-3 p-3 bg-bambu-dark rounded-lg border border-bambu-dark-tertiary">
              <div className="flex items-center gap-3 min-w-0">
                <div className="w-2 h-2 rounded-full bg-bambu-green flex-shrink-0" />
                <div className="text-sm min-w-0">
                  <div className="text-white">{t('kotushkin.connected')}</div>
                  {status.connected_at && (
                    <div className="text-bambu-gray">{t('kotushkin.connectedSince', { date: date(status.connected_at) })}</div>
                  )}
                </div>
              </div>
              {canManage && (
                <Button variant="secondary" size="sm" onClick={() => setConfirmDisconnect(true)} disabled={disconnect.isPending}>
                  <LogOut className="w-4 h-4" />
                  {t('kotushkin.disconnect')}
                </Button>
              )}
            </div>
            <p className="text-sm text-bambu-gray">
              {t('kotushkin.kindsUsed', { used: status.items.used, max: status.items.max })}
              {status.items.next_free_at && ' ' + t('kotushkin.kindsNextFree', { date: date(status.items.next_free_at) })}
            </p>
          </>
        ) : pairing ? (
          <div className="p-4 bg-bambu-dark rounded-lg border border-bambu-dark-tertiary space-y-3">
            <p className="text-sm text-bambu-gray">{t('kotushkin.pairing.instruction')}</p>
            <div className="py-2 px-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-center">
              <span className="text-xl font-mono font-bold tracking-[0.15em] text-white select-all break-all">
                {pairing.user_code}
              </span>
            </div>
            <a
              href={pairing.verification_uri_complete || pairing.verification_uri}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex w-full items-center justify-center gap-2 rounded-lg border border-bambu-dark-tertiary bg-bambu-green hover:bg-bambu-green-light text-white text-sm font-medium px-4 py-2 min-h-[44px] md:min-h-0"
            >
              <ExternalLink className="w-4 h-4" />
              {t('kotushkin.pairing.open')}
            </a>
            <p className="text-xs text-bambu-gray break-all">
              {t('kotushkin.pairing.manual', { url: pairing.verification_uri })}
            </p>
            <div className="flex items-center justify-between gap-3">
              <span className="flex items-center gap-2 text-sm text-bambu-gray">
                <Loader2 className="w-4 h-4 animate-spin text-bambu-green" />
                {t('kotushkin.pairing.waiting')}
              </span>
              {canManage && (
                <button type="button" onClick={() => cancel.mutate()} className="text-sm text-bambu-gray hover:text-white">
                  {t('common.cancel')}
                </button>
              )}
            </div>
          </div>
        ) : status?.pairing_in_progress ? (
          <p className="text-sm text-bambu-gray">{t('kotushkin.pairing.inProgressElsewhere')}</p>
        ) : canManage ? (
          <Button onClick={() => start.mutate()} disabled={start.isPending}>
            {start.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Link2 className="w-4 h-4" />}
            {t('kotushkin.connect')}
          </Button>
        ) : (
          <p className="text-sm text-bambu-gray">{t('kotushkin.adminOnly')}</p>
        )}

        {error && (
          <p className="text-sm text-red-700 dark:text-red-400 flex items-center gap-2">
            <AlertCircle className="w-4 h-4 flex-shrink-0" />
            {error}
          </p>
        )}

        <p className="text-xs text-bambu-gray">
          {t('kotushkin.terms')}{' '}
          <a href="https://kotushkin.com/terms-api" target="_blank" rel="noopener noreferrer" className="text-bambu-green hover:underline">
            kotushkin.com/terms-api
          </a>
        </p>
      </CardContent>

      {confirmDisconnect && (
        <ConfirmModal
          title={t('kotushkin.disconnectTitle')}
          message={t('kotushkin.disconnectMessage')}
          confirmText={t('kotushkin.disconnect')}
          variant="danger"
          onConfirm={() => {
            setConfirmDisconnect(false);
            disconnect.mutate();
          }}
          onCancel={() => setConfirmDisconnect(false)}
        />
      )}
    </Card>
  );
}
