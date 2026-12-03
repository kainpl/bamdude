/**
 * Settings › Licences: the installation's third-party notices first, BamDude's
 * own licence a tab away, and a plain sentence when the installation carries
 * no such file (a copy run from the source code).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';

import { api, ApiError } from '../../api/client';
import { LicencesModal } from '../../components/LicencesModal';
import { render, screen } from '../utils';

afterEach(() => vi.restoreAllMocks());

describe('LicencesModal', () => {
  it('shows the third-party notices, then the BamDude licence', async () => {
    const get = vi.spyOn(api, 'getLicenceText').mockImplementation(async (kind) =>
      kind === 'third-party'
        ? { name: 'THIRD_PARTY_NOTICES.txt', text: 'FFmpeg 8.1.4 - GPL-3.0' }
        : { name: 'LICENSE', text: 'GNU AFFERO GENERAL PUBLIC LICENSE' },
    );
    render(<LicencesModal onClose={() => {}} />);

    expect(await screen.findByText('FFmpeg 8.1.4 - GPL-3.0')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'BamDude licence' }));
    expect(await screen.findByText('GNU AFFERO GENERAL PUBLIC LICENSE')).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith('license');
  });

  it('says so when the installation carries no notices', async () => {
    vi.spyOn(api, 'getLicenceText').mockRejectedValue(
      new ApiError('This installation does not include this file.', 404, 'notices_not_shipped'),
    );
    render(<LicencesModal onClose={() => {}} />);

    expect(await screen.findByTestId('licences-error')).toHaveTextContent(
      'This installation does not include this file.',
    );
  });
});
