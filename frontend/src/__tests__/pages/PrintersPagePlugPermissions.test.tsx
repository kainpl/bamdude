/**
 * The printer card's plug controls ask the permission their request needs
 * (upstream #3855).
 *
 * - The auto-off toggle saves a plug setting (PATCH), so it follows
 *   smart_plugs:update — it used to ask smart_plugs:control, which let a
 *   control-only user press a toggle the server refused and kept an
 *   update-only user from one it would accept.
 * - The Home Assistant entity buttons and the toolbar's power-on menu switch
 *   plugs (/control), so they follow smart_plugs:control.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import { api } from '../../api/client';

const permissions = { granted: [] as string[] };

const mockUseAuth = {
  user: { id: 1, username: 'operator', permissions: [] as string[] },
  authEnabled: true,
  requiresSetup: false,
  loading: false,
  isAdmin: false,
  login: vi.fn(),
  loginWithToken: vi.fn(),
  logout: vi.fn(),
  refreshUser: vi.fn(),
  refreshAuth: vi.fn(),
  hasPermission: vi.fn((permission: string) => permissions.granted.includes(permission)),
  hasAnyPermission: vi.fn(() => true),
  hasAllPermissions: vi.fn(() => true),
  canModify: vi.fn(() => true),
};

vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => mockUseAuth };
});

import { render } from '../utils';
import { expectRefused } from '../helpers/refusedControl';
import { PrintersPage } from '../../pages/PrintersPage';

const NO_CONTROL = 'You do not have permission to control smart plugs';
const NO_UPDATE = 'You do not have permission to change smart plugs';

const PRINTER = {
  id: 1,
  name: 'Workhorse',
  ip_address: '192.168.1.100',
  serial_number: '01P00A000000001',
  access_code: '12345678',
  model: 'X1C',
  enabled: true,
  nozzle_diameter: 0.4,
  nozzle_type: 'stainless_steel',
  location: null,
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
};

const status = (connected: boolean) => ({
  connected,
  state: 'IDLE',
  progress: 0,
  layer_num: 0,
  total_layers: 0,
  temperatures: { nozzle: 25, bed: 25, chamber: 25 },
  remaining_time: 0,
  filename: null,
  wifi_signal: -50,
  vt_tray: [],
});

const PLUG = {
  id: 4,
  name: 'Workhorse Plug',
  plug_type: 'tasmota',
  enabled: true,
  printer_id: 1,
  is_main_plug: true,
  controls_printer_power: true,
  auto_off: false,
  auto_off_executed: false,
};

const SCRIPT = {
  id: 9,
  name: 'Lights',
  plug_type: 'homeassistant',
  enabled: true,
  printer_id: 1,
  ha_entity_id: 'script.workshop_lights',
};

const BASE = ['printers:read', 'smart_plugs:read'];

function serve(connected = true) {
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([PRINTER])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(status(connected))),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
    http.get('/api/v1/smart-plugs/', () => HttpResponse.json([PLUG])),
    http.get('/api/v1/smart-plugs/by-printer/batch', () =>
      HttpResponse.json({ '1': { main: PLUG, scripts: [SCRIPT] } }),
    ),
    http.get('/api/v1/smart-plugs/4/status', () =>
      HttpResponse.json({ state: 'ON', reachable: true, energy: null }),
    ),
  );
}

let control: ReturnType<typeof vi.spyOn>;
let update: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  permissions.granted = [...BASE];
  vi.spyOn(api, 'getSmartPlugs');
  control = vi.spyOn(api, 'controlSmartPlug').mockResolvedValue({ success: true } as never);
  update = vi.spyOn(api, 'updateSmartPlug').mockResolvedValue(PLUG as never);
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.removeItem('hideDisconnectedPrinters');
});

const autoOffToggle = () => screen.findByRole('button', { name: 'Auto power-off after print' });

describe('the auto-off toggle on a printer card', () => {
  it('follows smart_plugs:update — a control-only user is refused', async () => {
    permissions.granted = [...BASE, 'smart_plugs:control'];
    serve();
    const user = userEvent.setup();
    render(<PrintersPage />);

    // Its name stays the toggle's; the refusal is its description and hint.
    const toggle = await autoOffToggle();
    expectRefused(toggle, NO_UPDATE);
    await user.click(toggle);
    expect(update).not.toHaveBeenCalled();
  });

  it('is offered to an update-only user, and saves the plug setting', async () => {
    permissions.granted = [...BASE, 'smart_plugs:update'];
    serve();
    const user = userEvent.setup();
    render(<PrintersPage />);

    const toggle = await autoOffToggle();
    expect(toggle).toBeEnabled();
    expect(toggle).toHaveAttribute('data-hint', 'Auto power-off after print');
    await user.click(toggle);
    await waitFor(() => expect(update).toHaveBeenCalledWith(4, { auto_off: true }));
  });
});

describe('the plug On / Off on a printer card', () => {
  it('are refused without smart_plugs:control – focusable, saying why – and send nothing', async () => {
    serve();
    const user = userEvent.setup();
    render(<PrintersPage />);

    // The plug reads ON, so Off is the one its state would offer.
    const off = await screen.findByRole('button', { name: 'Off' });
    expectRefused(off, NO_CONTROL);
    await user.click(off);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(control).not.toHaveBeenCalled();
  });
});

describe('the Home Assistant entity buttons on a printer card', () => {
  it('are disabled without smart_plugs:control and send nothing', async () => {
    serve();
    const user = userEvent.setup();
    render(<PrintersPage />);

    const button = await screen.findByRole('button', { name: /Lights/ });
    expectRefused(button, NO_CONTROL);
    await user.click(button);
    expect(control).not.toHaveBeenCalled();
  });

  it('name what they do in the reader’s language with smart_plugs:control', async () => {
    permissions.granted = [...BASE, 'smart_plugs:control'];
    serve();
    const user = userEvent.setup();
    render(<PrintersPage />);

    const button = await screen.findByRole('button', { name: /Lights/ });
    expect(button).toBeEnabled();
    expect(button).toHaveAttribute('data-hint', 'Run script.workshop_lights');
    await user.click(button);
    await waitFor(() => expect(control).toHaveBeenCalledWith(9, 'on'));
  });
});

describe('the power-on menu for hidden offline printers', () => {
  // jsdom measures no width, so the toolbar folds into its menus; the power
  // menu is then reached through Actions.
  const openActions = async (user: ReturnType<typeof userEvent.setup>) => {
    await waitFor(() => expect(api.getSmartPlugs).toHaveBeenCalled());
    await user.click(await screen.findByRole('button', { name: 'Actions' }));
    return screen.findByRole('button', { name: /Power On/ });
  };

  it('is disabled without smart_plugs:control', async () => {
    localStorage.setItem('hideDisconnectedPrinters', 'true');
    serve(false);
    const user = userEvent.setup();
    render(<PrintersPage />);

    const menu = await openActions(user);
    expectRefused(menu, NO_CONTROL);
    await user.click(menu);
    expect(menu).toHaveAttribute('aria-expanded', 'false');
  });

  it('is offered with smart_plugs:control', async () => {
    localStorage.setItem('hideDisconnectedPrinters', 'true');
    permissions.granted = [...BASE, 'smart_plugs:control'];
    serve(false);
    const user = userEvent.setup();
    render(<PrintersPage />);

    const menu = await openActions(user);
    expect(menu).toBeEnabled();
    expect(menu).not.toHaveAttribute('data-hint');
  });
});
