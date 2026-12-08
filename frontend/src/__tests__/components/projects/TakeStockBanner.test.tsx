import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { render } from '../../utils';
import { api } from '../../../api/client';
import { TakeStockBanner } from '../../../components/projects/TakeStockBanner';
import { makeLine } from '../../fixtures/orderDetail';

const offers = [
  { line_id: 7, product_name: 'Pipe', from_finished: 2, kits: 3 },
  { line_id: 8, product_name: 'Lamp', from_finished: 0, kits: 1 },
];

describe('TakeStockBanner', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getStockOffers').mockResolvedValue(offers);
  });

  it('offers named loose parts and sends their exact allocation to the server', async () => {
    vi.spyOn(api, 'getStockOffers').mockResolvedValue([
      { line_id: 7, product_name: 'Product A', from_finished: 0, kits: 0, parts: { 41: 30 } },
    ]);
    const take = vi.spyOn(api, 'takeStock').mockResolvedValue({ order: { id: 5 } as never,
      results: [{ line_id: 7, asked_finished: 0, got_finished: 0, asked_kits: 0, got_kits: 0,
        asked_parts: { 41: 30 }, got_parts: { 41: 30 } }],
    });
    render(<TakeStockBanner orderId={5} lines={[makeLine({ id: 7, parts: [
      { part_id: 41, name: 'Part A' } as never,
    ] })]} />);
    expect(await screen.findByText('· Part A × 30')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Take from stock' }));
    await waitFor(() => expect(take).toHaveBeenCalledWith(5, { lines: [
      { line_id: 7, from_finished: 0, kits: 0, parts: { 41: 30 } },
    ] }));
    expect(await screen.findByText('Taken from stock: 0 ready · 0 kits · 30 loose parts – the print plan shrank')).toBeInTheDocument();
  });

  it('lists what the shelves hold for the order', async () => {
    render(<TakeStockBanner orderId={5} />);
    expect(await screen.findByText('«Pipe» – 2 ready + 3 kits')).toBeInTheDocument();
    expect(screen.getByText('«Lamp» – 0 ready + 1 kits')).toBeInTheDocument();
  });

  it('takes exactly what it showed', async () => {
    const take = vi.spyOn(api, 'takeStock').mockResolvedValue({
      order: { id: 5 } as never,
      results: [
        { line_id: 7, asked_finished: 2, got_finished: 2, asked_kits: 3, got_kits: 3 },
        { line_id: 8, asked_finished: 0, got_finished: 0, asked_kits: 1, got_kits: 1 },
      ],
    });
    render(<TakeStockBanner orderId={5} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Take from stock' }));
    await waitFor(() =>
      expect(take).toHaveBeenCalledWith(5, {
        lines: [
          { line_id: 7, from_finished: 2, kits: 3 },
          { line_id: 8, from_finished: 0, kits: 1 },
        ],
      }),
    );
    // What the shelf actually gave, summed off the server's answer (WS-13 E6 F02).
    expect(await screen.findByText('Taken from stock: 2 ready · 4 kits – the print plan shrank')).toBeInTheDocument();
  });

  it('reads the offers again after a refusal and says why (WS-13 E6 F02)', async () => {
    const get = vi.spyOn(api, 'getStockOffers').mockResolvedValueOnce(offers).mockResolvedValue([]);
    vi.spyOn(api, 'takeStock').mockRejectedValue(new Error('The order’s stock changed while this was being saved – try again'));
    render(<TakeStockBanner orderId={5} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Take from stock' }));
    expect(await screen.findByText(/stock changed while this was being saved/)).toBeInTheDocument();
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    // The fresh answer has nothing to take — the banner goes.
    await waitFor(() => expect(screen.queryByTestId('take-stock')).not.toBeInTheDocument());
  });

  it('says so when the shelf gave less than it showed', async () => {
    vi.spyOn(api, 'takeStock').mockResolvedValue({
      order: { id: 5 } as never,
      results: [
        { line_id: 7, asked_finished: 2, got_finished: 1, asked_kits: 3, got_kits: 3 },
        { line_id: 8, asked_finished: 0, got_finished: 0, asked_kits: 1, got_kits: 1 },
      ],
    });
    render(<TakeStockBanner orderId={5} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Take from stock' }));
    expect(await screen.findByText(/The shelf changed: Pipe: ready 1 of 2/)).toBeInTheDocument();
  });

  it('says the offers in one sentence, the way the mockup does (WS-13 E3 D05)', async () => {
    vi.spyOn(api, 'getStockOffers').mockResolvedValue([
      { line_id: 1, product_name: 'Lamp', from_finished: 2, kits: 2 },
      { line_id: 2, product_name: 'Base', from_finished: 0, kits: 1 },
    ]);
    render(<TakeStockBanner orderId={1} />);
    const banner = await screen.findByTestId('take-stock');
    expect(banner.querySelector('ul')).toBeNull();
    expect(banner).toHaveTextContent('In stock for this order: «Lamp» – 2 ready + 2 kits; «Base» – 0 ready + 1 kits. Take it – and print less.');
  });

  it('names each line’s configuration, from the order’s own lines (E3-V04)', async () => {
    // Two lines of one product in two configurations: without the caption the
    // operator cannot tell which one the shelf is offered for.
    vi.spyOn(api, 'getStockOffers').mockResolvedValue([
      { line_id: 1, product_name: 'Lamp', from_finished: 2, kits: 2 },
      { line_id: 2, product_name: 'Lamp', from_finished: 0, kits: 1 },
      { line_id: 3, product_name: 'Base', from_finished: 1, kits: 0 },
    ]);
    const choice = (option_name: string) => ({ group_id: 1, group_name: 'Colour', option_id: 1, option_name, is_default: false });
    const lines = [
      makeLine({ id: 1, product_name: 'Lamp', configuration: { choices: [choice('Red')], changed_parts: [] } }),
      makeLine({
        id: 2,
        product_name: 'Lamp',
        configuration: { choices: [choice('Blue')], changed_parts: [{ part_id: 9, name: 'Shade', qty: 2, standard_qty: 1 }] },
      }),
      // No variants: no caption is invented.
      makeLine({ id: 3, product_name: 'Base' }),
    ];
    render(<TakeStockBanner orderId={1} lines={lines} />);
    expect(await screen.findByTestId('take-stock')).toHaveTextContent(
      'In stock for this order: «Lamp» Colour: Red – 2 ready + 2 kits; «Lamp» Colour: Blue · 1 part changed – 0 ready + 1 kits; «Base» – 1 ready + 0 kits. Take it – and print less.',
    );
  });

  it('marks the configuration out in amber, as the mockup does – the sentence stays one translation (E3-V07)', async () => {
    vi.spyOn(api, 'getStockOffers').mockResolvedValue([
      { line_id: 1, product_name: 'Lamp', from_finished: 2, kits: 2 },
      { line_id: 3, product_name: 'Base', from_finished: 1, kits: 0 },
    ]);
    const lines = [
      makeLine({
        id: 1,
        product_name: 'Lamp',
        configuration: { choices: [{ group_id: 1, group_name: 'Colour', option_id: 1, option_name: 'Red', is_default: false }], changed_parts: [] },
      }),
      makeLine({ id: 3, product_name: 'Base' }),
    ];
    render(<TakeStockBanner orderId={1} lines={lines} />);
    const banner = await screen.findByTestId('take-stock');
    const config = within(banner).getByText('Colour: Red');
    expect(config).toHaveClass('text-amber-700', 'dark:text-amber-400');
    // Only the configuration is marked: the line without variants has no highlighted part.
    expect(banner.querySelectorAll('.text-amber-700')).toHaveLength(1);
    expect(banner).toHaveTextContent('In stock for this order: «Lamp» Colour: Red – 2 ready + 2 kits; «Base» – 1 ready + 0 kits. Take it – and print less.');
  });

  it('shows an option name with angle brackets as typed – it is text, never markup', async () => {
    vi.spyOn(api, 'getStockOffers').mockResolvedValue([{ line_id: 1, product_name: 'Lamp', from_finished: 1, kits: 0 }]);
    const lines = [
      makeLine({
        id: 1,
        product_name: 'Lamp',
        configuration: { choices: [{ group_id: 1, group_name: 'Hole', option_id: 1, option_name: 'Ø < 5 mm <b>x</b>', is_default: false }], changed_parts: [] },
      }),
    ];
    render(<TakeStockBanner orderId={1} lines={lines} />);
    const banner = await screen.findByTestId('take-stock');
    expect(banner).toHaveTextContent('«Lamp» Hole: Ø < 5 mm <b>x</b> – 1 ready + 0 kits');
    expect(banner.querySelector('b')).toBeNull();
  });

  it('draws nothing when there is nothing to take', async () => {
    vi.spyOn(api, 'getStockOffers').mockResolvedValue([]);
    render(<TakeStockBanner orderId={5} />);
    await waitFor(() => expect(api.getStockOffers).toHaveBeenCalled());
    expect(screen.queryByTestId('take-stock')).not.toBeInTheDocument();
  });
});
