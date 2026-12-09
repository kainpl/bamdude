/**
 * A free-text field that suggests what was already typed in the same place:
 * a characteristic's values, or the manufacturers. The suggestions are a
 * native `<datalist>` — on a phone that is the system's own list — and the
 * server decides what counts as one value («0,4» and «0.4»), not this field.
 */
import { useEffect, useId, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { DOWNTIME_FIELD } from '../downtime/causes';

interface Props {
  id: string;
  value: string;
  onChange: (value: string) => void;
  /** Identifies the list asked: the characteristic, or the manufacturers of a group. */
  suggestKey: readonly unknown[];
  suggest: (q: string) => Promise<string[]>;
  maxLength: number;
  disabled?: boolean;
  placeholder?: string;
}

const DEBOUNCE_MS = 250;

export function ValueInput({ id, value, onChange, suggestKey, suggest, maxLength, disabled, placeholder }: Props) {
  const listId = useId();
  const [term, setTerm] = useState(value.trim());
  useEffect(() => {
    const timer = setTimeout(() => setTerm(value.trim()), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [value]);

  const { data: suggestions } = useQuery({
    queryKey: ['spare-parts', 'suggestions', ...suggestKey, term],
    queryFn: () => suggest(term),
    enabled: !disabled,
    staleTime: 30_000,
  });

  return (
    <>
      <input
        id={id}
        type="text"
        value={value}
        maxLength={maxLength}
        disabled={disabled}
        placeholder={placeholder}
        list={listId}
        autoComplete="off"
        onChange={(e) => onChange(e.target.value)}
        className={DOWNTIME_FIELD}
      />
      <datalist id={listId}>
        {(suggestions ?? []).map((suggestion) => (
          <option key={suggestion} value={suggestion} />
        ))}
      </datalist>
    </>
  );
}
