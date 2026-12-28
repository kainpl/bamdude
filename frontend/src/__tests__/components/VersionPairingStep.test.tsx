/**
 * The pairing step of a new version (spec library-file-new-version r3, §2): plates paired, an ambiguous plate
 * waits for the operator's choice, the parts compared, and «the same part?» offers start unchecked.
 */

import { describe, it, expect, vi } from 'vitest';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { VersionPairingStep } from '../../components/library/VersionPairingStep';
import type { VersionComparison } from '../../api/client';

const summary = { filaments: [{ slot: 1, type: 'PLA' }], grams: 5, time_seconds: 600, model: 'P1S', nozzle: '0.4', sliced: true };

function comparison(overrides: Partial<VersionComparison> = {}): VersionComparison {
  return {
    stage_id: 's1',
    identity: 'i1',
    same_bytes: false,
    duplicate_of: null,
    plates: [
      {
        old: 1,
        new: 1,
        kind: 'paired',
        candidates: [],
        parts: [
          { key: 'lid', name: 'lid', old: 4, new: 6, kind: 'count_changed' },
          { key: 'base', name: 'base', old: 1, new: 1, kind: 'same' },
        ],
        renames: [],
        old_summary: summary,
        new_summary: summary,
      },
    ],
    renames: [],
    ...overrides,
  };
}

describe('VersionPairingStep', () => {
  it('pairing_step_requires_choice_for_ambiguous_plate', async () => {
    const onDecide = vi.fn();
    const user = userEvent.setup();
    render(
      <VersionPairingStep
        comparison={comparison({
          plates: [
            { old: 2, new: null, kind: 'ambiguous', candidates: [2, 3], parts: [], renames: [], old_summary: summary, new_summary: null },
          ],
        })}
        onDecide={onDecide}
      />,
    );

    const save = screen.getByRole('button', { name: 'Save version' });
    expect(save).toBeDisabled();

    await user.selectOptions(screen.getByLabelText('Plate 2: choose the new plate'), '3');
    expect(save).toBeEnabled();
    await user.click(save);

    expect(onDecide).toHaveBeenCalledWith({ 2: 3 }, []);
  });

  it('a_new_plate_chosen_for_one_plate_is_not_offered_to_another', async () => {
    const user = userEvent.setup();
    render(
      <VersionPairingStep
        comparison={comparison({
          plates: [
            { old: 1, new: null, kind: 'ambiguous', candidates: [2, 3], parts: [], renames: [], old_summary: summary, new_summary: null },
            { old: 2, new: null, kind: 'ambiguous', candidates: [2, 3], parts: [], renames: [], old_summary: summary, new_summary: null },
          ],
        })}
        onDecide={vi.fn()}
      />,
    );

    await user.selectOptions(screen.getByLabelText('Plate 1: choose the new plate'), '3');

    const other = screen.getByLabelText('Plate 2: choose the new plate');
    expect(within(other).getByRole('option', { name: 'Plate 3' })).toBeDisabled();
    expect(within(other).getByRole('option', { name: 'Plate 2' })).toBeEnabled();
  });

  it('shows how each part changed', () => {
    render(<VersionPairingStep comparison={comparison()} onDecide={vi.fn()} />);

    expect(screen.getByText('lid')).toBeInTheDocument();
    expect(screen.getByText('4 → 6')).toBeInTheDocument();
  });

  it('says nothing of the filament of a mesh', () => {
    const mesh = { filaments: [], grams: null, time_seconds: null, model: null, nozzle: null, sliced: false };
    const plate = { old: 0, new: 0, kind: 'paired' as const, candidates: [], parts: [], renames: [], old_summary: mesh, new_summary: mesh };
    render(<VersionPairingStep comparison={comparison({ plates: [plate] })} onDecide={() => {}} />);
    expect(screen.getByRole('listitem').textContent).toBe('Plate 1Plate 1');
    expect(screen.getByRole('button', { name: 'Save version' })).toBeEnabled();
  });

  it('rename_proposals_start_unchecked', async () => {
    const onDecide = vi.fn();
    const user = userEvent.setup();
    const offer = { old_key: 'lid', new_key: 'lid_v2', old_name: 'lid', new_name: 'lid v2', count: 4 };
    render(<VersionPairingStep comparison={comparison({ renames: [offer] })} onDecide={onDecide} />);

    const box = screen.getByRole('checkbox', { name: /lid → lid v2/ });
    expect(box).not.toBeChecked();

    await user.click(box);
    await user.click(screen.getByRole('button', { name: 'Save version' }));

    expect(onDecide).toHaveBeenCalledWith({}, [['lid', 'lid_v2']]);
  });
});

describe('VersionPairingStep – a one-plate file', () => {
  it('names its plate «Plate 1», never «Plate 0»', () => {
    const one = comparison();
    one.plates = [{ ...one.plates[0], old: 0, new: 0, parts: [] }];
    render(<VersionPairingStep comparison={one} onDecide={vi.fn()} busy={false} />);

    const pair = screen.getByText('Compare with the current version').parentElement as HTMLElement;
    expect(pair.textContent).toContain('Plate 1Plate 1');
    expect(pair.textContent).not.toContain('Plate 0');
  });
});
