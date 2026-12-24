/**
 * The AMS drying popover's dryer slots, plan and running-cycle view (upstream
 * #3892): a row per dryer slot, settings prefilled from the drying plan (an
 * edit kept), the status view with Change | Stop, Restart with new settings,
 * a Stop that cancels a waiting restart, Escape, assigning a spool from a
 * row, and a spool put in a dryer slot without feeding its filament.
 */
import { describe, it, expect } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render, findByHint } from '../utils';
import { server } from '../mocks/server';
import { PrintersPage } from '../../pages/PrintersPage';

const printer = {
  id: 1, name: 'X1C', ip_address: '192.168.1.100', serial_number: '00M09A350100001', access_code: '12345678',
  model: 'X1C', enabled: true, nozzle_count: 1, nozzle_diameter: 0.4, nozzle_type: 'hardened_steel',
  location: 'Workshop', created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
};
const loaded = {
  tray_color: 'FF0000FF', tray_type: 'PLA', tray_sub_brands: 'PLA Basic', tray_id_name: 'A00-R0', tray_info_idx: 'GFA00',
  remain: 80, k: 0.02, cali_idx: null, tag_uid: null, tray_uuid: null, nozzle_temp_min: 190, nozzle_temp_max: 230,
  drying_temp: 55, drying_time: 8, state: 3, exists: true,
};
// Presence bit off: a physically empty slot.
const empty = { tray_color: '', tray_type: '', tray_sub_brands: '', remain: -1, state: 9, exists: false };

function unit(over: Record<string, unknown> = {}) {
  return {
    id: 0, humidity: 30, temp: 33, is_ams_ht: false, serial_number: 'AMS00', sw_ver: '1', module_type: 'n3f',
    dry_time: 0, dry_status: 0, dry_sf_reason: [], dry_filament: null, dry_target_temp: null,
    tray: [{ id: 0, ...loaded }, { id: 1, ...loaded }, { id: 2, ...loaded }, { id: 3, ...empty }],
    ...over,
  };
}

const planTray = (slot: number, over: Record<string, unknown> = {}) => ({
  slot, material: 'PLA', filament_id: 'GFA00', name: 'Bambu PLA Basic', filament: 'PLA', source: 'studio',
  temp: 60, hours: 8, fully_dryable: true, heat_distortion_temp: 57, opted_out: false,
  limiting: slot === 0, longest: slot === 0, assigned_not_loaded: false, bypass: false, ...over,
});
// Studio wants 60 °C; a spool's filament end in the inlet holds the dryer to 55.
const PLAN = {
  printer_id: 1, ams_id: 0, dryer: 'n3f', printing: false, dryer_slots: null,
  temp: 60, hours: 8, filament: 'PLA', inlet_safe_temp: 55,
  pull_out_slots: [1], limiting_slots: [0], longest_slots: [0],
  trays: [
    planTray(0), planTray(1), planTray(2),
    planTray(3, { material: null, filament_id: null, name: null, filament: null, source: null, temp: null, hours: null, fully_dryable: null, heat_distortion_temp: null, limiting: false, longest: false }),
  ],
};

interface Mount {
  ams?: Record<string, unknown>;
  plan?: unknown;
  /** Hold the plan's answer until this resolves. */
  planGate?: Promise<void>;
  assignments?: unknown[];
  /** What the AMS reports after each stop, in turn (the last repeats); idle by default. */
  stopStates?: Record<string, unknown>[];
  /** What the plan answers once the spool is unassigned. */
  planAfterUnassign?: unknown;
  /** Refuse the unassign with this sentence. */
  unassignRefused?: string;
}

