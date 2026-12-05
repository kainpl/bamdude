/**
 * The field that decides which ORDER a print is filed under.
 *
 * The picker is the only place an operator says "this plate is for that order"
 * outside the order's own plan block, so three things have to hold: the list
 * arrives ranked and must not be re-sorted here, a satisfied line stays
 * choosable (printing ahead is legitimate), and choosing carries BOTH ids —
 * the order and the line — because a line without its order names nothing.
 */

import { describe, it, expect, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { strayZeroTextNodes } from '../domHelpers';
import { OrderFilingField } from '../../components/OrderFilingField';
import type { OrderCandidate } from '../../api/client';

const candidate = (over: Partial<OrderCandidate> = {}): OrderCandidate => ({
  project_id: 4,
  project_code: 'OR-0004',
  project_name: 'Kickstarter batch',
  project_line_id: 9,
  product_id: 2,
  product_name: 'Desk Lamp',
  outstanding_prints: 5,
  priority: 2,
  deadline: null,
  created_at: '2026-09-01T10:14:02',
  line_material: null,
  line_mode: 'product',
  line_configuration: { choices: [], changed_parts: [] },
  ...over,
});

describe('OrderFilingField', () => {
  it('offers «Without an order» first, then the candidates in the order given', async () => {
    render(
      <OrderFilingField
        value={{ kind: 'none' }}
        onChange={vi.fn()}
        candidates={[
          candidate(),
          candidate({ project_id: 6, project_code: 'OR-0006', project_name: 'Spare stock', project_line_id: 12, outstanding_prints: 0 }),
        ]}
      />,
    );

    const options = screen.getAllByRole('option').map((o) => o.textContent);
    expect(options).toEqual([
      'Without an order',
      'OR-0004 · Kickstarter batch — Desk Lamp · still needs 5 prints',
      'OR-0006 · Spare stock — Desk Lamp · already covered',
    ]);
  });

  it('names the material of a line that has one, so two lines of one order read apart', async () => {
    // ⚠️ One ORDER can be here twice: where two of its lines both accept this
    // plate the server offers both — it refuses to GUESS between them, which is
    // not a reason to hide the choice from the person who can answer it. Without
    // the material the two options are the same words twice.
    render(
      <OrderFilingField
        value={{ kind: 'none' }}
        onChange={vi.fn()}
        candidates={[
          candidate({ line_material: 'PETG' }),
          candidate({ project_line_id: 11, line_material: null }),
        ]}
      />,
    );

    const options = screen.getAllByRole('option').map((o) => o.textContent);
    expect(options).toEqual([
      'Without an order',
      'OR-0004 · Kickstarter batch — Desk Lamp · PETG · still needs 5 prints',
      // A line with no material takes any plate; the label says nothing extra
      // rather than the word "none".
      'OR-0004 · Kickstarter batch — Desk Lamp · still needs 5 prints',
    ]);
  });

  it('names each line’s configuration, so lines of one product and one material read apart', () => {
    // WS-13 E13 H01 — the mockup’s OR-0034: three lines of one product in one
    // material that differ by their kit. The material alone made three identical
    // options; the configuration is what the operator chooses between.
    const choice = (option_name: string, is_default: boolean) => ({
      group_id: 1, group_name: 'Base', option_id: is_default ? 1 : 2, option_name, is_default,
    });
    render(
      <OrderFilingField
        value={{ kind: 'none' }}
        onChange={vi.fn()}
        candidates={[
          candidate({ line_material: 'PETG', line_configuration: { choices: [choice('square', false)], changed_parts: [] } }),
          candidate({ project_line_id: 10, line_material: 'PETG', line_configuration: { choices: [choice('round', true)], changed_parts: [] } }),
          candidate({ project_line_id: 11, line_material: 'PETG', line_mode: 'parts' }),
        ]}
      />,
    );

    const options = screen.getAllByRole('option').map((o) => o.textContent);
    expect(options).toEqual([
      'Without an order',
      'OR-0004 · Kickstarter batch — Desk Lamp · Base: square · PETG · still needs 5 prints',
      // A caption names every chosen variant, the standard one too (one «Edit line» dialog, 2026-12-05).
      'OR-0004 · Kickstarter batch — Desk Lamp · Base: round · PETG · still needs 5 prints',
      'OR-0004 · Kickstarter batch — Desk Lamp · parts only · PETG · still needs 5 prints',
    ]);
  });

  it('uses the singular form for a line that needs one more print', () => {
    render(
      <OrderFilingField
        value={{ kind: 'none' }}
        onChange={vi.fn()}
        candidates={[candidate({ outstanding_prints: 1 })]}
      />,
    );

    expect(
      screen.getByRole('option', { name: 'OR-0004 · Kickstarter batch — Desk Lamp · still needs 1 print' }),
    ).toBeInTheDocument();
  });

  it('carries both ids when a candidate is chosen', async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <OrderFilingField
        value={{ kind: 'none' }}
        onChange={onChange}
        candidates={[candidate(), candidate({ project_id: 6, project_line_id: 12, project_name: 'Spare stock' })]}
      />,
    );

    await user.selectOptions(screen.getByLabelText('Order'), '6:12');

    expect(onChange).toHaveBeenCalledWith({ kind: 'order', projectId: 6, projectLineId: 12 });
  });

  it('carries «none» back when the operator picks «Without an order»', async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <OrderFilingField
        value={{ kind: 'order', projectId: 4, projectLineId: 9 }}
        onChange={onChange}
        candidates={[candidate()]}
      />,
    );

    await user.selectOptions(screen.getByLabelText('Order'), '');

    expect(onChange).toHaveBeenCalledWith({ kind: 'none' });
  });

  it('shows the current value as the selected option', () => {
    render(
      <OrderFilingField
        value={{ kind: 'order', projectId: 6, projectLineId: 12 }}
        onChange={vi.fn()}
        candidates={[candidate(), candidate({ project_id: 6, project_line_id: 12, project_name: 'Spare stock' })]}
      />,
    );

    expect((screen.getByLabelText('Order') as HTMLSelectElement).value).toBe('6:12');
  });

  it('renders nothing at all when no order wants this plate', () => {
    render(<OrderFilingField value={{ kind: 'none' }} onChange={vi.fn()} candidates={[]} />);

    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(screen.queryByText('Order')).not.toBeInTheDocument();
  });

  it('renders nothing while the candidates are still being fetched', () => {
    render(<OrderFilingField value={{ kind: 'none' }} onChange={vi.fn()} candidates={undefined} loading />);

    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  });

  it('leaves no stray zero where a count of 0 is rendered', () => {
    render(
      <OrderFilingField
        value={{ kind: 'none' }}
        onChange={vi.fn()}
        candidates={[candidate({ outstanding_prints: 0 })]}
      />,
    );

    expect(strayZeroTextNodes()).toHaveLength(0);
  });

  it('offers «New order for this batch» when asked, even with no candidates', async () => {
    const onChange = vi.fn();
    render(<OrderFilingField value={{ kind: 'none' }} onChange={onChange} candidates={[]} offerNewOrder />);
    const options = screen.getAllByRole('option').map((o) => o.textContent);
    expect(options).toEqual(['Without an order', 'New order for this batch']);
    await userEvent.selectOptions(screen.getByRole('combobox'), 'new');
    expect(onChange).toHaveBeenCalledWith({ kind: 'new' });
  });

  it('renders nothing for a single print with no candidates', () => {
    render(<OrderFilingField value={{ kind: 'none' }} onChange={vi.fn()} candidates={[]} />);
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  });
});
