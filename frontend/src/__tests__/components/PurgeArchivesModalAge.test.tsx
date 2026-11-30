/**
 * The purge runs with the age its preview was made for (upstream 847baa347, adapted).
 *
 * The age field is debounced into the preview; the confirm button used to run with
 * the value still being typed while the count on it came from the previous age.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { api } from '../../api/client';
import { ToastProvider } from '../../contexts/ToastContext';
import { PurgeArchivesModal } from '../../components/PurgeArchivesModal';

function renderModal() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <PurgeArchivesModal onClose={() => {}} />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

describe('PurgeArchivesModal age', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getArchiveCleanupStatus').mockResolvedValue({ enabled: true, days: 30 } as Awaited<
      ReturnType<typeof api.getArchiveCleanupStatus>
    >);
    vi.spyOn(api, 'getArchiveCleanupPreview').mockImplementation(
      async (days?: number) =>
        ({ enabled: true, days, archives: days === 30 ? 5 : 2, groups: 1, bytes: 1024 }) as unknown as Awaited<
          ReturnType<typeof api.getArchiveCleanupPreview>
        >,
    );
    vi.spyOn(api, 'runArchiveCleanup').mockResolvedValue({ archives_cleared: 2, bytes_freed: 1024 } as Awaited<
      ReturnType<typeof api.runArchiveCleanup>
    >);
  });

  it('confirms only the previewed age and purges with it', async () => {
    const user = userEvent.setup();
    renderModal();

    const confirm = await screen.findByRole('button', { name: 'Clear 5 archive(s)' });
    await waitFor(() => expect(confirm).toBeEnabled());

    const field = screen.getByLabelText('Clear designs whose newest print is older than');
    await user.type(field, '0');
    expect(field).toHaveValue(300);

    // The field says 300 while the shown count is still the 30-day one: not confirmable.
    expect(screen.getByRole('button', { name: /Clear \d+ archive/ })).toBeDisabled();

    const updated = await screen.findByRole('button', { name: 'Clear 2 archive(s)' });
    await waitFor(() => expect(updated).toBeEnabled());
    await user.click(updated);

    await waitFor(() => expect(api.runArchiveCleanup).toHaveBeenCalledTimes(1));
    expect(api.runArchiveCleanup).toHaveBeenCalledWith(300);
    expect(api.getArchiveCleanupPreview).toHaveBeenCalledWith(300);
  });
});
