/**
 * Tests for the SystemInfoPage component: what each of its tabs shows. The tabs themselves – addresses,
 * history, rights – are in SystemInfoTabs.test.tsx.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { render } from '../utils';
import { SystemInfoPage } from '../../pages/SystemInfoPage';
import { api, supportApi, type DownloadJob } from '../../api/client';
import { startNativeDownload } from '../../utils/nativeDownload';
import i18n from '../../i18n';

// Mock the API client
vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  api: {
    getAuthStatus: vi.fn().mockResolvedValue({ requires_setup: false }),
    getCurrentUser: vi.fn().mockResolvedValue({ id: 1, username: 'admin', is_admin: true, permissions: [], groups: [] }),
    getSystemInfo: vi.fn(),
    getDatabaseHealth: vi.fn(),
    getSettings: vi.fn().mockResolvedValue({}),
    getUiPreferences: vi.fn().mockResolvedValue({}),
    updateSettings: vi.fn().mockResolvedValue({}),
    // Defaults to disabled so the existing tests see the page they always saw:
    // the Zigbee section is absent unless an install actually uses Zigbee.
    getZigbeeStatus: vi.fn().mockResolvedValue({
      state: 'disabled',
      reason: null,
      coordinator: null,
      network: null,
      radio_changed: null,
    }),
    getZigbeeDevices: vi.fn().mockResolvedValue({ devices: [] }),
    getPrinters: vi.fn().mockResolvedValue([]),
    getLibraryStats: vi.fn().mockResolvedValue({ total_files: 12, total_folders: 3, total_size_bytes: 1048576 }),
    getSystemHealth: vi.fn().mockResolvedValue({ findings: [], scanned_entries: 10, log_available: true }),
    getSlicerHealth: vi.fn(),
    getPrintStateIssues: vi.fn().mockReturnValue(new Promise(() => {})),
    getQueueLeftovers: vi.fn().mockReturnValue(new Promise(() => {})),
  },
  supportApi: {
    getDebugLoggingState: vi.fn().mockResolvedValue({ enabled: false, enabled_at: null, duration_seconds: null }),
    setDebugLogging: vi.fn().mockResolvedValue({ enabled: true, enabled_at: new Date().toISOString(), duration_seconds: 0 }),
    createSupportBundleJob: vi.fn(),
    listSupportBundleJobs: vi.fn().mockResolvedValue({ jobs: [] }),
    getSupportBundleJob: vi.fn(),
    cancelSupportBundleJob: vi.fn(),
    mintSupportBundleUrl: vi.fn(),
  },
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
  DOWNLOAD_JOB_TERMINAL: ['ready', 'failed', 'cancelled', 'expired'],
}));

vi.mock('../../utils/nativeDownload', () => ({ startNativeDownload: vi.fn() }));

/** GET /system/database — a healthy bundled PostgreSQL with one slow query. */
const mockDbHealth = {
  engine: 'PostgreSQL',
  version: '18.6',
  mode: 'embedded' as const,
  size_bytes: 734_003_200,
  pool: {
    dialect: 'postgresql',
    config: {},
    current_size: 20,
    checked_out: 3,
    checked_in: 17,
    overflow: 0,
  },
  instrumentation: {
    query_threshold_ms: 500,
    request_threshold_ms: 3000,
    source: 'pg_stat_statements' as const,
    reason: null,
    reason_code: null,
    slowest: [
      { statement: 'SELECT * FROM print_archives WHERE printer_id = $1', count: 42, total_ms: 51_200, mean_ms: 1219 },
    ],
  },
  sqlite: null,
  postgres: {
    connections: { used: 12, max: 200 },
    cache_hit_ratio: 0.9932,
    commits: 100,
    rollbacks: 1,
    deadlocks: 0,
    temp_files: 0,
    temp_bytes: 0,
  },
  largest_tables: [
    { table: 'print_archives', bytes: 512_000_000, rows: 184_320 },
    { table: 'spool_usage_history', bytes: 96_000_000, rows: 902_100 },
  ],
  scans: [{ table: 'print_archives', seq_scan: 41_200, idx_scan: 12 }],
  probes_failed: [],
};

type InfoTab = 'overview' | 'services' | 'printers' | 'data' | 'support';
/** Opens the page on a tab, by its address. */
function show(tab: InfoTab = 'overview') {
  window.history.pushState({}, '', tab === 'overview' ? '/system' : `/system?tab=${tab}`);
  return render(<SystemInfoPage />);
}
/** A service's row, by the name on it. */
const serviceRow = async (name: string) =>
  (await screen.findByText(name, { selector: 'button span' })).closest('button')!.parentElement!;
