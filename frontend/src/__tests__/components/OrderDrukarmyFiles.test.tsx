/**
 * The files of a PrintArmy order (spec drukarmy-prepare §2): what one project can hold stands together, with what is
 * asked of it said once, what is made of it already and the buttons; and the request's own card.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';

import { api, type DrukArmyOrderFile, type DrukArmyStatus, type LinePrintGroups } from '../../api/client';
import { OrderDrukarmy } from '../../components/drukarmy/OrderDrukarmy';
import type { RequestModal } from '../../components/drukarmy/RequestModal';
import type { AssembleProjectModal } from '../../components/library/AssembleProjectModal';
import { PrepareProvider } from '../../components/projects/printGroups/PrepareProvider';
import type { LineEditDialog } from '../../components/projects/LineEditDialog';
import type { SliceModal } from '../../components/SliceModal';
import { ORDER } from '../fixtures/drukarmy';
import { makeLine, makeOrder } from '../fixtures/orderDetail';
import { groupFile, groupPart, groupPlate, lineGroups, params, printGroup, REAL } from '../fixtures/printGroups';
import { render } from '../utils';

const windows = vi.hoisted(() => ({ assemble: null as unknown, slice: null as unknown, card: null as unknown, line: null as unknown }));
vi.mock('../../components/library/AssembleProjectModal', () => ({
  AssembleProjectModal: (props: unknown) => {
    windows.assemble = props;
    return <div role="dialog" aria-label="the assembly window" />;
  },
}));
vi.mock('../../components/SliceModal', () => ({
  SliceModal: (props: unknown) => {
    windows.slice = props;
    return <div role="dialog" aria-label="the slice window" />;
  },
}));
vi.mock('../../components/drukarmy/RequestModal', () => ({
  RequestModal: (props: unknown) => {
    windows.card = props;
    return <div role="dialog" aria-label="the card" />;
  },
}));
vi.mock('../../components/projects/LineEditDialog', () => ({
  LineEditDialog: (props: unknown) => {
    windows.line = props;
    return <div role="dialog" aria-label="the line’s window" />;
  },
}));
const auth = vi.hoisted(() => ({ refused: new Set<string>() }));
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ ...actual.useAuth(), hasPermission: (right: string) => !auth.refused.has(right) }) };
});

const STATUS: DrukArmyStatus = {
  connected: true, ended: false, name: 'ira', code: 'A1', connected_at: '2026-12-01T10:00:00', valid_until: null,
  pairing: null, pairing_expired: false, sync_held: false,
} as DrukArmyStatus;
const file = (id: number, name: string, over: Partial<DrukArmyOrderFile> = {}): DrukArmyOrderFile => ({
  id, name, qty: 1, state: 'ready', error: null, newer: false, updating: false, library_file_id: 70 + id, params: null,
  parts: null, contents: null, same_as: null, left: false, ...over,
});
/** A part made of the request's file `id`. */
const part = (id: number, name: string, over: Parameters<typeof groupPart>[2] = {}, more: Parameters<typeof groupFile>[1] = {}) =>
  groupPart(id, name, { files: [groupFile(70 + id, { name: `${name}.stl`, drukarmy_file: id, count: over.per ?? 1, ...more })], ...over });
const CASE = file(1, 'case.stl', { params: params({ ...REAL, print_minutes: 90, weight_g: 40, notes: 'Print it standing.' }) });
const LID = file(2, 'lid.stl', { params: REAL });
const BUSH = file(3, 'bush.stl', { qty: 4, params: params({ layer_height: 0.2, materials: ['TPU'] }) });
const HARD = printGroup([part(1, 'case'), part(2, 'lid')], { params: REAL });
const SOFT = printGroup([part(3, 'bush', { per: 4 })], { number: 2, params: params({ layer_height: 0.2, materials: ['TPU'] }) });

