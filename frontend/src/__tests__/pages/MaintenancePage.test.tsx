/**
 * Tests for the MaintenancePage component.
 */

import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { MaintenancePage } from '../../pages/MaintenancePage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const mockPrinters = [
  {
    id: 1,
    name: 'X1 Carbon',
    model: 'X1C',
    serial_number: '00M09A350100001',
  },
];

const mockMaintenanceTypes = [
  {
    id: 1,
    name: 'Clean Nozzle',
    description: 'Clean the printer nozzle',
    default_interval_hours: 50,
    applies_to_models: ['X1C', 'P1S'],
  },
  {
    id: 2,
    name: 'Lubricate Rods',
    description: 'Lubricate linear rods',
    default_interval_hours: 200,
    applies_to_models: ['X1C', 'P1S'],
  },
];

const mockMaintenanceTasks = [
  {
    id: 1,
    printer_id: 1,
    maintenance_type_id: 1,
    maintenance_type_name: 'Clean Nozzle',
    interval_hours: 50,
    last_completed_at: '2024-01-01T00:00:00Z',
    next_due_at: '2024-01-03T00:00:00Z',
    hours_until_due: 10,
    is_due: false,
    notes: null,
  },
  {
    id: 2,
    printer_id: 1,
    maintenance_type_id: 2,
    maintenance_type_name: 'Lubricate Rods',
    interval_hours: 200,
    last_completed_at: '2023-12-01T00:00:00Z',
    next_due_at: '2023-12-15T00:00:00Z',
    hours_until_due: -100,
    is_due: true,
    notes: 'Use PTFE lubricant',
  },
];

describe('MaintenancePage', () => {
  beforeEach(() => {
    server.use(
      http.get('/api/v1/printers/', () => {
        return HttpResponse.json(mockPrinters);
      }),
      http.get('/api/v1/maintenance/types', () => {
        return HttpResponse.json(mockMaintenanceTypes);
      }),
      http.get('/api/v1/maintenance/', () => {
        return HttpResponse.json(mockMaintenanceTasks);
      }),
      http.get('/api/v1/maintenance/overview', () => {
        // Overview is an array of printer summaries
        return HttpResponse.json([
          {
            printer_id: 1,
            printer_name: 'X1 Carbon',
            due_count: 1,
            warning_count: 0,
            total_print_hours: 100,
            maintenance_items: [
              {
                id: 1,
                maintenance_type_id: 1,
                maintenance_type_name: 'Clean Nozzle',
                interval_hours: 50,
                hours_since_last: 45,
                hours_until_due: 5,
                is_due: false,
                is_warning: false,
              },
              {
                id: 2,
                maintenance_type_id: 2,
                maintenance_type_name: 'Lubricate Rods',
                interval_hours: 200,
                hours_since_last: 250,
                hours_until_due: -50,
                is_due: true,
                is_warning: false,
              },
            ],
          },
        ]);
      }),
      http.post('/api/v1/maintenance/', async ({ request }) => {
        const body = await request.json() as { name: string };
        return HttpResponse.json({ id: 3, ...body });
      }),
      http.post('/api/v1/maintenance/:id/complete', () => {
        return HttpResponse.json({ success: true });
      })
    );
  });

  describe('rendering', () => {
    it('renders the page title', async () => {
      render(<MaintenancePage />);

      await waitFor(() => {
        expect(screen.getByText('Maintenance')).toBeInTheDocument();
      });
    });

    it('renders maintenance page content', async () => {
      render(<MaintenancePage />);

      await waitFor(() => {
        // Page should render with printer tabs or tasks
        expect(screen.getByText('Maintenance')).toBeInTheDocument();
      });
    });
  });

  describe('printer tabs', () => {
    it('shows printer tabs when printers exist', async () => {
      render(<MaintenancePage />);

      await waitFor(() => {
        // Should show printer name in tabs
        expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
      });
    });
  });
});

/**
 * The printer's own maintenance reminders (HMS 0501_0400_0003): a chip on the task they concern,
 * the list on the expanded printer card, and «Record the maintenance», which opens a prefilled
 * downtime record and goes to it.
 */
