/**
 * The monitor follows the farm's language (settings.language, named by the
 * snapshot) unless the window picked its own, or the browser's person chose an
 * interface language of their own; picking the language it follows goes back
 * to following it. The old v1 settings saved their default 'uk' with every
 * save, so that `lang` is nobody's choice and is dropped.
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import userEvent from '@testing-library/user-event';
import { screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import i18n from '../../../i18n';
import MonitorApp from '../../../features/monitor/MonitorApp';
import { monitorSnapshot } from '../../../features/monitor/fixtures';

function farm(language: string) {
  server.use(http.get('/api/v1/monitor/snapshot', ({ request }) => {
    const view = new URL(request.url).searchParams.get('view') ?? 'printers';
    const snapshot = { ...monitorSnapshot([]), view, language };
    snapshot.capabilities = { ...snapshot.capabilities, forecast: false };
    return HttpResponse.json(snapshot);
  }));
}

describe('monitor language', () => {
  beforeEach(() => { window.history.replaceState(null, '', '/monitor'); localStorage.clear(); });
  afterEach(async () => { await i18n.changeLanguage('en'); });

  it('follows the farm, not the language v1 saved by default', async () => {
    localStorage.setItem('bamdude-monitor-v1', JSON.stringify({ view: 'queues', lang: 'uk' }));
    farm('en');
    render(<MonitorApp />);
    expect(await screen.findByRole('button', { name: 'Printers' })).toBeInTheDocument();
    expect(screen.getByText('EN')).toBeInTheDocument();
    expect(new URL(window.location.href).searchParams.get('view')).toBe('queues');
    expect(new URL(window.location.href).searchParams.has('lang')).toBe(false);
    expect(localStorage.getItem('bamdude-monitor-v1')).toBeNull();
    expect(JSON.parse(localStorage.getItem('bamdude-monitor-v2')!)).not.toHaveProperty('lang');
  });

  it('keeps a window’s own choice and returns to the farm’s language when it is picked', async () => {
    const user = userEvent.setup();
    farm('uk');
    render(<MonitorApp />);
    expect(await screen.findByRole('button', { name: 'Принтери' })).toBeInTheDocument();
    await user.click(screen.getByText('UK'));
    expect(await screen.findByRole('button', { name: 'Printers' })).toBeInTheDocument();
    expect(new URL(window.location.href).searchParams.get('lang')).toBe('en');
    expect(JSON.parse(localStorage.getItem('bamdude-monitor-v2')!).lang).toBe('en');
    await user.click(screen.getByText('EN'));
    expect(await screen.findByRole('button', { name: 'Принтери' })).toBeInTheDocument();
    expect(new URL(window.location.href).searchParams.has('lang')).toBe(false);
  });

  it('follows the interface language this browser’s person chose before the farm’s', async () => {
    const user = userEvent.setup();
    localStorage.setItem('bamdude_interface_language', 'en');
    farm('uk');
    render(<MonitorApp />);
    expect(await screen.findByRole('button', { name: 'Printers' })).toBeInTheDocument();
    expect(screen.getByText('EN')).toBeInTheDocument();
    await user.click(screen.getByText('EN'));
    expect(await screen.findByRole('button', { name: 'Принтери' })).toBeInTheDocument();
    expect(new URL(window.location.href).searchParams.get('lang')).toBe('uk');
    await user.click(screen.getByText('UK'));
    expect(await screen.findByRole('button', { name: 'Printers' })).toBeInTheDocument();
    expect(new URL(window.location.href).searchParams.has('lang')).toBe(false);
  });
});
