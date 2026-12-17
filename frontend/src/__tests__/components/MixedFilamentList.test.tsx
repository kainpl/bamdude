/**
 * A plate's mixes are listed apart from its filaments (G01·Н §8): a swatch, the
 * components with their colours and shares – a gradient's from the bottom to the
 * top – and no tray to choose: a mix prints from its components' trays.
 */
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { MixedFilamentList } from '../../components/MixedFilamentList';
import type { MixedFilament } from '../../types/plates';

const FILAMENTS = [
  { slot_id: 1, color: '#00AEEF', type: 'PLA' },
  { slot_id: 2, color: '#EC008C', type: 'PLA' },
];

const RATIO: MixedFilament = {
  slot: 3,
  type: 'PLA',
  colour: '#7F57BD',
  components: [1, 2],
  ratios: [0.35, 0.65],
  gradient: null,
  curve: '',
  per_part: false,
};

const GRADIENT: MixedFilament = { ...RATIO, slot: 4, ratios: null, gradient: [0.9, 0.1] };

describe('MixedFilamentList', () => {
  it('renders nothing for a plate without mixes', () => {
    const { container } = render(<MixedFilamentList mixes={[]} filaments={FILAMENTS} />);
    expect(container).toBeEmptyDOMElement();
    const { container: none } = render(<MixedFilamentList mixes={undefined} filaments={FILAMENTS} />);
    expect(none).toBeEmptyDOMElement();
  });

  it('lists a mix by its slot with its components’ colours and shares', () => {
    render(<MixedFilamentList mixes={[RATIO]} filaments={FILAMENTS} />);
    const row = screen.getByTestId('mixed-filament-row');
    expect(row).toHaveTextContent('Mixed filament 3');
    expect(row).toHaveTextContent('Cyan 35% · Pink 65%');
  });

  it('reads a gradient from the bottom to the top', () => {
    render(<MixedFilamentList mixes={[GRADIENT]} filaments={FILAMENTS} />);
    const row = screen.getByTestId('mixed-filament-row');
    expect(row).toHaveTextContent('Cyan 90% → 10% · Pink 10% → 90%');
    expect(row).toHaveTextContent('bottom → top');
    expect(within(row).getByTestId('mixed-filament-swatch').style.background).toContain('linear-gradient');
  });

  it('offers no tray for a mix', () => {
    render(<MixedFilamentList mixes={[RATIO, GRADIENT]} filaments={FILAMENTS} />);
    expect(screen.getAllByTestId('mixed-filament-row')).toHaveLength(2);
    expect(screen.queryByRole('combobox')).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
  });
});