/** A row that is closed because nothing is wrong with it, opened. */
const openedRow = async (name: string) => {
  const row = await serviceRow(name);
  fireEvent.click(within(row).getByRole('button', { expanded: false }));
  return row;
};
const cardOf = async (heading: string) => (await screen.findByRole('heading', { name: heading })).closest('div.p-4') as HTMLElement;

const READY = { state: 'ready', reason: null };

// Mock system info response: everything works
const mockSystemInfo = {
  app: {
    version: '0.1.5b',
    base_dir: '/opt/bamdude',
    archive_dir: '/opt/bamdude/archives',
    started_at: '2024-12-11T02:00:00+00:00',
    uptime_seconds: 7200,
    uptime_formatted: '2h',
  },
  database: {
    archives: 150,
    archives_completed: 140,
    archives_failed: 8,
    archives_printing: 2,
    printers: 3,
    filaments: 25,
    projects: 5,
    smart_plugs: 2,
    total_print_time_seconds: 360000,
    total_print_time_formatted: '100h',
    total_filament_grams: 5000,
    total_filament_kg: 5.0,
  },
  printers: {
    total: 3,
    connected: 2,
    connected_list: [
      { id: 1, name: 'X1C-01', state: 'IDLE', model: 'X1C' },
      { id: 2, name: 'P1S-01', state: 'RUNNING', model: 'P1S' },
    ],
  },
  storage: {
    archive_size_bytes: 1073741824,
    archive_size_formatted: '1.0 GB',
    database_size_bytes: 10485760,
    database_size_formatted: '10.0 MB',
    disk_total_bytes: 107374182400,
    disk_total_formatted: '100.0 GB',
    disk_used_bytes: 53687091200,
    disk_used_formatted: '50.0 GB',
    disk_free_bytes: 53687091200,
    disk_free_formatted: '50.0 GB',
    disk_percent_used: 50.0,
  },
  system: {
    platform: 'Linux',
    platform_release: '5.15.0',
    platform_version: '#1 SMP',
    architecture: 'x86_64',
    hostname: 'bamdude-server',
    python_version: '3.11.0',
    uptime_seconds: 86400,
    uptime_formatted: '1d',
    boot_time: '2024-12-11T00:00:00',
  },
  memory: {
    total_bytes: 17179869184,
    total_formatted: '16.0 GB',
    available_bytes: 8589934592,
    available_formatted: '8.0 GB',
    used_bytes: 8589934592,
    used_formatted: '8.0 GB',
    percent_used: 50.0,
  },
  cpu: {
    count: 4,
    count_logical: 8,
    percent: 25.0,
  },
  preview: { ...READY, error_type: null, runtime_dir: '/cache', recovery_required: false },
  camera_worker: { ...READY, restart_count: 0, next_retry_at: null },
  worker_broker: READY,
  analysis_worker: READY,
  library_file_worker: READY,
  assembly_worker: READY,
  part_render_worker: { ...READY, runtime: null, bundle: null, queue: null, last: null },
};

