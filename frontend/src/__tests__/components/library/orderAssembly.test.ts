// @vitest-environment node
/**
 * «Assemble project» of an order's group, as plain data (spec drukarmy-prepare §3): which files stand in it and how
 * many, the kits, the parameters, and what the printers make of the layer.
 */
import { describe, expect, it } from 'vitest';

import type { PrintGroup } from '../../../api/client';
import { BATCH_CHOICES, MAX_COPIES, emptyTarget, initialForm, layerIssue, toRequest, validate, type AssembleForm } from '../../../components/library/assembleForm';
import {
  infillPattern,
  isAnyInfill,
  kitsLeft,
  kitsThatFit,
  leftOut,
  orderForm,
  overridesOf,
  projectName,
  rowsToAdd,
  withKits,
  type OrderAssembly,
} from '../../../components/library/orderAssembly';
import { groupFile, groupPart, lineGroups, params, printGroup, REAL } from '../../fixtures/printGroups';

const PATTERNS = BATCH_CHOICES.sparse_infill_pattern as readonly string[];
const of = (group: PrintGroup, line: Partial<Parameters<typeof lineGroups>[1]> = {}): OrderAssembly => ({
  orderCode: 'OR-0024',
  line: lineGroups([group], line),
  group,
});
const names = (form: AssembleForm) => form.parts.map((row) => row.name);
const quantities = (form: AssembleForm) => form.parts.map((row) => row.quantity);

describe('the parts', () => {
  const from = of(
    printGroup([groupPart(1, 'body'), groupPart(2, 'lid', { per: 2 }), groupPart(3, 'bush', { per: 4, state: 'sliced' })]),
  );

  it('only parts without a plate, the rest can be added', () => {
    const form = orderForm(from);
    expect(form).toMatchObject({ kits: 1, productId: 7, name: 'Рукоятка 600, чорна' });
    expect(form.parts).toEqual([
      { fileId: 10, name: 'body.stl', quantity: 1, fill: false, orientation: 'as_is', partId: 1, perKit: 1, left: 20, size: 1000 },
      { fileId: 20, name: 'lid.stl', quantity: 2, fill: false, orientation: 'as_is', partId: 2, perKit: 2, left: 40, size: 1000 },
    ]);
    expect(rowsToAdd(from, form).map((row) => row.name)).toEqual(['bush.stl']);
    // What is added comes with the kits the others stand with, and a removed row can come back.
    const three = withKits(form, 3);
    expect(rowsToAdd(from, three)[0].quantity).toBe(12);
    expect(rowsToAdd(from, { ...three, parts: three.parts.slice(1) }).map((row) => row.name)).toEqual(['body.stl', 'bush.stl']);
  });

  it('every part has a plate: every part stands', () => {
    const made = of(printGroup([groupPart(1, 'body', { state: 'sliced' }), groupPart(2, 'lid', { state: 'assembled' })]));
    expect(names(orderForm(made))).toEqual(['body.stl', 'lid.stl']);
    expect(rowsToAdd(made, orderForm(made))).toEqual([]);
  });

  it('no part without a plate has a file: the rest stand, so that there is something to assemble', () => {
    const lost = of(
      printGroup([
        groupPart(1, 'body', { files: [groupFile(null, { problem: 'loading' })] }),
        groupPart(2, 'lid', { state: 'sliced' }),
      ]),
    );
    expect(names(orderForm(lost))).toEqual(['lid.stl']);
  });

  it('a part of two files stands with both', () => {
    const two = of(
      printGroup([
        groupPart(1, 'bush', {
          per: 6,
          left: 9,
          files: [groupFile(11, { name: 'left.stl', count: 4 }), groupFile(12, { name: 'right.stl', count: 2 })],
        }),
      ]),
    );
    const form = orderForm(two);
    expect(quantities(form)).toEqual([4, 2]);
    expect(form.parts.map((row) => row.left)).toEqual([6, 3]);
    expect(kitsLeft(form)).toBe(2);
  });

  it('what did not come in is told with its reason', () => {
    const partly = of(
      printGroup([
        groupPart(1, 'body', { others: ['spare.stl'] }),
        groupPart(2, 'bush', { files: [groupFile(null, { name: 'bush.stl', problem: 'loading' })] }),
        groupPart(3, 'hook', { files: [groupFile(null, { problem: 'hidden' })] }),
        groupPart(4, 'case', { files: [groupFile(44, { name: 'case.step', problem: 'too_large' })] }),
      ]),
    );
    expect(names(orderForm(partly))).toEqual(['body.stl']);
    expect(rowsToAdd(partly, orderForm(partly))).toEqual([]);
    expect(leftOut(partly)).toEqual([
      { part: 'body', file: 'spare.stl', problem: 'no_copies' },
      { part: 'bush', file: 'bush.stl', problem: 'loading' },
      { part: 'hook', file: null, problem: 'hidden' },
      { part: 'case', file: 'case.step', problem: 'too_large' },
    ]);
  });
});

