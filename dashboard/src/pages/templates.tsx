import { keepPreviousData, skipToken, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { useApi } from "@/api/context";
import { ChartFigure } from "@/charts/chart-figure";
import { moment, value } from "@/charts/format";
import { TimeChart, type Series } from "@/charts/time-chart";
import { TimeTable } from "@/charts/time-table";
import { FOLDS, Folded, Part, Table } from "@/components/page-parts";
import { Answer } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";
import { spanTo } from "./overview-data";
import {
  DEFAULT_RANGE,
  MOST_PAGES,
  PAGE,
  RANGES,
  SORTS,
  learned,
  learnedDomain,
  paramsOf,
  pieces,
  rangeMs,
  shareOf,
  shown,
  totalLines,
  viewOf,
  widened,
  type Catalog,
  type TemplateView,
} from "./templates-data";
import { readCatalog } from "./templates-query";

/**
 * The templates log-ingestor's parser learned (PLAN 7.2, ADR 0067): each one's lines in a
 * span that ends at the newest log line, and when each was first seen. The span, the order
 * and the find are in the address (`/templates?span=7d&sort=newest`).
 */
export function Templates() {
  const { api } = useApi();
  const [params, setParams] = useSearchParams();
  const view = viewOf(params);
  const change = (next: Partial<TemplateView>) =>
    setParams(paramsOf({ ...view, ...next }), { replace: true });

  // The API's own span first: its end, the newest line's minute, is where the others end.
  const day = useQuery({
    queryKey: ["templates", DEFAULT_RANGE],
    queryFn: () => readCatalog(api),
    refetchInterval: 60_000,
  });
  const end = day.data?.until;
  const other = useQuery({
    queryKey: ["templates", view.range, end],
    queryFn:
      view.range === DEFAULT_RANGE || end === undefined
        ? skipToken
        : () => readCatalog(api, spanTo(end, rangeMs(view.range))),
    placeholderData: keepPreviousData,
  });
  const catalog = view.range === DEFAULT_RANGE ? day : other;

  return (
    <section className="flex flex-col gap-6">
      <header>
        <h1 className="text-xl font-semibold">Templates</h1>
        <p className="text-sm text-muted-foreground">
          The patterns log-ingestor&apos;s parser learned from the shop&apos;s lines: a <Wild />{" "}
          marks where a pattern&apos;s lines differ. A new one is something the shop never wrote
          before, and a model trained before it came has never seen it.
        </p>
      </header>

      <Answer query={day} waiting="Reading the templates…">
        {(first) =>
          first.items.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              No template yet: the parser learns one from the first line of each kind.
            </p>
          ) : (
            <>
              <Learned catalog={first} />
              <Part
                title="The catalog"
                about="Each template's lines in the span, which ends with the newest log line's minute."
              >
                <Controls view={view} onChange={change} />
                <Answer query={catalog} waiting="Counting the lines…">
                  {(data) => <List catalog={data} view={view} busy={catalog.isFetching} />}
                </Answer>
              </Part>
            </>
          )
        }
      </Answer>
    </section>
  );
}

function Learned({ catalog }: { catalog: Catalog }) {
  const series: Series[] = [
    {
      id: "templates",
      name: "Templates known",
      color: "var(--foreground)", // not a service's: no series colour
      points: learned(catalog.items, catalog.until),
      curve: "step",
    },
  ];
  const newest = catalog.items.reduce((a, b) =>
    Date.parse(b.first_seen) > Date.parse(a.first_seen) ? b : a,
  );
  const label = "Templates known, by when each was first seen";
  return (
    <ChartFigure
      title="When each was first seen"
      description={`${value(catalog.items.length)} templates. The newest, “${newest.template}” (${newest.template_id}), was first seen ${moment(new Date(newest.first_seen))}. The line rises at each new one.`}
      chart={
        <TimeChart
          label={label}
          series={series}
          domain={learnedDomain(catalog.items, catalog.until)}
          stepMs={60_000}
          height={120}
        />
      }
      table={<TimeTable caption={label} series={series} stepMs={60_000} />}
    />
  );
}

