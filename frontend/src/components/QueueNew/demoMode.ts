import { createContext, useContext } from 'react';

/** True while the page shows the made-up demo queue: anything that would write to the farm is refused. */
export const DemoModeContext = createContext(false);

export function useDemoMode(): boolean {
  return useContext(DemoModeContext);
}

/** A queue's pause and resume, as the header's control sends them to the farm. */
export type QueueToggle = { status?: 'idle' | 'paused'; is_paused?: boolean };

/** In the demo, the header's pause and resume change the page's copy of the queue instead of the farm. */
export const DemoQueueControlContext = createContext<((queueId: number, data: QueueToggle) => void) | null>(null);

export function useDemoQueueControl() {
  return useContext(DemoQueueControlContext);
}