describe('SystemInfoPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('shows recovery instructions and the safe runtime path without a repair button', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      preview: {
        state: 'unavailable', reason: 'recovery_required', error_type: 'RecoveryRequired',
        runtime_dir: '/data/.cache/preview-service', recovery_required: true,
      },
    } as never);
    show('services');
    expect(await screen.findByText('RecoveryRequired')).toBeInTheDocument();
    expect(screen.getByText('/data/.cache/preview-service')).toBeInTheDocument();
    expect(screen.getByText(/Do not delete the runtime marker blindly/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Preview troubleshooting and recovery' })).toHaveAttribute(
      'href', 'https://docs.bamdude.top/reference/troubleshooting/#local-preview-service',
    );
    expect(screen.queryByRole('button', { name: /recover|repair/i })).not.toBeInTheDocument();
  });

  it('renders a recovering worker separately from manual recovery', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      preview: {
        state: 'recovering', reason: 'circuit_open', error_type: null,
        runtime_dir: '/data/.cache/preview-service', recovery_required: false,
      },
    } as never);
    show('services');
    expect(within(await serviceRow('Model previews')).getByText('Restarting')).toBeInTheDocument();
    expect(screen.getByText(/automatic restart is temporarily delayed/)).toBeInTheDocument();
    expect(screen.queryByText(/Do not delete the runtime marker blindly/)).not.toBeInTheDocument();
  });

  it('does not display recovery advice for a healthy service', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      preview: { state: 'ready', reason: null, error_type: null, runtime_dir: '/cache', recovery_required: false },
    } as never);
    show('services');
    await openedRow('Model previews');
    expect(screen.getByText(/Printing and existing thumbnails are unaffected/)).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Preview troubleshooting and recovery' })).not.toBeInTheDocument();
  });

  it('shows camera retry time and a separate analysis outage without marking printing down', async () => {
    const nextRetry = '2026-09-24T12:34:00+00:00';
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      camera_worker: {
        state: 'recovering', reason: 'CameraWorkerUnavailable', restart_count: 2,
        next_retry_at: nextRetry,
      },
      analysis_worker: { state: 'unavailable', reason: 'worker_restarting' },
    } as never);
    show('services');
    expect(await screen.findByText('Cameras')).toBeInTheDocument();
    expect(screen.getByText('CameraWorkerUnavailable')).toBeInTheDocument();
    expect(screen.getByText(`Next retry: ${new Date(nextRetry).toLocaleTimeString()}`)).toBeInTheDocument();
    expect(screen.getByText('3MF analysis')).toBeInTheDocument();
    expect(screen.getByText('worker_restarting')).toBeInTheDocument();
    expect(screen.getByText(/Unrelated printing and queues remain available/)).toBeInTheDocument();
  });

  it('localizes the independent camera and analysis worker panels', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      camera_worker: { state: 'ready', reason: null, restart_count: 0, next_retry_at: null },
      analysis_worker: { state: 'ready', reason: null },
    } as never);
    await i18n.changeLanguage('uk');
    const view = show('services');
    try {
      expect(await screen.findByText('Камери')).toBeInTheDocument();
      expect(screen.getByText('Аналіз 3MF')).toBeInTheDocument();
    } finally {
      view.unmount();
      await i18n.changeLanguage('en');
    }
  });

  it('shows a lost worker broker and the assembly worker beside the library file worker, reasons as raw codes', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      worker_broker: { state: 'unavailable', reason: 'disconnected' },
      assembly_worker: { state: 'unavailable', reason: 'not_started' },
      library_file_worker: { state: 'unavailable', reason: 'broker_disconnected' },
    } as never);
    show('services');
    const broker = await serviceRow('Worker broker');
    expect(within(broker).getByText('Unavailable')).toBeInTheDocument();
    expect(within(broker).getByText('disconnected')).toBeInTheDocument();
    expect(within(broker).getByText(/BamDude restarts it and the services with it/)).toBeInTheDocument();
    // The broker is the one cause: what stands on it stays closed, and says the same when it is opened.
    const assembly = await openedRow('Project assembly');
    expect(within(assembly).getByText('not_started')).toBeInTheDocument();
    const library = await openedRow('Library files');
    expect(within(library).getByText('broker_disconnected')).toBeInTheDocument();
  });

  it('background services are three blocks: the worker broker, the workers, the STEP component', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo, step_preview: { install_kind: 'docker', choice: 'none', bundle: 'installed' },
    } as never);
    show('services');
    const broker = await serviceRow('Worker broker');
    const names = ['Model previews', 'Cameras', '3MF analysis', 'Project assembly', 'Library files', 'Part thumbnails'];
    const workers = await Promise.all(names.map((name) => serviceRow(name)));
    const step = await serviceRow('STEP preview component');
    const block = workers[0].parentElement!;
    expect([...block.children]).toEqual(workers);
    expect([...block.parentElement!.children]).toEqual([broker.parentElement, block, step.parentElement]);
  });

  it('renders broker restarts, next attempt and blocked members', async () => {
    const next = '2026-12-19T10:00:00+00:00';
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      worker_broker: {
        state: 'unavailable', reason: 'restarting', restarts: 2, last_lost_at: null, blocked: ['assembly'],
        attempt: 1, next_attempt_at: next, waiting_for: null,
      },
    } as never);
    show('services');
    const broker = await serviceRow('Worker broker');
    expect(within(broker).getByText('restarting')).toBeInTheDocument();
    expect(within(broker).getByText(/Restarts since BamDude started: 2/)).toBeInTheDocument();
    expect(within(broker).getByText(new RegExp(`Next attempt: ${new Date(next).toLocaleTimeString()}`))).toBeInTheDocument();
    expect(within(broker).getByText(/Stopped until BamDude restarts/)).toBeInTheDocument();
    expect(within(broker).getByText('assembly')).toBeInTheDocument();
  });

  it('a paused broker shows when it tries again, a blocked broker says so', async () => {
    const until = '2026-12-19T10:10:00+00:00';
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      worker_broker: { state: 'unavailable', reason: 'restart_paused', restarts: 0, blocked: [], until },
    } as never);
    const view = show('services');
    const paused = await serviceRow('Worker broker');
    expect(within(paused).getByText(new RegExp(`Paused until: ${new Date(until).toLocaleTimeString()}`))).toBeInTheDocument();
    expect(within(paused).queryByText(/Stopped until BamDude restarts/)).not.toBeInTheDocument();
    view.unmount();
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      worker_broker: { state: 'unavailable', reason: 'restart_blocked', restarts: 1, blocked: [], blocked_by: 'broker' },
    } as never);
    show('services');
    const blocked = await serviceRow('Worker broker');
    expect(within(blocked).getByText(/could not prove the old broker ended/)).toBeInTheDocument();
  });

  it('a ready broker shows no reason line', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      worker_broker: { state: 'ready', reason: null },
      assembly_worker: { state: 'ready', reason: null, jobs: {} },
    } as never);
    show('services');
    const broker = await openedRow('Worker broker');
    expect(within(broker).getByText('Available')).toBeInTheDocument();
    expect(within(broker).queryByText(/Status reason/)).not.toBeInTheDocument();
  });

  it('localizes the worker broker and assembly worker panels', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      worker_broker: { state: 'ready', reason: null },
      assembly_worker: { state: 'ready', reason: null },
    } as never);
    await i18n.changeLanguage('uk');
    const view = show('services');
    try {
      expect(await screen.findByText('Брокер воркерів')).toBeInTheDocument();
      expect(screen.getByText('Збирання проєктів')).toBeInTheDocument();
    } finally {
      view.unmount();
      await i18n.changeLanguage('en');
    }
  });

  it('shows the part thumbnail worker with its queue and last attempt', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      part_render_worker: {
        state: 'degraded',
        reason: 'no_runtime',
        runtime: null,
        bundle: null,
        queue: { pending: 3, failed: 1 },
        last: { outcome: 'done', elapsed_ms: 2500 },
      },
    } as never);
    show('services');
    await openedRow('Part thumbnails');
    expect(screen.getByText('Fallback only')).toBeInTheDocument();
    expect(screen.getByText('no_runtime')).toBeInTheDocument();
    expect(screen.getByText('Queue: 3 waiting, 1 failed')).toBeInTheDocument();
    expect(screen.getByText('Last attempt: done in 2.5 s')).toBeInTheDocument();
  });

  it('names the last part thumbnail outcome in the reader\'s language', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      part_render_worker: {
        state: 'ready',
        reason: null,
        runtime: null,
        bundle: null,
        queue: null,
        last: { outcome: 'invalid_output', elapsed_ms: 1200 },
      },
    } as never);
    await i18n.changeLanguage('uk');
    const view = show('services');
    try {
      await openedRow('Мініатюри деталей');
      expect(await screen.findByText('Остання спроба: хибний результат за 1.2 с')).toBeInTheDocument();
    } finally {
      view.unmount();
      await i18n.changeLanguage('en');
    }
  });

  const partRenderPanel = () => serviceRow('Part thumbnails');

  it('explains why the part thumbnail worker is down, keeps the code and links its troubleshooting (spec §13, plan E7 D1)', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      part_render_worker: {
        state: 'unavailable',
        reason: 'runtime_failed',
        runtime: { version: 'v24.17.0', pinned_at: '2026-10-07' },
        bundle: null,
        queue: { pending: 4, failed: 0 },
        last: null,
      },
    } as never);
    show('services');
    const panel = await partRenderPanel();
    expect(within(panel).getByText(/is installed but does not start/)).toBeInTheDocument();
    expect(within(panel).getByText('runtime_failed')).toBeInTheDocument();
    expect(within(panel).getByRole('link', { name: 'Part thumbnail troubleshooting' })).toHaveAttribute(
      'href',
      'https://docs.bamdude.top/reference/troubleshooting/#part-thumbnail-worker',
    );
  });

  it('a reason it has no sentence for shows the code alone, never a blank line (plan E7 D1)', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      part_render_worker: { state: 'unavailable', reason: 'brand_new_reason', runtime: null, bundle: null, queue: null, last: null },
    } as never);
    show('services');
    const panel = await partRenderPanel();
    expect(within(panel).getByText('brand_new_reason')).toBeInTheDocument();
    expect(within(panel).queryByText('system.partRenderWorker.reasons.brand_new_reason')).not.toBeInTheDocument();
  });

  it('a healthy worker shows no troubleshooting link (plan E7 D1)', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      part_render_worker: { state: 'ready', reason: null, runtime: null, bundle: null, queue: null, last: null },
    } as never);
    show('services');
    const panel = await openedRow('Part thumbnails');
    expect(within(panel).queryByRole('link', { name: 'Part thumbnail troubleshooting' })).not.toBeInTheDocument();
  });

  it('every reason the worker reports has a sentence in both languages (plan E7 D1)', () => {
    // the closed list part_render_runtime reports (health, the monitor, the not-started fallback)
    const reasons = [
      'ownership_uncertain', 'stopped', 'not_started', 'starting', 'startup_failed', 'broker_disconnected',
      'worker_restarting', 'circuit_open', 'staging_full', 'runtime_missing', 'runtime_provisioning', 'runtime_failed',
      'bundle_mismatch', 'no_runtime', 'broker_restarting', 'broker_restart_blocked',
    ];
    for (const lng of ['en', 'uk']) {
      for (const reason of reasons) {
        expect(i18n.exists(`system.partRenderWorker.reasons.${reason}`, { lng }), `${lng} ${reason}`).toBe(true);
      }
    }
  });

  it('uses the Ukrainian recovery text and matching documentation page', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      preview: {
        state: 'unavailable', reason: 'recovery_required', error_type: 'RecoveryRequired',
        runtime_dir: '/cache', recovery_required: true,
      },
    } as never);
    await i18n.changeLanguage('uk');
    const view = show('services');
    try {
      expect(await screen.findByText('Превʼю моделей')).toBeInTheDocument();
      expect(screen.getByText(/Не видаляйте маркер середовища навмання/)).toBeInTheDocument();
      expect(screen.getByRole('link', { name: 'Діагностика та відновлення прев’ю' })).toHaveAttribute(
        'href', 'https://docs.bamdude.top/uk/reference/troubleshooting/#local-preview-service',
      );
    } finally {
      view.unmount();
      await i18n.changeLanguage('en');
    }
  });

  it('links the Ukrainian troubleshooting page for the part thumbnail worker (plan E7 D1)', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({
      ...mockSystemInfo,
      part_render_worker: { state: 'degraded', reason: 'no_runtime', runtime: null, bundle: null, queue: null, last: null },
    } as never);
    await i18n.changeLanguage('uk');
    const view = show('services');
    try {
      const panel = await openedRow('Мініатюри деталей');
      expect(within(panel).getByRole('link', { name: 'Діагностика мініатюр деталей' })).toHaveAttribute(
        'href',
        'https://docs.bamdude.top/uk/reference/troubleshooting/#part-thumbnail-worker',
      );
    } finally {
      view.unmount();
      await i18n.changeLanguage('en');
    }
  });

  it('renders loading state initially', async () => {
    // Make the API call never resolve to test loading state
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockImplementation(
      () => new Promise(() => {})
    );

    show();

    // Should show loading spinner
    expect(document.querySelector('.animate-spin')).toBeInTheDocument();
  });

  it('renders system info when data loads', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(mockSystemInfo);

    show();

    // ⚠️ Waits for a NUMBER, not for the title. The title is drawn before the
    // query resolves now — that is the point of the split — so waiting on it
    // returns immediately and the assertion below would race the data it needs.
    expect(await screen.findByText('v0.1.5b')).toBeInTheDocument();
    expect(screen.getByText('System Information')).toBeInTheDocument();
  });

  it('displays application section', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(mockSystemInfo);

    show();

    await waitFor(() => {
      expect(screen.getByText('v0.1.5b')).toBeInTheDocument();
    });

    // BamDude's own time and the machine's stand apart, each with its start.
    const app = within(await cardOf('BamDude'));
    expect(app.getByText('v0.1.5b')).toBeInTheDocument();
    expect(app.getByText('Uptime').nextSibling).toHaveTextContent('2h 0m');
    expect(app.getByText('Started').nextSibling).toHaveTextContent('2024');
    const server = within(await cardOf('Server'));
    expect(server.getByText('bamdude-server')).toBeInTheDocument();
    expect(server.getByText('Uptime').nextSibling).toHaveTextContent('1d 0h');
    expect(server.getByText('Started').nextSibling).toHaveTextContent('2024');
  });

  it('displays database statistics', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(mockSystemInfo);

    show();

    await waitFor(() => {
      expect(screen.getByText('Farm in figures')).toBeInTheDocument();
    });

    // Check archive counts
    expect(screen.getByText('150')).toBeInTheDocument(); // Total archives
    expect(screen.getByText('140')).toBeInTheDocument(); // Completed
    expect(screen.getByText('8')).toBeInTheDocument(); // Failed
    // Every other figure the page carried.
    for (const [label, value] of [
      ['Printing', '2'], ['Printers', '3'], ['Filaments', '25'], ['Projects', '5'], ['Smart Plugs', '2'],
      ['Total Print Time', '4d 4h'], ['Total Filament Used', '5kg'], ['Total Filament Used', '5,000g'],
    ]) {
      expect(screen.getByText(label, { selector: 'dt' }).nextSibling).toHaveTextContent(value);
    }
  });

  it('displays connected printers', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(mockSystemInfo);

    show('printers');

    await waitFor(() => {
      expect(screen.getByText('2 of 3 connected')).toBeInTheDocument();
    });

    // Check connected printer names
    expect(screen.getByText('X1C-01')).toBeInTheDocument();
    expect(screen.getByText('P1S-01')).toBeInTheDocument();

    // Check printer states
    expect(screen.getByText(i18n.t('monitor.rawStates.IDLE'))).toBeInTheDocument();
    expect(screen.getByText(i18n.t('monitor.rawStates.RUNNING'))).toBeInTheDocument();
  });

  it('displays storage information', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(mockSystemInfo);

    show('data');

    await waitFor(() => {
      expect(screen.getByText('Disk')).toBeInTheDocument();
    });

    expect(screen.getByText('1.0 GB')).toBeInTheDocument(); // Archive size
    expect(screen.getByText('10.0 MB')).toBeInTheDocument(); // Database size
  });

  it('displays memory usage', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(mockSystemInfo);

    show();

    await waitFor(() => {
      expect(screen.getByText('Memory')).toBeInTheDocument();
    });

    expect(screen.getByText('8.0 GB available')).toBeInTheDocument();
  });

  it('displays CPU information', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(mockSystemInfo);

    show();

    await waitFor(() => {
      expect(screen.getByText('CPU')).toBeInTheDocument();
    });

    expect(screen.getByText('cores: 4, threads: 8')).toBeInTheDocument();
    expect(screen.getByText('25%')).toBeInTheDocument(); // CPU usage
  });

  it('displays system details', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(mockSystemInfo);

    show();

    await waitFor(() => {
      expect(screen.getByText('Server')).toBeInTheDocument();
    });

    expect(screen.getByText('Linux 5.15.0')).toBeInTheDocument();
    expect(screen.getByText('x86_64')).toBeInTheDocument();
    expect(screen.getByText('3.11.0')).toBeInTheDocument(); // Python version
  });

  it('shows error state when data fails to load', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(null);

    show();

    await waitFor(() => {
      expect(screen.getByText(/failed to load/i)).toBeInTheDocument();
    });
  });

  it('shows no printers message when none connected', async () => {
    // Who may read the printers' list sees them all, offline; this is the page without that right.
    vi.mocked(api.getCurrentUser).mockResolvedValueOnce({
      id: 2, username: 'viewer', is_admin: false, permissions: ['system:read'], groups: [],
    } as never);
    const noConnectedPrinters = {
      ...mockSystemInfo,
      printers: {
        total: 3,
        connected: 0,
        connected_list: [],
      },
    };

    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(noConnectedPrinters);

    show('printers');

    await waitFor(() => {
      expect(screen.getByText(/no printers connected/i)).toBeInTheDocument();
    });
  });

  it('has refresh button', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(mockSystemInfo);

    show();

    await waitFor(() => {
      expect(screen.getAllByText('Refresh').length).toBeGreaterThan(0);
    });
  });

  it('applies warning color for high disk usage', async () => {
    const highDiskUsage = {
      ...mockSystemInfo,
      storage: {
        ...mockSystemInfo.storage,
        disk_percent_used: 80,
      },
    };

    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(highDiskUsage);

    show('data');

    await waitFor(() => {
      expect(screen.getByText('Disk')).toBeInTheDocument();
    });

    // The progress bar should have yellow color for 75-90% usage
    const progressBars = document.querySelectorAll('[class*="bg-yellow"]');
    expect(progressBars.length).toBeGreaterThan(0);
  });

  it('displays extended privacy disclosure items', async () => {
    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(mockSystemInfo);

    show('support');

    await waitFor(() => {
      expect(screen.getByText("What's in the support bundle?")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByText("What's in the support bundle?"));

    // Original items
    expect(screen.getByText(/App version and debug mode/)).toBeInTheDocument();
    expect(screen.getByText(/Debug logs \(sanitized\)/)).toBeInTheDocument();

    // New diagnostic items
    expect(screen.getByText(/Printer connectivity and firmware versions/)).toBeInTheDocument();
    expect(screen.getByText(/Integration status \(Spoolman, MQTT, HA\)/)).toBeInTheDocument();
    expect(screen.getByText(/Network interfaces \(subnets only\)/)).toBeInTheDocument();
    expect(screen.getByText(/Python package versions/)).toBeInTheDocument();
    expect(screen.getByText(/Database health checks/)).toBeInTheDocument();
    expect(screen.getByText(/Docker environment details/)).toBeInTheDocument();
    for (let n = 1; n <= 12; n += 1) expect(screen.getByText(i18n.t(`support.collectItem${n}`))).toBeInTheDocument();
    for (let n = 1; n <= 7; n += 1) expect(screen.getByText(i18n.t(`support.notItem${n}`))).toBeInTheDocument();
    expect(screen.getByText(i18n.t('support.privacyNote'))).toBeInTheDocument();
  });

  it('applies danger color for critical disk usage', async () => {
    const criticalDiskUsage = {
      ...mockSystemInfo,
      storage: {
        ...mockSystemInfo.storage,
        disk_percent_used: 95,
      },
    };

    (api.getSystemInfo as ReturnType<typeof vi.fn>).mockResolvedValue(criticalDiskUsage);

    show('data');

    await waitFor(() => {
      expect(screen.getByText('Disk')).toBeInTheDocument();
    });

    // The progress bar should have red color for >90% usage
    const progressBars = document.querySelectorAll('[class*="bg-red"]');
    expect(progressBars.length).toBeGreaterThan(0);
  });
});

