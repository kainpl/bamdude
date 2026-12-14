/**
 * The external inputs' names and links (upstream #3874): saved by the input's stored index,
 * only what changed, and a link a browser would not open as written is refused before it is sent.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { ExternalInputSettingsModal } from '../../components/ExternalInputSettingsModal';

const inputs = [
  { trayId: 254, defaultLabel: 'Ext-L' },
  { trayId: 255, defaultLabel: 'Ext-R' },
];

function capturePuts() {
  const puts: { path: string; body: unknown }[] = [];
  server.use(
    http.put('/api/v1/printers/:id/external-inputs/:index', async ({ request }) => {
      const body = await request.json();
      puts.push({ path: new URL(request.url).pathname, body });
      return HttpResponse.json(body);
    }),
  );
  return puts;
}

describe('ExternalInputSettingsModal', () => {
  it('saves only the changed input, under its stored index', async () => {
    const puts = capturePuts();
    const onClose = vi.fn();
    render(
      <ExternalInputSettingsModal
        printerId={7}
        inputs={inputs}
        settings={{ 0: { name: 'Feeder', link: null } }}
        onClose={onClose}
      />,
    );

    const right = screen.getByTestId('external-input-settings-1');
    fireEvent.change(within(right).getByPlaceholderText('Ext-R'), { target: { value: ' Dryer ' } });
    fireEvent.change(within(right).getByPlaceholderText('http://feeder.local/'), { target: { value: 'http://192.168.1.40/' } });
    fireEvent.click(screen.getByTestId('external-input-settings-save'));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(puts).toEqual([
      { path: '/api/v1/printers/7/external-inputs/1', body: { name: 'Dryer', link: 'http://192.168.1.40/' } },
    ]);
  });

  it('clears an input whose name is emptied', async () => {
    const puts = capturePuts();
    render(
      <ExternalInputSettingsModal printerId={7} inputs={[inputs[0]]} settings={{ 0: { name: 'Feeder', link: null } }} onClose={vi.fn()} />,
    );

    fireEvent.change(screen.getByPlaceholderText('Ext-L'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('external-input-settings-save'));

    await waitFor(() => expect(puts).toEqual([
      { path: '/api/v1/printers/7/external-inputs/0', body: { name: null, link: null } },
    ]));
  });

  it('refuses a link a browser would not open as written, before sending it', () => {
    const puts = capturePuts();
    render(<ExternalInputSettingsModal printerId={7} inputs={[inputs[0]]} settings={undefined} onClose={vi.fn()} />);

    fireEvent.change(screen.getByPlaceholderText('http://feeder.local/'), { target: { value: 'javascript:alert(1)' } });

    expect(screen.getByText(/Enter a full http:\/\/ or https:\/\/ address/)).toBeInTheDocument();
    expect(screen.getByTestId('external-input-settings-save')).toBeDisabled();
    expect(puts).toEqual([]);
  });

  it("says so in the person's language when the server refuses a link", async () => {
    server.use(
      http.put('/api/v1/printers/:id/external-inputs/:index', () =>
        HttpResponse.json({ detail: [{ type: 'value_error', loc: ['body', 'link'], msg: 'x' }] }, { status: 422 })),
    );
    const onClose = vi.fn();
    render(<ExternalInputSettingsModal printerId={7} inputs={[inputs[0]]} settings={undefined} onClose={onClose} />);

    fireEvent.change(screen.getByPlaceholderText('Ext-L'), { target: { value: 'Dryer' } });
    fireEvent.click(screen.getByTestId('external-input-settings-save'));

    expect(await screen.findByRole('alert')).toHaveTextContent('A link was not accepted');
    expect(onClose).not.toHaveBeenCalled();
  });
});
