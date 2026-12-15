/**
 * The Kotushkin prices window: a search lists filaments without spending a place, opening one shows each shop's
 * price, and once the week's places are used a new kind cannot be opened while one opened this week still can.
 */
import { describe, it, expect } from 'vitest';
import { screen, fireEvent } from '@testing-library/react';
import { http, HttpResponse } from 'msw';

import { server } from '../mocks/server';
import { getByHint, render } from '../utils';
import { KotushkinPricesModal } from '../../components/KotushkinPricesModal';

const ROW = (id: number, title: string) => ({
  id,
  title,
  brand: 'Bambu Lab',
  material: 'PLA',
  color: 'Black',
  weight_g: 1000,
  diameter: '1.75',
  shops: 3,
  url: `https://kotushkin.com/p/${id}`,
});

const ITEM = {
  id: 8548,
  title: 'Bambu PLA Basic Black 1 kg',
  brand: 'Bambu Lab',
  material: 'PLA',
  color: 'Black',
  weight_g: 1000,
  url: 'https://kotushkin.com/p/8548',
  price: 899,
  per_kg: 899,
  in_stock: true,
  price_min: 850,
  price_max: 990,
  offers: [
    { shop: 'Shop A', title: null, price: 899, old_price: null, per_kg: 899, in_stock: true, url: 'https://kotushkin.com/go/1' },
    { shop: 'Shop B', title: null, price: 950, old_price: null, per_kg: null, in_stock: false, url: null },
  ],
};

const status = (used: number, ids: number[]) =>
  HttpResponse.json({
    connected: true,
    connected_at: '2026-12-10T10:00:00Z',
    pairing: null,
    pairing_in_progress: false,
    items: { used, max: 5, ids, next_free_at: null },
  });

async function search() {
  fireEvent.change(await screen.findByPlaceholderText(/e\.g\. Bambu PLA Basic black/), { target: { value: 'PLA' } });
  fireEvent.click(screen.getByRole('button', { name: /search/i }));
}

describe('KotushkinPricesModal', () => {
  it('opens a found filament and lists each shop with its price', async () => {
    server.use(
      http.get('/api/v1/kotushkin/status', () => status(0, [])),
      http.get('/api/v1/kotushkin/search', () =>
        HttpResponse.json({ total: 1, page: 0, items: [ROW(8548, 'Bambu PLA Basic Black 1 kg')] }),
      ),
      http.get('/api/v1/kotushkin/items/8548', () => HttpResponse.json(ITEM)),
    );
    render(<KotushkinPricesModal onClose={() => {}} />);

    await search();
    fireEvent.click(await screen.findByRole('button', { name: /Bambu PLA Basic Black 1 kg/ }));

    expect(await screen.findByText('Shop A')).toBeInTheDocument();
    expect(screen.getByText('Shop B')).toBeInTheDocument();
    expect(screen.getByText('In stock')).toBeInTheDocument();
    expect(screen.getByText('Out of stock')).toBeInTheDocument();
    expect(getByHint('Open in the shop')).toHaveAttribute('href', 'https://kotushkin.com/go/1');
  });

  it('keeps a new kind shut once the week is used, and a kind opened this week open', async () => {
    server.use(
      http.get('/api/v1/kotushkin/status', () => status(5, [1, 2, 3, 4, 8548])),
      http.get('/api/v1/kotushkin/search', () =>
        HttpResponse.json({
          total: 2,
          page: 0,
          items: [ROW(8548, 'Bambu PLA Basic Black 1 kg'), ROW(9001, 'Polymaker PolyTerra PLA')],
        }),
      ),
    );
    render(<KotushkinPricesModal onClose={() => {}} />);

    await search();
    const opened = await screen.findByRole('button', { name: /Bambu PLA Basic Black 1 kg/ });
    const shut = screen.getByRole('button', { name: /Polymaker PolyTerra PLA/ });

    expect(opened).toBeEnabled();
    expect(opened).toHaveTextContent('opened this week');
    expect(shut).toBeDisabled();
    expect(shut).toHaveAttribute('data-hint', 'All 5 filament kinds of this week are used.');
  });
});
