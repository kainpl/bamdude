/**
 * The BIQU Panda Breath switch under MQTT (upstream #1466): saved with the rest
 * of the MQTT connection by its "Save connection" button (ours: never by the
 * page's autosave), and once saved on, each heater is listed with the printer
 * it is bound to.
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

describe('Settings – Panda Breath (upstream #1466)', () => {
  let saves: Record<string, unknown>[];
  let statusReads: number;

  function serve(panda_breath_enabled: boolean) {
    let settings = { ...baseSettings, panda_breath_enabled };
    server.use(
      http.get('/api/v1/settings/', () => HttpResponse.json(settings)),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        saves.push(body);
        settings = { ...settings, ...body };
        return HttpResponse.json(settings);
      }),
      http.get('/api/v1/settings/panda-breath/status', () => {
        statusReads += 1;
        return HttpResponse.json({
          enabled: true,
          connected: true,
          devices: [
            { device_id: 'AABBCC', online: true, bound: true, printer_id: 3, printer_name: 'Workshop X1C' },
            { device_id: 'DDEEFF', online: false, bound: false, printer_id: null, printer_name: null },
            { device_id: '112233', online: true, bound: true, printer_id: null, printer_name: null },
          ],
        });
      }),
    );
  }

  beforeEach(() => {
    window.history.replaceState({}, '', '/');
    saves = [];
    statusReads = 0;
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

  it('is saved with the MQTT connection, not by the autosave', async () => {
    serve(false);
    const card = await openMqttCard();

    fireEvent.click(within(card).getByRole('checkbox', { name: 'BIQU Panda Breath' }));
    await act(() => new Promise((resolve) => setTimeout(resolve, 750)));
    expect(saves).toEqual([]);

    fireEvent.click(within(card).getByRole('button', { name: 'Save connection' }));
    await waitFor(() => expect(saves).toHaveLength(1));
    expect(saves[0]).toMatchObject({ panda_breath_enabled: true });
  }, 20_000);

  it('lists each heater with the printer it is bound to, or says BamDude has no such printer', async () => {
    serve(true);
    const card = await openMqttCard();

    expect(await within(card).findByText('AABBCC')).toBeInTheDocument();
    expect(within(card).getByText('bound to Workshop X1C')).toBeInTheDocument();
    expect(within(card).getByText('not bound to a printer')).toBeInTheDocument();
    expect(within(card).getByText('bound to a printer not added here')).toBeInTheDocument();
  }, 20_000);

  it('switched off, it asks for and lists nothing', async () => {
    serve(false);
    const card = await openMqttCard();

    expect(within(card).getByRole('checkbox', { name: 'BIQU Panda Breath' })).not.toBeChecked();
    expect(within(card).queryByText('AABBCC')).not.toBeInTheDocument();
    expect(statusReads).toBe(0);
  }, 20_000);

  it('saved off, the list goes', async () => {
    serve(true);
    const card = await openMqttCard();
    await within(card).findByText('AABBCC');

    fireEvent.click(within(card).getByRole('checkbox', { name: 'BIQU Panda Breath' }));
    fireEvent.click(within(card).getByRole('button', { name: 'Save connection' }));

    await waitFor(() => expect(saves).toHaveLength(1));
    expect(saves[0]).toMatchObject({ panda_breath_enabled: false });
    await waitFor(() => expect(within(card).queryByText('AABBCC')).not.toBeInTheDocument());
  }, 20_000);
});
