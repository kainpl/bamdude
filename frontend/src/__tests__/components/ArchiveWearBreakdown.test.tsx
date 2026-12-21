/**
 * What a print wore (spec equipment-wear §5): the printer's part and one row per accessory or
 * part, in the row's own basis, with its money or «–» when it had no valuation — every figure the
 * server's, nothing worked out here. The print's cost breakdown shows it from the archive's own
 * record (spec archive-total-cost).
 */
import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';

import { render } from '../utils';
import { ArchiveWearBreakdown } from '../../components/ArchiveWear';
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
});
