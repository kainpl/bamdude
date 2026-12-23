import { useId, useState, type ReactNode } from 'react';
import { ChevronDown } from 'lucide-react';
import { Card } from '../Card';

/**
 * The Information page's few shapes. Its text has two sizes below the page title: 14 px for what is read
 * (a block's heading is the same size, only heavier) and 12 px for help, column heads, code and the log.
 */

export type Tone = 'ok' | 'warn' | 'bad' | 'idle';

const DOT: Record<Tone, string> = {
  ok: 'bg-bambu-green',
  warn: 'bg-amber-500',
  bad: 'bg-red-500',
  idle: 'bg-bambu-gray',
};

/** A state: a coloured dot and always the word – colour alone says nothing to many people. */
export function StateDot({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <span className="inline-flex min-w-0 items-center gap-2 text-white">
      <span aria-hidden="true" className={`h-2 w-2 shrink-0 rounded-full ${DOT[tone]}`} />
      <span className="min-w-0 break-words">{children}</span>
    </span>
  );
}

export function InfoCard({ title, aside, className = '', children }: {
  title?: ReactNode;
  /** The block's own action or figure, on the heading's line. */
  aside?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <Card className={`min-w-0 p-4 ${className}`}>
      {(title || aside) && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <h2 className="text-sm font-semibold text-white">{title}</h2>
          {aside}
        </div>
      )}
      {children}
    </Card>
  );
}

/** «Name – value» lines. */
export function InfoRows({ children }: { children: ReactNode }) {
  return <dl className="divide-y divide-bambu-dark-tertiary">{children}</dl>;
}

export function InfoRow({ label, value, note }: { label: ReactNode; value: ReactNode; note?: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-1.5 first:pt-0 last:pb-0">
      <dt className="min-w-0 text-bambu-gray">{label}</dt>
      <dd className="min-w-0 text-right font-medium text-white tabular-nums [overflow-wrap:anywhere]">
        {value}
        {note && <span className="block text-xs font-normal text-bambu-gray">{note}</span>}
      </dd>
    </div>
  );
}

/** How full something is: green, yellow over 75 %, red over 90 %. */
export function UsageBar({ label, value, percent, note }: {
  label: ReactNode;
  value: ReactNode;
  percent: number;
  note?: ReactNode;
}) {
  const color = percent > 90 ? 'bg-red-500' : percent > 75 ? 'bg-yellow-500' : 'bg-bambu-green';
  return (
    <div>
      <div className="flex items-baseline justify-between gap-4">
        <span className="min-w-0 text-bambu-gray">{label}</span>
        <span className="text-right font-medium text-white tabular-nums">{value}</span>
      </div>
      <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-bambu-dark" aria-hidden="true">
        <div className={`h-full ${color} transition-all duration-300`} style={{ width: `${Math.min(100, percent)}%` }} />
      </div>
      {note && <p className="mt-1 text-xs text-bambu-gray">{note}</p>}
    </div>
  );
}

/**
 * A row that opens. `open` is only where it starts: once a person has opened or closed it, their choice
 * stands, whatever the state behind it does.
 */
export function Disclosure({ open, header, children }: { open: boolean; header: ReactNode; children: ReactNode }) {
  const [chosen, setChosen] = useState<boolean | null>(null);
  const bodyId = useId();
  const shown = chosen ?? open;
  return (
    <div className="py-1 first:pt-0 last:pb-0">
      <button
        type="button"
        aria-expanded={shown}
        aria-controls={shown ? bodyId : undefined}
        onClick={() => setChosen(!shown)}
        className="flex min-h-[44px] w-full items-center gap-3 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green md:min-h-9"
      >
        <span className="min-w-0 flex-1">{header}</span>
        <ChevronDown
          aria-hidden="true"
          className={`h-4 w-4 shrink-0 text-bambu-gray transition-transform ${shown ? 'rotate-180' : ''}`}
        />
      </button>
      {shown && <div id={bodyId} className="space-y-1.5 pb-2 pt-1 text-bambu-gray">{children}</div>}
    </div>
  );
}

/** One service: its name, what it is for, its state – and everything else on opening. */
export function ServiceRow({ name, summary, tone, state, problem = false, children }: {
  name: ReactNode;
  summary?: ReactNode;
  tone: Tone;
  state: ReactNode;
  /** Opens the row by itself: what is broken is read without a click. */
  problem?: boolean;
  children: ReactNode;
}) {
  return (
    <Disclosure
      open={problem}
      header={
        <span className="grid items-center gap-x-4 gap-y-0.5 sm:grid-cols-[minmax(0,1fr)_auto] lg:grid-cols-[14rem_minmax(0,1fr)_auto]">
          <span className="font-medium text-white">{name}</span>
          {summary && <span className="text-xs text-bambu-gray sm:col-start-1 sm:row-start-2 lg:col-start-2 lg:row-start-1">{summary}</span>}
          <span className="sm:col-start-2 sm:row-start-1 lg:col-start-3"><StateDot tone={tone}>{state}</StateDot></span>
        </span>
      }
    >
      {children}
    </Disclosure>
  );
}

/** A code, a path or a type inside a sentence – verbatim, it is what the documentation is searched by. */
export function Code({ children }: { children: ReactNode }) {
  return <code className="text-xs text-white [overflow-wrap:anywhere]">{children}</code>;
}
