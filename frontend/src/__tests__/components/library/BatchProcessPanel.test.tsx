import { describe, it, expect } from 'vitest';
import { fireEvent, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { render } from '../../utils';
import { BatchProcessPanel } from '../../../components/library/BatchProcessPanel';
import { initialForm, emptyTarget, toRequest, formFromRecord } from '../../../components/library/assembleForm';
import type { AssemblyProcessOverrides, AssemblyRecordResponse } from '../../../api/client';
import type { SlicerKind } from '../../../hooks/useSlicerHealth';
import { defaultDesignKeys } from '../../../lib/slicerSettings';

function Harness({ slicer = 'orcaslicer', initial = {} }: { slicer?: SlicerKind; initial?: AssemblyProcessOverrides }) {
  const [values, setValues] = useState<AssemblyProcessOverrides>(initial);
  return <><BatchProcessPanel slicer={slicer} values={values} onChange={setValues} /><output data-testid="values">{JSON.stringify(values)}</output></>;
}

async function open(slicer: SlicerKind, initial: AssemblyProcessOverrides = {}) {
  render(<Harness slicer={slicer} initial={initial} />);
  fireEvent.click(screen.getByRole('button', { name: 'Configure for the whole batch' }));
  await screen.findByRole('checkbox', { name: 'Enable support' });
}

const offered = (label: string) =>
  within(screen.getByLabelText(`${label}: value`)).getAllByRole('option').map((o) => [o.getAttribute('value'), o.textContent]);
describe('batch process choices', () => {
  it('carries an explicit batch layer height into slicing without auto-selecting arbitrary designer heights or machine tuning', () => {
    const source = [
      { key: 'layer_height', value: '0.12', printer_coupled: false, preset_defining: true },
      { key: 'initial_layer_print_height', value: '0.12', printer_coupled: false, preset_defining: true },
      { key: 'outer_wall_speed', value: '100', printer_coupled: true },
    ];
    expect([...defaultDesignKeys(source)]).toEqual([]);
    expect([...defaultDesignKeys(source, { layer_height: 0.12 })]).toEqual(['layer_height']);
  });
  it('keeps every profile untouched until a field is checked and removes disabled overrides', async () => {
    render(<Harness />);
    expect(screen.getByTestId('values')).toHaveTextContent('{}');
    fireEvent.click(screen.getByRole('button', { name: 'Configure for the whole batch' }));
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Enable support' }));
    fireEvent.change(screen.getByLabelText('Enable support: value'), { target: { value: 'false' } });
    expect(screen.getByTestId('values')).toHaveTextContent('"enable_support":false');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Enable support' }));
    expect(screen.getByTestId('values')).toHaveTextContent('{}');
  });
  it('keeps the default auto brim and stores edited numeric fields as numbers', async () => {
    render(<Harness />);
    fireEvent.click(screen.getByRole('button', { name: 'Configure for the whole batch' }));
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Brim type' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Brim width' }));
    fireEvent.change(screen.getByLabelText('Brim width: value'), { target: { value: '8.5' } });
    expect(screen.getByTestId('values')).toHaveTextContent('{"brim_type":"auto_brim","brim_width":8.5}');
  });
  it("offers a Studio assembly Studio's own choices, in the names the server takes", async () => {
    await open('bambu_studio');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Sparse infill pattern' }));
    const sparse = offered('Sparse infill pattern');
    // Studio writes Rectilinear as `zig-zag`; the server takes it as `rectilinear`.
    expect(sparse).toContainEqual(['rectilinear', 'Rectilinear']);
    expect(sparse).toContainEqual(['zigzag', 'Zig Zag']);
    expect(sparse.map(([value]) => value)).not.toContain('zig-zag');
    // OrcaSlicer's patterns Studio has no way to slice are not offered.
    expect(sparse.map(([value]) => value)).not.toContain('tpmsd');
  });

  it("never offers a choice that needs painting – Studio's brim ears are painted", async () => {
    await open('bambu_studio');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Brim type' }));
    expect(offered('Brim type').map(([value]) => value)).toEqual(['auto_brim', 'outer_only', 'inner_only', 'outer_and_inner', 'no_brim']);
  });

  it("offers OrcaSlicer's automatic mouse ears, and only the choices the server takes", async () => {
    await open('orcaslicer');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Brim type' }));
    const brim = offered('Brim type');
    expect(brim).toContainEqual(['brim_ears', 'Mouse ear']);
    expect(brim.map(([value]) => value)).not.toContain('painted');
    expect(brim.map(([value]) => value)).not.toContain('leading_edge_only');
  });

  it("starts a ticked field at the slicer's default, under its portable name", async () => {
    await open('bambu_studio');
    fireEvent.click(screen.getByText('More settings'));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Top surface pattern' }));
    expect(screen.getByTestId('values')).toHaveTextContent('"top_surface_pattern":"rectilinear"');
  });

  it('names a value the slicer does not offer instead of swapping it silently', async () => {
    await open('bambu_studio', { seam_position: 'aligned_back' });
    fireEvent.click(screen.getByText('More settings'));
    expect(screen.getByLabelText('Seam position: value')).toHaveValue('aligned_back');
    expect(screen.getByText(/has no such choice/)).toBeInTheDocument();
    expect(screen.getByTestId('values')).toHaveTextContent('"seam_position":"aligned_back"');
  });

  it('carries the same sparse overrides to all targets and back from a saved project', () => {
    const form = initialForm([{ id: 1, filename: 'part.stl' }]);
    form.processOverrides = { layer_height: 0.12, sparse_infill_pattern: 'gyroid', sparse_infill_density: 15, enable_support: false };
    const ref = { source: 'standard' as const, id: 'machine' };
    form.targets = [1, 2].map(() => ({ ...emptyTarget(), printer: ref, process: ref, filament: ref }));
    const request = toRequest(form);
    expect(request.targets.map((r) => r.process_overrides)).toEqual([form.processOverrides, form.processOverrides]);
    const record = { base_name: 'part', parts: [{ name: 'part', quantity: 1, fill: false }], printer: { printer: ref, process: ref, filament: ref, nozzle: 1, process_overrides: form.processOverrides }, layout: request.layout } as AssemblyRecordResponse;
    expect(formFromRecord(record).processOverrides).toEqual(form.processOverrides);
  });
});
