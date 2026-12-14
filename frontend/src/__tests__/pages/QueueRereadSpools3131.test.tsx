/**
 * Read new AMS spools before a job (upstream #3131, G02 C25): an idle printer a waiting job could take reads the
 * spools its AMS holds but has not read, and the job waits meanwhile. The switch sits in the Queue card of
 * Settings → Printing, off by default; the wait is said by the frontend from its code.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { SettingsPage } from '../../pages/SettingsPage';
import { server } from '../mocks/server';
import { queueWaitText } from '../../utils/queueWait';

describe('the reading wait', () => {
  it('is said from its code, not the backend sentence', () => {
    const t = ((key: string) => `t:${key}`) as unknown as Parameters<typeof queueWaitText>[1];
    expect(
      queueWaitText({ waiting_reason: 'Reading the AMS spools loaded during a print', waiting_reason_code: 'reading_spools' }, t),
    ).toBe('t:monitor.waits.reading_spools');
  });
});

describe('Settings – read new AMS spools before a job', () => {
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
    spoolman_enabled: false,
    ha_enabled: false,
    check_updates: false,
    check_printer_firmware: false,
    bed_cooled_threshold: 35,
    queue_reread_unidentified_spools: false,
  };

  beforeEach(() => {
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
      http.get('/api/v1/notifications/', () => HttpResponse.json([])),
      http.get('/api/v1/api-keys/', () => HttpResponse.json([])),
      http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: false, requires_setup: false })),
    );
  });

  async function openPrintingTab() {
    server.use(http.get('/api/v1/settings/', () => HttpResponse.json(mockSettings)));
    const user = userEvent.setup();
    render(<SettingsPage />);
    await waitFor(() => expect(screen.getAllByText('Printing').length).toBeGreaterThan(0));
    await user.click(screen.getAllByText('Printing')[0]);
    const toggle = await screen.findByLabelText('Read new AMS spools before a job', {}, { timeout: 5000 });
    return { user, toggle };
  }

  it('is off by default and says what it does', async () => {
    const { toggle } = await openPrintingTab();
    expect(toggle).not.toBeChecked();
    expect(screen.getByText(/With filament loaded the AMS cannot read, and nothing is tried\./)).toBeInTheDocument();
  }, 20000);

  it('saves the switch', async () => {
    let saved: Record<string, unknown> | null = null;
    server.use(
      http.put('/api/v1/settings/', async ({ request }) => {
        saved = { ...(saved ?? {}), ...((await request.json()) as Record<string, unknown>) };
        return HttpResponse.json({ ...mockSettings, ...saved });
      }),
    );
    const { user, toggle } = await openPrintingTab();
    // The page holds back auto-save briefly after the settings load.
    await new Promise((resolve) => setTimeout(resolve, 200));

    await user.click(toggle);
    await waitFor(() => expect(saved?.queue_reread_unidentified_spools).toBe(true), { timeout: 5000 });
  }, 20000);
});
