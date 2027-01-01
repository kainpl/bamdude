/**
 * A printer that cannot run the file is marked and never picked (upstream #3843).
 *
 * A printer runs whatever G-code it is sent, so the server refuses a file sliced for a model the
 * printer does not accept. The list shows such a printer only beside other models (after «show all»,
 * or when no printer of the file's model exists), says why in red, and keeps it out of a pick:
 * its row is disabled and Select all passes over it.
 */

import { describe, it, expect, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { PrinterSelector } from '../../components/PrintModal/PrinterSelector';
import type { Printer } from '../../api/client';

const printer = (id: number, name: string, model: string) =>
  ({ id, name, model, ip_address: `192.168.1.${id}`, enabled: true, is_active: true }) as unknown as Printer;

const P1S = printer(1, 'Farm P1S', 'P1S');
const A1 = printer(2, 'Farm A1', 'A1');
const X1C = printer(3, 'Farm X1C', 'X1C');
// Bambu Studio's directed rows: an X1C accepts a P1S file, a P1S accepts nothing of the A1's.
const MATRIX = { A1: [], P1S: [], X1C: ['P1S'] };

describe('PrinterSelector – a file sliced for another model', () => {
  it('orders rows naturally without changing the selection or the source array', async () => {
    const printers = [10, 2, 11, 1, 12, 9].map((id) => ({
      ...printer(id, `Mini-${id}`, 'A1'),
      swap_mode_enabled: id !== 1,
    }));
    const onMultiSelect = vi.fn();
    const names = () => screen.getAllByText(/^Mini-/).map((el) => el.textContent);
    render(
      <PrinterSelector
        printers={printers}
        selectedPrinterIds={[10]}
        onMultiSelect={onMultiSelect}
        allowMultiple
        swapCompatible
        showInactive
        slicedForModel="A1"
        modelMatrix={MATRIX}
      />,
    );

    expect(names()).toEqual(['Mini-2', 'Mini-9', 'Mini-10', 'Mini-11', 'Mini-12']);
    await userEvent.click(screen.getByText('Mini-2'));
    expect(onMultiSelect).toHaveBeenLastCalledWith([10, 2]);
    await userEvent.click(screen.getByText('show all'));
    expect(names()).toEqual(['Mini-1', 'Mini-2', 'Mini-9', 'Mini-10', 'Mini-11', 'Mini-12']);
    await userEvent.click(screen.getByText('Select all'));
    expect(onMultiSelect).toHaveBeenLastCalledWith([10, 2, 11, 1, 12, 9]);
    expect(printers.map((p) => p.id)).toEqual([10, 2, 11, 1, 12, 9]);
  });

  it('marks the printer that cannot run it and keeps it out of Select all', async () => {
    const onMultiSelect = vi.fn();
    render(
      <PrinterSelector
        printers={[P1S, A1]}
        selectedPrinterIds={[]}
        onMultiSelect={onMultiSelect}
        allowMultiple
        slicedForModel="A1"
        modelMatrix={MATRIX}
      />,
    );

    expect(screen.queryByText('Farm P1S')).toBeNull();
    await userEvent.click(screen.getByText('show all'));

    const p1sRow = screen.getByText('Farm P1S').closest('button');
    expect(p1sRow).toBeDisabled();
    expect(screen.getByText(/cannot run a file sliced for A1/)).toBeInTheDocument();
    expect(screen.getByText('Farm A1').closest('button')).toBeEnabled();

    await userEvent.click(screen.getByText('Select all'));
    expect(onMultiSelect).toHaveBeenLastCalledWith([A1.id]);
  });

  it('leaves a printer that accepts the file selectable', async () => {
    const onMultiSelect = vi.fn();
    render(
      <PrinterSelector
        printers={[X1C, P1S]}
        selectedPrinterIds={[]}
        onMultiSelect={onMultiSelect}
        allowMultiple
        slicedForModel="P1S"
        modelMatrix={MATRIX}
      />,
    );

    expect(screen.getByText('Farm X1C').closest('button')).toBeEnabled();
    expect(screen.queryByText(/cannot run a file sliced for/)).toBeNull();
    await userEvent.click(screen.getByText('Select all'));
    expect(onMultiSelect).toHaveBeenLastCalledWith([X1C.id, P1S.id]);
  });

  it("selects only the file's own model while the matrix has not arrived", async () => {
    const onMultiSelect = vi.fn();
    render(
      <PrinterSelector
        printers={[X1C, P1S]}
        selectedPrinterIds={[]}
        onMultiSelect={onMultiSelect}
        allowMultiple
        slicedForModel="P1S"
        modelMatrixPending
      />,
    );

    await userEvent.click(screen.getByText('show all'));
    await userEvent.click(screen.getByText('Select all'));
    expect(onMultiSelect).toHaveBeenLastCalledWith([P1S.id]);
  });

  it('selects every printer shown once a matrix request has failed: the server decides', async () => {
    const onMultiSelect = vi.fn();
    render(
      <PrinterSelector
        printers={[X1C, P1S]}
        selectedPrinterIds={[]}
        onMultiSelect={onMultiSelect}
        allowMultiple
        slicedForModel="P1S"
        modelMatrixPending={false}
      />,
    );

    await userEvent.click(screen.getByText('show all'));
    await userEvent.click(screen.getByText('Select all'));
    expect(onMultiSelect).toHaveBeenLastCalledWith([X1C.id, P1S.id]);
  });

  it('keeps a picked one clickable, so the pick can be undone', async () => {
    const onMultiSelect = vi.fn();
    render(
      <PrinterSelector
        printers={[P1S]}
        selectedPrinterIds={[P1S.id]}
        onMultiSelect={onMultiSelect}
        allowMultiple
        slicedForModel="A1"
        modelMatrix={MATRIX}
      />,
    );

    const row = screen.getByText('Farm P1S').closest('button');
    expect(row).toBeEnabled();
    await userEvent.click(row!);
    expect(onMultiSelect).toHaveBeenLastCalledWith([]);
  });
});