describe('SystemInfoPage Zigbee diagnostics', () => {
  /**
   * The coordinator belongs on a diagnostics page for the same reason the
   * attribute dump exists: when readings look wrong, the first questions are
   * which dongle is answering and on which network. Both were unreachable
   * outside the settings tab.
   */
  beforeEach(() => {
    vi.mocked(api.getSystemInfo).mockResolvedValue(mockSystemInfo as never);
    vi.mocked(api.getDatabaseHealth).mockResolvedValue(mockDbHealth);
  });

  it('shows the radio identity when the coordinator is up', async () => {
    vi.mocked(api.getZigbeeStatus).mockResolvedValue({
      state: 'up',
      reason: null,
      coordinator: {
        ieee: '34:8d:13:ff:fe:11:e4:6f',
        nwk: 0,
        model: 'Dongle-M',
        manufacturer: 'SONOFF',
        version: '7.4.5.0',
      },
      network: { channel: 25, pan_id: 30710 },
      radio_changed: null,
    });
    vi.mocked(api.getZigbeeDevices).mockResolvedValue({ devices: [] });

    show('services');

    const row = await openedRow('Zigbee Coordinator');
    expect(within(row).getByText('34:8d:13:ff:fe:11:e4:6f')).toBeInTheDocument();
    expect(within(row).getByText(/SONOFF Dongle-M, v7\.4\.5\.0/)).toBeInTheDocument();
    expect(within(row).getByText(/25, PAN: 30710/)).toBeInTheDocument();
    expect(within(row).getByText('Paired Devices: 0')).toBeInTheDocument();
  });

  it('shows the failure reason verbatim when it is down', async () => {
    vi.mocked(api.getZigbeeStatus).mockResolvedValue({
      state: 'error',
      reason: 'TransientConnectionError',
      coordinator: null,
      network: null,
      radio_changed: null,
    });
    vi.mocked(api.getZigbeeDevices).mockResolvedValue({ devices: [] });

    show('services');

    expect(await screen.findByText('TransientConnectionError')).toBeInTheDocument();
  });

  it('omits the whole section when Zigbee is disabled', async () => {
    vi.mocked(api.getZigbeeStatus).mockResolvedValue({
      state: 'disabled',
      reason: null,
      coordinator: null,
      network: null,
      radio_changed: null,
    });
    vi.mocked(api.getZigbeeDevices).mockResolvedValue({ devices: [] });

    show('services');

    // A diagnostics page should not carry a permanent entry about a feature the
    // install does not use.
    await screen.findByText('Background services');
    expect(screen.queryByText(/zigbee/i)).not.toBeInTheDocument();
  });

  describe('database health', () => {
    it('shows the engine, the mode and the pool', async () => {
      show('data');

      expect(await screen.findByText('PostgreSQL 18.6')).toBeInTheDocument();
      // ⚠️ The mode is not the dialect: DATABASE_URL=embedded reaches the engine
      // as a postgresql:// URL, so this line is the only place the difference
      // between "BamDude runs it" and "somebody else does" is visible.
      expect(screen.getByText(/run by BamDude/i)).toBeInTheDocument();
      expect(screen.getByText('3 / 20')).toBeInTheDocument();
      expect(screen.getByText('99.3%')).toBeInTheDocument();
    });

    it('lists the slowest statements', async () => {
      show('data');
      expect(
        await screen.findByText('SELECT * FROM print_archives WHERE printer_id = $1'),
      ).toBeInTheDocument();
    });

    it('says instrumentation is off instead of showing an empty table', async () => {
      vi.mocked(api.getDatabaseHealth).mockResolvedValue({
        ...mockDbHealth,
        instrumentation: {
          query_threshold_ms: 0,
          request_threshold_ms: 0,
          source: 'in_process' as const,
          reason: 'Slow-query logging is off. Set slow_query_ms in Settings to start collecting.',
          reason_code: 'off' as const,
          slowest: [],
        },
      });
      show('data');
      expect(await screen.findByText(i18n.t('system.noStatements.off'))).toBeInTheDocument();
    });

    it('shows what PostgreSQL knows about where its space went', async () => {
      // The same question pgAdmin answers, and the reason the size figure had
      // to stop being a file stat.
      show('data');

      expect(await screen.findByText('print_archives')).toBeInTheDocument();
      expect(screen.getByText('488.3 MB')).toBeInTheDocument();
      // Sequential scans beside index scans: the shape that wants an index.
      // Tolerant of the runtime's thousands separator, which is not what
      // this test is about.
      expect(screen.getByText(/41.200\s*\/\s*12/)).toBeInTheDocument();
    });

    it('names the probes that could not be read', async () => {
      vi.mocked(api.getDatabaseHealth).mockResolvedValue({
        ...mockDbHealth,
        size_bytes: null,
        probes_failed: ['size_bytes'],
      });
      show('data');
      expect(await screen.findByText(/size_bytes/)).toBeInTheDocument();
    });
  });
});

