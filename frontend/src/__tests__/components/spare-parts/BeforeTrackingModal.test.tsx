/**
 * «Installed before tracking»: a part that went on today is sent without a moment — the server
 * takes its own now, so a computer whose clock runs ahead is not refused for a date in the future;
 * an earlier day is sent as that day.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { BeforeTrackingModal } from '../../../components/spare-parts/BeforeTrackingModal';
import type { SparePartItem } from '../../../api/client';

const nozzle: SparePartItem = {
  id: 5, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: 'Nozzle Bambu 0.4',
  manufacturer: 'Bambu', values: [], models: ['P1S'], universal: false, compatible: true, part_number: null,
  purchase_url: null, shelf_location: null, min_quantity: null, note: null, is_archived: false, kind: 'part', wear_basis: null, life_units: null, depreciate_separately: false,
};

let bodies: Record<string, unknown>[];

beforeEach(() => {
  bodies = [];
  server.use(
    http.get('/api/v1/spare-parts/items', () =>
      HttpResponse.json([nozzle, { ...nozzle, id: 6, name: 'AMS Bambu', kind: 'ams', group_name: 'AMS', models: [], universal: true }]),
    ),
    http.post('/api/v1/spare-parts/installations/before-tracking', async ({ request }) => {
      bodies.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ acts: [{ id: 9, code: 'SA-0009', kind: 'before_tracking', amount: null }] });
    }),
  );
});

async function chooseAndSave(day?: string) {
  const user = userEvent.setup();
  render(<BeforeTrackingModal printerId={1} printerModel="P1S" totalHours={120} onClose={vi.fn()} />);
  const dialog = await screen.findByRole('dialog');
  await user.click(await within(dialog).findByRole('button', { name: 'Nozzle Bambu 0.4' }));
  if (day) {
    const date = within(dialog).getByLabelText('Installed on');
    await user.clear(date);
    await user.type(date, day);
  }
  await user.click(within(dialog).getByRole('button', { name: 'Record' }));
  await waitFor(() => expect(bodies).toHaveLength(1));
  return bodies[0];
}

describe('BeforeTrackingModal', () => {
  it('sends no moment for a part that went on today', async () => {
    const body = await chooseAndSave();
    expect(body.installed_at).toBeNull();
    expect(body).toMatchObject({ printer_id: 1, item_id: 5, hours_at_install: 120 });
  });

  it('asks no serial of a part', async () => {
    render(<BeforeTrackingModal printerId={1} printerModel="P1S" totalHours={120} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(await within(dialog).findByRole('button', { name: 'Nozzle Bambu 0.4' }));

    expect(within(dialog).getByLabelText('Installed on')).toBeInTheDocument();
    expect(within(dialog).queryByLabelText('Serial number')).toBeNull();
  });

  it('takes an accessory’s serial', async () => {
    const user = userEvent.setup();
    render(<BeforeTrackingModal printerId={1} printerModel="P1S" totalHours={120} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    await user.click(await within(dialog).findByRole('button', { name: 'AMS Bambu' }));
    await user.type(within(dialog).getByLabelText('Serial number'), ' AMS-7 ');
    await user.click(within(dialog).getByRole('button', { name: 'Record' }));

    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({ item_id: 6, serial: 'AMS-7' });
  });

  it('sends an earlier day as that day', async () => {
    const body = await chooseAndSave('2026-06-01');
    expect(typeof body.installed_at).toBe('string');
    expect(new Date(body.installed_at as string).getDate()).toBe(1);
  });
});