let slicing: boolean;
beforeEach(() => {
  vi.restoreAllMocks();
  auth.refused.clear();
  Object.assign(windows, { assemble: null, slice: null, card: null, line: null });
  slicing = true;
  vi.spyOn(api, 'getUiPreferences').mockImplementation(async () => ({ currency: 'UAH', use_slicer_api: slicing, date_format: 'iso' }) as never);
  vi.spyOn(api, 'drukarmyStatus').mockResolvedValue(STATUS);
});
function show(
  files: DrukArmyOrderFile[],
  groups: LinePrintGroups | Error,
  { active = true, mine = true, canEdit = true, line = 10 as number | null } = {},
) {
  const block = { ...ORDER, mine, files, line_id: line };
  vi.spyOn(api, 'drukarmyOrder').mockResolvedValue(block);
  vi.spyOn(api, 'drukarmyReadOrder').mockResolvedValue(block);
  const read = vi.spyOn(api, 'getOrderPrintGroups');
  if (groups instanceof Error) read.mockRejectedValue(groups);
  else read.mockResolvedValue({ order_code: 'OR-0012', active, lines: [groups] });
  render(
    <PrepareProvider projectId={12} active={active}>
      <OrderDrukarmy
        order={makeOrder({ id: 12, status: active ? 'active' : 'completed', lines: [makeLine({ id: 10, product_id: 7, quantity: 20 })] })}
        canEdit={canEdit}
        onOrderAction={vi.fn()}
      />
    </PrepareProvider>,
  );
}
const group = (number: number) => screen.findByTestId(`drukarmy-group-${number}`);
const rows = (shown: HTMLElement) => within(within(shown).getByRole('list', { name: 'Files' })).getAllByRole('listitem');
const buttons = (shown: HTMLElement) => within(shown).queryAllByRole('button').map((button) => button.textContent);

