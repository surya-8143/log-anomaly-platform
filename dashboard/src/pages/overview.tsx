import { keepPreviousData, skipToken, useQuery } from "@tanstack/react-query";
import { LoaderCircle } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { ApiError, answer } from "@/api/client";
import { useApi } from "@/api/context";
import { ChartFigure } from "@/charts/chart-figure";
import { clock, moment, value as written } from "@/charts/format";
import { TimeChart } from "@/charts/time-chart";
import { TimeTable } from "@/charts/time-table";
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

  if (health.isPending) return <Waiting>Reading the latest minute…</Waiting>;
  if (health.isError) return <Refused error={health.error} />;

  const { minute, services, latest_log_at: latestLog } = health.data;
  const alerting = services.filter((s) => s.alert);
  const incidents = open.data?.items ?? [];

  return (
    <section className="flex flex-col gap-6">
      <header>
        <h1 className="text-xl font-semibold">Overview</h1>
        <p className="text-sm text-muted-foreground">
          {minute === null
            ? "The detector has not scored a minute yet."
            : `The newest minute the detector scored began ${moment(new Date(minute.start_at))}.`}
        </p>
      </header>

      {minute !== null && (
        <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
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
            value={open.data?.next != null ? `${incidents.length}+` : String(incidents.length)}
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
                onClick={() => setRange(r.ms)}
              >
                {r.label}
              </Button>
            ))}
          </div>
          {scores.isError ? (
            <Refused error={scores.error} />
          ) : scores.data === undefined ? (
            <Waiting>Reading the scores…</Waiting>
          ) : (
            <Charts scores={scores.data} busy={scores.isFetching} />
          )}
        </>
      )}
    </section>
  );
}

function Charts({ scores, busy }: { scores: Parameters<typeof volumeChart>[0]; busy: boolean }) {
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
    <li className="flex flex-col gap-1 rounded-xl border bg-card p-4">
      <p className="text-sm text-muted-foreground">{label}</p>
      <p className="text-2xl font-semibold">{value}</p>
      <div className="text-sm">{detail}</div>
    </li>
  );
}

function Waiting({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
      <LoaderCircle className="size-4 animate-spin" aria-hidden />
      {children}
    </p>
  );
}

function Refused({ error }: { error: Error }) {
  return (
    <p role="alert" className="text-sm text-destructive">
      {error instanceof ApiError ? error.message : "The API cannot be reached."}
    </p>
  );
}
