/**
 * A dispatch that found our file already on the printer says so in the reader's language
 * (spec reprint-from-printer-storage, «Що бачить людина»): the backend names the message by its
 * code, and the toast renders that code's text instead of the backend's English sentence.
 */
import { describe, expect, it } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { ToastProvider } from '../../contexts/ToastContext';
import i18n from '../../i18n';
import { dispatchMessage } from '../../utils/dispatchMessage';
import source from '../../utils/dispatchMessage.ts?raw';

const fire = (detail: Record<string, unknown>) =>
  act(() => {
    window.dispatchEvent(new CustomEvent('background-dispatch', { detail }));
  });

const ENGLISH = 'File already on pesduke – no upload needed';

describe('dispatch toast – every step speaks the reader\'s language', () => {
  const codes = [...source.matchAll(/case '(\w+)':/g)].map((m) => m[1]);

  it('has a Ukrainian text for every code', () => {
    const say = i18n.getFixedT('uk');
    expect(codes.length).toBeGreaterThan(10);
    for (const code of codes) {
      expect(dispatchMessage(code, 'English', say), code).toMatch(/[а-яіїєґ]/i);
    }
  });

  it('shows the server\'s sentence for a failure and for a code it does not know', () => {
    const say = i18n.getFixedT('uk');
    expect(dispatchMessage(null, 'Немає карти', say)).toBe('Немає карти');
    expect(dispatchMessage('from_a_newer_server', 'New step', say)).toBe('New step');
  });
});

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
