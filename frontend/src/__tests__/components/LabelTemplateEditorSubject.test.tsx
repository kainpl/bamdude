/**
 * What a design is about (G04 · N30): a spool or an order.
 *
 * The subject decides which fields the design may show and which print dialog offers it.
 * The editor lists an order design as one, asks the server for the vocabulary of the
 * subject, and saves the subject with the rest of the design.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { render } from '../utils';
import { LabelTemplateEditor } from '../../components/labels/LabelTemplateEditor';
import { api } from '../../api/client';

// Konva needs a real canvas; the drawing surface is not what is under test.
vi.mock('../../components/labels/LabelCanvas', () => ({ LabelCanvas: () => null }));

const TEXT = {
  type: 'text',
  x_mm: 1,
  y_mm: 1,
  w_mm: 20,
  h_mm: 4,
  content: '{brand}',
  size_mm: 3,
  bold: false,
  italic: false,
  align: 'left',
  valign: 'top',
  fit: 'shrink',
};

const MINE = {
  id: 4,
  name: 'Shelf tag',
  description: '',
  width_mm: 40,
  height_mm: 20,
  shape: 'rect',
  target: 'driver',
  subject: 'spool',
  elements: [TEXT],
  builtin_key: null,
  is_builtin: false,
};

const ORDER = {
  ...MINE,
  id: 6,
  name: 'Order label 58 × 22',
  width_mm: 58,
  height_mm: 22,
  target: 'thermal',
  subject: 'order',
  elements: [{ ...TEXT, content: '{order_name}' }],
  builtin_key: 'order_58x22',
  is_builtin: true,
};

describe('the subject of a label design', () => {
  let update: ReturnType<typeof vi.spyOn>;
  let placeholders: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getLabelTemplates').mockResolvedValue([MINE, ORDER] as never);
    placeholders = vi.spyOn(api, 'getLabelPlaceholders').mockResolvedValue([] as never);
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({} as never);
    vi.spyOn(api, 'previewLabelTemplate').mockResolvedValue({ blob: new Blob(), warnings: [] } as never);
    update = vi.spyOn(api, 'updateLabelTemplate').mockImplementation(((id: number, body: object) =>
      Promise.resolve({ ...MINE, ...body, id })) as never);
    Object.defineProperty(window.URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), configurable: true });
    Object.defineProperty(window.URL, 'revokeObjectURL', { value: vi.fn(), configurable: true });
  });

  it('marks an order design in the list', async () => {
    render(<LabelTemplateEditor />);

    const row = await screen.findByRole('button', { name: /Order label 58 × 22/ });
    expect(row).toHaveTextContent('An order');
    expect(screen.getByRole('button', { name: /Shelf tag/ })).not.toHaveTextContent('An order');
  });

  it('starts a new element of an order design on an order field, from the order vocabulary', async () => {
    render(<LabelTemplateEditor />);
    await userEvent.click(await screen.findByRole('button', { name: /Order label 58 × 22/ }));

    expect(await screen.findByRole('combobox', { name: 'About' })).toHaveValue('order');
    await userEvent.click(screen.getByRole('button', { name: /^Text$/ }));
    await waitFor(() => expect(placeholders).toHaveBeenCalledWith('order'));
    expect(placeholders).not.toHaveBeenCalledWith('spool');

    await userEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
    const saved = update.mock.calls[0][1] as { elements: { content?: string }[] };
    expect(saved.elements.at(-1)?.content).toBe('{order_name}');
  });

  it('saves the subject chosen for a design', async () => {
    render(<LabelTemplateEditor />);
    await userEvent.click(await screen.findByRole('button', { name: /Shelf tag/ }));

    fireEvent.change(await screen.findByRole('combobox', { name: 'About' }), { target: { value: 'order' } });
    expect(screen.getByText(/the bag or box its parts go in/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /^Save$/ }));

    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
    expect(update.mock.calls[0][0]).toBe(4);
    expect(update.mock.calls[0][1]).toMatchObject({ subject: 'order' });
  });
});
