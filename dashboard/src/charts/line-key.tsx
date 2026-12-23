/** A short stroke of a series' colour: the key beside its name (dashed for a reference). */
export function LineKey({ color, dashed = false }: { color: string; dashed?: boolean }) {
  return (
    <svg width="16" height="8" aria-hidden className="shrink-0">
      <line
        x1="1"
        x2="15"
        y1="4"
        y2="4"
        stroke={color}
        strokeWidth={dashed ? 1.5 : 2}
        strokeLinecap="round"
        strokeDasharray={dashed ? "4 3" : undefined}
      />
    </svg>
  );
}
