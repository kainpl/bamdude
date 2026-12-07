import { createContext, useContext } from 'react';

/** True while the page shows the made-up demo queue: anything that would write to the farm is refused. */
export const DemoModeContext = createContext(false);

export function useDemoMode(): boolean {
  return useContext(DemoModeContext);
}
