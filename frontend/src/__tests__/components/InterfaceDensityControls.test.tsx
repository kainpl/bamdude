import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { InterfaceDensityControls } from '../../components/settings/InterfaceDensityControls';
import { DENSITY_STORAGE_KEY, DENSITY_STANDARD, saveDensity } from '../../utils/interfaceDensity';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const prop = (name: string) => document.documentElement.style.getPropertyValue(name);

afterEach(() => {
  saveDensity(DENSITY_STANDARD);
});

describe('InterfaceDensityControls', () => {
  it('shows the standard size when this browser chose nothing', () => {
    render(<InterfaceDensityControls />);

    expect(screen.getByLabelText('settings.interfaceFontSize')).toHaveValue(16);
    expect(screen.getByLabelText('settings.interfaceSpacing')).toHaveValue(100);
    expect(screen.getByRole('button', { name: 'settings.interfaceSizeStandard' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: 'settings.interfaceSizeCompact' })).toHaveAttribute('aria-pressed', 'false');
  });

  it('the compact preset fills both fields and redraws the page at once', () => {
    render(<InterfaceDensityControls />);

    fireEvent.click(screen.getByRole('button', { name: 'settings.interfaceSizeCompact' }));

    expect(screen.getByLabelText('settings.interfaceFontSize')).toHaveValue(15);
    expect(screen.getByLabelText('settings.interfaceSpacing')).toHaveValue(80);
    expect(prop('--spacing')).toBe('0.2rem');
    expect(screen.getByRole('button', { name: 'settings.interfaceSizeCompact' })).toHaveAttribute('aria-pressed', 'true');
    expect(JSON.parse(localStorage.getItem(DENSITY_STORAGE_KEY)!)).toEqual({ fontPx: 15, spacingPercent: 80 });
  });

  it('a value typed in a field is the browser’s own, and no preset is lit', () => {
    render(<InterfaceDensityControls />);

    fireEvent.change(screen.getByLabelText('settings.interfaceFontSize'), { target: { value: '14' } });

    expect(prop('--text-base')).toBe('0.875rem');
    expect(prop('--spacing')).toBe('0.25rem');
    expect(screen.getByRole('button', { name: 'settings.interfaceSizeStandard' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('button', { name: 'settings.interfaceSizeCompact' })).toHaveAttribute('aria-pressed', 'false');
  });

  it('the standard preset puts the page back', () => {
    saveDensity({ fontPx: 14, spacingPercent: 75 });
    render(<InterfaceDensityControls />);

    fireEvent.click(screen.getByRole('button', { name: 'settings.interfaceSizeStandard' }));

    expect(screen.getByLabelText('settings.interfaceFontSize')).toHaveValue(16);
    expect(prop('--spacing')).toBe('');
    expect(localStorage.getItem(DENSITY_STORAGE_KEY)).toBeNull();
  });
});
