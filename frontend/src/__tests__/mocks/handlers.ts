/**
 * MSW request handlers for mocking API responses in tests.
 */

import { http, HttpResponse } from 'msw';

import { PROVIDER_EVENTS } from '../fixtures/providerEvents';

// Sample data
const mockSmartPlugs = [
  {
    id: 1,
    name: 'Test Plug',
    ip_address: '192.168.1.100',
    printer_id: 1,
    enabled: true,
    auto_on: true,
    auto_off: true,
    off_delay_mode: 'time',
    off_delay_minutes: 5,
    off_temp_threshold: 70,
    off_temp_source: 'nozzle',
    off_bed_temp_threshold: 35,
    username: null,
    password: null,
    power_alert_enabled: false,
    power_alert_high: null,
    power_alert_low: null,
    power_alert_last_triggered: null,
    schedule_enabled: false,
    schedule_on_time: null,
    schedule_off_time: null,
    last_state: 'ON',
    last_checked: null,
    auto_off_executed: false,
    auto_off_pending: false,
    auto_off_pending_since: null,
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
  },
];

const mockNotificationProviders = [
  {
    id: 1,
    name: 'Test Webhook',
    provider_type: 'webhook',
    enabled: true,
    config: { webhook_url: 'http://test.local/webhook' },
    on_print_start: true,
    on_print_complete: true,
    on_print_failed: true,
    on_print_stopped: false,
    on_print_progress: false,
    on_printer_offline: false,
    on_printer_error: false,
    on_filament_low: false,
    on_maintenance_due: false,
    on_ams_humidity_high: false,
    on_ams_temperature_high: false,
    on_ams_ht_humidity_high: false,
    on_ams_ht_temperature_high: false,
    quiet_hours_enabled: false,
    quiet_hours_start: null,
    quiet_hours_end: null,
    attach_photo: true,
    daily_digest_enabled: false,
    daily_digest_time: null,
    printer_id: null,
    last_success: null,
    last_error: null,
    last_error_at: null,
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
  },
];

const mockPrinters = [
  {
    id: 1,
    name: 'Test Printer',
    serial_number: '00M09A000000000',
    ip_address: '192.168.1.200',
    is_active: true,
    model: 'X1C',
    nozzle_count: 1,
    location: null,
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
  },
];

