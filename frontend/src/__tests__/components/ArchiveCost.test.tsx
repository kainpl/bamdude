/**
 * A print's whole cost (spec archive-total-cost): one figure where the archive showed three — the
 * server's sum of filament, energy and wear as far as known, «≈» when the server says it is not
 * exact — and a click that opens what it is made of. Nothing is added up here.
 */
import { beforeEach, describe, expect, it } from 'vitest';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';

import i18n from '../../i18n';
import { render } from '../utils';
import { server } from '../mocks/server';
import { ArchiveCostBreakdown, ArchiveCostTotal } from '../../components/ArchiveCost';
import { hasCostFact } from '../../utils/archiveCost';
import type { ArchiveCostBreakdownFields, ArchiveCostFields } from '../../utils/archiveCost';
import type { ArchiveWearRow } from '../../api/client';

const fields = (over: Partial<ArchiveCostBreakdownFields> = {}): ArchiveCostBreakdownFields => ({
  id: 12,
  cost: null,
  cost_is_estimate: false,
  cost_is_full_print: false,
  energy_kwh: null,
  energy_cost: null,
  energy_status: null,
  energy_coverage: null,
  energy_reason: null,
  wear_cost: null,
  wear_rate: null,
  wear_hours: null,
  wear_depreciation: null,
  wear_depreciation_hours: null,
  wear_printer_cost: null,
  wear_rows: [],
  wear_rows_count: 0,
  total_cost: null,
  total_cost_is_estimate: false,
  ...over,
});

function chip(archive: ArchiveCostFields) {
  return render(<ArchiveCostTotal archive={archive} currency="$" className="fact" iconClassName="icon" />);
}

describe('ArchiveCostTotal', () => {
  it('shows the server total as it is', () => {
    chip(fields({ cost: 2, energy_cost: 1, energy_status: 'measured', energy_kwh: 0.5, wear_cost: 0.5, total_cost: 3.5 }));

    const button = screen.getByRole('button');
    expect(button).toHaveTextContent(/^\$3\.50$/);
    expect(button.getAttribute('data-hint')).toBe('What the print cost: filament, energy and wear · Open the breakdown');
  });

  it('marks a total the server says is not exact', () => {
    chip(fields({ cost: 2, total_cost: 2, total_cost_is_estimate: true }));

    const button = screen.getByRole('button');
    expect(button).toHaveTextContent('≈ $2.00');
    expect(button.getAttribute('data-hint')).toMatch(/estimate or still unknown/);
  });

  it('never adds the parts itself', () => {
    chip(fields({ cost: 2, energy_cost: 1, total_cost: 9 }));

    expect(screen.getByRole('button')).toHaveTextContent('$9.00');
  });

  it('opens an unknown energy with nothing else known, as «–» that says so', () => {
    chip(fields({ energy_status: 'unavailable', energy_reason: 'end_not_read' }));

    const button = screen.getByRole('button');
    expect(button).toHaveTextContent(/^–$/);
    expect(button.getAttribute('data-hint')).toBe(
      'Nothing is known of what this print cost yet: its energy was not read · Open the breakdown',
    );
    expect(button.className).toMatch(/text-status-warning/);
  });

  it('opens wear rows that were charged nothing, as «–»', () => {
    chip(fields({ wear_rows_count: 2 }));

    const button = screen.getByRole('button');
    expect(button).toHaveTextContent(/^–$/);
    expect(button.className).not.toMatch(/text-status-warning/);
  });

  it('shows nothing for a print without any money', () => {
    expect(hasCostFact(fields())).toBe(false);
    const { container } = chip(fields());
    expect(container).toBeEmptyDOMElement();
  });

  it('shows a real zero', () => {
    chip(fields({ cost: 0, total_cost: 0 }));

    expect(screen.getByRole('button')).toHaveTextContent('$0.00');
  });
});

const rows: ArchiveWearRow[] = [
  { instance_id: 4, subject_code: 'SI-0004', subject_name: 'AMS Bambu', subject_serial: 'AMS-1', basis: 'grams',
    units: 40, amount: 4, rate: 0.1, restored: false },
];

function breakdown(archive: ArchiveCostBreakdownFields) {
  return render(<ArchiveCostBreakdown archive={archive} currency="$" />);
}

