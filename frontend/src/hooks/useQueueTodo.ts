import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { useAuth } from '../contexts/AuthContext';

export const QUEUE_TODO_KEY = ['queue-todo'] as const;

/**
 * What the waiting queues need a person for (upstream #3615, G02 N15). Every queue mutation refreshes it
 * through `invalidateQueueViews`; the printers' own state (a plate, a sensor, a power-on) moves without
 * one, so it is read again on a slow interval and when the window comes back.
 */
export function useQueueTodo() {
  const { hasAnyPermission } = useAuth();
  const canRead = hasAnyPermission('queue:read_own', 'queue:read_all');
  return useQuery({
    queryKey: QUEUE_TODO_KEY,
    queryFn: api.getQueueTodo,
    enabled: canRead,
    staleTime: 5_000,
    refetchInterval: 30_000,
    refetchOnWindowFocus: true,
  });
}
