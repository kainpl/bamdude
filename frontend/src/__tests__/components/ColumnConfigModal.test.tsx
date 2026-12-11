/**
 * The inventory's column dialog names a column in the interface language.
 *
 * A stored column configuration carries the English label it was saved with.
 * The dialog fell back to it for a column with no `inventory.columns` key of
 * its own, so a Ukrainian interface listed «Storage Location» beside the
 * header «Місце зберігання». The page now hands the dialog the header's name.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { ColumnConfigModal, type ColumnConfig } from '../../components/ColumnConfigModal';

const columns: ColumnConfig[] = [
  { id: 'storage_location', label: 'Storage Location', visible: true },
  { id: 'last_used_time', label: 'Last Used', visible: false },
];

describe('ColumnConfigModal', () => {
  it('names a column as its header does, never by the label a stored configuration carries', () => {
    render(
      <ColumnConfigModal
        isOpen
        onClose={vi.fn()}
        columns={columns}
        defaultColumns={columns}
        columnLabel={(id) => `header of ${id}`}
        onSave={vi.fn()}
      />,
    );
    expect(screen.getByText('header of storage_location')).toBeInTheDocument();
    expect(screen.queryByText('Storage Location')).not.toBeInTheDocument();
    // A column with a longer name for the dialog keeps it.
    expect(screen.getByText('Last used')).toBeInTheDocument();
    expect(screen.queryByText('header of last_used_time')).not.toBeInTheDocument();
  });
});
