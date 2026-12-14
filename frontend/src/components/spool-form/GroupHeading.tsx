// The "Suggested" / "All" heading of a spool-form dropdown: suggestions are a
// sort order, never a filter (upstream #1905, #3619). One heading for every such
// list, so the brand and material pickers and the empty-spool picker look alike.
export function GroupHeading({ label }: { label: string }) {
  return (
    <div className="px-3 pt-2 pb-1 text-[11px] uppercase tracking-wide text-bambu-gray/70">
      {label}
    </div>
  );
}
