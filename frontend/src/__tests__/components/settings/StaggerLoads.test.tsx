/** How much each printer adds to its staggered-start groups: the settings block and the rules behind it. */

import { useState } from 'react';
import { describe, it, expect, vi } from 'vitest';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { StaggerLoads } from '../../../components/settings/StaggerLoads';
import { dropUntouchedLoads, inheritedLoad, loadsUneven, parseModelLoads, setModelLoad } from '../../../components/settings/staggerLoadRules';
import type { Printer } from '../../../api/client';

let nextId = 1;
const printer = (model: string | null, over: Partial<Printer> = {}) =>
  ({ id: nextId++, name: `${model}-${nextId}`, model, stagger_load: null, tags: [], location: null, ...over }) as unknown as Printer;
const some = (count: number, model: string, over: Partial<Printer> = {}) => Array.from({ length: count }, () => printer(model, over));
const tag = (id: number, name: string) => ({ id, name, color: null });

type Draft = Partial<Parameters<typeof StaggerLoads>[0]['settings']>;

function Block({ printers, draft = {}, onChange = vi.fn() }: { printers: Printer[]; draft?: Draft; onChange?: (key: string, value: string | number) => void }) {
  const [settings, setSettings] = useState<Draft>({ stagger_concurrent: 6, ...draft });
  return (
    <StaggerLoads printers={printers} settings={settings}
      onChange={(key, value) => { onChange(key, value); setSettings((was) => ({ ...was, [key]: value })); }} />
  );
}

const open = () => userEvent.click(screen.getByRole('button', { name: /Printer loads/ }));
const row = (model: string) => screen.getByRole('row', { name: new RegExp(`^${model}`) });

describe('the stored loads', () => {
  it('reads one number per model whatever the spelling, and says what it cannot read', () => {
    expect(parseModelLoads('{"H2D": 4, "Bambu Lab A1 mini": 2}')).toEqual({ H2D: 4, A1MINI: 2 });
    expect(parseModelLoads('{"H2D": "4", "X1C": 0, "P1S": 2.5}')).toEqual({ H2D: null, X1C: null, P1S: null });
    expect(parseModelLoads('')).toEqual({});
    expect(parseModelLoads('[4]')).toBeNull();
    expect(parseModelLoads('nope')).toBeNull();
  });

  it('sets and clears one model and leaves the others as they were', () => {
    expect(setModelLoad('{}', 'H2D', 4)).toBe('{"H2D":4}');
    expect(setModelLoad('{"H2D":4,"X1C":2}', 'H2D', null)).toBe('{"X1C":2}');
    expect(setModelLoad('{"Bambu Lab H2D":4}', 'H2D', 5)).toBe('{"H2D":5}');
    expect(setModelLoad('nope', 'H2D', 4)).toBe('{"H2D":4}');
  });

  it('inherits the model’s number, else the default; an unreadable one is nothing to show', () => {
    expect(inheritedLoad('H2D', '{"H2D":4}', 2)).toBe(4);
    expect(inheritedLoad('A1', '{"H2D":4}', 2)).toBe(2);
    expect(inheritedLoad('H2D', '{"H2D":"x"}', 2)).toBeNull();
  });

  it('is not sent with a save of something else', () => {
    const stored = { stagger_default_load: 0, stagger_model_loads: '{"H2D":"four"}' };
    const sent = (now: Partial<typeof stored>) => {
      const payload = { pause_warning_minutes: 7, ...stored, ...now };
      dropUntouchedLoads(payload, stored);
      return payload;
    };
    expect(sent({})).toEqual({ pause_warning_minutes: 7 });
    expect(sent({ stagger_default_load: 2 })).toEqual({ pause_warning_minutes: 7, stagger_default_load: 2 });
    expect(sent({ stagger_model_loads: '{"H2D":4}' })).toEqual({ pause_warning_minutes: 7, stagger_model_loads: '{"H2D":4}' });
  });

  it('counts loads only once some printer weighs other than 1', () => {
    expect(loadsUneven([printer('A1')], '{"H2D":4}', 1)).toBe(false); // no H2D on the farm
    expect(loadsUneven([printer('A1'), printer('H2D')], '{"H2D":4}', 1)).toBe(true);
    expect(loadsUneven([printer('A1')], '{}', 2)).toBe(true);
    expect(loadsUneven([printer('A1', { stagger_load: 3 })], '{}', 1)).toBe(true);
  });
});

