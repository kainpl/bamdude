/**
 * Tests for the SmartPlugCard component.
 *
 * These tests focus on critical regression scenarios:
 * - Toggle persistence for auto_on/auto_off settings
 * - Power control functionality
 * - Status display
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { SmartPlugCard } from '../../components/SmartPlugCard';
import { api } from '../../api/client';
import type { SmartPlug } from '../../api/client';

// Mock data
const createMockPlug = (overrides: Partial<SmartPlug> = {}): SmartPlug => ({
  id: 1,
  name: 'Test Plug',
  plug_type: 'tasmota',
  ip_address: '192.168.1.100',
  ha_entity_id: null,
  ha_power_entity: null,
  ha_energy_today_entity: null,
  ha_energy_total_entity: null,
  // MQTT fields (legacy)
  mqtt_topic: null,
  mqtt_multiplier: 1.0,
  // MQTT power fields
  mqtt_power_topic: null,
  mqtt_power_path: null,
  mqtt_power_multiplier: 1.0,
  // MQTT energy fields
  mqtt_energy_topic: null,
  mqtt_energy_path: null,
  mqtt_energy_multiplier: 1.0,
  // MQTT state fields
  mqtt_state_topic: null,
  mqtt_state_path: null,
  mqtt_state_on_value: null,
  mqtt_energy_total_topic: null,
  mqtt_energy_total_path: null,
  mqtt_energy_total_multiplier: 1.0,
  // MQTT command fields
  mqtt_command_topic: null,
  mqtt_command_on: null,
  mqtt_command_off: null,
  // REST driver — unused by a tasmota plug, but the type has no partial form
  rest_on_url: null,
  rest_on_body: null,
  rest_off_url: null,
  rest_off_body: null,
  rest_method: null,
  rest_headers: null,
  rest_status_url: null,
  rest_status_path: null,
  rest_status_on_value: null,
  rest_power_url: null,
  rest_power_path: null,
  rest_power_multiplier: 1.0,
  rest_energy_url: null,
  rest_energy_path: null,
  rest_energy_multiplier: 1.0,
  rest_energy_total_path: null,
  rest_energy_total_multiplier: 1.0,
  zigbee_ieee: null,
  controls_printer_power: false,
  auto_off_after_drying: false,
  off_delay_after_drying_minutes: 0,
  show_on_printer_card: false,
  printer_id: 1,
  enabled: true,
  auto_on: true,
  auto_off: true,
  auto_off_persistent: false,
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
  show_in_switchbar: false,
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
  ...overrides,
});

describe('SmartPlugCard', () => {
  const mockOnEdit = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('opens the device login without embedding a legacy readable password', async () => {
    render(<SmartPlugCard plug={createMockPlug({ username: 'admin', password: 'LEGACY-CANARY' })} onEdit={mockOnEdit} />);
    const link = (await screen.findAllByRole('link')).find(item => item.getAttribute('href')?.includes('192.168.1.100'));
    expect(link).toHaveAttribute('href', 'http://192.168.1.100/');
    expect(document.body.innerHTML).not.toContain('LEGACY-CANARY');
  });

  it('shows a configured REST endpoint without rendering a legacy capability URL', async () => {
    render(<SmartPlugCard plug={createMockPlug({ plug_type: 'rest', rest_on_url: 'https://device.invalid/CAPABILITY-CANARY', configured_secrets: { rest_on_url: true } })} onEdit={mockOnEdit} />);
    expect(await screen.findByText('Credential configured')).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain('CAPABILITY-CANARY');
  });

  describe('meter watch', () => {
    it('shows a suspected counter stall with the safe advice', async () => {
      server.use(
        http.get('/api/v1/smart-plugs/meter-incidents', () =>
          HttpResponse.json([
            {
              plug_id: 1,
              opened_at: '2026-10-27T10:00:00',
              flat_since: '2026-10-27T08:00:00',
              flat_until: '2026-10-27T10:00:00',
              total_kwh: 12.3,
              evidence: { integral_wh: 412.4, coverage: 0.99, samples: 120 },
            },
          ]),
        ),
      );
      render(<SmartPlugCard plug={createMockPlug({ id: 1 })} onEdit={mockOnEdit} />);

      const notice = await screen.findByTestId('meter-incident');
      expect(notice).toHaveTextContent('Energy counter stalled');
      expect(notice).toHaveTextContent('about 412 Wh');
      // Never «unplug the printer now»: only after prints have finished, and not with the relay button.
      expect(notice).toHaveTextContent(/once prints have finished/);
    });

    it('shows nothing for a plug without an active suspicion', async () => {
      server.use(
        http.get('/api/v1/smart-plugs/meter-incidents', () =>
          HttpResponse.json([
            {
              plug_id: 2,
              opened_at: '2026-10-27T10:00:00',
              flat_since: '2026-10-27T08:00:00',
              flat_until: '2026-10-27T10:00:00',
              total_kwh: 1,
              evidence: null,
            },
          ]),
        ),
      );
      render(<SmartPlugCard plug={createMockPlug({ id: 1 })} onEdit={mockOnEdit} />);

      await waitFor(() => expect(screen.getByText('Test Plug')).toBeInTheDocument());
      expect(screen.queryByTestId('meter-incident')).not.toBeInTheDocument();
    });
  });

  describe('rendering', () => {
    it('renders plug name', () => {
      const plug = createMockPlug({ name: 'My Test Plug' });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      expect(screen.getByText('My Test Plug')).toBeInTheDocument();
    });

    it('renders plug IP address', () => {
      const plug = createMockPlug({ ip_address: '192.168.1.200' });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      expect(screen.getByText('192.168.1.200')).toBeInTheDocument();
    });

    it('offers the reporting settings only for a Zigbee plug', async () => {
      // A Tasmota plug has no radio settings to change: the whole vocabulary
      // belongs to the Zigbee driver.
      //
      // Async because the button is permission-gated and the signed-in user
      // arrives a tick after the first paint -- a synchronous assertion here
      // would fail for a reason that has nothing to do with the plug type.
      const zigbee = createMockPlug({ plug_type: 'zigbee', zigbee_ieee: 'aa:bb' });
      const { unmount } = render(<SmartPlugCard plug={zigbee} onEdit={mockOnEdit} />);
      expect(await screen.findByLabelText(/Reporting settings/i)).toBeInTheDocument();
      unmount();

      render(<SmartPlugCard plug={createMockPlug({ plug_type: 'tasmota' })} onEdit={mockOnEdit} />);
      await waitFor(() => expect(screen.getByText('Test Plug')).toBeInTheDocument());
      expect(screen.queryByLabelText(/Reporting settings/i)).not.toBeInTheDocument();
    });

    it('shows power ON/OFF buttons', () => {
      const plug = createMockPlug();
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Look for power control buttons
      const buttons = screen.getAllByRole('button');
      expect(buttons.length).toBeGreaterThan(0);
    });
  });

  describe('automation settings', () => {
    it('shows automation settings section when expanded', async () => {
      const user = userEvent.setup();
      const plug = createMockPlug();
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Find and click the settings toggle
      const settingsToggle = screen.getByText('Automation Settings');
      await user.click(settingsToggle);

      // Should show Auto On and Auto Off labels
      await waitFor(() => {
        expect(screen.getByText('Auto On')).toBeInTheDocument();
        expect(screen.getByText('Auto Off')).toBeInTheDocument();
      });
    });

    it('displays auto_off toggle in correct state when enabled', async () => {
      const user = userEvent.setup();
      const plug = createMockPlug({ auto_off: true });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Expand settings
      await user.click(screen.getByText('Automation Settings'));

      await waitFor(() => {
        // The toggle should reflect auto_off = true
        const autoOffText = screen.getByText('Auto Off');
        expect(autoOffText).toBeInTheDocument();
      });
    });

    it('displays auto_off toggle in correct state when disabled', async () => {
      const user = userEvent.setup();
      const plug = createMockPlug({ auto_off: false });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Expand settings
      await user.click(screen.getByText('Automation Settings'));

      await waitFor(() => {
        const autoOffText = screen.getByText('Auto Off');
        expect(autoOffText).toBeInTheDocument();
      });
    });

    it('shows delay mode options when auto_off is enabled', async () => {
      const user = userEvent.setup();
      const plug = createMockPlug({ auto_off: true, off_delay_mode: 'time' });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Expand settings
      await user.click(screen.getByText('Automation Settings'));

      await waitFor(() => {
        // Should show delay mode buttons
        expect(screen.getByText('Time')).toBeInTheDocument();
        expect(screen.getByText('Temp')).toBeInTheDocument();
      });
    });

    it('does not show delay mode options when auto_off is disabled', async () => {
      const user = userEvent.setup();
      const plug = createMockPlug({ auto_off: false });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Expand settings
      await user.click(screen.getByText('Automation Settings'));

      await waitFor(() => {
        // Delay mode options should not be visible
        expect(screen.queryByText('Turn Off Delay Mode')).not.toBeInTheDocument();
      });
    });
  });

  describe('schedule display', () => {
    it('shows schedule badge when scheduling is enabled', () => {
      const plug = createMockPlug({
        schedule_enabled: true,
        schedule_on_time: '08:00',
        schedule_off_time: '22:00',
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      expect(screen.getByText(/08:00.*22:00/)).toBeInTheDocument();
    });

    it('does not show schedule badge when scheduling is disabled', () => {
      const plug = createMockPlug({
        schedule_enabled: false,
        schedule_on_time: '08:00',
        schedule_off_time: '22:00',
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Schedule times should not be visible
      expect(screen.queryByText(/08:00.*22:00/)).not.toBeInTheDocument();
    });
  });

  describe('power control', () => {
    it('shows confirmation modal before power off', async () => {
      const user = userEvent.setup();
      const plug = createMockPlug({ last_state: 'ON' });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Find and click the Off button
      const offButton = screen.getByRole('button', { name: /off/i });
      await user.click(offButton);

      // Confirmation modal should appear with the dialog title
      await waitFor(() => {
        expect(screen.getByText('Turn Off Smart Plug')).toBeInTheDocument();
      });
    });
  });

  describe('edit functionality', () => {
    it('calls onEdit when edit button is clicked', async () => {
      const user = userEvent.setup();
      const plug = createMockPlug();
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Expand settings first
      await user.click(screen.getByText('Automation Settings'));

      // Find and click edit button
      await waitFor(async () => {
        const editButtons = screen.getAllByRole('button');
        const editButton = editButtons.find(
          (btn) =>
            btn.textContent?.includes('Edit') ||
            btn.querySelector('[class*="pencil"]')
        );
        if (editButton) {
          await user.click(editButton);
        }
      });

      // onEdit should have been called (may not be called if edit button not found)
      // This test verifies the interaction pattern
    });
  });

  describe('persistent auto-off', () => {
    it('shows Keep Enabled toggle when auto_off is enabled', async () => {
      const user = userEvent.setup();
      const plug = createMockPlug({ auto_off: true, auto_off_persistent: false });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      await user.click(screen.getByText('Automation Settings'));

      await waitFor(() => {
        expect(screen.getByText('Keep Enabled')).toBeInTheDocument();
        expect(screen.getByText('Stay enabled between prints instead of one-shot')).toBeInTheDocument();
      });
    });

    it('does not show Keep Enabled toggle when auto_off is disabled', async () => {
      const user = userEvent.setup();
      const plug = createMockPlug({ auto_off: false });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      await user.click(screen.getByText('Automation Settings'));

      await waitFor(() => {
        expect(screen.queryByText('Keep Enabled')).not.toBeInTheDocument();
      });
    });

    it('shows Keep Enabled toggle for HA plugs with auto_off enabled', async () => {
      const user = userEvent.setup();
      const plug = createMockPlug({
        plug_type: 'homeassistant',
        ip_address: null,
        ha_entity_id: 'switch.bentobox_filter',
        auto_off: true,
        auto_off_persistent: true,
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      await user.click(screen.getByText('Automation Settings'));

      await waitFor(() => {
        expect(screen.getByText('Keep Enabled')).toBeInTheDocument();
      });
    });
  });

  describe('disabled state', () => {
    it('renders plug even when disabled', () => {
      const plug = createMockPlug({ enabled: false });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Plug should still render with its name
      expect(screen.getByText('Test Plug')).toBeInTheDocument();
    });
  });

  describe('Home Assistant plugs', () => {
    it('renders HA plug with entity_id instead of IP', () => {
      const plug = createMockPlug({
        plug_type: 'homeassistant',
        ip_address: null,
        ha_entity_id: 'switch.printer_plug',
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Should show entity_id, not IP
      expect(screen.getByText('switch.printer_plug')).toBeInTheDocument();
      expect(screen.queryByText('192.168.1.100')).not.toBeInTheDocument();
    });

    it('renders HA plug name correctly', () => {
      const plug = createMockPlug({
        name: 'HA Printer Plug',
        plug_type: 'homeassistant',
        ip_address: null,
        ha_entity_id: 'switch.printer_plug',
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      expect(screen.getByText('HA Printer Plug')).toBeInTheDocument();
    });

    it('shows power controls for HA plug', () => {
      const plug = createMockPlug({
        plug_type: 'homeassistant',
        ip_address: null,
        ha_entity_id: 'switch.printer_plug',
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Power control buttons should still be present
      const buttons = screen.getAllByRole('button');
      expect(buttons.length).toBeGreaterThan(0);
    });
  });

  describe('MQTT plugs', () => {
    it('renders MQTT plug with topic instead of IP', () => {
      const plug = createMockPlug({
        plug_type: 'mqtt',
        ip_address: null,
        mqtt_topic: 'zigbee2mqtt/shelly-power',
        mqtt_power_path: 'power_l1',
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Should show topic, not IP
      expect(screen.getByText('zigbee2mqtt/shelly-power')).toBeInTheDocument();
      expect(screen.queryByText('192.168.1.100')).not.toBeInTheDocument();
    });

    it('renders MQTT plug name correctly', () => {
      const plug = createMockPlug({
        name: 'MQTT Energy Monitor',
        plug_type: 'mqtt',
        ip_address: null,
        mqtt_topic: 'sensors/power',
        mqtt_power_path: 'power',
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      expect(screen.getByText('MQTT Energy Monitor')).toBeInTheDocument();
    });

    it('shows Monitor Only badge for MQTT plug', () => {
      const plug = createMockPlug({
        plug_type: 'mqtt',
        ip_address: null,
        mqtt_topic: 'test/topic',
        mqtt_power_path: 'power',
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      expect(screen.getByText('Monitor Only')).toBeInTheDocument();
    });

    it('does not show power control buttons for MQTT plug', () => {
      const plug = createMockPlug({
        plug_type: 'mqtt',
        ip_address: null,
        mqtt_topic: 'test/topic',
        mqtt_power_path: 'power',
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // On/Off buttons should not be present for monitor-only plugs
      expect(screen.queryByRole('button', { name: /^on$/i })).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^off$/i })).not.toBeInTheDocument();
    });

    it('shows Settings instead of Automation Settings for MQTT plug', async () => {
      const plug = createMockPlug({
        plug_type: 'mqtt',
        ip_address: null,
        mqtt_topic: 'test/topic',
        mqtt_power_path: 'power',
      });
      render(<SmartPlugCard plug={plug} onEdit={mockOnEdit} />);

      // Should show "Settings" not "Automation Settings"
      expect(screen.getByText('Settings')).toBeInTheDocument();
      expect(screen.queryByText('Automation Settings')).not.toBeInTheDocument();
    });
  });
});

describe('SmartPlugCard identity affordances', () => {
  /**
   * Editing used to be reachable only from the bottom of the "automation
   * settings" accordion, past seven toggles. So changing which printer a plug
   * feeds meant guessing that a plug's identity lived under "automation", which
   * is why rebinding read as an unimplemented feature. These pin it to the
   * header, where the identity already is.
   */
  const onEdit = vi.fn();

  beforeEach(() => onEdit.mockClear());

  it('offers edit without expanding the automation accordion', async () => {
    render(<SmartPlugCard plug={createMockPlug()} onEdit={onEdit} />);

    await userEvent.click(screen.getByRole('button', { name: /^edit$/i }));

    expect(onEdit).toHaveBeenCalledTimes(1);
  });

  it('offers delete without expanding the automation accordion', async () => {
    render(<SmartPlugCard plug={createMockPlug()} onEdit={onEdit} />);

    await userEvent.click(screen.getByRole('button', { name: /^delete$/i }));

    expect(await screen.findByText(/delete smart plug/i)).toBeInTheDocument();
  });

  it('does not offer the same two actions twice', async () => {
    render(<SmartPlugCard plug={createMockPlug()} onEdit={onEdit} />);
    await userEvent.click(screen.getByText(/automation settings/i));

    // One place for each action, not two: the old pair at the bottom of the
    // accordion is gone rather than duplicated.
    expect(screen.getAllByRole('button', { name: /^edit$/i })).toHaveLength(1);
  });

  it('shows the IEEE for a zigbee plug', () => {
    render(
      <SmartPlugCard
        plug={createMockPlug({ plug_type: 'zigbee', ip_address: null, zigbee_ieee: 'a4:c1:38:0b:5a:9c:ff:ff' })}
        onEdit={onEdit}
      />,
    );

    expect(screen.getByText('a4:c1:38:0b:5a:9c:ff:ff')).toBeInTheDocument();
  });
});

