/**
 * The downtime causes editor: a cause names the printer models it is offered
 * for (every model, or some) and may be offered only for printers with Swap
 * Mode on.
 */
import { beforeEach, describe, expect, it } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { CausesEditor } from '../../../components/downtime/CausesEditor';

const cause = (id: number, name: string, overrides: Record<string, unknown> = {}) => ({
  id,
  cause_code: null,
  name,
  category: 'bed',
  planned: false,
  sort_order: id * 10,
  is_archived: false,
  printer_models: ['*'],
  swap_mode_only: false,
  ...overrides,
});

let created: unknown[];
let patched: Array<{ id: string; body: unknown }>;

beforeEach(() => {
  created = [];
  patched = [];
  server.use(
    http.get('/api/v1/downtime/causes', () =>
      HttpResponse.json([
        cause(1, 'Bed adhesion'),
        cause(2, 'Swap Mode failure', { cause_code: 'swap_failure', swap_mode_only: true }),
        cause(3, 'Lidar dirty', { printer_models: ['X1C'] }),
      ]),
    ),
    http.get('/api/v1/macros/meta', () =>
      HttpResponse.json({
        events: {},
        swap_events: [],
        printer_models: { '*': 'All', P1S: 'P1S', X1C: 'X1 Carbon' },
        swap_profiles: [],
        mqtt_actions: [],
      }),
    ),
    http.post('/api/v1/downtime/causes', async ({ request }) => {
      const body = await request.json();
      created.push(body);
      return HttpResponse.json(cause(9, 'New', body as Record<string, unknown>));
    }),
    http.patch('/api/v1/downtime/causes/:id', async ({ params, request }) => {
      patched.push({ id: String(params.id), body: await request.json() });
      return HttpResponse.json(cause(Number(params.id), 'Patched'));
    }),
  );
});

describe('CausesEditor – printer models and Swap Mode', () => {
  it('shows each cause with the models it is offered for', async () => {
    render(<CausesEditor />);

    // A model shows as a chip with its remove button.
    const lidar = await screen.findByTestId('downtime-cause-3');
    expect(await within(lidar).findByRole('button', { name: 'Remove X1 Carbon' })).toBeInTheDocument();
    expect(within(screen.getByTestId('downtime-cause-1')).getByRole('button', { name: 'Remove All models' })).toBeInTheDocument();
    expect(within(screen.getByTestId('downtime-cause-2')).getByRole('checkbox', { name: 'Swap Mode only' })).toBeChecked();
  });

  it('adds a cause for some models, offered only with Swap Mode', async () => {
    const user = userEvent.setup();
    render(<CausesEditor />);

    await user.type(await screen.findByLabelText('New cause'), 'Plate swap jammed');
    // Picking a model takes the place of «All models».
    await screen.findAllByRole('option', { name: 'P1S' });
    await user.selectOptions(screen.getByLabelText('Printer models'), 'P1S');
    const form = screen.getByLabelText('New cause').closest('form') as HTMLElement;
    await user.click(within(form).getByRole('checkbox', { name: 'Swap Mode only' }));
    await user.click(within(form).getByRole('button', { name: 'Add cause' }));

    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).toMatchObject({ name: 'Plate swap jammed', printer_models: ['P1S'], swap_mode_only: true });
  });

  it('changes a cause’s models and its Swap Mode mark', async () => {
    const user = userEvent.setup();
    render(<CausesEditor />);

    const lidar = await screen.findByTestId('downtime-cause-3');
    await user.selectOptions(within(lidar).getByLabelText('Printer models for «Lidar dirty»'), 'P1S');
    await waitFor(() => expect(patched).toHaveLength(1));
    expect(patched[0]).toEqual({ id: '3', body: { printer_models: ['X1C', 'P1S'] } });

    // Removing the last model leaves the cause for every model, never for none.
    const remove = within(screen.getByTestId('downtime-cause-3')).getByRole('button', { name: 'Remove X1 Carbon' });
    await waitFor(() => expect(remove).toBeEnabled());
    await user.click(remove);
    await waitFor(() => expect(patched).toHaveLength(2));
    expect(patched[1]).toEqual({ id: '3', body: { printer_models: ['*'] } });

    const swap = within(screen.getByTestId('downtime-cause-1')).getByRole('checkbox', { name: 'Swap Mode only' });
    await waitFor(() => expect(swap).toBeEnabled());
    await user.click(swap);
    await waitFor(() => expect(patched).toHaveLength(3));
    expect(patched[2]).toEqual({ id: '1', body: { swap_mode_only: true } });
  });
});