describe('the kits', () => {
  const from = of(printGroup([groupPart(1, 'bush', { per: 4, left: 10 }), groupPart(2, 'lid', { left: 2 })]));

  it('set every row anew, also one corrected by hand', () => {
    const form = orderForm(from);
    form.parts[1].quantity = 9;
    const five = withKits(form, 5);
    expect(five.kits).toBe(5);
    expect(quantities(five)).toEqual([20, 5]);
    expect(quantities(form)).toEqual([4, 9]);
    expect(quantities(withKits(form, 0))).toEqual([4, 1]); // one kit at least
  });

  it('are left as many as the part that lacks most, rounded up', () => {
    const form = orderForm(from);
    expect(kitsLeft(form)).toBe(3);
    expect(kitsLeft({ ...form, parts: form.parts.slice(1) })).toBe(2);
    expect(kitsLeft(orderForm(of(printGroup([groupPart(1, 'bush', { left: 0 })]))))).toBe(0);
  });

  it('fit as long as their copies do', () => {
    const form = orderForm(of(printGroup([groupPart(1, 'bush', { per: 2, left: 5000 }), groupPart(2, 'lid', { left: 5000 })])));
    expect(kitsThatFit(form)).toBe(666);
    expect(validate(withTargets(withKits(form, 666)))).toEqual([]);
    expect(validate(withTargets(withKits(form, 667)))).toEqual(['copies']);
    // A plate filled with a part asks for no copies.
    form.parts[0].fill = true;
    expect(kitsThatFit(form)).toBe(MAX_COPIES);
  });

  it('a parts line has none: what is left stands, at least 1', () => {
    const line = { mode: 'parts' as const, variant: null };
    const form = orderForm(of(printGroup([groupPart(1, 'bush', { per: 40, left: 7, files: [groupFile(10, { count: 7 })] })]), line));
    expect(form.kits).toBeUndefined();
    expect(quantities(form)).toEqual([7]);
    expect(form.parts[0].perKit).toBeUndefined();
    expect(form.name).toBe('Рукоятка');
    expect(quantities(orderForm(of(printGroup([groupPart(1, 'bush', { files: [groupFile(10, { count: 0 })] })]), line)))).toEqual([1]);
  });
});

describe('the name', () => {
  const group = printGroup([groupPart(1, 'body')]);
  it('says the product, the variant and the kits', () => {
    expect(projectName(of(group), 5)).toBe('Рукоятка 600, чорна ×5');
    expect(projectName(of(group), 1)).toBe('Рукоятка 600, чорна');
    expect(projectName(of(group, { variant: null }), 2)).toBe('Рукоятка ×2');
  });

  it('says which group of several', () => {
    const second = printGroup([groupPart(2, 'lid')], { number: 2 });
    const from = { orderCode: 'OR-0024', line: lineGroups([group, second]), group: second };
    expect(projectName(from, 5)).toBe('Рукоятка 600, чорна ×5 (2)');
  });

  it('is as long as the server takes: the product gives way', () => {
    const name = projectName(of(group, { product_name: 'к'.repeat(200) }), 20);
    expect(name).toHaveLength(120);
    expect(name).toMatch(/^к+… 600, чорна ×20$/);
    expect(projectName(of(group, { variant: 'v'.repeat(300) }), 20)).toHaveLength(120);
  });
});

describe('the parameters', () => {
  it('what is said becomes the values of the window', () => {
    expect(overridesOf(params({ ...REAL, infill_type: 'gyroid' }), PATTERNS)).toEqual({
      layer_height: 0.3,
      wall_loops: 3,
      top_shell_layers: 3,
      bottom_shell_layers: 3,
      sparse_infill_density: 15,
      sparse_infill_pattern: 'gyroid',
      enable_support: false,
    });
  });

  it('what is not said is not sent', () => {
    expect(overridesOf(null, PATTERNS)).toEqual({});
    expect(overridesOf(params({ wall_loops: 0, materials: ['TPU'] }), PATTERNS)).toEqual({ wall_loops: 0 });
    expect(overridesOf(params({ infill_type: 'аny' }), PATTERNS)).toEqual({});
    expect(overridesOf(params({ infill_type: 'зірка' }), PATTERNS)).toEqual({});
  });

  it('the words of the infill', () => {
    for (const [word, pattern] of [
      ['Gyroid', 'gyroid'],
      ['Tri-Hexagon', 'tri-hexagon'],
      ['tri hexagon', 'tri-hexagon'],
      ['adaptive cubic', 'adaptivecubic'],
      ['3D Honeycomb', '3dhoneycomb'],
      ['Archimedean chords', 'archimedeanchords'],
    ]) {
      expect(infillPattern(word, PATTERNS), word).toBe(pattern);
    }
    for (const word of ['Any', 'аny', 'АNY', ' any ']) {
      expect(isAnyInfill(word), word).toBe(true);
      expect(infillPattern(word, PATTERNS), word).toBeNull();
    }
    for (const word of ['зірка', '', null]) {
      expect(isAnyInfill(word), String(word)).toBe(false);
      expect(infillPattern(word, PATTERNS), String(word)).toBeNull();
    }
  });

  it('a pattern the slicer does not have is not set', () => {
    expect(infillPattern('gyroid', ['grid'])).toBeNull();
    expect(overridesOf(params({ infill_type: 'lateral honeycomb', wall_loops: 2 }), ['grid'])).toEqual({ wall_loops: 2 });
  });
});