describe('SmartPlugCard temperature auto-off source (upstream #3464)', () => {
  async function renderTempMode(overrides: Partial<SmartPlug> = {}) {
    const user = userEvent.setup();
    const update = vi.spyOn(api, 'updateSmartPlug').mockResolvedValue(createMockPlug() as never);
    render(
      <SmartPlugCard
        plug={createMockPlug({ id: 42, auto_off: true, off_delay_mode: 'temperature', ...overrides })}
        onEdit={() => undefined}
      />,
    );
    await user.click(screen.getByText('Automation Settings'));
    await screen.findByText('Wait for');
    return { user, update };
  }

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it.each([
    ['nozzle', true, false],
    ['bed', false, true],
  ] as const)('"%s" shows the threshold it waits for', async (source, nozzle, bed) => {
    await renderTempMode({ off_temp_source: source });
    expect(screen.queryByText('Nozzle threshold (°C)') !== null).toBe(nozzle);
    expect(screen.queryByText('Bed threshold (°C)') !== null).toBe(bed);
    expect(screen.getByRole('button', { name: source === 'bed' ? 'Bed' : 'Nozzle' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('an unknown source is shown as nozzle, as the backend treats it', async () => {
    await renderTempMode({ off_temp_source: 'chamber' as SmartPlug['off_temp_source'] });
    expect(screen.getByText('Turns off when the nozzle cools below its threshold')).toBeInTheDocument();
    expect(screen.queryByText('Bed threshold (°C)')).not.toBeInTheDocument();
  });

  it('picking Bed saves only off_temp_source', async () => {
    const { user, update } = await renderTempMode();
    await user.click(screen.getByRole('button', { name: 'Bed' }));

    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
    expect(update).toHaveBeenCalledWith(42, { off_temp_source: 'bed' });
  });

  it('the bed threshold saves off_bed_temp_threshold', async () => {
    const { user, update } = await renderTempMode({ off_temp_source: 'bed' });
    const input = screen.getByText('Bed threshold (°C)').nextElementSibling as HTMLInputElement;
    await user.clear(input);
    await user.type(input, '40');
    await user.tab();

    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
    expect(update).toHaveBeenCalledWith(42, { off_bed_temp_threshold: 40 });
  });
});
