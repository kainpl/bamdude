/**
 * Tests for the SettingsPage component.
 */

import { useEffect } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { describe, it, expect, beforeEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { SettingsPage } from '../../pages/SettingsPage';
import { useAuth } from '../../contexts/AuthContext';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const mockSettings = {
  save_thumbnails: true,
  capture_finish_photo: true,
  default_filament_cost: 25.0,
  currency: 'USD',
  ams_humidity_good: 40,
  ams_humidity_fair: 60,
  ams_temp_good: 30,
  ams_temp_fair: 35,
  time_format: 'system',
  date_format: 'system',
  mqtt_enabled: false,
  mqtt_host: '',
  mqtt_port: 1883,
  spoolman_enabled: false,
  spoolman_url: '',
  ha_enabled: false,
  ha_url: '',
  ha_token: '',
  check_updates: false,
  check_printer_firmware: false,
  bed_cooled_threshold: 35,
};

/** The checkbox that sits in the same row as a given label. */
const toggleFor = (label: string): HTMLInputElement => {
  const row = screen.getByText(label).closest('.flex.items-center.justify-between');
  expect(row, `no toggle row around "${label}"`).not.toBeNull();
  const input = row!.querySelector('input[type="checkbox"]');
  expect(input, `no checkbox in the "${label}" row`).not.toBeNull();
  return input as HTMLInputElement;
};

describe('SettingsPage', () => {
  beforeEach(() => {
    // BrowserRouter shares the document URL. A preceding Printing test must
    // not decide the next test's initial tab, including after a failed wait.
    window.history.replaceState({}, '', '/');
    server.use(
      http.get('/api/v1/settings/', () => {
        return HttpResponse.json(mockSettings);
      }),
      http.patch('/api/v1/settings/', async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...mockSettings, ...body });
      }),
      http.get('/api/v1/printers/', () => {
        return HttpResponse.json([]);
      }),
      http.get('/api/v1/smart-plugs/', () => {
        return HttpResponse.json([]);
      }),
      http.get('/api/v1/notifications/', () => {
        return HttpResponse.json([]);
      }),
      http.get('/api/v1/api-keys/', () => {
        return HttpResponse.json([]);
      }),
      http.get('/api/v1/mqtt/status', () => {
        return HttpResponse.json({ enabled: false });
      }),
      http.get('/api/v1/virtual-printer/status', () => {
        return HttpResponse.json({ running: false });
      }),
      http.get('/api/v1/auth/status', () => {
        return HttpResponse.json({ auth_enabled: false, requires_setup: false });
      })
    );
  });

  it.each([
    ['MQTT Publishing', 'mqtt_password'],
    ['Prometheus Metrics', 'prometheus_token'],
  ] as const)('keeps %s replace/typing/clear drafts manual across elapsed autosave timers', async (heading, field) => {
    const saved: Record<string, unknown>[] = [];
    let releaseResponse!: () => void;
    const responseGate = new Promise<void>(resolve => { releaseResponse = resolve; });
    const initial = { ...mockSettings, external_url: window.location.origin, mqtt_enabled: true, mqtt_broker: 'old.local',
      mqtt_username: 'account', mqtt_use_tls: false, mqtt_password_configured: true,
      prometheus_enabled: true, prometheus_token_configured: true };
    server.use(
      http.get('/api/v1/settings/', () => HttpResponse.json(initial)),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = await request.json() as Record<string, unknown>;
        saved.push(body);
        if (saved.length === 1) await responseGate;
        const { secret_actions: _actions, mqtt_password: _mqtt, prometheus_token: _prom, ...safe } = body;
        return HttpResponse.json({ ...initial, ...safe, [`${field}_configured`]: (body.secret_actions as Record<string, string>)?.[field] !== 'clear' });
      }),
    );
    render(<SettingsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Network' }));
    const card = (await screen.findByRole('heading', { name: heading })).closest<HTMLElement>('[class*="card-shadow"]')!;
    await act(() => new Promise(resolve => setTimeout(resolve, 150)));
    fireEvent.change(within(card).getByLabelText('Credential action'), { target: { value: 'replace' } });
    await act(() => new Promise(resolve => setTimeout(resolve, 750)));
    expect(saved).toEqual([]);
    expect(within(card).getByRole('button', { name: 'Save connection' })).toBeDisabled();
    fireEvent.change(within(card).getByLabelText('New credential'), { target: { value: 'partial' } });
    await act(() => new Promise(resolve => setTimeout(resolve, 750)));
    expect(saved).toEqual([]);
    fireEvent.change(within(card).getByLabelText('New credential'), { target: { value: 'complete-canary' } });
    fireEvent.click(within(card).getByRole('button', { name: 'Save connection' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(within(card).getByLabelText('Credential action')).toBeDisabled();
    const pendingInput = within(card).getByLabelText('New credential');
    expect(pendingInput).toBeDisabled();
    await userEvent.type(pendingInput, '-later-edit');
    expect(pendingInput).toHaveValue('complete-canary');
    releaseResponse();
    await waitFor(() => expect(within(card).getByLabelText('Credential action')).not.toBeDisabled());
    expect(saved[0][field]).toBe('complete-canary');
    expect(saved[0].secret_actions).toEqual({ [field]: 'replace' });
    expect(saved[0]).not.toHaveProperty(field === 'mqtt_password' ? 'prometheus_token' : 'mqtt_password');
    if (field === 'mqtt_password') expect(saved[0]).toMatchObject({ mqtt_broker: 'old.local', mqtt_port: 1883, mqtt_username: 'account', mqtt_use_tls: false, mqtt_enabled: true });
    fireEvent.change(within(card).getByLabelText('Credential action'), { target: { value: 'clear' } });
    await act(() => new Promise(resolve => setTimeout(resolve, 750)));
    expect(saved).toHaveLength(1);
    // Required-auth clear remains a draft until the operator explicitly disables and saves.
    const toggle = field === 'mqtt_password' ? toggleFor('Publish events to external MQTT broker') : toggleFor('Enable Metrics Endpoint');
    fireEvent.click(toggle);
    await act(() => new Promise(resolve => setTimeout(resolve, 750)));
    expect(saved).toHaveLength(1);
    fireEvent.click(within(card).getByRole('button', { name: 'Save connection' }));
    await waitFor(() => expect(saved).toHaveLength(2));
    expect(saved[1]).not.toHaveProperty(field);
    expect(saved[1].secret_actions).toEqual({ [field]: 'clear' });
    if (field === 'prometheus_token') {
      fireEvent.click(toggleFor('Enable Metrics Endpoint'));
      await act(() => new Promise(resolve => setTimeout(resolve, 750)));
      expect(saved).toHaveLength(2);
      expect(within(card).getByRole('button', { name: 'Save connection' })).toBeDisabled();
      fireEvent.change(within(card).getByLabelText('Credential action'), { target: { value: 'replace' } });
      fireEvent.change(within(card).getByLabelText('New credential'), { target: { value: 'new-metrics-canary' } });
      fireEvent.click(within(card).getByRole('button', { name: 'Save connection' }));
      await waitFor(() => expect(saved).toHaveLength(3));
      expect(saved[2]).toEqual({ prometheus_enabled: true, prometheus_token: 'new-metrics-canary', secret_actions: { prometheus_token: 'replace' } });
    }
  }, 20_000);

  it('saves the order progress view from General → Appearance', async () => {
    const saved: Record<string, unknown>[] = [];
    server.use(http.put('/api/v1/settings/', async ({ request }) => {
      const body = await request.json() as Record<string, unknown>;
      saved.push(body);
      return HttpResponse.json({ ...mockSettings, ...body });
    }));
    render(<SettingsPage />);
    const view = await screen.findByRole('combobox', { name: 'Order progress' });
    expect(view).toHaveValue('classic');
    expect(within(view).getAllByRole('option')).toHaveLength(4);
    await userEvent.selectOptions(view, 'both');
    await waitFor(() => expect(saved.at(-1)?.order_progress_view).toBe('both'), { timeout: 5000 });
  });
  it('saves the printer queue layout from General → Appearance', async () => {
    const saved: Record<string, unknown>[] = [];
    server.use(http.put('/api/v1/settings/', async ({ request }) => {
      const body = await request.json() as Record<string, unknown>;
      saved.push(body);
      return HttpResponse.json({ ...mockSettings, ...body });
    }));
    render(<SettingsPage />);
    const view = await screen.findByRole('combobox', { name: 'Queue by printer' });
    expect(view).toHaveValue('classic');
    expect(within(view).getAllByRole('option')).toHaveLength(2);
    await userEvent.selectOptions(view, 'conveyor');
    await waitFor(() => expect(saved.at(-1)?.queue_printer_view).toBe('conveyor'), { timeout: 5000 });
  });

  it('keeps a changed MQTT destination and secret draft out of unrelated preference autosaves', async () => {
    const saved: Record<string, unknown>[] = [];
    const initial = { ...mockSettings, external_url: window.location.origin, mqtt_enabled: true, mqtt_broker: 'old.local',
      mqtt_username: 'account', mqtt_use_tls: false, mqtt_password_configured: true };
    server.use(
      http.get('/api/v1/settings/', () => HttpResponse.json(initial)),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = await request.json() as Record<string, unknown>;
        saved.push(body);
        return HttpResponse.json({ ...initial, ...body });
      }),
    );
    render(<SettingsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Network' }));
    const broker = await screen.findByPlaceholderText('mqtt.example.com or 192.168.1.100');
    const card = broker.closest<HTMLElement>('[class*="card-shadow"]')!;
    await act(() => new Promise(resolve => setTimeout(resolve, 150)));
    fireEvent.change(broker, { target: { value: 'new.local' } });
    await act(() => new Promise(resolve => setTimeout(resolve, 750)));
    expect(saved).toEqual([]);
    expect(within(card).getByRole('button', { name: 'Save connection' })).toBeDisabled();
    expect(within(card).getByText(/connection destination changed/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'General' }));
    const date = await screen.findByText('Date Format');
    fireEvent.change(date.parentElement!.querySelector('select')!, { target: { value: 'iso' } });
    await waitFor(() => expect(saved.at(-1)?.date_format).toBe('iso'), { timeout: 5000 });
    expect(saved.every(body => !Object.keys(body).some(key => key.startsWith('mqtt_') || key.startsWith('prometheus_')) && !body.secret_actions)).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Network' }));
    const returnedBroker = await screen.findByPlaceholderText('mqtt.example.com or 192.168.1.100');
    expect(returnedBroker).toHaveValue('new.local');
    const returnedCard = returnedBroker.closest<HTMLElement>('[class*="card-shadow"]')!;
    fireEvent.change(within(returnedCard).getByLabelText('Credential action'), { target: { value: 'replace' } });
    fireEvent.change(within(returnedCard).getByLabelText('New credential'), { target: { value: 'new-broker-canary' } });
    await act(() => new Promise(resolve => setTimeout(resolve, 750)));
    const before = saved.length;
    fireEvent.click(within(returnedCard).getByRole('button', { name: 'Save connection' }));
    await waitFor(() => expect(saved).toHaveLength(before + 1));
    expect(saved.at(-1)).toMatchObject({ mqtt_broker: 'new.local', mqtt_password: 'new-broker-canary',
      secret_actions: { mqtt_password: 'replace' } });
  }, 15_000);

  it('omits an opaque HA connection while autosaving a normal preference', async () => {
    const saved: Record<string, unknown>[] = [];
    const initial = { ...mockSettings, external_url: window.location.origin, ha_enabled: true, ha_url: '',
      ha_url_configured: true, ha_url_opaque: true, ha_token_configured: true };
    server.use(
      http.get('/api/v1/settings/', () => HttpResponse.json(initial)),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = await request.json() as Record<string, unknown>;
        saved.push(body);
        return HttpResponse.json({ ...initial, ...body });
      }),
    );
    render(<SettingsPage />);
    await act(() => new Promise(resolve => setTimeout(resolve, 150)));
    const label = await screen.findByText('Date Format');
    fireEvent.change(label.parentElement!.querySelector('select')!, { target: { value: 'iso' } });
    await waitFor(() => expect(saved.at(-1)?.date_format).toBe('iso'), { timeout: 5000 });
    expect(saved.at(-1)).not.toHaveProperty('ha_url');
    expect(saved.at(-1)).not.toHaveProperty('ha_token');
    expect(saved.at(-1)?.secret_actions ?? {}).not.toHaveProperty('ha_url');
    expect(saved.at(-1)?.secret_actions ?? {}).not.toHaveProperty('ha_token');
  });

  it('saves another setting past a stored printer load nobody can read', async () => {
    const saved: Record<string, unknown>[] = [];
    const initial = { ...mockSettings, external_url: window.location.origin, stagger_default_load: 0, stagger_model_loads: '{"H2D":"four"}' };
    server.use(
      http.get('/api/v1/settings/', () => HttpResponse.json(initial)),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = await request.json() as Record<string, unknown>;
        saved.push(body);
        return HttpResponse.json({ ...initial, ...body });
      }),
    );
    render(<SettingsPage />);
    await act(() => new Promise(resolve => setTimeout(resolve, 150)));
    const label = await screen.findByText('Date Format');
    fireEvent.change(label.parentElement!.querySelector('select')!, { target: { value: 'iso' } });
    await waitFor(() => expect(saved.at(-1)?.date_format).toBe('iso'), { timeout: 5000 });
    expect(saved.at(-1)).not.toHaveProperty('stagger_default_load');
    expect(saved.at(-1)).not.toHaveProperty('stagger_model_loads');
  });

  it('keeps HA test drafts unsaved beyond debounce and saves the pair only with Save connection', async () => {
    const saved: Record<string, unknown>[] = [];
    const probes: Record<string, unknown>[] = [];
    const initial = { ...mockSettings, external_url: window.location.origin, ha_enabled: true,
      ha_url: 'http://ha.old:8123', ha_url_configured: true, ha_token_configured: true };
    server.use(
      http.get('/api/v1/settings/', () => HttpResponse.json(initial)),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = await request.json() as Record<string, unknown>;
        saved.push(body);
        return HttpResponse.json({ ...initial, ha_url: body.ha_url ?? initial.ha_url });
      }),
      http.post('/api/v1/smart-plugs/ha/test-connection', async ({ request }) => {
        probes.push(await request.json() as Record<string, unknown>);
        return HttpResponse.json({ success: true, message: 'Connected', error: null });
      }),
    );
    render(<SettingsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Network' }));
    const url = await screen.findByPlaceholderText('http://192.168.1.100:8123');
    await act(() => new Promise(resolve => setTimeout(resolve, 150)));
    fireEvent.change(url, { target: { value: 'http://ha.draft:8123' } });
    const card = url.closest<HTMLElement>('[class*="card-shadow"]')!;
    fireEvent.change(within(card).getByLabelText('Credential action'), { target: { value: 'replace' } });
    fireEvent.change(within(card).getByLabelText('New credential'), { target: { value: 'ha-draft-canary' } });
    await act(() => new Promise(resolve => setTimeout(resolve, 750)));
    expect(saved).toEqual([]);
    fireEvent.click(within(card).getByRole('button', { name: 'Test Connection' }));
    await waitFor(() => expect(probes).toHaveLength(1));
    await act(() => new Promise(resolve => setTimeout(resolve, 750)));
    expect(saved).toEqual([]);
    expect(probes[0]).toEqual({ url: 'http://ha.draft:8123', token: 'ha-draft-canary', secret_actions: { ha_token: 'replace' } });
    fireEvent.click(within(card).getByRole('button', { name: 'Save connection' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]).toEqual({ ha_url: 'http://ha.draft:8123', ha_token: 'ha-draft-canary', secret_actions: { ha_token: 'replace' } });
  });

  it('keeps ordinary preferences editable but disables and omits protected fields for a custom settings editor', async () => {
    const saved: Record<string, unknown>[] = [];
    server.use(
      http.get('/api/v1/auth/me', () => HttpResponse.json({ id: 25, username: 'delegated', role: 'user', is_admin: false, is_active: true, groups: [], permissions: ['settings:read', 'settings:update'] })),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = await request.json() as Record<string, unknown>;
        saved.push(body);
        return HttpResponse.json({ ...mockSettings, ...body });
      }),
    );
    const user = userEvent.setup();
    function Actor() { return <span>{useAuth().user?.username}</span>; }
    render(<><Actor /><SettingsPage /></>);
    await screen.findByText('delegated');
    await act(() => new Promise(resolve => setTimeout(resolve, 150)));
    const label = await screen.findByText('Date Format');
    const select = label.parentElement!.querySelector('select')!;
    expect(select).not.toBeDisabled();
    await user.selectOptions(select, 'iso');
    expect(select).toHaveValue('iso');
    await waitFor(() => expect(saved.some(body => body.date_format === 'iso')).toBe(true), { timeout: 5000 });
    expect(saved.at(-1)).not.toHaveProperty('mqtt_enabled');
    expect(saved.at(-1)).not.toHaveProperty('external_url');
    expect(saved.at(-1)).not.toHaveProperty('session_max_hours');
    expect(screen.queryByRole('button', { name: /^Backup$/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Network' }));
    const row = (await screen.findByText('Publish events to external MQTT broker')).closest('.flex.items-center.justify-between');
    expect(row!.querySelector('input')).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'General' }));
  }, 15_000);

  describe('rendering', () => {
    it('renders the page title', async () => {
      render(<SettingsPage />);

      await waitFor(() => {
        // Use role-based query to avoid conflicts with dropdown options
        expect(screen.getByRole('heading', { name: 'Settings' })).toBeInTheDocument();
      });
    });

    it('shows settings tabs', async () => {
      render(<SettingsPage />);

      await waitFor(() => {
        // Use getAllByText since "General" appears both as tab and section heading
        expect(screen.getAllByText('General').length).toBeGreaterThan(0);
        expect(screen.getByText('Smart Plugs')).toBeInTheDocument();
        expect(screen.getAllByText('Notifications').length).toBeGreaterThan(0);
        expect(screen.getAllByText('Filament').length).toBeGreaterThan(0);
        expect(screen.getByText('Network')).toBeInTheDocument();
        expect(screen.getByText('API Keys')).toBeInTheDocument();
      });
    });
  });

  describe('general settings', () => {
    it('shows date format setting', async () => {
      render(<SettingsPage />);

      await waitFor(() => {
        expect(screen.getByText('Date Format')).toBeInTheDocument();
      });
    });

    it('shows time format setting', async () => {
      render(<SettingsPage />);

      await waitFor(() => {
        expect(screen.getByText('Time Format')).toBeInTheDocument();
      });
    });

    it('offers no control for a setting nothing reads', async () => {
      render(<SettingsPage />);

      await waitFor(() => {
        expect(screen.getByText('Time Format')).toBeInTheDocument();
      });
      // "Default printer" and "Save thumbnails" were saved and never read.
      expect(screen.queryByText('Default Printer')).not.toBeInTheDocument();
      expect(screen.queryByText('Save thumbnails')).not.toBeInTheDocument();
    });

    it('shows appearance section', async () => {
      render(<SettingsPage />);

      await waitFor(() => {
        expect(screen.getByText('Appearance')).toBeInTheDocument();
      });
    });

    it('shows updates section with firmware toggle', async () => {
      render(<SettingsPage />);

      await waitFor(() => {
        expect(screen.getByRole('heading', { name: 'Updates' })).toBeInTheDocument();
        expect(screen.getByText('Check for updates')).toBeInTheDocument();
        expect(screen.getByText('Check printer firmware')).toBeInTheDocument();
      });
    });
  });

  it('saves an opt-in operator absence and local clock times in Printing settings', async () => {
    const saved: Record<string, unknown>[] = [];
    const initial = { ...mockSettings, forecast_operator_absence_enabled: false,
      forecast_operator_absence_start: '23:00', forecast_operator_absence_end: '08:00',
      forecast_operator_timezone: 'Europe/Kyiv' };
    server.use(
      http.get('/api/v1/settings/', () => HttpResponse.json(initial)),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = await request.json() as Record<string, unknown>;
        saved.push(body);
        return HttpResponse.json({ ...initial, ...body });
      }),
    );
    let cache: QueryClient;
    function CaptureCache() {
      const current = useQueryClient();
      useEffect(() => { cache = current; }, [current]);
      return null;
    }
    render(<><CaptureCache /><SettingsPage /></>);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Printing' }));
    const toggle = await screen.findByRole('checkbox', { name: 'Account for operator absence in forecasts' });
    expect(toggle).not.toBeChecked();
    expect(screen.getByLabelText('Unavailable from')).toBeDisabled();
    for (const key of ['project-plan', 'order-forecast', 'orders-forecast', 'queue-forecast']) {
      cache!.setQueryDefaults([key], { gcTime: Infinity });
      cache!.setQueryData([key, 'cached-order'], { now_seconds: 60 });
    }
    await user.click(toggle);
    await waitFor(() => expect(saved.at(-1)?.forecast_operator_absence_enabled).toBe(true), { timeout: 5000 });
    await waitFor(() => {
      for (const key of ['project-plan', 'order-forecast', 'orders-forecast', 'queue-forecast']) {
        expect(cache!.getQueryState([key, 'cached-order'])?.isInvalidated).toBe(true);
      }
    });
    fireEvent.change(screen.getByLabelText('Unavailable from'), { target: { value: '22:30' } });
    await waitFor(() => expect(saved.at(-1)?.forecast_operator_absence_start).toBe('22:30'), { timeout: 5000 });
    expect(saved.at(-1)?.forecast_operator_timezone).toBe('Europe/Kyiv');
    await user.click(screen.getByRole('button', { name: 'General' }));
  }, 15_000); // Two independently bounded autosave waits, each up to 5 s.

  describe('slicing settings', () => {
    it('keeps slicer configuration out of General and opens it from Slicing', async () => {
      const user = userEvent.setup();
      render(<SettingsPage />);

      await screen.findByText('Date Format');
      expect(screen.queryByText('Preferred Slicer')).not.toBeInTheDocument();

      await user.click(screen.getByRole('button', { name: 'Slicing' }));

      expect(await screen.findByText('Preferred Slicer')).toBeInTheDocument();
      expect(screen.getByText('Open in Slicer')).toBeInTheDocument();
      expect(screen.getByText('Enable server-side slicing')).toBeInTheDocument();
      expect(screen.getAllByDisplayValue('Bambu Studio')).toHaveLength(1);

      // Tab selection is intentionally reflected in the URL. Restore the
      // default so this test does not leak ?tab=slicing into the next one.
      await user.click(screen.getByRole('button', { name: 'General' }));
      await screen.findByText('Date Format');
    });

    it('has the slicers and their presets asked again once a change of theirs is saved', async () => {
      const saved: Record<string, unknown>[] = [];
      server.use(
        http.put('/api/v1/settings/', async ({ request }) => {
          saved.push((await request.json()) as Record<string, unknown>);
          return HttpResponse.json(Object.assign({}, mockSettings, ...saved));
        }),
      );
      let cache: QueryClient | undefined;
      function CacheProbe() {
        const queryClient = useQueryClient();
        useEffect(() => { cache = queryClient; }, [queryClient]);
        return null;
      }
      const user = userEvent.setup();
      render(<><SettingsPage /><CacheProbe /></>);
      await user.click(await screen.findByRole('button', { name: 'Slicing' }));
      const kept = [['slicerHealth', 'somebody'], ['slicerPresets', 'somebody']];
      const stale = () => kept.map((key) => cache!.getQueryState(key)?.isInvalidated);
      kept.forEach((key) => {
        cache!.setQueryDefaults(key, { gcTime: Infinity });
        cache!.setQueryData(key, {});
      });
      // The page holds back auto-save briefly after the settings load.
      await act(() => new Promise((resolve) => setTimeout(resolve, 200)));

      await user.selectOptions(screen.getAllByRole('combobox').find((box) => within(box).queryByText('Same as API slicer'))!, 'orcaslicer');
      await waitFor(() => expect(saved).toHaveLength(1), { timeout: 5000 });
      expect(stale()).toEqual([false, false]);

      await user.selectOptions(screen.getByDisplayValue('Bambu Studio'), 'orcaslicer');
      await waitFor(() => expect(saved).toHaveLength(2), { timeout: 5000 });
      expect(saved[1]).toMatchObject({ preferred_slicer: 'orcaslicer' });
      await waitFor(() => expect(stale()).toEqual([true, true]));
      await user.click(screen.getByRole('button', { name: 'General' }));
      await screen.findByText('Date Format');
    }, 15_000);

    it('the details for documents live on General, not Printing (WS-13 E12 J07)', async () => {
      const user = userEvent.setup();
      render(<SettingsPage />);
      expect(await screen.findByRole('heading', { name: 'Details for documents' })).toBeInTheDocument();
      expect(screen.getByText('Copied into every new dispatch note; notes already made do not change.')).toBeInTheDocument();
      await user.click(screen.getByRole('button', { name: 'Printing' }));
      await waitFor(() => expect(screen.queryByRole('heading', { name: 'Details for documents' })).toBeNull());
      await user.click(screen.getByRole('button', { name: 'General' }));
      await screen.findByText('Date Format');
    });

    it('shows saved slice settings on Slicing, not Printing', async () => {
      server.use(
        http.get('/api/v1/settings/', () => HttpResponse.json({ ...mockSettings, use_slicer_api: true })),
        http.get('/api/v1/slicer-pipelines/', () => HttpResponse.json({ pipelines: [] })),
        http.get('/api/v1/slicer/presets', () => HttpResponse.json({ printers: [], processes: [], filaments: [] })),
      );
      const user = userEvent.setup();
      render(<SettingsPage />);

      await user.click(await screen.findByRole('button', { name: 'Slicing' }));
      expect(await screen.findByRole('heading', { name: 'Slice settings' })).toBeInTheDocument();

      await user.click(screen.getByRole('button', { name: 'Printing' }));
      expect(screen.queryByRole('heading', { name: 'Slice settings' })).not.toBeInTheDocument();

      await user.click(screen.getByRole('button', { name: 'General' }));
      await screen.findByText('Date Format');
    });
  });

  describe('tabs navigation', () => {
    it('can switch to Network tab', async () => {
      const user = userEvent.setup();
      render(<SettingsPage />);

      // Wait for settings to load first
      await waitFor(() => {
        expect(screen.getByText('Date Format')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Network'));

      await waitFor(() => {
        // Network tab contains MQTT Publishing section
        expect(screen.getByRole('heading', { name: 'MQTT Publishing' })).toBeInTheDocument();
      });
    });

    it('can switch to Smart Plugs tab', async () => {
      const user = userEvent.setup();
      render(<SettingsPage />);

      await waitFor(() => {
        expect(screen.getByText('Smart Plugs')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Smart Plugs'));

      await waitFor(() => {
        expect(screen.getByText('Add Smart Plug')).toBeInTheDocument();
      });
    });

    it('can switch to Notifications tab', async () => {
      const user = userEvent.setup();
      render(<SettingsPage />);

      await waitFor(() => {
        expect(screen.getAllByText('Notifications').length).toBeGreaterThan(0);
      });

      // Click the tab button (not the mobile dropdown option)
      const notificationButtons = screen.getAllByText('Notifications');
      const tabButton = notificationButtons.map(el => el.closest('button')).find(Boolean) || notificationButtons[0];
      await user.click(tabButton);

      await waitFor(() => {
        expect(screen.getByText('Add Provider')).toBeInTheDocument();
      });
    });

    it('can switch to Filament tab', async () => {
      const user = userEvent.setup();
      render(<SettingsPage />);

      await waitFor(() => {
        expect(screen.getAllByText('Filament').length).toBeGreaterThan(0);
      });

      await user.click(screen.getAllByText('Filament')[0]);

      await waitFor(() => {
        expect(screen.getByRole('heading', { name: 'AMS Display Thresholds' })).toBeInTheDocument();
      });
    });
  });

  describe('API Keys tab', () => {
    it('creates an MCP diagnostic key without write or log grants', async () => {
      const user = userEvent.setup();
      let submitted: Record<string, unknown> | undefined;
      server.use(http.post('/api/v1/api-keys/', async ({ request }) => {
        submitted = await request.json() as Record<string, unknown>;
        return HttpResponse.json({ id: 51, ...submitted, key: 'bd_synthetic_test_key' });
      }));
      render(<SettingsPage />);
      const tab = (await screen.findAllByText('API Keys')).map((element) => element.closest('button')).find(Boolean);
      await user.click(tab!);
      await user.click(await screen.findByRole('button', { name: 'Create Key' }));
      await user.click(screen.getByRole('button', { name: 'MCP: diagnostics' }));
      await user.click(screen.getAllByRole('button', { name: 'Create Key' }).at(-1)!);
      await waitFor(() => expect(submitted).toBeDefined());
      expect(submitted).toMatchObject({ can_access_mcp: true, can_read_status: true, can_read_mcp_logs: false });
      for (const permission of ['can_queue', 'can_control_printer', 'can_access_cloud', 'can_manage_library',
        'can_manage_inventory', 'can_manage_maintenance', 'can_manage_archives', 'can_manage_projects', 'can_print_labels']) {
        expect(submitted![permission]).toBe(false);
      }
    });

    it.each([
      ['personal-data', /Allow personal data/, 'can_read_mcp_personal'],
      ['camera', /Allow camera pictures/, 'can_read_mcp_camera'],
    ])('the %s grant needs MCP and falls with it', async (_name, label, scope) => {
      const user = userEvent.setup();
      let submitted: Record<string, unknown> | undefined;
      server.use(http.post('/api/v1/api-keys/', async ({ request }) => {
        submitted = await request.json() as Record<string, unknown>;
        return HttpResponse.json({ id: 52, ...submitted, key: 'bd_synthetic_test_key' });
      }));
      render(<SettingsPage />);
      const tab = (await screen.findAllByText('API Keys')).map((element) => element.closest('button')).find(Boolean);
      await user.click(tab!);
      await user.click(await screen.findByRole('button', { name: 'Create Key' }));
      const personal = screen.getByRole('checkbox', { name: label });
      const mcp = screen.getByRole('checkbox', { name: /MCP access|Allow MCP/ });
      expect(personal).toBeDisabled();
      await user.click(mcp);
      expect(personal).toBeEnabled();
      await user.click(personal);
      expect(personal).toBeChecked();
      await user.click(mcp);
      expect(personal).not.toBeChecked();
      await user.click(mcp);
      await user.click(personal);
      await user.click(screen.getAllByRole('button', { name: 'Create Key' }).at(-1)!);
      await waitFor(() => expect(submitted).toBeDefined());
      expect(submitted).toMatchObject({ can_access_mcp: true, [scope]: true });
    });

    it('can switch to API Keys tab', async () => {
      const user = userEvent.setup();
      render(<SettingsPage />);

      await waitFor(() => {
        expect(screen.getByText('API Keys')).toBeInTheDocument();
      });

      await user.click(screen.getByText('API Keys'));

      await waitFor(() => {
        // Button text is "Create Key"
        expect(screen.getByText('Create Key')).toBeInTheDocument();
      });
    });
  });

  describe('API Keys tab – delete flow (audit A.26)', () => {
    // Without setQueryData on success the deleted row stayed visible until a
    // manual reload — invalidateQueries didn't reliably trigger a UI swap on
    // every browser. Pin the synchronous-removal contract here.
    it('removes a deleted key from the list without a page reload', async () => {
      const initialKeys = [
        {
          id: 42,
          name: 'CI deploy key',
          key_prefix: 'bb_abcd1234',
          can_queue: true,
          can_control_printer: false,
          can_read_status: true,
          printer_ids: null,
          enabled: true,
          last_used: null,
          created_at: '2026-01-01T00:00:00Z',
          expires_at: null,
        },
      ];

      let deleteCallCount = 0;
      server.use(
        http.get('/api/v1/api-keys/', () => HttpResponse.json(initialKeys)),
        http.delete('/api/v1/api-keys/:id', ({ params }) => {
          deleteCallCount += 1;
          expect(params.id).toBe('42');
          return HttpResponse.json({ message: 'API key deleted' });
        })
      );

      const user = userEvent.setup();
      render(<SettingsPage />);

      // Switch to API Keys tab. Both desktop tab + mobile dropdown render
      // the label, so just grab the button form.
      await waitFor(() => {
        expect(screen.getAllByText('API Keys').length).toBeGreaterThan(0);
      });
      const tabButton = screen.getAllByText('API Keys').map((el) => el.closest('button')).find(Boolean);
      expect(tabButton).toBeDefined();
      await user.click(tabButton!);

      // Key is listed
      await waitFor(() => {
        expect(screen.getByText('CI deploy key')).toBeInTheDocument();
      });

      // Click the trash button on the row
      const cards = screen.getByText('CI deploy key').closest('.flex.items-center.justify-between');
      expect(cards).not.toBeNull();
      const trashButton = cards!.querySelectorAll('button');
      await user.click(trashButton[trashButton.length - 1]);

      // Confirm the deletion in the modal
      const confirmButton = await screen.findByRole('button', { name: /delete/i });
      await user.click(confirmButton);

      // The deleted key disappears from the list immediately — no manual
      // reload required. setQueryData drops it before any refetch could fire.
      await waitFor(() => {
        expect(screen.queryByText('CI deploy key')).not.toBeInTheDocument();
      });

      expect(deleteCallCount).toBe(1);
    });
  });

  describe('light for the camera', () => {
    const printerRow = (overrides: Record<string, unknown> = {}) => ({
      id: 9,
      name: 'Mini by the window',
      serial_number: 'MINI0001',
      ip_address: '192.168.1.109',
      access_code: 'XXXX',
      model: 'A1 mini',
      location: null,
      nozzle_count: 1,
      is_active: true,
      external_camera_url: null,
      external_camera_type: null,
      external_camera_enabled: false,
      external_camera_snapshot_url: null,
      camera_rotation: 0,
      camera_light_auto: 'inherit',
      plate_detection_enabled: false,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      ...overrides,
    });
    const status = (overrides: Record<string, unknown>) =>
      http.get('/api/v1/printers/:id/status', ({ params }) =>
        HttpResponse.json({ id: Number(params.id), name: 'Mini by the window', connected: true, state: 'IDLE', ...overrides }),
      );
    // The tab a previous test left open survives into this one, so every
    // test here opens the tab it needs instead of trusting the default.
    const openTab = async (label: string) => {
      const user = userEvent.setup();
      const tab = await waitFor(() => {
        const buttons = screen.getAllByText(label).map((el) => el.closest('button')).filter((el): el is HTMLButtonElement => !!el);
        expect(buttons.length).toBeGreaterThan(0);
        return buttons[0];
      });
      await user.click(tab);
    };

    it('the Obico toggle appears only once the light toggle is on, and both are saved', async () => {
      const saved: Record<string, unknown>[] = [];
      server.use(
        http.get('/api/v1/settings/', () => HttpResponse.json({ ...mockSettings, obico_enabled: true, camera_light_auto: false, camera_light_auto_obico: false })),
        http.put('/api/v1/settings/', async ({ request }) => {
          const body = (await request.json()) as Record<string, unknown>;
          saved.push(body);
          return HttpResponse.json({ ...mockSettings, ...body });
        }),
      );
      render(<SettingsPage />);
      await openTab('Camera');
      const light = await waitFor(() => toggleFor('Light for the camera'), { timeout: 5000 });
      expect(light.checked).toBe(false);
      expect(screen.queryByText('Also for Obico failure detection')).not.toBeInTheDocument();

      const user = userEvent.setup();
      await user.click(light);
      await waitFor(() => toggleFor('Also for Obico failure detection'), { timeout: 5000 });
      await user.click(toggleFor('Also for Obico failure detection'));
      await waitFor(() => {
        const last = saved.at(-1);
        expect(last?.camera_light_auto).toBe(true);
        expect(last?.camera_light_auto_obico).toBe(true);
      }, { timeout: 5000 });
    }, 15000);

    it('a printer that reported a light gets its own selector, and the choice is sent as camera_light_auto', async () => {
      const patches: Record<string, unknown>[] = [];
      server.use(
        http.get('/api/v1/settings/', () => HttpResponse.json({ ...mockSettings, camera_light_auto: true })),
        http.get('/api/v1/printers/', () => HttpResponse.json([printerRow()])),
        status({ has_chamber_light: true }),
        http.patch('/api/v1/printers/:id', async ({ request }) => {
          const body = (await request.json()) as Record<string, unknown>;
          patches.push(body);
          return HttpResponse.json(printerRow(body));
        }),
      );
      render(<SettingsPage />);
      await openTab('Camera');
      const select = (await screen.findByLabelText('Light for the camera', {}, { timeout: 5000 })) as HTMLSelectElement;
      expect(select.value).toBe('inherit');
      await userEvent.setup().selectOptions(select, 'off');
      await waitFor(() => expect(patches).toEqual([{ camera_light_auto: 'off' }]), { timeout: 5000 });
    }, 15000);

    it('a connected printer with no chamber light has no selector', async () => {
      server.use(
        http.get('/api/v1/settings/', () => HttpResponse.json({ ...mockSettings, camera_light_auto: true })),
        http.get('/api/v1/printers/', () => HttpResponse.json([printerRow()])),
        status({ has_chamber_light: false }),
      );
      render(<SettingsPage />);
      await openTab('Camera');
      await waitFor(() => expect(within(document.getElementById('card-camera')!).getByText('Mini by the window')).toBeInTheDocument(), { timeout: 5000 });
      await waitFor(() => expect(screen.queryByLabelText('Light for the camera')).not.toBeInTheDocument(), { timeout: 5000 });
    }, 15000);

    it('with the farm toggle off there is no per-printer selector at all', async () => {
      server.use(
        http.get('/api/v1/settings/', () => HttpResponse.json({ ...mockSettings, camera_light_auto: false })),
        http.get('/api/v1/printers/', () => HttpResponse.json([printerRow()])),
        status({ has_chamber_light: true }),
      );
      render(<SettingsPage />);
      await openTab('Camera');
      await waitFor(() => expect(within(document.getElementById('card-camera')!).getByText('Mini by the window')).toBeInTheDocument(), { timeout: 5000 });
      expect(screen.queryByLabelText('Light for the camera')).not.toBeInTheDocument();
    }, 15000);
  });

  describe('external camera snapshot URL override (#1177)', () => {
    /**
     * The snapshot URL input only appears for stream camera types where the
     * MJPEG warm-up problem can occur (mjpeg / rtsp / usb). Pure HTTP
     * snapshot sources don't need an override since their stream URL is
     * already a single-frame endpoint.
     */
    const mjpegPrinter = {
      id: 7,
      name: 'go2rtc Cam',
      serial_number: 'TEST123',
      ip_address: '192.168.1.100',
      access_code: 'XXXX',
      model: 'P1S',
      location: null,
      nozzle_count: 1,
      is_active: true,
      external_camera_url: 'http://192.168.1.61:1984/api/stream.mjpeg?src=printer',
      external_camera_type: 'mjpeg',
      external_camera_enabled: true,
      external_camera_snapshot_url: null,
      camera_rotation: 0,
      plate_detection_enabled: false,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    };

    /**
     * The External Cameras section sits on the Camera tab (it was under
     * Printing until the camera cards got a tab of their own). Each test
     * must switch to it first before asserting on snapshot-URL UI.
     */
    const switchToCameraTab = async () => {
      const user = userEvent.setup();
      const tabButton = await waitFor(() => {
        const buttons = screen
          .getAllByText('Camera')
          .map((el) => el.closest('button')).filter((el): el is HTMLButtonElement => !!el);
        expect(buttons.length).toBeGreaterThan(0);
        return buttons[0];
      });
      await user.click(tabButton);
    };

    it('renders the snapshot URL input when camera_type is mjpeg', async () => {
      server.use(
        http.get('/api/v1/printers/', () => HttpResponse.json([mjpegPrinter])),
      );

      render(<SettingsPage />);
      await switchToCameraTab();

      await waitFor(() => {
        expect(screen.getByPlaceholderText(/api\/frame\.jpeg\?src=printer/)).toBeInTheDocument();
      });
    });

    it('keeps opaque camera URLs out of the editor and tests saved endpoints via JSON', async () => {
      const bodies: Array<Record<string, unknown>> = [];
      server.use(
        http.get('/api/v1/printers/', () => HttpResponse.json([{
          ...mjpegPrinter,
          external_camera_url: undefined,
          external_camera_url_configured: true,
          external_camera_snapshot_url_configured: true,
          external_camera_host: 'camera.example',
        }])),
        http.post('/api/v1/printers/7/camera/external/test', async ({ request }) => {
          expect(new URL(request.url).search).toBe('');
          bodies.push(await request.json() as Record<string, unknown>);
          return HttpResponse.json({ success: true, resolution: '640x480' });
        }),
      );
      render(<SettingsPage />);
      await switchToCameraTab();
      const input = await screen.findByPlaceholderText('Configured – enter a new URL to replace');
      expect(input).toHaveValue('');
      const testButtons = within(input.parentElement!).getAllByRole('button', { name: 'Test' });
      const user = userEvent.setup();
      await user.click(testButtons[0]);
      await waitFor(() => expect(bodies[0]).toEqual({ camera_type: 'mjpeg', source: 'stream' }));
      await waitFor(() => expect(testButtons[1]).toBeEnabled());
      await user.click(testButtons[1]);
      await waitFor(() => expect(bodies[1]).toEqual({ camera_type: 'snapshot', source: 'snapshot' }));
    }, 15000);

    it('clears a configured stream explicitly and disables the external source', async () => {
      let body: Record<string, unknown> | null = null;
      server.use(
        http.get('/api/v1/printers/', () => HttpResponse.json([{
          ...mjpegPrinter, external_camera_url: undefined, external_camera_url_configured: true,
        }])),
        http.patch('/api/v1/printers/7', async ({ request }) => {
          body = await request.json() as Record<string, unknown>;
          return HttpResponse.json({ ...mjpegPrinter, external_camera_enabled: false, external_camera_url_configured: false });
        }),
      );
      render(<SettingsPage />);
      await switchToCameraTab();
      const user = userEvent.setup();
      await user.click(await screen.findByRole('button', { name: 'Clear saved URL' }));
      await waitFor(() => expect(body).toEqual({
        external_camera_enabled: false, secret_actions: { external_camera_url: 'clear' },
      }));
    }, 15000);

    it('hides the snapshot URL input when camera_type is snapshot (already a single-frame source)', async () => {
      server.use(
        http.get('/api/v1/printers/', () =>
          HttpResponse.json([{ ...mjpegPrinter, external_camera_type: 'snapshot' }]),
        ),
      );

      render(<SettingsPage />);
      await switchToCameraTab();

      // Wait for the printer name (rendered alongside the camera section) so
      // we know the camera tab finished mounting before asserting absence
      // of the snapshot input.
      await waitFor(() => {
        expect(within(document.getElementById('card-camera')!).getByText('go2rtc Cam')).toBeInTheDocument();
      });
      expect(screen.queryByPlaceholderText(/api\/frame\.jpeg\?src=printer/)).not.toBeInTheDocument();
    });

    it(
      'PATCHes the printer with external_camera_snapshot_url when the user types into the input',
      async () => {
        let receivedBody: Record<string, unknown> | null = null;
        server.use(
          http.get('/api/v1/printers/', () => HttpResponse.json([mjpegPrinter])),
          http.patch('/api/v1/printers/7', async ({ request }) => {
            receivedBody = (await request.json()) as Record<string, unknown>;
            return HttpResponse.json({ ...mjpegPrinter, ...receivedBody });
          }),
        );

        render(<SettingsPage />);
        await switchToCameraTab();

        const input = await waitFor(() =>
          screen.getByPlaceholderText(/api\/frame\.jpeg\?src=printer/),
        );

        // delay:null makes user.type() instant instead of 50ms-per-char —
        // 51 chars × 50ms ≈ 2.5s of pure typing on top of the debounced
        // PATCH wait, which tipped the default 5s test timeout under load.
        const user = userEvent.setup({ delay: null });
        await user.type(input, 'http://192.168.1.61:1984/api/frame.jpeg?src=printer');

        // Save is debounced by 800ms; assert the PATCH eventually fires with
        // the typed snapshot URL.
        await waitFor(
          () => {
            expect(receivedBody).not.toBeNull();
            expect(receivedBody!.external_camera_snapshot_url).toBe(
              'http://192.168.1.61:1984/api/frame.jpeg?src=printer',
            );
          },
          { timeout: 5000 },
        );
      },
      // Solo run is ~2.6s, but in the full suite this test routinely lands
      // last and the cold-start render + 800ms debounce + waitFor compete
      // for the default 5s window. 15s test-level timeout absorbs the
      // suite-load jitter without masking real regressions (the inner
      // waitFor still caps PATCH-wait at 5s).
      15000,
    );
  });


  describe('macro editor – layer trigger and action parameter', () => {
    beforeEach(() => {
      server.use(
        http.get('/api/v1/macros/', () => HttpResponse.json([])),
        http.get('/api/v1/macros/meta', () =>
          HttpResponse.json({
            events: { swap_mode_start: 'Swap Mode - Start', layer_reached: 'Layer Reached' },
            swap_events: ['swap_mode_start'],
            printer_models: {},
            swap_profiles: [],
            mqtt_actions: [
              {
                id: 'print_speed',
                label: 'Print speed',
                i18n_key: 'printSpeed',
                param: {
                  kind: 'choice',
                  i18n_key: 'speedLevel',
                  default: '2',
                  choices: [
                    { value: '1', label: 'Silent', i18n_key: 'silent' },
                    { value: '2', label: 'Standard', i18n_key: 'standard' },
                  ],
                  min_value: null,
                  max_value: null,
                  unit: null,
                },
              },
            ],
          })
        )
      );
    });

    const openMacroModal = async (user: ReturnType<typeof userEvent.setup>) => {
      render(<SettingsPage />);
      await user.click(await screen.findByText('Printing'));
      await user.click(await screen.findByText('Add Macro'));
      await screen.findByText('Event');
    };

    it('asks for a layer only on the layer_reached event', async () => {
      const user = userEvent.setup();
      await openMacroModal(user);

      expect(screen.queryByText('Fires once, when the print reaches this layer.')).not.toBeInTheDocument();

      // The label isn't tied to the select, so reach it through an option only
      // it can own.
      const eventSelect = (await screen.findByRole('option', { name: 'Layer reached' })).closest('select')!;
      await user.selectOptions(eventSelect, 'layer_reached');

      expect(await screen.findByText('Fires once, when the print reaches this layer.')).toBeInTheDocument();
    });

    it('renders the parameter control the server describes', async () => {
      const user = userEvent.setup();
      await openMacroModal(user);

      await user.click(screen.getByText('MQTT action', { selector: 'button' }));

      expect(await screen.findByText('Speed')).toBeInTheDocument();
      expect(screen.getByText('Silent')).toBeInTheDocument();
      expect(screen.getByText('Standard')).toBeInTheDocument();
    });
  });

  describe('Filament checks – prefer_lowest_filament', () => {
    /**
     * The rule was honoured by the print dialog, the auto-queue and the
     * virtual printer long before anything on screen could turn it on. What
     * this pins is the wiring, not the rule: the toggle has to reach the PUT
     * body, which means both hand-written lists in SettingsPage (the
     * hasChanges comparison and the save payload) carry the key. The drift
     * guard next door proves the two lists agree with each other; only an
     * actual save proves they agree with the server.
     */
    const LABEL = 'Drain the emptiest spool first';

    /** Click the Filament tab and wait for the Filament checks card. */
    const switchToFilamentTab = async (user: ReturnType<typeof userEvent.setup>) => {
      await waitFor(() => {
        expect(screen.getAllByText('Filament').length).toBeGreaterThan(0);
      });
      await user.click(screen.getAllByText('Filament')[0]);
      await screen.findByText(LABEL);
    };

    it('renders the toggle on when the server has never set it', async () => {
      const user = userEvent.setup();
      render(<SettingsPage />);
      await switchToFilamentTab(user);

      // mockSettings omits the key entirely — the `?? true` fallback is what
      // keeps an old server's response from rendering an indeterminate box.
      expect(toggleFor(LABEL)).toBeChecked();
    });

    it('sends prefer_lowest_filament: false once switched off', async () => {
      let receivedBody: Record<string, unknown> | null = null;
      server.use(
        // The page saves with PUT; the shared beforeEach only mocks PATCH, so
        // without this handler the save would fall through to the catch-all.
        http.put('/api/v1/settings/', async ({ request }) => {
          receivedBody = (await request.json()) as Record<string, unknown>;
          return HttpResponse.json({ ...mockSettings, ...receivedBody });
        })
      );

      const user = userEvent.setup();
      render(<SettingsPage />);
      await switchToFilamentTab(user);

      const toggle = toggleFor(LABEL);
      await user.click(toggle);

      // Assert the local flip first: if the click were swallowed (missing
      // settings:update, say) the PUT wait below would time out with nothing
      // to say about why.
      await waitFor(() => expect(toggleFor(LABEL)).not.toBeChecked());

      // The save is debounced by 500ms.
      await waitFor(
        () => {
          expect(receivedBody).not.toBeNull();
          expect(receivedBody!.prefer_lowest_filament).toBe(false);
        },
        { timeout: 5000 }
      );
    });
  });

  describe('WLED tab (N02, upstream #3124)', () => {
    const asUser = (permissions: string[]) => server.use(
      http.get('/api/v1/auth/me', () => HttpResponse.json({
        id: 26, username: 'wled-user', role: 'user', is_admin: false, is_active: true, groups: [], permissions,
      })),
    );
    const serveWledPrinter = (onPresetRequest: () => void) => server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([{
        id: 1, name: 'Printer 1', wled_config: {
          enabled: true, base_url: 'http://wled.local', presets: { printing: 3 }, finished_timeout_seconds: 0,
        },
      }])),
      http.post('/api/v1/printers/1/wled/presets', () => {
        onPresetRequest();
        return HttpResponse.json([{ id: 3, name: 'Printing' }]);
      }),
    );
    function Actor() { return <span>{useAuth().user?.username}</span>; }

    it('shows WLED and loads presets with printers:update', async () => {
      asUser(['settings:read', 'printers:update']);
      let presetRequests = 0;
      serveWledPrinter(() => { presetRequests += 1; });
      render(<><Actor /><SettingsPage /></>);
      await screen.findByText('wled-user');
      await userEvent.click(await screen.findByRole('button', { name: 'WLED' }));
      expect(await screen.findByText('1 presets loaded')).toBeInTheDocument();
      expect(document.getElementById('card-wled')).not.toBeNull();
      expect(presetRequests).toBeGreaterThan(0);
    }, 15_000);

    it('hides WLED from navigation and search without printers:update', async () => {
      asUser(['settings:read']);
      let presetRequests = 0;
      serveWledPrinter(() => { presetRequests += 1; });
      render(<><Actor /><SettingsPage /></>);
      await screen.findByText('wled-user');
      await act(() => new Promise(resolve => setTimeout(resolve, 150)));
      expect(screen.queryByRole('button', { name: 'WLED' })).toBeNull();
      await userEvent.type(screen.getByPlaceholderText(/Search settings/), 'wled');
      expect(screen.queryByText('WLED')).toBeNull();
      expect(document.getElementById('card-wled')).toBeNull();
      expect(presetRequests).toBe(0);
    }, 15_000);

    it('redirects an unauthorized WLED deep link without mounting or loading presets', async () => {
      asUser(['settings:read']);
      window.history.replaceState({}, '', '/settings?tab=wled');
      let presetRequests = 0;
      serveWledPrinter(() => { presetRequests += 1; });
      render(<><Actor /><SettingsPage /></>);
      await screen.findByText('wled-user');
      await waitFor(() => expect(window.location.search).toBe(''));
      expect(screen.queryByRole('button', { name: 'WLED' })).toBeNull();
      expect(document.getElementById('card-wled')).toBeNull();
      expect(presetRequests).toBe(0);
    }, 15_000);
  });

  describe('Auto-queue routing – auto_queue_rebalance_models', () => {
    const LABEL = 'Rebalance across printer models';

    const switchToPrintingTab = async (user: ReturnType<typeof userEvent.setup>) => {
      render(<SettingsPage />);
      await user.click(await screen.findByText('Printing'));
      await screen.findByText(LABEL);
    };

    it('renders off when the server has never set it', async () => {
      const user = userEvent.setup();
      await switchToPrintingTab(user);
      expect(toggleFor(LABEL)).not.toBeChecked();
    });

    it('sends auto_queue_rebalance_models: true once switched on', async () => {
      let receivedBody: Record<string, unknown> | null = null;
      server.use(
        http.put('/api/v1/settings/', async ({ request }) => {
          receivedBody = (await request.json()) as Record<string, unknown>;
          return HttpResponse.json({ ...mockSettings, ...receivedBody });
        }),
      );
      const user = userEvent.setup();
      await switchToPrintingTab(user);

      await user.click(toggleFor(LABEL));
      expect(toggleFor(LABEL)).toBeChecked();
      await waitFor(() => expect(receivedBody).not.toBeNull());
      expect(receivedBody).toMatchObject({ auto_queue_rebalance_models: true });
    });
  });

  it('saves the compatible Auto Queue fallback switch', async () => {
    let receivedBody: Record<string, unknown> | null = null;
    server.use(http.put('/api/v1/settings/', async ({ request }) => {
      receivedBody = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ ...mockSettings, ...receivedBody });
    }));
    const user = userEvent.setup();
    render(<SettingsPage />);
    await user.click(await screen.findByText('Printing'));
    const toggle = toggleFor('Use compatible printers in Auto Queue');
    expect(toggle).not.toBeChecked();
    await user.click(toggle);
    await waitFor(() => expect(receivedBody).toMatchObject({ auto_queue_compatible_models: true }));
  });

  it('saves automatic failed returns as an explicit opt-in with visible limits', async () => {
    let receivedBody: Record<string, unknown> | null = null;
    server.use(http.put('/api/v1/settings/', async ({ request }) => {
      receivedBody = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ ...mockSettings, ...receivedBody });
    }));
    const user = userEvent.setup();
    render(<SettingsPage />);
    await user.click(await screen.findByText('Printing'));
    const checkbox = await screen.findByRole('checkbox', { name: /^Automatically return failed AutoQueue prints/ });
    expect(checkbox).not.toBeChecked();
    expect(checkbox).toHaveAccessibleDescription(/up to twice after a confirmed print failure and a two-minute cooldown/);
    expect(checkbox).toHaveAccessibleDescription(/job refused before sending can return immediately under its own limit/);
    await user.click(checkbox);
    await waitFor(() => expect(receivedBody).toMatchObject({ auto_queue_return_failed: true }));
  });

  it('offers the four AutoQueue printer orders, fewest hours by default, and saves the chosen one', async () => {
    let receivedBody: Record<string, unknown> | null = null;
    server.use(http.put('/api/v1/settings/', async ({ request }) => {
      receivedBody = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ ...mockSettings, ...receivedBody });
    }));
    const user = userEvent.setup();
    render(<SettingsPage />);
    await user.click(await screen.findByText('Printing'));
    const select = await screen.findByLabelText('Pick the printer');
    expect(select).toHaveValue('fewest_hours');
    expect(within(select).getAllByRole('option').map((option) => (option as HTMLOptionElement).value)).toEqual([
      'fewest_hours', 'most_hours', 'least_recently_used', 'priority',
    ]);
    await user.selectOptions(select, 'priority');
    await waitFor(() => expect(receivedBody).toMatchObject({ model_dispatch_order: 'priority' }));
  });

  describe('Usage accuracy – runout_archive_spool_enabled', () => {
    const LABEL = 'Archive the spool it closed';

    const openFilamentTab = async (user: ReturnType<typeof userEvent.setup>) => {
      render(<SettingsPage />);
      const tab = await waitFor(() => {
        const buttons = screen.getAllByText('Filament').map((el) => el.closest('button')).filter((el): el is HTMLButtonElement => !!el);
        expect(buttons.length).toBeGreaterThan(0);
        return buttons[0];
      });
      await user.click(tab);
      await screen.findByText(LABEL, {}, { timeout: 5000 });
    };

    it('renders off, and switchable, when the server has never set it', async () => {
      const user = userEvent.setup();
      await openFilamentTab(user);
      expect(toggleFor(LABEL)).not.toBeChecked();
      expect(toggleFor(LABEL)).not.toBeDisabled();
    }, 15000);

    it('sends runout_archive_spool_enabled: true once switched on', async () => {
      let receivedBody: Record<string, unknown> | null = null;
      server.use(
        http.put('/api/v1/settings/', async ({ request }) => {
          receivedBody = (await request.json()) as Record<string, unknown>;
          return HttpResponse.json({ ...mockSettings, ...receivedBody });
        }),
      );
      const user = userEvent.setup();
      await openFilamentTab(user);

      await user.click(toggleFor(LABEL));
      expect(toggleFor(LABEL)).toBeChecked();
      await waitFor(() => expect(receivedBody).not.toBeNull(), { timeout: 5000 });
      expect(receivedBody).toMatchObject({ runout_archive_spool_enabled: true });
    }, 15000);

    it('reads off and cannot be switched while the zero-point is off, whatever it stored', async () => {
      server.use(
        http.get('/api/v1/settings/', () =>
          HttpResponse.json({ ...mockSettings, runout_zero_point_enabled: false, runout_archive_spool_enabled: true }),
        ),
      );
      const user = userEvent.setup();
      await openFilamentTab(user);
      expect(toggleFor(LABEL)).toBeDisabled();
      expect(toggleFor(LABEL)).not.toBeChecked();
    }, 15000);
  });

  describe('Camera tab', () => {
    const tabButton = async (label: string) =>
      waitFor(() => {
        const buttons = screen.getAllByText(label).map((el) => el.closest('button')).filter((el): el is HTMLButtonElement => !!el);
        expect(buttons.length).toBeGreaterThan(0);
        return buttons[0];
      });
    const openTab = async (label: string) => userEvent.setup().click(await tabButton(label));
    const overlayToken = (id: number, name: string) => ({
      id, user_id: 1, name, scope: 'overlay', lookup_prefix: `0000000${id}`, token: null,
      token_identity: `identity-${id}`, created_at: '2026-01-01T00:00:00', expires_at: '2099-01-01T00:00:00', last_used_at: null,
    });

    beforeEach(() => {
      server.use(
        http.get('/api/v1/auth/tokens', () => HttpResponse.json([])),
        http.get('/api/v1/auth/tokens/all', () => HttpResponse.json([])),
        http.get('/api/v1/users/slim', () => HttpResponse.json([])),
      );
    });

    it('holds every camera card: view mode, light, external and other cameras, tokens, overlay builder', async () => {
      render(<SettingsPage />);
      await openTab('Camera');
      expect(await screen.findByText('Camera View Mode', {}, { timeout: 5000 })).toBeInTheDocument();
      expect(toggleFor('Light for the camera')).toBeInTheDocument();
      expect(screen.getByRole('heading', { name: 'External Cameras' })).toBeInTheDocument();
      expect(screen.getByText('Other cameras')).toBeInTheDocument();
      expect(screen.getByRole('heading', { name: 'Camera and monitor tokens' })).toBeInTheDocument();
      expect(screen.getByRole('heading', { name: 'Streaming Overlay' })).toBeInTheDocument();
      // The cards the search and old links address by id.
      for (const id of ['card-camera', 'card-camera-tokens', 'card-stream-overlay']) {
        expect(document.getElementById(id), id).not.toBeNull();
      }
      expect(new URL(window.location.href).searchParams.get('tab')).toBe('camera');
    }, 15000);

    it('leaves no camera card on Printing', async () => {
      render(<SettingsPage />);
      await openTab('Printing');
      await screen.findByRole('heading', { name: 'Saved Print Profiles' }, { timeout: 5000 });
      expect(screen.queryByText('Camera View Mode')).not.toBeInTheDocument();
      expect(screen.queryByText('Other cameras')).not.toBeInTheDocument();
    }, 15000);

    it('API Keys keeps a pointer to the tokens, and the pointer opens the Camera tab', async () => {
      render(<SettingsPage />);
      await openTab('API Keys');
      await screen.findByText('Create Key', {}, { timeout: 5000 });
      expect(screen.queryByRole('heading', { name: 'Streaming Overlay' })).not.toBeInTheDocument();
      expect(document.getElementById('card-camera-tokens')).toBeNull();
      const pointer = document.getElementById('card-camera-tokens-pointer');
      expect(pointer).not.toBeNull();
      expect(within(pointer!).getByText(/status monitor/i)).toBeInTheDocument();
      await userEvent.setup().click(within(pointer!).getByRole('button', { name: 'Open camera settings' }));
      expect(await screen.findByRole('heading', { name: 'Streaming Overlay' })).toBeInTheDocument();
      expect(document.getElementById('card-camera-tokens')).not.toBeNull();
      expect(new URL(window.location.href).searchParams.get('tab')).toBe('camera');
    }, 15000);

    it.each([
      ['/settings?tab=apikeys#card-camera-tokens', 'card-camera-tokens'],
      ['/settings?tab=apikeys#card-stream-overlay', 'card-stream-overlay'],
      ['/settings?tab=printing#card-camera', 'card-camera'],
      ['/settings?tab=camera', 'card-camera'],
    ])('an old address %s lands on its card in the Camera tab', async (address, cardId) => {
      window.history.replaceState({}, '', address);
      const seen: string[] = [];
      const original = Element.prototype.scrollIntoView;
      Element.prototype.scrollIntoView = function scrollIntoView(this: Element) { seen.push(this.id); };
      try {
        render(<SettingsPage />);
        await waitFor(() => expect(document.getElementById(cardId)).not.toBeNull(), { timeout: 5000 });
        expect(await screen.findByText('Camera View Mode')).toBeInTheDocument();
        if (address.includes('#')) await waitFor(() => expect(seen).toContain(cardId));
      } finally {
        Element.prototype.scrollIntoView = original;
      }
    }, 15000);

    it('an API Keys address that names no camera card still opens API Keys', async () => {
      window.history.replaceState({}, '', '/settings?tab=apikeys#card-mcp');
      render(<SettingsPage />);
      expect(await screen.findByText('Create Key', {}, { timeout: 5000 })).toBeInTheDocument();
      expect(screen.queryByText('Camera View Mode')).not.toBeInTheDocument();
    }, 15000);

    it('finds the moved cards through the settings search, under Camera', async () => {
      const user = userEvent.setup();
      render(<SettingsPage />);
      const search = await screen.findByPlaceholderText(/search/i);
      const nav = screen.getByRole('navigation', { name: 'Settings sections' });
      /** The page a search hit is listed under: the row of the list item around its own. */
      const pageOf = (hit: HTMLElement) => hit.closest('li')!.parentElement!.closest('li')!.querySelector(':scope > div > button:last-of-type')!;
      await user.type(search, 'overlay');
      const hit = await within(nav).findByRole('button', { name: 'Streaming Overlay' });
      expect(pageOf(hit)).toHaveTextContent('Camera');
      await user.click(hit);
      expect(await screen.findByRole('heading', { name: 'Streaming Overlay' })).toBeInTheDocument();
      await user.clear(search);
      await user.type(search, 'token');
      const tokens = await within(nav).findByRole('button', { name: 'Camera and monitor tokens' });
      expect(pageOf(tokens)).toHaveTextContent('Camera');
    }, 15000);

    it('a settings reader with no camera right still sees the tab and its camera card, but no door to create a token', async () => {
      server.use(
        http.get('/api/v1/auth/me', () => HttpResponse.json({ id: 25, username: 'delegated', role: 'user', is_admin: false, is_active: true, groups: [], permissions: ['settings:read'] })),
      );
      function Actor() { return <span>{useAuth().user?.username}</span>; }
      render(<><Actor /><SettingsPage /></>);
      await screen.findByText('delegated');
      await openTab('Camera');
      expect(await screen.findByText('Camera View Mode', {}, { timeout: 5000 })).toBeInTheDocument();
      expect(screen.getByRole('heading', { name: 'Camera and monitor tokens' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Create token' })).not.toBeInTheDocument();
    }, 15000);

    it('a token the overlay builder creates appears in the token list above it', async () => {
      let tokens = [overlayToken(1, 'Wall display')];
      let reads = 0;
      server.use(
        http.get('/api/v1/auth/tokens', () => { reads += 1; return HttpResponse.json(tokens); }),
        http.get('/api/v1/printers', () => HttpResponse.json([{ id: 1, name: 'X1 Carbon', ip_address: '192.168.1.100', serial_number: '00M09A350100001', model: 'X1C' }])),
        http.get('/api/v1/printers/', () => HttpResponse.json([{ id: 1, name: 'X1 Carbon', ip_address: '192.168.1.100', serial_number: '00M09A350100001', model: 'X1C' }])),
        http.post('/api/v1/auth/tokens', async () => {
          tokens = [...tokens, overlayToken(2, 'OBS scene')];
          return HttpResponse.json({ ...overlayToken(2, 'OBS scene'), token: 'bblt_0a1b2c3d_SECRETSECRETSECRETSECRETSECRET00' }, { status: 201 });
        }),
      );
      const actor = userEvent.setup();
      render(<SettingsPage />);
      await openTab('Camera');
      const tokensCard = (await screen.findByRole('heading', { name: 'Camera and monitor tokens' }, { timeout: 5000 })).closest<HTMLElement>('[class*="card-shadow"]')!;
      await within(tokensCard).findByText('Wall display');
      const before = reads;
      const builderCard = screen.getByRole('heading', { name: 'Streaming Overlay' }).closest<HTMLElement>('[class*="card-shadow"]')!;
      await actor.click(await within(builderCard).findByRole('button', { name: 'Create token' }, { timeout: 5000 }));
      await actor.type(within(builderCard).getByLabelText('Token name'), 'OBS scene');
      await actor.click(within(builderCard).getByRole('button', { name: 'Create' }));
      await within(tokensCard).findByText('OBS scene', {}, { timeout: 5000 });
      expect(reads).toBe(before + 1);
    }, 20000);
  });

});
