/**
 * The person's own access code for the virtual printers (N37): hidden until
 * asked, copied as is, and replaced only after a confirmation.
 */

import type { ReactNode } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { SlicerAccessCodeCard } from '../../components/SlicerAccessCodeCard';

vi.mock('../../contexts/AuthContext', () => ({
  AuthProvider: ({ children }: { children: ReactNode }) => children,
  useAuth: () => ({ user: { id: 7, username: 'sam' }, isAdmin: false, hasPermission: () => true }),
}));

vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-token'),
  multiVirtualPrinterApi: {
    getMyAccessCode: vi.fn(),
    renewMyAccessCode: vi.fn(),
  },
  api: {
    getUiPreferences: vi.fn().mockResolvedValue({}),
    updateUiPreferences: vi.fn().mockResolvedValue({}),
    getSettings: vi.fn().mockResolvedValue({}),
  },
}));

vi.mock('../../utils/clipboard', () => ({
  copyTextToClipboard: vi.fn().mockResolvedValue(true),
}));

import { multiVirtualPrinterApi } from '../../api/client';
import { copyTextToClipboard } from '../../utils/clipboard';

// Synthetic codes.
const CODE = '11112222';
const NEW_CODE = '33334444';

describe('SlicerAccessCodeCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(multiVirtualPrinterApi.getMyAccessCode).mockResolvedValue({ code: CODE });
    vi.mocked(multiVirtualPrinterApi.renewMyAccessCode).mockResolvedValue({ code: NEW_CODE });
  });

  it('keeps the code hidden until it is asked for', async () => {
    const user = userEvent.setup();
    render(<SlicerAccessCodeCard />);

    const code = await screen.findByTestId('slicer-access-code');
    expect(code).toHaveTextContent('•'.repeat(CODE.length));
    expect(screen.queryByText(CODE)).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Show code' }));
    expect(code).toHaveTextContent(CODE);
  });

  it('copies the code itself, hidden or not', async () => {
    const user = userEvent.setup();
    render(<SlicerAccessCodeCard />);
    await screen.findByTestId('slicer-access-code');

    await user.click(screen.getByRole('button', { name: 'Copy code' }));

    expect(copyTextToClipboard).toHaveBeenCalledWith(CODE);
  });

  it('replaces the code only after the confirmation, then shows the new one', async () => {
    const user = userEvent.setup();
    render(<SlicerAccessCodeCard />);
    await screen.findByTestId('slicer-access-code');

    await user.click(screen.getByRole('button', { name: 'New code' }));
    expect(multiVirtualPrinterApi.renewMyAccessCode).not.toHaveBeenCalled();
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'New code' }));

    await waitFor(() => expect(screen.getByTestId('slicer-access-code')).toHaveTextContent(NEW_CODE));
    expect(multiVirtualPrinterApi.renewMyAccessCode).toHaveBeenCalledTimes(1);
  });
});
