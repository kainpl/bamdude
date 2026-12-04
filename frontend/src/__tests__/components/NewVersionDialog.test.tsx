/**
 * «Upload a new version» / «Return the previous version» on a file's card (spec library-file-new-version r3, §1–§2):
 * the bytes are staged, the pairing step answered, the version committed.
 */

import { describe, it, expect, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { NewVersionDialog } from '../../components/library/NewVersionDialog';
import { server } from '../mocks/server';

const summary = { filaments: [], grams: 5, time_seconds: 600, model: 'P1S', nozzle: '0.4', sliced: true };
const comparison = {
  stage_id: 's9',
  identity: 'i9',
  same_bytes: false,
  duplicate_of: null,
  plates: [{ old: 1, new: 1, kind: 'paired', candidates: [], parts: [], renames: [], old_summary: summary, new_summary: summary }],
  renames: [],
};

describe('NewVersionDialog', () => {
  it('returns the previous version through the pairing step', async () => {
    const committed: unknown[] = [];
    server.use(
      http.post('/api/v1/library/files/7/versions/stage-previous', () => HttpResponse.json(comparison)),
      http.post('/api/v1/library/files/7/versions', async ({ request }) => {
        committed.push(await request.json());
        return HttpResponse.json({ id: 7, filename: 'lid.gcode.3mf', outcome: 'written' });
      }),
    );
    const onClose = vi.fn();
    const user = userEvent.setup();
    render(<NewVersionDialog fileId={7} fileName="lid.gcode.3mf" mode="previous" onClose={onClose} />);

    await user.click(await screen.findByRole('button', { name: 'Save version' }));

    await waitFor(() => expect(committed).toEqual([{ stage_id: 's9', identity: 'i9', plate_pairs: {}, accepted_renames: [] }]));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('opens_the_duplicate_inside_the_app_without_a_reload', async () => {
    server.use(
      http.post('/api/v1/library/files/7/versions/stage', () => HttpResponse.json({ ...comparison, duplicate_of: 9 })),
    );
    const onClose = vi.fn();
    const user = userEvent.setup();
    render(<NewVersionDialog fileId={7} fileName="lid.gcode.3mf" mode="upload" onClose={onClose} />);
    await user.upload(screen.getByLabelText('Choose the new version'), new File(['x'], 'lid.gcode.3mf'));

    await user.click(await screen.findByRole('link', { name: 'Open that file' }));

    expect(`${window.location.pathname}${window.location.search}`).toBe('/files?selected=9');
    expect(onClose).toHaveBeenCalled();
  });

  it('stages a chosen file as the new version', async () => {
    let staged = 0;
    server.use(
      http.post('/api/v1/library/files/7/versions/stage', () => {
        staged += 1;
        return HttpResponse.json({ ...comparison, same_bytes: true });
      }),
    );
    const user = userEvent.setup();
    render(<NewVersionDialog fileId={7} fileName="lid.gcode.3mf" mode="upload" onClose={vi.fn()} />);

    await user.upload(screen.getByLabelText('Choose the new version'), new File(['x'], 'lid.gcode.3mf'));

    expect((await screen.findAllByText('This is the same version — nothing changed')).length).toBeGreaterThan(0);
    expect(staged).toBe(1);
  });
});