describe('StaggerLoads', () => {
  it('is closed and says the limit counts printers while everything is 1', async () => {
    render(<Block printers={[...some(8, 'P1S'), ...some(1, 'H2D')]} />);
    expect(screen.getByText('Everything is 1 – the limit counts printers')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('writes one number per model and drops it when cleared', async () => {
    const onChange = vi.fn();
    render(<Block printers={[...some(4, 'H2D'), ...some(2, 'A1 Mini')]} onChange={onChange} />);
    await open();
    expect(within(row('H2D')).getAllByRole('cell').map((c) => c.textContent)).toEqual(['H2D', '4', '', '6']);
    const field = screen.getByLabelText('Load of H2D');
    expect(field).toHaveAttribute('placeholder', '1');
    await userEvent.type(field, '4');
    expect(onChange).toHaveBeenLastCalledWith('stagger_model_loads', '{"H2D":4}');
    expect(within(row('H2D')).getAllByRole('cell').at(-1)).toHaveTextContent('1');
    expect(screen.getByText('The limit counts loads')).toBeInTheDocument();
    await userEvent.clear(field);
    expect(onChange).toHaveBeenLastCalledWith('stagger_model_loads', '{}');
  });

  it('lists a model that has a number and no printer, and the printers with their own', async () => {
    render(<Block printers={[printer('A1', { name: 'Desk A1', stagger_load: 3 })]} draft={{ stagger_model_loads: '{"H2D":4}' }} />);
    await open();
    expect(within(row('H2D')).getAllByRole('cell')[1]).toHaveTextContent('0');
    expect(screen.getByText(/Desk A1 – 3/)).toBeInTheDocument();
  });

  it('sends the default for the other models', async () => {
    const onChange = vi.fn();
    render(<Block printers={some(1, 'A1')} onChange={onChange} />);
    await open();
    const field = screen.getByLabelText('Default for the other models');
    await userEvent.clear(field);
    await userEvent.type(field, '2');
    expect(onChange).toHaveBeenLastCalledWith('stagger_default_load', 2);
    expect(screen.getByLabelText('Load of A1')).toHaveAttribute('placeholder', '2');
  });

  it('shows an unreadable number as an error on its row', async () => {
    render(<Block printers={some(1, 'H2D')} draft={{ stagger_model_loads: '{"H2D":"four"}' }} />);
    expect(screen.getByText(/could not be read/)).toBeInTheDocument();
    await open();
    expect(screen.getByLabelText('Load of H2D')).toHaveAttribute('aria-invalid', 'true');
  });

  it('marks a default that cannot be a load, and what inherits it', async () => {
    render(<Block printers={some(1, 'A1')} draft={{ stagger_default_load: 0 }} />);
    expect(screen.getByText(/could not be read/)).toBeInTheDocument();
    await open();
    expect(screen.getByLabelText('Default for the other models')).toHaveAttribute('aria-invalid', 'true');
    expect(within(row('A1')).getAllByRole('cell').at(-1)).toHaveTextContent('1');
    expect(screen.queryByText(/restrains nothing/)).not.toBeInTheDocument();
  });

  it('warns when a model is heavier than a group’s limit', async () => {
    server.use(http.get('/api/v1/printer-tags', () => HttpResponse.json({ tags: [
      { ...tag(1, 'Phase 1'), printer_count: 2 }, { ...tag(3, 'Phase 3'), printer_count: 2 },
    ] })));
    const printers = [
      ...some(3, 'H2D', { tags: [tag(3, 'Phase 3')] }),
      ...some(9, 'A1', { tags: [tag(1, 'Phase 1')] }),
    ];
    render(<Block printers={printers} draft={{
      stagger_model_loads: '{"H2D":4}', stagger_split_by_tags: true, stagger_group_tag_ids: '[1,3]', stagger_tag_limits: '{"3":3}',
    }} />);
    expect(await screen.findByText('Phase 3 (limit 3): H2D is heavier than the limit, it will heat alone')).toBeInTheDocument();
    expect(screen.queryByText(/Phase 1/)).not.toBeInTheDocument();
  });

  it('warns when a limit restrains nothing, also when every load is 1 again', () => {
    render(<Block printers={some(5, 'A1')} draft={{ stagger_concurrent: 3000 }} />);
    expect(screen.getByText('Limit 3000 restrains nothing: all its printers together weigh 5')).toBeInTheDocument();
  });

  it('puts a printer under its nearest chosen place, and one without a place in every group', async () => {
    const place = (id: number, name: string, parent_id: number | null) =>
      ({ id, name, parent_id, path: name, depth: 1, printer_count: 0, sensor_count: 0, queued_count: 0, note: null });
    server.use(http.get('/api/v1/printer-locations', () => HttpResponse.json({ locations: [
      place(1, 'Hall', null), place(2, 'Shelf', 1), place(3, 'Annex', null),
    ] })));
    const printers = [
      ...some(3, 'A1', { location: place(2, 'Shelf', 1) as Printer['location'] }),
      ...some(1, 'A1', { location: place(3, 'Annex', null) as Printer['location'] }),
      ...some(1, 'H2D'),
    ];
    render(<Block printers={printers} draft={{
      stagger_concurrent: 5, stagger_model_loads: '{"H2D":4}', stagger_split_by_location: true, stagger_group_location_ids: '[1,3]',
    }} />);
    // Annex: A1 (1) + H2D (4) = 5, the limit is 5. Hall: 3 + 4 = 7, restrained.
    expect(await screen.findByText('Annex: limit 5 restrains nothing: all its printers together weigh 5')).toBeInTheDocument();
    expect(screen.queryByText(/^Hall/)).not.toBeInTheDocument();
  });
});