describe('the files of a request', () => {
  it('stand in their groups, and the parameters are said once', async () => {
    show([CASE, LID, BUSH], lineGroups([HARD, SOFT]));
    const [hard, soft] = [await group(1), await group(2)];
    expect(hard).toHaveTextContent('0.3 mm · 3 walls · top 3, bottom 3 · 15% infill · no supports · PLA or PETG · nozzle 0.4 or 0.6');
    expect(soft).toHaveTextContent('0.2 mm · TPU');
    expect(rows(hard).map((row) => row.textContent)).toEqual([
      expect.stringContaining('case.stl ×1'),
      expect.stringContaining('lid.stl ×1'),
    ]);
    expect(rows(soft)[0]).toHaveTextContent('bush.stl ×4');
    expect(screen.getAllByText(/3 walls/)).toHaveLength(1);
    expect(screen.queryByTestId('part-print-params')).toBeNull();
  });

  it('a file’s own – its state, a newer version, weight, time and note – stays beside it', async () => {
    show([CASE, { ...LID, newer: true }], lineGroups([HARD]));
    const [first, second] = rows(await group(1));
    expect(first).toHaveTextContent('Print time: 1h 30m');
    expect(first).toHaveTextContent('Weight: 40g');
    expect(first).toHaveTextContent('Print it standing.');
    expect(within(first).getByRole('link', { name: 'case.stl' })).toHaveAttribute('href', '/files?selected=71');
    expect(second).toHaveTextContent('PrintArmy has another version');
  });

  it('nothing is made: «Assemble project» opens the window with the group', async () => {
    show([CASE, LID, BUSH], lineGroups([HARD, SOFT]));
    const soft = await group(2);
    await waitFor(() => expect(buttons(soft)).toEqual(['Assemble project']));
    fireEvent.click(within(soft).getByRole('button'));
    expect(screen.getByRole('dialog', { name: 'the assembly window' })).toBeInTheDocument();
    expect((windows.assemble as Parameters<typeof AssembleProjectModal>[0]).mode).toMatchObject({
      kind: 'order', from: { orderCode: 'OR-0012', group: { number: 2 } },
    });
  });

  it('assembled: «Slice» and «Assemble more»; sliced: the file and «Assemble more»', async () => {
    const waiting = printGroup([part(1, 'case', { state: 'assembled' })], {
      state: 'assembled',
      plates: [groupPlate(90, { name: 'Рукоятка ×5.3mf', state: 'assembled', counts: { 1: 5 } })],
    });
    const done = printGroup([part(3, 'bush', { state: 'sliced' })], {
      number: 2,
      state: 'sliced',
      plates: [
        groupPlate(91, { name: 'bushes.gcode.3mf', counts: { 3: 5 } }),
        groupPlate(92, { name: 'bushes.3mf', state: 'assembled', counts: { 3: 5 } }),
      ],
    });
    show([CASE, BUSH], lineGroups([waiting, done]));
    const [first, second] = [await group(1), await group(2)];
    await waitFor(() => expect(buttons(first)).toEqual(['Slice', 'Assemble more']));
    expect(first).toHaveTextContent('Assembled, not sliced: Рукоятка ×5.3mf');
    expect(buttons(second)).toEqual(['Assemble more']);
    expect(second).toHaveTextContent('Sliced: bushes.gcode.3mf');
    expect(within(second).getByRole('link', { name: 'bushes.gcode.3mf' })).toHaveAttribute('href', '/files?selected=91');
    // The project it was cut from waits for nothing.
    expect(within(second).queryByText('bushes.3mf')).toBeNull();
  });

  it('what is different about a plate is said', async () => {
    const plate = groupPlate(91, { name: 'old.gcode.3mf', counts: { 1: 5 }, layer: 0.28, materials: ['ABS'], outdated: true });
    show([CASE], lineGroups([printGroup([part(1, 'case', { state: 'sliced' })], { plates: [plate] })]));
    expect(await group(1)).toHaveTextContent(
      'Sliced: old.gcode.3mf – layer 0.28 mm, material ABS, made of an earlier version of a file',
    );
  });

  it('a plate that is not for this line is no plate, and it is said', async () => {
    const other = printGroup([part(1, 'case', { wrong_material: ['PLA'] })]);
    show([CASE], lineGroups([other], { material: 'PETG' }));
    const shown = await group(1);
    expect(shown).toHaveTextContent('case: plates in PLA only');
    expect(shown).toHaveTextContent('PETG');
  });

  it('of many plates the newest are named', async () => {
    const plates = [91, 92, 93, 94, 95].map((id) => groupPlate(id, { name: `n${id}.gcode.3mf`, counts: { 1: 1 } }));
    show([CASE], lineGroups([printGroup([part(1, 'case', { state: 'sliced' })], { plates })]));
    const shown = await group(1);
    expect(shown).toHaveTextContent('n93.gcode.3mf');
    expect(shown).not.toHaveTextContent('n94.gcode.3mf');
    expect(shown).toHaveTextContent('and 2 more in the product');
  });

  it('a plate the reader may not see is there without its name', async () => {
    show([CASE], lineGroups([printGroup([part(1, 'case', { state: 'sliced' })], { plates: [groupPlate(null)] })]));
    expect(await group(1)).toHaveTextContent('Sliced: a file you cannot see in the Library');
  });

  it('a hidden project is said while it is what the group waits with, and no more once the group is sliced', async () => {
    const hidden = groupPlate(null, { state: 'assembled' });
    const waiting = printGroup([part(1, 'case', { state: 'assembled' })], { state: 'assembled', plates: [hidden] });
    const done = printGroup([part(3, 'bush', { state: 'sliced' })], {
      number: 2, state: 'sliced', plates: [groupPlate(91, { name: 'bushes.gcode.3mf', counts: { 3: 5 } }), hidden],
    });
    show([CASE, BUSH], lineGroups([waiting, done]));
    expect(await group(1)).toHaveTextContent('Assembled, not sliced: a file you cannot see in the Library');
    expect(await group(2)).toHaveTextContent('Sliced: bushes.gcode.3mf');
    expect(await group(2)).not.toHaveTextContent('a file you cannot see');
  });

  it('the request asks otherwise than the product', async () => {
    const asked = params({ layer_height: 0.2, wall_loops: 4, materials: ['PLA'] });
    const HERE = printGroup([part(1, 'case', {}, { asked }), part(2, 'lid')], { params: REAL });
    // The line's own material is not what PrintArmy asks for.
    show([CASE, LID], lineGroups([HERE], { material: 'PETG' }));
    const [first, second] = rows(await group(1));
    expect(first).toHaveTextContent('PrintArmy asks for this file: 0.2 mm · 4 walls · PLA');
    expect(second).not.toHaveTextContent('PrintArmy asks');
  });

  it.each([
    ['too_large', 'a STEP file larger than 64 MB'],
    ['no_step', 'STEP support is not installed on this server'],
  ] as const)('a model that cannot be put into a project says why: %s', async (problem, why) => {
    const mixed = printGroup([part(1, 'case', {}, { problem }), part(2, 'lid')]);
    show([file(1, 'case.step'), LID], lineGroups([mixed]));
    const [first, second] = rows(await group(1));
    expect(first).toHaveTextContent(why);
    expect(second).not.toHaveTextContent('STEP');
  });

  it('the infill type was not read', async () => {
    show([CASE], lineGroups([printGroup([part(1, 'case')], { params: params({ layer_height: 0.2 }), infill_unread: true })]));
    expect(await group(1)).toHaveTextContent('0.2 mm · the infill type was not read');
  });

  it('files of a colleague: groups and parameters, whose they are, and no buttons', async () => {
    const theirs = printGroup([part(1, 'case', {}, { library_file_id: null, name: null, problem: 'hidden' })], { params: REAL });
    show([{ ...CASE, library_file_id: null }], lineGroups([theirs], { files_with: 'olena' }), { mine: false });
    const shown = await group(1);
    expect(shown).toHaveTextContent('0.3 mm · 3 walls');
    expect(shown).toHaveTextContent('Files are with olena');
    await waitFor(() => expect(api.getUiPreferences).toHaveBeenCalled());
    expect(buttons(shown)).toEqual([]);
  });

  it('a completed order: the groups stay, the buttons do not', async () => {
    show([CASE, LID], lineGroups([HARD]), { active: false });
    expect(buttons(await group(1))).toEqual([]);
  });

  it('the groups did not come: the files as before, each with its parameters', async () => {
    show([CASE, LID], new Error('no'));
    await waitFor(() => expect(screen.getAllByTestId('part-print-params')).toHaveLength(2));
    expect(screen.queryByTestId(/^drukarmy-group/)).toBeNull();
  });
});