function Controls({
  view,
  onChange,
}: {
  view: TemplateView;
  onChange: (next: Partial<TemplateView>) => void;
}) {
  return (
    <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
      <div role="group" aria-label="Span of the counts" className="flex flex-wrap gap-1">
        {RANGES.map((r) => (
          <Button
            key={r.key}
            size="sm"
            variant={view.range === r.key ? "secondary" : "ghost"}
            aria-pressed={view.range === r.key}
            onClick={() => onChange({ range: r.key })}
          >
            {r.label}
          </Button>
        ))}
      </div>
      <div role="group" aria-label="Order" className="flex flex-wrap gap-1">
        {SORTS.map((s) => (
          <Button
            key={s.key}
            size="sm"
            variant={view.sort === s.key ? "secondary" : "ghost"}
            aria-pressed={view.sort === s.key}
            onClick={() => onChange({ sort: s.key })}
          >
            {s.label}
          </Button>
        ))}
      </div>
      <div className="flex flex-col gap-1">
        <Label htmlFor="find-template" className="text-xs text-muted-foreground">
          Find a template, by its words or its ID
        </Label>
        <Input
          id="find-template"
          type="search"
          className="w-64"
          value={view.find}
          onChange={(event) => onChange({ find: event.target.value })}
        />
      </div>
    </div>
  );
}

function List({ catalog, view, busy }: { catalog: Catalog; view: TemplateView; busy: boolean }) {
  const list = shown(catalog.items, view);
  const total = totalLines(catalog.items);
  const most = Math.max(1, ...catalog.items.map((t) => t.lines));
  return (
    <div className="flex flex-col gap-2" aria-busy={busy}>
      <p className="text-sm text-muted-foreground" role="status">
        {list.length === catalog.items.length
          ? `${value(list.length)} templates`
          : `${value(list.length)} of ${value(catalog.items.length)} templates`}
        {`, ${value(total)} lines from ${moment(new Date(catalog.since))} to ${moment(new Date(catalog.until))}.`}
        {!catalog.complete && ` The first ${value(PAGE * MOST_PAGES)} templates only.`}
      </p>
      {list.length === 0 ? (
        <p className="text-sm text-muted-foreground">No template has these words.</p>
      ) : (
        <div className={busy ? "opacity-60 transition-opacity" : "transition-opacity"}>
          <Table
            caption="Log templates, with their lines in the span"
            head={["ID", "Template", "First seen", "Lines", "Share"]}
            folded={[2, 4]}
          >
            {list.map((t) => (
              <tr key={t.template_id} className="border-b align-top last:border-0">
                <td className="px-3 py-2 tabular-nums">{t.template_id}</td>
                <td className="w-full px-3 py-2 font-mono text-xs wrap-break-word">
                  {pieces(t.template).map((piece, i) =>
                    piece.wild ? <Wild key={i} /> : <span key={i}>{piece.text}</span>,
                  )}
                  <Folded>
                    First seen {moment(new Date(t.first_seen))}; {shareOf(t.lines, total)} of the
                    lines
                  </Folded>
                </td>
                <td className={cn("px-3 py-2 whitespace-nowrap", FOLDS)}>
                  {moment(new Date(t.first_seen))}
                  {widened(t) && (
                    <span className="block text-xs text-muted-foreground">
                      widened {moment(new Date(t.updated_at))}
                    </span>
                  )}
                </td>
                <td className="px-3 py-2">
                  <span className="flex items-center justify-end gap-2">
                    <span className="tabular-nums">{value(t.lines)}</span>
                    <span className="h-2 w-12 shrink-0 @lg:w-24" aria-hidden>
                      <span
                        className="block h-2 rounded-r-sm"
                        style={{
                          width: `${(t.lines / most) * 100}%`,
                          background: "var(--chart-reference)",
                        }}
                      />
                    </span>
                  </span>
                </td>
                <td className={cn("px-3 py-2 text-right tabular-nums", FOLDS)}>
                  {shareOf(t.lines, total)}
                </td>
              </tr>
            ))}
          </Table>
        </div>
      )}
    </div>
  );
}

/** Where a template's lines differ. */
function Wild() {
  return (
    <span className="rounded-sm bg-muted px-0.5 font-mono text-muted-foreground" title="any text">
      &lt;*&gt;
    </span>
  );
}
