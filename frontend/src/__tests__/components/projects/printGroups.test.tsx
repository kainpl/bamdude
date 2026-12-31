/**
 * The plan's rows for what has no plate (spec drukarmy-prepare §2): parts of one group are one row, with the button
 * that opens the window they are assembled in; and what of the page's windows is remembered.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';

import { api, type LinePlan, type LinePrintGroups, type Order, type OrderPrintGroups, type PartImageRef, type PlanPartCount } from '../../../api/client';
import type { AssembleProjectModal } from '../../../components/library/AssembleProjectModal';
import { PlanBlock } from '../../../components/projects/PlanBlock';
import { GroupActions } from '../../../components/projects/printGroups/GroupActions';
import { groupRows } from '../../../components/projects/printGroups/groupRows';
import { PrepareProvider } from '../../../components/projects/printGroups/PrepareProvider';
import type { SliceModal } from '../../../components/SliceModal';
import { groupFile, groupPart, groupPlate, lineGroups, params, printGroup } from '../../fixtures/printGroups';
import { mockWorkingPlanApi } from '../../fixtures/workingPlan';
import { FORECAST_DEFAULTS } from '../../wireDefaults';
import { render } from '../../utils';

type AssembleProps = Parameters<typeof AssembleProjectModal>[0];
type SliceProps = Parameters<typeof SliceModal>[0];
const windows = vi.hoisted(() => ({ assemble: null as unknown, slice: null as unknown }));
vi.mock('../../../components/library/AssembleProjectModal', () => ({
  AssembleProjectModal: (props: AssembleProps) => {
    windows.assemble = props;
    return <div role="dialog" aria-label="the assembly window" />;
  },
}));
vi.mock('../../../components/SliceModal', () => ({
  SliceModal: (props: SliceProps) => {
    windows.slice = props;
    return <div role="dialog" aria-label="the slice window" />;
  },
}));
const assembleWindow = () => windows.assemble as AssembleProps;
const opened = () => {
  const { mode } = assembleWindow();
  if (mode.kind !== 'order') throw new Error(mode.kind);
  return mode;
};

const auth = vi.hoisted(() => ({ refused: new Set<string>() }));
vi.mock('../../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ ...actual.useAuth(), hasPermission: (right: string) => !auth.refused.has(right) }) };
});

const picture: PartImageRef = { kind: 'render', status: 'ready', v: 'b1' };
const count = (part_id: number, name: string, copies: number): PlanPartCount => ({ part_id, name, count: copies, image: picture });
const BODY = count(1, 'body', 20);
const LID = count(2, 'lid', 20);
const BUSH = count(3, 'bush', 80);
const order = {
  id: 1, name: 'Handles', status: 'active',
  lines: [{ id: 10, product_id: 7, product_name: 'Рукоятка', quantity: 20, material: 'PETG', parts: [] }],
} as unknown as Order;
const plan = (unsatisfiable: PlanPartCount[], over: Partial<LinePlan> = {}): LinePlan => ({
  line_id: 10, product_id: 7, product_name: 'Рукоятка', material: 'PETG',
  outstanding_before: [], rows: [], surplus_after: [], unsatisfiable, candidates: [], not_sliced: [], ...over,
});
const answer = (line: LinePrintGroups): OrderPrintGroups => ({ order_code: 'OR-0024', active: true, lines: [line] });
const THICK = params({ layer_height: 0.3, wall_loops: 3, infill_percent: 15 });
const SOFT = params({ layer_height: 0.2, materials: ['TPU'] });
const parts = [groupPart(1, 'body'), groupPart(2, 'lid'), groupPart(3, 'bush', { per: 4 })];

let slicing: boolean;
beforeEach(() => {
  vi.restoreAllMocks();
  mockWorkingPlanApi();
  auth.refused.clear();
  windows.assemble = null;
  windows.slice = null;
  slicing = true;
  vi.spyOn(api, 'getProductPlates').mockResolvedValue([]);
  vi.spyOn(api, 'getUiPreferences').mockImplementation(async () => ({ currency: 'UAH', use_slicer_api: slicing }));
  vi.spyOn(api, 'getPrinters').mockResolvedValue([]);
  vi.spyOn(api, 'getModelCompatibility').mockResolvedValue({ models: {} });
  vi.spyOn(api, 'getOrderForecast').mockResolvedValue({ ...FORECAST_DEFAULTS, lines: [] } as never);
  vi.spyOn(api, 'getOrderFilament').mockResolvedValue({ project_id: 1, rows: [], unknown_prints: 0, stock_unavailable: false, assumptions: [] });
});
function show(line: LinePlan, groups: LinePrintGroups | Error) {
  vi.spyOn(api, 'getOrderPlan').mockResolvedValue({
    lines: [line], totals: { rows: 0, prints: 0, print_time_seconds: 0, filament_used_grams: 0, cost: 0 },
  });
  const read = vi.spyOn(api, 'getOrderPrintGroups');
  if (groups instanceof Error) read.mockRejectedValue(groups);
  else read.mockResolvedValue(answer(groups));
  render(
    <PrepareProvider projectId={1} active>
      <PlanBlock order={order} canEdit />
    </PrepareProvider>,
  );
  return read;
}
const rows = async () => {
  await screen.findAllByTestId(/^plan-group-10-/);
  return screen.getAllByTestId(/^plan-group-10-/);
};
const assembleIn = (row: HTMLElement) => within(row).getByRole('button', { name: 'Assemble project' });

describe('the plan’s gaps by group', () => {
  it('parts of one group are one, in the order of the groups; one without a model stays alone', () => {
    const thick = printGroup(parts.slice(0, 2), { number: 1 });
    const soft = printGroup([groupPart(3, 'bush')], { number: 2 });
    const hook = count(4, 'hook', 40);
    expect(groupRows([BUSH, hook, LID, BODY], lineGroups([thick, soft], { no_model: [4] }))).toEqual([
      { kind: 'group', group: thick, parts: [LID, BODY] },
      { kind: 'group', group: soft, parts: [BUSH] },
      { kind: 'part', part: hook },
    ]);
  });

  it('a part whose files ask different things is in both, with each one’s copies', () => {
    const half = (number: number, id: number, copies: number) =>
      printGroup([groupPart(3, 'bush', { per: 4, files: [groupFile(id, { count: copies })] })], { number });
    const rowsOf = groupRows([BUSH], lineGroups([half(1, 30, 3), half(2, 31, 1)]));
    expect(rowsOf.map((row) => row.kind === 'group' && row.parts[0].count)).toEqual([60, 20]);
  });

  it('without the groups every part is a row of its own', () => {
    expect(groupRows([BODY, LID], undefined)).toEqual([{ kind: 'part', part: BODY }, { kind: 'part', part: LID }]);
  });
});

describe('the plan’s yellow rows', () => {
  it('three parts of one group are one row with one live button', async () => {
    show(plan([BODY, LID, BUSH]), lineGroups([printGroup(parts, { params: THICK })], { material: 'PETG' }));
    const [row, ...more] = await rows();
    expect(more).toEqual([]);
    expect(row).toHaveTextContent('No plate for: body × 20, lid × 20, bush × 80 in PETG · 0.3 mm · 3 walls · 15% infill');
    expect(within(row).getAllByTestId('part-thumb-img')).toHaveLength(3);
    expect(screen.queryByTestId('plan-unsatisfiable-10-1')).toBeNull();
    fireEvent.click(assembleIn(row));
    expect(screen.getByRole('dialog', { name: 'the assembly window' })).toBeInTheDocument();
    expect(opened().from).toMatchObject({ orderCode: 'OR-0024', line: { line_id: 10 }, group: { number: 1 } });
  });

  it('two groups are two rows, and each names its parameters', async () => {
    const groups = [printGroup(parts.slice(0, 2), { params: THICK }), printGroup(parts.slice(2), { number: 2, params: SOFT })];
    show(plan([BODY, LID, BUSH], { material: null }), lineGroups(groups));
    const [first, second] = await rows();
    expect(first).toHaveTextContent('No plate for: body × 20, lid × 20 · 0.3 mm · 3 walls · 15% infill');
    expect(second).toHaveTextContent('No plate for: bush × 80 · 0.2 mm · TPU');
    fireEvent.click(assembleIn(second));
    expect(opened().from.group.number).toBe(2);
  });

  it('no parameters: it says so, and the button is alive', async () => {
    show(plan([BODY]), lineGroups([printGroup(parts.slice(0, 1))], { material: 'PETG' }));
    const [row] = await rows();
    expect(row).toHaveTextContent('No plate for: body × 20 in PETG · print parameters not given');
    await waitFor(() => expect(assembleIn(row)).toBeEnabled());
  });

  it('a part without a model stays «Link a file», without a button', async () => {
    show(plan([BODY, count(4, 'hook', 40)]), lineGroups([printGroup(parts.slice(0, 1))], { no_model: [4] }));
    await rows();
    const row = screen.getByTestId('plan-unsatisfiable-10-4');
    expect(row).toHaveTextContent('No plate for «hook» × 40 in PETG.');
    expect(within(row).getByRole('link', { name: 'Link a file in the product' })).toBeInTheDocument();
    expect(within(row).queryByRole('button', { name: /Slice|Assemble/ })).toBeNull();
  });

  it('an assembled project: «Slice» opens it in the Slice window', async () => {
    const done = printGroup([groupPart(1, 'body', { state: 'assembled' })], {
      state: 'assembled',
      plates: [groupPlate(90, { name: 'Рукоятка ×5.3mf', state: 'assembled', counts: { 1: 5 } })],
    });
    show(plan([BODY]), lineGroups([done]));
    const [row] = await rows();
    expect(row).toHaveTextContent('assembled, not sliced: Рукоятка ×5.3mf');
    fireEvent.click(await within(row).findByRole('button', { name: 'Slice Рукоятка ×5.3mf' }));
    expect(screen.getByRole('dialog', { name: 'the slice window' })).toBeInTheDocument();
    expect((windows.slice as SliceProps).source).toEqual({ kind: 'libraryFile', id: 90, filename: 'Рукоятка ×5.3mf', assembled: true });
    act(() => (windows.slice as SliceProps).onClose());
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.click(within(row).getByRole('button', { name: 'Assemble more' }));
    expect(opened().from.group.state).toBe('assembled');
  });

  it('half of a group is assembled: that half can be sliced, the rest assembled', async () => {
    const half = printGroup([groupPart(1, 'body', { state: 'assembled' }), groupPart(2, 'lid')], {
      plates: [
        groupPlate(90, { name: 'half.3mf', state: 'assembled', counts: { 1: 5 } }),
        groupPlate(91, { name: 'done.gcode.3mf', counts: { 3: 5 } }),
      ],
    });
    show(plan([BODY, LID]), lineGroups([half]));
    const [row] = await rows();
    expect(await within(row).findByRole('button', { name: 'Slice half.3mf' })).toBeEnabled();
    expect(within(row).queryByRole('button', { name: /done/ })).toBeNull();
    expect(assembleIn(row)).toBeEnabled();
  });

  it('a plate of another material: the row says of what it is', async () => {
    const other = printGroup([groupPart(1, 'body', { wrong_material: ['PLA'] }), groupPart(2, 'lid')]);
    show(plan([BODY, LID]), lineGroups([other], { material: 'PETG' }));
    expect((await rows())[0]).toHaveTextContent('body: plates in PLA only');
  });

  it('a linked project nobody sliced is still named; the models themselves are not', async () => {
    const plate = (id: number, filename: string) => ({
      id, library_file_id: id, plate_index: 1, filename, hidden: false, sliced: false, yield: [], unassigned: [], materials: [], colors: [],
      printer_model: null, print_time_seconds: null, filament_used_grams: null,
    });
    vi.spyOn(api, 'getProductPlates').mockResolvedValue([plate(300, 'studio.3mf'), plate(301, 'body.stl')]);
    show(plan([BODY], { not_sliced: [300, 301] }), lineGroups([printGroup(parts.slice(0, 1))]));
    const [row] = await rows();
    await waitFor(() => expect(row).toHaveTextContent('not sliced: studio.3mf'));
    expect(row).not.toHaveTextContent('body.stl');
  });

  it.each([
    ['hidden', 'olena', 'Files are with olena', false],
    ['hidden', null, 'You cannot see these files in the Library', false],
    ['loading', null, 'Cannot be assembled: the file is still loading', true],
  ] as const)('no usable file (%s, %s): there is nothing to press, and it says why', async (problem, files_with, words, button) => {
    const lost = printGroup([groupPart(1, 'body', { files: [groupFile(null, { problem })] })]);
    show(plan([BODY]), lineGroups([lost], { files_with }));
    const [row] = await rows();
    expect(within(row).getByText(words)).toBeInTheDocument();
    if (button) expect(assembleIn(row)).toBeDisabled();
    else expect(within(row).queryByRole('button', { name: /Assemble/ })).toBeNull();
  });

  it('the groups did not come: the rows of before', async () => {
    show(plan([BODY, LID]), new Error('no'));
    expect(await screen.findByTestId('plan-unsatisfiable-10-1')).toHaveTextContent('No plate for «body» × 20 in PETG.');
    expect(screen.getByTestId('plan-unsatisfiable-10-2')).toBeInTheDocument();
    expect(screen.queryByTestId(/^plan-group-/)).toBeNull();
  });
});

describe('who gets the buttons', () => {
  const both = printGroup([groupPart(1, 'body', { state: 'assembled' })], {
    state: 'assembled', plates: [groupPlate(90, { state: 'assembled', counts: { 1: 5 } })],
  });
  const actions = (active = true) => {
    vi.spyOn(api, 'getOrderPrintGroups').mockResolvedValue(answer(lineGroups([both])));
    return render(
      <PrepareProvider projectId={1} active={active}>
        <GroupActions line={lineGroups([both])} group={both} />
      </PrepareProvider>,
    );
  };

  it('no right to upload: none', async () => {
    auth.refused.add('library:upload');
    actions();
    await waitFor(() => expect(api.getUiPreferences).toHaveBeenCalled());
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('slicing switched off: only «Assemble more»', async () => {
    slicing = false;
    actions();
    await waitFor(() => expect(api.getUiPreferences).toHaveBeenCalled());
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['Assemble more']);
  });

  it('a part that is only in a ready 3MF: «Slice», and no «Assemble»', async () => {
    const ready = printGroup([groupPart(1, 'body', { state: 'assembled', files: [] })], {
      state: 'assembled', plates: [groupPlate(90, { name: 'set.3mf', state: 'assembled', counts: { 1: 5 } })],
    });
    vi.spyOn(api, 'getOrderPrintGroups').mockResolvedValue(answer(lineGroups([ready])));
    render(
      <PrepareProvider projectId={1} active>
        <GroupActions line={lineGroups([ready])} group={ready} />
      </PrepareProvider>,
    );
    expect(await screen.findByRole('button', { name: 'Slice set.3mf' })).toBeInTheDocument();
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['Slice']);
  });

  it('a completed order: none', async () => {
    actions(false);
    await waitFor(() => expect(api.getUiPreferences).toHaveBeenCalled());
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('outside an order’s page: none', () => {
    render(<GroupActions line={lineGroups([both])} group={both} />);
    expect(screen.queryByRole('button')).toBeNull();
  });
});

describe('the windows of the page', () => {
  const two = [printGroup(parts.slice(0, 1)), printGroup(parts.slice(1, 2), { number: 2 })];
  const used = { printer: { source: 'local' as const, id: '2' }, bedType: 'Cool Plate' as const, nozzle: 2 };

  it('the second group starts from what the first one was assembled for', async () => {
    show(plan([BODY, LID]), lineGroups(two));
    const [first, second] = await rows();
    fireEvent.click(assembleIn(first));
    expect(opened().start).toBeUndefined();
    act(() => assembleWindow().onStarted?.(used));
    act(() => assembleWindow().onClose());
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.click(assembleIn(second));
    expect(opened().start).toEqual(used);
  });

  it('a refused start reads the groups again, and the open window gets them', async () => {
    const read = show(plan([BODY, LID]), lineGroups(two));
    fireEvent.click(assembleIn((await rows())[0]));
    const gone = { ...two[0], parts: [groupPart(1, 'body', { files: [groupFile(null, { problem: 'hidden' })] })] };
    read.mockResolvedValue(answer(lineGroups([gone, two[1]])));
    act(() => assembleWindow().onRefused?.());
    await waitFor(() => expect(opened().from.group).toEqual(gone));
    // The group is no more: what was opened stays.
    read.mockResolvedValue(answer(lineGroups([two[1]])));
    act(() => assembleWindow().onRefused?.());
    await waitFor(() => expect(opened().from.group).toEqual(two[0]));
  });

  it('a project just assembled is sliced over its summary', async () => {
    show(plan([BODY, LID]), lineGroups(two));
    fireEvent.click(assembleIn((await rows())[0]));
    await waitFor(() => expect(assembleWindow().onSliceFile).toBeDefined());
    act(() => assembleWindow().onSliceFile?.(77, 'new.3mf'));
    expect(screen.getAllByRole('dialog')).toHaveLength(2);
    expect((windows.slice as SliceProps).source).toEqual({ kind: 'libraryFile', id: 77, filename: 'new.3mf', assembled: true });
  });
});
