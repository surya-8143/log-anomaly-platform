import { bin, value as written } from "./format";
import { times, valueAt } from "./geometry";
import type { Reference, Series } from "./time-chart";

/** A time chart's twin: every value it draws, the newest first. */
export function TimeTable({
  caption,
  series,
  reference,
  stepMs,
  format = written,
}: {
  caption: string;
  series: readonly Series[];
  reference?: Reference | undefined;
  stepMs: number;
  format?: (value: number) => string;
}) {
  const all = times([...series.map((s) => s.points), ...(reference ? [reference.points] : [])]);
  return (
    <div className="max-h-80 overflow-auto">
      <table className="w-full text-sm tabular-nums">
        <caption className="sr-only">{caption}</caption>
        <thead className="sticky top-0 bg-card text-muted-foreground">
          <tr>
            <th scope="col" className="py-1 pr-4 text-left font-medium">
              Time
            </th>
            {series.map((s) => (
              <th key={s.id} scope="col" className="py-1 pr-4 text-right font-medium">
                {s.name}
              </th>
            ))}
            {reference !== undefined && (
              <th scope="col" className="py-1 text-right font-medium">
                {reference.name}
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {all.toReversed().map((t) => (
            <tr key={t} className="border-t">
              <th scope="row" className="py-1 pr-4 text-left font-normal">
                {bin(t, stepMs)}
              </th>
              {series.map((s) => {
                const v = valueAt(s.points, t);
                return (
                  <td key={s.id} className="py-1 pr-4 text-right">
                    {v === null ? "–" : format(v)}
                  </td>
                );
              })}
              {reference !== undefined && (
                <td className="py-1 text-right">
                  {(() => {
                    const v = valueAt(reference.points, t);
                    return v === null ? "–" : format(v);
                  })()}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {all.length === 0 && (
        <p className="py-2 text-sm text-muted-foreground">No data in this span.</p>
      )}
    </div>
  );
}
