/**
 * The parts on a printer, in its maintenance block: each with its place, when it went on and its
 * hours here and in total, as the server counts them; removing, installing and «installed
 * before tracking» are offered with the stock's write right. Below, each consumable's last
 * replacement on the printer, from the server; its act code opens the act.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { InstalledParts } from '../../../components/spare-parts/InstalledParts';
import type { SparePartInstallation, SparePartItem, SparePartLastRepair } from '../../../api/client';

const nozzle: SparePartItem = {
  id: 5, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: 'Nozzle Bambu 0.4',
  manufacturer: 'Bambu', values: [], models: ['P1S'], universal: false, compatible: true, part_number: null,
  purchase_url: null, shelf_location: null, min_quantity: null, note: null, is_archived: false, kind: 'part', wear_basis: null, life_units: null, depreciate_separately: false,
};
const installation: SparePartInstallation = {
  id: 20, instance_id: 3, instance_code: 'SI-0003', label: 'left', item: nozzle, printer_id: 1, printer_name: 'Alpha',
  place: 'left hotend', installed_at: '2026-11-01T10:00:00', hours_at_install: 100, install_act_id: 1,
  downtime_record_id: null, removed_at: null, hours_at_removal: null, removal_code: null, removal_reason: null,
  hours_here: 312.5, hours_total: 1020, same_place: false,
};

const beltRepair: SparePartLastRepair = {
  group_id: 8, group_name: 'Belt', item_id: 31, item_name: 'Belt Gates GT2', occurred_at: '2026-12-02T09:00:00',
  act_id: 61, act_code: 'SA-0061', quantity: 2, unit: 'pcs',
};

let installationUrls: URL[];
let lastRepairs: SparePartLastRepair[];
let lastRepairUrls: URL[];

beforeEach(() => {
  installationUrls = [];
  lastRepairs = [];
  lastRepairUrls = [];
  server.use(
    http.get('/api/v1/spare-parts/last-repairs', ({ request }) => {
      lastRepairUrls.push(new URL(request.url));
      return HttpResponse.json({ items: lastRepairs });
    }),
    http.get('/api/v1/spare-parts/acts/:id', () =>
      HttpResponse.json({
        id: 61, code: 'SA-0061', kind: 'repair', occurred_at: '2026-12-02T09:00:00', created_at: '2026-12-02T09:00:00',
        printer_id: 1, printer_name: 'Alpha', downtime_record_id: null, reverses_act_id: null, reverses_code: null,
        reversed_by_id: null, reversed_by_code: null, supplier: null, recipient: null, note: null,
        created_by_name: null, amount: -4, reversible: false, moved: false, moved_from: null, lines: [],
      })),
    http.get('/api/v1/spare-parts/installations', ({ request }) => {
      installationUrls.push(new URL(request.url));
      return HttpResponse.json([installation]);
    }),
  );
});

describe('InstalledParts', () => {
  it('lists the parts on the printer with their hours here and in total', async () => {
    render(<InstalledParts printerId={1} printerModel="P1S" totalHours={412.5} />);
    const row = await screen.findByTestId('installed-part-20');
    expect(row).toHaveTextContent('Nozzle Bambu 0.4');
    expect(row).toHaveTextContent('SI-0003');
    expect(row).toHaveTextContent('left hotend');
    expect(row).toHaveTextContent('312.5 h here');
    expect(row).toHaveTextContent('1020 h in total');
    expect(within(row).getByRole('button', { name: 'Remove SI-0003' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Install' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Installed before tracking' })).toBeInTheDocument();
    await waitFor(() => expect(installationUrls.at(-1)?.searchParams.get('printer_id')).toBe('1'));
    expect(installationUrls.at(-1)?.searchParams.get('current')).toBe('true');
  });

  it('shows each consumable’s last replacement on the printer, and its act opens', async () => {
    lastRepairs = [beltRepair];
    render(<InstalledParts printerId={1} printerModel="P1S" totalHours={412.5} />);
    const row = await screen.findByTestId('last-repair-8');
    expect(screen.getByText('Last replaced')).toBeInTheDocument();
    expect(row).toHaveTextContent('Belt');
    expect(row).toHaveTextContent('Belt Gates GT2');
    expect(row).toHaveTextContent('2 pcs');
    expect(lastRepairUrls.at(-1)?.searchParams.get('printer_id')).toBe('1');
    await userEvent.click(within(row).getByRole('button', { name: 'SA-0061' }));
    expect(await screen.findByRole('dialog')).toHaveTextContent('SA-0061');
  });

  it('has no last-replaced section when nothing was replaced', async () => {
    render(<InstalledParts printerId={1} printerModel="P1S" totalHours={412.5} />);
    await screen.findByTestId('installed-part-20');
    await waitFor(() => expect(lastRepairUrls).toHaveLength(1));
    expect(screen.queryByText('Last replaced')).not.toBeInTheDocument();
  });
});
