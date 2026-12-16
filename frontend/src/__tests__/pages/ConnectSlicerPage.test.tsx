/**
 * Connect slicer (N37): the administrator's notes in Markdown, the person's
 * own code, and the virtual printers the server says they may send to – with
 * where a file sent there goes.
 */

import type { ReactNode } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen } from '@testing-library/react';
import { render } from '../utils';
import { ConnectSlicerPage } from '../../pages/ConnectSlicerPage';
import type { VPConnectInfo } from '../../api/client';

vi.mock('../../contexts/AuthContext', () => ({
  AuthProvider: ({ children }: { children: ReactNode }) => children,
  useAuth: () => ({ user: { id: 7, username: 'sam' }, isAdmin: false, hasPermission: () => false }),
}));

vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-token'),
  multiVirtualPrinterApi: {
    getConnectInfo: vi.fn(),
    getMyAccessCode: vi.fn().mockResolvedValue({ code: '11112222' }),
    renewMyAccessCode: vi.fn(),
    getCaCertificate: vi.fn().mockResolvedValue({ pem: 'PEM', fingerprint_sha256: 'AB:CD' }),
    getCaCertificateInstaller: vi.fn(),
  },
  api: {
    getUiPreferences: vi.fn().mockResolvedValue({}),
    updateUiPreferences: vi.fn().mockResolvedValue({}),
    getSettings: vi.fn().mockResolvedValue({}),
  },
}));

import { multiVirtualPrinterApi } from '../../api/client';

const INFO: VPConnectInfo = {
  instructions: '## Before you start\n\nConnect to the **VPN** first.',
  printers: [
    {
      id: 1,
      name: 'Line A',
      mode: 'print_queue',
      model: 'C12',
      model_name: 'P1S',
      serial: '01P00A000000001',
      address: '192.0.2.10',
      target_printer_name: 'P1S one',
      send_to_library: true,
      running: true,
    },
    {
      id: 2,
      name: 'Shelf',
      mode: 'file_manager',
      model: 'C12',
      model_name: 'P1S',
      serial: '01P00A000000002',
      address: '192.0.2.11',
      target_printer_name: null,
      // The Library mode never queues: the setting says nothing there.
      send_to_library: true,
      running: false,
    },
    {
      id: 3,
      name: 'Router',
      mode: 'auto_queue',
      model: 'N2S',
      model_name: 'A1',
      serial: '03919A000000003',
      address: '192.0.2.12',
      target_printer_name: null,
      send_to_library: false,
      running: true,
    },
  ],
};

describe('ConnectSlicerPage', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows the notes, the code and where each virtual printer sends a file', async () => {
    vi.mocked(multiVirtualPrinterApi.getConnectInfo).mockResolvedValue(INFO);
    render(<ConnectSlicerPage />);

    expect(await screen.findByRole('heading', { name: 'Before you start' })).toBeInTheDocument();
    expect(screen.getByText('VPN').tagName).toBe('STRONG');
    expect(await screen.findByTestId('slicer-access-code')).toBeInTheDocument();

    expect(
      screen.getByText(
        'Files you send are queued for P1S one. When it is offline or does not fit a file, the file goes to the least busy of your printers that fits it; with none, it stays in the File Manager.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByText('Files you send are saved to the File Manager.')).toBeInTheDocument();
    expect(
      screen.getByText('Files you send go to the Auto Queue, which picks one of your printers by model and filaments.'),
    ).toBeInTheDocument();
    // Only the queue VP with «Send» going to the library says that Print alone queues.
    expect(
      screen.getAllByText('Only “Print” in the slicer queues a file; “Send” saves it to the File Manager.'),
    ).toHaveLength(1);
    expect(screen.getByText('Your slicer shows the live status of P1S one.')).toBeInTheDocument();
    expect(screen.getAllByText('Not running')).toHaveLength(1);
    expect(screen.getByText('192.0.2.11')).toBeInTheDocument();
    expect(screen.getByText('01P00A000000001')).toBeInTheDocument();
  });

  it('says so when there is no virtual printer to send to', async () => {
    vi.mocked(multiVirtualPrinterApi.getConnectInfo).mockResolvedValue({ instructions: '', printers: [] });
    render(<ConnectSlicerPage />);

    expect(
      await screen.findByText('There is no virtual printer you can send to. Ask your administrator.'),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('connect-slicer-instructions')).toBeNull();
  });
});
