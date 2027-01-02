import { useState } from 'react';

export function useParcelDescription(suggestion: string) {
  const [edit, setEdit] = useState<string | null>(null);
  return [edit ?? suggestion, setEdit] as const;
}
