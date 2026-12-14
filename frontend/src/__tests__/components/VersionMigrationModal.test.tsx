/**
 * The wizard that moves a file's waiting work to its new version (spec library-file-new-version r3, §3–§4).
 *
 * A row that waits for a decision defaults to «keep»; «Apply» sends the revision the operator saw with the
 * decisions; a changed queue answers 409 and the wizard reloads with an explanation; Option II's folder-linked
 * file is explained, never retried.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { VersionMigrationModal } from '../../components/library/VersionMigrationModal';
import { server } from '../mocks/server';

const job = {
  id: 5,
  table: 'print_queue',
  action: 'decide',
  reason: 'model_mismatch',
  old_plate: 1,
  new_plate: 1,
  recomputed: {},
  options: ['keep', 'to_auto', 'cancel'],
  line_id: null,
  printer_id: 2,
  queue_id: 2,
  position: 1,
  fits: false,
  checked: true,
  parts: [] as unknown[],
};

function preview(revision: string, overrides: Record<string, unknown> = {}) {
  return {
    revision,
    file_id: 7,
    replacement_id: null,
    plates: [{ index: 1, filaments: [], grams: 5, time_seconds: 600, model: 'P1S', nozzle: '0.4', sliced: true }],
    jobs: [job, { ...job, id: 6, table: 'auto_queue', action: 'move', reason: null, options: [], printer_id: null, queue_id: null }],
    lines: [],
    held_printers: [2],
    hidden_jobs: 0,
    ...overrides,
  };
}

const seen: { previews: number; applied: Record<string, unknown>[]; replacement: unknown[] } = {
  previews: 0,
  applied: [],
  replacement: [],
};

function props() {
  return { fileId: 7, fileName: 'lid.gcode.3mf', onClose: vi.fn() };
}

describe('VersionMigrationModal', () => {
  beforeEach(() => {
    seen.previews = 0;
    seen.applied = [];
    seen.replacement = [];
    server.use(
      http.post('/api/v1/library/files/7/version-migration/preview', async ({ request }) => {
        seen.previews += 1;
        const body = (await request.json()) as Record<string, unknown>;
        seen.replacement.push(body.replacement_file_id ?? null);
        return HttpResponse.json(preview(`r${seen.previews}`));
      }),
    );
  });

  it('modal_shows_needs_decision_defaulting_to_keep', async () => {
    render(<VersionMigrationModal {...props()} />);

    const choice = await screen.findByLabelText('Printer queue job #5');
    expect(choice).toHaveValue('keep');
    expect(screen.getByText('The new slice is for another printer model or nozzle')).toBeInTheDocument();
  });

  it('apply_sends_revision_and_decisions', async () => {
    server.use(
      http.post('/api/v1/library/files/7/version-migration/apply', async ({ request }) => {
        seen.applied.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json({ moved: 1, added: 0, removed: 0, kept: 1 });
      }),
    );
    const onClose = vi.fn();
    const user = userEvent.setup();
    render(<VersionMigrationModal {...props()} onClose={onClose} />);

    await user.selectOptions(await screen.findByLabelText('Printer queue job #5'), 'to_auto');
    await waitFor(() => expect(seen.previews).toBeGreaterThan(1));
    await user.click(screen.getByRole('button', { name: 'Apply' }));

    await waitFor(() => expect(seen.applied).toHaveLength(1));
    expect(seen.applied[0]).toMatchObject({ revision: `r${seen.previews}`, decide: { 'print_queue:5': 'to_auto' } });
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('preview_changed_reloads_with_notice', async () => {
    server.use(
      http.post('/api/v1/library/files/7/version-migration/apply', () =>
        HttpResponse.json({ detail: { error: 'version_preview_changed', message: 'changed' } }, { status: 409 }),
      ),
    );
    const user = userEvent.setup();
    render(<VersionMigrationModal {...props()} />);
    await screen.findByLabelText('Printer queue job #5');
    const before = seen.previews;

    await user.click(screen.getByRole('button', { name: 'Apply' }));

    expect(
      await screen.findByText('The queue or the file changed since the preview. Nothing was moved – here is the new preview.'),
    ).toBeInTheDocument();
    await waitFor(() => expect(seen.previews).toBeGreaterThan(before));
  });

  it('option_two_folder_linked_explains', async () => {
    server.use(
      http.post('/api/v1/library/files/7/version-migration/apply', () =>
        HttpResponse.json({ detail: { error: 'version_folder_linked', message: 'linked' } }, { status: 409 }),
      ),
    );
    const user = userEvent.setup();
    render(<VersionMigrationModal {...props()} />);
    await screen.findByLabelText('Printer queue job #5');

    await user.type(screen.getByLabelText('Move to another file instead (file ID)'), '12');
    await user.click(screen.getByRole('button', { name: 'Show' }));
    await waitFor(() => expect(seen.replacement).toContain(12));
    await user.click(screen.getByRole('button', { name: 'Apply' }));

    expect(
      await screen.findByText(
        'This file belongs to a product through its folder, which would link it again. Unlink the folder from the product first.',
      ),
    ).toBeInTheDocument();
  });

  it('shows_each_jobs_parts_against_its_snapshot_and_unchecked_output', async () => {
    const moving = {
      ...job,
      id: 6,
      table: 'auto_queue',
      action: 'move',
      reason: null,
      options: [],
      checked: false,
      recomputed: { print_time_seconds: 720, filament_slots: { 1: 'PLA', 2: 'PETG' } },
      parts: [
        { key: 'lid', name: 'Lid', old: 4, new: 6, kind: 'count_changed' },
        { key: 'knob', name: 'Knob', old: 1, new: 0, kind: 'vanished' },
        { key: 'base', name: 'Base', old: 1, new: 1, kind: 'same' },
      ],
    };
    server.use(
      http.post('/api/v1/library/files/7/version-migration/preview', () =>
        HttpResponse.json(preview('r1', { jobs: [moving] })),
      ),
    );
    render(<VersionMigrationModal {...props()} />);

    expect(await screen.findByText('Lid: 4 → 6')).toBeInTheDocument();
    expect(screen.getByText('Knob: gone')).toBeInTheDocument();
    expect(screen.queryByText(/Base:/)).not.toBeInTheDocument();
    expect(screen.getByText('Output not checked')).toBeInTheDocument();
    expect(screen.getByText(/PLA, PETG/)).toBeInTheDocument();
  });

  it('a_preview_refused_without_a_known_code_says_so', async () => {
    server.use(
      http.post('/api/v1/library/files/7/version-migration/preview', () =>
        HttpResponse.json({ detail: 'Library file not found' }, { status: 404 }),
      ),
    );
    render(<VersionMigrationModal {...props()} />);

    expect(await screen.findByText('The preview could not be loaded: Library file not found')).toBeInTheDocument();
  });

  it('counts_jobs_on_printers_outside_the_callers_reach', async () => {
    server.use(
      http.post('/api/v1/library/files/7/version-migration/preview', () =>
        HttpResponse.json(preview('r1', { hidden_jobs: 3 })),
      ),
    );
    render(<VersionMigrationModal {...props()} />);

    expect(await screen.findByText('3 jobs on printers outside your reach stay as they are')).toBeInTheDocument();
  });

  it('«Move jobs to another file» opens with the file ID box focused', async () => {
    // The Modal shell focuses its panel on open; an `autoFocus` on the box lost
    // that race, so the dialog opened with nothing to type into.
    render(<VersionMigrationModal {...props()} focusReplacement />);
    await waitFor(() => expect(screen.getByLabelText(/file id|replacement/i)).toHaveFocus());
  });
});