describe('MaintenancePage – the printer asks', () => {
  const carbon = { code: '0501040000030001', text: 'Carbon rods need cleaning now.', task_ids: [11] };
  const laser = { code: '0501040000030010', text: 'Laser module needs maintenance.', task_ids: [] };
  const task = (id: number, typeId: number, name: string, asks: typeof carbon[]) => ({
    id, printer_id: 1, printer_name: 'Alpha', printer_model: 'X1C', maintenance_type_id: typeId,
    maintenance_type_name: name, maintenance_type_code: null, maintenance_type_icon: null,
    maintenance_type_wiki_url: null, enabled: true, interval_hours: 100, interval_type: 'hours',
    current_hours: 50, hours_since_maintenance: 10, hours_until_due: 90, days_since_maintenance: null,
    days_until_due: null, is_due: false, is_warning: false, last_performed_at: null, printer_asks: asks,
  });
  let created: Record<string, unknown>[];

  function asReader(permissions: string[]) {
    server.use(
      http.get('*/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: true, requires_setup: false })),
      http.get('/api/v1/auth/me', () =>
        HttpResponse.json({
          id: 3, username: 'tech', role: 'user', is_active: true, is_admin: false,
          groups: [{ id: 3, name: 'Techs' }], permissions, created_at: '2024-01-01T00:00:00Z',
        }),
      ),
    );
  }

  beforeEach(() => {
    created = [];
    server.use(
      http.get('/api/v1/settings/ui-preferences', () =>
        HttpResponse.json({ date_format: 'system', time_format: 'system', extended_maintenance_enabled: true })),
      http.get('/api/v1/maintenance/overview', () =>
        HttpResponse.json([
          {
            printer_id: 1, printer_name: 'Alpha', printer_model: 'X1C', printer_location: null,
            total_print_hours: 50, due_count: 0, warning_count: 0,
            maintenance_items: [task(11, 1, 'Clean Carbon Rods', [carbon]), task(12, 2, 'Clean Nozzle', [])],
            printer_reminders: [carbon, laser],
          },
        ])),
      http.get('/api/v1/downtime/causes', () =>
        HttpResponse.json([
          { id: 4, cause_code: 'nozzle_clog', name: 'Nozzle clog', category: 'hotend', planned: false, sort_order: 0, is_archived: false },
          { id: 9, cause_code: 'planned_maintenance', name: 'Planned maintenance', category: 'planned', planned: true, sort_order: 0, is_archived: false },
        ])),
      http.post('/api/v1/downtime/records', async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        created.push(body);
        return HttpResponse.json({ id: 77 }, { status: 201 });
      }),
      http.get('/api/v1/spare-parts/installations', () => HttpResponse.json([])),
      http.get('/api/v1/spare-parts/last-repairs', () => HttpResponse.json({ items: [] })),
    );
  });
  afterEach(() => window.history.pushState({}, '', '/'));

  async function expand() {
    render(<MaintenancePage />);
    await userEvent.click(await screen.findByRole('button', { name: 'Expand' }));
  }

  it('shows the chip on the task the reminder concerns and not on the others', async () => {
    await expand();
    const chips = await screen.findAllByText('The printer asks');
    expect(chips).toHaveLength(1);
    expect(screen.getByTestId('printer-asks-11')).toHaveAttribute('data-hint', 'Carbon rods need cleaning now.');
    expect(screen.queryByTestId('printer-asks-12')).not.toBeInTheDocument();
  });

  it('lists every reminder on the card, a reminder of no task too', async () => {
    await expand();
    const block = await screen.findByTestId('printer-reminders-1');
    expect(within(block).getByText('The printer asks for maintenance')).toBeInTheDocument();
    expect(within(block).getByTestId('printer-reminder-0501040000030001')).toHaveTextContent('Tasks: Clean Carbon Rods');
    const orphan = within(block).getByTestId('printer-reminder-0501040000030010');
    expect(orphan).toHaveTextContent('Laser module needs maintenance.');
    expect(orphan).toHaveTextContent('No task of this printer is about it');
  });

  it('records the maintenance from a reminder and goes to the record', async () => {
    await expand();
    const row = await screen.findByTestId('printer-reminder-0501040000030001');
    await userEvent.click(within(row).getByRole('button', { name: 'Record the maintenance' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Alpha')).toBeInTheDocument();
    await waitFor(() => expect(within(dialog).getByLabelText('Cause')).toHaveValue('9'));
    expect(within(dialog).getByLabelText('Description')).toHaveValue('Carbon rods need cleaning now.');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create' }));
    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).toMatchObject({ printer_id: 1, cause_id: 9, reminder_code: '0501040000030001' });
    await waitFor(() => expect(window.location.pathname).toBe('/maintenance/downtime/77'));
  });

  it('a reminder for a printer with an open record joins that record and goes to it', async () => {
    server.use(
      http.post('/api/v1/downtime/records', () =>
        HttpResponse.json(
          { detail: { error: 'record_already_open', message: 'This printer already has an open downtime record', record_id: 55 } },
          { status: 409 },
        )),
    );
    await expand();
    const row = await screen.findByTestId('printer-reminder-0501040000030001');
    await userEvent.click(within(row).getByRole('button', { name: 'Record the maintenance' }));
    const dialog = await screen.findByRole('dialog');
    await waitFor(() => expect(within(dialog).getByLabelText('Cause')).toHaveValue('9'));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create' }));
    expect(await screen.findByText("The reminder was added to the printer's open record")).toBeInTheDocument();
    await waitFor(() => expect(window.location.pathname).toBe('/maintenance/downtime/55'));
  });

  it('asks for no causes when the printer reports no reminder', async () => {
    let causes = 0;
    let repairs = 0;
    server.use(
      http.get('/api/v1/maintenance/overview', () =>
        HttpResponse.json([
          {
            printer_id: 1, printer_name: 'Alpha', printer_model: 'X1C', printer_location: null,
            total_print_hours: 50, due_count: 0, warning_count: 0,
            maintenance_items: [task(11, 1, 'Clean Carbon Rods', []), task(12, 2, 'Clean Nozzle', [])],
            printer_reminders: [],
          },
        ])),
      http.get('/api/v1/downtime/causes', () => {
        causes += 1;
        return HttpResponse.json([]);
      }),
      http.get('/api/v1/spare-parts/last-repairs', () => {
        repairs += 1;
        return HttpResponse.json({ items: [] });
      }),
    );
    await expand();
    await waitFor(() => expect(repairs).toBeGreaterThan(0));
    expect(screen.queryByTestId('printer-reminders-1')).not.toBeInTheDocument();
    expect(causes).toBe(0);
  });

  it('offers no record button without the right to update maintenance', async () => {
    asReader(['maintenance:read', 'spare_parts:read']);
    await expand();
    const block = await screen.findByTestId('printer-reminders-1');
    expect(within(block).queryByRole('button', { name: 'Record the maintenance' })).not.toBeInTheDocument();
  });
});