describe('ArchiveCostBreakdown', () => {
  it('lists filament, energy and wear with the total', () => {
    breakdown(
      fields({
        cost: 2, energy_kwh: 0.5, energy_cost: 1, energy_status: 'measured',
        wear_cost: 6, wear_printer_cost: 2, wear_rate: 2, wear_hours: 1, wear_rows: rows, wear_rows_count: 1,
        total_cost: 9,
      }),
    );

    expect(screen.getByTestId('cost-filament')).toHaveTextContent('Filament');
    expect(screen.getByTestId('cost-filament')).toHaveTextContent('$2.00');
    expect(screen.getByTestId('cost-energy')).toHaveTextContent('Energy used: 0.500 kWh');
    expect(screen.getByTestId('cost-energy')).toHaveTextContent('$1.00');
    expect(screen.getByTestId('cost-wear')).toHaveTextContent(/1\.00 h/);
    expect(screen.getByTestId('cost-wear')).toHaveTextContent('$6.00');
    expect(screen.getByTestId('cost-total')).toHaveTextContent(/^In all\$9\.00$/);
    // What the print wore, as it was shown before: the printer and each accessory.
    expect(screen.getByTestId('wear-printer')).toHaveTextContent('$2.00');
    expect(screen.getByTestId('wear-row-0')).toHaveTextContent('AMS Bambu');
  });

  it('says which part of an estimated total is the estimate', () => {
    breakdown(fields({ cost: 2, cost_is_estimate: true, total_cost: 2, total_cost_is_estimate: true }));

    // The same «≈» as every other row, and the explanation once: the row's note, not a hint too.
    expect(screen.getByTestId('cost-filament')).toHaveTextContent('≈ $2.00');
    expect(screen.getByTestId('cost-filament')).not.toHaveTextContent('~');
    expect(screen.getByTestId('cost-filament')).toHaveTextContent(/default filament price/);
    expect(screen.getByTestId('cost-filament').querySelector('[data-hint]')).toBeNull();
    expect(screen.getByTestId('cost-total')).toHaveTextContent('≈ $2.00');
    expect(screen.getByTestId('cost-total-note')).toHaveTextContent(/estimate or still unknown/);
  });

  it('names a full-plate filament figure', () => {
    breakdown(fields({ cost: 2, cost_is_full_print: true, total_cost: 2, total_cost_is_estimate: true }));

    expect(screen.getByTestId('cost-filament')).toHaveTextContent(/did not finish/);
    expect(screen.getByTestId('cost-filament')).toHaveTextContent('≈ $2.00');
    expect(screen.getByTestId('cost-filament').querySelector('[data-hint]')).toBeNull();
  });

  it('marks an estimate and names how much of the print the history covered', () => {
    breakdown(fields({ energy_kwh: 0.2, energy_cost: 0.04, energy_status: 'estimated', energy_coverage: 0.97, total_cost: 0.04 }));

    const energy = screen.getByTestId('cost-energy');
    expect(energy).toHaveTextContent('≈ $0.04');
    expect(energy).toHaveTextContent(/0\.200 kWh/);
    expect(energy).toHaveTextContent(/97%/);
  });

  it('marks a recovered window as approximate', () => {
    breakdown(fields({ energy_kwh: 0.4, energy_cost: 0.08, energy_status: 'approximate', total_cost: 0.08 }));

    expect(screen.getByTestId('cost-energy')).toHaveTextContent('≈ $0.08');
  });

  it('says an untrusted energy is unknown, with the reason, never a zero', () => {
    breakdown(fields({ cost: 1, energy_status: 'unavailable', energy_reason: 'source_changed', total_cost: 1 }));

    const energy = screen.getByTestId('cost-energy');
    expect(energy).toHaveTextContent('Energy unknown');
    expect(energy).toHaveTextContent(/reconfigured or replaced/);
    expect(energy).not.toHaveTextContent('$0');
  });

  it('falls back to a general reason it does not know', () => {
    breakdown(fields({ energy_status: 'unavailable', energy_reason: 'something_new' }));

    expect(screen.getByTestId('cost-energy')).toHaveTextContent(/no reliable energy figure/);
  });

  it('shows «–» for a part that is not counted', () => {
    breakdown(fields({ cost: 1, total_cost: 1 }));

    expect(screen.getByTestId('cost-energy')).toHaveTextContent('–');
    expect(screen.getByTestId('cost-wear')).toHaveTextContent('–');
    expect(screen.queryByTestId('wear-printer')).not.toBeInTheDocument();
  });

  it('lists wear rows that were charged nothing', () => {
    breakdown(fields({ wear_rows: [{ ...rows[0], amount: null }], wear_rows_count: 1 }));

    expect(screen.getByTestId('cost-wear')).toHaveTextContent('Nothing was charged for wear');
    expect(screen.getByTestId('wear-row-0')).toHaveTextContent('AMS Bambu');
  });

  it('names a measured energy in the reader’s unit', async () => {
    await i18n.changeLanguage('uk');
    try {
      breakdown(fields({ energy_kwh: 0.12, energy_cost: 0.03, energy_status: 'measured', total_cost: 0.03 }));

      expect(screen.getByTestId('cost-energy')).toHaveTextContent(/0\.120 кВт·год/);
    } finally {
      await i18n.changeLanguage('en');
    }
  });
});

describe('the breakdown window', () => {
  beforeEach(() => {
    server.use(
      http.get('/api/v1/archives/12', () =>
        HttpResponse.json(fields({ cost: 2, wear_cost: 6, wear_printer_cost: 2, wear_rows: rows, wear_rows_count: 1, total_cost: 8 })),
      ),
    );
  });

  it('opens from the total with the archive’s own rows', async () => {
    chip(fields({ cost: 2, wear_cost: 6, wear_rows_count: 1, total_cost: 8 }));

    await userEvent.click(screen.getByRole('button', { name: /\$8\.00/ }));
    const dialog = await screen.findByRole('dialog');

    expect(within(dialog).getByText('What the print cost')).toBeInTheDocument();
    expect(await within(dialog).findByTestId('wear-row-0')).toHaveTextContent('AMS Bambu');
    expect(within(dialog).getByTestId('cost-total')).toHaveTextContent('$8.00');
  });

  it('keeps its content off the window’s edges', async () => {
    // The modal shell gives its body no padding of its own: the window asks for it.
    chip(fields({ cost: 2, total_cost: 2 }));

    await userEvent.click(screen.getByRole('button', { name: /\$2\.00/ }));
    const dialog = await screen.findByRole('dialog');
    const table = await within(dialog).findByTestId('cost-total');

    expect(table.closest('.overflow-y-auto')).toHaveClass('p-4');
  });
});
