/**
 * The sidebar's marks: one family, so every count and every state dot looks the same and explains
 * itself the same way. Every mark carries the app's own hint (`data-hint`) saying what it shows, and
 * `data-nav-mark`, by which one test holds that rule for the whole panel.
 */

export type NavDotTone = 'red' | 'yellow' | 'green';

const DOT_TONE: Record<NavDotTone, string> = {
  red: 'bg-red-500',
  yellow: 'bg-yellow-500',
  green: 'bg-bambu-green',
};

/** A 10 px dot. `className` places it – the sidebar puts every dot on its icon's corner (`absolute …`). */
export function NavDot({ tone, hint, testId, className = 'block' }: {
  tone: NavDotTone;
  hint: string;
  testId?: string;
  className?: string;
}) {
  return (
    <span
      data-testid={testId}
      data-nav-mark
      role="img"
      aria-label={hint}
      data-hint={hint}
      className={`${className} h-2.5 w-2.5 rounded-full ${DOT_TONE[tone]}`}
    />
  );
}

/**
 * A count on the row, whole: the row has room for it. It is the row's last item, so a longer count
 * grows toward the name, which gives way. Green counts work in hand; yellow asks for attention (or
 * carries «!» for a count that could not be read); red counts something gone wrong.
 */
export function NavPill({ value, tone = 'green', onAccent = false, hint, testId }: {
  value: number | '!';
  tone?: NavDotTone;
  onAccent?: boolean;
  hint: string;
  testId?: string;
}) {
  const colours = tone === 'red'
    ? onAccent ? 'bg-red-500 text-white' : 'bg-red-500/20 text-red-500'
    : tone === 'yellow'
      ? onAccent ? 'bg-yellow-400 text-black' : 'bg-yellow-500/20 text-yellow-500'
      : onAccent ? 'bg-white/20 text-white' : 'bg-bambu-green/20 text-bambu-green';
  return (
    <span
      data-testid={testId}
      data-nav-mark
      data-hint={hint}
      className={`min-w-[22px] h-5 px-1.5 inline-flex shrink-0 items-center justify-center rounded-md text-[11px] font-bold tabular-nums ${colours}`}
    >
      {value}
    </span>
  );
}
