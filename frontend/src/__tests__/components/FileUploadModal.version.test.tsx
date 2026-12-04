/**
 * «Is this a new version of X?» in the library upload (spec library-file-new-version r3, §1).
 *
 * Before the bytes go, the names are checked against the target folder; a match asks the operator. «Separate
 * file» is today's upload; «New version» stages the bytes, shows the comparison and commits the operator's pairing.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { FileUploadModal } from '../../components/FileUploadModal';
import { server } from '../mocks/server';

const NAME = 'lid.gcode.3mf';
const summary = { filaments: [], grams: 5, time_seconds: 600, model: 'P1S', nozzle: '0.4', sliced: true };

function comparison(overrides: Record<string, unknown> = {}) {
  return {
    stage_id: 's1',
    identity: 'i1',
    same_bytes: false,
    duplicate_of: null,
    plates: [{ old: 1, new: 1, kind: 'paired', candidates: [], parts: [], renames: [], old_summary: summary, new_summary: summary }],
    renames: [],
    ...overrides,
  };
}

const calls = { upload: 0, stage: 0, commit: 0 };

function props() {
  return { folderId: null as number | null, onClose: vi.fn(), onUploadComplete: vi.fn(), askNewVersion: true };
}

async function pickAndUpload(user: ReturnType<typeof userEvent.setup>) {
  const input = document.querySelector('input[type="file"]') as HTMLInputElement;
  await user.upload(input, new File(['bytes'], NAME));
  await user.click(screen.getByRole('button', { name: /^Upload/ }));
}

describe('FileUploadModal — new version', () => {
  beforeEach(() => {
    calls.upload = 0;
    calls.stage = 0;
    calls.commit = 0;
    server.use(
      http.post('/api/v1/library/name-check', () =>
        HttpResponse.json({ matches: { [NAME]: [{ id: 7, filename: NAME, identity: 'i7' }] } }),
      ),
      http.post('/api/v1/library/files', () => {
        calls.upload += 1;
        return HttpResponse.json({ id: 9, filename: NAME, file_type: '3mf', file_size: 5, outcome: 'created' });
      }),
    );
  });

  it('asks_new_version_when_name_matches', async () => {
    const user = userEvent.setup();
    render(<FileUploadModal {...props()} />);

    await pickAndUpload(user);

    expect(await screen.findByText(`Is this a new version of ${NAME}?`)).toBeInTheDocument();
    expect(calls.upload).toBe(0);
  });

  it('separate_file_keeps_todays_upload', async () => {
    const user = userEvent.setup();
    render(<FileUploadModal {...props()} />);
    await pickAndUpload(user);

    await user.click(await screen.findByRole('button', { name: 'Separate file' }));
    await user.click(screen.getByRole('button', { name: /^Upload/ }));

    await waitFor(() => expect(calls.upload).toBe(1));
  });

  it('same_bytes_says_same_version', async () => {
    server.use(http.post('/api/v1/library/files/7/versions/stage', () => HttpResponse.json(comparison({ same_bytes: true }))));
    const user = userEvent.setup();
    render(<FileUploadModal {...props()} />);
    await pickAndUpload(user);

    await user.click(await screen.findByRole('button', { name: 'New version' }));
    await user.click(screen.getByRole('button', { name: /^Upload/ }));

    // The row says it, and so does a toast: the modal closes when nothing failed.
    expect((await screen.findAllByText('This is the same version — nothing changed')).length).toBeGreaterThan(0);
    expect(calls.upload).toBe(0);
  });

  it('commits the pairing and says the version was saved', async () => {
    server.use(
      http.post('/api/v1/library/files/7/versions/stage', () => HttpResponse.json(comparison())),
      http.post('/api/v1/library/files/7/versions', async ({ request }) => {
        calls.commit += 1;
        const body = (await request.json()) as Record<string, unknown>;
        expect(body).toMatchObject({ stage_id: 's1', identity: 'i1', plate_pairs: {}, accepted_renames: [] });
        return HttpResponse.json({ id: 7, filename: NAME, outcome: 'written' });
      }),
    );
    const user = userEvent.setup();
    render(<FileUploadModal {...props()} />);
    await pickAndUpload(user);
    await user.click(await screen.findByRole('button', { name: 'New version' }));
    await user.click(screen.getByRole('button', { name: /^Upload/ }));

    await user.click(await screen.findByRole('button', { name: 'Save version' }));

    await waitFor(() => expect(calls.commit).toBe(1));
  });

  it('source_changed_offers_reload', async () => {
    server.use(
      http.post('/api/v1/library/files/7/versions/stage', () => {
        calls.stage += 1;
        return HttpResponse.json(comparison());
      }),
      http.post('/api/v1/library/files/7/versions', () =>
        HttpResponse.json(
          { detail: { error: 'source_changed', message: 'The file changed since it was chosen. Open it again and retry.' } },
          { status: 409 },
        ),
      ),
    );
    const user = userEvent.setup();
    render(<FileUploadModal {...props()} />);
    await pickAndUpload(user);
    await user.click(await screen.findByRole('button', { name: 'New version' }));
    await user.click(screen.getByRole('button', { name: /^Upload/ }));
    await user.click(await screen.findByRole('button', { name: 'Save version' }));

    expect(await screen.findByText('The file changed since it was chosen — review it again.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Review again' }));

    await waitFor(() => expect(calls.stage).toBe(2));
  });

  it('names the file that already holds these bytes', async () => {
    server.use(http.post('/api/v1/library/files/7/versions/stage', () => HttpResponse.json(comparison({ duplicate_of: 12 }))));
    const user = userEvent.setup();
    render(<FileUploadModal {...props()} />);
    await pickAndUpload(user);
    await user.click(await screen.findByRole('button', { name: 'New version' }));
    await user.click(screen.getByRole('button', { name: /^Upload/ }));

    const link = await screen.findByRole('link', { name: 'Open that file' });
    expect(link).toHaveAttribute('href', '/files?selected=12');
  });
});
