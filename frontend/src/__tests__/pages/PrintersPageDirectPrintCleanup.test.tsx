/**
 * Direct Print removes its upload from the library only for someone who may delete it (upstream #3880).
 *
 * The card's Print uploads a file and opens the print dialog with `cleanupLibraryAfterDispatch`, so the upload
 * does not linger. The print door now asks the library's delete right for that removal; the upload is the user's
 * own, so `library:delete_own` is enough. Without either right the dialog opens without it, and the file stays,
 * instead of the print being refused.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const permissions = { granted: [] as string[] };
const upload = { outcome: 'created' };

const mockUseAuth = {
  user: { id: 1, username: 'operator', permissions: [] as string[] },
  authEnabled: true,
  requiresSetup: false,
  loading: false,
  isAdmin: false,
  login: vi.fn(),
  loginWithToken: vi.fn(),
  logout: vi.fn(),
  refreshUser: vi.fn(),
  refreshAuth: vi.fn(),
  hasPermission: vi.fn((permission: string) => permissions.granted.includes(permission)),
  hasAnyPermission: vi.fn((...wanted: string[]) => wanted.some((p) => permissions.granted.includes(p))),
  hasAllPermissions: vi.fn(() => true),
  canModify: vi.fn(() => true),
};

vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => mockUseAuth };
});

// The real dialog has its own tests; here only what the drop opened it with matters.
vi.mock('../../components/PrintModal', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../components/PrintModal')>()),
  PrintModal: (props: { mode: string; libraryFileId?: number; cleanupLibraryAfterDispatch?: boolean }) => (
    <div data-testid="print-modal">
      {props.mode}|file={props.libraryFileId}|cleanup={String(props.cleanupLibraryAfterDispatch)}
    </div>
  ),
}));

// The upload itself is the upload dialog's; here it hands over a printable file at once.
vi.mock('../../components/FileUploadModal', () => ({
  FileUploadModal: (props: { onFileUploaded: (file: Record<string, unknown>) => void }) => (
    <button
      type="button"
      onClick={() =>
        props.onFileUploaded({ id: 7, filename: 'part.gcode.3mf', file_tags: ['gcode', '3mf'], metadata: {}, outcome: upload.outcome })
      }
    >
      uploaded
    </button>
  ),
}));

import { render } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';

const mockPrinter = {
  id: 1,
  name: 'Workhorse',
  ip_address: '192.168.1.100',
  serial_number: '01P00A000000001',
  access_code: '12345678',
  model: 'X1C',
  enabled: true,
  nozzle_diameter: 0.4,
  nozzle_type: 'stainless_steel',
  location: 'Workshop',
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
};

function renderPage() {
  const status = {
    connected: true, state: 'IDLE', progress: 0, layer_num: 0, total_layers: 0,
    temperatures: { nozzle: 25, bed: 25, chamber: 25 }, remaining_time: 0, filename: null,
    wifi_signal: -29, speed_level: 2, vt_tray: [], ams: [],
  };
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([mockPrinter])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(status)),
    http.get('/api/v1/printers/status/batch', ({ request }) =>
      HttpResponse.json(Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map((id) => [id, status])))),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
  );
  render(<PrintersPage />);
}

async function printAnUpload() {
  renderPage();
  await screen.findByText('Workhorse');
  fireEvent.click(await screen.findByRole('button', { name: /^print$/i }));
  fireEvent.click(await screen.findByRole('button', { name: 'uploaded' }));
  await waitFor(() => expect(screen.getByTestId('print-modal')).toBeInTheDocument());
  return screen.getByTestId('print-modal').textContent;
}

describe('PrintersPage – Direct Print removes its upload only for someone who may delete it', () => {
  beforeEach(() => {
    permissions.granted = [];
    upload.outcome = 'created';
  });

  it.each([['library:delete_own'], ['library:delete_all']])('asks for the removal with %s', async (right) => {
    permissions.granted = ['printers:control', right];

    expect(await printAnUpload()).toBe('reprint|file=7|cleanup=true');
  });

  it.each([['deduped'], ['restored']])(
    'prints without it when the upload became a row the library already held (%s)',
    async (outcome) => {
      permissions.granted = ['printers:control', 'library:delete_all'];
      upload.outcome = outcome;

      expect(await printAnUpload()).toBe('reprint|file=7|cleanup=false');
    },
  );

  it('prints without it when the user may not delete library files', async () => {
    permissions.granted = ['printers:control'];

    expect(await printAnUpload()).toBe('reprint|file=7|cleanup=false');
  });
});
