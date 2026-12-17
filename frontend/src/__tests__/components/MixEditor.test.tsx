/**
 * The Slice dialog's mix editor (G01·Н §10): a mix is tuned for one slice within the bounds Bambu
 * Studio itself keeps – whole shares of at least 10 % that always add up to 100, a gradient's ends
 * and a curve's points between 10 and 90 %, a gradient per part only on a gradient.
 */
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { render } from '../utils';
import { MixEditor, type MixEditValue } from '../../components/slice-mixes/MixEditor';
import type { MixedFilament } from '../../types/plates';

const NAMES: Record<number, string> = { 1: 'Cyan', 2: 'Magenta', 3: 'Yellow' };

function mixOf(overrides: Partial<MixedFilament>): MixedFilament {
  return {
    slot: 4,
    type: 'PLA',
    colour: '#808080',
    components: [1, 2],
    ratios: [0.5, 0.5],
    gradient: null,
    curve: '',
    per_part: false,
    ...overrides,
  };
}

function Harness({ mix, onChange }: { mix: MixedFilament; onChange: (edit: MixEditValue | null) => void }) {
  const [edit, setEdit] = useState<MixEditValue | null>(null);
  return (
    <MixEditor
      mix={mix}
      edit={edit}
      name={(slot) => NAMES[slot] ?? `#${slot}`}
      onChange={(next) => {
        setEdit(next);
        onChange(next);
      }}
    />
  );
}

const emitted = (onChange: ReturnType<typeof vi.fn>) =>
  onChange.mock.calls.map(([edit]) => edit as MixEditValue | null).filter((edit): edit is MixEditValue => edit != null);

describe('MixEditor – shares', () => {
  it('ratios always sum to 100', () => {
    const onChange = vi.fn();
    render(<Harness mix={mixOf({ components: [1, 2, 3], ratios: [0.2, 0.3, 0.5] })} onChange={onChange} />);
    const [first, second] = screen.getAllByRole('slider');
    for (const [slider, value] of [
      [first, '70'],
      [second, '5'],
      [first, '11'],
      [second, '90'],
      [first, '45'],
    ] as const) {
      fireEvent.change(slider, { target: { value } });
    }
    const all = emitted(onChange);
    expect(all.length).toBeGreaterThan(0);
    for (const edit of all) {
      expect(edit.ratios!.reduce((sum, share) => sum + share, 0)).toBe(100);
      expect(Math.min(...edit.ratios!)).toBeGreaterThanOrEqual(10);
      expect(edit.ratios!.every(Number.isInteger)).toBe(true);
    }
    // 70 leaves the third filament less than 10 %: the first stops at 60.
    expect(all[0].ratios).toEqual([60, 30, 10]);
  });

  it('starts from the file shares in whole percents that add up to 100', () => {
    render(<Harness mix={mixOf({ components: [1, 2, 3], ratios: [0.335, 0.335, 0.33] })} onChange={vi.fn()} />);
    const shares = screen.getAllByRole('slider').map((s) => Number((s as HTMLInputElement).value));
    expect(shares).toEqual([34, 33]);
    expect(screen.getByText(/Yellow: 33\s?% \(the rest\)/)).toBeInTheDocument();
  });

  it('moves in steps of 1 %, each share at least 10 %', () => {
    render(<Harness mix={mixOf({})} onChange={vi.fn()} />);
    const [slider] = screen.getAllByRole('slider');
    expect(slider).toHaveAttribute('step', '1');
    expect(slider).toHaveAttribute('min', '10');
    expect(slider).toHaveAttribute('max', '90');
  });

  it('offers no gradient per part on a mix of shares', () => {
    render(<Harness mix={mixOf({})} onChange={vi.fn()} />);
    expect(screen.queryByRole('checkbox')).toBeNull();
  });
});

describe('MixEditor – a gradient', () => {
  const gradient = mixOf({ ratios: null, gradient: [0.2, 0.8] });

  it("keeps both ends between 10 and 90 %, and reverses the direction", async () => {
    const onChange = vi.fn();
    render(<Harness mix={gradient} onChange={onChange} />);
    const [bottom, top] = screen.getAllByRole('slider');
    expect(bottom).toHaveAttribute('min', '10');
    expect(top).toHaveAttribute('max', '90');
    fireEvent.change(bottom, { target: { value: '95' } });
    expect(emitted(onChange).at(-1)!.gradient).toEqual([0.9, 0.8]);
    await userEvent.setup().click(screen.getByRole('button', { name: 'Reverse' }));
    expect(emitted(onChange).at(-1)!.gradient).toEqual([0.8, 0.9]);
  });

  it('turns a gradient per part on', async () => {
    const onChange = vi.fn();
    render(<Harness mix={gradient} onChange={onChange} />);
    await userEvent.setup().click(screen.getByRole('checkbox', { name: /per part/i }));
    expect(emitted(onChange).at(-1)!.per_part).toBe(true);
  });

  it('shows the range as secondary while a curve sets the shares, and says why', () => {
    render(<Harness mix={mixOf({ ratios: null, gradient: [0.2, 0.8], curve: '0,0.2|1,0.8' })} onChange={vi.fn()} />);
    expect(screen.getByText(/The curve sets the shares/)).toBeInTheDocument();
    for (const slider of screen.getAllByRole('slider', { name: /^(Bottom|Top)/ })) expect(slider).toBeDisabled();
  });

  it("keeps a curve point's share between 10 and 90 %, and adds and removes points", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<Harness mix={mixOf({ ratios: null, gradient: [0.2, 0.8], curve: '0,0.2|1,0.8,0.5,' })} onChange={onChange} />);
    const [share] = screen.getAllByRole('spinbutton', { name: /Cyan at point 1/ });
    fireEvent.change(share, { target: { value: '95' } });
    // The second point's tangent stays as the file wrote it.
    expect(emitted(onChange).at(-1)!.curve).toBe('0.0000,0.9000|1.0000,0.8000,0.5000,');
    await user.click(screen.getByRole('button', { name: 'Add a point' }));
    expect(emitted(onChange).at(-1)!.curve!.split('|')).toHaveLength(3);
    await user.click(screen.getByRole('button', { name: 'Remove the curve' }));
    expect(emitted(onChange).at(-1)!.curve).toBe('');
  });

  it('starts a curve from the range', async () => {
    const onChange = vi.fn();
    render(<Harness mix={gradient} onChange={onChange} />);
    await userEvent.setup().click(screen.getByRole('button', { name: 'Add a curve' }));
    expect(emitted(onChange).at(-1)!.curve).toBe('0.0000,0.2000|1.0000,0.8000');
  });
});

describe('MixEditor – back to the file', () => {
  it('drops the edit', async () => {
    const onChange = vi.fn();
    render(<Harness mix={mixOf({})} onChange={onChange} />);
    fireEvent.change(screen.getAllByRole('slider')[0], { target: { value: '30' } });
    await userEvent.setup().click(screen.getByRole('button', { name: /Back to the file/ }));
    expect(onChange.mock.calls.at(-1)![0]).toBeNull();
  });
});
