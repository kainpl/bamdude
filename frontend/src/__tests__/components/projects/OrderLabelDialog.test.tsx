/**
 * An order's label (G04 · N30, upstream #3655): the bag or box its finished parts leave in.
 *
 * The dialog offers only the designs drawn for an order, starts on the one the install seeds,
 * and sends what was typed for this bag – how many parts, a note – with the order's id; the
 * order's own facts are the server's to read. A label printer is offered only to whoever may
 * queue a label, and only the designs a one-bit head can print.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { render } from '../../utils';
import { OrderLabelDialog } from '../../../components/projects/OrderLabelDialog';
import type { Permission } from '../../../api/client';

const auth = vi.hoisted(() => ({ granted: null as Set<string> | null }));

vi.mock('../../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../contexts/AuthContext')>();
  return {
    ...actual,
    useAuth: () => {
      const real = actual.useAuth();
      return { ...real, hasPermission: (p: Permission) => auth.granted?.has(p) ?? true };
    },
  };
});

vi.mock('../../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  api: {
    printOrderLabels: vi.fn(),
    renderOrderLabelPictures: vi.fn(),
    createOrderLabelJobs: vi.fn(),
    previewOrderDeviceLabel: vi.fn(),
    getSettings: vi.fn().mockResolvedValue({}),
    getUiPreferences: vi.fn(),
    getAuthStatus: vi.fn().mockResolvedValue({ auth_enabled: false }),
    getLabelTemplates: vi.fn(),
    getLabelSheets: vi.fn(),
    getLabelDevices: vi.fn(),
  },
}));

import { api } from '../../../api/client';

const PDF_BLOB = new Blob([new Uint8Array([0x25, 0x50, 0x44, 0x46])], { type: 'application/pdf' });
const PNG_BLOB = new Blob([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], { type: 'image/png' });

const design = (over: Record<string, unknown> = {}) => ({
  id: 11,
  name: 'Order label 58 × 22',
  description: 'For the bag or box of an order’s finished parts.',
  width_mm: 58,
  height_mm: 22,
  shape: 'rect',
  target: 'thermal',
  subject: 'order',
  elements: [],
  builtin_key: 'order_58x22',
  is_builtin: true,
  ...over,
});

const SPOOL_DESIGN = design({ id: 7, name: 'Box label 40 × 30', subject: 'spool', target: 'driver', builtin_key: 'box_40x30' });
const MINE = design({ id: 12, name: 'Bag tag', subject: 'order', target: 'driver', builtin_key: null, is_builtin: false });

const SHEET = {
  id: 4,
  name: 'Avery L7160',
  builtin_key: 'avery_l7160',
  page_size: 'A4',
  cell_width_mm: 63.5,
  cell_height_mm: 38.1,
  cols: 3,
  rows: 7,
  margin_top_mm: 15,
  margin_left_mm: 7,
  gap_x_mm: 2.5,
  gap_y_mm: 0,
  is_builtin: true,
  overflow: [],
  fitting_design_ids: [11],
};

const DEVICE = {
  id: 5,
  name: 'QL-820NWB',
  model: 'QL-820NWB',
  installation_id: 'abc',
  enabled: true,
  network: true,
  media: '62',
  printer_reachable: true,
  cassette_width_mm: null,
  cassette_height_mm: null,
  fitting_design_ids: [11],
};

const ORDERS = [{ id: 3, code: 'OR-0003', name: 'Ten flasks' }];

const show = (orders = ORDERS, onClose = vi.fn()) => {
  render(<OrderLabelDialog orders={orders} onClose={onClose} />);
  return onClose;
};

const DESIGN = /^Design$/;

beforeEach(() => {
  vi.clearAllMocks();
  auth.granted = null;
  vi.mocked(api.printOrderLabels).mockResolvedValue(PDF_BLOB);
  vi.mocked(api.renderOrderLabelPictures).mockResolvedValue({ blob: PNG_BLOB, filename: null, warnings: [] });
  vi.mocked(api.previewOrderDeviceLabel).mockResolvedValue(PNG_BLOB);
  vi.mocked(api.createOrderLabelJobs).mockResolvedValue([{ id: 1 }] as never);
  vi.mocked(api.getLabelTemplates).mockResolvedValue([SPOOL_DESIGN, design(), MINE] as never);
  vi.mocked(api.getLabelSheets).mockResolvedValue([] as never);
  vi.mocked(api.getLabelDevices).mockResolvedValue([] as never);
  vi.mocked(api.getSettings).mockResolvedValue({} as never);
  vi.mocked(api.getUiPreferences).mockImplementation((() => api.getSettings()) as never);
  Object.defineProperty(window.URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), configurable: true });
  Object.defineProperty(window.URL, 'revokeObjectURL', { value: vi.fn(), configurable: true });
  vi.spyOn(window, 'open').mockImplementation(() => ({ location: { href: '' } }) as Window);
});

describe('OrderLabelDialog', () => {
  it('starts on the seeded order design and offers no spool design', async () => {
    show();

    const picker = await screen.findByRole('combobox', { name: DESIGN });
    expect(picker).toHaveTextContent('Order label 58 × 22');
    fireEvent.click(picker);
    expect(screen.getByRole('option', { name: /Bag tag/ })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /Box label 40 × 30/ })).not.toBeInTheDocument();
  });

  it('prints what was typed for this bag, by the order’s id', async () => {
    const onClose = show();
    await screen.findByRole('combobox', { name: DESIGN });

    fireEvent.change(screen.getByTestId('order-label-quantity-3'), { target: { value: '25' } });
    fireEvent.change(screen.getByTestId('order-label-note-3'), { target: { value: '  Bag 2 of 3 ' } });
    fireEvent.change(screen.getByTestId('order-label-copies'), { target: { value: '2' } });
    fireEvent.click(screen.getByRole('button', { name: /^Print$/ }));

    await waitFor(() => expect(api.printOrderLabels).toHaveBeenCalledTimes(1));
    expect(api.printOrderLabels).toHaveBeenCalledWith({
      orders: [{ project_id: 3, quantity: 25, note: 'Bag 2 of 3' }],
      template_id: 11,
      copies: 2,
    });
    // The tab was claimed by the click, before the round trip.
    expect(window.open).toHaveBeenCalledWith('', '_blank');
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('sends nothing for an empty count or note', async () => {
    show();
    await screen.findByRole('combobox', { name: DESIGN });
    fireEvent.click(screen.getByRole('button', { name: /^Print$/ }));

    await waitFor(() => expect(api.printOrderLabels).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.printOrderLabels).mock.calls[0][0].orders).toEqual([{ project_id: 3, quantity: null, note: null }]);
  });

  it('keeps a count and a note per order when several are labelled at once', async () => {
    show([...ORDERS, { id: 4, code: 'OR-0004', name: 'Gears' }]);
    await screen.findByRole('combobox', { name: DESIGN });

    expect(screen.getByText('2 orders')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('order-label-quantity-4'), { target: { value: '8' } });
    fireEvent.click(screen.getByRole('button', { name: /^Print$/ }));

    await waitFor(() => expect(api.printOrderLabels).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.printOrderLabels).mock.calls[0][0].orders).toEqual([
      { project_id: 3, quantity: null, note: null },
      { project_id: 4, quantity: 8, note: null },
    ]);
  });

  it('shows the first order’s label, drawn by the server, before printing', async () => {
    show();

    const picture = await screen.findByRole('img', { name: /Preview of the label/ });

    expect(picture).toHaveAttribute('src', 'blob:mock');
    const [body, signal] = vi.mocked(api.renderOrderLabelPictures).mock.calls[0];
    expect(body).toEqual({ orders: [{ project_id: 3, quantity: null, note: null }], template_id: 11, dpi: 203 });
    expect(signal).toBeInstanceOf(AbortSignal);
  });

  it('prints on a sheet from the chosen cell, and refuses a design its cell cannot hold', async () => {
    vi.mocked(api.getLabelSheets).mockResolvedValue([SHEET] as never);
    show();

    fireEvent.click(await screen.findByRole('combobox', { name: /Paper/ }));
    fireEvent.click(screen.getByRole('option', { name: /Avery L7160/ }));
    fireEvent.change(screen.getByLabelText(/Starting position/), { target: { value: '4' } });
    fireEvent.click(screen.getByRole('button', { name: /^Print$/ }));

    await waitFor(() => expect(api.printOrderLabels).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.printOrderLabels).mock.calls[0][0]).toMatchObject({ sheet_id: 4, starting_position: 4 });

    fireEvent.click(screen.getByRole('combobox', { name: DESIGN }));
    expect(screen.getByRole('option', { name: /Bag tag/ })).toBeDisabled();
  });

  it('saves the labels as pictures at the chosen resolution', async () => {
    show();
    await screen.findByRole('combobox', { name: DESIGN });

    fireEvent.change(screen.getByRole('combobox', { name: /Resolution/ }), { target: { value: '600' } });
    fireEvent.click(screen.getByRole('button', { name: /Save as PNG/ }));

    await waitFor(() =>
      expect(api.renderOrderLabelPictures).toHaveBeenCalledWith({
        orders: [{ project_id: 3, quantity: null, note: null }],
        template_id: 11,
        dpi: 600,
      }),
    );
  });

  it('says how to draw one when no design is drawn for an order', async () => {
    vi.mocked(api.getLabelTemplates).mockResolvedValue([SPOOL_DESIGN] as never);
    show();

    expect(await screen.findByText(/No design is drawn for an order’s label/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Print$/ })).not.toBeInTheDocument();
  });
});

describe('a label printer for an order', () => {
  beforeEach(() => {
    vi.mocked(api.getSettings).mockResolvedValue({ device_labels_enabled: true } as never);
    vi.mocked(api.getLabelDevices).mockResolvedValue([DEVICE] as never);
  });

  it('queues the order on the printer with the thermal designs only', async () => {
    const onClose = show();

    fireEvent.click(await screen.findByRole('radio', { name: /On a label printer/ }));
    fireEvent.click(screen.getByRole('combobox', { name: DESIGN }));
    expect(screen.queryByRole('option', { name: /Bag tag/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('option', { name: /Order label 58 × 22/ }));
    fireEvent.change(screen.getByTestId('order-label-note-3'), { target: { value: 'Box 1' } });
    fireEvent.click(screen.getByRole('button', { name: /QL-820NWB/ }));

    await waitFor(() => expect(api.createOrderLabelJobs).toHaveBeenCalledTimes(1));
    expect(api.createOrderLabelJobs).toHaveBeenCalledWith({
      device_id: 5,
      orders: [{ project_id: 3, quantity: null, note: 'Box 1' }],
      copies: 1,
      template_id: 11,
    });
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('lets the printer pick the design that fits what it holds', async () => {
    show();

    fireEvent.click(await screen.findByRole('radio', { name: /On a label printer/ }));
    fireEvent.click(screen.getByRole('button', { name: /QL-820NWB/ }));

    await waitFor(() => expect(api.createOrderLabelJobs).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.createOrderLabelJobs).mock.calls[0][0]).not.toHaveProperty('template_id');
  });

  it('offers no label printer to whoever may not queue a label', async () => {
    auth.granted = new Set(['orders:read', 'label_templates:read']);
    show();

    await screen.findByRole('combobox', { name: DESIGN });
    expect(screen.queryByRole('radio', { name: /On a label printer/ })).not.toBeInTheDocument();
    expect(api.getLabelDevices).not.toHaveBeenCalled();
  });
});
