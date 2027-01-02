/**
 * The farm opened from afar, inside the Cloud Link card. At home a person turns it on and off and sees what became
 * of it; from afar whoever may run the link can only close it, for turning it on is home's alone.
 */
import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Check, Copy } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { ApiError, api, type CloudLinkStatus, type RemoteAccessStatus } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { useFormatWhen } from '../../hooks/useFormatWhen';
import { copyTextToClipboard } from '../../utils/clipboard';
import { ConfirmModal } from '../ConfirmModal';
import { Toggle } from '../Toggle';

const GROUPS: Record<string, string> = {
  print: 'remote.groups.print',
  printer_control: 'remote.groups.printerControl',
  files: 'remote.groups.files',
  delete: 'remote.groups.delete',
  plugs: 'remote.groups.plugs',
  workshop: 'remote.groups.workshop',
  spools: 'remote.groups.spools',
  maintenance: 'remote.groups.maintenance',
  camera: 'remote.groups.camera',
  archive: 'remote.groups.archive',
  statistics: 'remote.groups.statistics',
  printers: 'remote.groups.printers',
  settings: 'remote.groups.settings',
  update: 'remote.groups.update',
  firmware: 'remote.groups.firmware',
  people: 'remote.groups.people',
  backups: 'remote.groups.backups',
  integration_secrets: 'remote.groups.integrationSecrets',
  pairing: 'remote.groups.pairing',
};

/** Why it is so, in words. The portal has words of its own, and may learn new ones: those are told by the state. */
const REASONS: Record<string, string> = {
  switched_off: 'remote.why.switchedOff',
  someone_else: 'remote.why.someoneElse',
  page_differs: 'remote.why.pageDiffers',
  link_off: 'remote.why.linkOff',
  no_administrator: 'remote.why.noAdministrator',
  no_program: 'remote.why.noProgram',
  term_ended: 'remote.why.packageEnded',
  package_ended: 'remote.why.packageEnded',
  no_key: 'remote.why.noKey',
  refused: 'remote.why.refused',
  silent: 'remote.why.refused',
  unpaired: 'remote.why.unpaired',
  operator: 'remote.why.operator',
  not_arrived: 'remote.why.notArrived',
  entrance: 'remote.why.entrance',
  program: 'remote.why.program',
  stuck: 'remote.why.stuck',
  no_internet: 'remote.why.noInternet',
};

const STATES: Record<RemoteAccessStatus['state'], string> = {
  off: 'remote.state.off',
  needs_key: 'remote.state.closed',
  starting: 'remote.state.starting',
  open: 'remote.state.open',
  unreachable: 'remote.state.unreachable',
};

/** BamDude turned it off itself: a person has to do something before it goes on again. */
const ALARMS = new Set(['someone_else', 'page_differs']);

function stateTone({ state, reason }: RemoteAccessStatus): string {
  if (state === 'open') return 'text-green-600 dark:text-green-400';
  if (ALARMS.has(reason ?? '')) return 'text-red-600 dark:text-red-400';
  if (state === 'unreachable' || state === 'needs_key') return 'text-yellow-700 dark:text-yellow-400';
  return 'text-bambu-gray';
}

/** What each of the three ends in: the full status, and a word about it. */
function useRemoteSwitch() {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const settle = (done: string) => ({
    onSuccess: (next: CloudLinkStatus) => {
      queryClient.setQueryData(['cloudLink', 'status'], next);
      queryClient.invalidateQueries({ queryKey: ['cloudLink', 'audit'] });
      showToast(done, 'success');
    },
    onError: (error: unknown) =>
      showToast(
        error instanceof ApiError && error.code === 'remote_no_program'
          ? t('remote.why.noProgram')
          : t('remote.failed'),
        'error',
      ),
  });
  return {
    open: useMutation({ mutationFn: api.openRemoteAccess, ...settle(t('remote.opened')) }),
    close: useMutation({ mutationFn: api.closeRemoteAccess, ...settle(t('remote.closed')) }),
    endSessions: useMutation({ mutationFn: api.endRemoteSessions, ...settle(t('remote.sessions.ended')) }),
  };
}

function EndSessionsButton({ endSessions, count }: {
  endSessions: ReturnType<typeof useRemoteSwitch>['endSessions'];
  count: number | null;
}) {
  const { t } = useTranslation();
  const [asking, setAsking] = useState(false);
  return (
    <>
      <button
        type="button"
        disabled={count === 0 || endSessions.isPending}
        onClick={() => setAsking(true)}
        className="rounded-md bg-bambu-dark-tertiary px-3 py-1.5 text-sm text-white hover:bg-bambu-dark-tertiary/80 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {t('remote.sessions.end')}
      </button>
      {asking && (
        <ConfirmModal
          title={t('remote.sessions.endTitle')}
          message={t('remote.sessions.endBody')}
          confirmText={t('remote.sessions.end')}
          variant="warning"
          isLoading={endSessions.isPending}
          onConfirm={() => endSessions.mutate(undefined, { onSettled: () => setAsking(false) })}
          onCancel={() => setAsking(false)}
        />
      )}
    </>
  );
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const [copied, setCopied] = useState(false);
  const Icon = copied ? Check : Copy;
  return (
    <button
      type="button"
      aria-label={label}
      data-hint={label}
      onClick={async () => {
        if (!(await copyTextToClipboard(text))) return showToast(t('remote.copyFailed'), 'error');
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
      }}
      className="shrink-0 rounded p-1 text-bambu-gray hover:text-white"
    >
      <Icon className="h-4 w-4" />
    </button>
  );
}