function mount({ ams = {}, plan, planGate, assignments = [], stopStates = [{ dry_time: 0, dry_status: 0 }], planAfterUnassign, unassignRefused }: Mount = {}) {
  const posted: string[] = [];
  const statusOf = (over: Record<string, unknown>) => ({
    connected: true, state: 'IDLE', progress: 0, layer_num: 0, total_layers: 0,
    temperatures: { nozzle: 25, bed: 25, chamber: 25 }, remaining_time: 0, filename: null, wifi_signal: -29,
    speed_level: 2, vt_tray: [], supports_drying: true, ams_extruder_map: {}, fila_switch: null,
    ams_switch_inlet: {}, extruder_slots: {}, ams: [unit(over)],
  });
  let current = statusOf(ams);
  let held = assignments;
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([printer])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(current)),
    http.get('/api/v1/printers/status/batch', ({ request }) =>
      HttpResponse.json(Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map((id) => [id, current])))),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
    http.get('/api/v1/spoolman/status', () => HttpResponse.json({ enabled: false, connected: false })),
    http.get('/api/v1/inventory/assignments', () => HttpResponse.json(held)),
    http.delete('/api/v1/inventory/assignments/:printer/:ams/:tray', ({ params }) => {
      posted.push(`unassign ${params.printer} ${params.ams} ${params.tray}`);
      if (unassignRefused) return HttpResponse.json({ detail: unassignRefused }, { status: 409 });
      held = [];
      return HttpResponse.json({ status: 'deleted' });
    }),
    http.get('/api/v1/scheduled-dryings', () => HttpResponse.json([])),
    http.get('/api/v1/drying-schedules', () => HttpResponse.json({ server_timezone: 'UTC', schedules: [] })),
    ...(plan
      ? [http.get('/api/v1/printers/1/ams/0/drying-plan', async () => {
          if (planGate) await planGate;
          return HttpResponse.json(held.length === 0 && planAfterUnassign ? planAfterUnassign : plan);
        })]
      : []),
    http.post('/api/v1/printers/1/drying/start', ({ request }) => {
      const query = new URL(request.url).searchParams;
      posted.push(`start ${query.get('temp')} ${query.get('duration')}`);
      return HttpResponse.json({ status: 'drying_started', ams_id: 0 });
    }),
    http.post('/api/v1/printers/1/drying/stop', () => {
      posted.push('stop');
      // The AMS reports the cycle over (unless the test says it is slow to).
      const after = stopStates.length > 1 ? stopStates.shift()! : stopStates[0];
      current = statusOf({ ...ams, ...after });
      return HttpResponse.json({ status: 'drying_stopped', ams_id: 0 });
    }),
  );
  render(<PrintersPage />);
  return posted;
}

const RUNNING = { dry_time: 120, dry_status: 2, dry_target_temp: 55, dry_filament: 'PLA', dry_duration_hours: 4 };

async function openStart() {
  fireEvent.click(await findByHint('Start Drying'));
  return within(await screen.findByTestId('ams-drying-popover'));
}

async function openStatus() {
  fireEvent.click(await findByHint('Drying status'));
  return within(await screen.findByTestId('ams-drying-popover'));
}

