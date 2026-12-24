/**
 * Tests for the VirtualPrinterDiagnosticModal component.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import { render } from '../utils';
import { VirtualPrinterDiagnosticModal } from '../../components/VirtualPrinterDiagnosticModal';
import { downloadTextFile } from '../../utils/clipboard';
import type { VPDiagnosticCheck, VPDiagnosticResult } from '../../api/client';

vi.mock('../../utils/clipboard', async (importActual) => ({
  ...await importActual<typeof import('../../utils/clipboard')>(),
  downloadTextFile: vi.fn(),
}));

const problemResult: VPDiagnosticResult = {
  vp_id: 3,
  vp_name: 'Garage VP',
  mode: 'file_manager',
  overall: 'problems',
  checks: [
    { id: 'enabled', status: 'pass', params: {} },
    { id: 'running', status: 'fail', params: {} },
    { id: 'port_mqtt', status: 'fail', params: { port: 8883 } },
  ],
};

/** Stub the diagnostic endpoint and count how often it is hit. */
function setupDiagnostic(result: VPDiagnosticResult): { calls: () => number } {
  let count = 0;
  server.use(
    http.get('*/virtual-printers/:id/diagnostic', () => {
      count += 1;
      return HttpResponse.json(result);
    }),
  );
  return { calls: () => count };
}

describe('VirtualPrinterDiagnosticModal', () => {
  it('runs the diagnostic on mount and renders the checks', async () => {
    const probe = setupDiagnostic(problemResult);

    render(<VirtualPrinterDiagnosticModal vpId={3} vpName="Garage VP" onClose={() => {}} />);

    expect(await screen.findByText(/Found problems that explain/)).toBeInTheDocument();
    expect(probe.calls()).toBe(1);
    // Per-check titles render; the port param is interpolated into the title.
    expect(screen.getByText('Services running')).toBeInTheDocument();
    expect(screen.getByText('Control service (port 8883)')).toBeInTheDocument();
  });

  it('re-runs the diagnostic when "Run again" is clicked', async () => {
    const probe = setupDiagnostic(problemResult);
    const user = userEvent.setup();

    render(<VirtualPrinterDiagnosticModal vpId={3} vpName="Garage VP" onClose={() => {}} />);

    await screen.findByText(/Found problems that explain/);
    expect(probe.calls()).toBe(1);

    await user.click(screen.getByText('Run again'));
    await waitFor(() => expect(probe.calls()).toBe(2));
  });

  it('calls onClose when the Close button is clicked', async () => {
    setupDiagnostic({ ...problemResult, overall: 'ok' });
    const onClose = vi.fn();
    const user = userEvent.setup();

    render(<VirtualPrinterDiagnosticModal vpId={3} vpName="Garage VP" onClose={onClose} />);

    await screen.findByText(/set up correctly/);
    await user.click(screen.getByText('Close'));
    expect(onClose).toHaveBeenCalled();
  });

  // Upstream #4030: a slicer without the CA shows only "code=-1".
  describe('whether the slicer trusts the certificate', () => {
    beforeEach(() => vi.mocked(downloadTextFile).mockClear());

    function show(check: Partial<VPDiagnosticCheck>) {
      setupDiagnostic({
        ...problemResult,
        overall: check.status === 'fail' ? 'problems' : 'ok',
        checks: [{ id: 'slicer_trust', status: 'skip', params: {}, ...check }],
      });
      render(<VirtualPrinterDiagnosticModal vpId={3} vpName="Garage VP" onClose={() => {}} />);
    }

    it('names the computer that refused it and offers the CA certificate there', async () => {
      server.use(http.get('*/virtual-printers/ca-certificate', () =>
        HttpResponse.json({ pem: 'PEM', fingerprint_sha256: 'AB' })));
      show({ status: 'fail', params: { client: '10.0.0.7', at: '2026-12-24T10:15:00+00:00' } });

      const detail = await screen.findByText(/10\.0\.0\.7/);
      expect(detail).toHaveTextContent(/code=-1/);
      expect(detail).toHaveTextContent(/2026/);
      expect(detail).not.toHaveTextContent('2026-12-24T10');
      expect(screen.getByRole('link', { name: /guide/i })).toHaveAttribute(
        'href', 'https://docs.bamdude.top/features/virtual-printer/#install-script');
      await userEvent.setup().click(screen.getByRole('button', { name: /CA certificate/ }));
      await waitFor(() => expect(downloadTextFile).toHaveBeenCalledWith(
        'PEM', 'bamdude-virtual-printer-ca.crt', 'application/x-pem-file'));
    });

    it('says it cannot tell before a slicer came, and still offers the certificate', async () => {
      show({});
      expect(await screen.findByText(/No slicer has connected/)).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /CA certificate/ })).toBeInTheDocument();
    });

    it('offers nothing to install when the slicer accepted it', async () => {
      show({ status: 'pass', params: { client: '10.0.0.7', at: '2026-12-24T10:15:00+00:00' } });
      expect(await screen.findByText(/10\.0\.0\.7/)).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /CA certificate/ })).toBeNull();
    });
  });
});
