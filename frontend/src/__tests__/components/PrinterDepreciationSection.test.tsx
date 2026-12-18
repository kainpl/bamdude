/**
 * A printer's depreciation, in its edit dialog (spec printer-depreciation): commissioning a new or
 * a used printer with a preview of what it starts with, then what is left of its value, a
 * revaluation, and the history whose latest entry alone can be deleted.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { PrinterDepreciationSection } from '../../components/PrinterDepreciationSection';
import type { PrinterDepreciation, PrinterValuation } from '../../api/client';

const commissionRow: PrinterValuation = {
  id: 1, kind: 'commission', recorded_at: '2026-12-01T10:00:00', hours_at: 3600, new_price: 10000,
  full_life_hours: 10000, paid_price: null, residual_value: 6400, remaining_hours: 6400, note: null,
  created_by_name: 'admin', deletable: true,
};

const notCommissioned: PrinterDepreciation = {
  flat_rate: 0.5, printer_hours: 120, runtime_hours: 120, standing: null, valuations: [],
};

const commissioned: PrinterDepreciation = {
  flat_rate: 0.5, printer_hours: 3700, runtime_hours: 220,
  standing: {
    valuation_id: 2, rate: 1.5, residual_now: 2850, remaining_hours_now: 1900, hours_since: 100,
    fully_depreciated: false,
  },
  valuations: [
    { ...commissionRow, id: 2, kind: 'revaluation', new_price: null, full_life_hours: null, residual_value: 3000,
      remaining_hours: 2000, hours_at: 3600, note: 'after repair', deletable: true },
    { ...commissionRow, deletable: false },
  ],
};

let answer: PrinterDepreciation;
let posted: { url: string; body: unknown }[];
let deleted: string[];

beforeEach(() => {
  answer = notCommissioned;
  posted = [];
  deleted = [];
  server.use(
    http.get('/api/v1/printers/:id/depreciation', () => HttpResponse.json(answer)),
    http.post('/api/v1/printers/:id/depreciation/commission', async ({ request }) => {
      const body = await request.json();
      posted.push({ url: request.url, body });
      if ((body as { worked_hours?: number }).worked_hours === 10) {
        return HttpResponse.json(
          { detail: { error: 'worked_below_counter', message: 'Fewer than BamDude counted.' } },
          { status: 422 },
        );
      }
      answer = { ...notCommissioned, standing: commissioned.standing, valuations: [commissionRow] };
      return HttpResponse.json(answer);
    }),
    http.post('/api/v1/printers/:id/depreciation/revaluations', async ({ request }) => {
      posted.push({ url: request.url, body: await request.json() });
      return HttpResponse.json(answer);
    }),
    http.delete('/api/v1/printers/:id/depreciation/valuations/:valuationId', ({ params }) => {
      deleted.push(String(params.valuationId));
      answer = { ...commissioned, valuations: [{ ...commissionRow }] };
      return HttpResponse.json(answer);
    }),
  );
});

async function fill(label: string, value: string) {
  const input = screen.getByLabelText(label);
  await userEvent.clear(input);
  if (value) await userEvent.type(input, value);
}

describe('PrinterDepreciationSection', () => {
  it('previews what a used printer starts with and commissions it', async () => {
    render(<PrinterDepreciationSection printerId={7} currency="$" />);
    await screen.findByRole('button', { name: 'Commission' });

    await fill('Price new', '10000');
    await fill('Life of a new one, hours', '10000');
    await fill('Hours already worked', '3600');
    const preview = screen.getByTestId('commission-preview');
    expect(preview).toHaveTextContent('$6400.00');
    expect(preview).toHaveTextContent('6400 h');
    expect(preview).toHaveTextContent('$1.00');

    await fill('Price paid', '5000');
    expect(preview).toHaveTextContent('$5000.00');
    expect(preview).toHaveTextContent('$0.78');

    await userEvent.click(screen.getByRole('button', { name: 'Commission' }));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0].body).toEqual({
      new_price: 10000, full_life_hours: 10000, worked_hours: 3600, paid_price: 5000, note: null,
    });
    expect(await screen.findByTestId('depreciation-standing')).toBeInTheDocument();
  });

  it('leaves the hours already worked to the printer’s own when empty, and shows a refusal', async () => {
    render(<PrinterDepreciationSection printerId={7} currency="$" />);
    await screen.findByRole('button', { name: 'Commission' });
    expect(screen.getByLabelText('Hours already worked')).toHaveAttribute('placeholder', '120');

    await fill('Price new', '10000');
    await fill('Life of a new one, hours', '10000');
    await fill('Hours already worked', '10');
    await userEvent.click(screen.getByRole('button', { name: 'Commission' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Fewer than BamDude counted.');
  });

  it('shows what is left, offers a revaluation, and the history newest first', async () => {
    answer = commissioned;
    render(<PrinterDepreciationSection printerId={7} currency="$" />);

    const standing = await screen.findByTestId('depreciation-standing');
    expect(standing).toHaveTextContent('$2850.00');
    expect(standing).toHaveTextContent('$1.50');
    expect(standing).toHaveTextContent('1900 h');
    expect(standing).toHaveTextContent('5%');

    await userEvent.click(screen.getByRole('button', { name: 'Revalue' }));
    expect(screen.getByLabelText('Residual value')).toHaveValue(2850);
    expect(screen.getByLabelText('Hours of life left')).toHaveValue(1900);
    await fill('Residual value', '2000');
    await userEvent.click(screen.getByRole('button', { name: 'Save valuation' }));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0].body).toEqual({ residual_value: 2000, remaining_hours: 1900, note: null });

    const rows = screen.getAllByTestId(/^valuation-row-/);
    expect(rows.map((row) => row.dataset.testid)).toEqual(['valuation-row-2', 'valuation-row-1']);
    expect(within(rows[0]).getByRole('button', { name: 'Delete valuation' })).toBeInTheDocument();
    expect(within(rows[1]).queryByRole('button', { name: 'Delete valuation' })).toBeNull();
    expect(rows[0]).toHaveTextContent('after repair');
  });

  it('deletes the latest valuation only after a confirmation that the hours stay', async () => {
    answer = commissioned;
    render(<PrinterDepreciationSection printerId={7} currency="$" />);
    const row = await screen.findByTestId('valuation-row-2');

    await userEvent.click(within(row).getByRole('button', { name: 'Delete valuation' }));
    expect(deleted).toEqual([]);
    expect(row).toHaveTextContent(/printer’s hours stay/i);
    await userEvent.click(within(row).getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(deleted).toEqual(['2']));
  });

  it('says the rate without depreciation applies once the printer is fully depreciated', async () => {
    answer = {
      ...commissioned,
      standing: { ...commissioned.standing!, residual_now: 0, remaining_hours_now: 0, fully_depreciated: true },
    };
    render(<PrinterDepreciationSection printerId={7} currency="$" />);

    expect(await screen.findByTestId('depreciation-standing')).toHaveTextContent(
      /fully depreciated.*rate without depreciation/i,
    );
  });

  it('says a printer whose life is already spent starts fully depreciated, and previews no value', async () => {
    render(<PrinterDepreciationSection printerId={7} currency="$" />);
    await screen.findByRole('button', { name: 'Commission' });

    await fill('Price new', '10000');
    await fill('Life of a new one, hours', '10000');
    await fill('Hours already worked', '12000');
    await fill('Price paid', '500');

    const preview = screen.getByTestId('commission-preview');
    expect(preview).toHaveTextContent(/fully depreciated from the start/i);
    expect(preview).not.toHaveTextContent('$500.00');
  });

  it('never lets Enter in its fields submit the printer form around it', async () => {
    let submitted = 0;
    render(
      <form
        onSubmit={(event) => {
          event.preventDefault();
          submitted += 1;
        }}
      >
        <PrinterDepreciationSection printerId={7} currency="$" />
        <button type="submit">Save printer</button>
      </form>,
    );
    await screen.findByRole('button', { name: 'Commission' });

    await userEvent.type(screen.getByLabelText('Price new'), '10000{Enter}');
    await userEvent.type(screen.getByLabelText('Note'), 'used{Enter}');

    expect(submitted).toBe(0);
  });

  it('says deleting the commissioning leaves the printer not commissioned', async () => {
    answer = { ...notCommissioned, standing: commissioned.standing, valuations: [commissionRow] };
    render(<PrinterDepreciationSection printerId={7} currency="$" />);
    const row = await screen.findByTestId('valuation-row-1');

    await userEvent.click(within(row).getByRole('button', { name: 'Delete valuation' }));

    expect(row).toHaveTextContent(/no longer commissioned/i);
    expect(row).toHaveTextContent(/printer’s hours stay/i);
  });

  it('dates the history in UTC as the server records it', async () => {
    answer = {
      ...notCommissioned,
      standing: commissioned.standing,
      valuations: [{ ...commissionRow, recorded_at: '2026-12-01T23:30:00' }],
    };
    render(<PrinterDepreciationSection printerId={7} currency="$" />);
    const row = await screen.findByTestId('valuation-row-1');

    const expected = new Date(Date.UTC(2026, 11, 1, 23, 30)).toLocaleDateString(undefined, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    });
    expect(row).toHaveTextContent(expected);
  });
});