export function RemoteAccessSection({ remote }: { remote: RemoteAccessStatus }) {
  const { t } = useTranslation();
  const formatWhen = useFormatWhen();
  const { open, close, endSessions } = useRemoteSwitch();
  const busy = open.isPending || close.isPending;
  // A portal that cannot open farms yet: nothing to turn on, and nothing to wait for.
  if (!remote.offered && !remote.enabled) return null;

  const columns = [
    { title: t('remote.may.full'), keys: remote.groups.filter((g) => g.state === 'full').map((g) => g.key) },
    { title: t('remote.may.view'), keys: remote.groups.filter((g) => g.state === 'view').map((g) => g.key) },
    {
      title: t('remote.may.home'),
      keys: [...remote.groups.filter((g) => g.state === 'hidden').map((g) => g.key), ...remote.never],
    },
  ].filter((column) => column.keys.length > 0);

  return (
    <div className="space-y-3 border-t border-bambu-dark-tertiary pt-4" data-testid="remote-access">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h3 className="text-sm font-semibold text-white">{t('remote.title')}</h3>
          <p id="remote-access-way" className="text-xs text-bambu-gray">{t('remote.way')}</p>
        </div>
        <Toggle
          checked={remote.enabled}
          disabled={busy}
          label={t('remote.title')}
          describedBy="remote-access-way"
          onChange={(next) => (next ? open : close).mutate()}
        />
      </div>

      <div role="status" className="text-sm">
        <p className={`font-medium ${stateTone(remote)}`}>{t(STATES[remote.state])}</p>
        {remote.reason && REASONS[remote.reason] && (
          <p className="text-xs text-bambu-gray">{t(REASONS[remote.reason])}</p>
        )}
      </div>

      {remote.address && (
        <div className="flex items-center gap-1 text-sm">
          <a href={remote.address} target="_blank" rel="noreferrer" className="break-all text-bambu-green hover:underline">
            {remote.address}
          </a>
          <CopyButton text={remote.address} label={t('remote.copyAddress')} />
        </div>
      )}
      {remote.enabled && remote.until && (
        <p className="text-xs text-bambu-gray">{t('remote.until', { when: formatWhen(remote.until) })}</p>
      )}

      {remote.password_only.length > 0 && (
        <p className="text-sm text-yellow-700 dark:text-yellow-400">
          {t('remote.passwordOnly', { people: remote.password_only.join(', ') })}
        </p>
      )}

      {(remote.enabled || remote.sessions > 0) && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <span className="text-sm text-white">{t('remote.sessions.now', { count: remote.sessions })}</span>
          <EndSessionsButton endSessions={endSessions} count={remote.sessions} />
        </div>
      )}

      <div className="space-y-2">
        <p className="text-xs text-bambu-gray">{t('remote.may.title')}</p>
        <div className="grid gap-3 sm:grid-cols-3">
          {columns.map(({ title, keys }) => (
            <div key={title}>
              <p className="mb-1 text-xs font-medium text-white">{title}</p>
              <ul className="space-y-0.5 text-xs text-bambu-gray">
                {keys.map((key) => (
                  <li key={key}>{t(GROUPS[key] ?? key)}</li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </div>

      {remote.oidc_return && (
        <div className="text-xs text-bambu-gray">
          <p>{t('remote.oidcReturn')}</p>
          <div className="flex items-center gap-1">
            <code className="break-all text-white">{remote.oidc_return}</code>
            <CopyButton text={remote.oidc_return} label={t('remote.copyOidcReturn')} />
          </div>
        </div>
      )}
    </div>
  );
}

/** The same card for somebody who came from afar: the way out of it, and nothing else. */
export function RemoteAccessFromAfar() {
  const { t } = useTranslation();
  const { close, endSessions } = useRemoteSwitch();
  const [asking, setAsking] = useState(false);
  return (
    <div className="space-y-3">
      <p className="text-sm text-bambu-gray">{t('remote.fromAfar')}</p>
      <div className="flex flex-wrap gap-3">
        <button
          type="button"
          disabled={close.isPending}
          onClick={() => setAsking(true)}
          className="rounded-md bg-red-500 px-3 py-1.5 text-sm text-white hover:bg-red-600 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {t('remote.close')}
        </button>
        <EndSessionsButton endSessions={endSessions} count={null} />
      </div>
      {asking && (
        <ConfirmModal
          title={t('remote.closeTitle')}
          message={t('remote.closeBody')}
          confirmText={t('remote.close')}
          variant="danger"
          isLoading={close.isPending}
          onConfirm={() => close.mutate(undefined, { onSettled: () => setAsking(false) })}
          onCancel={() => setAsking(false)}
        />
      )}
    </div>
  );
}
