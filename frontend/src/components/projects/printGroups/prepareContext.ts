import { createContext, useContext } from 'react';

import type { LinePrintGroups, PrintGroup } from '../../../api/client';

export interface FileToSlice {
  id: number;
  name: string;
  /** A project of «Assemble project»: the Slice window finds the presets it was assembled with. */
  assembled: boolean;
}

export interface Prepare {
  canAssemble: boolean;
  canSlice: boolean;
  assemble: (line: LinePrintGroups, group: PrintGroup) => void;
  slice: (file: FileToSlice) => void;
}

export const PrepareContext = createContext<Prepare | null>(null);

/** The order page's two windows; null – not on the page of an active order, and nothing is offered. */
export const usePrepare = () => useContext(PrepareContext);
