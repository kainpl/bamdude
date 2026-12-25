/** The queue's «To do» list (upstream #3615, G02 N15): the list, the navigation's button, the Queue page's view. */

import { beforeEach, describe, expect, it } from 'vitest';
import userEvent from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render, getByHint } from '../utils';
import { server } from '../mocks/server';
import type { QueueTodo, QueueTodoEntry, QueueTodoFilament } from '../../api/client';
import { QueueTodoList } from '../../components/QueueTodoList';
import { QueueTodoLauncher } from '../../components/QueueTodoLauncher';
import { QueueNewPage } from '../../pages/QueueNewPage';

const filament = (extra: Partial<QueueTodoFilament> = {}): QueueTodoFilament => ({
  type: 'PLA', color: '#FF0000', color_name: 'Red', no_stock: false, short: false, short_trays: [],
  required_grams: null, ...extra,
});

const entry = (kind: QueueTodoEntry['kind'], extra: Partial<QueueTodoEntry> = {}): QueueTodoEntry => ({
  kind, jobs: [{ queue: 'printer', id: 11, name: 'bracket.3mf', can_start: false }], detail: null, printers: [],
  plate_capacity: null, filaments: [], ...extra,
});

const TODO: QueueTodo = {
  count: 4,
  groups: [
    {
      printer_id: 3, printer_name: 'Bench X1C', target_model: null, target_location: null,
      entries: [
        entry('plate_clear'),
        entry('load_filament', { filaments: [filament({ no_stock: true })] }),
        entry('start_staged', { jobs: [{ queue: 'printer', id: 11, name: 'bracket.3mf', can_start: true }] }),
      ],
    },
    {
      printer_id: null, printer_name: 'X1C', target_model: 'X1C', target_location: 'Hall',
      entries: [
        entry('load_filament', {
          jobs: [{ queue: 'auto', id: 11, name: 'clip.3mf', can_start: false }],
          printers: [{ id: 3, name: 'Bench X1C' }, { id: 4, name: 'Corner X1C' }],
          filaments: [filament({ type: 'PETG', color: '#0000FF', color_name: '', short: true,
            short_trays: [{ slot: 'A2', remaining_grams: 12 }], required_grams: 40 })],
        }),
      ],
    },
  ],
};