describe('SystemInfoPage support bundle', () => {
  /**
   * A day of DEBUG log takes minutes to pack; one request held open that long
   * is cut by a reverse proxy (a 504, nothing saved). The page starts a job on
   * the server, follows it, and hands the finished ZIP to the browser's own
   * download — the file never passes through JavaScript.
   */
  const job = (over: Partial<DownloadJob> = {}): DownloadJob => ({
    job_id: 'job-1',
    kind: 'support',
    phase: 'preparing',
    as_zip: false,
    filename: 'bamdude-support-20261205-120000.zip',
    requested: 1,
    succeeded: 0,
    failed: 0,
    bytes_received: 0,
    bytes_expected: null,
    current: null,
    partial: false,
    failures: [],
    error: null,
    size: null,
    expires_in: null,
    ...over,
  });

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getSystemInfo).mockResolvedValue(mockSystemInfo as never);
    vi.mocked(api.getDatabaseHealth).mockResolvedValue(mockDbHealth);
    vi.mocked(supportApi.getDebugLoggingState).mockResolvedValue({
      enabled: true,
      enabled_at: new Date().toISOString(),
      duration_seconds: 60,
    });
    vi.mocked(supportApi.listSupportBundleJobs).mockResolvedValue({ jobs: [] });
  });

  it('builds the bundle as a job and saves it through a one-time URL', async () => {
    vi.mocked(supportApi.createSupportBundleJob).mockResolvedValue(job());
    vi.mocked(supportApi.getSupportBundleJob).mockResolvedValue(job({ phase: 'ready', succeeded: 1, size: 2048 }));
    vi.mocked(supportApi.mintSupportBundleUrl).mockResolvedValue({ url: '/api/v1/media-downloads/g/x.zip', expires_in: 60 });

    show('support');
    const button = await screen.findByRole('button', { name: 'Download' });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);

    await waitFor(() => expect(startNativeDownload).toHaveBeenCalledWith('/api/v1/media-downloads/g/x.zip'), {
      timeout: 3000,
    });
    expect(supportApi.createSupportBundleJob).toHaveBeenCalledWith([]);
    expect(supportApi.mintSupportBundleUrl).toHaveBeenCalledWith('job-1', false);
  });

  it('finds a bundle built while the page was closed, without saving it by itself', async () => {
    vi.mocked(supportApi.listSupportBundleJobs).mockResolvedValue({
      jobs: [job({ phase: 'ready', succeeded: 1, size: 2048 })],
    });

    show('support');

    expect(await screen.findByText(/bamdude-support-20261205-120000\.zip is ready/)).toBeInTheDocument();
    expect(startNativeDownload).not.toHaveBeenCalled();
    expect(supportApi.mintSupportBundleUrl).not.toHaveBeenCalled();
  });

  it('says that the bundle could not be built, not that a printer did not answer', async () => {
    vi.mocked(supportApi.createSupportBundleJob).mockResolvedValue(job());
    vi.mocked(supportApi.getSupportBundleJob).mockResolvedValue(
      job({
        phase: 'failed',
        failed: 1,
        error: 'nothing_downloaded',
        failures: [{ name: 'bamdude-support-20261205-120000.zip', status: 'build_timeout' }],
      }),
    );

    show('support');
    const button = await screen.findByRole('button', { name: 'Download' });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);

    expect(await screen.findByText(/took too long to build/, {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.getByText('The support bundle was not built.')).toBeInTheDocument();
    expect(screen.queryByText(/could be read from the printer/)).not.toBeInTheDocument();
  });
});
