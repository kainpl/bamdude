/**
 * The Information page's tabs: which address opens which, what a click and a jump do to the history, what
 * each person's rights leave of the page, and what stays usable when a source does not answer. What the tabs
 * show is in SystemInfoPage.test.tsx.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { render } from '../utils';
import { SystemInfoPage } from '../../pages/SystemInfoPage';
import { api, supportApi, type DownloadJob } from '../../api/client';

vi.mock('../../utils/nativeDownload', () => ({ startNativeDownload: vi.fn() }));

const READY = { state: 'ready', reason: null };
const INFO = {
  app: { version: '1.2.3', base_dir: '/', archive_dir: '/', started_at: '2026-12-01T00:00:00Z', uptime_seconds: 7200, uptime_formatted: '2h' },
  database: {
    archives: 1, archives_completed: 1, archives_failed: 0, archives_printing: 0, printers: 3, filaments: 0, projects: 0,
    smart_plugs: 0, total_print_time_seconds: 0, total_print_time_formatted: '0', total_filament_grams: 0, total_filament_kg: 0,
  },
  printers: { total: 3, connected: 1, connected_list: [{ id: 1, name: 'Alpha', state: 'RUNNING', model: 'X1C' }] },
  storage: {
    archive_size_bytes: 1, archive_size_formatted: '1 GB', database_size_bytes: 1, database_size_formatted: '1 MB', disk_total_bytes: 100,
    disk_total_formatted: '100 GB', disk_used_bytes: 50, disk_used_formatted: '50 GB', disk_free_bytes: 50, disk_free_formatted: '50 GB',
    disk_percent_used: 50,
  },
  system: {
    platform: 'Linux', platform_release: '6', platform_version: '1', architecture: 'x86_64', hostname: 'farm', python_version: '3.12',
    uptime_seconds: 86400, uptime_formatted: '1d', boot_time: '2026-12-01T00:00:00',
  },
  memory: { total_bytes: 2, total_formatted: '2 GB', available_bytes: 1, available_formatted: '1 GB', used_bytes: 1, used_formatted: '1 GB', percent_used: 50 },
  cpu: { count: null, count_logical: 8, percent: 10 },
  preview: { ...READY, error_type: null, runtime_dir: '/cache', recovery_required: false },
  camera_worker: { ...READY, restart_count: 0, next_retry_at: null },
  worker_broker: READY, analysis_worker: READY, library_file_worker: READY, assembly_worker: READY,
  part_render_worker: { ...READY, runtime: null, bundle: null, queue: null, last: null },
};
const CLEAN_HEALTH = {
  findings: [], scanned_entries: 10, log_available: true, summary: { total: 0, layer8: 0, environment: 0, bug: 0 }, print_state: null,
};
const withIssues = (count: number) => ({
  ...CLEAN_HEALTH,
  print_state: {
    by_code: { stale_header: count }, printers: [{ printer_id: 3, codes: ['stale_header'] }], checked_at: null, error: null,
    coverage: { cycle_complete: true, truncated: false, checked: 3 },
  },
});
const printer = (id: number, name: string, over = {}) => ({ id, name, model: 'X1C', ip_address: `10.0.0.${id}`, is_active: true, mqtt_recording: false, ...over });
const ISSUES = { issues: [], checked_at: '2026-12-01T00:00:00Z', next_cursor: null, truncated: false };

let permissions: string[] | null = null;

beforeEach(() => {
  vi.restoreAllMocks();
  permissions = null;
  vi.spyOn(api, 'getAuthStatus').mockResolvedValue({ requires_setup: false } as never);
  vi.spyOn(api, 'getCurrentUser').mockImplementation(async () =>
    ({ id: 1, username: 'u', is_admin: permissions === null, permissions: permissions ?? [], groups: [] }) as never);
  vi.spyOn(api, 'getSystemInfo').mockResolvedValue(INFO as never);
  vi.spyOn(api, 'getDatabaseHealth').mockResolvedValue({
    engine: 'SQLite', version: '3', mode: 'sqlite', size_bytes: 1, pool: null, sqlite: null, postgres: null, largest_tables: null,
    scans: null, probes_failed: [], instrumentation: { query_threshold_ms: 1, request_threshold_ms: 1, source: 'in_process', reason: null, reason_code: null, slowest: [] },
  } as never);
  vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ use_slicer_api: false } as never);
  vi.spyOn(api, 'getLibraryStats').mockResolvedValue({ total_files: 1, total_folders: 1, total_size_bytes: 1 } as never);
  vi.spyOn(api, 'getPrinters').mockResolvedValue([printer(1, 'Alpha'), printer(2, 'Beta'), printer(3, 'Gamma', { is_active: false })] as never);
  vi.spyOn(api, 'getZigbeeStatus').mockResolvedValue({ state: 'disabled', reason: null, coordinator: null, network: null, radio_changed: null });
  vi.spyOn(api, 'getZigbeeDevices').mockResolvedValue({ devices: [] });
  vi.spyOn(api, 'getSlicerHealth').mockResolvedValue({ healthy: true, url: 'http://s', version: '2' });
  vi.spyOn(api, 'getSystemHealth').mockResolvedValue(CLEAN_HEALTH as never);
  vi.spyOn(api, 'getPrintStateIssues').mockResolvedValue(ISSUES as never);
  vi.spyOn(api, 'getQueueLeftovers').mockResolvedValue({ groups: [], total: 0 } as never);
  vi.spyOn(supportApi, 'getDebugLoggingState').mockResolvedValue({ enabled: true, enabled_at: null, duration_seconds: 65 });
  vi.spyOn(supportApi, 'listSupportBundleJobs').mockResolvedValue({ jobs: [] });
  vi.spyOn(supportApi, 'listLogArchives').mockResolvedValue({ current: null, archives: [] });
});

function show(address = '/system') {
  window.history.pushState({}, '', address);
  return render(<SystemInfoPage />);
}
const tab = (name: RegExp) => screen.getByRole('tab', { name });
const openTab = () => screen.getByRole('tab', { selected: true }).textContent;

describe('addresses', () => {
  it.each([
    ['/system', 'Overview'],
    ['/system?tab=services', 'Services'],
    ['/system?tab=data', 'Data'],
    ['/system?tab=nonsense', 'Overview'],
    ['/system#print-state', 'Printers'],
    ['/system?tab=support#print-state-3-header-7', 'Printers'],
    ['/system#queue-leftovers', 'Printers'],
    // Not an address of ours, and no reason to lose the page.
    ['/system#%', 'Overview'],
  ])('%s opens %s', async (address, name) => {
    show(address);
    expect(openTab()).toBe(name);
  });

  it('a click replaces the address, drops the anchor and keeps the discrepancy it named', async () => {
    show('/system?printer_id=3&kind=header&target_id=7#print-state');
    const entries = window.history.length;
    fireEvent.click(tab(/^Data/));
    expect(window.location.search).toBe('?printer_id=3&kind=header&target_id=7&tab=data');
    expect(window.location.hash).toBe('');
    expect(window.history.length).toBe(entries);
    fireEvent.click(tab(/^Overview/));
    expect(window.location.search).toBe('?printer_id=3&kind=header&target_id=7');
  });

  it('a change of tab neither empties nor remounts the discrepancy panel', async () => {
    show('/system?printer_id=3&kind=header&target_id=7#print-state');
    const block = await waitFor(() => {
      const found = document.getElementById('print-state');
      expect(found).not.toBeNull();
      return found!;
    });
    fireEvent.click(tab(/^Data/));
    fireEvent.click(tab(/^Printers/));
    expect(document.getElementById('print-state')).toBe(block);
    expect(api.getPrintStateIssues).toHaveBeenLastCalledWith(expect.objectContaining({ printer_id: 3, kind: 'header', target_id: 7 }));
  });

  it('a jump from «Needs attention» is a step Back undoes', async () => {
    vi.mocked(api.getSystemInfo).mockResolvedValue({ ...INFO, camera_worker: { state: 'unavailable', reason: 'x', restart_count: 1, next_retry_at: null } } as never);
    show();
    expect(await screen.findByText('Cameras: Unavailable')).toBeInTheDocument();
    fireEvent.click(within(screen.getByTestId('attention')).getByRole('button', { name: 'Services' }));
    expect(openTab()).toMatch(/^Services/);
    // The broken one is open already, the healthy ones are not.
    expect(screen.getByText('Cameras', { selector: 'button span' }).closest('button')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('3MF analysis', { selector: 'button span' }).closest('button')).toHaveAttribute('aria-expanded', 'false');
    act(() => window.history.back());
    await waitFor(() => expect(openTab()).toBe('Overview'));
  });
});

describe('an address that names a row', () => {
  const issue = {
    code: 'stale_header', kind: 'header', target_id: 7, printer_id: 3, printer_name: 'Gamma', item_id: null, archive_id: null, live_mode: 'idle',
    blocked_reasons: [], actions: [],
  };

  it('brings the row to the top and lets go when the person moves the page', async () => {
    const observed: (() => void)[] = [];
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { observed.push(callback); }
      observe() {}
      disconnect() { observed.length = 0; }
    });
    const placed: string[] = [];
    Element.prototype.scrollIntoView = function scrolled(this: Element) { placed.push(this.id); };
    vi.mocked(api.getPrintStateIssues).mockResolvedValue({ ...ISSUES, issues: [issue] } as never);
    try {
      show('/system?printer_id=3&kind=header&target_id=7#print-state');
      await waitFor(() => expect(document.getElementById('print-state-3-header-7')).not.toBeNull());
      // The table above has grown: the row is brought back.
      placed.length = 0;
      act(() => observed.forEach((callback) => callback()));
      expect(placed).toEqual(['print-state-3-header-7']);
      fireEvent.wheel(window);
      expect(observed).toEqual([]);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('the discrepancy panel', () => {
  const stale = {
    code: 'stale_header', kind: 'header', target_id: 7, printer_id: 3, printer_name: 'Gamma', item_id: null, archive_id: null,
    live_mode: 'idle', blocked_reasons: [], actions: [],
  };

  it('goes to the addressed row once, not after every read of the list', async () => {
    const placed: string[] = [];
    Element.prototype.scrollIntoView = function scrolled(this: Element) { placed.push(this.id); };
    vi.mocked(api.getPrintStateIssues).mockResolvedValue({ ...ISSUES, issues: [stale] } as never);
    // No anchor: the page itself holds nothing, only the panel moves.
    show('/system?tab=printers&printer_id=3&kind=header&target_id=7');
    await waitFor(() => expect(placed).toEqual(['print-state-3-header-7']));
    const panel = within(document.getElementById('print-state')!);
    // Held back, so that the panel really goes through «reading» and out of it again.
    let answer = () => {};
    vi.mocked(api.getPrintStateIssues).mockImplementation(() => new Promise((resolve) => {
      answer = () => resolve({ ...ISSUES, issues: [stale] } as never);
    }));
    const again = panel.getByRole('button', { name: 'Check again' });
    fireEvent.click(again);
    await waitFor(() => expect(again).toBeDisabled());
    answer();
    await waitFor(() => expect(again).toBeEnabled());
    expect(placed).toHaveLength(1);
  });
});

describe('needs attention', () => {
  it('says all is well only when everything was read', async () => {
    show();
    expect(await screen.findByText('Everything is working, nothing needs attention')).toBeInTheDocument();
  });

  it('a source that did not answer is named, and the green line is not there', async () => {
    vi.mocked(api.getDatabaseHealth).mockRejectedValue(new Error('500'));
    show();
    expect(await screen.findByText('Could not check: database')).toBeInTheDocument();
    expect(screen.queryByText(/Everything is working/)).not.toBeInTheDocument();
  });

  it('printers without a connection are told, not counted', async () => {
    show();
    expect(await screen.findByText('1 of 3 connected')).toBeInTheDocument();
    expect(await screen.findByText(/no connection: Beta, Gamma/)).toBeInTheDocument();
    expect(await screen.findByText(/Everything is working/)).toBeInTheDocument();
    expect(tab(/^Printers/)).toHaveAccessibleName('Printers');
  });

  it('counts the problems on their tab', async () => {
    vi.mocked(api.getSystemHealth).mockResolvedValue(withIssues(2) as never);
    show();
    expect(await screen.findByText('2 print-state problems')).toBeInTheDocument();
    expect(tab(/^Printers/)).toHaveAccessibleName(/2 problems/);
  });
});

describe('rights', () => {
  it('with system:read alone nothing is asked that could only answer 403', async () => {
    permissions = ['system:read'];
    show();
    expect(await screen.findByText('Everything is working, nothing needs attention')).toBeInTheDocument();
    for (const name of [/^Services/, /^Printers/, /^Data/, /^Support/]) fireEvent.click(tab(name));
    expect(await screen.findByText('Known problems')).toBeInTheDocument();
    for (const call of [api.getPrinters, api.getZigbeeStatus, api.getZigbeeDevices, api.getLibraryStats, api.getSlicerHealth,
      api.getPrintStateIssues, api.getQueueLeftovers, supportApi.getDebugLoggingState, supportApi.listSupportBundleJobs, supportApi.listLogArchives]) {
      expect(call).not.toHaveBeenCalled();
    }
    expect(screen.queryByText('Report a problem')).not.toBeInTheDocument();
    // The connected ones are still listed – with nothing to diagnose them by.
    expect(screen.getAllByTestId('info-printer')).toHaveLength(1);
    expect(screen.queryByRole('button', { name: /Diagnose/ })).not.toBeInTheDocument();
  });

  it('settings:read shows the logs and the bundle, but nothing that changes the server', async () => {
    permissions = ['system:read', 'settings:read'];
    vi.mocked(supportApi.listLogArchives).mockResolvedValue({
      current: null, archives: [{ filename: 'bamdude-2026-12-01.log', size_bytes: 1, mtime: '2026-12-01T00:00:00Z' }],
    });
    show('/system?tab=support');
    expect(await screen.findByText('bamdude-2026-12-01.log')).toBeInTheDocument();
    expect(await screen.findByText(/1m 5s/)).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Download' }).length).toBeGreaterThan(1);
    expect(screen.queryByRole('button', { name: 'Disable' })).not.toBeInTheDocument();
    expect(document.querySelector('[data-hint="Delete"]')).toBeNull();
  });
});

describe('slicers', () => {
  const offline = { healthy: false, url: 'http://b', error: 'refused' };
  const row = (name: string) => screen.getByText(name, { selector: 'button span' }).closest('button');

  it('one that does not answer beside one that does is told, not opened as a problem', async () => {
    vi.mocked(api.getUiPreferences).mockResolvedValue({ use_slicer_api: true } as never);
    vi.mocked(api.getSlicerHealth).mockImplementation(async (slicer) =>
      (slicer === 'orcaslicer' ? { healthy: true, url: 'http://s', version: '2' } : offline) as never);
    show('/system?tab=services');
    expect(await screen.findByText('Offline')).toBeInTheDocument();
    expect(row('Bambu Studio')).toHaveAttribute('aria-expanded', 'false');
  });

  it('when none answers, both are open', async () => {
    vi.mocked(api.getUiPreferences).mockResolvedValue({ use_slicer_api: true } as never);
    vi.mocked(api.getSlicerHealth).mockResolvedValue(offline as never);
    show('/system?tab=services');
    await waitFor(() => expect(screen.getAllByText('Offline')).toHaveLength(2));
    expect(row('OrcaSlicer')).toHaveAttribute('aria-expanded', 'true');
    expect(row('Bambu Studio')).toHaveAttribute('aria-expanded', 'true');
  });

  it('tells the slicer installed on this computer from a sidecar', async () => {
    vi.mocked(api.getUiPreferences).mockResolvedValue({ use_slicer_api: true } as never);
    vi.mocked(api.getSlicerHealth).mockImplementation(async (slicer) => (slicer === 'orcaslicer'
      ? { healthy: true, source: 'installed', url: null, state: 'ready', version: '2.5.4', restarts: 2, sidecar_version: '1.10.0', sidecar_node_version: '26.15.1' }
      : { healthy: false, source: 'installed', url: null, state: 'too_old', error: 'Update it.', restarts: 0 }) as never);
    show('/system?tab=services');
    expect(await screen.findByText('Version too old')).toBeInTheDocument();
    expect(screen.getAllByText('Installed on this computer').length).toBeGreaterThan(0);
    fireEvent.click(row('OrcaSlicer')!);
    expect(screen.getByText('Restarts: 2')).toBeInTheDocument();
    expect(screen.getByText('API 1.10.0 · Node.js 26.15.1')).toBeInTheDocument();
    expect(screen.queryByText(/^Address/)).not.toBeInTheDocument();
  });
});

describe('printers', () => {
  it('lists every printer, the ones without a connection first, and names maintenance', async () => {
    show('/system?tab=printers');
    await waitFor(() => expect(screen.getAllByTestId('info-printer')).toHaveLength(3));
    await waitFor(() => expect(screen.getAllByTestId('info-printer')[0]).toHaveTextContent('Beta'));
    const rows = screen.getAllByTestId('info-printer');
    expect(rows[0]).toHaveTextContent('Offline');
    expect(rows[1]).toHaveTextContent(/Gamma.*Maintenance/);
    expect(rows[2]).toHaveTextContent('Alpha');
    expect(within(rows[0]).getByRole('button', { name: 'Diagnose the connection of Beta' })).toBeInTheDocument();
  });

  it('a list that could not be read is not an empty farm', async () => {
    vi.mocked(api.getPrinters).mockRejectedValue(new Error('500'));
    vi.mocked(api.getSystemInfo).mockRejectedValue(new Error('500'));
    show('/system?tab=printers');
    expect(await screen.findByText('The printers could not be read.')).toBeInTheDocument();
    expect(screen.queryByText('No printers configured.')).not.toBeInTheDocument();
  });

  it('says so above the connected ones too: the others are missing from the table', async () => {
    vi.mocked(api.getPrinters).mockRejectedValue(new Error('500'));
    show('/system?tab=printers');
    expect(await screen.findByText('The printers could not be read.')).toBeInTheDocument();
    expect(await screen.findByText('Alpha')).toBeInTheDocument();
  });
});

describe('when the system figures do not come', () => {
  beforeEach(() => {
    vi.mocked(api.getSystemInfo).mockRejectedValue(new Error('500'));
  });

  it('the printers and the support tabs work', async () => {
    show('/system?tab=printers');
    await waitFor(() => expect(screen.getAllByTestId('info-printer')).toHaveLength(3));
    expect(screen.getAllByTestId('info-printer')[0]).toHaveTextContent('Unknown');
    expect(screen.queryByText('Failed to load system information')).not.toBeInTheDocument();
    fireEvent.click(tab(/^Support/));
    expect(await screen.findByText('Report a problem')).toBeInTheDocument();
  });

  it('the overview says so and Refresh asks again', async () => {
    show();
    expect(await screen.findByText('Failed to load system information')).toBeInTheDocument();
    vi.mocked(api.getSystemInfo).mockResolvedValue(INFO as never);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText('v1.2.3')).toBeInTheDocument();
  });
});

describe('refresh', () => {
  it('reads every source of the page again', async () => {
    vi.mocked(api.getUiPreferences).mockResolvedValue({ use_slicer_api: true } as never);
    show();
    await waitFor(() => expect(api.getSlicerHealth).toHaveBeenCalledTimes(2));
    await screen.findByText(/Everything is working/);
    const sources = [api.getSystemInfo, api.getDatabaseHealth, api.getLibraryStats, api.getPrinters, api.getZigbeeStatus,
      api.getZigbeeDevices, api.getSlicerHealth, api.getSystemHealth];
    const before = sources.map((call) => vi.mocked(call).mock.calls.length);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => sources.forEach((call, i) => expect(vi.mocked(call).mock.calls.length).toBeGreaterThan(before[i])));
  });
});

describe('the support bundle on the other tabs', () => {
  const job = (over: Partial<DownloadJob>): DownloadJob => ({
    job_id: 'j', kind: 'support', phase: 'preparing', as_zip: false, filename: 'b.zip', requested: 1, succeeded: 0, failed: 0, bytes_received: 0,
    bytes_expected: null, current: null, partial: false, failures: [], error: null, size: null, expires_in: null, ...over,
  });

  it('a ready one is said on every tab but its own, with the way to it', async () => {
    vi.mocked(supportApi.listSupportBundleJobs).mockResolvedValue({ jobs: [job({ phase: 'ready', succeeded: 1, size: 1 })] });
    show('/system?tab=data');
    const notice = await screen.findByText('The support bundle is ready');
    fireEvent.click(within(notice.closest('[role=status]') as HTMLElement).getByRole('button', { name: 'Support' }));
    expect(openTab()).toBe('Support');
    expect(screen.queryByText('The support bundle is ready')).not.toBeInTheDocument();
    expect(await screen.findByText(/b\.zip is ready/)).toBeInTheDocument();
  });

  it('a failed one is said too', async () => {
    vi.spyOn(supportApi, 'createSupportBundleJob').mockRejectedValue(new Error('no space'));
    show('/system?tab=support');
    const start = await screen.findByRole('button', { name: 'Download' });
    await waitFor(() => expect(start).toBeEnabled());
    fireEvent.click(start);
    expect(await screen.findByText('no space')).toBeInTheDocument();
    fireEvent.click(tab(/^Data/));
    const notice = screen.getByText('The support bundle was not built or not saved');
    // Read, it goes from every tab.
    fireEvent.click(within(notice.closest('[role=status]') as HTMLElement).getByRole('button', { name: 'Dismiss' }));
    expect(notice).not.toBeInTheDocument();
    fireEvent.click(tab(/^Overview/));
    expect(screen.queryByText('The support bundle was not built or not saved')).not.toBeInTheDocument();
  });

  it('one press lets go of a failed bundle and of a refused new start', async () => {
    vi.spyOn(supportApi, 'createSupportBundleJob')
      .mockResolvedValueOnce(job({ phase: 'failed', failed: 1 }))
      .mockRejectedValueOnce(new Error('no space'));
    show('/system?tab=support');
    const start = await screen.findByRole('button', { name: 'Download' });
    await waitFor(() => expect(start).toBeEnabled());
    fireEvent.click(start);
    fireEvent.click(tab(/^Data/));
    await screen.findByText('The support bundle was not built or not saved');
    fireEvent.click(tab(/^Support/));
    fireEvent.click(await screen.findByRole('button', { name: 'Download' }));
    expect(await screen.findByText('no space')).toBeInTheDocument();
    fireEvent.click(tab(/^Data/));
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByText('The support bundle was not built or not saved')).not.toBeInTheDocument();
  });
});

describe('one compact style', () => {
  it('the page and its parts know two text sizes below the title', () => {
    const src = join(process.cwd(), 'src');
    const folder = join(src, 'components', 'system-info');
    const files = [
      ...readdirSync(folder).filter((name) => name.endsWith('.tsx')).map((name) => join(folder, name)),
      join(src, 'pages', 'SystemInfoPage.tsx'),
      ...['LogViewer', 'LogArchivesPanel', 'PrintStateIssuesPanel', 'QueueLeftoversPanel', 'StepPreviewComponentRow']
        .map((name) => join(src, 'components', `${name}.tsx`)),
    ];
    expect(files.length).toBeGreaterThan(10);
    for (const file of files) {
      const code = readFileSync(file, 'utf8').replace(/<h1[\s\S]*?<\/h1>/, '');
      expect(code.match(/\btext-(?:base|lg|xl|\dxl|\[\d+px\])|\buppercase\b/g), file).toBeNull();
    }
  });
});