describe('PrintersPage – the drying popover', () => {
  it('shows a row per dryer slot and prefills the inlet-safe settings from the plan', async () => {
    mount({ plan: PLAN });
    const popover = await openStart();
    expect(await popover.findByTestId('drying-slot-temp-0')).toHaveTextContent('60°');
    expect(popover.getByTestId('drying-slot-3')).toHaveTextContent('Empty');
    await waitFor(() => expect(popover.getByRole('spinbutton', { name: 'Temperature' })).toHaveValue(55));
    expect(popover.getByRole('spinbutton', { name: 'Duration' })).toHaveValue(8);
    expect(popover.getByTestId('drying-header-settings')).toHaveTextContent('55°C · 8h');
    // Studio's own temperature is the opt-in, with the filament pulled out.
    const pullOut = popover.getByTestId('drying-plan-pull-out');
    fireEvent.click(within(pullOut).getByRole('button', { name: "Use 60°C, I'll pull it out" }));
    expect(popover.getByRole('spinbutton', { name: 'Temperature' })).toHaveValue(60);
  });

  it('keeps a field the user changed when the plan arrives later', async () => {
    let release: () => void = () => undefined;
    const planGate = new Promise<void>((resolve) => { release = resolve; });
    mount({ plan: PLAN, planGate });
    const popover = await openStart();
    expect(popover.getByTestId('drying-plan-loading')).toBeInTheDocument();
    expect(popover.getByTestId('drying-start-confirm')).toBeDisabled();
    fireEvent.change(popover.getByRole('spinbutton', { name: 'Temperature' }), { target: { value: '50' } });
    release();
    await popover.findByTestId('drying-slot-temp-0');
    await waitFor(() => expect(popover.getByRole('spinbutton', { name: 'Duration' })).toHaveValue(8));
    expect(popover.getByRole('spinbutton', { name: 'Temperature' })).toHaveValue(50);
  });

  it('says so when the plan cannot be fetched, and still starts from the material preset', async () => {
    const posted = mount();
    const popover = await openStart();
    expect(await popover.findByTestId('drying-plan-failed')).toBeInTheDocument();
    const start = popover.getByTestId('drying-start-confirm');
    await waitFor(() => expect(start).toBeEnabled());
    fireEvent.click(start);
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatch(/^start /);
  });

  it('a drying unit opens its running cycle; Stop takes a second click', async () => {
    const posted = mount({ ams: RUNNING });
    const popover = await openStatus();
    expect(popover.getByTestId('drying-status-view')).toBeInTheDocument();
    expect(popover.getByTestId('drying-status-left')).toHaveTextContent('2h 0m');
    // 2h left of a 4h cycle: half done.
    expect(popover.getByTestId('drying-status-progress')).toHaveAttribute('aria-valuenow', '50');
    const stop = popover.getByTestId('drying-status-stop');
    fireEvent.click(stop);
    expect(stop).toHaveTextContent('Confirm stop');
    expect(posted).toEqual([]);
    fireEvent.click(stop);
    await waitFor(() => expect(posted).toEqual(['stop']));
  });

  it('Change, then Restart stops the cycle, waits for the AMS and starts the new one', async () => {
    const posted = mount({ ams: RUNNING, plan: PLAN });
    const popover = await openStatus();
    fireEvent.click(popover.getByTestId('drying-status-change'));
    const restart = popover.getByTestId('drying-start-confirm');
    expect(restart).toHaveTextContent('Restart with these settings');
    await waitFor(() => expect(popover.getByRole('spinbutton', { name: 'Temperature' })).toHaveValue(55));
    await waitFor(() => expect(restart).toBeEnabled());
    fireEvent.click(restart);
    await waitFor(() => expect(posted).toEqual(['stop', 'start 55 8']));
  });

  it('a Stop sent while a restart waits for the AMS cancels the restart', async () => {
    // The printer is slow to take the restart's own stop; the person then stops
    // the cycle from a reopened status view.
    const posted = mount({
      ams: RUNNING,
      plan: PLAN,
      stopStates: [{ dry_time: 119, dry_status: 2 }, { dry_time: 0, dry_status: 0 }],
    });
    let popover = await openStatus();
    fireEvent.click(popover.getByTestId('drying-status-change'));
    const restart = popover.getByTestId('drying-start-confirm');
    await waitFor(() => expect(restart).toBeEnabled());
    fireEvent.click(restart);
    await waitFor(() => expect(posted).toEqual(['stop']));
    fireEvent.click(popover.getByTestId('drying-popover-close'));
    await waitFor(() => expect(screen.queryByTestId('ams-drying-popover')).toBeNull());

    popover = await openStatus();
    const stop = popover.getByTestId('drying-status-stop');
    fireEvent.click(stop);
    fireEvent.click(stop);
    await waitFor(() => expect(posted).toEqual(['stop', 'stop']));
    // The restart's next look finds the unit idle, and starts nothing.
    await new Promise((resolve) => setTimeout(resolve, 1500));
    expect(posted).toEqual(['stop', 'stop']);
  });

  it('Escape goes back from Change to the running cycle, then closes', async () => {
    mount({ ams: RUNNING });
    const popover = await openStatus();
    fireEvent.click(popover.getByTestId('drying-status-change'));
    expect(popover.getByTestId('drying-change-back')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(await popover.findByTestId('drying-status-view')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('ams-drying-popover')).toBeNull());
  });

  it('an empty dryer slot row opens the assign dialog, hiding the popover meanwhile', async () => {
    mount({ plan: PLAN });
    const popover = await openStart();
    const row = await popover.findByTestId('drying-slot-3');
    expect(row.tagName).toBe('BUTTON');
    expect(row.getAttribute('data-hint')).toMatch(/Click to assign a spool/);
    fireEvent.click(row);
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    expect(screen.queryByTestId('ams-drying-popover')).toBeNull();
  });

  it('a spool assigned to an empty dryer slot is shown as not loaded, with its last drying', async () => {
    const driedAt = new Date(Date.now() - 2 * 24 * 60 * 60 * 1000).toISOString();
    const assignments = [{
      id: 5, spool_id: 9, printer_id: 1, ams_id: 0, tray_id: 3,
      spool: {
        id: 9, material: 'PETG', brand: 'Acme', subtype: 'HF', color_name: 'Grey', rgba: '858585FF',
        label_weight: 1000, weight_used: 0, last_dried_at: driedAt, last_dried_temp: 65, last_dried_hours: 8,
      },
    }];
    const plan = { ...PLAN, trays: [...PLAN.trays.slice(0, 3), planTray(3, { material: 'PETG', name: null, temp: 65, assigned_not_loaded: true })] };
    mount({ plan, assignments });
    const popover = await openStart();
    expect(await popover.findByTestId('drying-slot-not-loaded-3')).toHaveTextContent('not loaded');
    expect(popover.getByTestId('drying-slot-3')).toHaveTextContent('PETG HF Grey');
    expect(popover.getByTestId('drying-slot-dried-3')).toHaveTextContent('2d ago');
    // An assigned spool's row offers Unassign, not the assign dialog.
    expect(popover.getByTestId('drying-slot-3').tagName).toBe('DIV');
  });

  // The wrong spool in a dryer slot is taken off where the drying is planned (upstream #3975).
  describe('Unassign', () => {
    const assignment = (tray: number) => [{
      id: 5, spool_id: 9, printer_id: 1, ams_id: 0, tray_id: tray,
      spool: {
        id: 9, material: 'PETG', brand: 'Acme', subtype: 'HF', color_name: 'Grey', rgba: '858585FF',
        label_weight: 1000, weight_used: 0,
      },
    }];
    const PETG_PLAN = {
      ...PLAN, temp: 65, inlet_safe_temp: null, hours: 9, filament: 'PETG', pull_out_slots: [], limiting_slots: [3], longest_slots: [3],
      trays: [planTray(3, { material: 'PETG', name: null, temp: 65, hours: 9, assigned_not_loaded: true })],
    };
    const NOTHING = { ...PETG_PLAN, temp: null, hours: null, filament: null, limiting_slots: [], longest_slots: [], trays: [] };
    const blank = { tray: [{ id: 0, ...empty }, { id: 1, ...empty }, { id: 2, ...empty }, { id: 3, ...empty }] };

    it('takes the spool off, keeps the popover open and drops its settings', async () => {
      const posted = mount({ ams: blank, plan: PETG_PLAN, planAfterUnassign: NOTHING, assignments: assignment(3) });
      const popover = await openStart();
      await waitFor(() => expect(popover.getByRole('spinbutton', { name: 'Temperature' })).toHaveValue(65));
      fireEvent.click(await popover.findByRole('button', { name: 'Unassign PETG HF Grey' }));
      await waitFor(() => expect(posted).toEqual(['unassign 1 0 3']));
      await waitFor(() => expect(popover.getByTestId('drying-slot-3')).toHaveTextContent('Empty'));
      expect(popover.getByTestId('drying-slot-3').tagName).toBe('BUTTON');
      // Not the PETG's 65 °C for 9 hours: what the popover opened with (PLA).
      await waitFor(() => expect(popover.getByRole('spinbutton', { name: 'Temperature' })).toHaveValue(45));
      expect(popover.getByRole('spinbutton', { name: 'Duration' })).toHaveValue(12);
      expect(screen.getByTestId('ams-drying-popover')).toHaveFocus();
    });

    it('is offered on a loaded slot without a tag, and not where a read tag decides', async () => {
      mount({ plan: PLAN, assignments: assignment(0) });
      const popover = await openStart();
      expect(await popover.findByTestId('drying-slot-unassign-0')).toBeEnabled();
      expect(popover.queryByTestId('drying-slot-unassign-1')).toBeNull();
    });

    it('is not offered for a spool with a read tag', async () => {
      mount({
        ams: { tray: [{ id: 0, ...loaded, tray_uuid: 'A1B2C3D4E5F6A1B2C3D4E5F6A1B2C3D4' }, { id: 1, ...loaded }] },
        plan: PLAN, assignments: assignment(0),
      });
      const popover = await openStart();
      expect(await popover.findByTestId('drying-slot-0')).toBeInTheDocument();
      await popover.findByTestId('drying-slot-temp-0');
      expect(popover.queryByTestId('drying-slot-unassign-0')).toBeNull();
    });

    it('is not offered over a running cycle', async () => {
      mount({ ams: RUNNING, assignments: assignment(0) });
      const popover = await openStatus();
      expect(popover.getByTestId('drying-slot-0')).toBeInTheDocument();
      expect(popover.queryByTestId('drying-slot-unassign-0')).toBeNull();
    });

    it('says why when it is refused, and the spool stays', async () => {
      mount({ plan: PLAN, assignments: assignment(0), unassignRefused: 'The slot is printing' });
      const popover = await openStart();
      fireEvent.click(await popover.findByTestId('drying-slot-unassign-0'));
      expect(await screen.findByText('The slot is printing')).toBeInTheDocument();
      await waitFor(() => expect(popover.getByTestId('drying-slot-unassign-0')).toBeEnabled());
    });
  });

  it('the card says a spool in an empty dryer slot is not loaded', async () => {
    const assignments = [{
      id: 5, spool_id: 9, printer_id: 1, ams_id: 0, tray_id: 3,
      spool: { id: 9, material: 'PETG', brand: 'Acme', subtype: null, color_name: 'Grey', rgba: '858585FF', label_weight: 1000, weight_used: 0 },
    }];
    mount({ assignments });
    await screen.findByText('AMS-A', {}, { timeout: 5000 });
    const slots = await screen.findAllByTestId('empty-slot');
    const enter = new MouseEvent('pointerover', { bubbles: true, relatedTarget: document.body });
    fireEvent(slots[0], Object.assign(enter, { pointerType: 'mouse' }));
    const card = within(await screen.findByTestId('empty-slot-hover-card'));
    expect(card.getByText(/Not loaded: the printer reports this slot empty/)).toBeInTheDocument();
  });
});