describe('the layer', () => {
  const reach = (label: string, min: number | null, max: number | null, nozzle = '0.4') => ({ label, nozzle, min, max });

  it('over what a nozzle takes', () => {
    expect(layerIssue(0.3, [reach('P1S', 0.08, 0.28)])).toEqual({ refusing: [reach('P1S', 0.08, 0.28)], offer: 0.28 });
    expect(layerIssue(0.28, [reach('P1S', 0.08, 0.28)])).toBeNull();
    expect(layerIssue(undefined, [reach('P1S', 0.08, 0.28)])).toBeNull();
  });

  it('of two printers names the one that refuses, and offers what both take', () => {
    const [near, far] = [reach('P1S', 0.08, 0.28), reach('H2D', 0.08, 0.32)];
    expect(layerIssue(0.3, [near, far])).toEqual({ refusing: [near], offer: 0.28 });
    expect(layerIssue(0.4, [near, far])).toEqual({ refusing: [near, far], offer: 0.28 });
  });

  it('under what a nozzle takes', () => {
    expect(layerIssue(0.05, [reach('a', 0.08, 0.28), reach('b', 0.12, 0.4)])?.offer).toBe(0.12);
  });

  it('nothing suits them all: nothing is offered', () => {
    const issue = layerIssue(0.3, [reach('a', 0.08, 0.12, '0.2'), reach('b', 0.2, 0.4)]);
    expect(issue).toEqual({ refusing: [reach('a', 0.08, 0.12, '0.2')], offer: null });
  });

  it('a printer that does not say its limits is not judged', () => {
    expect(layerIssue(0.3, [reach('a', null, null)])).toBeNull();
    expect(layerIssue(0.3, [reach('a', null, null), reach('b', 0.08, 0.28)])?.offer).toBe(0.28);
  });
});

const ref = (id: string) => ({ source: 'local' as const, id });
const withTargets = (form: AssembleForm): AssembleForm => ({
  ...form,
  targets: [{ ...emptyTarget(), printer: ref('1'), process: ref('2'), filament: ref('3') }],
});

describe('what is refused and what is sent', () => {
  const from = of(printGroup([groupPart(1, 'body'), groupPart(2, 'lid')], { params: REAL }));

  it('a layer no nozzle takes', () => {
    const form = { ...withTargets(orderForm(from)), processOverrides: { layer_height: 0.3 } };
    const reach = [{ label: 'P1S', nozzle: '0.4', min: 0.08, max: 0.28 }];
    expect(validate(form)).toEqual([]);
    expect(validate(form, reach)).toEqual(['layer']);
    expect(validate({ ...form, processOverrides: { layer_height: 0.28 } }, reach)).toEqual([]);
  });

  it('more files or bytes than the server takes, for an order only', () => {
    const form = withTargets(orderForm(from));
    const row = form.parts[0];
    const many = Array.from({ length: 101 }, (_, index) => ({ ...row, fileId: index }));
    expect(validate({ ...form, parts: many })).toEqual(['files']);
    const heavy = [{ ...row, size: 150 * 1024 * 1024 }, { ...row, fileId: 99, size: 51 * 1024 * 1024 }];
    expect(validate({ ...form, parts: heavy })).toEqual(['size']);
    // One file for two parts is read once.
    expect(validate({ ...form, parts: [heavy[0], { ...heavy[0], partId: 2 }] })).toEqual([]);
    const library = withTargets(initialForm(many.map(({ fileId }) => ({ id: fileId, filename: `${fileId}.stl` }))));
    expect(validate(library)).toEqual([]);
  });

  it('the product and the parts go with the request, and only from an order', () => {
    const sent = toRequest(withTargets(withKits(orderForm(from), 3)));
    expect(sent.product_id).toBe(7);
    expect(sent.name).toBe('Рукоятка 600, чорна');
    expect(sent.parts).toEqual([
      { file_id: 10, quantity: 3, fill: false, orientation: 'as_is', part_id: 1 },
      { file_id: 20, quantity: 3, fill: false, orientation: 'as_is', part_id: 2 },
    ]);
    const library = toRequest(withTargets(initialForm([{ id: 4, filename: 'jar.stl' }])));
    expect(library).not.toHaveProperty('product_id');
    expect(library.parts[0]).not.toHaveProperty('part_id');
  });
});
