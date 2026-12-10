/**
 * The parts on a printer, in its maintenance block: each with its place, when it went on and its
 * hours here and in total, as the server counts them; removing, installing and «installed
 * before tracking» are offered with the stock's write right.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { InstalledParts } from '../../../components/spare-parts/InstalledParts';
import type { SparePartInstallation, SparePartItem } from '../../../api/client';

const nozzle: SparePartItem = {
  id: 5, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: 'Nozzle Bambu 0.4',
  manufacturer: 'Bambu', values: [], models: ['P1S'], universal: false, compatible: true, part_number: null,
  purchase_url: null, shelf_location: null, min_quantity: null, note: null, is_archived: false,
};
const installation: SparePartInstallation = {
  id: 20, instance_id: 3, instance_code: 'SI-0003', label: 'left', item: nozzle, printer_id: 1, printer_name: 'Alpha',
  place: 'left hotend', installed_at: '2026-11-01T10:00:00', hours_at_install: 100, install_act_id: 1,
  downtime_record_id: null, removed_at: null, hours_at_removal: null, removal_code: null, removal_reason: null,
  hours_here: 312.5, hours_total: 1020, same_place: false,
};

let installationUrls: URL[];

beforeEach(() => {
  installationUrls = [];
  server.use(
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
});
