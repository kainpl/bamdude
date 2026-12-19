/**
 * The one export dialog (archive, spools): pick the file, then the browser
 * saves what the server made — by a one-time link, never a Blob of ours.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { TableExportModal } from '../../components/TableExportModal';
import { startNativeDownload } from '../../utils/nativeDownload';

vi.mock('../../utils/nativeDownload', () => ({ startNativeDownload: vi.fn() }));

beforeEach(() => {
  localStorage.clear();
  vi.mocked(startNativeDownload).mockClear();
});

function open(createLink = vi.fn().mockResolvedValue({ url: '/api/v1/x/export/dl/g/f.csv' }), onClose = vi.fn()) {
  render(<TableExportModal title="Export things" hint="Every matching row." onClose={onClose} createLink={createLink} />);
  return { createLink, onClose };
}

describe('TableExportModal', () => {
  it('shows the CSV options only for CSV', async () => {
    open();
    expect(screen.getByLabelText('Encoding')).toBeInTheDocument();

    await userEvent.selectOptions(screen.getByLabelText('Format'), 'xlsx');

    expect(screen.queryByLabelText('Encoding')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Delimiter')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Decimal mark')).not.toBeInTheDocument();
  });

  it('asks for a link with the chosen options and hands it to the browser', async () => {
    const { createLink, onClose } = open();
    await userEvent.selectOptions(screen.getByLabelText('Format'), 'xlsx');

    await userEvent.click(screen.getByRole('button', { name: 'Export' }));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(createLink).toHaveBeenCalledWith({ format: 'xlsx', encoding: 'utf-8', delimiter: 'comma', decimal: 'dot' });
    expect(startNativeDownload).toHaveBeenCalledWith('/api/v1/x/export/dl/g/f.csv');
  });

  it('keeps the dialog open with the refusal when no link comes', async () => {
    const { onClose } = open(vi.fn().mockRejectedValue(new Error('Printer not found')));

    await userEvent.click(screen.getByRole('button', { name: 'Export' }));

    expect(await screen.findByText('Printer not found')).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    expect(startNativeDownload).not.toHaveBeenCalled();
  });

  it('starts from the options the spool export remembered', async () => {
    localStorage.setItem('bamdude-csv-export-options', JSON.stringify({ delimiter: 'semicolon', decimal: 'comma' }));
    const { createLink } = open();

    await userEvent.click(screen.getByRole('button', { name: 'Export' }));

    await waitFor(() =>
      expect(createLink).toHaveBeenCalledWith({ format: 'csv', encoding: 'utf-8', delimiter: 'semicolon', decimal: 'comma' }),
    );
  });

  it('takes only the values it knows from a remembered choice', async () => {
    localStorage.setItem(
      'bamdude-csv-export-options',
      JSON.stringify({ format: 'pdf', encoding: 'latin-1', delimiter: 'pipe', decimal: 'comma', extra: 1 }),
    );
    const { createLink } = open();

    await userEvent.click(screen.getByRole('button', { name: 'Export' }));

    await waitFor(() =>
      expect(createLink).toHaveBeenCalledWith({ format: 'csv', encoding: 'utf-8', delimiter: 'comma', decimal: 'comma' }),
    );
  });
});
