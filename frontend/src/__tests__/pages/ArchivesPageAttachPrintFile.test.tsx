/**
 * An archive without its print file is completed by hand (upstream #4024): the card and the list row offer
 * the printer once more and one's own sliced 3MF; an archive that has its file offers neither.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { getByHint, render } from '../utils';
import { server } from '../mocks/server';
import { api } from '../../api/client';
import { ArchivesPage } from '../../pages/ArchivesPage';

const archive = (id: number, name: string, filePath: string) => ({
  id,
  filename: `${name}.gcode.3mf`,
  file_path: filePath,
  print_name: name,
  printer_id: null,
  status: 'completed',
  created_at: '2026-12-01T09:00:00Z',
  project_id: null,
  project_name: null,
  created_by_id: 1,
  tags: '',
});

let sent: { id: number; name: string }[];

beforeEach(() => {
  localStorage.clear();
  sent = [];
  server.use(
    http.get('/api/v1/archives/', () =>
      HttpResponse.json({
        data: [archive(1, 'Lost', ''), archive(2, 'Whole', 'archive/1/Whole.gcode.3mf')],
        meta: { current_page: 1, per_page: 50, total: 2, last_page: 1 },
      }),
    ),
    http.get('/api/v1/printers/', () => HttpResponse.json([])),
    http.get('/api/v1/projects/', () => HttpResponse.json([])),
    http.get('/api/v1/archives/tags', () => HttpResponse.json([])),
  );
  // The client itself, not the wire: jsdom's File loses its name in the request Node's fetch builds.
  vi.spyOn(api, 'attachPrintFile').mockImplementation(async (id, file) => {
    sent.push({ id, name: file.name });
    if (file.name.includes('raw')) throw new Error('File is not sliced: it has no G-code');
    return { status: 'attached', filename: file.name };
  });
});
afterEach(() => vi.restoreAllMocks());

const rowOf = (id: number) => document.querySelector(`[data-archive-id="${id}"]`) as HTMLElement;
const menuButtons = async (id: number) => {
  await waitFor(() => expect(rowOf(id)).not.toBeNull());
  fireEvent.contextMenu(rowOf(id).firstElementChild ?? rowOf(id));
  await waitFor(() => expect(document.querySelector('.fixed button')).not.toBeNull());
  return screen.getAllByRole('button').filter((el) => el.closest('.fixed')).map((el) => el.textContent);
};
const give = (name: string) =>
  fireEvent.change(screen.getByLabelText('Attach print file', { selector: 'input' }), {
    target: { files: [new File(['zip'], name)] },
  });

describe.each(['grid', 'list'])('ArchivesPage in the %s view', (view) => {
  beforeEach(() => localStorage.setItem('archiveViewMode', view));

  it('takes the sliced file for an archive without one', async () => {
    render(<ArchivesPage />);
    expect(await menuButtons(1)).toEqual(expect.arrayContaining(['Retry 3MF download', 'Attach print file']));

    give('Lost.gcode.3mf');
    expect(await screen.findByText('Print file attached: Lost.gcode.3mf')).toBeInTheDocument();
    expect(sent).toEqual([{ id: 1, name: 'Lost.gcode.3mf' }]);

    give('raw.3mf');
    expect(await screen.findByText('File is not sliced: it has no G-code')).toBeInTheDocument();
  });

  it('offers neither for an archive that has its file', async () => {
    render(<ArchivesPage />);
    const items = await menuButtons(2);
    expect(items).not.toContain('Attach print file');
    expect(items).not.toContain('Retry 3MF download');
  });
});

it('the menu button opens the same menu', async () => {
  render(<ArchivesPage />);
  await waitFor(() => expect(rowOf(1)).not.toBeNull());
  fireEvent.click(getByHint('Right-click for more options', rowOf(1)));
  expect(await screen.findByRole('button', { name: 'Attach print file' })).toBeInTheDocument();
});
