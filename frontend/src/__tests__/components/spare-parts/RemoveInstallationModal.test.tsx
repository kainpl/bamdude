/**
 * Taking a part off a printer: no destination is chosen for the person, a removal says why, and
 * a retired part is not saved without that reason.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { RemoveInstallationModal } from '../../../components/spare-parts/RemoveInstallationModal';
import type { SparePartInstallation, SparePartItem } from '../../../api/client';

const nozzle: SparePartItem = {
  id: 5, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: 'Nozzle Bambu 0.4',
  manufacturer: 'Bambu', values: [], models: ['P1S'], universal: false, compatible: true, part_number: null,
  purchase_url: null, shelf_location: null, min_quantity: null, note: null, is_archived: false, kind: 'part', wear_basis: null, life_units: null, depreciate_separately: false,
};
const installation: SparePartInstallation = {
  id: 20, instance_id: 3, instance_code: 'SI-0003', label: 'left', item: nozzle, printer_id: 1, printer_name: 'Alpha',
  place: 'left hotend', installed_at: '2026-11-01T10:00:00', hours_at_install: 100, install_act_id: 1,
  downtime_record_id: null, removed_at: null, hours_at_removal: null, removal_code: null, removal_reason: null,
  hours_here: 200, hours_total: 260, same_place: false,
};

let removals: Record<string, unknown>[];

beforeEach(() => {
  removals = [];
  server.use(
    http.get('/api/v1/printers/', () =>
      HttpResponse.json([
        { id: 1, name: 'Alpha', model: 'P1S', is_active: true, archived: false },
        { id: 2, name: 'Beta', model: 'P1S', is_active: true, archived: false },
      ]),
    ),
    http.get('/api/v1/spare-parts/installations/places', () => HttpResponse.json([])),
    http.post('/api/v1/spare-parts/installations/20/remove', async ({ request }) => {
      removals.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ acts: [{ id: 61, code: 'SA-0061', kind: 'retire', amount: null }] });
    }),
  );
});

describe('RemoveInstallationModal', () => {
  it('chooses no destination for the person and wants a reason to retire', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<RemoveInstallationModal installation={installation} onClose={onClose} />);
    const dialog = await screen.findByRole('dialog');
    for (const radio of within(dialog).getAllByRole('radio')) expect(radio).not.toBeChecked();

    await user.click(within(dialog).getByRole('button', { name: 'Remove' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Choose where the removed part goes');
    expect(removals).toHaveLength(0);

    await user.click(within(dialog).getByRole('radio', { name: 'Retired' }));
    await user.click(within(dialog).getByRole('button', { name: 'Remove' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Say why the part is removed');
    expect(removals).toHaveLength(0);

    await user.type(within(dialog).getByLabelText('Why it is removed'), 'cracked');
    await user.click(within(dialog).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(removals).toHaveLength(1));
    expect(removals[0]).toMatchObject({ destination: { kind: 'retired', reason: 'cracked' } });
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('retires a part as a loss only when the person asks', async () => {
    const user = userEvent.setup();
    render(<RemoveInstallationModal installation={installation} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).queryByRole('checkbox', { name: 'Write its remainder off as a loss' })).toBeNull();

    await user.click(within(dialog).getByRole('radio', { name: 'Retired' }));
    const loss = within(dialog).getByRole('checkbox', { name: 'Write its remainder off as a loss' });
    expect(loss).not.toBeChecked();
    await user.click(loss);
    await user.type(within(dialog).getByLabelText('Why it is removed'), 'a bad batch');
    await user.click(within(dialog).getByRole('button', { name: 'Remove' }));

    await waitFor(() => expect(removals).toHaveLength(1));
    expect(removals[0]).toMatchObject({ destination: { kind: 'retired', reason: 'a bad batch', as_loss: true } });
  });

  it('sends a part to another printer with its place', async () => {
    const user = userEvent.setup();
    render(<RemoveInstallationModal installation={installation} downtimeRecordId={9} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('radio', { name: 'To another printer' }));
    const printer = within(dialog).getByLabelText('Printer');
    expect(within(printer).queryByRole('option', { name: 'Alpha' })).not.toBeInTheDocument();
    await user.selectOptions(printer, '2');
    await user.type(within(dialog).getByLabelText('Place on that printer'), 'right hotend');
    await user.type(within(dialog).getByLabelText('Why it is removed'), 'moved for a test');
    await user.click(within(dialog).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(removals).toHaveLength(1));
    expect(removals[0]).toMatchObject({
      downtime_record_id: 9,
      destination: { kind: 'printer', printer_id: 2, place: 'right hotend', reason: 'moved for a test' },
    });
  });
});