describe('what no project is assembled of', () => {
  const PROJECT = file(4, 'set.3mf', {
    params: params({ layer_height: 0.2 }),
    parts: 'parts',
    contents: [{ name: 'lid', count: 4, by_model: false }, { name: 'case', count: 1, by_model: true }],
  });
  const PACK = file(5, 'models.zip');
  const row = async (name: string) => (await screen.findByText((_, node) => node?.tagName === 'P' && !!node.textContent?.startsWith(name))).closest('li')!;

  it('a 3MF says what it holds and what a model covers, and is sliced; an archive is a file as before', async () => {
    show([CASE, PROJECT, PACK], lineGroups([printGroup([part(1, 'case')])]));
    await group(1);
    const rest = screen.getByRole('list', { name: 'Other files' });
    const [project, pack] = within(rest).getAllByRole('listitem');
    expect(project).toHaveTextContent('set.3mf ×1');
    expect(project).toHaveTextContent('0.2 mm');
    expect(project).toHaveTextContent('lid ×4 · case ×1 (counted by its model)');
    expect(pack).toHaveTextContent('models.zip ×1');
    expect(within(pack).queryByRole('button')).toBeNull();
    fireEvent.click(await within(project).findByRole('button', { name: 'Slice set.3mf' }));
    expect((windows.slice as Parameters<typeof SliceModal>[0]).source).toEqual({
      kind: 'libraryFile', id: 74, filename: 'set.3mf', assembled: false,
    });
  });

  it('the same set for another printer adds nothing, and says beside what', async () => {
    show([PROJECT, file(6, 'set mini.3mf', { parts: 'parts', contents: [{ name: 'lid', count: 4, by_model: false }], same_as: 'set.3mf' })], lineGroups([]));
    const mini = await row('set mini.3mf');
    expect(mini).toHaveTextContent('the same contents as in "set.3mf" – not added');
    expect(mini).not.toHaveTextContent('lid ×4');
    expect(await within(mini).findByRole('button', { name: 'Slice set mini.3mf' })).toBeInTheDocument();
  });

  it('a 3MF on its way says when its parts come', async () => {
    show([file(4, 'set.3mf', { state: 'loading', library_file_id: null, parts: 'waits' })], lineGroups([]));
    expect(await row('set.3mf')).toHaveTextContent('Its parts appear once the file is loaded.');
  });

  it.each([
    ['changed', 'The part this file was counted by has been changed by hand, so BamDude left it as it is.'],
    ['unread', 'The contents were not read. What is sliced of it becomes parts of the product.'],
  ] as const)('a placeholder that stayed has a link to the line’s window: %s', async (parts, why) => {
    show([{ ...PROJECT, parts, contents: null }], lineGroups([]));
    const shown = await row('set.3mf');
    expect(shown).toHaveTextContent(why);
    fireEvent.click(within(shown).getByRole('button', { name: 'Correct the kit in the order’s line' }));
    expect(screen.getByRole('dialog', { name: 'the line’s window' })).toBeInTheDocument();
    expect(windows.line).toMatchObject({ order: { id: 12 }, line: { id: 10 } });
    act(() => (windows.line as Parameters<typeof LineEditDialog>[0]).onClose());
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it.each([
    ['who may not edit the order', { canEdit: false }],
    ['a completed order', { active: false }],
    ['a line that is gone', { line: null }],
  ])('%s has the words without the link', async (_, how) => {
    show([{ ...PROJECT, parts: 'changed' }], lineGroups([]), how);
    expect(await row('set.3mf')).toHaveTextContent('has been changed by hand');
    expect(screen.queryByRole('button', { name: /Correct the kit/ })).toBeNull();
  });

  it('a file that is here says why its parts are not', async () => {
    show([{ ...PROJECT, parts: 'held' }], lineGroups([]));
    const shown = await row('set.3mf');
    expect(shown).toHaveTextContent('The file is here, but the order’s line cannot be changed now');
    expect(shown).toHaveTextContent('lid ×4');
    expect(shown).not.toHaveTextContent('once the file is loaded');
    expect(screen.queryByRole('button', { name: /Correct the kit/ })).toBeNull();
  });

  it('a line that has moved keeps its one part, and nothing is offered', async () => {
    show([{ ...PROJECT, parts: 'moved' }], lineGroups([]));
    const shown = await row('set.3mf');
    expect(shown).toHaveTextContent('Some of the line is issued, assembled or received already, so in this order the file still counts as one part.');
    expect(shown).toHaveTextContent('lid ×4');
    expect(screen.queryByRole('button', { name: /Correct the kit/ })).toBeNull();
  });

  it.each([
    ['it is sliced already', () => file(4, 'set.gcode.3mf')],
    ['the reader may not see it', () => ({ ...PROJECT, library_file_id: null })],
    ['slicing is switched off', () => { slicing = false; return PROJECT; }],
    ['there is no right to upload', () => { auth.refused.add('library:upload'); return PROJECT; }],
  ])('no «Slice» when %s', async (_, made) => {
    show([made()], lineGroups([]));
    expect(await screen.findByText(/^set/)).toBeInTheDocument();
    await waitFor(() => expect(api.getUiPreferences).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByRole('button', { name: /Slice/ })).toBeNull();
  });
});

describe('a file the request does without now', () => {
  const GONE = file(8, 'lid_v1.stl', { left: true, newer: true, params: REAL });

  it('stands last, grey, and nothing more is offered for it', async () => {
    show([GONE, CASE, file(9, 'old.3mf', { left: true, parts: 'parts', contents: [{ name: 'lid', count: 4, by_model: false }] }), file(5, 'models.zip')],
      lineGroups([printGroup([part(1, 'case'), part(8, 'lid_v1')])]));
    expect(rows(await group(1)).map((row) => row.textContent)).toEqual([expect.stringContaining('case.stl')]);
    const rest = within(screen.getByRole('list', { name: 'Other files' })).getAllByRole('listitem');
    expect(rest.map((row) => row.querySelector('p')?.textContent)).toEqual(['models.zip ×1', 'lid_v1.stl', 'old.3mf']);
    for (const gone of rest.slice(1)) {
      expect(gone).toHaveTextContent('Removed at PrintArmy – this order does not need it');
      expect(gone.querySelector('p')).toHaveClass('text-bambu-gray');
      expect(gone).not.toHaveTextContent(/another version|3 walls|lid ×4/);
      expect(within(gone).queryByRole('button')).toBeNull();
    }
    // It is a copy of the reader's own, and stays in the library.
    expect(within(rest[1]).getByRole('link', { name: 'lid_v1.stl' })).toHaveAttribute('href', '/files?selected=78');
    // What the order does not need is not waited for.
    expect(screen.getByRole('status')).toHaveTextContent('Files: 2 of 2 loaded');
  });
});

describe('the request’s card', () => {
  it('opens what the order was made of, seen by who looks', async () => {
    show([CASE], lineGroups([HARD]));
    fireEvent.click(await screen.findByRole('button', { name: 'Request card' }));
    expect(screen.getByRole('dialog', { name: 'the card' })).toBeInTheDocument();
    expect(windows.card).toMatchObject({
      id: ORDER.request_id, order: { projectId: 12 }, connection: '2026-12-01T10:00:00', dateFormat: 'iso',
    });
    act(() => (windows.card as Parameters<typeof RequestModal>[0]).onClose());
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it.each([
    ['is not connected', () => vi.spyOn(api, 'drukarmyStatus').mockResolvedValue({ ...STATUS, connected: false })],
    ['may not use PrintArmy', () => auth.refused.add('drukarmy:auth')],
  ])('who %s has the link to the site', async (_, how) => {
    how();
    show([CASE], lineGroups([HARD]));
    expect(await screen.findByRole('link', { name: 'Open the request on the PrintArmy site' })).toHaveAttribute('href', ORDER.url);
    await group(1);
    await act(async () => {});
    expect(screen.queryByRole('button', { name: 'Request card' })).toBeNull();
  });
});
