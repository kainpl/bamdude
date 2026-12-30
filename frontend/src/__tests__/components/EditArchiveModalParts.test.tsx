/**
 * Tests for per-part defective steppers in EditArchiveModal (Task 9 of the
 * parts-ledger plan). When an archive carries `parts` (Task 8), the flat
 * "Defective Parts" number input is replaced by one clamped stepper per
 * part; an archive with no parts keeps the flat field.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { EditArchiveModal } from '../../components/EditArchiveModal';
import type { Archive } from '../../api/client';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const baseArchive: Archive = {
  id: 7,
  printer_id: 1,
  project_id: null,
  project_name: null,
  project_line_id: null,
  library_file_id: null,
  filename: 'multi-part.gcode.3mf',
  file_path: '/archives/multi-part.gcode.3mf',
  file_size: 1024,
  content_hash: null,
  source_content_hash: null,
  applied_patches: null,
  effective_hash: null,
  thumbnail_path: null,
  timelapse_path: null,
  source_3mf_path: null,
  f3d_path: null,
  duplicates: null,
  duplicate_count: 0,
  duplicate_sequence: 0,
  original_archive_id: null,
  object_count: null,
  skip_objects_supported: false,
  print_name: 'Multi-part plate',
  print_time_seconds: null,
  actual_time_seconds: null,
  time_accuracy: null,
  filament_used_grams: null,
  filament_type: null,
  filament_color: null,
  layer_height: null,
  total_layers: null,
  nozzle_diameter: null,
  bed_temperature: null,
  bed_type: null,
  nozzle_temperature: null,
  sliced_for_model: null,
  plate_index: null,
  status: 'completed',
  started_at: null,
  completed_at: null,
  extra_data: null,
  makerworld_url: null,
  designer: null,
  external_url: null,
  is_favorite: false,
  tags: '',
  notes: '',
  cost: null,
  photos: null,
  failure_reason: null,
  quantity: 6,
  defective_count: 0,
  energy_kwh: null,
  energy_cost: null,
  swap_compatible: false,
  swap_compatibility_known: true,
  queue_id: null,
  batch_id: null,
  error_message: null,
  created_at: '2024-01-01T00:00:00Z',
  created_by_id: null,
  created_by_username: null,
  parts: [
    { id: 1, name: 'lid', name_key: 'lid', quantity: 2, defective: 0 },
    { id: 2, name: 'base.stl', name_key: 'base.stl', quantity: 4, defective: 1 },
  ],
};

describe('per-part defective entry', () => {
  const mockOnClose = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    server.use(
      http.get('/api/v1/projects/', () => HttpResponse.json({ items: [], meta: { total: 0, current_page: 1, per_page: 20, last_page: 1 } })),
      http.get('/api/v1/archives/tags', () => HttpResponse.json([])),
      // The detail fetch the modal fires when its prop carries no parts (the
      // list shape). Default: still no parts — individual tests override.
      http.get('/api/v1/archives/:id', () => HttpResponse.json({ ...baseArchive, parts: [] })),
      http.patch('/api/v1/archives/:id', async ({ request }) => {
        const body = await request.json();
        // Global constraint: PATCH always answers with parts: [] — the modal
        // must never read fresh per-part state back out of this response.
        return HttpResponse.json({ ...baseArchive, ...(body as object), parts: [] });
      })
    );
  });

  it('shows one stepper per part instead of the flat field', () => {
    render(<EditArchiveModal archive={baseArchive} onClose={mockOnClose} />);

    expect(screen.getByText('lid')).toBeInTheDocument();
    expect(screen.getByText('base.stl')).toBeInTheDocument();
    // the flat defective input is gone
    expect(screen.queryByTestId('defective-count-input')).toBeNull();
  });

  it('shows the whole name of a part on hover, since a long one is cut', () => {
    render(<EditArchiveModal archive={baseArchive} onClose={mockOnClose} />);
    expect(screen.getByText('base.stl')).toHaveAttribute('data-hint', 'base.stl');
  });

  it('caps each stepper at that part quantity and derives the sum', () => {
    render(<EditArchiveModal archive={baseArchive} onClose={mockOnClose} />);

    const lid = screen.getByTestId('part-defective-1') as HTMLInputElement;
    // The typed number stands while the field is edited and is capped when it is left.
    fireEvent.change(lid, { target: { value: '99' } });
    fireEvent.blur(lid);
    expect(lid.value).toBe('2');
    // summary line shows 2 (lid, clamped) + 1 (base.stl, untouched) = 3
    expect(screen.getByTestId('parts-defective-total').textContent).toContain('3');
  });

  it('an archive without parts keeps the flat field', () => {
    render(<EditArchiveModal archive={{ ...baseArchive, parts: [] }} onClose={mockOnClose} />);

    expect(screen.getByTestId('defective-count-input')).toBeInTheDocument();
    expect(screen.queryByTestId('part-defective-1')).toBeNull();
  });

  it('fetches the detail when the prop arrives from the list (parts: [])', async () => {
    // ⚠️ Regression: the Archives page hands the modal a LIST-shaped archive,
    // and list responses carry parts: [] by design — the steppers were
    // unreachable until the modal learned to fetch the detail itself.
    server.use(
      // tags must outrank :id here — server.use() prepends, and without this
      // the ':id' pattern would swallow /archives/tags and crash the modal.
      http.get('/api/v1/archives/tags', () => HttpResponse.json([])),
      http.get('/api/v1/archives/:id', () => HttpResponse.json(baseArchive)),
    );

    render(<EditArchiveModal archive={{ ...baseArchive, parts: [] }} onClose={mockOnClose} />);

    expect(await screen.findByTestId('part-defective-1')).toBeInTheDocument();
    expect(screen.queryByTestId('defective-count-input')).toBeNull();
    // the late-arriving rows also seed the stepper state (base.stl carries 1)
    expect(screen.getByTestId('parts-defective-total').textContent).toContain('1');
  });

  it('sends parts_defective plus the derived defective_count on save', async () => {
    const user = userEvent.setup();
    let sentBody: Record<string, unknown> | null = null;
    server.use(
      http.patch('/api/v1/archives/:id', async ({ request }) => {
        sentBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...baseArchive, ...sentBody, parts: [] });
      })
    );

    render(<EditArchiveModal archive={baseArchive} onClose={mockOnClose} />);

    const lid = screen.getByTestId('part-defective-1') as HTMLInputElement;
    fireEvent.change(lid, { target: { value: '1' } });

    await user.click(screen.getByRole('button', { name: /save/i }));

    await waitFor(() => {
      expect(sentBody).not.toBeNull();
    });
    expect(sentBody!.parts_defective).toEqual([
      { id: 1, defective: 1 },
      { id: 2, defective: 1 },
    ]);
    // 1 (lid) + 1 (base.stl) = 2
    expect(sentBody!.defective_count).toBe(2);
  });

  it('omits parts_defective and defective_count on a save that never touched a stepper', async () => {
    // A backfilled multi-part archive can legitimately hold a flat,
    // unattributed legacy defective_count with every part row at
    // defective=0 — saving after editing only e.g. notes must not resend
    // the (zeroed) per-part sum and clobber that historical count.
    const user = userEvent.setup();
    let sentBody: Record<string, unknown> | null = null;
    server.use(
      http.patch('/api/v1/archives/:id', async ({ request }) => {
        sentBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...baseArchive, ...sentBody, parts: [] });
      })
    );

    render(<EditArchiveModal archive={baseArchive} onClose={mockOnClose} />);

    await user.type(screen.getByPlaceholderText('Add notes about this print...'), 'just a note');
    await user.click(screen.getByRole('button', { name: /save/i }));

    await waitFor(() => {
      expect(sentBody).not.toBeNull();
    });
    expect(sentBody!.notes).toBe('just a note');
    expect(sentBody!).not.toHaveProperty('parts_defective');
    expect(sentBody!).not.toHaveProperty('defective_count');
  });

  it('sends both fields once any stepper is touched, defective_count equal to the sum', async () => {
    const user = userEvent.setup();
    let sentBody: Record<string, unknown> | null = null;
    server.use(
      http.patch('/api/v1/archives/:id', async ({ request }) => {
        sentBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...baseArchive, ...sentBody, parts: [] });
      })
    );

    render(<EditArchiveModal archive={baseArchive} onClose={mockOnClose} />);

    const baseStl = screen.getByTestId('part-defective-2') as HTMLInputElement;
    fireEvent.change(baseStl, { target: { value: '3' } });

    await user.click(screen.getByRole('button', { name: /save/i }));

    await waitFor(() => {
      expect(sentBody).not.toBeNull();
    });
    expect(sentBody!.parts_defective).toEqual([
      { id: 1, defective: 0 },
      { id: 2, defective: 3 },
    ]);
    // 0 (lid, untouched) + 3 (base.stl, edited) = 3
    expect(sentBody!.defective_count).toBe(3);
  });

  it.each([
    [2, '2 of these parts were already received or given to stock. They stay counted there – write off those still on the shelf.'],
    [0, null],
  ])('says how many had left the order already (%i)', async (used, text) => {
    server.use(
      http.patch('/api/v1/archives/:id', () => HttpResponse.json({ ...baseArchive, defects_already_used: used }))
    );
    const onClose = vi.fn();
    render(<EditArchiveModal archive={baseArchive} onClose={onClose} />);
    fireEvent.change(screen.getByTestId('part-defective-2'), { target: { value: '3' } });
    await userEvent.click(screen.getByRole('button', { name: /save/i }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    if (text) expect(await screen.findByText(text)).toBeInTheDocument();
    else expect(screen.queryByText(/already received or given to stock/)).not.toBeInTheDocument();
  });
});