describe('QueueTodoList', () => {
  beforeEach(() => {
    server.use(http.get('/api/v1/printers/3/waiting-print', () => HttpResponse.json({ detail: 'none' }, { status: 404 })));
  });

  it('groups by printer and names an AutoQueue job «Any <model>» with its printers', async () => {
    render(<QueueTodoList todo={TODO} />);
    expect(screen.getByRole('heading', { name: 'Bench X1C' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Any X1C in Hall' })).toBeInTheDocument();
    expect(screen.getByText('Confirm the plate is clear')).toBeInTheDocument();
    // A colour named, and a filament no spool in the inventory has left.
    expect(getByHint('Red')).toHaveStyle({ backgroundColor: '#FF0000' });
    expect(screen.getByTestId('todo-no-stock')).toHaveTextContent('none left in inventory');
    // Loaded but too little on every printer that could take it: a spool to replace, on one of them.
    const auto = screen.getByRole('heading', { name: 'Any X1C in Hall' }).closest('section')!;
    expect(within(auto).getByText(/Replace spool on/)).toBeInTheDocument();
    expect(within(auto).getByRole('link', { name: 'Corner X1C' })).toHaveAttribute('href', '/#printer-4');
    expect(within(auto).getByTestId('todo-short')).toHaveTextContent('Not enough PETG: A2 has 12g, the job needs 40g');
  });

  it('shows a print paused for filament with the printer’s message, the reel and the print', () => {
    render(<QueueTodoList todo={{ count: 1, groups: [{ ...TODO.groups[0], entries: [entry('filament_runout', {
      detail: 'AMS A Slot 3 filament has run out.', filaments: [filament()],
    })] }] }} />);
    expect(screen.getByText('Print paused – filament needed')).toBeInTheDocument();
    expect(screen.getByText('AMS A Slot 3 filament has run out.')).toBeInTheDocument();
    expect(getByHint('Red')).toBeInTheDocument();
    expect(getByHint('bracket.3mf')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open printer' })).toHaveAttribute('href', '/#printer-3');
  });

  it('says which slot to feed a filament from by hand (AMS 3P, upstream 1.4.1)', () => {
    render(<QueueTodoList todo={{ count: 1, groups: [{ ...TODO.groups[0], entries: [entry('load_filament', {
      filaments: [filament({ slots: 'A2' }), filament({ type: 'PETG' })],
    })] }] }} />);
    expect(screen.getByText(/PLA Red – feed it by hand from A2/)).toBeInTheDocument();
    // One with no tray at all is loaded the usual way.
    expect(screen.queryByText(/PETG – feed it by hand/)).toBeNull();
  });

  it('shows a paused print it cannot name with no job line', () => {
    render(<QueueTodoList todo={{ count: 1, groups: [{ ...TODO.groups[0], entries: [entry('filament_runout', { jobs: [] })] }] }} />);
    expect(screen.getByText('Print paused – filament needed')).toBeInTheDocument();
    expect(screen.queryByText('bracket.3mf')).not.toBeInTheDocument();
    expect(document.querySelector('[data-hint=""]')).toBeNull();
  });

  it('starts a staged printer row by its own call, and an AutoQueue job by «Assign now»', async () => {
    const user = userEvent.setup();
    const started: string[] = [];
    server.use(
      http.post('/api/v1/queue/11/start', () => {
        started.push('printer');
        return HttpResponse.json({ id: 11 });
      }),
      http.post('/api/v1/auto-queue/12/assign-now', () => {
        started.push('auto');
        return HttpResponse.json({ id: 12, status: 'assigned' });
      }),
    );
    const todo: QueueTodo = {
      count: 2,
      groups: [
        { ...TODO.groups[0], entries: [TODO.groups[0].entries[2]] },
        {
          ...TODO.groups[1],
          entries: [entry('start_staged', { jobs: [{ queue: 'auto', id: 12, name: 'clip.3mf', can_start: true }] })],
        },
      ],
    };
    render(<QueueTodoList todo={todo} />);

    const [printerStart, autoStart] = screen.getAllByTestId('todo-start');
    await user.click(printerStart);
    await user.click(autoStart);

    await waitFor(() => expect(started).toEqual(['printer', 'auto']));
  });

  it('offers no start to a reader who may not start the job, and says why', () => {
    const todo: QueueTodo = {
      count: 1,
      groups: [{ ...TODO.groups[0], entries: [entry('start_staged')] }],
    };
    render(<QueueTodoList todo={todo} />);
    const start = screen.getByTestId('todo-start');
    expect(start).toBeDisabled();
    expect(start).toHaveAttribute('data-hint', 'You are not allowed to start this job');
  });

  it('confirms the plate with the queue’s own answer', async () => {
    const user = userEvent.setup();
    let cleared = 0;
    server.use(http.post('/api/v1/printers/3/clear-plate', () => {
      cleared += 1;
      return HttpResponse.json({ success: true, message: 'ok' });
    }));
    render(<QueueTodoList todo={{ count: 1, groups: [{ ...TODO.groups[0], entries: [entry('plate_clear')] }] }} />);

    await user.click(screen.getByTestId('todo-plate-clear'));

    await waitFor(() => expect(cleared).toBe(1));
  });

  it('asks before an empty plate changer is counted full again', async () => {
    const user = userEvent.setup();
    let refilled = 0;
    server.use(http.post('/api/v1/printers/3/refill-plates', () => {
      refilled += 1;
      return HttpResponse.json({ id: 3, plate_capacity: 6 });
    }));
    render(<QueueTodoList todo={{
      count: 1,
      groups: [{ ...TODO.groups[0], entries: [entry('plate_changer_empty', { plate_capacity: 6 })] }],
    }} />);

    await user.click(screen.getByTestId('todo-refill'));
    expect(refilled).toBe(0);
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Refilled / Emptied' }));

    await waitFor(() => expect(refilled).toBe(1));
  });

  it('Esc in the refill question closes the question, not the panel (upstream #3968)', async () => {
    const user = userEvent.setup();
    server.use(http.get('/api/v1/queue/todo', () => HttpResponse.json({
      count: 1, groups: [{ ...TODO.groups[0], entries: [entry('plate_changer_empty', { plate_capacity: 6 })] }],
    })));
    render(<QueueTodoLauncher />);
    await user.click(await screen.findByTestId('queue-todo-launcher'));
    await user.click(await screen.findByTestId('todo-refill'));
    expect(screen.getAllByRole('dialog')).toHaveLength(2);

    await user.keyboard('{Escape}');

    await waitFor(() => expect(screen.getAllByRole('dialog')).toHaveLength(1));
    expect(screen.getByTestId('todo-refill')).toBeInTheDocument();
  });

  it.each([
    ['a refused refill', 'plate_changer_empty', '/api/v1/printers/3/refill-plates'],
    ['a refused plate answer', 'plate_clear', '/api/v1/printers/3/clear-plate'],
  ] as const)('%s reads the list again (upstream #3968)', async (_name, kind, url) => {
    const user = userEvent.setup();
    let reads = 0;
    server.use(
      http.get('/api/v1/queue/todo', () => {
        reads += 1;
        return HttpResponse.json({ count: 1, groups: [{ ...TODO.groups[0], entries: [entry(kind, { plate_capacity: 6 })] }] });
      }),
      http.post(url, () => HttpResponse.json({ detail: 'This printer counts no plates' }, { status: 409 })),
    );
    render(<QueueTodoLauncher />);
    await user.click(await screen.findByTestId('queue-todo-launcher'));
    const before = reads;
    if (kind === 'plate_clear') {
      await user.click(await screen.findByTestId('todo-plate-clear'));
    } else {
      await user.click(await screen.findByTestId('todo-refill'));
      const question = screen.getAllByRole('dialog').at(-1)!;
      await user.click(within(question).getByRole('button', { name: 'Refilled / Emptied' }));
    }
    await waitFor(() => expect(reads).toBeGreaterThan(before));
  });

  it('asks for the SD card and links the printer', () => {
    render(<QueueTodoList todo={{
      count: 2,
      groups: [{ ...TODO.groups[0], entries: [entry('no_card_no_internal'), entry('card_unusable')] }],
    }} />);

    expect(screen.getByTestId('todo-entry-no_card_no_internal')).toHaveTextContent('Insert an SD card');
    expect(screen.getByTestId('todo-entry-card_unusable')).toHaveTextContent('Reformat or replace the SD card');
    expect(screen.getAllByRole('link', { name: 'Open printer' })).toHaveLength(2);
  });

  it('shows a kind it does not know yet as a plain entry', () => {
    render(<QueueTodoList todo={{
      count: 1,
      groups: [{ ...TODO.groups[0], entries: [entry('something_new' as QueueTodoEntry['kind'])] }],
    }} />);

    expect(screen.getByTestId('todo-entry-something_new')).toHaveTextContent('To do');
  });

  it('draws nothing for an empty list', () => {
    const { container } = render(<QueueTodoList todo={{ count: 0, groups: [] }} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('QueueTodoLauncher', () => {
  it('is absent while there is nothing to do', async () => {
    render(<QueueTodoLauncher />);
    // The default handler answers an empty list.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByTestId('queue-todo-launcher')).not.toBeInTheDocument();
  });

  it('counts what is to do and opens the list in a panel', async () => {
    const user = userEvent.setup();
    server.use(http.get('/api/v1/queue/todo', () => HttpResponse.json(TODO)));
    render(<QueueTodoLauncher />);

    const button = await screen.findByTestId('queue-todo-launcher');
    expect(screen.getByTestId('queue-todo-badge')).toHaveTextContent('4');
    expect(button).toHaveAccessibleName('To do: 4');
    await user.click(button);

    const panel = await screen.findByRole('dialog');
    expect(within(panel).getByTestId('queue-todo-list')).toBeInTheDocument();
  });
});

describe('the Queue page’s «To do» view', () => {
  beforeEach(() => {
    localStorage.removeItem('queueNewPrefs');
    server.use(
      http.get('/api/v1/queues/', () => HttpResponse.json([])),
      http.get('/api/v1/queue/', () => HttpResponse.json([])),
      http.get('/api/v1/auto-queue/', () => HttpResponse.json([])),
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 0, groups: [] })),
    );
  });

  it('is opened by a link and says when nothing is waiting', async () => {
    window.history.replaceState(null, '', '/queue?view=todo');
    render(<QueueNewPage />);
    expect(await screen.findByTestId('queue-todo-empty')).toHaveTextContent('Nothing to do');
  });

  it('lists what is to do, and is never kept as the page’s view', async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, '', '/queue');
    server.use(http.get('/api/v1/queue/todo', () => HttpResponse.json(TODO)));
    render(<QueueNewPage />);

    await user.click(await screen.findByRole('button', { name: 'Timeline' }));
    // The view's button counts what it lists, as the navigation's «To do» does.
    const todoButton = await screen.findByRole('button', { name: `To do: ${TODO.count}` });
    expect(screen.getByTestId('view-badge-todo')).toHaveTextContent(String(TODO.count));
    await user.click(todoButton);

    expect(await screen.findByTestId('queue-todo-list')).toBeInTheDocument();
    expect(window.location.search).toContain('view=todo');
    // The view kept for the next visit is the last one that is not «To do».
    const kept = JSON.parse(localStorage.getItem('queueNewPrefs') ?? '{}') as { view?: string };
    expect(kept.view).toBe('timeline');
  });

  it('says a failed read failed, never «Nothing to do» (review r1 m3)', async () => {
    window.history.replaceState(null, '', '/queue?view=todo');
    server.use(http.get('/api/v1/queue/todo', () => HttpResponse.json({ detail: 'boom' }, { status: 500 })));
    render(<QueueNewPage />);
    expect(await screen.findByTestId('queue-todo-failed')).toBeInTheDocument();
    expect(screen.queryByTestId('queue-todo-empty')).toBeNull();
  });

  it('«Open queue» of an AutoQueue job goes to the list at the AutoQueue (review r1 m3)', async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, '', '/queue?view=todo');
    server.use(http.get('/api/v1/queue/todo', () => HttpResponse.json(TODO)));
    render(<QueueNewPage />);

    const autoGroup = (await screen.findByRole('heading', { name: 'Any X1C in Hall' })).closest('section')!;
    await user.click(within(autoGroup).getByRole('button', { name: 'Open queue' }));

    await waitFor(() => expect(screen.queryByTestId('queue-todo-list')).toBeNull());
    expect(window.location.search).toContain('view=list');
    expect(window.location.hash).toBe('#auto-queue');
  });

  it('follows the monitor’s one printer, as the other views do (review r1 m3)', async () => {
    window.history.replaceState(null, '', '/queue?view=todo&monitorPrinter=3');
    server.use(http.get('/api/v1/queue/todo', () => HttpResponse.json(TODO)));
    render(<QueueNewPage />);

    expect(await screen.findByRole('heading', { name: 'Bench X1C' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Any X1C in Hall' })).toBeNull();
  });
});
