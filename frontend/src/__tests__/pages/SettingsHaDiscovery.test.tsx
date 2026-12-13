/**
 * Home Assistant discovery under MQTT (upstream #3724): a switch saved with the
 * rest of the MQTT connection, and a discovery prefix that may not equal the
 * topic prefix. Ours: MQTT is saved by its own "Save connection" button, never
 * by the page's autosave, so a refused prefix keeps that button back.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { SettingsPage } from '../../pages/SettingsPage';
import { server } from '../mocks/server';

const baseSettings = {
  save_thumbnails: true,
  capture_finish_photo: true,
  default_filament_cost: 25.0,
  currency: 'USD',
  time_format: 'system',
  date_format: 'system',
  external_url: window.location.origin,
  mqtt_enabled: true,
  mqtt_broker: 'broker.example',
  mqtt_port: 1883,
  mqtt_username: '',
  mqtt_password: '',
  mqtt_topic_prefix: 'bamdude',
  mqtt_use_tls: false,
  mqtt_tls_verify: false,
  mqtt_ha_discovery_enabled: false,
  mqtt_ha_discovery_prefix: 'homeassistant',
  spoolman_enabled: false,
  ha_enabled: false,
  ha_url: '',
  ha_token: '',
  check_updates: false,
  check_printer_firmware: false,
};

describe('Settings – Home Assistant discovery (upstream #3724)', () => {
  let saves: Record<string, unknown>[];

  function serve(overrides: Record<string, unknown> = {}) {
    const settings = { ...baseSettings, ...overrides };
    server.use(
      http.get('/api/v1/settings/', () => HttpResponse.json(settings)),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        saves.push(body);
        return HttpResponse.json({ ...settings, ...body });
      }),
    );
  }

  beforeEach(() => {
    window.history.replaceState({}, '', '/');
    saves = [];
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
      http.get('/api/v1/notifications/', () => HttpResponse.json([])),
      http.get('/api/v1/api-keys/', () => HttpResponse.json([])),
      http.get('/api/v1/virtual-printer/status', () => HttpResponse.json({ running: false })),
      http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: false, requires_setup: false })),
    );
  });

  async function openMqttCard() {
    render(<SettingsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Network' }));
    const card = (await screen.findByRole('heading', { name: 'MQTT Publishing' })).closest<HTMLElement>('[class*="card-shadow"]')!;
    // The page holds back auto-save briefly after the settings load.
    await act(() => new Promise((resolve) => setTimeout(resolve, 150)));
    return card;
  }

  it('is off by default and hides the prefix', async () => {
    serve();
    const card = await openMqttCard();

    expect(within(card).getByRole('checkbox', { name: 'Home Assistant discovery' })).not.toBeChecked();
    expect(within(card).queryByLabelText('Discovery prefix')).not.toBeInTheDocument();
  }, 20_000);

  it('is saved with the MQTT connection, not by the autosave', async () => {
    serve();
    const card = await openMqttCard();

    fireEvent.click(within(card).getByRole('checkbox', { name: 'Home Assistant discovery' }));
    expect(within(card).getByLabelText('Discovery prefix')).toHaveValue('homeassistant');
    await act(() => new Promise((resolve) => setTimeout(resolve, 750)));
    expect(saves).toEqual([]);

    fireEvent.click(within(card).getByRole('button', { name: 'Save connection' }));
    await waitFor(() => expect(saves).toHaveLength(1));
    expect(saves[0]).toMatchObject({ mqtt_ha_discovery_enabled: true, mqtt_ha_discovery_prefix: 'homeassistant' });
  }, 20_000);

  it('warns when the discovery prefix equals the topic prefix and keeps the save back', async () => {
    serve({ mqtt_ha_discovery_enabled: true, mqtt_ha_discovery_prefix: 'bamdude/' });
    const card = await openMqttCard();

    expect(within(card).getByRole('alert')).toHaveTextContent('The discovery prefix must differ from the topic prefix.');
    fireEvent.change(within(card).getByLabelText('Discovery prefix'), { target: { value: ' bamdude ' } });
    expect(within(card).getByRole('button', { name: 'Save connection' })).toBeDisabled();

    fireEvent.change(within(card).getByLabelText('Discovery prefix'), { target: { value: 'bamdude-ha' } });
    expect(within(card).queryByRole('alert')).not.toBeInTheDocument();
    fireEvent.click(within(card).getByRole('button', { name: 'Save connection' }));
    await waitFor(() => expect(saves).toHaveLength(1));
    expect(saves[0]).toMatchObject({ mqtt_ha_discovery_prefix: 'bamdude-ha' });
  }, 20_000);

  it('warns about a wildcard in the discovery prefix', async () => {
    serve({ mqtt_ha_discovery_enabled: true, mqtt_ha_discovery_prefix: 'home+assistant' });
    const card = await openMqttCard();

    expect(within(card).getByRole('alert')).toHaveTextContent('The discovery prefix cannot contain + or #.');
    fireEvent.change(within(card).getByLabelText('Discovery prefix'), { target: { value: 'home#assistant' } });
    expect(within(card).getByRole('button', { name: 'Save connection' })).toBeDisabled();
  }, 20_000);

  it('raises no prefix warning while MQTT is off, since nothing is kept back', async () => {
    serve({ mqtt_enabled: false, mqtt_password_configured: true, mqtt_ha_discovery_enabled: true, mqtt_ha_discovery_prefix: 'bamdude' });
    const card = await openMqttCard();

    expect(within(card).getByLabelText('Discovery prefix')).toHaveValue('bamdude');
    expect(within(card).queryByRole('alert')).not.toBeInTheDocument();
  }, 20_000);

  it('shows no warning for different prefixes', async () => {
    serve({ mqtt_ha_discovery_enabled: true });
    const card = await openMqttCard();

    expect(within(card).queryByRole('alert')).not.toBeInTheDocument();
    expect(within(card).getByText("Home Assistant's default is homeassistant. Change it only if you changed it there.")).toBeInTheDocument();
  }, 20_000);
});
