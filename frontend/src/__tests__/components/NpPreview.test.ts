import { act, renderHook } from '@testing-library/react';
import { expect, it } from 'vitest';
import { useParcelDescription } from '../../components/projects/fulfilment/useParcelDescription';

it('follows the current batch until the operator edits or clears the field', () => {
  const { result, rerender } = renderHook(text => useParcelDescription(text), { initialProps: '' });
  rerender('batch 1');
  expect(result.current[0]).toBe('batch 1');
  rerender('batch 2');
  expect(result.current[0]).toBe('batch 2');
  act(() => result.current[1]('personal entry'));
  rerender('batch 3');
  expect(result.current[0]).toBe('personal entry');
  act(() => result.current[1](''));
  rerender('batch 4');
  expect(result.current[0]).toBe('');
});
