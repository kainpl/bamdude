/**
 * A dispatch that found our file already on the printer says so in the reader's language
 * (spec reprint-from-printer-storage, «Що бачить людина»): the backend names the message by its
 * code, and the toast renders that code's text instead of the backend's English sentence.
 */
import { describe, expect, it } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { ToastProvider } from '../../contexts/ToastContext';

const fire = (detail: Record<string, unknown>) =>
  act(() => {
    window.dispatchEvent(new CustomEvent('background-dispatch', { detail }));
  });

const ENGLISH = 'File already on pesduke – no upload needed';

describe('dispatch toast – the file is already on the printer', () => {
  it('renders the message by its code', async () => {
    render(<ToastProvider><div /></ToastProvider>);
    fire({
      total: 1, dispatched: 0, processing: 1, completed: 0, failed: 0,
      active_jobs: [{
        job_id: 1, source_name: 'cube.3mf', printer_name: 'pesduke', message: ENGLISH, message_code: 'file_on_printer',
      }],
    });
    expect(await screen.findByText('File already on the printer – no upload needed')).toBeInTheDocument();
    expect(screen.queryByText(ENGLISH)).not.toBeInTheDocument();
  });

  it('names the step before the check without a word about an upload', async () => {
    render(<ToastProvider><div /></ToastProvider>);
    fire({
      total: 1, dispatched: 0, processing: 1, completed: 0, failed: 0,
      active_jobs: [{
        job_id: 3, source_name: 'cube.3mf', printer_name: 'pesduke',
        message: 'Preparing the print on pesduke...', message_code: 'preparing_print',
      }],
    });
    expect(await screen.findByText('Preparing the print')).toBeInTheDocument();
  });

  it('keeps the backend sentence for a message without a code', async () => {
    render(<ToastProvider><div /></ToastProvider>);
    fire({
      total: 1, dispatched: 0, processing: 1, completed: 0, failed: 0,
      active_jobs: [{ job_id: 2, source_name: 'cube.3mf', printer_name: 'pug', message: 'Uploading cube.3mf to pug...' }],
    });
    expect(await screen.findByText('Uploading cube.3mf to pug...')).toBeInTheDocument();
  });
});
