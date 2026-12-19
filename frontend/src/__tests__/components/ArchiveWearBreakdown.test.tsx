/**
 * What a print wore (spec equipment-wear §5): the printer's part and one row per accessory or
 * part, in the row's own basis, with its money or «–» when it had no valuation — every figure the
 * server's, nothing worked out here. The wear chip opens it from the archive's own record.
 */
import { describe, expect, it, beforeEach } from 'vitest';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';

import { render } from '../utils';
import { server } from '../mocks/server';
import { ArchiveWearBreakdown, ArchiveWearFact } from '../../components/ArchiveWear';
import type { ArchiveWearRow } from '../../api/client';

const rows: ArchiveWearRow[] = [
  { instance_id: 4, subject_code: 'SI-0004', subject_name: 'AMS Bambu', subject_serial: 'AMS-1', basis: 'grams',
    units: 40, amount: 4, rate: 0.1, restored: false },
  { instance_id: null, subject_code: 'SI-0009', subject_name: 'Filter Bambu', subject_serial: null, basis: 'prints',
    units: 1, amount: null, rate: null, restored: true },
];

const archive = {
  id: 12, wear_cost: 6, wear_printer_cost: 2, wear_rate: 2, wear_hours: 1, wear_depreciation: null,
  wear_depreciation_hours: null, wear_stamped: true,
};

beforeEach(() => {
  server.use(http.get('/api/v1/archives/12', () => HttpResponse.json({ ...archive, wear_rows: rows })));
});

describe('ArchiveWearBreakdown', () => {
  it('lists the printer and each accessory or part in its basis', () => {
    render(<ArchiveWearBreakdown archive={{ ...archive, wear_rows: rows }} currency="$" />);

    expect(screen.getByTestId('wear-printer')).toHaveTextContent('The printer');
    expect(screen.getByTestId('wear-printer')).toHaveTextContent('$2.00');
    const ams = screen.getByTestId('wear-row-0');
    expect(ams).toHaveTextContent('AMS Bambu');
    expect(ams).toHaveTextContent('AMS-1');
    expect(ams).toHaveTextContent('40 g');
    expect(ams).toHaveTextContent('$4.00');
    const filter = screen.getByTestId('wear-row-1');
    expect(filter).toHaveTextContent('1 prints');
    expect(filter).toHaveTextContent('–');
    expect(filter).toHaveTextContent('restored');
    expect(screen.getByTestId('wear-total')).toHaveTextContent('$6.00');
  });

  it('shows «–» for a printer part nobody charged', () => {
    render(<ArchiveWearBreakdown archive={{ ...archive, wear_printer_cost: null, wear_rows: [] }} currency="$" />);

    expect(screen.getByTestId('wear-printer')).toHaveTextContent('–');
  });

  it('opens from the wear chip with the archive’s own rows', async () => {
    render(<ArchiveWearFact archive={archive} archiveId={12} currency="$" className="fact" iconClassName="icon" />);

    await userEvent.click(screen.getByRole('button', { name: /\$6\.00/ }));
    const dialog = await screen.findByRole('dialog');

    expect(await within(dialog).findByTestId('wear-row-0')).toHaveTextContent('AMS Bambu');
  });
});
