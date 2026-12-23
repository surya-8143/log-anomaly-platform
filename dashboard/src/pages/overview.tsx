import { keepPreviousData, skipToken, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { answer } from "@/api/client";
import type { components } from "@/api/schema";
import { useApi } from "@/api/context";
import { ChartFigure } from "@/charts/chart-figure";
import { clock, moment, value as written } from "@/charts/format";
import { TimeChart } from "@/charts/time-chart";
import { TimeTable } from "@/charts/time-table";
import { Answer } from "@/components/states";
import { SEVERITY, Status } from "@/components/status";
import { Button } from "@/components/ui/button";
import {
  RANGES,
  domainOf,
  scoreChart,
  servicesOf,
  shortName,
  spanTo,
  volumeChart,
} from "./overview-data";

type Health = components["schemas"]["Health"];
type OpenIncidents = components["schemas"]["IncidentPage"];
type Scores = components["schemas"]["Scores"];

/**
 * How the shop is doing (PLAN 7.2): the newest minute the detector scored, the open
 * incidents, and each service's score against its threshold and its log volume over a
 * span that ends at that minute.
 */
export function Overview() {
  const { api } = useApi();
  const [range, setRange] = useState<number>(RANGES[0].ms);
  const health = useQuery({
    queryKey: ["health"],
    queryFn: () => answer(api.GET("/api/health")),
    refetchInterval: 30_000,
  });
  const open = useQuery({
    queryKey: ["incidents", "open"],
    queryFn: () =>
      answer(api.GET("/api/incidents", { params: { query: { status: "open", limit: 5 } } })),
    refetchInterval: 30_000,
  });
  const end = health.data?.minute?.end_at;
  const scores = useQuery({
    queryKey: ["scores", range, end],
    queryFn:
      end === undefined
        ? skipToken
        : () => answer(api.GET("/api/scores", { params: { query: spanTo(end, range) } })),
    placeholderData: keepPreviousData,
  });

  const minute = health.data?.minute;
  return (
    <section className="flex flex-col gap-6">
      <header>
        <h1 className="text-xl font-semibold">Overview</h1>
        <p className="text-sm text-muted-foreground">
          {minute === undefined
            ? "How the shop is doing, as the detector scored its newest minute."
            : minute === null
              ? "The detector has not scored a minute yet."
              : `The newest minute the detector scored began ${moment(new Date(minute.start_at))}.`}
        </p>
      </header>
      <Answer query={health} waiting="Reading the latest minute…">
        {(data) => (
          <Now health={data} open={open.data} range={range} onRange={setRange} scores={scores} />
        )}
      </Answer>
    </section>
  );
}

/** The newest minute's tiles, the open incidents, and the charts of the span. */
function Now({
  health,
  open,
  range,
  onRange,
  scores,
}: {
  health: Health;
  open: OpenIncidents | undefined;
  range: number;
  onRange: (ms: number) => void;
  scores: UseQueryResult<Scores>;
}) {
  const { minute, services, latest_log_at: latestLog } = health;
  const alerting = services.filter((s) => s.alert);
  const incidents = open?.items ?? [];

  return (
    <>
      {minute !== null && (
        <ul className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
          <Tile
            label="Services alerting"
            value={`${alerting.length} of ${services.length}`}
            detail={
              alerting.length === 0 ? (
                <Status level="good" label="All normal" />
              ) : (
                <Status
                  level="critical"
                  label={alerting.map((s) => shortName(s.service)).join(", ")}
                />
              )
            }
          />
          <Tile
            label="Open incidents"
            value={open?.next != null ? `${incidents.length}+` : String(incidents.length)}
            detail={
              incidents[0] === undefined ? (
                <Status level="good" label="None open" />
              ) : (
                <Status
                  level={SEVERITY[incidents[0].severity] ?? "warning"}
                  label={`Newest: ${incidents[0].severity}`}
                />
              )
            }
          />
          <Tile
            label="Log lines, newest minute"
            value={written(services.reduce((sum, s) => sum + s.lines, 0))}
            detail={`${written(services.reduce((sum, s) => sum + s.errors, 0))} at level error`}
          />
          <Tile
            label="Newest log line"
            value={latestLog === null ? "None" : clock(new Date(latestLog))}
            detail={`Scored up to ${clock(new Date(minute.end_at))}`}
          />
        </ul>
      )}

      {incidents.length > 0 && (
        <section aria-labelledby="open-title" className="flex flex-col gap-2">
          <h2 id="open-title" className="font-medium">
            Open incidents
          </h2>
          <ul className="flex flex-col gap-2">
            {incidents.map((incident) => (
              <li
                key={incident.incident_id}
                className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-xl border bg-card p-3 text-sm"
              >
                <Status
                  level={SEVERITY[incident.severity] ?? "warning"}
                  label={incident.severity}
                  className="font-medium capitalize"
                />
                <span>{incident.services.map(shortName).join(", ")}</span>
                <span className="text-muted-foreground">
                  since {moment(new Date(incident.started_at))}
                </span>
                <Link
                  to={`/incidents/${incident.incident_id}`}
                  className="ml-auto underline underline-offset-4"
                >
                  See it
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}

      {minute !== null && (
        <>
          <div role="group" aria-label="Span of the charts" className="flex flex-wrap gap-1">
            {RANGES.map((r) => (
              <Button
                key={r.ms}
                size="sm"
                variant={range === r.ms ? "secondary" : "ghost"}
                aria-pressed={range === r.ms}
                onClick={() => onRange(r.ms)}
              >
                {r.label}
              </Button>
            ))}
          </div>
          <Answer query={scores} waiting="Reading the scores…">
            {(data) => <Charts scores={data} busy={scores.isFetching} />}
          </Answer>
        </>
      )}
    </>
  );
}

function Charts({ scores, busy }: { scores: Scores; busy: boolean }) {
  const domain = domainOf(scores);
  const stepMs = scores.step_s * 1000;
  const volume = volumeChart(scores);
  return (
    <>
      <section aria-labelledby="scores-title" className="flex flex-col gap-3">
        <div>
          <h2 id="scores-title" className="font-medium">
            Anomaly score
          </h2>
          <p className="text-sm text-muted-foreground">
            Each bin&apos;s highest score, on a log scale (an outage scores thousands of times a
            quiet minute); a minute alerts above the dashed threshold.
          </p>
        </div>
        {servicesOf(scores).map((service) => {
          const { series, reference } = scoreChart(scores, service);
          const label = `${shortName(service)}: anomaly score and threshold`;
          return (
            <ChartFigure
              key={service}
              title={shortName(service)}
              busy={busy}
              chart={
                <TimeChart
                  label={label}
                  series={series}
                  reference={reference}
                  domain={domain}
                  stepMs={stepMs}
                  height={120}
                  scale="log"
                />
              }
              table={
                <TimeTable caption={label} series={series} reference={reference} stepMs={stepMs} />
              }
            />
          );
        })}
        {scores.items.length === 0 && (
          <p className="text-sm text-muted-foreground">The detector scored nothing in this span.</p>
        )}
      </section>
      <ChartFigure
        title="Log volume"
        description="Log lines a minute, by service"
        busy={busy}
        chart={
          <TimeChart
            label="Log lines a minute, by service"
            series={volume}
            domain={domain}
            stepMs={stepMs}
          />
        }
        table={
          <TimeTable caption="Log lines a minute, by service" series={volume} stepMs={stepMs} />
        }
      />
    </>
  );
}

function Tile({ label, value, detail }: { label: string; value: string; detail: ReactNode }) {
  return (
    <li className="flex min-w-0 flex-col gap-1 rounded-xl border bg-card p-3 sm:p-4">
      <p className="text-sm text-muted-foreground">{label}</p>
      <p className="text-xl font-semibold sm:text-2xl">{value}</p>
      <div className="text-sm">{detail}</div>
    </li>
  );
}
