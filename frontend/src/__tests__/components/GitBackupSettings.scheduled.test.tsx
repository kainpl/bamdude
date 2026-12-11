/**
 * Tests for the Scheduled Local Backup UI in GitBackupSettings (upstream #884).
 *
 * Smoke-level checks: the new Scheduled Local Backups card renders with its
 * controls when enabled, hides them when disabled, and the time picker drops
 * out for the hourly schedule. Backup files render with size + filename.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { render, findByHint, getByHint } from '../utils';
import { GitBackupSettings } from '../../components/GitBackupSettings';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const mockLocalBackupStatus = {
  enabled: true,
  schedule: 'daily',
  time: '03:00',
  retention: 5,
  path: '',
  default_path: '/data/backups',
  is_running: false,
  last_backup_at: null,
  last_status: null,
  last_message: null,
  next_run: '2026-04-13T03:00:00+00:00',
  timezone: 'UTC',
};

const mockLocalBackups = [
  {
    filename: 'bamdude-backup-20260412-120000.zip',
    size: 52428800,
    created_at: '2026-04-12T12:00:00+00:00',
  },
];

describe('GitBackupSettings - Scheduled Local Backups', () => {
  afterEach(() => vi.restoreAllMocks());
  beforeEach(() => {
    vi.clearAllMocks();
    server.use(
      http.get('/api/v1/local-backup/status', () => HttpResponse.json(mockLocalBackupStatus)),
      http.get('/api/v1/local-backup/backups', () => HttpResponse.json(mockLocalBackups)),
      http.get('/api/v1/git-backup/config', () => HttpResponse.json(null)),
      http.get('/api/v1/git-backup/status', () =>
        HttpResponse.json({
          configured: false,
          enabled: false,
          is_running: false,
          progress: null,
          last_backup_at: null,
          last_backup_status: null,
          next_scheduled_run: null,
        })
      ),
      http.get('/api/v1/git-backup/logs', () => HttpResponse.json([])),
      http.get('/api/v1/cloud/status', () => HttpResponse.json({ is_authenticated: false })),
      http.get('/api/v1/printers', () => HttpResponse.json([])),
      http.put('/api/v1/settings/', () => HttpResponse.json({})),
      http.put('/api/v1/settings', () => HttpResponse.json({})),
    );
  });

  it('renders Scheduled Backups card title', async () => {
    render(<GitBackupSettings />);
    await waitFor(() => {
      expect(screen.getByText('Scheduled Local Backups')).toBeInTheDocument();
    });
  });

  it.each(['scheduled', 'uploaded'])('warns before %s ZIP restore and retains server interruption counts', async (entry) => {
    const message = 'Backup restored. Virtual printer connections interrupted: 3. Camera proxy leases released: 2.';
    server.use(
      http.post('/api/v1/local-backup/backups/:filename/restore', () => HttpResponse.json({ success: true, message })),
      http.post('/api/v1/settings/restore', () => HttpResponse.json({ success: true, message })),
    );
    const { container } = render(<GitBackupSettings />);
    await screen.findByText('bamdude-backup-20260412-120000.zip');
    if (entry === 'scheduled') {
      fireEvent.click(getByHint('Restore from this backup'));
    } else {
      const input = container.querySelector('input[type="file"][accept=".zip"]');
      expect(input).not.toBeNull();
      fireEvent.change(input!, { target: { files: [new File(['zip'], 'backup.zip', { type: 'application/zip' })] } });
    }
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/Restore disconnects virtual printer proxies/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Restore Backup' }));
    await waitFor(() => expect(screen.getAllByText(message).length).toBeGreaterThan(0));
  });

  it.each(['scheduled', 'uploaded'])('requires a separate explicit calibration confirmation for %s restore', async (entry) => {
    let calls = 0;
    const supplied: unknown[] = [];
    if (entry === 'uploaded') {
      // Inspect the browser's original FormData. Node's MSW Request conversion
      // cannot decode jsdom File objects as a native multipart body.
      const fetchOriginal = globalThis.fetch.bind(globalThis);
      vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
        if (String(input).endsWith('/settings/restore')) {
          const body = init!.body as FormData;
          supplied.push({ accept: body.get('accept_calibration_residual'), receipt: body.get('calibration_receipt'), file: (body.get('file') as File).name });
        }
        return fetchOriginal(input, init);
      });
    }
    const path = entry === 'scheduled' ? '/api/v1/local-backup/backups/:filename/restore' : '/api/v1/settings/restore';
    server.use(http.post(path, async ({ request }) => {
      calls++;
      if (entry === 'scheduled') {
        const raw = await request.text();
        supplied.push(raw ? JSON.parse(raw) : null);
      }
      return calls === 1 ? HttpResponse.json({ detail: {
        error: 'calibration_restore_confirmation_required', message: 'Keep all calibration data with a warning?',
        receipt: 'actor-source-target-bound', duplicate_groups: 2,
      } }, { status: 400 }) : HttpResponse.json({ success: true, message: 'Restored with calibration warning.' });
    }));
    const { container } = render(<GitBackupSettings />);
    await screen.findByText('bamdude-backup-20260412-120000.zip');
    if (entry === 'scheduled') fireEvent.click(getByHint('Restore from this backup'));
    else fireEvent.change(container.querySelector('input[type="file"][accept=".zip"]')!, {
      target: { files: [new File(['zip'], 'same-backup.zip', { type: 'application/zip' })] },
    });
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Restore Backup' }));
    const consent = await screen.findByRole('dialog', { name: 'Duplicate active calibrations' });
    expect(calls).toBe(1);
    expect(within(consent).getByText(/Groups of duplicate active calibrations: 2\./)).toBeInTheDocument();
    expect(supplied[0]).toEqual(entry === 'scheduled' ? null : { accept: null, receipt: null, file: 'same-backup.zip' });
    fireEvent.click(within(consent).getByRole('button', { name: 'Restore with warning' }));
    await waitFor(() => expect(calls).toBe(2));
    expect(supplied[1]).toEqual(entry === 'scheduled'
      ? { accept_calibration_residual: true, calibration_receipt: 'actor-source-target-bound' }
      : { accept: 'true', receipt: 'actor-source-target-bound', file: 'same-backup.zip' });
    await waitFor(() => expect(screen.getAllByText('Restored with calibration warning.').length).toBeGreaterThan(0));
  });

  it('shows frequency dropdown when enabled', async () => {
    render(<GitBackupSettings />);
    await waitFor(() => {
      expect(screen.getByText('Frequency')).toBeInTheDocument();
    });
  });

  it('shows retention input when enabled', async () => {
    render(<GitBackupSettings />);
    await waitFor(() => {
      expect(screen.getByText('Keep last N backups')).toBeInTheDocument();
    });
  });

  it('shows backup file list', async () => {
    render(<GitBackupSettings />);
    await waitFor(() => {
      expect(screen.getByText('bamdude-backup-20260412-120000.zip')).toBeInTheDocument();
    });
  });

  it('shows file size in MB', async () => {
    render(<GitBackupSettings />);
    await waitFor(() => {
      expect(screen.getByText(/50\.0 MB/)).toBeInTheDocument();
    });
  });

  it('downloads an existing backup with the session bearer token', async () => {
    let authorization: string | null = null;
    const createObjectURL = vi.fn(() => 'blob:backup');
    const originalCreateObjectURL = URL.createObjectURL;
    const originalRevokeObjectURL = URL.revokeObjectURL;
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    URL.createObjectURL = createObjectURL;
    URL.revokeObjectURL = vi.fn();
    server.use(
      http.get('/api/v1/local-backup/backups/:filename/download', ({ request }) => {
        authorization = request.headers.get('authorization');
        return new HttpResponse('backup', { headers: { 'Content-Type': 'application/zip' } });
      }),
    );

    render(<GitBackupSettings />);
    fireEvent.click(await findByHint('Download'));
    await waitFor(() => expect(authorization).toBe('Bearer test-admin-token'));
    expect(createObjectURL).toHaveBeenCalledOnce();
    expect(click).toHaveBeenCalledOnce();

    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
    click.mockRestore();
  });

  it('shows Run Now button', async () => {
    render(<GitBackupSettings />);
    await waitFor(() => {
      expect(screen.getByText('Run backup now')).toBeInTheDocument();
    });
  });

  // Audit 1.4.0 C53 (upstream 0be75e14a): the backup lock is shared, and a refusal is never shown as its raw body.
  const downloadBackupButton = async () => {
    const row = (await screen.findByText('Download Backup')).parentElement!.parentElement!;
    return within(row).getByRole('button', { name: 'Download' });
  };

  it('disables Download Backup while a local backup runs', async () => {
    server.use(
      http.get('/api/v1/local-backup/status', () => HttpResponse.json({ ...mockLocalBackupStatus, is_running: true })),
    );
    render(<GitBackupSettings />);
    await waitFor(async () => expect(await downloadBackupButton()).toBeDisabled());
  });

  it('says a download refused as busy is busy, never the raw body', async () => {
    server.use(
      http.get('/api/v1/settings/backup', () =>
        HttpResponse.json({ detail: 'A backup or restore is already running' }, { status: 409 })),
    );
    render(<GitBackupSettings />);
    const button = await downloadBackupButton();
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByText('A backup or restore is already running. Try again once it has finished.')).toBeInTheDocument();
    expect(screen.queryByText(/"detail"/)).not.toBeInTheDocument();
  });

  it('shows a failed download by its refusal, never the raw body', async () => {
    server.use(
      http.get('/api/v1/settings/backup', () =>
        HttpResponse.json({ detail: 'Backup failed. Check server logs for details.' }, { status: 500 })),
    );
    render(<GitBackupSettings />);
    const button = await downloadBackupButton();
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByText('Failed to create backup: Backup failed. Check server logs for details.')).toBeInTheDocument();
  });

  it('shows a refused download of an existing backup by its refusal', async () => {
    server.use(
      http.get('/api/v1/local-backup/backups/:filename/download', () =>
        HttpResponse.json({ detail: 'Backup not found' }, { status: 404 })),
    );
    render(<GitBackupSettings />);
    fireEvent.click(await findByHint('Download'));
    expect(await screen.findByText('Could not download the backup: Backup not found')).toBeInTheDocument();
  });

  it('says Run Now met a running backup or restore', async () => {
    server.use(
      http.post('/api/v1/local-backup/run', () =>
        HttpResponse.json({ success: false, message: 'A backup or restore is already running', busy: true })),
    );
    render(<GitBackupSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /Run backup now/ }));
    expect(await screen.findByText('A backup or restore is already running. Try again once it has finished.')).toBeInTheDocument();
  });

  // Audit 1.4.0 C53: the card says what went wrong in the interface language, never the server's English sentence.
  it.each([
    [{ code: 'sandboxed', detail: "[Errno 30] Read-only file system: '/mnt/nas'", path: '/mnt/nas' }, 'BamDude cannot write backups to /mnt/nas'],
    [{ code: 'backup_failed', detail: 'Source directory changed while copying: /data/archive', path: null }, 'Backup failed: Source directory changed while copying: /data/archive'],
  ])('says why Run Now failed by its code (%#)', async (failure, shown) => {
    server.use(
      http.post('/api/v1/local-backup/run', () =>
        HttpResponse.json({ success: false, message: 'An English sentence of the server', failure })),
    );
    render(<GitBackupSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /Run backup now/ }));
    expect(await screen.findByText(shown)).toBeInTheDocument();
    expect(screen.queryByText('An English sentence of the server')).not.toBeInTheDocument();
  });

  it('says why the last backup failed by its code, with the error itself', async () => {
    server.use(
      http.get('/api/v1/local-backup/status', () => HttpResponse.json({
        ...mockLocalBackupStatus,
        last_backup_at: '2026-12-11T01:00:00+00:00',
        last_status: 'failed',
        last_message: 'An English sentence of the server',
        last_failure: { code: 'no_space', detail: '[Errno 28] No space left on device', path: '/mnt/nas' },
      })),
    );
    render(<GitBackupSettings />);
    expect(await screen.findByText('The filesystem holding this directory is full.')).toBeInTheDocument();
    expect(screen.getByText('[Errno 28] No space left on device')).toBeInTheDocument();
    expect(screen.getByText('(failed)')).toBeInTheDocument();
    expect(screen.queryByText('An English sentence of the server')).not.toBeInTheDocument();
  });

  it('says a folder error that knows no more than the error once, around the error itself', async () => {
    server.use(
      http.get('/api/v1/local-backup/status', () => HttpResponse.json({
        ...mockLocalBackupStatus,
        last_backup_at: '2026-12-11T01:00:00+00:00',
        last_status: 'failed',
        last_message: 'An English sentence of the server',
        last_failure: { code: 'error', detail: '[Errno 5] Input/output error', path: '/mnt/nas' },
      })),
    );
    render(<GitBackupSettings />);
    expect(await screen.findByText('Backup failed: [Errno 5] Input/output error')).toBeInTheDocument();
    expect(screen.queryByText('[Errno 5] Input/output error')).not.toBeInTheDocument();
    expect(screen.queryByText('An English sentence of the server')).not.toBeInTheDocument();
  });

  it('names the last outcome in the interface language', async () => {
    server.use(
      http.get('/api/v1/local-backup/status', () => HttpResponse.json({
        ...mockLocalBackupStatus, last_backup_at: '2026-12-11T01:00:00+00:00', last_status: 'success',
      })),
    );
    render(<GitBackupSettings />);
    expect(await screen.findByText('(succeeded)')).toBeInTheDocument();
  });

  it('shows the path check error itself under its explanation', async () => {
    server.use(
      http.get('/api/v1/local-backup/path-check', () => HttpResponse.json({
        writable: false, path: '/mnt/nas', code: 'error', detail: '[Errno 5] Input/output error', remedy: null,
        message: 'BamDude cannot write to /mnt/nas: [Errno 5] Input/output error',
      })),
    );
    render(<GitBackupSettings />);
    expect(await screen.findByText('[Errno 5] Input/output error')).toBeInTheDocument();
  });

  it('says a backup was deleted in the interface language, and a refused delete by its refusal', async () => {
    let refuse = false;
    server.use(
      http.delete('/api/v1/local-backup/backups/:filename', () => refuse
        ? HttpResponse.json({ detail: 'Backup not found' }, { status: 404 })
        : HttpResponse.json({ success: true, message: 'An English sentence of the server' })),
    );
    render(<GitBackupSettings />);
    for (const expected of ['Backup deleted', 'Backup not found']) {
      fireEvent.click(await findByHint('Delete this backup'));
      fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' }));
      expect(await screen.findByText(expected)).toBeInTheDocument();
      refuse = true;
    }
    expect(screen.queryByText('An English sentence of the server')).not.toBeInTheDocument();
  });

  it('hides schedule controls when disabled', async () => {
    server.use(
      http.get('/api/v1/local-backup/status', () =>
        HttpResponse.json({ ...mockLocalBackupStatus, enabled: false })
      ),
    );
    render(<GitBackupSettings />);
    await waitFor(() => {
      expect(screen.getByText('Scheduled Local Backups')).toBeInTheDocument();
    });
    expect(screen.queryByText('Frequency')).not.toBeInTheDocument();
    expect(screen.queryByText('Keep last N backups')).not.toBeInTheDocument();
    // Run-now button stays visible regardless of toggle.
    expect(screen.getByText('Run backup now')).toBeInTheDocument();
  });

  it('hides time picker when hourly is selected', async () => {
    server.use(
      http.get('/api/v1/local-backup/status', () =>
        HttpResponse.json({ ...mockLocalBackupStatus, schedule: 'hourly' })
      ),
    );
    render(<GitBackupSettings />);
    await waitFor(() => {
      expect(screen.getByText('Frequency')).toBeInTheDocument();
    });
    expect(screen.queryByText('Time of day')).not.toBeInTheDocument();
  });

  it('shows legacy bambuddy-backup-* file in the list', async () => {
    server.use(
      http.get('/api/v1/local-backup/backups', () =>
        HttpResponse.json([
          {
            filename: 'bambuddy-backup-20260101-000000.zip',
            size: 1024 * 1024,
            created_at: '2026-01-01T00:00:00+00:00',
          },
        ])
      ),
    );
    render(<GitBackupSettings />);
    await waitFor(() => {
      expect(screen.getByText('bambuddy-backup-20260101-000000.zip')).toBeInTheDocument();
    });
  });
});
