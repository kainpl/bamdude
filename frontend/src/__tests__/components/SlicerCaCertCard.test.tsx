/**
 * The slicer CA card: the certificate, and the scripts that add it to the
 * slicers (Settings > Virtual printer).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { SlicerCaCertCard } from '../../components/SlicerCaCertCard';

vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  multiVirtualPrinterApi: {
    getCaCertificate: vi.fn().mockResolvedValue({
      pem: '-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n',
      fingerprint_sha256: 'AB:CD',
    }),
    getCaCertificateInstaller: vi.fn(),
  },
  api: {
    getUiPreferences: vi.fn().mockResolvedValue({}),
    updateUiPreferences: vi.fn().mockResolvedValue({}),
    getSettings: vi.fn().mockResolvedValue({}),
  },
}));

vi.mock('../../utils/clipboard', () => ({
  copyTextToClipboard: vi.fn().mockResolvedValue(false),
  downloadTextFile: vi.fn(),
}));

import { multiVirtualPrinterApi } from '../../api/client';
import { downloadTextFile } from '../../utils/clipboard';

describe('SlicerCaCertCard', () => {
  beforeEach(() => vi.clearAllMocks());

  it.each([
    ['windows', 'bamdude-slicer-cert.cmd'],
    ['unix', 'bamdude-slicer-cert.sh'],
  ] as const)('downloads the %s script under its own name', async (platform, filename) => {
    const user = userEvent.setup();
    vi.mocked(multiVirtualPrinterApi.getCaCertificateInstaller).mockResolvedValue({ filename, content: 'script' });
    render(<SlicerCaCertCard />);

    await user.click(screen.getByTestId(`vp-ca-installer-${platform}`));

    expect(multiVirtualPrinterApi.getCaCertificateInstaller).toHaveBeenCalledWith(platform);
    await waitFor(() => expect(downloadTextFile).toHaveBeenCalledWith('script', filename, 'application/octet-stream'));
  });

  it('says why a script could not be made', async () => {
    const user = userEvent.setup();
    vi.mocked(multiVirtualPrinterApi.getCaCertificateInstaller).mockRejectedValue(new Error('Paused for restore'));
    render(<SlicerCaCertCard />);

    await user.click(screen.getByTestId('vp-ca-installer-windows'));

    expect(await screen.findByText('Paused for restore')).toBeInTheDocument();
    expect(downloadTextFile).not.toHaveBeenCalled();
  });

  it('says a failed copy failed, not "Copy"', async () => {
    const user = userEvent.setup();
    render(<SlicerCaCertCard />);
    const copy = screen.getByRole('button', { name: 'Copy' });
    await waitFor(() => expect(copy).toBeEnabled());

    await user.click(copy);

    expect(await screen.findByText(/Could not copy – select the certificate/)).toBeInTheDocument();
  });
});
