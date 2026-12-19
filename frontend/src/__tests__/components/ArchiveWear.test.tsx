/**
 * A print's wear says what it is made of (spec printer-depreciation): the printer's own counter
 * hours, charged as depreciation, at the rate without depreciation, or both. A print stamped
 * before the counter was kept (no `wear_hours`) keeps the hint it always had.
 */
import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';

import { render } from '../utils';
import { ArchiveWearFact } from '../../components/ArchiveWear';
import type { ArchiveWearFields } from '../../utils/archiveWear';

const fact = (fields: Partial<ArchiveWearFields>): ArchiveWearFields => ({
  wear_cost: null,
  wear_rate: null,
  wear_hours: null,
  wear_depreciation: null,
  wear_depreciation_hours: null,
  ...fields,
});

function hintOf(archive: ArchiveWearFields): string {
  render(<ArchiveWearFact archive={archive} currency="$" className="fact" iconClassName="icon" />);
  return screen.getByText(/\$/).getAttribute('data-hint') ?? '';
}

describe('ArchiveWearFact', () => {
  it('names a print charged by depreciation alone', () => {
    const hint = hintOf(fact({ wear_cost: 2, wear_hours: 2, wear_depreciation: 2, wear_depreciation_hours: 2 }));

    expect(hint).toMatch(/2\.00 h/);
    expect(hint).toMatch(/depreciation \$2\.00/i);
    // The depreciation rate applied is named too: the figure over its hours.
    expect(hint).toMatch(/\$1\.00 per hour/i);
    expect(hint).not.toMatch(/without depreciation/i);
  });

  it('names no depreciation part of zero hours', () => {
    const hint = hintOf(
      fact({ wear_cost: 2, wear_rate: 2, wear_hours: 1, wear_depreciation: 0, wear_depreciation_hours: 0 }),
    );

    expect(hint).not.toMatch(/depreciation \$0\.00/i);
    expect(hint).toMatch(/1\.00 h without depreciation at \$2\.00/i);
  });

  it('names both parts of a print that crossed the end of the printer’s life', () => {
    const hint = hintOf(
      fact({ wear_cost: 2.5, wear_rate: 0.5, wear_hours: 3, wear_depreciation: 2, wear_depreciation_hours: 2 }),
    );

    expect(hint).toMatch(/3\.00 h/);
    expect(hint).toMatch(/depreciation \$2\.00 for 2\.00 h/i);
    expect(hint).toMatch(/1\.00 h without depreciation at \$0\.50/i);
  });

  it('names a print at the rate without depreciation', () => {
    const hint = hintOf(fact({ wear_cost: 1.5, wear_rate: 0.5, wear_hours: 3 }));

    expect(hint).toMatch(/3\.00 h/);
    expect(hint).toMatch(/without depreciation at \$0\.50/i);
    expect(hint).not.toMatch(/depreciation \$/i);
  });

  it('keeps the old hint for a print stamped before the counter was kept', () => {
    expect(hintOf(fact({ wear_cost: 1.25, wear_rate: 2 }))).toBe(
      'Printer wear charged to this print, at $2.00 per printing hour',
    );
  });

  it('opens the rows of a print that wore accessories but was charged nothing', () => {
    render(
      <ArchiveWearFact
        archive={{ ...fact({}), wear_rows_count: 2 }}
        archiveId={7}
        currency="$"
        className="fact"
        iconClassName="icon"
      />,
    );
    const chip = screen.getByRole('button');
    expect(chip).toHaveTextContent('–');
    expect(chip.getAttribute('data-hint')).toBe('Nothing was charged for wear · What the print wore');
  });

  it('shows nothing for a print without a figure', () => {
    const { container } = render(
      <ArchiveWearFact archive={fact({})} currency="$" className="fact" iconClassName="icon" />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