export const handlers = [
  http.get('/api/v1/integrations/mcp/status', () => HttpResponse.json({ desired_enabled: false, state: 'disabled', reason: null, diagnostic_contract: 1, skill_contract: 1, registered_modules: ['base'] })),
  http.get('/api/v1/integrations/mcp/packages', () => HttpResponse.json({ package_version: 'test', packages: [{ id: 'skill', format: 'agent-skill-zip', available: true, reason: null }] })),
  http.get('*/api/v1/system/farm-startup', () => HttpResponse.json({
    state: 'running', boot_id: 'test', hold_id: null, reason: null, since: null, ready: true, can_resume: false,
  })),
  // Spec part-thumbnails §11.2: the part editor asks for its plate objects; a test that does not
  // care sees none, instead of a request that leaves for the network (`onUnhandledRequest: 'bypass'`).
  http.get('/api/v1/product-parts/:id/image-candidates', () => HttpResponse.json([])),
  // The overlay builder asks whether the installation has a logo; a test that does not care sees none.
  http.get('/api/v1/settings/overlay-logo/info', () => HttpResponse.json({ exists: false, revision: null })),
  // Spec procurement-stock-images R5: a `LivePartThumb` asks its picture apart. A test that does not
  // care gets no answer it could take as «no picture», so the view's own picture stays on screen.
  http.get('/api/v1/product-parts/images', () => HttpResponse.json({ detail: 'not mocked' }, { status: 503 })),
  // G10 D: the file manager and the archive's video dialog ask whether a download of theirs is
  // still running; a test that does not care sees none.
  http.get('/api/v1/printers/:id/files/download-jobs', () => HttpResponse.json({ jobs: [] })),
  // G02 N16: AutoQueue's filament override asks what is loaded and what the inventory holds; a test
  // that does not care sees nothing loaded and the farm's setting off.
  http.get('/api/v1/printers/available-filaments', () => HttpResponse.json([])),
  http.get('/api/v1/inventory/filament-stock', () => HttpResponse.json({ enabled: false, inventory_available: true, filaments: [] })),
  http.get('/api/v1/archives/:id/media-download-jobs', () => HttpResponse.json({ jobs: [] })),
  // The bug-report form asks what the install detects about itself; a test that does not care sees SQLite, no survey.
  http.get('/api/v1/bug-report/environment', () => HttpResponse.json({
    database_mode: 'sqlite',
    container: { in_container: false, runtime: null },
    os: { platform: 'Linux', release: '6.1', architecture: 'x86_64' },
    survey: null,
  })),
  // Every printer card asks whether OctoEverywhere is the farm's detector; a test that does not care sees it off.
  http.get('/api/v1/octoeverywhere/printer-status', () => HttpResponse.json({
    enabled: false, monitored_printers: null, per_printer: {}, last_error: null, last_error_code: null,
  })),
  // Every printer card, the print dialog and the slot picker read the external input names (#3874);
  // a test that does not care sees none named.
  http.get('/api/v1/printers/external-inputs/batch', ({ request }) =>
    HttpResponse.json(Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map((id) => [id, {}])))),
  // Scheduled drying: every printer card reads these two fleet-wide lists.
  http.get('/api/v1/scheduled-dryings', () => HttpResponse.json([])),
  http.get('/api/v1/firmware/batch', () => HttpResponse.json([])),
  http.get('/api/v1/drying-schedules', () => HttpResponse.json({ server_timezone: 'UTC', schedules: [] })),
  // The drying popover's plan (upstream #3892): answered at once so a popover
  // test that does not stub it falls back to the material preset without a
  // network wait.
  http.get('/api/v1/printers/:id/ams/:amsId/drying-plan', () => HttpResponse.json({ detail: 'Not stubbed' }, { status: 404 })),
  // Default successful routing fixture. Behaviour tests override this endpoint
  // with explicit backend verdicts; the mock does not implement a second solver.
  http.post('/api/v1/auto-queue/printer-routing-preview', async ({ request }) => {
    const data = await request.json() as { targets: { printer_id: number; plate_id: number; ams_mapping?: number[] }[] };
    return HttpResponse.json({ targets: data.targets.map(target => ({ ...target,
      status: 'compatible', mapping: target.ams_mapping ?? [0], reason: null,
    })) });
  }),
  http.post('/api/v1/auto-queue/routing-preview', async ({ request }) => {
    const data = await request.json() as { plate_ids: number[] };
    return HttpResponse.json({ plates: data.plate_ids.map(id => ({
      requested_plate_id: id, plate_id: id || 1, model: 'X1C', status: 'ok', reason: null,
      filaments: [{ slot_id: 1, type: 'PLA', color: '#FFFFFF', nozzle_id: null, used_grams: 1 }],
      groups: [{ key: 'X1C/1/present', model: 'X1C', nozzles: 1, ams: 'present',
        total: 1, compatible: 1, incompatible: 0, unknown: 0, ready: 1, reasons: [] }],
    })) });
  }),
  // The «To do» list (G02 N15): the nav launcher asks it on every page; nothing to do by default.
  http.get('/api/v1/queue/todo', () => HttpResponse.json({ count: 0, groups: [] })),
  // ========================================================================
  // Smart Plugs
  // ========================================================================

  http.get('/api/v1/smart-plugs/', () => {
    return HttpResponse.json(mockSmartPlugs);
  }),

  // Before `:id`, which would otherwise read «meter-incidents» as a plug id.
  http.get('/api/v1/smart-plugs/meter-incidents', () => HttpResponse.json([])),

  http.get('/api/v1/smart-plugs/:id', ({ params }) => {
    const plug = mockSmartPlugs.find((p) => p.id === Number(params.id));
    if (!plug) {
      return new HttpResponse(null, { status: 404 });
    }
    return HttpResponse.json(plug);
  }),

  http.post('/api/v1/smart-plugs/', async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    const { id: _id, ...baseData } = mockSmartPlugs[0];
    const newPlug = {
      id: mockSmartPlugs.length + 1,
      ...baseData,
      ...body,
    };
    return HttpResponse.json(newPlug);
  }),

  http.patch('/api/v1/smart-plugs/:id', async ({ params, request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    const plug = mockSmartPlugs.find((p) => p.id === Number(params.id));
    if (!plug) {
      return new HttpResponse(null, { status: 404 });
    }
    return HttpResponse.json({ ...plug, ...body });
  }),

  http.delete('/api/v1/smart-plugs/:id', ({ params }) => {
    const index = mockSmartPlugs.findIndex((p) => p.id === Number(params.id));
    if (index === -1) {
      return new HttpResponse(null, { status: 404 });
    }
    return HttpResponse.json({ success: true });
  }),

  http.get('/api/v1/smart-plugs/:id/status', () => {
    return HttpResponse.json({
      state: 'ON',
      reachable: true,
      device_name: 'Test Plug',
      energy: {
        power: 150.5,
        voltage: 120.0,
        current: 1.25,
        today: 2.5,
        total: 100.0,
      },
    });
  }),

  http.post('/api/v1/smart-plugs/:id/control', async ({ request }) => {
    const body = (await request.json()) as { action: string };
    return HttpResponse.json({
      success: true,
      action: body.action,
    });
  }),

  // ========================================================================
  // Notification Providers
  // ========================================================================

  // Declared before '/:id' for the same reason the backend declares it first:
  // otherwise 'events' is matched as a provider id.
  http.get('/api/v1/notifications/events', () => {
    return HttpResponse.json(PROVIDER_EVENTS);
  }),

  http.get('/api/v1/notifications/', () => {
    return HttpResponse.json(mockNotificationProviders);
  }),

  http.get('/api/v1/notifications/:id', ({ params }) => {
    const provider = mockNotificationProviders.find(
      (p) => p.id === Number(params.id)
    );
    if (!provider) {
      return new HttpResponse(null, { status: 404 });
    }
    return HttpResponse.json(provider);
  }),

  http.post('/api/v1/notifications/', async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    const { id: _id, ...baseData } = mockNotificationProviders[0];
    const newProvider = {
      id: mockNotificationProviders.length + 1,
      ...baseData,
      ...body,
    };
    return HttpResponse.json(newProvider);
  }),

  http.patch('/api/v1/notifications/:id', async ({ params, request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    const provider = mockNotificationProviders.find(
      (p) => p.id === Number(params.id)
    );
    if (!provider) {
      return new HttpResponse(null, { status: 404 });
    }
    return HttpResponse.json({ ...provider, ...body });
  }),

  http.delete('/api/v1/notifications/:id', ({ params }) => {
    const index = mockNotificationProviders.findIndex(
      (p) => p.id === Number(params.id)
    );
    if (index === -1) {
      return new HttpResponse(null, { status: 404 });
    }
    return HttpResponse.json({ success: true });
  }),

  http.post('/api/v1/notifications/:id/test', () => {
    return HttpResponse.json({
      success: true,
      message: 'Test notification sent',
    });
  }),

  // ========================================================================
  // Printers
  // ========================================================================

  http.get('/api/v1/printers/', () => {
    return HttpResponse.json(mockPrinters);
  }),

  http.get('/api/v1/printers/:id', ({ params }) => {
    const printer = mockPrinters.find((p) => p.id === Number(params.id));
    if (!printer) {
      return new HttpResponse(null, { status: 404 });
    }
    return HttpResponse.json(printer);
  }),

  // Use each test's own single-status fixture for the batch as well, matching
  // the backend's shared response builder. Per-test overrides still apply.
  http.get('/api/v1/printers/status/batch', async ({ request }) => {
    const url = new URL(request.url);
    const entries = await Promise.all(url.searchParams.getAll('ids').map(async id => {
      const response = await fetch(new URL(`/api/v1/printers/${id}/status`, url).href);
      return response.ok ? [id, await response.json()] as const : null;
    }));
    return HttpResponse.json(Object.fromEntries(entries.filter(entry => entry !== null)));
  }),

  http.get('/api/v1/printers/:id/status', ({ params }) => {
    return HttpResponse.json({
      id: Number(params.id),
      name: 'Test Printer',
      connected: true,
      state: 'IDLE',
      progress: 0,
      layer_num: 0,
      total_layers: 0,
      temperatures: {
        nozzle: 25,
        bed: 25,
        chamber: 25,
      },
      remaining_time: 0,
      filename: null,
    });
  }),

  // ========================================================================
  // Settings
  // ========================================================================

  http.get('/api/v1/settings/', () => {
    return HttpResponse.json({
      save_thumbnails: true,
      capture_finish_photo: true,
      default_filament_cost: 25.0,
      currency: 'USD',
      ams_humidity_good: 40,
      ams_humidity_fair: 60,
      ams_temp_good: 30,
      ams_temp_fair: 35,
    });
  }),

  // The curated copy (#1293) the Workshop and the printer cards render with.
  http.get('/api/v1/settings/ui-preferences', () => {
    return HttpResponse.json({ currency: 'USD', date_format: 'system', time_format: 'system' });
  }),

  http.patch('/api/v1/settings/', async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    return HttpResponse.json(body);
  }),

  // ========================================================================
  // Auth
  // ========================================================================

  http.get('*/api/v1/auth/status', () => {
    return HttpResponse.json({
      auth_enabled: false,
      requires_setup: false,
    });
  }),

  http.get('/api/v1/auth/me', () => {
    return HttpResponse.json({
      id: 1,
      username: 'admin',
      role: 'admin',
      is_active: true,
      is_admin: true,
      groups: [{ id: 1, name: 'Administrators' }],
      permissions: [],
      created_at: '2024-01-01T00:00:00Z',
    });
  }),

  // ========================================================================
  // Groups
  // ========================================================================

  http.get('/api/v1/groups/', () => {
    return HttpResponse.json([
      {
        id: 1,
        name: 'Administrators',
        description: 'Full access to all features',
        permissions: ['printers:read', 'settings:update', 'users:create'],
        is_system: true,
        created_at: '2024-01-01T00:00:00Z',
        updated_at: '2024-01-01T00:00:00Z',
      },
      {
        id: 2,
        name: 'Operators',
        description: 'Control printers and manage content',
        permissions: ['printers:read', 'printers:control'],
        is_system: true,
        created_at: '2024-01-01T00:00:00Z',
        updated_at: '2024-01-01T00:00:00Z',
      },
      {
        id: 3,
        name: 'Viewers',
        description: 'Read-only access',
        permissions: ['printers:read'],
        is_system: true,
        created_at: '2024-01-01T00:00:00Z',
        updated_at: '2024-01-01T00:00:00Z',
      },
    ]);
  }),

  http.get('/api/v1/groups/permissions', () => {
    return HttpResponse.json({
      'Printers': ['printers:read', 'printers:create', 'printers:update', 'printers:delete', 'printers:control'],
      'Archives': ['archives:read', 'archives:create', 'archives:update', 'archives:delete'],
      'Settings': ['settings:read', 'settings:update'],
    });
  }),

  http.post('/api/v1/groups/', async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    return HttpResponse.json({
      id: 4,
      ...body,
      is_system: false,
      created_at: '2024-01-01T00:00:00Z',
      updated_at: '2024-01-01T00:00:00Z',
    });
  }),

  http.patch('/api/v1/groups/:id', async ({ params, request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    return HttpResponse.json({
      id: Number(params.id),
      name: 'Updated Group',
      ...body,
      is_system: false,
      created_at: '2024-01-01T00:00:00Z',
      updated_at: '2024-01-01T00:00:00Z',
    });
  }),

  http.delete('/api/v1/groups/:id', () => {
    return new HttpResponse(null, { status: 204 });
  }),

  // ========================================================================
  // Discovery
  // ========================================================================

  http.get('/api/v1/discovery/info', () => {
    return HttpResponse.json({
      is_docker: false,
      ssdp_running: false,
      scan_running: false,
      subnets: ['192.168.1.0/24'],
    });
  }),

  // ========================================================================
  // Version / Health
  // ========================================================================

  http.get('/api/v1/version', () => {
    return HttpResponse.json({
      version: '0.1.5',
      build: 'test',
    });
  }),

  http.get('/health', () => {
    return HttpResponse.json({ status: 'healthy' });
  }),

  // ========================================================================
  // Archives
  // ========================================================================

  http.get('/api/v1/archives/:id/plates', ({ params }) => {
    const archiveId = Number(params.id);
    return HttpResponse.json({
      archive_id: Number.isFinite(archiveId) ? archiveId : 0,
      filename: 'sample.3mf',
      plates: [],
      is_multi_plate: false,
    });
  }),

  http.get('/api/v1/archives/:id/filament-requirements', () => {
    return HttpResponse.json([]);
  }),

  // ========================================================================
  // Library
  // ========================================================================

  http.get('/api/v1/library/stats', () => {
    return HttpResponse.json({
      total_files: 0,
      total_size: 0,
      total_folders: 0,
    });
  }),

  // "No open order wants this plate" — the ordinary answer, and the one every
  // print dialog in the suite gets unless a test says otherwise. It has to be
  // an empty list rather than nothing at all: an unhandled request is bypassed
  // to a network that is not there, which reads as a failure and hides a real
  // one behind it.
  http.get('/api/v1/library/files/:id/order-candidates', () => {
    return HttpResponse.json([]);
  }),

  // ========================================================================
  // Products
  // ========================================================================

  // "This choice can be ordered, and no value is marked" — what the two order
  // dialogs get for a product with variant groups unless a test says otherwise
  // (spec product-part-variant-combinations п. 25). Without it the ask would be
  // bypassed to a network that is not there, which reads as a failed check.
  http.post('/api/v1/products/:id/combination', () => {
    return HttpResponse.json({ available: true, reasons: [], options: [] });
  }),
];
