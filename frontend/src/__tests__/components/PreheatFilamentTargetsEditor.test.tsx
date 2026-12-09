/**
 * A chamber target stored for a material outside the editor's fixed list (PE,
 * set through the API) was used at preheat but had no row, so it could not be
 * seen or changed in Settings.
 */
import { describe, it, expect, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { render } from '../utils';
import { PreheatFilamentTargetsEditor } from '../../components/PreheatFilamentTargetsEditor';

describe('PreheatFilamentTargetsEditor — stored keys outside the fixed list', () => {
  it('draws a row for PE with its stored value', () => {
    render(<PreheatFilamentTargetsEditor value={JSON.stringify({ ABS: 45, PE: 45, default: 0 })} onChange={vi.fn()} />);

    expect(screen.getByText('PE')).toBeInTheDocument();
    expect(screen.getByText('ABS')).toBeInTheDocument();
    expect(screen.getAllByText('°C').length).toBe(13);
  });

  it('keeps the 12 fixed rows when nothing extra is stored', () => {
    render(<PreheatFilamentTargetsEditor value="" onChange={vi.fn()} />);

    expect(screen.queryByText('PE')).not.toBeInTheDocument();
    expect(screen.getAllByText('°C').length).toBe(12);
  });
});
