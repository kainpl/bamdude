import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { render } from '../utils';
import { api, type BoxGroup } from '../../api/client';
import { PackingEditor } from '../../components/projects/fulfilment/PackingEditor';
import { splitLast, validPacking } from '../../components/projects/fulfilment/packing';

describe('identical places', () => {
  it('splits the last box while keeping the number issued', () => {
    const boxes = [{ name: 'Large', count: 5, gross_g: 30000, units: 100, tare_g: 400,
      length_mm: 700, width_mm: 400, height_mm: 420, remember: true }];
    expect(validPacking(boxes, 500)).toBe(true);
    expect(validPacking(boxes, 499)).toBe(false);
    const split = splitLast(boxes, 0);
    split[1].gross_g = 29000;
    expect(split[1].remember).toBe(false);
    expect(split.reduce((sum, b) => sum + b.gross_g * b.count, 0)).toBe(149000);
    expect(validPacking(split, 500)).toBe(true);
    expect(validPacking([{ ...split[0], units: null }, split[1]], 500)).toBe(false);
    expect(boxes[0].count).toBe(5);
  });
});


function Editor() {
  const [boxes, setBoxes] = useState<BoxGroup[]>([]);
  return <PackingEditor boxes={boxes} onChange={setBoxes} units={2} disabled={false} />;
}

it('does not keep the name of a size that was changed by hand', async () => {
  vi.spyOn(api, 'shippingBoxes').mockResolvedValue([
    { preset: 'np', kg: 10, length_mm: 400, width_mm: 340, height_mm: 285, tare_g: 0 },
  ]);
  const seen = vi.fn<(boxes: BoxGroup[]) => void>();
  function Seen() {
    const [boxes, setBoxes] = useState<BoxGroup[]>([]);
    return <PackingEditor boxes={boxes} onChange={next => { seen(next); setBoxes(next); }} units={2} disabled={false} />;
  }
  render(<Seen />);
  fireEvent.click(screen.getByRole('button', { name: 'Add boxes' }));
  await screen.findByRole('option', { name: /Nova Poshta 10 kg/ });
  fireEvent.change(screen.getByLabelText('Box size'), { target: { value: '0' } });
  expect(seen.mock.lastCall?.[0][0].name).toBe('Nova Poshta 10 kg');
  const length = screen.getByLabelText('Length, cm');
  fireEvent.focus(length);
  fireEvent.change(length, { target: { value: '20' } });
  expect(seen.mock.lastCall?.[0][0]).toMatchObject({ length_mm: 200, name: 'Custom box' });
});

it('keeps the remaining group input and forgets only personal sizes', async () => {
  const dims = { length_mm: 400, width_mm: 340, height_mm: 285, tare_g: 0 };
  vi.spyOn(api, 'shippingBoxes').mockResolvedValue([
    { ...dims, preset: 'np', kg: 10 }, { ...dims, name: 'My parcel' },
  ]);
  const save = vi.spyOn(api, 'saveShippingBoxes').mockResolvedValue([]);
  render(<Editor />);
  const add = screen.getByRole('button', { name: 'Add boxes' });
  fireEvent.click(add);
  expect(await screen.findByRole('option', { name: /Nova Poshta 10 kg/ })).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('Box size'), { target: { value: '0' } });
  expect(screen.queryByText('Forget this size')).toBeNull();
  fireEvent.click(add);
  const second = screen.getAllByLabelText('Gross kg each')[1];
  fireEvent.focus(second);
  fireEvent.change(second, { target: { value: '3.12' } });
  fireEvent.click(screen.getAllByText('Remove group')[0]);
  expect(screen.getByLabelText('Gross kg each')).toBe(second);
  expect((second as HTMLInputElement).value).toBe('3.12');
  fireEvent.change(screen.getByLabelText('Box size'), { target: { value: '1' } });
  fireEvent.click(screen.getByText('Forget this size'));
  await waitFor(() => expect(save).toHaveBeenCalledWith([]));
  await waitFor(() => expect(screen.queryByText('Forget this size')).toBeNull());
  expect(screen.getByRole('option', { name: /Nova Poshta 10 kg/ })).toBeInTheDocument();
});
