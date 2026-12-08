/**
 * A colour swatch shows one hint — the themed one, never also the browser's
 * `title` — and the hint is rendered into the page body, so the form's edge
 * cannot cut it.
 */
import { describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { screen, waitFor } from '@testing-library/react';
import { render } from '../../utils';
import { ColorSection } from '../../../components/spool-form/ColorSection';
import type { SpoolFormData } from '../../../components/spool-form/types';

describe('colour swatch hint', () => {
  it('shows only the themed hint, outside the form', async () => {
    const user = userEvent.setup();
    const formData = { brand: '333', material: 'PETG', subtype: '', rgba: 'FFFFFFFF', color_name: '' } as unknown as SpoolFormData;
    const { container } = render(
      <ColorSection
        formData={formData}
        updateField={vi.fn()}
        recentColors={[]}
        onColorUsed={vi.fn()}
        catalogColors={[{ manufacturer: '333', color_name: 'Anthracite Grey', hex_color: '#3A3D42', material: 'PETG' }]}
      />,
    );
    const swatch = screen.getByRole('button', { name: 'Anthracite Grey (333 - PETG)' });
    expect(swatch).not.toHaveAttribute('title');
    expect(screen.queryByRole('tooltip')).toBeNull();

    await user.hover(swatch);
    const hint = await screen.findByRole('tooltip');
    expect(hint).toHaveTextContent('Anthracite Grey (333 - PETG)');
    expect(container).not.toContainElement(hint);
    expect(screen.getAllByRole('tooltip')).toHaveLength(1);

    await user.unhover(swatch);
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
  });
});
