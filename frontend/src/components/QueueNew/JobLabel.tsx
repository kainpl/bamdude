import { Tag } from 'lucide-react';

/** A job's own label (G02 N08, upstream #3847): a chip beside its name, the whole text on hover. */
export function JobLabel({ label }: { label: string | null | undefined }) {
  if (!label) return null;
  return (
    <span data-testid="queue-item-label" data-hint={label}
      className="inline-flex min-w-0 max-w-[160px] shrink items-center gap-1 rounded border border-amber-300 bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-800 sm:max-w-[240px] dark:border-amber-500/30 dark:bg-amber-500/20 dark:text-amber-300">
      <Tag className="h-3 w-3 shrink-0" />
      <span className="truncate">{label}</span>
    </span>
  );
}
