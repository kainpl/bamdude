/** The staggered-start settings that let every printer heat at once say so. */

import { describe, it, expect } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { SettingsPage } from '../../../pages/SettingsPage';
import { StaggerHoldWarning } from '../../../components/settings/StaggerHoldWarning';
import type { AppSettings, Printer } from '../../../api/client';

const printer = (interval: number) => ({ id: interval + 1, stagger_interval_minutes: interval }) as Printer;
const show = (settings: Partial<AppSettings>, printers: Printer[] = [printer(0)]) =>
  render(<StaggerHoldWarning settings={settings} printers={printers} />);
const warning = () => screen.queryByText(/The limit does not hold printers back now/);

describe('StaggerHoldWarning', () => {
  it('warns when a place ends with the start of the print', () => {
    show({ stagger_wait_for_bed: false, stagger_interval_minutes: 0 });
    expect(warning()).toBeInTheDocument();
  });

  it.each([
    ['the bed is waited for', { stagger_wait_for_bed: true, stagger_interval_minutes: 0 }],
    ['an interval holds the place', { stagger_wait_for_bed: false, stagger_interval_minutes: 3 }],
    ['nobody has saved either, so the defaults hold', {}],
  ])('stays silent when %s', (_name, settings) => {
    show(settings);
    expect(warning()).not.toBeInTheDocument();
  });

  it('counts a printer’s own interval, and warns while one printer has none', () => {
    const settings = { stagger_wait_for_bed: false, stagger_interval_minutes: 0 };
    const { unmount } = show(settings, [printer(4), printer(5)]);
    expect(warning()).not.toBeInTheDocument();
    unmount();
    show(settings, [printer(4), printer(0)]);
    expect(warning()).toBeInTheDocument();
  });

  it('stands on the Printing page until the wait for the bed is switched on', async () => {
    let stored: Record<string, unknown> = {
      currency: 'USD', time_format: 'system', date_format: 'system', external_url: window.location.origin,
      stagger_enabled: true, stagger_concurrent: 3, stagger_interval_minutes: 0, stagger_wait_for_bed: false,
    };
    server.use(
      http.get('/api/v1/settings/', () => HttpResponse.json(stored)),
      http.put('/api/v1/settings/', async ({ request }) => {
        stored = { ...stored, ...await request.json() as Record<string, unknown> };
        return HttpResponse.json(stored);
      }),
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
    );
    const user = userEvent.setup();
    render(<SettingsPage />);
    await waitFor(() => expect(screen.getAllByText('Printing').length).toBeGreaterThan(0));
    await user.click(screen.getAllByText('Printing')[0]);
    const label = await screen.findByText('Wait for bed to heat', {}, { timeout: 5000 });
    expect(warning()).toBeInTheDocument();
    const row = label.closest<HTMLElement>('.justify-between')!;
    await user.click(within(row).getByRole('checkbox'));
    expect(warning()).not.toBeInTheDocument();
  }, 20_000);
});
