import { describe, it, expect } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { useState } from 'react';
import { render } from '../../utils';
import { BatchProcessPanel } from '../../../components/library/BatchProcessPanel';
import { initialForm, emptyTarget, toRequest, formFromRecord } from '../../../components/library/assembleForm';
import type { AssemblyProcessOverrides, AssemblyRecordResponse } from '../../../api/client';
import { defaultDesignKeys } from '../../../lib/slicerSettings';

function Harness() {
  const [values, setValues] = useState<AssemblyProcessOverrides>({});
  return <><BatchProcessPanel values={values} onChange={setValues} /><output data-testid="values">{JSON.stringify(values)}</output></>;
}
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
