import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ListChecks } from 'lucide-react';
import { useQueueTodo } from '../hooks/useQueueTodo';
import { Modal } from './Modal';
import { QueueTodoList } from './QueueTodoList';

/**
 * The navigation's «To do» button (upstream #3615, G02 N15): the count of what the waiting queues need a
 * person for, and the list in a panel. Draws nothing while the list is empty -- the layout asks
 * `useQueueTodo` before it gives the button a place, so an empty list leaves no hole in a row of icons.
 */
export function QueueTodoLauncher({ className = '', padding = 'p-2' }: { className?: string; padding?: string }) {
  const { t } = useTranslation();
  const { data } = useQueueTodo();
  const [open, setOpen] = useState(false);
  const count = data?.count ?? 0;

  // An emptied list closes the panel, so it cannot open again by itself later.
  useEffect(() => {
    if (count === 0) setOpen(false);
  }, [count]);

  if (count === 0) return null;

  return (
    <>
      <button
        type="button"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        className={`relative ${padding} rounded-lg hover:bg-bambu-dark-tertiary transition-colors text-bambu-gray-light hover:text-white ${className}`}
        data-hint={t('queueTodo.title')}
        aria-label={t('queueTodo.badgeLabel', { count })}
        data-testid="queue-todo-launcher"
      >
        <ListChecks className="w-5 h-5" />
        <span
          data-testid="queue-todo-badge"
          className="absolute -top-0.5 -right-0.5 min-w-[16px] h-4 px-1 flex items-center justify-center text-[10px] font-bold rounded-full bg-yellow-500 text-black"
        >
          {count > 99 ? '99+' : count}
        </span>
      </button>
      {open && (
        <Modal bodyClassName="p-4" title={t('queueTodo.title')} icon={<ListChecks className="w-5 h-5 text-yellow-500" />}
          onClose={() => setOpen(false)} size="lg">
          <QueueTodoList todo={data} onNavigate={() => setOpen(false)} />
        </Modal>
      )}
    </>
  );
}
