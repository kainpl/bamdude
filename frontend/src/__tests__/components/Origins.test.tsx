import { it, vi, expect } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { api } from '../../api/client';
import { NpLookup } from '../../components/Origins';
import { render } from '../utils';

it('requires a choice even for a single branch and clears stale matches', async () => {
  const search = vi.spyOn(api, 'npDirectory').mockResolvedValue([{ ref: 'one', name: 'Example' }]);
  const choose = vi.fn();
  render(<NpLookup kind="branches" parent="city" value="" choose={choose} />);
  fireEvent.click(screen.getByRole('button'));
  const select = await screen.findByRole('combobox');
  expect(search).toHaveBeenCalledWith('branches', 'city', '', 1);
  expect(choose).not.toHaveBeenCalledWith('one');
  fireEvent.change(select, { target: { value: 'one' } });
  expect(choose).toHaveBeenLastCalledWith('one');
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'new' } });
  expect(choose).toHaveBeenLastCalledWith('');
  search.mockRestore();
});
